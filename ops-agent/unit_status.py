"""Read the fixed local lab unit and summarize recent journal priorities only."""
import json
import subprocess
import sys
import time

UNIT = "ops-lab.service"
LIMIT = 20
STATES = {"active", "inactive", "activating", "deactivating", "reloading", "failed"}


def run(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=10)


def status():
    try:
        raw = run("systemctl", "show", "--no-pager", "--property=LoadState,ActiveState", UNIT)
        fields = dict(line.split("=", 1) for line in raw.splitlines())
        state = fields.get("ActiveState")
        if fields.get("LoadState") == "loaded" and state in STATES:
            return state
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return "unknown"


def journal():
    try:
        raw = run("journalctl", "--no-pager", "--boot=0", "--since=-15min",
                  f"--lines={LIMIT}", "--output=json", "--output-fields=PRIORITY",
                  f"_SYSTEMD_UNIT={UNIT}")
        levels = [json.loads(line)["PRIORITY"] for line in raw.splitlines()]
        if len(levels) > LIMIT or any(level not in tuple("01234567") for level in levels):
            raise ValueError("invalid journal sample")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {"state": "unavailable"}
    return {"state": "sample" if len(levels) == LIMIT else "observed" if levels else "empty",
            "events": len(levels), "errors": sum(int(level) <= 3 for level in levels)}


def snapshot():
    return {"unit": UNIT, "active_state": status(), "journal": journal()}


def metrics(report, observed):
    state = report["active_state"]
    yield f'ops_lab_unit_observed_seconds{{state="{state}"}} {observed}'
    counts = report["journal"]
    if counts["state"] != "unavailable":
        yield f'ops_lab_journal_events {counts["events"]}'
        yield f'ops_lab_journal_errors {counts["errors"]}'


if __name__ == "__main__":
    observed = time.time()
    report = snapshot()
    if sys.argv[1:] == ["--metrics"]:
        print(*metrics(report, observed), sep="\n")
    else:
        print(json.dumps(report))

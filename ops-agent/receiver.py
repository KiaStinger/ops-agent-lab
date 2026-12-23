"""Bounded in-memory Alertmanager v4 inbox for the isolated lab."""
import json
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import urlopen

RUNBOOKS = {name: f"runbooks/{name}.md" for name in
            ("HighLatency", "HighErrorRate", "ServiceDown")}


def timestamp(raw):
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timezone required")
    return dt.astimezone(timezone.utc).isoformat()


def parse(payload):
    alerts = payload["alerts"]
    if payload["version"] != "4" or not isinstance(alerts, list) or not alerts:
        raise ValueError("expected v4 alerts")
    for alert in alerts:
        name = alert["labels"]["alertname"]
        if name not in RUNBOOKS:
            continue
        status, fingerprint = alert["status"], alert["fingerprint"]
        if status not in ("firing", "resolved") or not isinstance(fingerprint, str) or not 1 <= len(fingerprint) <= 64:
            raise ValueError("invalid alert")
        start = timestamp(alert["startsAt"])
        end = timestamp(alert["endsAt"]) if status == "resolved" else None
        if end and end < start:
            raise ValueError("negative duration")
        yield (name, fingerprint, start), dict(name=name, fingerprint=fingerprint,
            starts_at=start, ends_at=end, status=status, runbook=RUNBOOKS[name])


class Inbox:
    def __init__(self, capacity=1000):
        self.records = OrderedDict()
        self.capacity = capacity

    def accept(self, payload):
        entries = list(parse(payload))  # validate the entire group before changing state
        changed = 0
        for key, event in entries:
            previous = self.records.get(key)
            if previous and (previous["status"] == "resolved" or event["status"] == "firing"):
                continue
            self.records[key] = event
            self.records.move_to_end(key)
            if len(self.records) > self.capacity:
                self.records.popitem(last=False)
            changed += 1
        return changed


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def do_POST(self):
        if self.path != "/alerts":
            return self.send_error(404)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 1024 * 1024:
                return self.send_error(413)
            count = self.server.inbox.accept(json.loads(self.rfile.read(size)))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            return self.send_error(400)
        self.reply({"changed": count})

    def do_GET(self):
        if self.path == "/health":
            return self.reply({"ready": True})
        if self.path == "/episodes":
            return self.reply(list(self.server.inbox.records.values()))
        self.send_error(404)

    def reply(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if sys.argv[1:] == ["list"]:
        with urlopen("http://127.0.0.1:8080/episodes", timeout=5) as response:
            print(json.dumps(json.load(response), indent=2))
    else:
        with HTTPServer(("0.0.0.0", 8080), Handler) as server:
            server.inbox = Inbox()
            server.serve_forever()

"""Local inspection and explicit closure of interrupted disposable Compose trials."""
import argparse
import fcntl
import json
import os
import re
import signal
import socket
import socketserver
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from pathlib import Path

from deployments import docker
from preview import observe
from trial import TrialLedger
from review_access import authorize, peer_uid

ROOT = Path(__file__).resolve().parents[1] / "data" / "trials"
OPEN = "state NOT IN ('recovered', 'rolled_back', 'reviewed')"


def active(db, project):
    return db.execute(f"SELECT id,state FROM trials WHERE project=? AND {OPEN}",
                      (project,)).fetchone()


@contextmanager
def exclusive(project, *, require_idle=True):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("invalid Compose project")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = ROOT / (project + ".sqlite3")
    with (ROOT / (project + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not require_idle and not path.exists():
            raise ValueError("no trial ledger")
        if require_idle:
            TrialLedger(path)
        with closing(sqlite3.connect(path)) as db:
            if require_idle and active(db, project):
                raise ValueError("interrupted trial requires review before setup")
        yield path


def inspect_or_close(project, access, request_id=None):
    actor = access(request_id is not None)
    with exclusive(project, require_idle=False) as path, closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = active(db, project)
        if request_id is None:
            if not row:
                return {"state": "idle"}
            events = db.execute("SELECT outcome FROM audit WHERE request_id=? ORDER BY seq", (row[0],))
            return {"request_id": row[0], "state": row[1], "events": [r[0] for r in events]}
        if not row or request_id != row[0]:
            raise ValueError("no matching interrupted trial")
        target = observe()
        if (target.project != project or (target.rate, target.maximum, target.minimum)
                != ("0.08", "600", "150")):
            raise ValueError("expected default latency profile in the same project")
        health = docker("inspect", "--format", "{{.State.Health.Status}}", target.container)
        if health != "healthy" or observe() != target:
            raise ValueError("backend unhealthy or changed")
        if access(True) != actor:
            raise PermissionError
        db.execute("UPDATE trials SET state='reviewed' WHERE id=?", (request_id,))
        db.execute("UPDATE requests SET status='reviewed' WHERE id=?", (request_id,))
        db.execute("INSERT INTO audit VALUES (NULL, ?, ?, ?, 'reviewed')",
                   (request_id, int(time.time()), actor.subject))
        return {"request_id": request_id, "state": "reviewed"}


class Handler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        try:
            uid = peer_uid(self.connection)
            command = self.rfile.readline(64)
            if command == b"status\n":
                rid = None
            elif re.fullmatch(rb"close [0-9a-f]{32}\n", command):
                rid = command[6:-1].decode("ascii")
            else:
                raise ValueError

            def access(write):
                if write and not self.server.disposable:
                    raise PermissionError
                return authorize(self.server.policy, self.server.project, uid, write)

            reply = inspect_or_close(self.server.project, access, rid)
        except PermissionError:
            reply = {"error": "access denied"}
        except BlockingIOError:
            reply = {"error": "trial runner or review is active"}
        except (ValueError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError):
            reply = {"error": "check policy, ledger, request ID and backend health/profile"}
        try:
            self.wfile.write(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass


@contextmanager
def listener(path, policy, project, disposable):
    # Use a trusted server-owned directory. Never unlink an existing endpoint on startup.
    with socketserver.UnixStreamServer(str(path), Handler) as server:
        try:
            os.chmod(path, 0o660)
            server.policy = policy
            server.project = project
            server.disposable = disposable
            yield server
        finally:
            path.unlink(missing_ok=True)


def request(path, command):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(55)
        client.connect(str(path))
        client.sendall(command.encode() + b"\n")
        with client.makefile("rb") as stream:
            return json.loads(stream.readline())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=ROOT.parent / "review.sock")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--close", metavar="REQUEST_ID")
    mode.add_argument("--serve", type=Path, metavar="POLICY")
    args = parser.parse_args(argv)
    try:
        if args.serve is not None:
            project = json.loads(docker("compose", "config", "--format", "json", "--no-interpolate"))["name"]
            signal.signal(signal.SIGTERM, signal.default_int_handler)
            with listener(args.socket, args.serve, project, os.getenv("DISPOSABLE_LAB") == "1") as server:
                server.serve_forever()
            return
        reply = request(args.socket, "status" if args.close is None else "close " + args.close)
        if "error" in reply:
            parser.error(reply["error"])
        print(json.dumps(reply))
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        parser.error("review service unavailable")


if __name__ == "__main__":
    main()

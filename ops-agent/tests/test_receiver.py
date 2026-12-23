import json
import threading
from http.server import HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from receiver import Handler, Inbox, RUNBOOKS

START = "2026-01-01T00:00:00Z"
END = "2026-01-01T01:00:00Z"


def event(state="firing", start=START, name="HighLatency"):
    return {"labels": {"alertname": name}, "status": state, "fingerprint": "abc",
            "startsAt": start, "endsAt": END, "annotations": {"runbook_url": "ignored"}}


def payload(*events):
    return {"version": "4", "alerts": events and list(events) or []}


def test_lifecycle_and_replay():
    box = Inbox()
    assert box.accept(payload(event(), event())) == 1
    assert box.accept(payload(event(start="2026-01-01T01:00:00+01:00"))) == 0
    assert box.accept(payload(event("resolved"))) == 1
    assert box.accept(payload(event(), event("resolved"))) == 0
    assert next(iter(box.records.values()))["status"] == "resolved"
    assert box.accept(payload(event(start=END))) == 1
    assert len(box.records) == 2


def test_group_and_eviction():
    box = Inbox(2)
    assert box.accept(payload(event("resolved"), event(name="ServiceDown"), event(name="other"))) == 2
    assert box.accept(payload(event(name="HighErrorRate"))) == 1
    assert [v["name"] for v in box.records.values()] == ["ServiceDown", "HighErrorRate"]
    for path in RUNBOOKS.values():
        assert (Path(__file__).resolve().parents[2] / path).is_file()


@pytest.mark.parametrize("bad", [event("other"), event(start="2026-01-01"),
    event("resolved", start="2027-01-01T00:00:00Z"), dict(event(), fingerprint="")])
def test_atomic_validation(bad):
    box = Inbox()
    with pytest.raises(ValueError):
        box.accept(payload(event(), bad))
    assert not box.records


def test_real_http():
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.inbox = Inbox()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def call(path, data=None):
                req = Request(f"http://127.0.0.1:{server.server_port}/{path}", data)
                with urlopen(req, timeout=3) as response:
                    return json.load(response)
            assert call("health")["ready"]
            raw = json.dumps(payload(event())).encode()
            assert call("alerts", raw)["changed"] == 1
            assert call("alerts", raw)["changed"] == 0
            assert call("episodes")[0]["runbook"] == "runbooks/HighLatency.md"
            for path, data, code in [("alerts", b"{", 400), ("alerts", b"{}", 400),
                                     ("alerts", b'{"version":"4","alerts":[]}', 400),
                                     ("alerts", b"", 413), ("bad", raw, 404), ("bad", None, 404)]:
                with pytest.raises(HTTPError) as error:
                    call(path, data)
                assert error.value.code == code
        finally:
            server.shutdown()
            thread.join()

import os
import socket
from concurrent.futures import ThreadPoolExecutor

import pytest

import trial_review as review
from review_access import authorize, peer_uid


@pytest.fixture
def policy(tmp_path):
    path = tmp_path / "access"
    path.touch(mode=0o600)
    path.write_text(f"lab {os.getuid()} viewer\n")
    return path


def test_peer_and_scope(policy):
    first, second = socket.socketpair()
    with first, second:
        uid = peer_uid(first)
        assert uid == os.getuid()
    assert authorize(policy, "lab", uid, False).subject == f"uid-{uid}"
    for project, other, close in (("other", uid, False), ("lab", uid + 1, False), ("lab", uid, True)):
        with pytest.raises(PermissionError):
            authorize(policy, project, other, close)
    policy.write_text(f"lab {uid} reviewer\n")
    assert authorize(policy, "lab", uid, True).role == "reviewer"


@pytest.mark.parametrize("extra", ["x", "lab 00 viewer", "lab 1 admin", "* 1 viewer",
                                   "lab 2 viewer\nlab 2 reviewer", "x" * 65537])
def test_invalid_policy_denies_even_valid_rows(policy, extra):
    policy.write_text(policy.read_text() + extra)
    with pytest.raises(PermissionError):
        authorize(policy, "lab", os.getuid(), False)


def test_private_policy(policy):
    uid = os.getuid()
    policy.chmod(0o640)
    with pytest.raises(PermissionError):
        authorize(policy, "lab", uid, False)
    link = policy.with_name("link")
    link.symlink_to(policy)
    with pytest.raises(OSError):
        authorize(link, "lab", uid, False)
    fifo = policy.with_name("fifo")
    os.mkfifo(fifo, 0o600)
    with pytest.raises(PermissionError):
        authorize(fifo, "lab", uid, False)


def test_live_socket(policy, monkeypatch, capsys):
    monkeypatch.setattr(review, "ROOT", policy.parent / "trials")
    monkeypatch.setenv("DISPOSABLE_LAB", "1")
    path = policy.parent / "service.sock"
    args = ["--socket", str(path)]
    with review.listener(path, policy, "lab", False) as service:
        assert path.stat().st_mode & 0o777 == 0o660
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(service.serve_forever, 0.05)
            try:
                assert "error" in review.request(path, "status uid=0")
                assert "error" in review.request(path, "status")
                with review.exclusive("lab"):
                    assert "active" in review.request(path, "status")["error"]
                review.main(args)
                assert '"idle"' in capsys.readouterr().out
                policy.write_text(f"lab {os.getuid()} reviewer\n")
                with pytest.raises(SystemExit):
                    review.main(args + ["--close", "a" * 32])
                assert "access denied" in capsys.readouterr().err
                policy.write_text("")
                assert review.request(path, "status") == {"error": "access denied"}
            finally:
                service.shutdown()
                task.result()
    assert not path.exists()
    with pytest.raises(SystemExit):
        review.main(args)
    assert "unavailable" in capsys.readouterr().err


def test_unmapped_peer_is_denied(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(Path, "read_text", lambda self: str(os.getuid()))
    first, second = socket.socketpair()
    with first, second, pytest.raises(PermissionError):
        peer_uid(second)

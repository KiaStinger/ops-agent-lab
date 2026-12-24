"""Linux peer identity and per-project review permissions."""
import os
import re
import socket
import stat
import struct
from pathlib import Path

from approval_policy import Actor


def peer_uid(connection):
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
    uid = struct.unpack("iII", credentials)[1]
    # Linux substitutes this shared UID for unmapped peers across user namespaces.
    if uid == int(Path("/proc/sys/kernel/overflowuid").read_text()):
        raise PermissionError
    return uid


def grants_from(path):
    # A single open descriptor binds permission checks to the file we parse.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "r", encoding="ascii") as policy:
        meta = os.fstat(policy.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                or meta.st_mode & 0o077 or meta.st_size > 65536):
            raise PermissionError
        grants = {}
        for line in policy:
            fields = line.split()
            if len(fields) != 3:
                raise PermissionError
            scope, subject, role = fields
            key = scope, subject
            if (not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", scope)
                    or not re.fullmatch(r"0|[1-9][0-9]{0,9}", subject)
                    or role not in {"viewer", "reviewer", "requester", "approver"} or key in grants):
                raise PermissionError
            grants[key] = role
    return grants


def authorize(path, project, uid, closing):
    role = grants_from(path).get((project, str(uid)))
    if role not in {"viewer", "reviewer"} or (closing and role != "reviewer"):
        raise PermissionError
    return Actor(f"uid-{uid}", role)


def action_role(grants, project, uid, action):
    role = grants.get((project, str(uid)))
    allowed = {"propose": {"requester"}, "show": {"requester", "approver"},
               "approve": {"approver"}, "reject": {"approver"}}
    if role not in allowed.get(action, set()):
        raise PermissionError
    return role


def action_actor(path, project, uid, action, requester=None):
    grants = grants_from(path)
    role = action_role(grants, project, uid, action)
    actor = Actor(f"uid-{uid}", role)
    if action == "propose":
        return actor
    if not requester or not re.fullmatch(r"uid-[0-9]+", requester):
        raise PermissionError
    if role == "requester" and actor.subject != requester:
        raise PermissionError
    if action in {"approve", "reject"} and actor.subject == requester:
        raise PermissionError
    if action == "approve" and grants.get((project, requester[4:])) != "requester":
        raise PermissionError
    return actor


def execution_allowed(path, project, requester, peer):
    """Match the local runner and the one recorded approver against fresh grants."""
    if path is None or requester != f"uid-{os.getuid()}":
        return False
    if peer == requester or not re.fullmatch(r"uid-[0-9]+", peer):
        return False
    try:
        grants = grants_from(path)
    except (OSError, ValueError):
        return False
    return (grants.get((project, requester[4:])) == "requester"
            and grants.get((project, peer[4:])) == "approver")

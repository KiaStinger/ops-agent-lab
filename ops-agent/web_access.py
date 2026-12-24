"""Single-operator loopback policy and short-lived, single-use browser grants."""
import re
import secrets
import time


def valid_password(value):
    return re.fullmatch(r"[!-~]{24,128}", value) is not None


def authenticated(credentials, password, username="ops"):
    return (credentials is not None and credentials.username == username
            and valid_password(password)
            and secrets.compare_digest(credentials.password.encode(), password.encode()))


def local_origin(scope, headers, *, required):
    address, port = scope["server"]
    if address != "127.0.0.1" or scope["client"][0] != "127.0.0.1":
        return None
    suffix = "" if port == 80 else f":{port}"
    hosts = headers.getlist("host")
    if len(hosts) != 1 or hosts[0] not in {"localhost" + suffix, "127.0.0.1" + suffix}:
        return None
    expected = "http://" + hosts[0]
    origins = headers.getlist("origin")
    if (required or origins) and origins != [expected]:
        return None
    return expected


class Tickets:
    """Used on one ASGI event loop. Restarting the server discards all grants."""
    def __init__(self):
        self.pending = {}

    def issue(self, origin):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[1] > now}
        if len(self.pending) >= 64:
            return None
        ticket = secrets.token_urlsafe(32)
        self.pending[ticket] = (origin, now + 30)
        return ticket

    def consume(self, origin, protocols):
        if not origin or len(protocols) != 2 or protocols[0] != "ops-v1":
            return False
        saved = self.pending.pop(protocols[1], None)
        return saved is not None and saved[0] == origin and time.monotonic() < saved[1]

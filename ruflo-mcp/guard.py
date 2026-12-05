"""Access controls for the operator MCP endpoint, kept free of the MCP package so
they can be tested on their own (apex-forex-bot/tests/test_ruflo_guard.py).

The secret path segment in the connector URL stays, but a URL that leaks into a
proxy log should not be the only thing between a stranger and client records:

* transport_settings(): Host (DNS-rebinding) protection, on whenever the service
  knows its own hostname, and no browser Origin is allowed.
* bearer_ok() / TokenGate: an optional second credential, RUFLO_MCP_TOKEN, sent as
  `Authorization: Bearer <token>`. Opt-in, so the saved connector URL keeps working
  until the operator turns it on.
"""
import hmac


def _clean(value):
    return (value or "").strip().lower()


def allowed_hosts(env):
    """Hostnames this service answers to: RUFLO_ALLOWED_HOSTS (comma list) and the
    hostname Render assigns it."""
    hosts = {h for h in (_clean(x) for x in (env.get("RUFLO_ALLOWED_HOSTS") or "").split(",")) if h}
    render = _clean(env.get("RENDER_EXTERNAL_HOSTNAME"))
    if render:
        hosts.add(render)
    return sorted(hosts)


def transport_settings(env):
    """Keyword arguments for the MCP TransportSecuritySettings, or None when the
    service does not know its own host (then the caller keeps protection off and
    says so, rather than locking the connector out)."""
    hosts = allowed_hosts(env)
    if not hosts:
        return None
    patterns = []
    for h in hosts:
        patterns += [h, f"{h}:*"]
    patterns += ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    return {
        "enable_dns_rebinding_protection": True,
        "allowed_hosts": patterns,
        # MCP clients are servers and send no Origin. A browser does, on any
        # cross-site request, so an empty list refuses exactly the browsers.
        "allowed_origins": [],
    }


def bearer_ok(header_value, token):
    """True when no token is configured, or the header is `Bearer <token>`."""
    if not token:
        return True
    if not isinstance(header_value, str):
        return False
    parts = header_value.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    return hmac.compare_digest(parts[1].encode("utf-8"), token.encode("utf-8"))


_OPEN_PATHS = ("/", "/healthz")


class TokenGate:
    """ASGI wrapper: refuse a request without the bearer token. The root and
    /healthz stay open for Render's health check."""

    def __init__(self, app, token):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") not in _OPEN_PATHS:
            supplied = None
            for k, v in scope.get("headers") or []:
                if k.lower() == b"authorization":
                    supplied = v.decode("latin-1")
                    break
            if not bearer_ok(supplied, self.token):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain"),
                                        (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await self.app(scope, receive, send)

"""F-11: the operator MCP endpoint was guarded only by a secret in the URL path.

The path secret stays (changing it would break the saved connector URL), but it
is no longer the only control:

* DNS-rebinding / Host protection is ON whenever the service knows its own host
  (RENDER_EXTERNAL_HOSTNAME, or RUFLO_ALLOWED_HOSTS), and browsers' Origin
  header is refused, so a web page cannot talk to the endpoint through a rebound
  name or a cross-site fetch.
* An optional second credential, RUFLO_MCP_TOKEN, sent as a Bearer header. When
  it is set, a request without it is refused even if the path is right, so a URL
  that leaked into a proxy log is not enough on its own.
* The secret path is never written to the server's own access log.

The logic lives in ruflo-mcp/guard.py with no MCP dependency, so it can be tested
here. The wiring in server.py is checked at source level.

Run: python3 tests/test_ruflo_guard.py
"""
import asyncio
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUFLO = os.path.join(os.path.dirname(ROOT), "ruflo-mcp")
spec = importlib.util.spec_from_file_location("ruflo_guard", os.path.join(RUFLO, "guard.py"))
G = importlib.util.module_from_spec(spec)
spec.loader.exec_module(G)

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' — ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


print("\n[hosts] rebinding protection follows the host the service knows")
s = G.transport_settings({"RENDER_EXTERNAL_HOSTNAME": "ruflo-mcp.onrender.com"})
check("protection is on when Render names the host", s and s["enable_dns_rebinding_protection"] is True, str(s))
check("the Render host is allowed, with and without a port",
      s and "ruflo-mcp.onrender.com" in s["allowed_hosts"] and "ruflo-mcp.onrender.com:*" in s["allowed_hosts"], str(s))
check("a browser Origin is refused (the list is empty)", s and s["allowed_origins"] == [], str(s))
check("an attacker's host is not in the list", s and "evil.example" not in s["allowed_hosts"])
s2 = G.transport_settings({"RUFLO_ALLOWED_HOSTS": " A.example , b.example ,,"})
check("extra hosts come from RUFLO_ALLOWED_HOSTS, trimmed and lower-cased",
      s2 and {"a.example", "b.example"} <= set(s2["allowed_hosts"]), str(s2))
check("with no known host the settings are None (the caller keeps it off and warns)",
      G.transport_settings({}) is None)

print("\n[token] an optional second credential")
check("no token configured means no extra check", G.bearer_ok(None, "") is True)
check("the right bearer passes", G.bearer_ok("Bearer s3cret-token-value", "s3cret-token-value") is True)
for bad in (None, "", "s3cret-token-value", "Bearer wrong", "bearer s3cret-token-value x", "Basic czNjcmV0"):
    check(f"{bad!r} is refused when a token is configured", G.bearer_ok(bad, "s3cret-token-value") is False)

print("\n[middleware] the token gate wraps the app, not the health check")
calls = []


async def inner(scope, receive, send):
    calls.append(scope["path"])
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def run(path, headers):
    sent = []

    async def send(msg):
        sent.append(msg)

    async def receive():
        return {"type": "http.request"}

    scope = {"type": "http", "path": path, "headers": [(k.encode(), v.encode()) for k, v in headers]}
    asyncio.run(G.TokenGate(inner, "tok-123456")(scope, receive, send))
    return sent[0]["status"]


calls.clear()
check("no header: 401 and the app is never reached", run("/secret/mcp", []) == 401 and not calls)
check("wrong header: 401", run("/secret/mcp", [("authorization", "Bearer nope")]) == 401)
check("right header: reaches the app", run("/secret/mcp", [("authorization", "Bearer tok-123456")]) == 200 and calls == ["/secret/mcp"])
calls.clear()
check("the health check needs no token", run("/healthz", []) == 200 and calls == ["/healthz"])

print("\n[wiring] server.py uses all three")
src = open(os.path.join(RUFLO, "server.py"), encoding="utf-8").read()
# Off is allowed in exactly one place: the fallback for a service that cannot
# name its own host, which warns instead of locking the connector out.
check("rebinding protection is off only in the no-known-host fallback",
      src.count("enable_dns_rebinding_protection=False") == 1
      and "if _TRANSPORT is None" in src
      and src.index("enable_dns_rebinding_protection=False") > src.index("if _TRANSPORT is None"))
check("server.py builds the settings through guard.transport_settings", "transport_settings(" in src)
check("the token gate is applied when RUFLO_MCP_TOKEN is set", "TokenGate(" in src and "RUFLO_MCP_TOKEN" in src)
check("uvicorn's access log (which prints the secret path) is off", "access_log=False" in src)

print()
if _fails:
    print(f"{len(_fails)} check(s) failed:")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("ALL TESTS PASSED")

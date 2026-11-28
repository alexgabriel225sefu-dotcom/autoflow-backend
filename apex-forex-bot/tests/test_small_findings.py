"""Low-severity scan findings that live in the platform API: F-9 and F-10.

F-9   POST /api/v1/waitlist answered "added" for a new address and "already" for
      one on the list, so anyone could ask whether a given person had signed up.
      A first sign-up still gets the confirmation mail; a repeat does not, and
      both now get the same public answer.
F-10  The threaded HTTP server had no socket timeout, so one client that opens a
      connection and sends nothing pins a worker thread for as long as it likes;
      and two 400 paths (risk guard, journal notes) returned the raw exception
      text while every other path goes through safe_errors.

Run: python3 tests/test_small_findings.py
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-small-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["RATE_LIMIT_STORE"] = "memory"
os.environ["SUPABASE_URL"] = "https://stub.supabase.co"
os.environ["SUPABASE_ANON_KEY"] = "anon"
from cryptography.fernet import Fernet  # noqa: E402
os.environ["TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()

from apex.platform import api as API                    # noqa: E402
from apex.platform import waitlist as W                 # noqa: E402
import platform_server as PS                            # noqa: E402

for _var in ("RESEND_API_KEY", "A4T_WAITLIST_FROM_EMAIL", "A4T_WAITLIST_REPLY_TO"):
    os.environ.pop(_var, None)

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' — ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


def post(email, ip):
    return API._handle("POST", "/api/v1/waitlist", headers={},
                       body=json.dumps({"email": email}), client_key=ip)


print("\n[F-9] a stranger cannot ask whether an address is on the list")
st1, b1 = post("oracle@example.com", "203.0.113.10")
st2, b2 = post("oracle@example.com", "203.0.113.11")
check("a new address and a repeat are both 200", st1 == 200 and st2 == 200, f"{st1} {st2}")
check("and the two answers are identical", b1 == b2, json.dumps([b1, b2]))
check("neither says 'already'", "already" not in json.dumps([b1, b2]), json.dumps([b1, b2]))
check("neither carries the address", "oracle@example.com" not in json.dumps([b1, b2]))
check("the internal outcome still tells the two apart (it is not lost)",
      W.join("oracle@example.com")["status"] == "already")
check("public_result never reports 'already'",
      W.public_result({"status": "already"}) == W.public_result({"status": "added"}))

print("\n[F-10] a silent client cannot hold a worker thread")
check("the handler has a socket timeout between 5 and 120 s",
      isinstance(PS.Handler.timeout, (int, float)) and 5 <= PS.Handler.timeout <= 120,
      str(PS.Handler.timeout))

real_timeout = PS.Handler.timeout
PS.Handler.timeout = 1
srv = PS.build_server(port=0)
check("a test server could be created", srv is not None)
if srv is not None:
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        s.sendall(b"POST /api/v1/waitlist HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n{")
        started = time.time()
        try:
            data = s.recv(4096)          # b"" or an error body once the server gives up
            closed = True
        except socket.timeout:
            data, closed = b"", False
        elapsed = time.time() - started
        check("the server drops a client that stalls mid-request", closed and elapsed < 6,
              f"closed={closed} after {elapsed:.1f}s")
        s.close()
    finally:
        srv.shutdown()
        srv.server_close()
PS.Handler.timeout = real_timeout

print("\n[F-10] 400 paths do not echo raw exception text")
src = open(os.path.join(ROOT, "apex", "platform", "api.py"), encoding="utf-8").read()
check("no BAD_REQUEST answer is built from str(e)",
      'return _err(400, "BAD_REQUEST", str(e))' not in src)

print()
if _fails:
    print(f"{len(_fails)} check(s) failed:")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("ALL TESTS PASSED")

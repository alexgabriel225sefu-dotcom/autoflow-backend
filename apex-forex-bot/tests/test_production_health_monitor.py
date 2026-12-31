"""Production monitor contract tests.

Run: python tests/test_production_health_monitor.py
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "check_production_health.py")
spec = importlib.util.spec_from_file_location("check_production_health", SCRIPT)
M = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = M
spec.loader.exec_module(M)

fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        fails.append(name)
        print(f"  FAIL {name} {detail}")


print("\n[1] readiness alerts name the failing checks")
M.fetch = lambda url: (503, '{"ok": false, "status": "fail", "release": {"commit": "abc123"}, "checks": [{"name": "supabase", "status": "fail", "message": "missing"}, {"name": "billing", "status": "skipped", "message": "off"}]}', None)
r = M.check_readyz()
check("readyz failure is not flattened", r.ok is False)
check("the alert names supabase", "supabase" in r.message, r.message)
check("the failing check detail is carried", r.detail["failedChecks"][0]["name"] == "supabase", r.detail)

print("\n[2] release commit drift fails the API checks")
M.EXPECTED_API_COMMIT = "wanted"
M.fetch = lambda url: (200, '{"ok": true, "status": "ok", "release": {"commit": "other123"}, "checks": []}', None)
r = M.check_readyz()
check("readyz detects the wrong deployed commit", r.ok is False and "expected wanted" in r.message, r.message)

print("\n[3] liveness requires release.commit")
M.EXPECTED_API_COMMIT = ""
M.fetch = lambda url: (200, '{"ok": true, "status": "ok"}', None)
r = M.check_healthz()
check("healthz without release.commit fails", r.ok is False and "release.commit" in r.message, r.message)

print("\n[4] the web check is read-only and accepts the Apex home page")
M.fetch = lambda url: (200, '<html><title>Apex4Traders</title></html>', None)
r = M.check_web()
check("web home passes on HTTP 200 with Apex copy", r.ok is True, r.message)

print("\n[4b] a page served without its stylesheet is caught")
# THE FAILURE THIS COVERS. Both times the web service broke here it answered
# 200 with every word of copy present and no working stylesheet, so [4] above
# passes on exactly that page. The content check cannot see it; this can.
HOME = '<html><title>Apex4Traders</title>' \
       '<link rel="stylesheet" href="/_next/static/chunks/abc.css"></html>'

def _serve(home, css_status, css_body):
    def fetch(url):
        if url.endswith(".css"):
            return (css_status, css_body, None)
        return (200, home, None)
    return fetch

M.fetch = _serve(HOME, 200, ":root{--a4t-accent:#c81228}")
r = M.check_web_stylesheet()
check("a stylesheet carrying the app tokens passes", r.ok is True, r.message)

M.fetch = _serve(HOME, 200, ".someone-elses-build{color:red}")
r = M.check_web_stylesheet()
check("a stale chunk without the app tokens FAILS", r.ok is False, r.message)
check("and the alert says the page will render unstyled",
      "unstyled" in r.message, r.message)

M.fetch = _serve(HOME, 404, "")
r = M.check_web_stylesheet()
check("a stylesheet that 404s fails", r.ok is False, r.message)

M.fetch = _serve('<html><title>Apex4Traders</title></html>', 200, "")
r = M.check_web_stylesheet()
check("a page linking no stylesheet at all fails", r.ok is False, r.message)

# The build decides the order of the files. The monitor read only the first and
# reported a healthy site as broken on every run.
def _serve_many(*sheets):
    page = "<html><title>Apex4Traders</title>" + "".join(
        f'<link rel="stylesheet" href="/_next/static/chunks/{i}.css">'
        for i in range(len(sheets))) + "</html>"

    def fetch(url):
        if url.endswith(".css"):
            return (*sheets[int(url.rsplit("/", 1)[1][:-4])], None)
        return (200, page, None)
    return fetch


TOKENS = (200, ":root{--a4t-accent:#c81228}")
OTHER = (200, ".a{color:red}")
M.fetch = _serve_many(OTHER, TOKENS, OTHER)
r = M.check_web_stylesheet()
check("the tokens may be in any linked stylesheet", r.ok is True, r.message)
M.fetch = _serve_many(TOKENS, (404, ""))
r = M.check_web_stylesheet()
check("another stylesheet that 404s still fails", r.ok is False and "404" in r.message, r.message)
M.fetch = _serve_many(OTHER, (200, ".b{color:var(--a4t-accent)}"))
r = M.check_web_stylesheet()
check("using the token is not defining it", r.ok is False, r.message)

# One outage must not page twice. check_web already alerts when the home page
# is down; this one stands aside rather than repeating it.
M.fetch = lambda url: (503, "", None)
r = M.check_web_stylesheet()
check("it stands aside when the home page is already alerting",
      r.ok is True and r.detail.get("skipped") is True, r.message)

print("\n[4c] a paused auth backend is caught, because it was not")
# THE OUTAGE THIS COVERS, AND IT HAPPENED.
#
# The Supabase project the platform authenticates against was paused
# automatically for inactivity. Nobody could log in or create an account —
# and every check above passed, because authentication goes from the BROWSER
# straight to Supabase and never touches our API. No failed request on our
# services, nothing in our logs, and a monitor reporting green on a product
# that could not be used at all. That is worse than no monitor: it is a
# reason not to look.
_PROJ = "https://abcdefghijklmnopqrst.supabase.co"
_KEY = ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJyb2xlIjoiYW5vbiIsImlzcyI6InN1cGFiYXNlIn0."
        "not-a-real-signature")
_PAGE = (f'<html><title>Apex4Traders</title>'
         f'<script src="/_next/static/chunks/auth.js"></script></html>')
_CHUNK = f'const u="{_PROJ}",k="{_KEY}";'


def _serve_login(chunk=_CHUNK, page=_PAGE, page_status=200):
    def fetch(url):
        if url.endswith(".js"):
            return (200, chunk, None)
        return (page_status, page, None)
    return fetch


class _Resp:
    """Just enough of an HTTP response for urlopen's context manager."""

    def __init__(self, status, body):
        self.status, self._b = status, body.encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_seen_headers = {}


def _urlopen(ok_body='{"name":"GoTrue","version":"v2"}', status=200, raise_=None):
    def opener(req, timeout=None):
        _seen_headers.clear()
        _seen_headers.update({k.lower(): v for k, v in req.headers.items()})
        if raise_ is not None:
            raise raise_
        return _Resp(status, ok_body)
    return opener


_real_urlopen = M.urllib.request.urlopen
try:
    M.fetch = _serve_login()
    M.urllib.request.urlopen = _urlopen()
    r = M.check_auth()
    check("a reachable sign-in backend passes", r.ok is True, r.message)
    # THE BUG I WROTE MYSELF while diagnosing the outage: /auth/v1/health
    # answers 401 without this header, and a probe that omits it reads a
    # perfectly healthy project as "still down" forever.
    check("and the probe sends the apikey header",
          _seen_headers.get("Apikey".lower()) == _KEY,
          str(sorted(_seen_headers)))

    # The chunk that carries the project can be any script the page loads. It
    # was the tenth when the monitor gave up after eight.
    _many = "".join(f'<script src="/_next/static/chunks/{i}.js"></script>' for i in range(13))

    def _tenth(url):
        if url.endswith(".js"):
            return (200, _CHUNK if url.endswith("/9.js") else "const nothing=1;", None)
        return (200, f"<html>{_many}</html>", None)
    M.fetch = _tenth
    r = M.check_auth()
    check("the project is found in a late script", r.ok is True, r.message)
    M.fetch = _serve_login()

    # A PAUSED project answers 503. The message has to name the remedy,
    # because it is a restore of something we do not deploy.
    M.urllib.request.urlopen = _urlopen(
        raise_=M.urllib.error.HTTPError(_PROJ, 503, "paused", None, None))
    r = M.check_auth()
    check("a PAUSED project FAILS the monitor", r.ok is False, r.message)
    check("and the alert says to restore it",
          "restore" in r.message.lower(), r.message)
    check("and says nobody can sign in",
          "sign in" in r.message.lower(), r.message)

    # The other way sign-in dies: a build that carries no project at all.
    M.urllib.request.urlopen = _urlopen()
    M.fetch = _serve_login(chunk="const nothing=1;")
    r = M.check_auth()
    check("a build with no Supabase project FAILS", r.ok is False, r.message)

    # And a sign-in backend that answers but is not GoTrue is not a pass.
    M.fetch = _serve_login()
    M.urllib.request.urlopen = _urlopen(ok_body="<html>maintenance</html>")
    r = M.check_auth()
    check("an unidentified auth response FAILS", r.ok is False, r.message)
finally:
    M.urllib.request.urlopen = _real_urlopen

print("\n[4d] the auth check is in the list that actually runs")
# Writing the check and not calling it would reproduce the outage exactly.
M.fetch = lambda url: (200, '<html><title>Apex4Traders</title></html>', None)
check("run() includes the auth check",
      "check_auth" in open(SCRIPT, encoding="utf-8").read().split("def run(")[1],
      "a check nothing calls is a check that does not exist")

print("\n[5] the script has no service write verbs")
src = open(SCRIPT, encoding="utf-8").read().lower()
check("no POST/PUT/PATCH/DELETE request method is configured",
      all(verb not in src for verb in ('method="post"', 'method="put"', 'method="patch"', 'method="delete"')),
      "write verb found")

print("\n[6] watch mode is bounded and remains read-only")
check("watch interval has a ten-second floor", "max(10.0, args.interval)" in src,
      "watch interval is not clamped")
check("watch mode is documented in the CLI", "--watch" in src and "--interval" in src,
      "watch flags missing")
check("watch mode does not add authenticated or write routes",
      "Authorization".lower() not in src and "method=\"post\"" not in src,
      "unexpected credential or write path found")

if fails:
    print("FAILED:")
    for f in fails:
        print(" -", f)
    sys.exit(1)
print("All production monitor checks passed.")

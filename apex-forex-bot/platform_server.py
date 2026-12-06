"""Apex4Traders platform API — the entry point for the `apex4traders-api` service.

WHY THIS FILE EXISTS, AND WHY `main.py` COULD NOT BE USED

`main.py` used to start a chat poller, the per-user trading loops and the
operator dashboard. That entry is retired. Deploying it under a second name
would have started a second trading process, not a platform API. The
`/healthz`, `/readyz` and `/api/v1/*` routes belong here.

So this serves the platform surface and nothing else:

    GET  /healthz          process liveness, touches no dependency
    GET  /readyz           readiness, may touch dependencies
    *    /api/v1/*         the platform API
    OPTIONS any of those   CORS preflight
    everything else        404, as JSON

It starts no chat poller, no trading loop, no ownership lease and no
operator dashboard. `apex.bot` is never imported — asserted by
tests/test_platform_server.py, because "does not import the trading bot" is the
property that makes this safe to deploy and the easiest one to lose by accident.

TRANSPORT ONLY

Every decision — who the caller is, what they own, whether they are licensed,
whether anything may execute — is made in `apex/platform/api.py` and
`apex/platform/health.py`, both of which are transport-free and tested without a
socket. This module reads the request and writes the reply. It must stay that
way: a rule enforced here would be a rule the platform's own tests cannot see.

CORS, AND WHY IT IS REQUIRED RATHER THAN OPTIONAL

The web client runs on a different origin from this service and calls
`/api/v1/*` from the browser with an `Authorization: Bearer` header. That header
makes the request non-simple, so the browser sends an `OPTIONS` preflight first
and refuses the real request unless the reply allows the origin. Without the
headers below the deployed dashboard loads and then shows nothing but network
errors.

The allowed origin is configured, never reflected. Echoing back whatever
`Origin` the caller sent would let any site on the internet make authenticated
requests with a victim's bearer token. A4T_ALLOWED_ORIGIN holds the web
service's URL, one or more, comma-separated; an origin that is not on the list
gets no CORS header at all and the browser blocks it. Credentials are not
allowed, because this API authenticates with a bearer token and never a cookie.

Run: PORT=8080 python -u platform_server.py
"""
import json
import os
import signal
import sys
import threading
import time
from urllib.parse import quote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Before anything can print. Installing the redactor after the first line of
# output leaves exactly the line that carried a credential.
from apex import redact                                          # noqa: E402

redact.install()

from apex import http_security                                   # noqa: E402
from apex.brokers import mt5_bridge                                # noqa: E402
from apex.platform import api as platform_api                     # noqa: E402
from apex.platform import health as platform_health               # noqa: E402
from apex.platform import ratelimit                                # noqa: E402

# Render provides PORT. DASHBOARD_PORT is not read here on purpose: that
# variable belongs to the legacy bot's operator dashboard, and this service does
# not serve it.
PORT = int(os.getenv("PORT") or 8080)

_HEALTH_PATHS = ("/healthz", "/readyz")

# The ApexBridge EA's sync path. Plain text, not JSON, and not under
# platform_api.PREFIX — the EA parses nothing but a bare status code and
# "CMD=" lines, so wrapping this in the JSON envelope would break a client
# that cannot be told to change (see apex/brokers/mt5_bridge.py). The secret
# that picks which user this is travels in the body, never in the URL, so it
# cannot end up in a proxy access log or a Referer header. Imported, not
# redeclared, so this file and mt5_bridge can never silently disagree on it.
_MT5_SYNC_PATH = mt5_bridge.SYNC_PATH

# Methods the platform API dispatches. OPTIONS is handled here and never
# forwarded, since a preflight is a transport concern.
_METHODS = ("GET", "POST", "PATCH", "PUT", "DELETE")

MAX_BODY = 1_000_000


def allowed_origins():
    """The web origins permitted to call this API, exactly as configured.

    Read on every request rather than captured at import, so the list can be
    corrected in the dashboard and take effect on the next deploy without a
    code change — and so a test can set it.

    An empty list means no cross-origin caller is allowed. That is the right
    default for a service whose own health checks are same-origin: the failure
    is a dashboard that cannot reach its API, which is loud, rather than an API
    any site may call, which is silent.
    """
    raw = os.getenv("A4T_ALLOWED_ORIGIN") or ""
    return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]


def cors_headers(origin):
    """Headers to add for this Origin, or {} when it is not allowed.

    Never reflects an arbitrary origin. `Vary: Origin` is always sent when the
    decision depends on the origin, or a shared cache could hand one site's
    allow header to another.
    """
    if not origin:
        return {}
    if origin.rstrip("/") not in allowed_origins():
        return {"Vary": "Origin"}
    return {
        "Access-Control-Allow-Origin": origin.rstrip("/"),
        "Access-Control-Allow-Methods": ", ".join(_METHODS) + ", OPTIONS",
        # Exactly the two the client sends. Authorization is what makes the
        # request non-simple in the first place.
        "Access-Control-Allow-Headers": "Authorization, Content-Type",
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
        # No Access-Control-Allow-Credentials. This API reads a bearer token,
        # never a cookie, and allowing credentials would let a browser attach
        # one it holds for this origin.
    }


def web_url():
    """Where the web client lives, for the "go back and finish" link.

    Falls back to the first allowed origin, which is the same value in every
    deployment that works at all: A4T_ALLOWED_ORIGIN has to be the web app or
    the browser blocks every call it makes.
    """
    explicit = (os.getenv("A4T_WEB_URL") or "").strip().rstrip("/")
    if explicit:
        return explicit
    allowed = allowed_origins()
    return allowed[0] if allowed else ""


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def callback_page(status, payload):
    """The OAuth callback, rendered for a human instead of a machine.

    WHY THIS EXISTS

    cTrader redirects a person's BROWSER here. It used to answer with the same
    JSON an API client gets, so the first real connection ended with somebody
    staring at {"ok": true, "nonce": "...", "pendingOnly": true} on a phone,
    with no idea that the flow continues in another tab. They refreshed — the
    only thing the page invited — which re-ran the callback and produced
    STATE_REPLAYED, and the connection was unrecoverable.

    So: on success, say plainly that authorisation worked, that it is not
    finished, and give one button that goes back to the app carrying the nonce.
    On failure, say which failure in words, and offer the way to start again.

    The nonce travels in the URL and is not a credential. Completion also
    needs the one-time finish ticket delivered on this page. That ticket is
    absent from a different browser even when somebody forwards the authorize
    URL, so the parked broker token cannot be attached from that browser.
    """
    base = web_url()
    ok = bool(payload.get("ok"))
    nonce = (payload.get("nonce") or "") if ok else ""
    finish = (payload.get("finishToken") or "") if ok else ""
    err = payload.get("error") or {}
    diag = str(err.get("diagnosticId") or "")
    # Two contexts, two encodings, applied once each. The nonce goes into a
    # URL, so it is percent-encoded; the finished URL goes into an href, so it
    # is HTML-escaped below. Escaping for HTML first and then again for the
    # attribute produced "&amp;lt;" — safe, but wrong, and the test caught it.
    params = []
    if nonce:
        params.append("n=" + quote(nonce, safe=""))
    if finish:
        params.append("t=" + quote(finish, safe=""))
    link = f"{base}/connect" + (("?" + "&".join(params)) if params else "")

    if ok:
        title, tone = "Authorised", "ok"
        body = ("<p>cTrader has approved access. <strong>This is not the last "
                "step.</strong></p><p>Go back to Apex4Traders to choose the "
                "account and finish connecting.</p>")
        action = "Finish connecting"
    else:
        title, tone = "Not connected", "bad"
        # The reference id is shown because the alternative is a screenshot.
        # Asking somebody to photograph a failure means asking them to send
        # whatever else is on the screen, which on this page is a session.
        # Eight characters, safe to read aloud, and they find every line of
        # this attempt in the logs.
        body = (f"<p>{_esc(err.get('message') or 'The connection did not complete.')}"
                f"</p><p class=\"code\">{_esc(err.get('code') or 'ERROR')}</p>"
                + (f"<p class=\"ref\">Reference: {_esc(diag)}</p>" if diag else "")
                + "<p>Nothing has been linked. You can start again.</p>")
        action = "Back to Apex4Traders"

    button = (f'<a class="btn" href="{_esc(link)}">{action}</a>' if base
              else '<p>Return to the Apex4Traders tab in your browser.</p>')

    # A provider redirect is commonly opened as a short-lived popup on a
    # phone. Requiring a tap here leaves the flow stranded when that tab is
    # closed by the browser or the user returns to the original tab. The
    # nonce and finish ticket are both one-time/short-lived hand-off values;
    # redirecting them to the app lets it complete through the authenticated
    # POST while preserving the browser-binding check. The visible link is
    # retained as a fallback for browsers that disable meta refresh.
    refresh = (f'<meta http-equiv="refresh" content="0;url={_esc(link)}">'
               if ok and base and link else "")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{refresh}
<title>{title} — Apex4Traders</title>
<style>
 :root{{color-scheme:dark}}
 /* The site's own palette (web/src/app/globals.css): near-black page, graphite
    card, a cream pill for the action. This page was navy with a teal button,
    which read as another product in the middle of connecting a broker. */
 body{{margin:0;min-height:100vh;display:flex;align-items:center;
   justify-content:center;background:#08080A;color:#F7F6F2;
   font:16px/1.55 Poppins,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
   padding:24px}}
 .card{{max-width:26rem;width:100%;background:#131317;border:1px solid #2A2A31;
   border-radius:14px;padding:28px}}
 h1{{font-size:1.35rem;margin:0 0 14px;font-weight:600}}
 h1::before{{content:"";display:inline-block;width:10px;height:10px;
   border-radius:50%;margin-right:10px;vertical-align:middle}}
 .ok h1::before{{background:#18A35C}} .bad h1::before{{background:#FF9484}}
 p{{margin:0 0 12px;color:#A9A7A0}} strong{{color:#F7F6F2}}
 .code{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.85rem;
   color:#FF9484}}
 .ref{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.85rem;
   color:#8D8B84;user-select:all}}
 .btn{{display:block;margin-top:20px;padding:14px 18px;border-radius:999px;
   background:#F7F6F2;color:#111113;text-decoration:none;font-weight:600;
   text-align:center}}
 .btn:hover{{background:#FFFFFF}}
</style></head>
<body><div class="card {tone}"><h1>{title}</h1>{body}{button}</div></body></html>"""


class Handler(BaseHTTPRequestHandler):
    # Identifies the service in logs without naming a version, which would be a
    # free hint about which advisories apply.
    server_version = "apex4traders-api"
    sys_version = ""

    # Socket timeout in seconds. Without one, a client that opens a connection
    # and sends nothing (or a Content-Length it never fills) holds a worker
    # thread for as long as it likes. The stdlib applies this to every read and
    # write on the connection and closes it when it expires; no handler here
    # waits on a client for anywhere near this long.
    timeout = 30

    def log_message(self, *args):
        """Silenced. The default logs the request line, and a query string can
        carry a token; everything worth keeping is logged by the API itself."""

    # ── replies ──────────────────────────────────────────────────────────────
    def _send(self, status, payload, extra=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # None of this is cacheable: it is per-caller and, for readiness, the
        # whole point is that it is current.
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _wants_html(self):
        """True when this looks like a browser navigation rather than fetch().

        `Accept: text/html` is sent by a navigation and not by the client's
        fetch() calls, which ask for JSON. A missing Accept is treated as a
        machine, because an API client that forgets the header should still get
        JSON rather than a page.
        """
        try:
            return "text/html" in (self.headers.get("Accept") or "").lower()
        except Exception:
            return False

    def _send_html(self, status, html):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # This page renders a nonce and an error message and loads nothing.
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _origin(self):
        try:
            return (self.headers.get("Origin") or "").strip()
        except Exception:
            return ""

    # ── routes ───────────────────────────────────────────────────────────────
    def _health(self):
        """True when this was a health request and it has been answered."""
        path = (self.path or "").split("?", 1)[0]
        if path not in _HEALTH_PATHS:
            return False
        status, payload = (platform_health.live() if path == "/healthz"
                           else platform_health.ready())
        # No CORS on the probes. What probes them holds no origin, and the
        # readiness payload names which dependency is unhealthy — not something
        # to make readable from an arbitrary web page.
        self._send(status, payload)
        return True

    def _api(self):
        """True when this was an /api/v1/ request and it has been answered."""
        if not (self.path or "").startswith(platform_api.PREFIX):
            return False
        raw = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if 0 < length <= MAX_BODY:
                raw = self.rfile.read(length)
            elif length > MAX_BODY:
                self._send(413, {"ok": False, "error": {
                    "code": "BODY_TOO_LARGE",
                    "message": "Request body is too large."}},
                    cors_headers(self._origin()))
                return True
        except Exception:
            raw = None

        # Only these two headers are forwarded, matching the mount in
        # apex/bot.py. No cookies: this API authenticates with a bearer token,
        # and a session cookie must never be able to stand in for one.
        out = platform_api.handle(
            self.command, self.path,
            {"Authorization": self.headers.get("Authorization") or "",
             "Stripe-Signature": self.headers.get("Stripe-Signature") or ""},
            raw,
            client_key=http_security.client_key(self))
        if out is None:
            self._send(404, {"ok": False, "error": {
                "code": "NOT_FOUND", "message": "No such endpoint."}},
                cors_headers(self._origin()))
            return True
        status, payload = out

        # The OAuth callback is the one route a PERSON'S BROWSER is redirected
        # to by a third party, so it is the one route that answers in HTML when
        # a browser asks. Everything else here is called by our own client with
        # fetch(), which wants JSON. Content negotiation is a transport
        # decision, and the page is built from the API's own answer — no rule
        # is enforced here that api.py does not already enforce.
        if self._wants_html() and self.path.split("?", 1)[0].rstrip("/").endswith(
                "/ctrader/callback"):
            self._send_html(status, callback_page(status, payload))
            return True

        self._send(status, payload, cors_headers(self._origin()))
        return True

    def _mt5_sync(self):
        """True when this was the MT5 EA sync and it has been answered.

        Plain text in, plain text out, same status-code-only contract the EA
        already speaks to apex/brokers/mtbridge.py's retired endpoint — no
        change needed to mt5/ApexBridge.mq5. Which user this is comes from
        the SECRET line in the body, resolved by mt5_bridge.handle_sync; a
        bad or unknown secret is a 403, same shape as any other auth refusal
        here, never a stack trace or a 500.

        Defined after _api, not between _health and _api: the latter span is
        asserted elsewhere (tests/test_platform_health.py) to never read a
        request header, and this method reads Content-Length on purpose.
        """
        path = (self.path or "").split("?", 1)[0]
        if path != _MT5_SYNC_PATH or self.command != "POST":
            return False
        raw = b""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if 0 < length <= MAX_BODY:
                raw = self.rfile.read(length)
        except Exception:
            raw = b""
        try:
            body = raw.decode("utf-8", errors="replace")
        except Exception:
            body = ""
        # Rate-limited before handle_sync does any work: unmetered, this
        # route was a bearer-secret-authenticated endpoint that bypassed the
        # platform limiter entirely — a holder of one secret, or a flood of
        # invented ones, could send unbounded 1 MB requests, each parsed and
        # stored, with ACK lines free to remove queued commands as fast as
        # they arrived. Found in Codex's review of commit a38a1e3.
        try:
            fields, records = mt5_bridge.parse_sync(body)
            invalid = False
        except mt5_bridge.InvalidSync:
            fields, records = {}, []
            invalid = True
        allowed, _bucket, retry_after = ratelimit.check_mt5_sync(
            fields.get("SECRET"), client_key=http_security.client_key(self))
        if not allowed:
            out = f"ERR=rate_limited|{int(retry_after)}".encode("utf-8")
            self.send_response(429)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Retry-After", str(int(retry_after)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(out)
            return True
        try:
            if invalid:
                status, text = 400, "ERR=duplicate_field"
            else:
                status, text = mt5_bridge.handle_parsed_sync(fields, records)
        except Exception as e:                               # noqa: BLE001
            print(f"[API] unhandled {type(e).__name__} on MT5 sync")
            status, text = 500, "ERR=internal"
        out = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(out)
        return True

    def _dispatch(self):
        if self._health():
            return
        if self._mt5_sync():
            return
        if self._api():
            return
        self._send(404, {"ok": False, "error": {
            "code": "NOT_FOUND", "message": "No such endpoint."}},
            cors_headers(self._origin()))

    def do_OPTIONS(self):
        """CORS preflight. 204 with the headers, or 403 without them.

        A preflight is answered for the paths this service serves and refused
        for everything else, so a probe cannot use OPTIONS to discover routes.
        """
        path = (self.path or "").split("?", 1)[0]
        known = path in _HEALTH_PATHS or path.startswith(platform_api.PREFIX)
        headers = cors_headers(self._origin())
        if not known or "Access-Control-Allow-Origin" not in headers:
            self._send(403, {"ok": False, "error": {
                "code": "ORIGIN_NOT_ALLOWED",
                "message": "This origin is not permitted."}}, headers)
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_PATCH(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()


def build_server(port=None):
    """ThreadingHTTPServer, for the reason bot.py uses one.

    The plain HTTPServer handles one request at a time, so a slow broker read
    would block the health probe behind it and the platform would restart a
    container that was merely busy.
    """
    return ThreadingHTTPServer(("0.0.0.0", PORT if port is None else port),
                               Handler)


def _start_broker_probe():
    """Log, once at boot, whether THIS host can reach the broker at all.

    /readyz cannot answer this. Its cTrader check verifies that CTRADER_*
    variables are set, which is a different claim: a service can be perfectly
    configured and sit on a network that does not permit outbound TCP 5035, and
    the first sign would be a client whose account will not connect. cTrader
    Open API is protobuf over TLS on 5035, not HTTPS, and plenty of networks
    allow 443 and nothing else.

    IN A THREAD, because the probe can take seconds and the platform must bind
    $PORT promptly — a start-up that stalls fails the health check and the
    container is replaced. NEVER blocks and never raises: a diagnostic that can
    take the process down is worse than no diagnostic.

    Credential-free, one connection, closed before any application message.
    Set A4T_SKIP_BROKER_PROBE=1 to turn it off.
    """
    if (os.getenv("A4T_SKIP_BROKER_PROBE") or "").strip().lower() in (
            "1", "true", "yes", "on"):
        print("[API] broker reachability probe skipped "
              "(A4T_SKIP_BROKER_PROBE)")
        return

    def run():
        try:
            sys.path.insert(0, os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "scripts"))
            import check_ctrader_tls as chk
            r = chk.probe(env="demo", timeout=8.0)
        except Exception as e:                               # noqa: BLE001
            print(f"[API] broker reachability probe could not run "
                  f"({type(e).__name__}) — this is the probe failing, not the "
                  f"broker")
            return
        if r["ok"]:
            print(f"[API] broker reachable: {r['detail']}")
        else:
            print(f"[API] BROKER NOT REACHABLE at the {r['stage']} stage: "
                  f"{r['detail']}")
            print("[API] clients will not be able to connect a cTrader "
                  "account from this host. This is infrastructure, not "
                  "configuration — /readyz cannot see it.")

    threading.Thread(target=run, name="broker-probe", daemon=True).start()


# How often the supervisor re-checks that every loop which should be running
# actually is. The engine's own watchdog uses 180s and the reasoning is the
# same: long enough to cost nothing, short enough that a client does not sit
# through a long outage they cannot see.
_SUPERVISE_INTERVAL_S = int(os.getenv("A4T_SUPERVISE_INTERVAL_S") or 180)

# THE DEPLOY HANDOFF. For the seconds a deploy overlaps two containers, the
# incoming one finds every loop's lease still held by the retiring one and
# correctly refuses to start a second owner. It used to then sleep a whole
# supervisor interval, so every deploy left every client unattended for about
# three minutes after the old container had already let go. While any loop is
# waiting behind another instance, the wait below checks the lease every
# `_HANDOFF_POLL_S` (one cheap read per waiting user) and revives the loop once
# it is free, after `_HANDOFF_SETTLE_S` more seconds so a tick the retiring
# container was already inside has finished. The atomic lease claim in the
# engine is still the only thing that grants ownership: this decides WHEN to
# ask, never WHETHER an owner is allowed.
_HANDOFF_POLL_S = float(os.getenv("A4T_HANDOFF_POLL_S") or 3)
_HANDOFF_SETTLE_S = float(os.getenv("A4T_HANDOFF_SETTLE_S") or 5)


def _supervise_wait(interval_s, *, auto, own, clock=time.monotonic,
                    sleep=time.sleep, poll_s=None, settle_s=None):
    """Wait out one supervisor interval, taking over released loops early.

    With nothing waiting behind another instance this is a plain sleep. With
    something waiting, it polls those users' leases and revives each as soon as
    its lease is free. It returns when the interval is over, whatever happened.
    """
    poll_s = _HANDOFF_POLL_S if poll_s is None else poll_s
    settle_s = _HANDOFF_SETTLE_S if settle_s is None else settle_s
    end = clock() + interval_s
    if not auto.handoff_waiting():
        sleep(interval_s)
        return
    while clock() < end:
        sleep(max(0.0, min(poll_s, end - clock())))
        waiting = auto.handoff_waiting()
        if not waiting:
            sleep(max(0.0, end - clock()))
            return
        # Only a lease the store CONFIRMS is gone (or ours) counts. A store
        # that cannot be asked is not "free": the normal supervisor cycle still
        # runs, but this fast path must not guess.
        _ready = (own.LEASE_FREE, own.LEASE_OURS)
        free = [u for u in waiting if own.lease_state(u) in _ready]
        if not free:
            continue
        sleep(settle_s)
        # Still free after the settle? A lease that came back was taken by
        # someone else in the meantime, and that is not ours to contest.
        free = [u for u in free if own.lease_state(u) in _ready]
        if not free:
            continue
        try:
            alive, revived = auto.supervise(only=free)
            print(f"[API] handoff: {len(free)} lease(s) released by the "
                  f"retiring instance, {revived} loop(s) taken over")
        except Exception as e:                               # noqa: BLE001
            print(f"[API] handoff retry failed: {type(e).__name__}: {e}")


def _supervise_platform_loops():
    """Keep platform automation running across restarts. Nothing did this.

    `automation.start` runs the engine loop as a DAEMON THREAD in this
    process. The process dies, the thread dies — and the record still says
    RUNNING, so the dashboard reports RUNNING over a loop that is gone. A
    client pressed Start and stopped trading at the next deploy, untold.

    The engine's own cure, `start_all` + `start_watchdog`, is called only from
    `apex/bot.py`, which is not deployed. This server called neither.

    THE REVIVAL IS NOT DONE HERE, AND THAT IS THE POINT

    The first version of this called `user_loop.start` directly from a thread
    in this file, and `tests/test_platform_server.py` refused it. That guard
    was right for a better reason than style: going straight to the engine
    skips `automation._preflight`, which is where the licence, the rule, the
    connection and the mode the BROKER confirms are checked. A weekend is
    long enough for a trial to lapse or an account to change; a loop revived
    without re-asking would be the one trading loop in this product running on
    nobody's authority.

    So this file owns the SCHEDULE and `apex.platform.automation` owns the
    DECISION — which is the same split every other control in the platform
    already has.
    """
    def _run():
        from apex.platform import automation as _auto
        from apex import ownership as _own
        # On boot first: the restart that killed the loops is the event this
        # is here for.
        try:
            alive, revived = _auto.supervise()
            print(f"[API] automation supervisor: {alive} alive, "
                  f"{revived} revived")
        except Exception as e:                               # noqa: BLE001
            print(f"[API] supervisor failed on boot: {type(e).__name__}: {e}")
        # A HEARTBEAT, BECAUSE SILENCE WAS AMBIGUOUS AND THAT IS THE BUG
        # THIS WHOLE FILE KEEPS RE-LEARNING.
        #
        # The first version printed only on boot and when it revived
        # something, so a healthy cycle said nothing — and from the logs a
        # supervisor quietly working looked exactly like a supervisor that had
        # died, which is the ambiguity it exists to remove. Every
        # `_HEARTBEAT_EVERY` cycles it states what it found even when that is
        # "everything is fine", so the absence of the line means something.
        _HEARTBEAT_EVERY = 10          # ~30 min at the default interval
        _cycle = 0
        while True:
            _supervise_wait(_SUPERVISE_INTERVAL_S, auto=_auto, own=_own)
            _cycle += 1
            try:
                alive, revived = _auto.supervise()
                if revived or _cycle % _HEARTBEAT_EVERY == 0:
                    print(f"[API] automation supervisor: {alive} alive, "
                          f"{revived} revived")
            except Exception as e:                           # noqa: BLE001
                # A supervisor that dies is worse than none, because the thing
                # it watched looks supervised.
                print(f"[API] supervisor cycle failed: {type(e).__name__}: {e}")

    threading.Thread(target=_run, name="loop-supervisor", daemon=True).start()


def _start_forward_watcher():
    """Start the platform's read-only bar-close forward-test observer."""
    try:
        from apex.platform import forward_watcher
        if forward_watcher.start():
            print("[API] forward-test watcher started (read-only)")
    except Exception as e:                              # noqa: BLE001
        # Forward testing is an analysis surface. Its failure must not stop
        # the API or change the automation supervisor's decision.
        print(f"[API] forward-test watcher could not start: {type(e).__name__}")


def _release_for_shutdown(budget_s=5.0):
    """Stop this process's trading loops and hand back their leases.

    Without this, every deploy left the retiring container's leases held for
    their full TTL: the incoming container correctly stood down behind them and
    nobody managed the open positions for ~12 minutes (seen on 22 and 23 Oct).

    ORDER MATTERS. Loops are suspended first so none starts a new tick, and the
    ownership flag is set before the leases are released so nothing re-takes
    them. Accounts are NOT marked inactive — the replacement's supervisor revives
    only accounts still marked active.

    Best effort and time-boxed: it returns after `budget_s` whatever happens.
    """
    result = {}

    def _work():
        try:
            from apex.platform import forward_watcher
            from apex import ownership as _own
            from apex import user_loop as _ul
            forward_watcher.stop(timeout=min(1.0, budget_s))
            result["suspended"] = _ul.suspend_all_for_shutdown()
            result["released"] = _own.begin_shutdown()
        except Exception as e:                               # noqa: BLE001
            print(f"[API] lease release on shutdown failed: {type(e).__name__}: {e}")

    t = threading.Thread(target=_work, daemon=True, name="shutdown-release")
    t.start()
    t.join(budget_s)
    if t.is_alive():
        print(f"[API] lease release did not finish within {budget_s:g}s — "
              f"leaving the rest to expire")
    else:
        print(f"[API] suspended {len(result.get('suspended') or [])} loop(s), "
              f"released {result.get('released')} lease(s)")
    return result


def _migrate_legacy_secrets():
    """Encrypt legacy plaintext broker secrets before anything can read them.

    Production reads fail closed, and this process revives trading loops
    before it accepts traffic. A loop revived against a still-plaintext token
    would treat that account as disconnected. The rewrite is idempotent and
    compare-and-swap. A failure must not take the API down: the next boot
    tries the leftover records again. The only line this emits is counts.
    """
    try:
        scripts = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import migrate_sensitive_records as migration
        migration.run_startup()
    except Exception as exc:                                 # noqa: BLE001
        print(f"[API] sensitive-record migration did not finish "
              f"({type(exc).__name__}) — continuing")


def main():
    origins = allowed_origins()
    print(f"[API] Apex4Traders platform API starting on :{PORT}")
    print(f"[API] routes: /healthz, /readyz, {platform_api.PREFIX}*")
    if origins:
        print(f"[API] cross-origin callers allowed: {len(origins)}")
    else:
        print("[API] ⚠️  A4T_ALLOWED_ORIGIN is not set — the browser will block "
              "every call from the web client. Set it to the web service's URL.")
    # Said plainly at boot, because "is live trading off" is the question an
    # operator should never have to read code to answer.
    from apex.platform import entitlement as _ent
    print(f"[API] live execution enabled: {_ent.live_execution_enabled()}")

    # Before the probe, the supervisor, and the socket. Each of those can
    # cause a broker-token read, and a legacy plaintext value is refused.
    _migrate_legacy_secrets()
    _start_broker_probe()
    _supervise_platform_loops()
    _start_forward_watcher()

    server = build_server()

    def _graceful(signum, _frame):
        print(f"[API] signal {signum} — shutting down")

        def _stop():
            # Hand the loops' leases back BEFORE the server stops, so the
            # replacement container takes over in seconds. Bounded: a store
            # that will not answer must not hold up shutdown.
            _release_for_shutdown()
            server.shutdown()

        threading.Thread(target=_stop, daemon=True).start()

    for _sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(_sig, _graceful)
        except Exception as e:
            print(f"[API] could not install handler for {_sig}: {e}")

    try:
        server.serve_forever()
    finally:
        server.server_close()
        print("[API] stopped")


if __name__ == "__main__":
    main()

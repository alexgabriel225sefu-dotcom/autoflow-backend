"""The Apex4Traders platform API. Transport-free on purpose.

`handle()` takes a method, a path, headers and a body, and returns a status
and a dict. It never touches a socket, so every endpoint below is tested
directly rather than through a server, and mounting it costs bot.py one line.

THE RULES EVERY ENDPOINT OBEYS, ENFORCED IN ONE PLACE

  authenticated   no route is reachable without a verified session
  owned           every read and write is scoped to the caller's user id by
                  the storage key itself (see store.py)
  licensed        anything that could lead to an order needs a live licence
  honest          a capability that is not wired yet answers 501 UNSUPPORTED.
                  It never answers 200 with an empty list, because an empty
                  list is a claim — "you have no positions" — and this
                  platform does not yet know whether that is true.

WHY REFUSALS CARRY A CODE

The UI has to say different sentences for "your licence expired", "confirm
your email" and "we could not reach the login service", and those sentences
lead to different buttons. A single 403 with prose would force the frontend to
match on English text.
"""

import contextvars
import json
import re
import time

from apex.platform import account_data as _acct
from apex.platform import conditions as _cond
from apex.platform import approvals as _appr
from apex.platform import automation as _auto
from apex.platform import billing as _billing
from apex.platform import broker_read as _read
from apex.platform import position_close as _close
from apex.platform import ctrader_link as _link
from apex.platform import mt5_link as _mt5link
from apex.platform import emergency as _emerg
from apex.platform import emergency_stop as _panic
from apex.platform import engine_config as _ecfg
from apex.platform import entitlement as _ent
from apex.platform import health as _health
from apex.platform import identity as _id
from apex.platform import journal_store as _jstore
from apex.platform import journal_notes as _jnotes
from apex.platform import notifications as _notify
from apex.platform import notification_delivery as _delivery
from apex.platform import performance_read as _perfread
from apex.platform import trades_read as _tradesread
from apex.platform import preview as _preview
from apex.platform import linklog as _log
from apex.platform import candle_coalesce as _candle_coalesce
from apex.platform import ratelimit as _rl
from apex.platform import licence as _lic
from apex.platform import live_gate as _live_gate
from apex.platform import plans as _plans
from apex.platform import referral as _referral
from apex.platform import ruledoc as _rd
from apex.platform import store as _store
from apex.platform import waitlist as _wait
from apex.platform.safe_errors import message as _safe_message
from apex import user_store as _ustore

PREFIX = "/api/v1/"

# Capabilities that arrive with the broker phase. Listed explicitly so the
# frontend can grey a button out instead of discovering a 404, and so that
# nothing here quietly returns a plausible empty answer in the meantime.
# Everything here is built. The map stays because the next capability to be
# wired will use it, and because an endpoint that answers 501 by design is
# better declared in one place than scattered through the dispatcher.
_NOT_YET = {}


def _err(status, code, message, **extra):
    # A key whose value is None is worse than an absent key: the UI would
    # render "diagnosticId: null" and a person would read it out.
    body = {"ok": False, "error": dict({"code": code, "message": message},
                                       **{k: v for k, v in extra.items()
                                          if v is not None})}
    return status, body


def _safe_error(exc):
    return _safe_message(exc)


def _ok(payload=None, **kw):
    return 200, dict({"ok": True}, **dict(payload or {}, **kw))


def _body(raw):
    if not raw:
        return {}
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(raw)
    except Exception:
        raise ValueError("the request body is not valid JSON")
    if not isinstance(parsed, dict):
        raise ValueError("the request body must be a JSON object")
    return parsed


def _start_trial_if_new(principal):
    """Begin the free demo trial the first time a confirmed account is seen.

    WHY IT IS HERE. There is no sign-up hook to hang this on — Supabase owns
    registration and the platform first learns of an account when it presents
    a token. `_authenticate` is the one place every authenticated request
    resolves a principal, so it is the only place that sees every client
    exactly once-or-more and never zero times.

    Without this the trial would exist in `plans.py` and be granted to nobody,
    and since demo automation now requires an ACTIVE licence, no client could
    start anything at all.

    Three properties make calling it on every request correct rather than
    merely cheap:

      * `plans.start_trial` is idempotent and NEVER extends an expiry, so a
        client who signs in on day thirteen still has one day left.
      * it refuses to write over any plan already on file, so a paying client
        is never downgraded to a trial by signing in.
      * UNVERIFIED addresses are skipped. Otherwise the fourteen days would
        start ticking while somebody who has not yet clicked a confirmation
        link cannot use the product, and they would arrive to a shorter trial
        than they were promised.

    A failure here never fails the request. The automation gate refuses later
    with a message that names the missing trial, which is a better outcome
    than a signed-in client seeing a 500 from a store hiccup.
    """
    if not getattr(principal, "email_verified", False):
        return
    try:
        _plans.start_trial(principal.user_id)
    except Exception as e:                                   # noqa: BLE001
        print(f"[API] could not start the demo trial for "
              f"{principal.user_id} ({type(e).__name__}) — the automation "
              f"gate will report it")


# The caller's network address for the request being handled, set by
# `_handle_limited`. A context variable rather than a parameter so the
# Supabase-lookup budget in `_authenticate` can see it without threading an
# argument through every route below.
_CLIENT_KEY = contextvars.ContextVar("a4t_client_key", default=None)
# The rate-limit key of the request being handled, for `_spend_broker_read`.
_RL_KEY = contextvars.ContextVar("a4t_rl_key", default=None)


def _spend_broker_read(user_id):
    """Spend the broker-data budget, but only when there is a broker to ask.

    `trades`, `symbols` and `trade/min-lot` reach cTrader only for a client who
    has linked an account. With nothing linked they answer from the platform's
    own store, and charging them the 30-a-minute broker budget made an
    unlinked client's ordinary page loads the thing that exhausted it. A store
    that cannot say whether an account is linked is not a "no": it is charged.
    Raises `ratelimit.Limited`, which `_handle_limited` turns into the 429.
    """
    try:
        linked = _link.is_platform_account(user_id)
    except Exception:                                   # noqa: BLE001
        linked = True
    key = _RL_KEY.get()
    if linked and key:
        _rl.charge("candles", key)


def _authenticate(headers, *, fresh=False, start_trial=True):
    token = _id.bearer_token((headers or {}).get("Authorization")
                             or (headers or {}).get("authorization"))
    if not token:
        raise _id.AuthFailed("this endpoint needs a signed-in session")
    # Every Supabase lookup (a cache miss) spends the caller's ADDRESS budget
    # first, so invented tokens cannot buy unlimited lookups. Rejected tokens
    # are also remembered briefly by identity's negative cache.
    client = _CLIENT_KEY.get()
    principal = _id.verify_token(
        token, fresh=fresh, before_remote=lambda: _rl.check_verify(client))
    if start_trial:
        _start_trial_if_new(principal)
    return principal


# ── routes ──────────────────────────────────────────────────────────────────
_NOTIFY_RE = re.compile(r"^notifications/([A-Za-z0-9_-]{1,64})/read$")
_JOURNAL_RE = re.compile(r"^journal/([A-Za-z0-9_-]{1,64})$")
_JOURNAL_NOTE_RE = re.compile(r"^journal/([A-Za-z0-9_-]{1,64})/note$")
_ACCOUNT_RE = re.compile(
    r"^accounts/([A-Za-z0-9_-]{1,64})(?:/(positions|orders|deals|candles))?$")
_POSITION_CLOSE_RE = re.compile(
    r"^accounts/([A-Za-z0-9_-]{1,64})/positions/([A-Za-z0-9_-]{1,64})/close$")
_RULE_RE = re.compile(r"^rules/([A-Za-z0-9_-]{1,64})$")
_RULE_ACTION_RE = re.compile(
    r"^rules/([A-Za-z0-9_-]{1,64})/(validate|activate|pause|resume|archive"
    r"|version|preview|revert)$")
_RULE_VERSIONS_RE = re.compile(r"^rules/([A-Za-z0-9_-]{1,64})/versions$")
_RULE_DIFF_RE = re.compile(r"^rules/([A-Za-z0-9_-]{1,64})/diff$")
_RULE_VERSION_RE = re.compile(
    r"^rules/([A-Za-z0-9_-]{1,64})/versions/(\d{1,9})$")


def _num(value, field):
    """A number from a query string, or a refusal. Never a silent default.

    A caller who writes ?limit=abc has a bug, and answering with the default
    50 hides it behind a page that looks right.
    """
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number, got {value!r}")


def _query(path):
    """The query string as a flat dict. Only the callback needs it."""
    from urllib.parse import parse_qs, urlparse
    return {k: v[0] for k, v in
            parse_qs(urlparse(path).query or "").items()}


def handle(method, path, headers=None, body=None, *, client_key=None):
    """Every request, with the broker-link ones written down.

    WHY THE LOGGING IS HERE AND NOT INSIDE

    `_handle` refuses from about twenty places — the rate limiter before
    dispatch, a dozen exception handlers after it — and a log line added to
    each is a log line that the next branch forgets. Wrapping the single exit
    means a refusal cannot escape unrecorded, which is the property that
    matters: the interesting failures are exactly the ones nobody thought to
    instrument.

    Only the cTrader routes are logged. This is a diagnostic for one flow, not
    an access log for the platform, and logging every route would bury the
    handful of lines that answer "what happened to this connection attempt".
    """
    # LAST RESORT, SO NO EXCEPTION CAN EVER PRODUCE A DEAD SOCKET.
    #
    # `_handle`'s clause list is long and still finite: it ended at
    # ValueError, and `emergency.Halted` — a RuntimeError — walked straight
    # past it. Neither transport guards the call either, so the failure mode
    # was not a 500 but NO RESPONSE: the connection closed with no status
    # line and every client read it as "Failed to fetch".
    #
    # A 500 is a bad answer. No answer is a worse one, because it is
    # indistinguishable from the network being down and tells the client to
    # go and check their wifi. This turns the whole class into one honest
    # refusal, and prints the real cause where an operator can find it.
    #
    # Deliberately does NOT swallow the None that means "this path is not
    # ours": that return value is how this module mounts inside another
    # server, and turning it into a 500 would answer for routes it does not
    # own.
    try:
        result = _handle(method, path, headers=headers, body=body,
                         client_key=client_key)
    except Exception as e:                                   # noqa: BLE001
        from apex import redact as _redact
        print(f"[API] unhandled {type(e).__name__} on "
              f"{(method or 'GET').upper()} {path}: {_redact.scrub(str(e))[:300]}")
        # Says nothing about whether the request took effect, because this
        # branch cannot know: the exception may have been raised after a
        # partial write. Claiming "nothing was changed" would be the exact
        # habit this codebase keeps paying for — a screen asserting a state
        # it has not verified. So it names what to check instead.
        return _err(500, "INTERNAL_ERROR",
                    "something went wrong on our side handling this "
                    "request, and we cannot tell whether it took effect. "
                    "Check the screen again before retrying. The fault is "
                    "ours and has been logged.")
    try:
        route = (path or "")[len(PREFIX):].split("?", 1)[0].strip("/")\
            if (path or "").startswith(PREFIX) else ""
        if route.startswith("ctrader/") and result:
            status, body_out = result
            err = (body_out or {}).get("error") or {}
            _log.event("api.response", method=(method or "GET").upper(),
                       route=route, status=status,
                       code=err.get("code"),
                       attempt=err.get("diagnosticId"),
                       retryAfterSec=err.get("retryAfterSec"))
    except Exception:  # noqa: BLE001
        pass
    return result


def _handle(method, path, headers=None, body=None, *, client_key=None):
    """(status, payload), or None when the path is not ours.

    Returning None rather than a 404 lets this mount inside an existing server
    whose other routes must keep working.

    Identical candle reads are answered here, before the limiter. A success a
    moment ago, or the same query already in flight, must not spend another
    unit of the 30-a-minute candles budget. Failures are not remembered, and
    every other route is counted exactly as before.
    """
    if not path or not path.startswith(PREFIX):
        return None
    return _candle_coalesce.coalesce(
        method, path, headers,
        lambda: _handle_limited(
            method, path, headers, body, client_key=client_key))


def _handle_limited(method, path, headers=None, body=None, *, client_key=None):
    """The request after the candle cache has had its say.

    `client_key` is the caller's network identity, supplied by the transport
    because only the transport knows it. It is used for rate limiting, and
    only as a fallback: an authenticated request is limited per user so one
    client behind a shared address cannot lock out another.
    """
    route = path[len(PREFIX):].split("?", 1)[0].strip("/")

    # Before anything else, including authentication. A limiter that runs
    # after the session is verified still pays for verifying the session, and
    # the endpoints worth protecting — candles against the broker's shared
    # historical budget, preview against the evaluator — are exactly the ones
    # a loop would reach.
    auth_header = ((headers or {}).get("Authorization")
                   or (headers or {}).get("authorization"))
    allowed, bucket, retry_after = _rl.check(
        method, route, client_key=client_key, auth_header=auth_header)
    if not allowed:
        return _rl.refusal(bucket, retry_after)
    method = (method or "GET").upper()
    ctx_token = _CLIENT_KEY.set(client_key)
    rl_token = _RL_KEY.set(_rl.key_for(client_key, auth_header))
    try:
        return _dispatch(method, route, headers or {}, body,
                         _query(path))
    except _rl.Limited as e:
        return _rl.refusal(e.bucket, e.retry_after)
    except _id.AuthFailed as e:
        return _err(401, "AUTH_REQUIRED", _safe_error(e))
    except _id.AuthUnavailable as e:
        # 503, never 401. The client's session may be perfectly good; it is
        # the platform that cannot check right now, and telling them their
        # login is invalid would be a lie that also hides the real fault.
        return _err(503, "AUTH_UNAVAILABLE", _safe_error(e))
    except _ustore.StoreUnavailable as e:
        # 503, never a 200 that says the account has nothing. The record may
        # be perfectly intact; it is the store that did not answer, and
        # rendering that as "no cTrader account is connected" tells the
        # account's owner a falsehood about their own account while hiding
        # the real fault. Same reasoning as AUTH_UNAVAILABLE above.
        return _err(503, "STORE_UNAVAILABLE", _safe_error(e))
    except _link.LinkConfigError as e:
        # The platform is misconfigured, which is not the client's fault and
        # must not read as one. 503, like every other "we cannot", never 400.
        return _err(503, e.code, _safe_error(e.detail),
                    diagnosticId=getattr(e, "attempt", None))
    except _link.LinkError as e:
        # diagnosticId is a keyed reference to the attempt, safe to show and
        # safe to quote: it identifies the attempt in the logs and reveals
        # neither the nonce it derives from nor who made it.
        #
        # ACCOUNT_LIMIT is the ONE place the broker signup link belongs, and
        # the reason is the client's state rather than convenience: this
        # refusal is raised because they just tried to add another real-money
        # account. Nobody else is asking. Putting the link on the dashboard,
        # in onboarding, or in the general referral state would show it to
        # every client including the ones who want one account — which reads
        # as a nudge to open accounts they do not need, and earns nothing.
        #
        # It arrives with its disclosure attached, because `broker_signup()`
        # is the only accessor and it returns the two together.
        signup = (_referral.broker_signup()
                  if e.code == "ACCOUNT_LIMIT" else None)
        return _err(400, e.code, _safe_error(e.detail),
                    diagnosticId=getattr(e, "attempt", None),
                    brokerSignup=signup)
    except _lic.LicenceRequired as e:
        return _err(402, "LICENCE_REQUIRED", _safe_error(e), licenceState=e.state)
    except _ent.NotEntitled as e:
        # A WITHDRAWN licence keeps the 402 the client already understands,
        # so support can withdraw access without the UI needing a new branch.
        # Everything else is a 409: the request was understood and the state
        # of the account refuses it, which is not a payment problem and must
        # not be rendered as one. Sending somebody to a checkout because their
        # broker session expired would be the worst possible answer.
        if e.code == "LICENCE_REVOKED":
            return _err(402, "LICENCE_REQUIRED", _safe_error(e), licenceState=e.state)
        return _err(409, e.code, _safe_error(e))
    except _auto.AutomationRefused as e:
        return _err(409, e.code, _safe_error(e.detail))
    except _emerg.Halted as e:
        # THE ONE REFUSAL THE CLIENT COULD NOT READ, AND IT IS THE MOST
        # IMPORTANT ONE IN THE PRODUCT.
        #
        # `Halted` is a RuntimeError and the clause list below ended at
        # ValueError, so a start refused by the emergency switch escaped
        # `_handle` entirely. Nothing above caught it either: `handle` called
        # `_handle` unguarded and both transports call `handle` unguarded, so
        # the socket closed with no status line and the browser showed
        # "Failed to fetch". An operator pulls the emergency stop and every
        # client sees a network error.
        #
        # 503, not 409. A halt is not a conflict with the request — the
        # request was fine and the service is deliberately stopped. That
        # distinction is what tells a client this is not theirs to fix.
        return _err(503, e.code, _safe_error(e), scope=e.scope)
    except _preview.PreviewRefused as e:
        # INSUFFICIENT_DATA is a 422: the request was understood and the data
        # to answer it was not there. A 400 would say the client malformed it.
        return _err(422 if e.code == "INSUFFICIENT_DATA" else 400,
                    e.code, _safe_error(e.detail))
    except _close.CloseRefused as e:
        return _err(e.status, e.code, _safe_error(e.detail))
    except _close.CloseUnknown as e:
        return _err(503, "CLOSE_UNKNOWN", _safe_error(e))
    except _notify.NotificationNotFound:
        return _err(404, "NOT_FOUND", "no such notification")
    except _jstore.JournalNotFound:
        return _err(404, "NOT_FOUND", "no such journal entry")
    except _store.NotFound:
        return _err(404, "NOT_FOUND", "no such rule")
    except _store.OwnershipViolation:
        # Only reachable through a key-construction bug. Loud, and never
        # rendered as a normal "not found".
        return _err(500, "OWNERSHIP_VIOLATION",
                    "a stored document failed its ownership check")
    except _rd.RuleDocInvalid as e:
        return _err(422, "RULE_INVALID", "this rule cannot be activated",
                    problems=e.problems)
    except _store.RuleLimitReached as e:
        # Before ValueError, which it subclasses: a 400 would tell the client
        # their request was malformed when it is their account that is full.
        return _err(409, "RULE_LIMIT_REACHED", _safe_error(e), limit=e.limit)
    except ValueError as e:
        return _err(400, "BAD_REQUEST", _safe_error(e))
    finally:
        _CLIENT_KEY.reset(ctx_token)
        _RL_KEY.reset(rl_token)


def _dispatch(method, route, headers, body, query=None):
    head = route.split("/", 1)[0]
    if head in _NOT_YET:
        _authenticate(headers)          # still refuse anonymous callers first
        return _err(501, "UNSUPPORTED",
                    f"{_NOT_YET[head]} is not connected yet",
                    capability=head)

    # ── cTrader linking ─────────────────────────────────────────────────
    # THE UNAUTHENTICATED ROUTES, ALL OF THEM, IN ONE PLACE
    #
    # Four, and no more. Kept together rather than discovered one at a time,
    # because "which routes need no session" is the first question an auditor
    # asks and the one a scattered answer gets wrong. This comment once
    # claimed there was only one while sitting directly above the second.
    #
    #   billing/webhook   the provider's server has no session. Safe by
    #                     signature: the body is acted on only when it
    #                     verifies against the webhook secret.
    #   waitlist          a visitor asking to be told when access opens has
    #                     no session by definition. The only WRITE of the
    #                     four: tight rate-limit bucket of its own, one
    #                     field stored, nothing returned.
    #   billing/offer     a visitor reading the price has no session, and the
    #                     price is the public fact on the page. Read-only,
    #                     and public_offer() carries no provider secret.
    #   ctrader/callback  cTrader redirects the client's BROWSER here, and a
    #                     browser arriving from a redirect carries no bearer
    #                     token. Safe because it finishes nothing: it parks
    #                     the code and hands back a nonce, and the link is
    #                     completed by the authenticated POST below, from a
    #                     session that must be the same user that began it.
    #
    # Everything else on this API calls _authenticate first.
    if route == "billing/webhook" and method == "POST":
        return _billing.handle_event(
            body if isinstance(body, (bytes, bytearray)) else (body or "").encode(),
            (headers or {}).get("Stripe-Signature")
            or (headers or {}).get("stripe-signature") or "")

    # The offer, readable without a session. A pricing page is seen by
    # visitors who have none, and the price is public by definition — it is
    # the thing on the page. public_offer() carries no provider secret.
    #
    # It exists so the UI never states a price of its own. billing.py keeps
    # the approved offer and offer_drift() reports when a deployment moves
    # off it; a price typed into a component would be a second source of
    # truth that no gate can see, which is the same mistake as a component
    # deciding for itself whether live execution is on.
    if route == "billing/offer" and method == "GET":
        return _ok(_billing.public_offer())

    # Early access. The fourth route that needs no session, and the only one
    # a stranger can WRITE through — so it is rate limited in its own tight
    # bucket, stores one field, and answers the same shape whatever happens,
    # carrying no address back.
    if route == "waitlist" and method == "POST":
        payload = _body(body) or {}
        try:
            outcome = _wait.join(payload.get("email"),
                                 source=payload.get("source"),
                                 platform=payload.get("platform"),
                                 broker=payload.get("broker"))
        except _wait.WaitlistError as e:
            status = 503 if e.code == "NOT_CONFIGURED" else 400
            return _err(status, e.code, _safe_error(e.detail))
        return _ok(_wait.public_result(outcome))

    if route == "billing/checkout" and method == "POST":
        p = _authenticate(headers, fresh=True)
        offer = _billing.public_offer()
        if (not _billing.checkout_enabled()
                or not _billing.authenticated_checkout_enabled()):
            return _err(503, "CHECKOUT_NOT_ENABLED",
                        "checkout is not enabled for this release",
                        offer=offer)
        # Purchase is A4T_CHECKOUT_ENABLED (and the authenticated gate).
        # Published legal terms are required for live trading, not for this
        # route. Stripe configuration is required as well: without a Payment
        # Link or a price id and secret key this is still not on sale.
        if not _billing.checkout_implemented():
            return _err(501, "CHECKOUT_NOT_IMPLEMENTED",
                        "Not on sale yet",
                        offer=offer)
        from apex.platform import stripe_checkout as _stripe
        try:
            started = _stripe.start_checkout(p, _body(body) or {})
        except _stripe.CheckoutError as e:
            return _err(e.status, e.code, _safe_error(e), offer=offer)
        return _ok(started, offer=offer)

    # The durable copy of the withdrawal waiver. Written before checkout
    # and completed when access is granted. Authenticated: it names the
    # account. It does not start a payment and does not change the gates.
    if route == "billing/purchase-confirmation":
        if method != "GET":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        p = _authenticate(headers)
        try:
            return _ok(_billing.purchase_confirmation_public(p.user_id))
        except Exception as exc:                             # noqa: BLE001
            print(f"[API] purchase confirmation could not be read "
                  f"({type(exc).__name__})")
            return _err(503, "STORE_UNAVAILABLE",
                        "the purchase confirmation could not be read")

    if route == "ctrader/callback" and method == "GET":
        return _ok(_link.handle_callback(query or {}), pendingOnly=True)

    if route.startswith("ctrader/"):
        action = route.split("/", 1)[1]
        if method != "POST" and action not in ("status",):
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        # Connecting a broker account and disconnecting one are both
        # irreversible from the client's point of view, so neither trusts a
        # cached session.
        p = _authenticate(headers, fresh=action in ("complete", "disconnect"))
        if action == "status":
            # Flat, exactly like GET accounts — which returns this same
            # payload and which the status strip reads correctly.
            #
            # This route used to wrap it as {"ctrader": {...}}, and five
            # client screens read `connected` off the top level, where it was
            # undefined and therefore falsy. Every one of them printed "no
            # cTrader account is connected" about an account that was
            # connected, while the strip — reading the flat route — showed
            # the account. Seen on 2026-10-02; the server answered 200 to all
            # nine calls, so nothing looked wrong anywhere but the screen.
            #
            # The convention this settles on: a READ answers the resource
            # flat; an ACTION (complete, select) answers {"ctrader": ...},
            # naming what its result changed.
            return _ok(_link.public_status(p.user_id))
        if action == "connect":
            _id.require_verified_email(p)
            return _ok(_link.begin(p.user_id))
        if action == "complete":
            _id.require_verified_email(p)
            data = _body(body) or {}
            nonce = data.get("nonce")
            proof = data.get("proof")
            if not isinstance(proof, str) or not proof:
                return _err(400, "BROWSER_BINDING_REQUIRED",
                            "finish this connection in the browser that "
                            "returned from cTrader")
            return _ok({"ctrader": _link.complete(
                p.user_id, nonce, proof=proof)})
        if action == "select":
            return _ok({"ctrader": _link.select_account(
                p.user_id, (_body(body) or {}).get("ctid"))})
        if action == "disconnect":
            return _ok(_link.disconnect(p.user_id))
        return _err(404, "NOT_FOUND", "no such cTrader action")

    if route.startswith("mt5/"):
        action = route.split("/", 1)[1]
        if method != "POST" and action not in ("status",):
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        # connect/activate/disconnect all switch which broker a user's
        # account is scoped to, same reasoning as ctrader/complete and
        # ctrader/disconnect above: neither trusts a cached session. status
        # is read here too — unlike a generic poll (e.g. GET /me), it can
        # reveal which broker is currently active and whether a secret is
        # linked for a user whose session may have just been revoked
        # (logout-everywhere, password change). Found in Codex's review of
        # commit 9828714/a38a1e3/d9115e7: this was the one action in the
        # mt5/ block left on the positive auth cache.
        p = _authenticate(headers, fresh=True)
        if action == "status":
            return _ok(_mt5link.public_status(p.user_id))
        if action == "connect":
            _id.require_verified_email(p)
            # The secret is returned exactly once, the same way an API key
            # is shown once — the client pastes it into the EA's Secret
            # input now, because this response is the only time it exists
            # outside encrypted storage. connect() only links the account;
            # see activate() below for why it does not also switch
            # broker_kind by itself.
            try:
                return _ok({"mt5": _mt5link.connect(p.user_id)})
            except _mt5link.ConnectRefused as e:
                return _err(409, e.code, e.message)
        if action == "activate":
            _id.require_verified_email(p)
            try:
                return _ok({"mt5": _mt5link.activate(p.user_id)})
            except _mt5link.ActivationRefused as e:
                return _err(409, e.code, e.message)
        if action == "disconnect":
            try:
                _mt5link.disconnect(p.user_id)
            except _mt5link.DisconnectRefused as e:
                return _err(409, e.code, e.message)
            return _ok(_mt5link.public_status(p.user_id))
        return _err(404, "NOT_FOUND", "no such MT5 action")

    # Accounts are the connected ones, read from the link. Never fabricated:
    # a client with nothing connected gets connected=false and an empty list
    # that is a FACT, not a placeholder.
    if route == "accounts" and method == "GET":
        p = _authenticate(headers)
        return _ok(_link.public_status(p.user_id))

    # Roadmap analysis surfaces. These endpoints are intentionally read-only:
    # they accept bounded snapshots or read the broker through broker_read and
    # never call an order, close, or automation-control function.
    if route in ("backtest", "replay", "forward", "overfit", "rule-layer"):
        p = _authenticate(headers)
        if method != "POST":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        payload = _body(body) or {}
        try:
            return _roadmap_analysis(route, payload, user_id=p.user_id)
        except (TypeError, KeyError) as e:
            raise ValueError("the input is missing a field or has the wrong type") from e

    if route == "risk/guard" and method == "POST":
        p = _authenticate(headers)
        from apex.platform import risk_guard as _risk_guard
        payload = _body(body) or {}
        limits = payload.get("limits") or {}
        allowed = {"weekly_loss_fraction", "max_drawdown_fraction",
                   "max_consecutive_losses", "max_symbol_exposure",
                   "max_trades_day", "max_slippage_pips", "cooldown_seconds"}
        clean = {k: v for k, v in limits.items() if k in allowed}
        try:
            trades = _tradesread.read(p.user_id, days=payload.get("days", 7),
                                      mode=payload.get("mode") or "demo",
                                      ctid=payload.get("accountId") or None)
            account = _read.account(p.user_id, ctid=payload.get("accountId") or None)
            open_positions = _read.positions(
                p.user_id, ctid=payload.get("accountId") or None)
            state = _risk_guard.state_from_trades(
                trades, account, positions=open_positions)
            return _ok(_risk_guard.evaluate(state, _risk_guard.GuardLimits(**clean)))
        except (TypeError, ValueError) as e:
            return _err(400, "BAD_REQUEST", _safe_error(e))

    if route in ("risk/shield", "risk/shield/resume"):
        p = _authenticate(headers, fresh=method != "GET")
        from apex.platform import risk_shield as _shield
        return _shield.http(method, route, p.user_id,
                            _body(body) if method != "GET" else None)

    if route == "risk" and method == "GET":
        p = _authenticate(headers)
        from apex.platform import risk_map as _risk_map
        q = query or {}
        link = _link.public_status(p.user_id)
        linked = [a for a in (link.get("accounts") or [])
                  if isinstance(a, dict) and a.get("ctid") not in (None, "")]
        wanted = q.get("accountId")
        if wanted:
            linked = [a for a in linked if str(a.get("ctid")) == str(wanted)]
            if not linked:
                return _err(404, "NO_SUCH_ACCOUNT",
                            "that account is not one of the connected ones")
        if not linked:
            positions = _read.positions(p.user_id)
            account = _read.account(p.user_id)
            return _ok(_risk_map.from_reads(positions, account))
        views = []
        for account in linked:
            mode = account.get("mode") if account.get("mode") in ("demo", "live") else None
            if q.get("mode") in ("demo", "live") and mode != q.get("mode"):
                continue
            positions = _read.positions(
                p.user_id, ctid=account.get("ctid"), expected_mode=mode)
            balance = _read.account(
                p.user_id, ctid=account.get("ctid"), expected_mode=mode)
            views.append(_risk_map.from_reads(positions, balance))
        if not views:
            return _ok(_risk_map.build([], unreadable=True))
        selected = (link.get("selected") or {}).get("ctid")
        primary = next((v for v in views if str(v.get("accountId")) == str(selected)),
                       views[0])
        return _ok(dict(primary, accounts=views))

    if route == "health-score" and method == "GET":
        p = _authenticate(headers)
        from apex import forex as _fx
        from apex.platform import health_score as _health_score
        from apex.platform import risk_guard as _risk_guard
        accounts = _link.public_status(p.user_id)
        selected = (accounts or {}).get("selected") or {}
        rule = _selected_rule(p.user_id)
        rule_valid = None
        if rule is not None:
            try:
                rule_valid = not bool(_rd.validate(rule, known_condition_ids=_cond.available()))
            except Exception:
                rule_valid = False
        token_exp = (accounts or {}).get("expiresAt")
        session_valid = None
        if accounts.get("connected") is True and token_exp is not None:
            try:
                session_valid = float(token_exp) > time.time()
            except (TypeError, ValueError):
                session_valid = None
        try:
            store_health = _ustore.redis_health()
            store_available = store_health.get("reachable") if store_health.get("configured") else None
        except Exception:
            store_available = None
        incidents = __import__("apex.platform.incidents", fromlist=["derive"])
        incident_view = incidents.derive({
            "brokerStatus": "ok" if accounts.get("connected") else None,
            "storeAvailable": store_available,
            "riskBlocked": None})
        connected = accounts.get("connected") is True
        market_open = _fx.is_market_open()
        now = time.time()
        timeframe = (rule or {}).get("timeframe") or "1h"
        candle_status, candle_stamp = "skipped", None
        positions_status, position_rows = "skipped", None
        guard = None
        # A closed market is not asked for a new bar or a live quote. The
        # risk guard still is: it reads closed trades, and an unread guard
        # is not reported as ready.
        if connected and market_open and rule and selected.get("ctid") and rule.get("symbols"):
            got = _read.candles(p.user_id, symbol=rule["symbols"][0],
                                timeframe=timeframe, limit=2,
                                ctid=selected.get("ctid"))
            candle_status = got.get("status")
            if candle_status == _read.OK and got.get("candles"):
                last = got["candles"][-1]
                candle_stamp = last.get("time", last.get("timestamp"))
        got_pos = None
        if connected and market_open and selected.get("ctid"):
            got_pos = _read.positions(p.user_id, ctid=selected.get("ctid"))
            positions_status = got_pos.get("status")
            position_rows = got_pos.get("positions")
        if connected:
            try:
                trades = _tradesread.read(
                    p.user_id, days=7,
                    mode=selected.get("mode") or "demo",
                    ctid=selected.get("ctid") or None)
                account = _read.account(
                    p.user_id, ctid=selected.get("ctid") or None)
                balance = ({"balance": account.get("balance")}
                           if account.get("status") == _read.OK else {})
                # The guard's symbol exposure comes from the open positions.
                # A closed market did not read them above; the guard still
                # needs them, and an unread book stays unknown.
                if got_pos is None:
                    got_pos = _read.positions(
                        p.user_id, ctid=selected.get("ctid") or None)
                guard = _risk_guard.evaluate(
                    _risk_guard.state_from_trades(
                        trades, balance, positions=got_pos, now=now))
            except Exception:
                guard = None
        score = _health_score.assemble(
            connected=connected, market_open=market_open,
            session_valid=session_valid, rule_valid=rule_valid,
            store_available=store_available,
            critical_incidents=any(
                i.get("severity") == "critical"
                for i in incident_view.get("incidents", [])),
            timeframe=timeframe, now=now,
            candle_status=candle_status, candle_stamp=candle_stamp,
            positions_status=positions_status, positions=position_rows,
            guard=guard)
        score["accountId"] = selected.get("ctid")
        score["accountMode"] = selected.get("mode")
        try:
            from apex.platform import account_reads as _account_reads
            snap = _account_reads.snapshot(p.user_id)
            score["linkedAccounts"] = [{
                "mode": row.get("mode"),
                "accountId": row.get("ctid"),
                "balance": row.get("balance"),
                "equity": row.get("equity"),
                "positions": (row.get("positions") or {}).get("status"),
                "orders": (row.get("orders") or {}).get("status"),
                "errorCode": ((row.get("positions") or {}).get("errorCode")
                              or (row.get("account") or {}).get("errorCode")),
                "correlationId": ((row.get("positions") or {}).get("correlationId")
                                  or (row.get("account") or {}).get("correlationId")),
            } for row in (snap.get("accounts") or [])]
        except Exception:
            score["linkedAccounts"] = None
        return _ok(score)

    if route == "incidents" and method == "GET":
        p = _authenticate(headers)
        from apex.platform import incidents as _incidents
        accounts = _link.public_status(p.user_id)
        try:
            store_health = _ustore.redis_health()
            store_available = store_health.get("reachable") if store_health.get("configured") else None
        except Exception:
            store_available = None
        facts = {"brokerStatus": "ok" if accounts.get("connected") else "unavailable",
                 "storeAvailable": store_available, "riskBlocked": None,
                 "affectedScope": f"account {((accounts.get('selected') or {}).get('ctid') or 'unknown')}",
                 "systemAction": "read-only surfaces report the dependency state"}
        return _ok(_incidents.record(p.user_id, facts))

    if route == "multi-account" and method == "GET":
        p = _authenticate(headers)
        from apex.platform import multi_account as _multi
        from apex.platform import mt5_link as _mt5
        status = _link.public_status(p.user_id)
        accounts = list(status.get("accounts") or [])
        mt5_status = _mt5.public_status(p.user_id)
        if mt5_status.get("linked"):
            accounts.append({"broker": "mt5", "mode": None,
                             "selected": mt5_status.get("isCurrentBroker")})
        return _ok(_multi.isolate(p.user_id, accounts))

    if route == "account-kinds" and method == "GET":
        p = _authenticate(headers)
        from apex.platform import account_kind as _kinds
        from apex.platform import mt5_link as _mt5
        return _ok(_kinds.classify(p.user_id, _link.public_status(p.user_id),
                                   mt5_status=_mt5.public_status(p.user_id)))

    # A manual close is deliberately a separate route from the read-only
    # account views. It authenticates first, verifies the linked account is a
    # DEMO account, and then delegates to the shared close gate.
    close_match = _POSITION_CLOSE_RE.match(route)
    if close_match:
        if method != "POST":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        p = _authenticate(headers, fresh=True)
        ctid, position_id = close_match.groups()
        result = _close.close_demo(p.user_id, ctid=ctid,
                                   position_id=position_id)
        return _ok({"close": result, "sentence": result.get("sentence")})

    # ── read-only broker views ──────────────────────────────────────────
    # Every one of these answers {connected, status, ...} and omits its data
    # key unless status is "ok". An empty list of positions is a claim, and it
    # is only made when the broker was actually asked and actually answered.
    if route == "accounts/reads" and method == "GET":
        p = _authenticate(headers)
        from apex.platform import account_reads as _account_reads
        return _ok(_account_reads.snapshot(p.user_id))

    m = _ACCOUNT_RE.match(route)
    if m:
        if method != "GET":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        p = _authenticate(headers)
        ctid, sub_route = m.group(1), m.group(2)
        if sub_route == "positions":
            return _ok(_read.positions(p.user_id, ctid=ctid))
        if sub_route == "orders":
            return _ok(_read.orders(p.user_id, ctid=ctid))
        if sub_route == "deals":
            days = (query or {}).get("days", 7)
            return _ok(_read.deals(p.user_id, ctid=ctid, days=days))
        if sub_route == "candles":
            # Market data for a preview. Read-only: broker_read imports no
            # gate, no ledger and no order function, and a test asserts it.
            q = query or {}
            return _ok(_read.candles(
                p.user_id, ctid=ctid, symbol=q.get("symbol"),
                timeframe=q.get("timeframe"), limit=q.get("limit"),
                to_ts=q.get("to")))
        return _ok(_read.account(p.user_id, ctid=ctid))

    if route == "symbols" and method == "GET":
        # Everything the selected account's broker lists, classified by what
        # the engine can trade today. Read-only, like positions and orders.
        p = _authenticate(headers)
        _spend_broker_read(p.user_id)
        return _ok(_read.symbols(p.user_id))

    if route == "trade/min-lot" and method == "GET":
        # Whether the broker's minimum order size would risk more than the
        # client chose, as an estimate. Read-only, like the rest of _read.
        p = _authenticate(headers)
        _spend_broker_read(p.user_id)
        q = query or {}
        return _ok(_read.min_lot(
            p.user_id, symbol=q.get("symbol"), timeframe=q.get("timeframe"),
            risk_percent=q.get("riskPercent")))

    if route == "broker/capabilities" and method == "GET":
        # Which optional broker features (amend_sltp/trailing-stop,
        # get_closed_deal_pnl, min_units, get_quote, get_positions_pnl,
        # close_position_by_id) the account's currently active broker
        # actually implements — read-only introspection, no broker
        # budget spent (this never asks the broker anything, only the
        # adapter object), so it is safe to call on every page load the
        # same way `accounts` is.
        p = _authenticate(headers)
        return _ok(_read.capabilities(p.user_id))

    if route in ("positions", "orders") and method == "GET":
        p = _authenticate(headers)
        fn = _read.positions if route == "positions" else _read.orders
        return _ok(fn(p.user_id))

    # ── the client's own emergency button ───────────────────────────────
    # Stop automation and, when asked, close every open position on the
    # selected DEMO account. Not the operator's halt (that is
    # `emergency.py`). The confirmation is enforced HERE, not only in the
    # browser: a request that does not carry `confirm: true` does nothing, so a
    # stray or malformed call (a script, a retry, a form post) cannot close
    # positions. It is NOT replay protection: a holder of a valid, freshly
    # verified session could send it twice, and the guard against closing the
    # same position twice is the ledger claim, not this flag.
    if route == "emergency/stop":
        if method != "POST":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        p = _authenticate(headers, fresh=True)
        b = _body(body) or {}
        if b.get("confirm") is not True:
            return _err(400, "CONFIRMATION_REQUIRED",
                        "send confirm: true to stop automation and close positions")
        close = b.get("closePositions", True)
        if not isinstance(close, bool):
            return _err(400, "BAD_REQUEST", "closePositions must be true or false")
        # Counted per PERSON now that the session is verified and the request
        # is well-formed (a malformed one must not spend the budget): the
        # pre-auth limit is per session, and a person can open more sessions.
        # OVER THE LIMIT THE STOP STILL RUNS. Refusing the whole request would
        # leave automation trading for up to a minute because of how often the
        # button was pressed; what is withheld is only the closing sweep, which
        # is the part that holds a worker for minutes.
        _person_ok, _person_wait = _rl.check_user("emergency_user", p.user_id)
        if not _person_ok:
            # Asked as "close, but there is no account to close on": the answer
            # then carries unreadable positions, no closes and allFlat False, so
            # the screen says "Not confirmed flat" instead of showing neither.
            # A stop-only press had no sweep to withhold and is left as it was.
            if close:
                out = _panic.run(
                    p.user_id, ctid="", close_positions=True,
                    not_attempted=True,
                    no_account_reason=(
                        "Emergency was pressed too many times in the last "
                        f"minute - wait {int(_person_wait or 1)}s and press it "
                        "again"))
            else:
                out = _panic.run(p.user_id, ctid="", close_positions=False)
            out["throttled"] = True
            return _ok(out)
        # THE STOP RUNS WHATEVER THE ACCOUNT. This used to answer 409
        # NO_ACCOUNT_SELECTED before the stop step, so a client with no
        # selected account - after a disconnect, or when the selection could
        # not be read - pressed the panic button and nothing stopped, while a
        # loop that still held its broker session went on trading. Not having
        # an account to CLOSE on is a reason to skip the closing, said in the
        # answer; it is never a reason to skip the stop.
        ctid = str(b.get("ctid") or "")
        no_account = None
        if not ctid:
            # A client that sent no ctid at all (an older build, or a retry
            # of a stored request) still means "my active broker" — which is
            # MT5's own sentinel once MT5 is active, never the cTrader
            # selection a switched-away client no longer means.
            from apex.platform import mt5_link as _mt5l
            if _mt5l.broker_kind(p.user_id) == "mt5":
                ctid = _read.MT5_ACCOUNT_ID
            else:
                try:
                    ctid = _selected_ctid_strict(p.user_id)
                except Exception:                       # noqa: BLE001
                    ctid = ""
                    no_account = ("your selected account could not be read just "
                                  "now")
        if close and not ctid and no_account is None:
            no_account = "no account is selected"
        return _ok(_panic.run(p.user_id, ctid=ctid, close_positions=close,
                              no_account_reason=no_account))

    # ── automation control (demo only) ──────────────────────────────────
    # Separate from connecting an account, deliberately: linking cTrader to
    # look at a balance is not consent to be traded for.
    if route.startswith("automation"):
        action = route.split("/", 1)[1] if "/" in route else ""
        if not action and method == "GET":
            p = _authenticate(headers)
            return _ok(_auto.status(p.user_id))
        # A read. GET is what the "Why no trade" card sends. POST is accepted
        # too so a client that still posts the question is not told
        # "GET not allowed" or the reverse. It changes nothing.
        why_name = action.split("/")[0].strip().lower()
        if why_name == "why" and method in ("GET", "HEAD", "POST"):
            p = _authenticate(headers)
            return _ok(_auto.why(p.user_id))
        # The guided setup. GET is the library and the live state. POST
        # validates risk and starts only when the account and the live gate
        # allow it. A closed gate answers 200 with executed false — it is a
        # state, not a malformed body — and does not call start.
        if action == "setup/risk-preview" and method == "GET":
            # A read-only preview of what a Setup-wizard rule WOULD risk —
            # per-trade risk, worst-case simultaneous exposure, the daily
            # loss cap, and the estimated size, against the account's real
            # balance. Never places an order and stores nothing.
            p = _authenticate(headers)
            _spend_broker_read(p.user_id)
            q = query or {}
            syms = [s.strip() for s in str(q.get("symbols") or "").split(",") if s.strip()]
            stop_source = q.get("stopSource") or "default"
            setup_body = {
                "symbols": syms, "timeframe": q.get("timeframe"),
                "account": q.get("account"),
                "riskPercent": _num(q.get("riskPercent"), "riskPercent"),
                "maxDailyLossPercent": _num(q.get("maxDailyLossPercent"),
                                            "maxDailyLossPercent"),
                "maxOpenPositions": (int(_num(q.get("maxOpenPositions"),
                                              "maxOpenPositions"))
                                     if q.get("maxOpenPositions") is not None
                                     else None),
                "stopSource": stop_source,
                "stopLossPips": _num(q.get("stopLossPips"), "stopLossPips"),
                "capitalAllocated": (_num(q.get("capitalAllocated"), "capitalAllocated")
                                      if q.get("capitalAllocated") is not None else None),
            }
            from apex.platform import automation_setup as _setup
            try:
                return _ok(_setup.risk_preview(p.user_id, setup_body))
            except _setup.SetupInvalid as e:
                return _err(400, "SETUP_INVALID",
                            "the risk preview was refused",
                            problems=e.problems)
        if action == "setup" and method == "GET":
            p = _authenticate(headers)
            from apex.platform import automation_setup as _setup
            return _ok(_setup.preview(p.user_id))
        if action == "setup" and method == "POST":
            p = _authenticate(headers, fresh=True)
            _id.require_verified_email(p)
            from apex.platform import automation_setup as _setup
            try:
                return _ok(_setup.submit(p.user_id, _body(body)))
            except _setup.SetupInvalid as e:
                return _err(400, "SETUP_INVALID",
                            "the automation setup was refused",
                            problems=e.problems)
        if method != "POST":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        # Every one of these changes whether money moves, so none of them
        # trusts a cached session.
        p = _authenticate(headers, fresh=True)
        if action == "start":
            _id.require_verified_email(p)
            rid = (_body(body) or {}).get("ruleDocId")
            if not rid:
                raise ValueError("ruleDocId is required to start automation")
            return _ok(_auto.start(p.user_id, rid))
        if action == "pause":
            return _ok(_auto.pause(p.user_id))
        if action == "resume":
            _id.require_verified_email(p)
            return _ok(_auto.resume(p.user_id))
        if action == "stop":
            out = _auto.stop(p.user_id)
            # Opt-in sweep, reusing the same per-position close path as a
            # manual close (position_close.close_demo) — the stop itself
            # always runs and is never withheld by a sweep that fails.
            if (_body(body) or {}).get("closePositions") is True:
                from apex.platform import position_close as _pclose
                try:
                    out["closeAll"] = _pclose.close_all_open(p.user_id)
                except _pclose.CloseRefused as e:
                    out["closeAll"] = {"error": e.detail, "code": e.code}
            return _ok(out)
        return _err(404, "NOT_FOUND", "no such automation action")

    # ── a setup waiting for the client's approval ───────────────────────
    # The platform's half of the engine's Approval Required level. In that
    # level the loop proposes and places nothing, and until these three
    # routes existed the only way to answer a proposal was a platform tap —
    # so a platform client's loop found setups and went silent. See
    # apex/platform/approvals.py, and commit 6f984dfe9 for the state it left
    # every client in.
    #
    # Rate limiting: every route here goes through `_rl.check` before
    # `_dispatch` is reached. `approvals/approve` is in the `control` bucket
    # (see `ratelimit.classify`), because approving IS placing an order and it
    # used to be metered as a dashboard read. Reject and the pending-list poll
    # stay in `default`: a client must always be able to say no. What stops a
    # double tap opening two positions is the claim and the clear in
    # `approvals.approve` plus the idempotency claim inside the order
    # controller; the limiter is the second layer, not the first.
    if route == "approvals":
        if method != "GET":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        p = _authenticate(headers)
        return _ok(_appr.pending(p.user_id))

    if route in ("approvals/approve", "approvals/reject"):
        if method != "POST":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        # Both decide whether a position opens, so neither trusts a cached
        # session — the same reasoning as the automation controls above.
        p = _authenticate(headers, fresh=True)
        try:
            if route == "approvals/approve":
                # Approving IS placing an order, so it is held to what every
                # other order-producing action is held to. Dismissing is not:
                # a client must always be able to say no, and refusing that
                # would leave them with a proposal they cannot answer.
                _id.require_verified_email(p)
                approval_body = _body(body) or {}
                options = ({"intent_id": approval_body["intent_id"]}
                           if "intent_id" in approval_body else {})
                return _ok(_appr.approve(p.user_id, **options))
            return _ok(_appr.reject(p.user_id))
        except _appr.ApprovalRefused as e:
            # 409, and translated here rather than in `_handle`'s clause list:
            # these are the only two routes that can raise it, and the code
            # travels to the UI so a client is told WHICH refusal — expired,
            # already answered, not running — instead of one sentence that
            # fits none of them.
            return _err(409, e.code, _safe_error(e.detail))

    # ── notifications ───────────────────────────────────────────────────
    if route == "notification-channels" and method == "GET":
        p = _authenticate(headers)
        return _ok(_delivery.status(p.user_id, principal=p))

    if route == "notification-channels/preferences" and method == "POST":
        p = _authenticate(headers)
        data = _body(body) or {}
        if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
            return _err(400, "BAD_REQUEST", "enabled must be a boolean")
        try:
            return _ok(_delivery.set_preference(
                p.user_id, data.get("channel"),
                enabled=data.get("enabled"), principal=p))
        except PermissionError as exc:
            return _err(403, "CONTACT_NOT_VERIFIED", str(exc))

    if route == "notification-channels/push-subscription" and method == "POST":
        p = _authenticate(headers)
        return _ok(_delivery.add_push_subscription(
            p.user_id, (_body(body) or {}).get("subscription"), principal=p))

    if route == "notification-channels/unsubscribe" and method == "POST":
        p = _authenticate(headers)
        return _ok(_delivery.unsubscribe(
            p.user_id, (_body(body) or {}).get("channel")))

    if route == "notifications":
        p = _authenticate(headers)
        q = query or {}
        if method == "GET":
            return _ok(_notify.query(
                p.user_id, type=q.get("type"),
                unread_only=str(q.get("unread", "")).lower()
                in ("1", "true", "yes"),
                limit=_num(q.get("limit"), "limit") or 50,
                offset=_num(q.get("offset"), "offset") or 0))
        return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")

    if route == "notifications/read-all" and method == "POST":
        p = _authenticate(headers)
        return _ok(_notify.mark_all_read(
            p.user_id, type=(_body(body) or {}).get("type")))

    m = _NOTIFY_RE.match(route)
    if m and method == "POST":
        p = _authenticate(headers)
        return _ok(_notify.mark_read(p.user_id, m.group(1)))

    # ── performance (closed trades the engine recorded) ─────────────────
    if route == "performance" and method == "GET":
        p = _authenticate(headers)
        q = query or {}
        return _ok(_perfread.read(p.user_id, period=q.get("period") or "all",
                                  mode=q.get("mode") or "demo",
                                  ctid=q.get("accountId") or None))

    # ── trades (closed, one row each, with the curve they make) ─────────
    if route == "trades" and method == "GET":
        p = _authenticate(headers)
        _spend_broker_read(p.user_id)
        q = query or {}
        return _ok(_tradesread.read(p.user_id, days=q.get("days", 30),
                                    mode=q.get("mode") or "demo",
                                    ctid=q.get("accountId") or None))

    # ── journal ─────────────────────────────────────────────────────────
    if route == "journal" and method == "GET":
        p = _authenticate(headers)
        q = query or {}
        return _ok(_jstore.query(
            p.user_id,
            account_id=q.get("accountId"), symbol=q.get("symbol"),
            since=_num(q.get("since"), "since"),
            until=_num(q.get("until"), "until"),
            rule_doc_id=q.get("ruleDocId"), status=q.get("status"),
            environment=q.get("environment") or q.get("mode"),
            limit=_num(q.get("limit"), "limit") or 50,
            offset=_num(q.get("offset"), "offset") or 0))

    m = _JOURNAL_NOTE_RE.match(route)
    if m and method in ("GET", "PUT"):
        p = _authenticate(headers)
        if method == "GET":
            return _ok({"note": _jnotes.get(p.user_id, m.group(1))})
        b = _body(body) or {}
        try:
            return _ok({"note": _jnotes.put(p.user_id, m.group(1),
                                            b.get("tags"), b.get("comment"))})
        except _jnotes.NoteInvalid as e:
            return _err(400, "BAD_REQUEST", _safe_error(e))

    m = _JOURNAL_RE.match(route)
    if m and method == "GET":
        p = _authenticate(headers)
        return _ok({"entry": _jstore.get(p.user_id, m.group(1))})

    # Operator diagnostics. Authenticated, because "which dependency is down"
    # is not a thing to publish, and carrying no more secret material than
    # /readyz does — being signed in is not a reason to start returning keys.
    if route == "system/status" and method == "GET":
        p = _authenticate(headers)
        return _ok(_health.system_status(p))

    # Operator audit of connected cTrader accounts. The caller is a signed-in
    # operator on A4T_OPERATOR_USER_IDS, the same check the live approval
    # routes use. GET only. A fresh session, because the answer is every
    # connected account, not one client's own dashboard.
    if route == "admin/broker/metrics":
        p = _authenticate(headers, fresh=True)
        from apex.platform import broker_admin as _broker_admin
        return _broker_admin.handle(method, route, p, query or {})

    if route == "admin" or route.startswith("admin/"):
        p = _authenticate(headers, fresh=True)
        from apex.platform import admin_audit as _admin_audit
        return _admin_audit.handle(method, route, p, query or {})

    # Live access. The client can read the gate, accept the published
    # versions, and request a connection. Publishing, granting and deciding
    # are operator actions; live_gate.http refuses anyone else and writes
    # nothing. The body cannot choose a mode, a version, or a price.
    if route == "live" or route.startswith("live/"):
        fresh = not (method == "GET" and route == "live/status")
        p = _authenticate(headers, fresh=fresh)
        if method != "GET":
            _id.require_verified_email(p)
        return _live_gate.http(
            method, route, p, _body(body) if method != "GET" else None)

    # ── the client's own data: export and erasure ──────────────────────
    # Both skip the trial start: exporting must not write, and erasing must
    # not re-create the licence record it is about to remove.
    if route == "account/export":
        if method != "GET":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        p = _authenticate(headers, fresh=True, start_trial=False)
        try:
            return _ok(_acct.export(p.user_id))
        except _acct.AccountDataError as e:
            return _err(e.status, e.code, _safe_error(e))

    if route == "account":
        if method != "DELETE":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
        p = _authenticate(headers, fresh=True, start_trial=False)
        # Per PERSON as well as per session, and closed if the limiter breaks.
        ok_person, wait = _rl.check_user("account_delete", p.user_id,
                                         fail_closed=True)
        if not ok_person:
            return _rl.refusal("account_delete", wait)
        try:
            out = _acct.delete(p.user_id, _body(body) or {},
                               stop_automation=_auto.stop)
        except _acct.AccountDataError as e:
            return _err(e.status, e.code, _safe_error(e))
        print(f"[API] account erased for {p.user_id}: "
              f"{_acct.describe_deleted(out['deleted'])} "
              f"authUserDeleted={out['authUserDeleted']}")
        # The session's cached answer dies with the account.
        _id.forget(_id.bearer_token(headers.get("Authorization")
                                    or headers.get("authorization")))
        return _ok(out)

    if route == "me" and method == "GET":
        p = _authenticate(headers)
        # `execution` is the SERVER's verdict on what this client may do, so
        # the browser renders a badge rather than inferring one by combining
        # a licence state with an account mode. Those two have to be read
        # together to mean anything, and a UI that combines them itself is a
        # second implementation of this decision.
        return _ok({"user": p.as_dict(),
                    "licence": _lic.status_for(p.user_id),
                    "execution": _ent.capability(p.user_id),
                    # Menu visibility is identity metadata, not a broker
                    # request. Keeping it on /me avoids probing live/queue on
                    # every page for ordinary users (which correctly returns
                    # 403 to non-operators).
                    "operator": bool(_live_gate.is_operator(p.user_id))})

    # The strategy picker renders its list from this, so the UI can never
    # offer a strategy the engine does not register — the same contract
    # `conditions` has below, for the same reason. The catalogue intersects
    # this release's descriptions with the live registry, so a strategy that
    # exists only in one of the two is not on the list.
    #
    # Authenticated like its neighbours. It carries no secret material, but
    # "what can be traded here" is product surface and there is no reason an
    # unauthenticated caller needs it.
    if route == "strategies" and method == "GET":
        _authenticate(headers)
        # Imported here rather than at the top of the file, which is against
        # this module's convention and deliberate: the catalogue reads the
        # engine's registry, and that import pulls apex.ai and
        # apex.strategies. Every other route in this file would pay for them
        # at process start to serve one list.
        from apex.platform import strategy_catalog as _scat
        return _ok(_scat.catalogue())

    # The Rule Builder renders its form from this, so the UI can never offer a
    # condition the evaluator does not implement.
    if route == "conditions" and method == "GET":
        _authenticate(headers)
        return _ok({"conditions": _cond.describe()})

    # A sentence into builder fields, for review. Stores nothing, starts nothing.
    if route == "rules/from-text":
        _authenticate(headers)
        from apex.platform import strategy_text as _text
        return _text.http(method, _body(body) if method == "POST" else None)

    if route == "rules":
        p = _authenticate(headers)
        if method == "GET":
            return _ok({"rules": [_summary(d) for d in
                                  _store.list_docs(p.user_id)]})
        if method == "POST":
            return _create(p, _body(body))
        return _err(405, "METHOD_NOT_ALLOWED", f"{method} is not allowed here")

    m = _RULE_RE.match(route)
    if m:
        p = _authenticate(headers)
        rid = m.group(1)
        if method == "GET":
            rule = _store.get(p.user_id, rid)
            # WHICH OF THESE TERMS THE ENGINE WILL ACT ON, per rule.
            #
            # The screen lists every field as the rule's own. Some of them
            # reach the loop and some do not, and which is which depends on
            # the rule — a stop in pips is applied exactly, the same stop as
            # an ATR multiple is not. A blanket sentence on the page cannot
            # say that, so the server answers it for this document.
            _applied, _missed = _ecfg.translate(rule)
            return _ok({"rule": rule, "notApplied": _missed})
        if method == "PUT":
            doc = dict(_body(body))
            doc["ruleDocId"] = rid
            # AN ACCOUNTLESS RULE COULD NEVER GET AN ACCOUNT, AND THE
            # REFUSAL TOLD THE CLIENT TO DO THE ONE THING THAT WOULD NOT
            # HELP.
            #
            # `_create` derives accountId from the client's selection, but
            # only at creation. The dashboard's own "Create a rule" button
            # and the builder's "what happens next" list both invite
            # building a rule BEFORE connecting a broker, and nothing on
            # that path says otherwise. Such a rule stores accountId "" and
            # stays that way: `save_draft` never derives it and the edit
            # form never sends it.
            #
            # So validation refused it with "connect and select an account,
            # then save the rule again" — and saving again changed nothing.
            # A brand-new client's only escape was to guess that the rule
            # was unfixable and start a second one. That is a dead end
            # reached after eleven steps, with instructions that cannot
            # work.
            #
            # Derived server-side, not read from the body: the selection
            # lives in the link record, and the browser has no business
            # naming which account a rule binds to. Only ever FILLS a gap —
            # a rule that already names an account keeps it, because
            # re-pointing a rule at a different account on an unrelated
            # save is not an edit the client asked for.
            try:
                if not str((_store.get(p.user_id, rid) or {})
                           .get("accountId") or ""):
                    _sel = _selected_ctid(p.user_id)
                    if _sel:
                        doc["accountId"] = _sel
            except Exception:                            # noqa: BLE001
                # save_draft re-reads and will raise properly for a missing
                # or unreadable rule. This is a convenience, not a gate.
                pass
            return _ok({"rule": _store.save_draft(p.user_id, doc)})
        return _err(405, "METHOD_NOT_ALLOWED", f"{method} is not allowed here")

    m = _RULE_VERSIONS_RE.match(route)
    if m and method == "GET":
        p = _authenticate(headers)
        return _ok({"versions": _store.versions(p.user_id, m.group(1))})

    m = _RULE_DIFF_RE.match(route)
    if m and method == "GET":
        p = _authenticate(headers)
        q = query or {}
        try:
            a, b = int(q.get("from")), int(q.get("to"))
        except (TypeError, ValueError):
            return _err(400, "BAD_REQUEST", "from and to must be version numbers")
        cur = _store.get(p.user_id, m.group(1))

        def _at(v):
            try:
                return _store.get_version(p.user_id, m.group(1), v)
            except _store.NotFound:
                return cur if int(cur.get("version") or 0) == v else None
        da, db = _at(a), _at(b)
        if da is None or db is None:
            return _err(404, "NOT_FOUND", "one of those versions is not stored")
        return _ok({"from": a, "to": b, "changes": _rd.diff(da, db)})

    m = _RULE_VERSION_RE.match(route)
    if m and method == "GET":
        p = _authenticate(headers)
        return _ok({"rule": _store.get_version(p.user_id, m.group(1),
                                               int(m.group(2)))})

    m = _RULE_ACTION_RE.match(route)
    if m:
        if method != "POST":
            return _err(405, "METHOD_NOT_ALLOWED", f"{method} is not allowed")
        return _rule_action(m.group(2), m.group(1), headers, body)

    return _err(404, "NOT_FOUND", "no such endpoint")


def _roadmap_analysis(route, payload, *, user_id=None):
    """The read-only analysis routes.

    Candle snapshots are supplied by the caller, but rule documents are
    always resolved from that caller's store. This keeps the calculation
    deterministic without trusting a browser copy of trading terms, and none
    of these routes reaches an order or close path.
    """
    if route == "backtest":
        from apex.platform import backtest as _backtest
        # The browser may choose a rule id, but it must never be allowed to
        # post an executable-looking rule document and have the server run
        # that copy.  Backtest results are still account-scoped evidence, so
        # resolve the active document from the caller's store just like the
        # replay, forward and overfit routes do.
        setup = payload.get("setup")
        if setup is not None:
            from apex.platform import automation_setup as _asetup
            rule = _asetup.backtest_rule(user_id, setup)
            payload = dict(payload, symbol=setup["symbols"][0], timeframe=setup["timeframe"])
        else:
            rule = _selected_rule(user_id, payload.get("ruleDocId"))
        if rule is None:
            return _err(409, "RULE_REQUIRED", "an active rule could not be read")
        if payload.get("candles") is None:
            from apex.platform import backtest_run as _btrun
            _spend_broker_read(user_id)
            return _ok(_btrun.latest(user_id, rule, payload))
        return _ok(_backtest.run(
            payload.get("candles"), initial_balance=payload.get("initialBalance"),
            spread_pips=float(payload.get("spreadPips") or 0),
            commission=float(payload.get("commission") or 0),
            slippage_pips=float(payload.get("slippagePips") or 0),
            latency_bars=int(payload.get("latencyBars") or 0),
            symbol=payload.get("symbol"), timeframe=payload.get("timeframe"),
            rule=rule))
    if route == "replay":
        from apex.platform import replay as _replay
        rule = _selected_rule(user_id, payload.get("ruleDocId"))
        return _ok(_replay.timeline(
            payload.get("candles"), rule=rule,
            symbol=payload.get("symbol") or ((rule or {}).get("symbols") or [None])[0],
            timeframe=payload.get("timeframe") or (rule or {}).get("timeframe")))
    if route == "forward":
        from apex.platform import forward as _forward
        rule = _selected_rule(user_id, payload.get("ruleDocId"))
        if rule is None:
            return _err(409, "RULE_REQUIRED", "an active rule could not be read")
        if payload.get("signals") is not None:
            return _ok(_forward.record(payload.get("signals") or []))
        return _ok(_forward.record_for_user(
            user_id, rule=rule, candles=payload.get("candles"),
            executable_price=_number(payload.get("executablePrice"))))
    if route == "overfit":
        from apex.platform import overfit as _overfit
        rule = _selected_rule(user_id, payload.get("ruleDocId"))
        if rule is None:
            return _err(409, "RULE_REQUIRED", "a selected rule could not be read")
        try:
            versions = _store.versions(user_id, rule.get("ruleDocId"))
        except Exception:
            versions = []
        history = _tradesread.read(user_id, days=3650,
                                   mode=payload.get("mode") or "demo",
                                   ctid=payload.get("accountId") or None)
        rows = history.get("trades") or [] if history.get("status") == "ok" else []
        return _ok(_overfit.analyse({"rule": rule, "versions": versions,
                                     "trades": rows,
                                     "backtest": payload.get("backtest") or {}}))
    if route == "rule-layer":
        from apex.platform import rule_layer as _rules
        rule = _selected_rule(user_id, payload.get("ruleDocId"))
        status = _link.public_status(user_id)
        selected = (status or {}).get("selected") or {}
        symbols = (rule or {}).get("symbols") or []
        symbol = payload.get("symbol") or (symbols[0] if symbols else None)
        if not symbol:
            return _err(409, "SYMBOL_REQUIRED", "the selected rule has no symbol")
        account = _read.account(user_id, ctid=selected.get("ctid"))
        if account.get("status") != _read.OK:
            return _ok({"status": "unavailable", "reason": "account data could not be read",
                        "metadata": {"symbol": symbol, "readable": False}})
        balance = _number(account.get("balance"))
        price = _number(payload.get("price"))
        stop_pips, risk_fraction, missing = _rules.inputs_from_rule(rule, payload)
        if missing:
            # The rule is readable; it simply sizes or stops another way (an
            # ATR stop, a fixed volume). That is a state, not a bad request.
            return _ok({"status": "unavailable",
                        "reason": "this rule does not set " + " or ".join(missing),
                        "metadata": {"symbol": symbol, "readable": True}})
        if balance is None or price is None:
            return _err(400, "UNREADABLE_INPUT",
                        "balance and price could not be read")
        return _ok(_rules.risk_units(balance=balance, risk_fraction=risk_fraction,
                                     stop_pips=stop_pips, symbol=symbol, price=price,
                                     leverage=_number(account.get("leverage")) or 30))
    from apex.platform import rule_layer as _rules
    return _ok(_rules.risk_units(
        balance=float(payload.get("balance")),
        risk_fraction=float(payload.get("riskFraction")),
        stop_pips=float(payload.get("stopPips")),
        symbol=payload.get("symbol"), price=float(payload.get("price")),
        leverage=float(payload.get("leverage") or 30)))


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _selected_rule(user_id, rule_doc_id=None):
    """Read one caller-owned active rule; never accept a browser rule copy."""
    try:
        if rule_doc_id:
            doc = _store.get(user_id, str(rule_doc_id))
            return doc if doc.get("state") == _rd.ACTIVE else None
        docs = _store.active_docs(user_id)
        return docs[0] if docs else None
    except Exception:
        return None


def _summary(doc):
    """What a list shows. The whole document is a lot of JSON, and a list of
    rules does not need every condition's parameters."""
    return {"ruleDocId": doc.get("ruleDocId"), "name": doc.get("name"),
            "state": doc.get("state"), "version": doc.get("version"),
            "symbols": doc.get("symbols"), "timeframe": doc.get("timeframe"),
            "updatedAt": doc.get("updatedAt"),
            "accountId": doc.get("accountId"),
            # What decides this rule's entries: a preset's id, or "" for a
            # method the client built from conditions. The Trade page lists
            # the second kind as "my methods", and counts what they hold.
            "strategy": doc.get("strategy") or "",
            "entryConditions": _count_conditions(doc, "entry"),
            "exitConditions": _count_conditions(doc, "exit")}


def _count_conditions(doc, half):
    part = doc.get(half)
    conds = part.get("conditions") if isinstance(part, dict) else None
    return len(conds) if isinstance(conds, list) else 0


def _selected_ctid(user_id):
    """The account this client has chosen, or "".

    Read rather than asked of the browser. The link record is where the
    selection lives, and a rule bound to an account the client has not
    selected is a rule that will not run on the account they are looking at.
    """
    try:
        return _selected_ctid_strict(user_id)
    except Exception:                                   # noqa: BLE001
        return ""


def _selected_ctid_strict(user_id):
    """Like `_selected_ctid`, but a read that FAILS raises instead of reading
    as "nothing selected". The emergency stop needs the difference: it must
    still stop, and it must not tell the client no account is selected when
    the truth is that the selection could not be read."""
    sel = (_link.public_status(user_id) or {}).get("selected") or {}
    return str(sel.get("ctid") or "")


def _create(principal, payload):
    """A new draft. The blank is built here, not accepted from the browser, so
    a document can never arrive missing fields the evaluator later assumes.

    accountId falls back to the client's SELECTED account. The rule builder
    never sent one, so every rule it created carried "" and was refused at
    activation with "accountId: required" — a dead end reached only after the
    client had filled in eleven steps. The browser is not the right place to
    learn this anyway: the server already knows which account is selected.
    """
    doc = _rd.blank(user_id=principal.user_id,
                    account_id=(str(payload.get("accountId") or "")
                                or _selected_ctid(principal.user_id)),
                    symbols=payload.get("symbols") or [],
                    timeframe=payload.get("timeframe") or "1h")
    for field in ("name", "sides", "entry", "exit", "order", "sizing",
                  "stopLoss", "takeProfit", "trailingStop", "breakEven",
                  "limits", "schedule", "evaluateOn", "automationLevel"):
        if field in payload:
            doc[field] = payload[field]
    return _ok({"rule": _store.create(principal.user_id, doc)}, created=True)


def _rule_action(action, rid, headers, body):
    # Activation is the moment a configuration becomes capable of producing
    # orders, so it is the one that re-checks the session against Supabase
    # instead of trusting a cached answer, insists on a confirmed address, and
    # requires a live licence.
    #
    # Resume is held to the same gate. It moves a paused or ARCHIVED rule back
    # to ACTIVE, so without it a client whose licence support had withdrawn
    # could park a rule before the withdrawal and resume it after.
    sensitive = action in ("activate", "resume")
    p = _authenticate(headers, fresh=sensitive)

    if action == "validate":
        doc = _store.get(p.user_id, rid)
        problems = _rd.validate(doc, known_condition_ids=_cond.available())
        return _ok({"valid": not problems, "problems": problems})

    if action == "activate":
        # Ownership and existence are settled BEFORE the licence, so an
        # unlicensed client asking about a rule that is not theirs gets the
        # same 404 as for one that never existed, rather than a 402 that
        # confirms the platform got as far as looking.
        _store.get(p.user_id, rid)
        _id.require_verified_email(p)
        # Activation records terms; it does not trade. It is free, and refuses
        # only a withdrawn licence.
        _ent.require_activation(p.user_id)
        return _ok({"rule": _store.activate(
            p.user_id, rid, known_condition_ids=_cond.available())})

    if action == "resume":
        # The same order as activate: ownership first (404 before 402).
        _store.get(p.user_id, rid)
        _id.require_verified_email(p)
        _ent.require_activation(p.user_id)

    if action in ("pause", "resume", "archive"):
        want = {"pause": _rd.PAUSED, "resume": _rd.ACTIVE,
                "archive": _rd.ARCHIVED}[action]
        return _ok({"rule": _store.set_state(p.user_id, rid, want)})

    if action == "version":
        return _ok({"rule": _store.next_version(p.user_id, rid)})

    if action == "revert":
        try:
            ver = int((_body(body) or {}).get("version"))
        except (TypeError, ValueError):
            return _err(400, "BAD_REQUEST", "version must be a number")
        return _ok({"rule": _store.revert_to_version(p.user_id, rid, ver)})

    if action == "preview":
        # Read-only, and it stays that way because of what it does NOT touch:
        # no broker is built, force_trade is never called, no gate is entered
        # and no ExecutionRequest is created. The bars come from the caller,
        # so a preview can never be a verdict reached on invented data.
        doc = _store.get(p.user_id, rid)
        return _ok(_preview.preview(doc,
                                    (_body(body) or {}).get("snapshot")))

    return _err(404, "NOT_FOUND", "no such action")

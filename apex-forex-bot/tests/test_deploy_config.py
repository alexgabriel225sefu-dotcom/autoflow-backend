"""The deployment blueprint must describe the service that actually runs.

An audit flagged the build filter as possibly wrong for the repository
layout. It is not: `apex-forex-bot/**` is correct, because buildFilter paths
are relative to the REPOSITORY ROOT and this is a monorepo — the bot is one
folder inside it, alongside ruflo-mcp/ and the website.

What the audit did surface, by making us look, is a different and real defect:
the blueprint had no `rootDir`. Its buildCommand (`pip install -r
requirements.txt`) and startCommand (`python -u main.py`) both resolve from
the repository root, where neither file exists. The live service works only
because it was created by hand with rootDir set — so the RUNNING deployment
was fine and the blueprint could not reproduce it. That surfaces the day
somebody rebuilds from it, which is the day it matters most.

These checks are static: they read the blueprint and the repository and
assert the two agree. Nothing here talks to Render.

Run: python tests/test_deploy_config.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVICE_DIR = os.path.dirname(HERE)                 # apex-forex-bot/
REPO_ROOT = os.path.dirname(SERVICE_DIR)            # monorepo root
BLUEPRINT = os.path.join(SERVICE_DIR, "render.yaml")

failures = []


def check(name, cond, detail=""):
    print(f"  ✅ {name}" if cond else f"  ❌ {name} {detail}")
    if not cond:
        failures.append(name)


def field(text, key):
    """The scalar value of `key:` in the first service block.

    Deliberately not PyYAML: it is not in requirements.txt, and a deployment
    check that only runs where an undeclared package happens to be installed
    is a check that silently stops running.
    """
    m = re.search(rf"^\s*{re.escape(key)}:\s*(\S.*?)\s*$", text, re.M)
    return m.group(1) if m else None


def filter_paths(text):
    block = re.search(r"^\s*buildFilter:\s*$\n\s*paths:\s*$\n((?:\s*-\s*\S+\s*$\n?)+)",
                      text, re.M)
    if not block:
        return []
    return re.findall(r"^\s*-\s*(\S+)\s*$", block.group(1), re.M)


SRC = open(BLUEPRINT, encoding="utf-8").read()

print("\n🚀 DEPLOY CONFIG — the blueprint must describe what actually runs\n")

print("1. The service builds and starts from the right directory")
root_dir = field(SRC, "rootDir")
check("rootDir is declared", bool(root_dir),
      "without it the blueprint cannot recreate the running service")
check("rootDir points at this service", root_dir == os.path.basename(SERVICE_DIR),
      f"got {root_dir!r}, expected {os.path.basename(SERVICE_DIR)!r}")

print("\n2. The commands resolve inside that directory")
build_cmd = field(SRC, "buildCommand") or ""
start_cmd = field(SRC, "startCommand") or ""
req = re.search(r"-r\s+(\S+)", build_cmd)
check("buildCommand names a requirements file", bool(req), build_cmd)
if req:
    check(f"{req.group(1)} exists under rootDir",
          os.path.isfile(os.path.join(SERVICE_DIR, req.group(1))),
          "the build would fail on a fresh deploy")
entry = re.search(r"(\S+\.py)", start_cmd)
check("startCommand names an entrypoint", bool(entry), start_cmd)
if entry:
    check(f"{entry.group(1)} exists under rootDir",
          os.path.isfile(os.path.join(SERVICE_DIR, entry.group(1))),
          "the service would build and then fail to start")
    check("and NOT at the repository root",
          not os.path.isfile(os.path.join(REPO_ROOT, entry.group(1))),
          "if it existed at the root, rootDir would be silently optional")

print("\n3. Every relevant change triggers a deploy")
paths = filter_paths(SRC)
check("a build filter is declared", bool(paths),
      "no filter means every commit in the monorepo restarts the trading loop")
prefix = os.path.basename(SERVICE_DIR) + "/"
check("the filter is repository-root relative",
      all(p.startswith(prefix) for p in paths), paths)
check("it is not shortened to match rootDir", "**" not in paths and "./**" not in paths,
      "a bare ** matches the whole monorepo, not this service")
# The directories a change to which MUST redeploy the bot.
for needed in ("apex", "tests", "main.py", "requirements.txt", "render.yaml"):
    on_disk = os.path.join(SERVICE_DIR, needed)
    if not os.path.exists(on_disk):
        continue
    covered = any(p == f"{prefix}**" or p.startswith(f"{prefix}{needed}")
                  for p in paths)
    check(f"a change to {needed}/ redeploys", covered,
          f"{needed} is not matched by {paths}")

print("\n4. Sibling projects must NOT redeploy this trading loop")
for sibling in ("ruflo-mcp", "web", "public", "scripts"):
    if not os.path.isdir(os.path.join(REPO_ROOT, sibling)):
        continue
    hit = any(f"{sibling}/x.py".startswith(p.rstrip("*")) for p in paths)
    check(f"{sibling} does not trigger a restart", not hit,
          "an unrelated commit restarting the loop can orphan an open position")


# ─────────────────────────────────────────────────────────
# ONE production trading deployment path.
#
# The repository carried a second one: .github/workflows/deploy-forex-bot.yml
# SSH'd into an Oracle Cloud VM, wrote an .env containing
#
#     BYPASS_LICENSE=true
#     BROKER=oanda
#     OANDA_ENV=practice
#
# installed a systemd unit and started the bot — with real production secrets
# (FOREX_LEGACY_BOT_TOKEN, GROQ_API_KEY) handed to that VM.
#
# Two problems, and the second is why deleting it beat fixing it: it disabled
# the entitlement gate, and it could not work anyway, because the engine's
# SUPPORTED_BROKERS is ["ctrader"] so BROKER=oanda is refused at startup. A
# dead path that still carried live credentials.
#
# Production is Render, deploying from the branch on every commit. These
# checks fail if a second path reappears.
import re  # noqa: E402

WORKFLOWS = os.path.join(REPO_ROOT, ".github", "workflows")

# Each of these is a control being switched off, not a preference.
FORBIDDEN_IN_DEPLOY = (
    r"BYPASS_LICENSE\s*=\s*true",     # removes the entitlement gate entirely
    r"BROKER\s*=\s*oanda",            # brokers the engine no longer has, so
    r"BROKER\s*=\s*mt\b",             # naming one is either dead config or a
    r"BROKER\s*=\s*td\b",             # path around the cTrader-only layer
    r"BROKER\s*=\s*metaapi",
    r"OANDA_ENV",
    r"REQUIRE_LICENSE\s*=\s*false",
)

print("\n🚀  ONE PRODUCTION PATH — no second way to start a trading process")

check("the legacy VM workflow is gone",
      not os.path.exists(os.path.join(WORKFLOWS, "deploy-forex-bot.yml")),
      "the second production trading path is back")

if os.path.isdir(WORKFLOWS):
    wf = sorted(f for f in os.listdir(WORKFLOWS) if f.endswith((".yml", ".yaml")))
    check(f"{len(wf)} workflow(s) scanned", bool(wf))
    for fn in wf:
        text = open(os.path.join(WORKFLOWS, fn), encoding="utf-8").read()
        hits = [p for p in FORBIDDEN_IN_DEPLOY if re.search(p, text, re.I)]
        check(f"{fn} switches nothing off", not hits, f"contains {hits}")

# Deployment-shaped files only. A scan over the whole tree would match this
# file's own list of what it forbids — the prose-assertion trap.
deploy_files = []
for dirpath, dirs, files in os.walk(REPO_ROOT):
    dirs[:] = [d for d in dirs
               if d not in ("node_modules", ".git", "tests", ".agents", ".claude")]
    for fn in files:
        if fn == "Dockerfile" or fn.endswith((".yml", ".yaml", ".sh")):
            deploy_files.append(os.path.join(dirpath, fn))

offenders = []
for path in deploy_files:
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for pat in (r"BYPASS_LICENSE\s*=\s*true", r"BROKER\s*=\s*oanda", r"OANDA_ENV\s*="):
        if re.search(pat, text, re.I):
            offenders.append(os.path.relpath(path, REPO_ROOT))
check(f"{len(deploy_files)} deployment file(s) carry no disabled control",
      not offenders, f"offenders: {sorted(set(offenders))}")

print("\n🔒  THE BROKER ALLOWLIST IS ENFORCED, NOT JUST DECLARED")
# SUPPORTED_BROKERS said ["ctrader"] and one the platform command checked it, but
# nothing stopped the environment from naming another — the engine just took a
# different branch. An unsupported broker is not a degraded mode; it is a
# configuration that cannot place a correct order.
import importlib  # noqa: E402
# This file's original checks are purely static, so it never needed the package
# on the path. The broker allowlist is a runtime property, so it does.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("CTRADER_CLIENT_SECRET", "test-only-oauth-signing-secret")
import apex.config as _cfg  # noqa: E402

_saved = os.environ.get("BROKER")
try:
    for bad in ("mt", "td", "oanda", "metaapi", "binance", "nonsense"):
        os.environ["BROKER"] = bad
        try:
            importlib.reload(_cfg)
            check(f"BROKER={bad} is refused", False, f"accepted as {_cfg.BROKER!r}")
        except _cfg.UnsupportedBroker:
            check(f"BROKER={bad} is refused", True)
    for good in ("ctrader", "CTRADER", "  ctrader  "):
        os.environ["BROKER"] = good
        importlib.reload(_cfg)
        check(f"BROKER={good!r} is accepted", _cfg.BROKER == "ctrader", _cfg.BROKER)
    os.environ.pop("BROKER", None)
    importlib.reload(_cfg)
    check("an unset BROKER defaults to ctrader", _cfg.BROKER == "ctrader", _cfg.BROKER)

    # config.py is not the only door. get_broker() resolves whatever name it is
    # handed, so get_broker("mt") loaded the MetaTrader bridge regardless of
    # what BROKER had been set to. An allowlist with a second entrance is not
    # an allowlist.
    from apex.brokers import get_broker  # noqa: E402
    check("get_broker() with no argument returns cTrader",
          get_broker().__broker_name__ == "ctrader")
    for dead in ("mt", "td", "metaapi", "yahoo", "oanda", "binance"):
        try:
            get_broker(dead)
            check(f"get_broker({dead!r}) is refused", False, "it loaded a module")
        except ValueError:
            check(f"get_broker({dead!r}) is refused", True)

    # /api/mt/sync is back (2026-12), deliberately, as a DIFFERENT route than
    # the one removed above: it is per-user now, not a bypass of the
    # single-tenant BROKER allowlist this section just finished proving.
    #
    # The old endpoint's sin was comparing every caller against ONE shared
    # MT_BRIDGE_SECRET with no notion of which user a request was for — so
    # "BROKER=mt is refused" would have been true and irrelevant, because the
    # route executed orders regardless of what apex.config decided. The new
    # one (apex/brokers/mt5_bridge.py) resolves the SECRET in the body to
    # exactly one user_id via a server-side lookup; there is no shared
    # secret to leak and no path that skips that lookup. tests/test_mt5_bridge.py
    # is where that property is actually exercised (cross-user isolation,
    # revocation, rotation); this file only asserts the route exists and that
    # the single-tenant bot process it has nothing to do with is still gone.
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _ps = open(os.path.join(_root, "platform_server.py"), encoding="utf-8").read()
    _mtb = open(os.path.join(_root, "apex", "brokers", "mt5_bridge.py"),
               encoding="utf-8").read()
    check("platform_server.py serves the per-user bridge's sync path",
          "mt5_bridge" in _ps and "mt5_bridge.SYNC_PATH" in _ps)
    check("mt5_bridge.py is the one place that path is spelled out",
          '"/api/mt/sync"' in _mtb)
    check("the single-tenant trading-bot process is still gone",
          not os.path.exists(os.path.join(os.path.dirname(os.path.dirname(
              os.path.abspath(__file__))), "apex", "bot.py")))
finally:
    if _saved is None:
        os.environ.pop("BROKER", None)
    else:
        os.environ["BROKER"] = _saved
    importlib.reload(_cfg)



# ── dependency pins ─────────────────────────────────────────────────────────
# The file's own header says exact pins are the point: Render runs
# `pip install -r requirements.txt` on every build, so a floor alone means any
# upstream release ships itself straight into a trading bot with no review.
# Nothing was enforcing that, so a `>=` could drift in unnoticed.
#
# This does NOT audit for vulnerabilities — that needs the network and belongs
# in release verification. `pip-audit -r requirements.txt` on 2026-09-25 found
# advisories in cryptography, protobuf, pyOpenSSL and Twisted, all four
# hard-pinned by `ctrader-open-api==0.9.2`. That connector has since been
# removed: its generated `_pb2` modules are vendored under apex/ctrader_proto/,
# which dropped pyOpenSSL and Twisted from the tree entirely and freed protobuf
# to be pinned on its own. See docs/DEPLOYMENT_READINESS.md §6.
print("\nDependency pins")
_req = os.path.join(SERVICE_DIR, "requirements.txt")
_lines = [l.split("#")[0].strip() for l in open(_req, encoding="utf-8")]
_pins = [l for l in _lines if l]
check("requirements.txt is not empty", bool(_pins))
for line in _pins:
    check(f"{line.split('==')[0]} is pinned exactly",
          "==" in line and not any(op in line for op in (">=", "<=", "~=", ">", "<")),
          line)
# The collision this guards against, kept because it cost a wrong report once. A
# pin can be perfectly valid alone and unresolvable in combination:
# `ctrader-open-api==0.9.2` pins `protobuf==3.20.1` with `==` in its own
# metadata, so any other protobuf pin alongside it makes `pip install -r
# requirements.txt` answer ResolutionImpossible — the build fails, on a service
# that runs a trading loop. It was originally missed because the compatibility
# test used `pip install --no-deps`, which bypasses the resolver: that proves
# code runs, never that a tree installs.
#
# So the rule is conditional on which of the two is present, and BOTH branches
# assert something. If the connector ever comes back, protobuf must match its
# pin; while it is gone, protobuf must be pinned here directly, because the
# vendored `_pb2` modules import `google.protobuf` and nothing else would pull
# it in. An unpinned transitive dependency of nobody is how a build breaks.
#
# This does not resolve anything — that needs the network and is part of release
# verification.
_names = {l.split("==")[0].strip().lower() for l in _pins if "==" in l}
_versions = {l.split("==")[0].strip().lower(): l.split("==")[1].strip()
             for l in _pins if "==" in l}
if "ctrader-open-api" in _names:
    check("protobuf is not pinned against the connector's own protobuf pin",
          _versions.get("protobuf") == "3.20.1",
          f"ctrader-open-api==0.9.2 requires protobuf==3.20.1; this file says "
          f"{_versions.get('protobuf')}, which makes `pip install -r "
          f"requirements.txt` fail with ResolutionImpossible.")
else:
    check("protobuf is pinned directly, since the vendored stubs need it",
          "protobuf" in _names,
          "apex/ctrader_proto/*_pb2.py import google.protobuf and nothing else "
          "in requirements.txt depends on it, so removing this pin leaves the "
          "runtime dependency uninstalled")
    # 3.20.2 closes PYSEC-2026-899 only. -1806 needs 4.25.8 and -1805 needs
    # 6.33.5, and the vendored stubs were exercised against every step up to
    # 6.33.5. Dropping back into the 3.x/4.x/5.x range silently reopens one or
    # both, which is the whole reason the vendoring was done.
    _pb = _versions.get("protobuf", "")
    _major = int(_pb.split(".")[0]) if _pb.split(".")[0].isdigit() else 0
    check("and at a version with no open advisory against it",
          _major >= 6,
          f"protobuf=={_pb}: 3.20.2 leaves PYSEC-2026-1805 and -1806 open, "
          f"4.25.8 and 5.29.5 still leave -1805. 6.33.5 closes all three and "
          f"the vendored stubs pass on it.")
    check("and the connector's own pins are gone with it",
          not any(n in _names for n in ("pyopenssl", "twisted")),
          "pyOpenSSL and Twisted were only ever pulled in by the SDK's eager "
          "__init__; nothing in this repository executes them")

check("cryptography is pinned, because it encrypts broker tokens at rest",
      any(l.startswith("cryptography==") for l in _pins))

# Floors for the two packages whose pins were raised to close advisories. Each
# carries the advisory that set it, because a version number with no reason
# beside it is a number somebody tidies up later — and tidying either of these
# downward silently reopens a known hole rather than risking an unknown one.
def _ver(name):
    raw = _versions.get(name, "")
    parts = raw.split(".")
    return tuple(int(x) if x.isdigit() else 0 for x in parts[:3]), raw


_cv, _craw = _ver("cryptography")
check("cryptography is at or above the version with no open advisory",
      _cv >= (50, 0, 0),
      f"cryptography=={_craw}: 49.0.0 still leaves PYSEC-2026-3552, which "
      f"50.0.0 fixed. This encrypts broker tokens at rest.")

_rv, _rraw = _ver("requests")
check("requests is pinned", bool(_rraw), "it is the HTTP client for OAuth, "
      "Telegram, the licence check and every market feed")
check("requests is at or above the version with no open advisory",
      _rv >= (2, 33, 0),
      f"requests=={_rraw}: 2.32.4 fixed PYSEC-2026-1872 (.netrc credential "
      f"leak via malicious URLs) and 2.33.0 fixed PYSEC-2026-2275 "
      f"(extract_zipped_paths predictable temp path). Below 2.33.0 one of "
      f"the two is open.")

print("\n" + "=" * 50)
if failures:
    print(f"❌ {len(failures)} check(s) failed")
    sys.exit(1)
print("✅ ALL TESTS PASSED — the blueprint matches the repository.")

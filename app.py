"""
vfat-tracker — standalone service.
Tracks vfat/Sickle-held Uniswap-V3-shaped positions for a wallet,
across multiple chains and protocols (see vfat_adapter.CHAINS).

Base: Uniswap V3 and PancakeSwap V3, both confirmed direct-hold (no
gauge staking), discovered dynamically via Alchemy's indexed API.
Optimism: Uniswap V3 only, using a known Sickle address + known
tokenIds rather than discovery — no reliable discovery mechanism
exists there (see vfat_adapter.py's OPTIMISM_* comments for why).
Aerodrome Slipstream (gauge-staked, confirmed via a real harvestFor
tx) is not yet built.
"""

import os
import time
import base64
import hashlib
import hmac
import logging
import threading
import json
import fcntl
from urllib.parse import urlencode

import requests
from flask import Flask, jsonify, request, Response, redirect, make_response
from flask_cors import CORS
from web3 import Web3
from dotenv import load_dotenv

import vfat_adapter as va

load_dotenv()

app = Flask(__name__, static_folder="static")
CORS(app)
logging.basicConfig(level=logging.INFO)

# ── Auth (HTML form + session cookie; Basic Auth still accepted) ───────────
# Password-only gate (username ignored), matching the previous Basic Auth
# check. Browser visitors get an HTML /login page + 30-day signed cookie so
# Chrome/iOS Passwords can autofill; scripts keep using Authorization: Basic.
_PASSWORD = os.environ.get("PASSWORD", "")
_USERNAME = os.environ.get("USERNAME", "")  # optional; when set, form login checks it
_SESSION_COOKIE = "vfat_session"
_SESSION_MAX_AGE = 30 * 24 * 60 * 60  # 30 days
_AUTH_PUBLIC_ENDPOINTS = {"login_get", "login_post"}


def _session_signing_key() -> bytes:
    """HMAC key for the session cookie. Prefer SESSION_SECRET; otherwise
    derive a stable key from PASSWORD so no new env var is required."""
    explicit = os.environ.get("SESSION_SECRET", "")
    if explicit:
        return hashlib.sha256(explicit.encode("utf-8")).digest()
    return hashlib.sha256(b"vfat-tracker-session-v1\0" + _PASSWORD.encode("utf-8")).digest()


def _password_ok(password: str) -> bool:
    if not _PASSWORD:
        return True
    return hmac.compare_digest(password or "", _PASSWORD)


def _username_ok(username: str) -> bool:
    """When USERNAME env is unset, any username is accepted (same as the
    old Basic Auth path, which discarded the username). When set, form
    login must match — Basic Auth still only checks the password so
    existing scripts keep working unchanged."""
    if not _USERNAME:
        return True
    return hmac.compare_digest(username or "", _USERNAME)


def _check_basic_auth() -> bool:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(auth[6:]).decode("utf-8")
        _, pw = decoded.split(":", 1)
        return _password_ok(pw)
    except Exception:
        return False


def _sign_session(expiry: int) -> str:
    payload = str(int(expiry))
    sig = hmac.new(_session_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _session_valid(token: str) -> bool:
    if not token or "." not in token:
        return False
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(
        _session_signing_key(), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        expiry = int(payload)
    except ValueError:
        return False
    return expiry >= int(time.time())


def _request_is_authenticated() -> bool:
    if _check_basic_auth():
        return True
    return _session_valid(request.cookies.get(_SESSION_COOKIE, ""))


def _wants_html_challenge() -> bool:
    """Browser page loads → redirect to /login. API/JSON clients → 401 JSON.
    Never send WWW-Authenticate: Basic (avoids the native browser popup)."""
    if request.path.startswith("/api/"):
        return False
    accept = (request.headers.get("Accept") or "").lower()
    if "text/html" in accept:
        return True
    if "application/json" in accept:
        return False
    # Default for non-API routes (e.g. `/` with */*): treat as a page load.
    return True


def _safe_next_path(raw: str | None) -> str:
    """Only allow same-origin relative paths (no open redirects)."""
    if not raw or not isinstance(raw, str):
        return "/"
    candidate = raw.strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return "/"
    if "://" in candidate or "\\" in candidate or "\n" in candidate or "\r" in candidate:
        return "/"
    return candidate


def _cookie_secure() -> bool:
    if request.is_secure:
        return True
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def _unauthorized_response():
    if _wants_html_challenge():
        # Flask's full_path always ends with `?` even with no query string.
        raw_next = request.full_path
        if raw_next.endswith("?"):
            raw_next = raw_next[:-1]
        next_path = _safe_next_path(raw_next or request.path)
        return redirect("/login?" + urlencode({"next": next_path}))
    return jsonify({"error": "Unauthorized"}), 401


@app.before_request
def require_auth():
    if not _PASSWORD:
        return
    if request.endpoint in _AUTH_PUBLIC_ENDPOINTS:
        return
    if _request_is_authenticated():
        return
    return _unauthorized_response()


_LOGIN_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sign in · vfat Tracker</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' rx='6' fill='%230f1318'/><text y='24' x='4' font-size='22' fill='%232dcd7a'>&#9670;</text></svg>">
<style>
  :root {{
    --bg: #0a0d12; --surface: #0f1318; --border: #1d2330; --border2: #2a3142;
    --text: #e8ecf1; --muted: #7a8899; --green: #2dcd7a;
    --red: #f4545c; --red-dim: rgba(244,84,92,0.12); --blue: #4a9eff;
    --mono: 'IBM Plex Mono', 'SF Mono', Consolas, monospace;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    background: radial-gradient(ellipse 80% 60% at 50% -10%, #142018 0%, var(--bg) 55%);
    color: var(--text); font-family: var(--mono); padding: 24px;
  }}
  .login {{
    width: 100%; max-width: 420px; background: var(--surface);
    border: 1px solid var(--border); border-radius: 12px; padding: 36px 32px 32px;
  }}
  .brand {{ font-size: 22px; font-weight: 600; margin-bottom: 6px; }}
  .brand span {{ color: var(--green); }}
  .sub {{ color: var(--muted); font-size: 14px; margin-bottom: 28px; line-height: 1.45; }}
  label {{ display: block; font-size: 13px; color: var(--muted); text-transform: uppercase;
    letter-spacing: 0.06em; margin-bottom: 8px; }}
  input {{
    width: 100%; background: var(--bg); border: 1px solid var(--border2); color: var(--text);
    font-family: var(--mono); font-size: 18px; padding: 14px 16px; border-radius: 8px;
    margin-bottom: 20px;
  }}
  input:focus {{ outline: none; border-color: var(--blue); }}
  button {{
    width: 100%; background: var(--blue); color: #fff; border: none; font-family: var(--mono);
    font-size: 16px; font-weight: 600; padding: 14px 16px; border-radius: 8px; cursor: pointer;
  }}
  button:hover {{ filter: brightness(1.08); }}
  .error {{
    background: var(--red-dim); border: 1px solid rgba(244,84,92,0.35); color: var(--red);
    border-radius: 8px; padding: 12px 14px; font-size: 14px; margin-bottom: 20px;
  }}
</style>
</head>
<body>
  <div class="login">
    <div class="brand"><span>◈</span> vfat Tracker</div>
    <div class="sub">Sign in to continue. Saved passwords autofill on this page.</div>
    {error_html}
    <form method="POST" action="/login" autocomplete="on">
      <input type="hidden" name="next" value="{next_path}">
      <label for="username">Username</label>
      <input id="username" name="username" type="text" autocomplete="username"
             autocapitalize="off" autocorrect="off" spellcheck="false" required autofocus>
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="current-password" required>
      <button type="submit">Sign in</button>
    </form>
  </div>
</body>
</html>
"""


def _render_login_page(next_path: str = "/", error: str | None = None) -> Response:
    error_html = f'<div class="error" role="alert">{error}</div>' if error else ""
    # Escape for HTML attribute / body — next_path is already validated.
    safe_next = (
        next_path.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    html = _LOGIN_PAGE.format(error_html=error_html, next_path=safe_next)
    return Response(html, 200, {"Content-Type": "text/html; charset=utf-8"})


@app.route("/login", methods=["GET"])
def login_get():
    next_path = _safe_next_path(request.args.get("next"))
    if _PASSWORD and _request_is_authenticated():
        return redirect(next_path)
    return _render_login_page(next_path=next_path)


@app.route("/login", methods=["POST"])
def login_post():
    next_path = _safe_next_path(request.form.get("next") or request.args.get("next"))
    if not _PASSWORD:
        return redirect(next_path)

    username = request.form.get("username", "")
    password = request.form.get("password", "")
    if not (_username_ok(username) and _password_ok(password)):
        return _render_login_page(next_path=next_path, error="Invalid username or password.")

    expiry = int(time.time()) + _SESSION_MAX_AGE
    resp = make_response(redirect(next_path))
    resp.set_cookie(
        _SESSION_COOKIE,
        _sign_session(expiry),
        max_age=_SESSION_MAX_AGE,
        expires=expiry,
        httponly=True,
        samesite="Lax",
        secure=_cookie_secure(),
        path="/",
    )
    return resp


# ── RPC setup ─────────────────────────────────────────────────────────────
ALCHEMY_BASE = os.environ.get("ALCHEMY_BASE", "")
DEFAULT_WALLET = os.environ.get("DEFAULT_WALLET", "").strip()

# Optimism has no Alchemy access (not configured for this key), so it
# uses free public RPC endpoints instead — with a fallback, since these
# proved less reliable than Alchemy (the same eth_getLogs call
# succeeded once and failed minutes later with a different error, on
# the same endpoint, discovered while testing Optimism directly).
OPTIMISM_RPC_URLS = [
    os.environ.get("OPTIMISM_RPC", "https://mainnet.optimism.io"),
    os.environ.get("OPTIMISM_RPC_FALLBACK", "https://optimism.drpc.org"),
]

_w3_cache = {}


def get_w3(chain: str = "base"):
    if chain in _w3_cache:
        return _w3_cache[chain]

    if chain == "base":
        if not ALCHEMY_BASE:
            return None
        w3 = Web3(Web3.HTTPProvider(ALCHEMY_BASE))
    elif chain == "mainnet":
        # Same Alchemy key as Base, different subdomain — confirmed
        # working directly (debug_alchemy_eth.py), not assumed.
        if not ALCHEMY_BASE or "base-mainnet" not in ALCHEMY_BASE:
            return None
        eth_url = ALCHEMY_BASE.replace("base-mainnet", "eth-mainnet")
        w3 = Web3(Web3.HTTPProvider(eth_url))
    elif chain == "optimism":
        w3 = None
        for url in OPTIMISM_RPC_URLS:
            candidate = Web3(Web3.HTTPProvider(url))
            if candidate.is_connected():
                w3 = candidate
                break
        if w3 is None:
            return None
    else:
        return None

    _w3_cache[chain] = w3
    return w3


# ── Cache ────────────────────────────────────────────────────────────────
_cache = {}
_stale_cache = {}
CACHE_TTL = 120

# ── Token price lookup (GeckoTerminal free/keyless API) ────────────────────
_GECKOTERMINAL_TOKEN_PRICE_URL = "https://api.geckoterminal.com/api/v2/simple/networks/{}/token_price/{}"


def get_token_prices_usd(addresses: list, gecko_network: str = "base") -> dict:
    if not addresses:
        return {}
    unique = sorted(set(a.lower() for a in addresses))
    url = _GECKOTERMINAL_TOKEN_PRICE_URL.format(gecko_network, ",".join(unique))
    try:
        resp = requests.get(url, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        token_prices = data.get("data", {}).get("attributes", {}).get("token_prices", {})
        return {addr.lower(): float(price) for addr, price in token_prices.items()}
    except Exception as e:
        app.logger.warning("GeckoTerminal price fetch failed (%s): %s", gecko_network, e)
        return {}


# ── Pool trading volume (GeckoTerminal OHLCV, by pool address) ─────────────
_GECKOTERMINAL_OHLCV_URL = "https://api.geckoterminal.com/api/v2/networks/{}/pools/{}/ohlcv/{}"
_GECKOTERMINAL_POOL_URL = "https://api.geckoterminal.com/api/v2/networks/{}/pools/{}"
_POOL_VOLUME_CACHE = {}
_POOL_VOLUME_CACHE_TTL = 1800
_POOL_VOLUME_FAILURE_COOLDOWN = 600
_VOLUME_RANGE_DAYS = {"7d": 7, "30d": 30, "60d": 60, "90d": 90, "180d": 180}


def get_pool_volume_usd(pool_address: str, days: int, gecko_network: str = "base") -> list:
    """Real bug fixed here: this used to cache successes only. On a 429
    or timeout, nothing was cached, so the very next request (often
    seconds later) hit the exact same doomed call again — and given how
    constantly GeckoTerminal's free tier was rate-limiting by this
    point (confirmed directly: the same 2-3 pools failing on nearly
    every single cycle in the logs), that meant almost every position
    load was burning up to the full timeout on a call virtually
    guaranteed to fail again immediately. Failures are now cached too,
    with their own shorter cooldown, so a rate-limited pool goes quiet
    for a while instead of being retried on every request."""
    cache_key = f"{gecko_network}:{pool_address.lower()}:{days}"
    cached = _POOL_VOLUME_CACHE.get(cache_key)
    if cached:
        ttl = _POOL_VOLUME_FAILURE_COOLDOWN if cached.get("failed") else _POOL_VOLUME_CACHE_TTL
        if time.time() - cached["fetched_at"] < ttl:
            if cached.get("failed"):
                raise RuntimeError(f"Pool volume fetch on cooldown after a recent failure ({pool_address})")
            return cached["candles"]
    try:
        url = _GECKOTERMINAL_OHLCV_URL.format(gecko_network, pool_address, "day")
        resp = requests.get(url, params={"aggregate": 1, "limit": days, "currency": "usd"}, timeout=5)
        resp.raise_for_status()
        data = resp.json()
        ohlcv_list = data.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
        candles = sorted(
            ({"ts": row[0], "volume_usd": row[5]} for row in ohlcv_list),
            key=lambda c: c["ts"],
        )
        _POOL_VOLUME_CACHE[cache_key] = {"candles": candles, "fetched_at": time.time()}
        return candles
    except Exception:
        _POOL_VOLUME_CACHE[cache_key] = {"failed": True, "fetched_at": time.time()}
        raise


def get_pool_volume_24h_usd(pool_address: str, gecko_network: str = "base") -> float:
    """Rolling 24h pool volume in USD — NOT the current incomplete UTC
    day candle. Est. APR used to call get_pool_volume_usd(..., days=1)
    and take candles[-1], which is today's partial day (often far below
    a full day's volume by morning ET). That alone made Est. APR read
    ~2–5× too low vs vfat.io and vs our own since-tracked APR.

    Prefer GeckoTerminal's pool attribute volume_usd.h24; fall back to
    summing the last 24 hourly OHLCV candles if the attribute is missing."""
    cache_key = f"{gecko_network}:{pool_address.lower()}:24h"
    cached = _POOL_VOLUME_CACHE.get(cache_key)
    if cached:
        ttl = _POOL_VOLUME_FAILURE_COOLDOWN if cached.get("failed") else _POOL_VOLUME_CACHE_TTL
        if time.time() - cached["fetched_at"] < ttl:
            if cached.get("failed"):
                raise RuntimeError(f"Pool 24h volume fetch on cooldown after a recent failure ({pool_address})")
            return cached["volume_24h_usd"]
    try:
        volume_24h = None
        pool_url = _GECKOTERMINAL_POOL_URL.format(gecko_network, pool_address)
        resp = requests.get(pool_url, timeout=5)
        resp.raise_for_status()
        attrs = resp.json().get("data", {}).get("attributes", {}) or {}
        vol_attr = attrs.get("volume_usd")
        if isinstance(vol_attr, dict) and vol_attr.get("h24") is not None:
            volume_24h = float(vol_attr["h24"])
        elif vol_attr is not None and not isinstance(vol_attr, dict):
            # Older/odd payloads sometimes expose a bare number.
            volume_24h = float(vol_attr)

        if volume_24h is None:
            ohlcv_url = _GECKOTERMINAL_OHLCV_URL.format(gecko_network, pool_address, "hour")
            resp = requests.get(
                ohlcv_url, params={"aggregate": 1, "limit": 24, "currency": "usd"}, timeout=5
            )
            resp.raise_for_status()
            ohlcv_list = resp.json().get("data", {}).get("attributes", {}).get("ohlcv_list", [])
            if not ohlcv_list:
                raise RuntimeError(f"No 24h volume data for pool {pool_address}")
            volume_24h = sum(float(row[5]) for row in ohlcv_list)

        _POOL_VOLUME_CACHE[cache_key] = {"volume_24h_usd": volume_24h, "fetched_at": time.time()}
        return volume_24h
    except Exception:
        _POOL_VOLUME_CACHE[cache_key] = {"failed": True, "fetched_at": time.time()}
        raise


# ── History storage (portfolio-level and per-position) ─────────────────────
def _history_file_path(name: str) -> str:
    return os.path.join(HISTORY_DIR, f"history_{name}.json")


def _closed_positions_file_path() -> str:
    return os.path.join(HISTORY_DIR, "closed_positions.json")


def append_history_snapshot(name: str, snapshot: dict):
    path = _history_file_path(name)
    with _history_lock:
        history = _read_json_locked(path, [])
        history.append(snapshot)
        _write_json_locked(path, history)


def load_history(name: str) -> list:
    return _read_json_locked(_history_file_path(name), [])


# ── Persistent baseline tracking (Railway volume) ───────────────────────────
# Needed for P&L (no cost-basis data exists on-chain for a raw Uniswap V3
# NFT — same "since we started tracking" approach as snuggle-tracker) and
# for a fees-earned-over-time APR (the NPM has no cumulative-fees counter;
# tokensOwed resets to 0 on every collect(), so "lifetime fees" isn't
# available the way it was for Snuggle's vault struct).
HISTORY_DIR = os.environ.get("HISTORY_DIR", "/data")
_history_lock = threading.Lock()
SNAPSHOT_INTERVAL = 3600  # 1 hour


def _known_positions_file_path() -> str:
    return os.path.join(HISTORY_DIR, "known_positions.json")


def _read_json_locked(path: str, default):
    try:
        with open(path, "r") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            try:
                return json.load(f)
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write_json_locked(path: str, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            json.dump(data, f)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def fetch_all_positions(wallet: str):
    """Loops every chain in va.CHAINS, and within each chain every
    protocol, fetching whatever's currently open. Positions come back
    tagged with 'chain' and 'protocol' so callers/UI can distinguish
    them (and so history/baseline keys stay unique across chains and
    protocols, since token IDs are only unique per-contract).

    Discovery is per-PROTOCOL, not per-chain — Base mixes 'dynamic'
    protocols (Uniswap, Pancake: direct-hold, discovered via Alchemy)
    with Aerodrome's 'known_exists_only' (ownership genuinely varies —
    checked directly: one known position is held by the Sickle itself,
    the other by an actual gauge — so no single expected owner to
    verify against, just existence). Optimism/mainnet use
    'known_owner_check' (a fixed known Sickle, no factory available).

    Caveat: for 'known_*' protocols, the supplied wallet is NOT used to
    find the position — there's no reliable discovery for these, so
    they always report their hardcoded known tokenIds regardless of
    which wallet was queried. Only matters if this app is ever pointed
    at a wallet other than DEFAULT_WALLET, which isn't the current use
    case.

    Returns ({"base": sickle_address_or_None, ...}, positions)."""
    all_positions = []
    sickle_addresses = {}

    for chain_key, chain_cfg in va.CHAINS.items():
        w3 = get_w3(chain_key)
        if w3 is None:
            sickle_addresses[chain_key] = None
            continue

        if chain_cfg["sickle_resolution"] == "dynamic":
            sickle_address = va.resolve_sickle(w3, wallet)
        else:
            sickle_address = chain_cfg["fixed_sickle_address"]
        sickle_addresses[chain_key] = sickle_address

        for protocol_key, cfg in chain_cfg["protocols"].items():
            discovery = cfg["discovery"]

            if discovery == "dynamic":
                if sickle_address is None:
                    continue
                token_ids = va.discover_current_token_ids(w3, sickle_address, cfg["npm"])
            elif discovery == "enumerate_owner":
                token_ids = va.discover_via_enumeration(w3, cfg["expected_owner"], cfg["npm"])
            elif discovery == "known_owner_check":
                token_ids = va.check_known_token_ids(w3, cfg["expected_owner"], cfg["npm"], cfg["known_token_ids"])
            elif discovery == "known_exists_only":
                token_ids = va.check_known_token_ids_exists_only(w3, cfg["npm"], cfg["known_token_ids"])
            else:
                raise ValueError(f"Unknown discovery mode: {discovery}")

            for tid in token_ids:
                # Aerodrome's fetch_fn needs the resolved Sickle address
                # to tell staked-vs-unstaked apart and query the right
                # gauge for AERO rewards — every other protocol's
                # fetch_fn ignores an extra kwarg it doesn't declare,
                # so this stays a special case rather than a shared
                # convention that would confuse the simpler protocols.
                if protocol_key == "aerodrome":
                    p = cfg["fetch_fn"](w3, tid, sickle_address=sickle_address)
                else:
                    p = cfg["fetch_fn"](w3, tid)
                p["chain"] = chain_key
                p["chain_label"] = chain_cfg["label"]
                p["protocol"] = protocol_key
                p["protocol_label"] = cfg["label"]
                all_positions.append(p)

    return sickle_addresses, all_positions


def capture_snapshot():
    """Runs hourly. Records a baseline (value + uncollected-fees, both
    USD) for any position that doesn't have one yet — self-healing: a
    brand-new position AND a position that predates this feature both
    just get baselined at whatever their state is on the next cycle
    that sees them. Never overwrites an existing baseline."""
    if not DEFAULT_WALLET:
        return
    try:
        sickle_addresses, positions = fetch_all_positions(DEFAULT_WALLET)
        positions = enrich_with_usd(positions)
    except Exception as e:
        app.logger.warning("Snapshot capture failed: %s", e)
        return

    # Key by chain:protocol:token_id — token IDs are sequential
    # per-contract, so the same numeric ID can exist independently on
    # Base's Uniswap NPM, Base's Pancake NPM, and Optimism's Uniswap
    # NPM. Not namespacing this would silently conflate unrelated
    # positions across chains as well as across protocols.
    now = time.time()
    with _history_lock:
        known = _read_json_locked(_known_positions_file_path(), {})
        current_keys = {f"{p['chain']}:{p['protocol']}:{p['token_id']}" for p in positions}
        closed_now = [k for k in known if k not in current_keys]

        if closed_now:
            closed_list = _read_json_locked(_closed_positions_file_path(), [])
            for key in closed_now:
                last_known = known[key]
                closed_list.append({
                    "key": key,
                    "pool": last_known.get("pool"),
                    "chain": last_known.get("chain"),
                    "protocol": last_known.get("protocol"),
                    "closed_at": now,
                    "last_value_usd": last_known.get("last_value_usd"),
                })
                _append_closed_marker(key, now)
            _write_json_locked(_closed_positions_file_path(), closed_list)

        for p in positions:
            key = f"{p['chain']}:{p['protocol']}:{p['token_id']}"
            prior = known.get(key, {})
            baseline_value_usd = prior.get("baseline_value_usd")
            baseline_fees_usd = prior.get("baseline_fees_usd")
            baseline_ts = prior.get("baseline_ts")

            # A deposit or withdrawal on an existing position (rebalance,
            # increase/decrease liquidity) changes on-chain liquidity —
            # detected exactly, since it's a uint128, not a float. Without
            # this, added capital reads as a huge fake "gain" (value jumps
            # but baseline doesn't), and a withdrawal reads as a fake
            # "loss" the same way. Reset the baseline when it happens —
            # P&L becomes "since this capital level," not true lifetime
            # cash-flow-adjusted P&L, but that's a much smaller gap than
            # miscounting your own deposits as returns.
            prior_liquidity = prior.get("last_liquidity")
            liquidity_changed = prior_liquidity is not None and p["liquidity"] != prior_liquidity

            reset_applied = False
            if (baseline_value_usd is None or liquidity_changed) and p["position_value_usd"] is not None:
                baseline_value_usd = p["position_value_usd"]
                baseline_fees_usd = p["uncollected_fees_usd"] or 0.0
                baseline_ts = now
                reset_applied = True

            # Real bug found and fixed here: last_liquidity used to
            # advance every cycle regardless of whether a detected
            # change actually got applied. If a deposit landed on the
            # same cycle as a price-fetch failure (not rare — Gecko-
            # Terminal rate-limits happen often), the reset was
            # silently skipped (needs position_value_usd), but the
            # comparison point still moved to the new liquidity — so
            # the next cycle compared new-vs-new and saw no change,
            # permanently missing the reset. Confirmed as the real
            # cause of a stale baseline on a live position. Only
            # advance last_liquidity when there was nothing to reconcile,
            # or when the reconciliation actually happened — otherwise
            # keep retrying against the old value until a cycle
            # succeeds with real price data.
            next_liquidity = prior_liquidity if (liquidity_changed and not reset_applied) else p["liquidity"]

            known[key] = {
                "chain": p["chain"],
                "protocol": p["protocol"],
                "token_id": p["token_id"],
                "pool": f"{p['token0']['symbol']}/{p['token1']['symbol']}",
                "pool_address": p["pool_address"],
                "last_liquidity": next_liquidity,
                "baseline_value_usd": baseline_value_usd,
                "baseline_fees_usd": baseline_fees_usd,
                "baseline_ts": baseline_ts,
                "last_value_usd": p["position_value_usd"],
                "last_seen": now,
            }
        _write_json_locked(_known_positions_file_path(), known)

    # Portfolio-level history.
    portfolio = compute_portfolio_summary(positions)
    append_history_snapshot("portfolio", {
        "ts": now,
        "total_value_usd": portfolio["total_value_usd"],
        "total_fees_usd": portfolio["total_fees_usd"],
        "position_count": portfolio["position_count"],
        "out_of_range_count": portfolio["out_of_range_count"],
    })

    # Per-position history.
    for p in positions:
        key = f"{p['chain']}:{p['protocol']}:{p['token_id']}"
        append_history_snapshot(f"pos_{key}", {
            "ts": now,
            "value_usd": p["position_value_usd"],
            "fees_usd": p["uncollected_fees_usd"],
            "in_range": p["in_range"],
        })


def _append_closed_marker(key: str, ts: float):
    """Final marker in a closed position's own history file, so its
    chart visibly shows where it ends. Caller already holds _history_lock."""
    path = _history_file_path(f"pos_{key}")
    history = _read_json_locked(path, [])
    history.append({"ts": ts, "key": key, "closed": True})
    _write_json_locked(path, history)



# ── LP vs Hold (Sickle-level; see vs_hold.py) ─────────────────────────────
import vs_hold as vh

# 2026-12-01 00:00 UTC — earlier Sickle history is excluded from LP vs Hold.
VS_HOLD_START_TS = int(os.environ.get("VS_HOLD_START_TS", "1796083200"))
_VS_HOLD_GECKO = {"base": "base", "optimism": "optimism", "mainnet": "eth"}


def _vs_hold_file_path() -> str:
    return os.path.join(HISTORY_DIR, "vs_hold.json")


def _vs_hold_rpc(chain_key: str):
    """Alchemy URL for the chain — needed for archive reads and
    alchemy_getAssetTransfers (public Optimism RPCs support neither)."""
    if not ALCHEMY_BASE or "base-mainnet" not in ALCHEMY_BASE:
        return None
    sub = {"base": "base-mainnet", "optimism": "opt-mainnet", "mainnet": "eth-mainnet"}[chain_key]
    return ALCHEMY_BASE.replace("base-mainnet", sub)


def compute_and_cache_vs_hold():
    """Hourly. Per chain: (holdings now + withdrawn - deposited) -
    holdings at VS_HOLD_START_TS, all at today's prices.

    When VS_HOLD_START_TS changes, cached start_blocks from a prior
    window are discarded so the new cutoff takes effect.
    """
    from web3.middleware import geth_poa_middleware
    wallet = Web3.to_checksum_address(DEFAULT_WALLET)
    prior = _read_json_locked(_vs_hold_file_path(), {})
    chains, total = {}, 0.0
    for chain_key, cfg in va.CHAINS.items():
        url = _vs_hold_rpc(chain_key)
        if not url:
            continue
        try:
            w3 = Web3(Web3.HTTPProvider(url))
            w3.middleware_onion.inject(geth_poa_middleware, layer=0)
            sickle = va.resolve_sickle(w3, wallet) if cfg["sickle_resolution"] == "dynamic" else cfg["fixed_sickle_address"]
            if not sickle:
                continue
            start_block = vh.cached_start_block(prior, chain_key, VS_HOLD_START_TS)
            if not start_block:
                start_block = vh.block_at(w3, VS_HOLD_START_TS)
            r = vh.compute_chain(w3, url, chain_key, sickle, wallet, start_block)
            toks = set(r["start"]) | set(r["now"]) | set(r["in"]) | set(r["out"])
            meta = {t: va._token_meta(w3, t) for t in toks}
            dec = {t: meta[t][1] for t in toks}
            allowed = vh.allowed_tokens(toks, r["position_tokens"], {t: meta[t][0] for t in toks})
            px = get_token_prices_usd(list(allowed), _VS_HOLD_GECKO[chain_key])
            (vs, m1), (vn, m2), (vi, m3), (vo, m4) = (vh.value(r[k], px, dec, allowed) for k in ("start", "now", "in", "out"))
            missing = sorted({meta[t][0] for t in m1 + m2 + m3 + m4})
            if missing:
                raise RuntimeError(f"missing prices for {missing}")
            res = vh.result_usd(vn, vo, vi, vs)
            chains[chain_key] = {"start_block": start_block, "vs_hold_usd": res, "start_usd": vs, "now_usd": vn,
                                 "deposited_usd": vi, "withdrawn_usd": vo,
                                 "positions_start": r["positions_start"], "positions_now": r["positions_now"]}
            total += res
        except Exception as e:
            app.logger.warning("vs-hold %s failed: %s", chain_key, e)
            # Keep a sticky start_block only when the cached window still matches.
            sticky = vh.cached_start_block(prior, chain_key, VS_HOLD_START_TS)
            chains[chain_key] = {"error": str(e)[:200], "start_block": sticky}
    ok = [c for c in chains.values() if "vs_hold_usd" in c]
    complete = bool(ok) and len(ok) == len(chains)
    start_sum = sum(c.get("start_usd", 0.0) for c in ok) if complete else 0.0
    dep_sum = sum(c.get("deposited_usd", 0.0) for c in ok) if complete else 0.0
    out = {
        "computed_at": time.time(), "start_ts": VS_HOLD_START_TS, "chains": chains,
        # Only report a total when every chain computed — a partial total would mislead
        "total_vs_hold_usd": total if complete else None,
        "total_vs_hold_pct": vh.result_pct(total, start_sum, dep_sum) if complete else None,
    }
    _write_json_locked(_vs_hold_file_path(), out)
    app.logger.info("vs-hold computed: total=%s chains=%s", out["total_vs_hold_usd"],
                    {k: round(v.get("vs_hold_usd", 0), 2) for k, v in chains.items()})


def _snapshot_loop():
    while True:
        try:
            capture_snapshot()
        except Exception as e:
            app.logger.error("Snapshot loop error: %s", e)
        try:
            compute_and_cache_vs_hold()
        except Exception as e:
            app.logger.error("vs-hold error: %s", e)
        time.sleep(SNAPSHOT_INTERVAL)


# USD-pegged stables only — not BTC wrappers. Used to decide which
# side of a pool to quote the range bar in dollars.
_USD_STABLE_SYMBOLS = {
    "USDC", "USDBC", "USDC.E", "USDT", "DAI", "USD+", "USDS",
    "PYUSD", "GHO", "LUSD", "CRVUSD", "USDCE", "USDB",
}


def _is_usd_stable(symbol) -> bool:
    if not symbol:
        return False
    return symbol.upper().replace(" ", "") in _USD_STABLE_SYMBOLS


def _range_quote_label(symbol: str) -> str:
    """WETH is ETH for display; everything else keeps its ticker."""
    if not symbol:
        return "Price"
    up = symbol.upper()
    if up == "WETH":
        return "ETH"
    return symbol


def usd_range_prices(sym0, sym1, current_price, price_lower, price_upper, price0, price1):
    """Turn Uniswap V3 token1/token0 pool prices into USD of the
    volatile token, for the range bar.

    Pool price is always token1 per token0 (human units). The $ prefix
    on the bar used to imply those ratios were dollars; they aren't,
    except when token1 is already a USD stable (WETH/USDC).

    Quote token0 in USD unless token0 itself is the stable — then
    invert and quote token1 so USDC/VVV shows VVV dollars, not ~$1.
    When neither side is a stable, convert via token1's USD price
    (WETH/cbBTC → ETH dollars = (cbBTC per WETH) × cbBTC USD).

    Returns (lo, hi, cur, quote_symbol) with lo < hi after inversion,
    or (None, None, None, None) if conversion isn't possible."""
    if not current_price or not price_lower or not price_upper:
        return None, None, None, None
    if current_price <= 0 or price_lower <= 0 or price_upper <= 0:
        return None, None, None, None

    stable0, stable1 = _is_usd_stable(sym0), _is_usd_stable(sym1)

    if stable0 and not stable1:
        if not price0:
            return None, None, None, None
        # Invert: pool is token1 per USD-stable, we want USD per token1.
        lo = price0 / price_upper
        hi = price0 / price_lower
        cur = price0 / current_price
        return lo, hi, cur, sym1

    # token1 stable (already ~USD per token0), both volatile, or both
    # stable: scale token1/token0 by token1's USD price.
    if not price1:
        return None, None, None, None
    lo = price_lower * price1
    hi = price_upper * price1
    cur = current_price * price1
    return lo, hi, cur, sym0


def enrich_with_usd(positions: list) -> list:
    """Adds USD values and range-bar-support fields. Fields are None
    where price data wasn't available — never fabricated.

    Prices are looked up per-chain (grouped, not all together) — a
    token address on Optimism is a different contract than the same
    symbol on Base, and GeckoTerminal scopes its token_price lookup by
    network. Querying everything under one network would silently
    return no price for the other chain's tokens rather than a wrong
    one, but "silently missing" for an entire chain isn't much better —
    worth doing properly."""
    positions_by_chain = {}
    for p in positions:
        positions_by_chain.setdefault(p["chain"], []).append(p)

    prices = {}
    for chain_key, chain_positions in positions_by_chain.items():
        gecko_network = va.CHAINS[chain_key]["gecko_network"]
        addresses = []
        for p in chain_positions:
            addresses.append(p["token0"]["address"])
            addresses.append(p["token1"]["address"])
            if p.get("reward_token_address"):
                addresses.append(p["reward_token_address"])
        prices.update(get_token_prices_usd(addresses, gecko_network))

    for p in positions:
        price0 = prices.get(p["token0"]["address"].lower())
        price1 = prices.get(p["token1"]["address"].lower())

        position_value_usd = None
        if price0 is not None and price1 is not None:
            position_value_usd = p["amount0"] * price0 + p["amount1"] * price1
        p["position_value_usd"] = position_value_usd

        fees_usd = None
        if price0 is not None and price1 is not None:
            fees_usd = p["uncollected_fees0"] * price0 + p["uncollected_fees1"] * price1
        p["uncollected_fees_usd"] = fees_usd

        pending_reward_usd = None
        if p.get("pending_reward") is not None and p.get("reward_token_address"):
            reward_price = prices.get(p["reward_token_address"].lower())
            if reward_price is not None:
                pending_reward_usd = p["pending_reward"] * reward_price
        p["pending_reward_usd"] = pending_reward_usd

        # Range bar: convert pool token1/token0 ratios into USD of the
        # volatile token so the $ labels are actual dollars. % away and
        # range width are then computed on those USD prices (same
        # formulas); after inversion the cheaper bound stays on the left.
        # Raw pool ratios are kept for anything that still wants them.
        cp, pl, pu = p.get("current_price"), p.get("price_lower"), p.get("price_upper")
        p["pool_price"] = cp
        p["pool_price_lower"] = pl
        p["pool_price_upper"] = pu

        lo_usd, hi_usd, cur_usd, quote_sym = usd_range_prices(
            p["token0"].get("symbol"), p["token1"].get("symbol"),
            cp, pl, pu, price0, price1,
        )
        if lo_usd is not None:
            p["price_lower"], p["price_upper"], p["current_price"] = lo_usd, hi_usd, cur_usd
            p["range_quote_symbol"] = _range_quote_label(quote_sym)
            cp, pl, pu = cur_usd, lo_usd, hi_usd
        else:
            p["range_quote_symbol"] = None

        pct_from_lower = pct_from_upper = None
        if cp and pl is not None and pu is not None and cp > 0:
            pct_from_lower = (cp - pl) / cp * 100.0
            pct_from_upper = (pu - cp) / cp * 100.0
        p["pct_from_lower"] = pct_from_lower
        p["pct_from_upper"] = pct_from_upper

        if pl and pu and pl > 0:
            p["range_width_pct"] = (pu - pl) / pl * 100.0
        else:
            p["range_width_pct"] = None

    return positions


def compute_portfolio_summary(positions: list) -> dict:
    total_value_usd = sum(p["position_value_usd"] for p in positions if p["position_value_usd"] is not None)
    total_fees_usd = sum(p["uncollected_fees_usd"] for p in positions if p["uncollected_fees_usd"] is not None)
    pnl_positions = [p for p in positions if p.get("pnl_usd") is not None]
    total_pnl_usd = sum(p["pnl_usd"] for p in pnl_positions) if pnl_positions else None
    return {
        "total_value_usd": total_value_usd if total_value_usd > 0 else None,
        "total_fees_usd": total_fees_usd if total_fees_usd > 0 else None,
        "total_pnl_usd": total_pnl_usd,
        "position_count": len(positions),
        "out_of_range_count": sum(1 for p in positions if not p["in_range"]),
    }


def attach_estimated_apr(positions: list) -> list:
    """Estimates APR from recent pool fees for THIS position:
    rolling 24h volume × fee rate × (position liquidity / in-range
    pool liquidity) / position value × 365. Same shape as
    $/day × 365 / value — the share step is what turns pool-wide
    volume into what this concentrated position earns while in range.

    Available immediately (no wait for 'APR (since tracked)'). Not a
    promise of future returns: volume and active liquidity move.

    Dedupes by pool_address within one call — positions sharing a pool
    only trigger one 24h volume fetch. get_pool_volume_24h_usd()'s
    30-minute cache covers reuse across separate requests."""
    volume_cache_this_call = {}
    for p in positions:
        if not p["in_range"]:
            p["estimated_apr_pct"] = 0.0
            p["estimated_fees_per_day_usd"] = 0.0
            continue
        if not p.get("pool_active_liquidity") or not p.get("position_value_usd"):
            p["estimated_apr_pct"] = None
            p["estimated_fees_per_day_usd"] = None
            continue

        cache_key = (p["chain"], p["pool_address"].lower())
        if cache_key not in volume_cache_this_call:
            gecko_network = va.CHAINS[p["chain"]]["gecko_network"]
            try:
                volume_cache_this_call[cache_key] = get_pool_volume_24h_usd(
                    p["pool_address"], gecko_network
                )
            except Exception as e:
                app.logger.warning("Pool volume fetch failed for estimated APR (%s): %s", p["pool_address"], e)
                volume_cache_this_call[cache_key] = None

        volume_24h_usd = volume_cache_this_call[cache_key]
        if volume_24h_usd is None:
            p["estimated_apr_pct"] = None
            p["estimated_fees_per_day_usd"] = None
            continue

        fee_fraction = p["fee_tier"] / 1_000_000
        daily_pool_fees_usd = volume_24h_usd * fee_fraction
        share = p["liquidity"] / p["pool_active_liquidity"]
        your_daily_fees_usd = daily_pool_fees_usd * share
        p["estimated_fees_per_day_usd"] = your_daily_fees_usd
        p["estimated_apr_pct"] = (your_daily_fees_usd / p["position_value_usd"]) * 365 * 100
    return positions


def attach_pnl_and_apr(positions: list) -> list:
    """Read-only — the background snapshot loop is the sole writer of
    known_positions.json, avoiding two code paths racing on the same
    file. A position with no recorded baseline yet (brand new, next
    snapshot cycle hasn't run) gets None, never a fabricated number.

    APR here is "fees earned since we started tracking, annualized" —
    NOT true lifetime APR (no cumulative-fee counter exists on-chain
    for a raw Uniswap V3 NFT the way Snuggle's vault provided one).
    Forced to 0 whenever the position is currently out of range,
    regardless of what it earned earlier in the tracked window, since
    an out-of-range position earns zero trading fees right now — a
    stale nonzero APR from before it left the range would be
    misleading about its current state.

    One known limitation: if fees were manually collected during the
    tracked window, uncollected_fees_usd drops and this would compute
    a negative "fees earned" — clamped to 0 rather than shown negative,
    since a negative APR from a collect() is more confusing than
    informative. That does mean a just-collected position under-reports
    its true earnings for that window."""
    known = _read_json_locked(_known_positions_file_path(), {})
    now = time.time()
    for p in positions:
        key = f"{p['chain']}:{p['protocol']}:{p['token_id']}"
        entry = known.get(key)
        baseline_value = entry.get("baseline_value_usd") if entry else None
        baseline_fees = entry.get("baseline_fees_usd") if entry else None
        baseline_ts = entry.get("baseline_ts") if entry else None

        pnl_usd = pnl_pct = apr_pct = None
        if baseline_value is not None and baseline_value > 0 and p["position_value_usd"] is not None:
            pnl_usd = p["position_value_usd"] - baseline_value
            pnl_pct = pnl_usd / baseline_value * 100.0

        if (not p["in_range"]):
            apr_pct = 0.0
        elif (baseline_fees is not None and baseline_ts is not None
                and p["uncollected_fees_usd"] is not None and p["position_value_usd"]):
            days_tracked = (now - baseline_ts) / 86400.0
            fees_earned = max(0.0, p["uncollected_fees_usd"] - baseline_fees)
            if days_tracked > 0.5 and p["position_value_usd"] > 0:
                apr_pct = fees_earned / p["position_value_usd"] * (365.0 / days_tracked) * 100.0

        p["baseline_value_usd"] = baseline_value
        p["pnl_usd"] = pnl_usd
        p["pnl_pct"] = pnl_pct
        p["apr_pct"] = apr_pct
    return positions


@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/api/positions")
def api_positions():
    wallet = request.args.get("wallet", "").strip() or DEFAULT_WALLET
    if not wallet:
        return jsonify({"error": "No wallet specified and no default wallet configured"}), 400
    if not wallet.startswith("0x") or len(wallet) != 42:
        return jsonify({"error": "Invalid wallet address"}), 400

    cache_key = f"positions:{wallet.lower()}"
    bust = request.args.get("bust", "0") == "1"
    cached = _cache.get(cache_key)
    if not bust and cached and time.time() - cached["fetched_at"] < CACHE_TTL:
        return jsonify({**cached, "cached": True})

    try:
        sickle_addresses, positions = fetch_all_positions(wallet)
        positions = enrich_with_usd(positions)
        positions = attach_pnl_and_apr(positions)
        positions = attach_estimated_apr(positions)
    except Exception as e:
        app.logger.error("Position fetch failed for %s: %s", wallet, e)
        stale = _stale_cache.get(cache_key)
        if stale:
            app.logger.warning("Serving stale data for %s", wallet)
            return jsonify({**stale, "cached": True, "stale": True})
        return jsonify({"error": str(e)}), 500

    portfolio = compute_portfolio_summary(positions)
    vsh = _read_json_locked(_vs_hold_file_path(), {})
    portfolio["total_vs_hold_usd"] = vsh.get("total_vs_hold_usd")
    portfolio["total_vs_hold_pct"] = vsh.get("total_vs_hold_pct")
    # Always expose the configured window so the UI label is correct even
    # before the first vs_hold.json cache write.
    portfolio["vs_hold_start_ts"] = vsh.get("start_ts") or VS_HOLD_START_TS
    portfolio["vs_hold_computed_at"] = vsh.get("computed_at")
    result = {
        "sickle_addresses": sickle_addresses,
        "positions": positions,
        "portfolio": portfolio,
        "fetched_at": time.time(),
    }
    _cache[cache_key] = result
    _stale_cache[cache_key] = result
    return jsonify({**result, "cached": False})


@app.route("/api/debug/baseline/<path:pos_key>")
def api_debug_baseline(pos_key):
    """Read-only diagnostic — returns the stored baseline entry and
    recorded history for one position, so a suspicious P&L number can
    be checked against real stored data instead of guessed at. Already
    behind the same Basic Auth as everything else."""
    known = _read_json_locked(_known_positions_file_path(), {})
    entry = known.get(pos_key)
    history = load_history(f"pos_{pos_key}")
    return jsonify({
        "key": pos_key,
        "entry": entry,
        "history_count": len(history),
        "history_first_5": history[:5],
        "history_last_5": history[-5:],
    })


@app.route("/api/debug/reset-baseline/<path:pos_key>", methods=["POST"])
def api_debug_reset_baseline(pos_key):
    """Read-write diagnostic — resets one position's stored baseline to
    its current live value. For a baseline that was captured wrong (a
    since-fixed pricing bug at the time, not a missed deposit — the
    normal liquidity-change reset already covers real deposits), this
    is the correction path. Same auth as everything else."""
    wallet = request.args.get("wallet", "").strip() or DEFAULT_WALLET
    if not wallet:
        return jsonify({"error": "No wallet configured"}), 400
    try:
        _, positions = fetch_all_positions(wallet)
        positions = enrich_with_usd(positions)
    except Exception as e:
        return jsonify({"error": f"Failed to fetch current positions: {e}"}), 500

    match = next((p for p in positions if f"{p['chain']}:{p['protocol']}:{p['token_id']}" == pos_key), None)
    if match is None:
        return jsonify({"error": f"No live position found matching {pos_key}"}), 404
    if match.get("position_value_usd") is None:
        return jsonify({"error": "Live position has no current USD value yet"}), 409

    with _history_lock:
        known = _read_json_locked(_known_positions_file_path(), {})
        entry = known.get(pos_key, {})
        old_baseline = entry.get("baseline_value_usd")
        entry["baseline_value_usd"] = match["position_value_usd"]
        entry["baseline_fees_usd"] = match.get("uncollected_fees_usd") or 0.0
        entry["baseline_ts"] = time.time()
        entry["last_liquidity"] = match["liquidity"]
        known[pos_key] = entry
        _write_json_locked(_known_positions_file_path(), known)

    return jsonify({
        "key": pos_key,
        "old_baseline_value_usd": old_baseline,
        "new_baseline_value_usd": match["position_value_usd"],
    })


@app.route("/api/debug/volume-split-history")
def api_debug_volume_split_history():
    """Read-only diagnostic — daily volume for the 0.30% and 0.05%
    Base WETH/USDC pools over N days, to check whether the volume
    split between tiers is stable or swings meaningfully day to day
    (a real hedge candidate) vs. moving together (not much of one)."""
    days = int(request.args.get("days", 30))
    pool_030 = "0x6c561B446416E1A00E8E93E221854d6eA4171372"
    pool_005 = "0xd0b53d9277642d899df5c87a3966a349a798f224"

    try:
        candles_030 = get_pool_volume_usd(pool_030, days, "base")
        candles_005 = get_pool_volume_usd(pool_005, days, "base")
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    by_ts_030 = {c["ts"]: c["volume_usd"] for c in candles_030}
    by_ts_005 = {c["ts"]: c["volume_usd"] for c in candles_005}
    common_ts = sorted(set(by_ts_030) & set(by_ts_005))

    rows = []
    for ts in common_ts:
        v030, v005 = by_ts_030[ts], by_ts_005[ts]
        total = v030 + v005
        rows.append({
            "ts": ts, "vol_030": v030, "vol_005": v005,
            "pct_005_of_combined": (v005 / total * 100) if total > 0 else None,
        })

    shares = [r["pct_005_of_combined"] for r in rows if r["pct_005_of_combined"] is not None]
    summary = None
    if shares:
        summary = {
            "days_compared": len(shares),
            "min_pct_005": min(shares), "max_pct_005": max(shares),
            "avg_pct_005": sum(shares) / len(shares),
        }
    return jsonify({"summary": summary, "rows": rows})


@app.route("/api/debug/range-compare")
def api_debug_range_compare():
    """Read-only diagnostic — compares a matching-width concentrated
    range across the user's current pool and named candidate pools,
    using real on-chain state and the exact same verified liquidity
    math (_amounts_for_liquidity, _tick_to_sqrt_price) the real position
    fetchers use, not a re-derived approximation."""
    import math
    target_usd = float(request.args.get("target_usd", 243.0))
    range_pct = float(request.args.get("range_pct", 0.101))
    weth_dec, usdc_dec = 18, 6

    candidates = [
        ("Your current pool: Uniswap V3 0.30%", "0x6c561B446416E1A00E8E93E221854d6eA4171372", 0.003, va.UNISWAP_POOL_ABI),
        ("Uniswap V3 0.05%", "0xd0b53d9277642d899df5c87a3966a349a798f224", 0.0005, va.UNISWAP_POOL_ABI),
        ("Aerodrome Slipstream 0.05%", "0x3fe04a59ebd38cf06080a6f60a98d124eb59392a", 0.0005, va.AERODROME_POOL_ABI),
    ]
    tick_spacing_ext = [{
        "inputs": [], "name": "tickSpacing",
        "outputs": [{"internalType": "int24", "name": "", "type": "int24"}],
        "stateMutability": "view", "type": "function",
    }]

    w3 = get_w3("base")
    if w3 is None:
        return jsonify({"error": "Base RPC not configured"}), 500

    results = []
    for label, pool_address, fee_fraction, base_pool_abi in candidates:
        try:
            pool = w3.eth.contract(address=Web3.to_checksum_address(pool_address), abi=base_pool_abi + tick_spacing_ext)
            slot0 = pool.functions.slot0().call()
            sqrt_price_x96, current_tick = slot0[0], slot0[1]
            active_liquidity = pool.functions.liquidity().call()
            tick_spacing = pool.functions.tickSpacing().call()

            sqrt_price = sqrt_price_x96 / (2 ** 96)
            decimal_adjustment = 10 ** (weth_dec - usdc_dec)
            weth_price_usd = (sqrt_price ** 2) * decimal_adjustment

            price_lower_target = weth_price_usd * (1 - range_pct)
            price_upper_target = weth_price_usd * (1 + range_pct)
            raw_lower = price_lower_target / decimal_adjustment
            raw_upper = price_upper_target / decimal_adjustment
            tick_lower_raw = math.log(raw_lower) / math.log(1.0001)
            tick_upper_raw = math.log(raw_upper) / math.log(1.0001)
            tick_lower = int(round(tick_lower_raw / tick_spacing)) * tick_spacing
            tick_upper = int(round(tick_upper_raw / tick_spacing)) * tick_spacing

            sqrt_lower = va._tick_to_sqrt_price(tick_lower)
            sqrt_upper = va._tick_to_sqrt_price(tick_upper)
            amt0_per_l, amt1_per_l = va._amounts_for_liquidity(sqrt_price, sqrt_lower, sqrt_upper, 1)
            usd_per_l = (amt0_per_l / (10 ** weth_dec)) * weth_price_usd + (amt1_per_l / (10 ** usdc_dec))
            new_liquidity = target_usd / usd_per_l if usd_per_l > 0 else 0
            share = new_liquidity / (active_liquidity + new_liquidity) if (active_liquidity + new_liquidity) > 0 else 0

            try:
                daily_volume_usd = get_pool_volume_24h_usd(pool_address, "base")
            except Exception:
                daily_volume_usd = None

            apr_pct = None
            if daily_volume_usd is not None:
                your_daily_fees_usd = daily_volume_usd * fee_fraction * share
                apr_pct = (your_daily_fees_usd / target_usd) * 365 * 100

            results.append({
                "label": label, "pool_address": pool_address,
                "weth_price_usd": weth_price_usd, "current_tick": current_tick,
                "tick_spacing": tick_spacing, "computed_range": [tick_lower, tick_upper],
                "active_liquidity": active_liquidity, "your_share_pct": share * 100,
                "daily_volume_usd": daily_volume_usd, "resulting_apr_pct": apr_pct,
            })
        except Exception as e:
            results.append({"label": label, "pool_address": pool_address, "error": str(e)})

    return jsonify({"target_usd": target_usd, "range_pct": range_pct, "results": results})


@app.route("/api/health")
def health():
    return jsonify({"ok": True, "rpc_configured": bool(ALCHEMY_BASE)})


_RANGE_TO_SECONDS = {"7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400, "all": None}


@app.route("/api/history")
def api_history():
    range_key = request.args.get("range", "30d")
    if range_key not in _RANGE_TO_SECONDS:
        return jsonify({"error": "range must be one of: 7d, 30d, 90d, all"}), 400
    history = load_history("portfolio")
    window_seconds = _RANGE_TO_SECONDS[range_key]
    if window_seconds is not None:
        cutoff = time.time() - window_seconds
        history = [s for s in history if s["ts"] >= cutoff]
    return jsonify({"snapshots": history, "range": range_key})


@app.route("/api/history/<int:token_id>")
def api_position_history(token_id):
    range_key = request.args.get("range", "30d")
    protocol = request.args.get("protocol", "uniswap")
    chain = request.args.get("chain", "base")
    if range_key not in _RANGE_TO_SECONDS:
        return jsonify({"error": "range must be one of: 7d, 30d, 90d, all"}), 400
    if chain not in va.CHAINS:
        return jsonify({"error": f"chain must be one of: {', '.join(va.CHAINS)}"}), 400
    if protocol not in va.CHAINS[chain]["protocols"]:
        return jsonify({"error": f"protocol must be one of: {', '.join(va.CHAINS[chain]['protocols'])} for chain {chain}"}), 400
    history = load_history(f"pos_{chain}:{protocol}:{token_id}")
    window_seconds = _RANGE_TO_SECONDS[range_key]
    if window_seconds is not None:
        cutoff = time.time() - window_seconds
        history = [s for s in history if s["ts"] >= cutoff]
    return jsonify({"snapshots": history, "range": range_key, "token_id": token_id, "protocol": protocol, "chain": chain})


@app.route("/api/closed")
def api_closed_positions():
    closed = _read_json_locked(_closed_positions_file_path(), [])
    closed_sorted = sorted(closed, key=lambda c: c["closed_at"], reverse=True)
    return jsonify({"closed": closed_sorted})


@app.route("/api/pool-volume/<int:token_id>")
def api_pool_volume(token_id):
    range_key = request.args.get("range", "30d")
    protocol = request.args.get("protocol", "uniswap")
    chain = request.args.get("chain", "base")
    if range_key not in _VOLUME_RANGE_DAYS:
        return jsonify({"error": "range must be one of: 7d, 30d, 60d, 90d, 180d"}), 400
    if chain not in va.CHAINS:
        return jsonify({"error": f"chain must be one of: {', '.join(va.CHAINS)}"}), 400
    if protocol not in va.CHAINS[chain]["protocols"]:
        return jsonify({"error": f"protocol must be one of: {', '.join(va.CHAINS[chain]['protocols'])} for chain {chain}"}), 400

    known = _read_json_locked(_known_positions_file_path(), {})
    entry = known.get(f"{chain}:{protocol}:{token_id}")
    pool_address = entry.get("pool_address") if entry else None
    if not pool_address:
        return jsonify({"error": "Pool address not yet known for this position — "
                                  "check back after the next snapshot cycle."}), 404
    try:
        gecko_network = va.CHAINS[chain]["gecko_network"]
        candles = get_pool_volume_usd(pool_address, _VOLUME_RANGE_DAYS[range_key], gecko_network)
    except Exception as e:
        app.logger.warning("Pool volume fetch failed for %s: %s", pool_address, e)
        return jsonify({"error": "Volume data unavailable right now"}), 502
    return jsonify({"candles": candles, "range": range_key, "token_id": token_id, "protocol": protocol, "chain": chain})


_snapshot_thread = threading.Thread(target=_snapshot_loop, daemon=True)
_snapshot_thread.start()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), debug=True)

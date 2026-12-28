"""Spot USD prices + CoinGecko / GeckoTerminal onchain helpers.

Price resolution for ``get_token_prices_usd``:

1. USD stables (USDC, USDT, …) → pegged at ``$1.00``
2. Tokens listed on Coinbase → free public spot API
   (``https://api.coinbase.com/v2/prices/{PRODUCT}/spot``), ~15s TTL
3. Everything else, or Coinbase errors/timeouts → CoinGecko Pro onchain
   when ``COINGECKO_API_KEY`` is set, otherwise public GeckoTerminal

Pool volume / OHLCV still use CoinGecko / GeckoTerminal only.
Caching keeps last-good prices and pool volumes across transient errors
so callers do not blank USD values and APRs to ``—``.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

import requests

logger = logging.getLogger(__name__)

_GECKOTERMINAL_PUBLIC_BASE = "https://api.geckoterminal.com/api/v2"
_COINGECKO_PRO_ONCHAIN_BASE = "https://pro-api.coingecko.com/api/v3/onchain"
_PRO_API_KEY_HEADER = "x-cg-pro-api-key"

_COINBASE_SPOT_URL = "https://api.coinbase.com/v2/prices/{product}/spot"

# Coinbase spot — keep short so portfolio tracks live CMC-ish prices.
_COINBASE_SPOT_CACHE_TTL = 15
_COINBASE_SPOT_STALE_MAX_AGE = 3600
_COINBASE_TIMEOUT = 3.0

# Gecko onchain prices — also short; long-tail tokens still refresh quickly.
# Positions response cache is separate (app.CACHE_TTL).
_TOKEN_PRICE_CACHE_TTL = 15
# How long a prior successful price map may be served after a fetch error.
_TOKEN_PRICE_STALE_MAX_AGE = 3600

_POOL_VOLUME_CACHE_TTL = 1800
_POOL_VOLUME_FAILURE_COOLDOWN = 600

_TOKEN_PRICE_CACHE: dict[str, dict[str, Any]] = {}
_POOL_VOLUME_CACHE: dict[str, dict[str, Any]] = {}
_COINBASE_SPOT_CACHE: dict[str, dict[str, Any]] = {}

# Wrapped / major tickers → Coinbase product pair. Wrappers price as the
# underlying (WETH→ETH, cbBTC/WBTC→BTC) so spot matches CMC majors.
_COINBASE_PRODUCT_BY_SYMBOL: dict[str, str] = {
    "ETH": "ETH-USD",
    "WETH": "ETH-USD",
    "BTC": "BTC-USD",
    "WBTC": "BTC-USD",
    "CBBTC": "BTC-USD",
    "VVV": "VVV-USD",
    "SOL": "SOL-USD",
    "TAO": "TAO-USD",
    "AERO": "AERO-USD",
    "XAERO": "AERO-USD",
    "CAKE": "CAKE-USD",
    "OP": "OP-USD",
}

# Well-known addresses when callers omit symbols (vs-hold, diagnostics).
_COINBASE_PRODUCT_BY_ADDRESS: dict[str, str] = {
    # WETH — Base / Optimism
    "0x4200000000000000000000000000000000000006": "ETH-USD",
    # WETH — Ethereum
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": "ETH-USD",
    # cbBTC — Base
    "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": "BTC-USD",
    # WBTC — Ethereum
    "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": "BTC-USD",
    # VVV (Venice Token) — Base
    "0xacfe6019ed1a7dc6f7b508c02d1b04ec88cc21bf": "VVV-USD",
    # AERO — pre-merger Aerodrome token (Base)
    "0x940181a94a35a4569e4529a3cdfb74e38fd98631": "AERO-USD",
    # AERO — post-merger Aero token used as Slipstream gauge emissions
    "0x3f5bf3edac59d650d8fdf9657a71f2f904a3a4ee": "AERO-USD",
    # xAERO receipt token (LeafVoter emissions mint) — 1:1 with AERO spot
    "0x6cdda0e730744dc6ff67654b35350adad05ecee7": "AERO-USD",
}

# USD-pegged stables — same set used for range-bar quoting in app.py.
_USD_STABLE_SYMBOLS = {
    "USDC", "USDBC", "USDC.E", "USDT", "DAI", "USD+", "USDS",
    "PYUSD", "GHO", "LUSD", "CRVUSD", "USDCE", "USDB",
}

_USD_STABLE_ADDRESSES = {
    # Base USDC / USDbC
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
    "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca",
    # Optimism native USDC / bridged USDC.e
    "0x0b2c639c533813f4aa9d7837caf62653d097ff85",
    "0x7f5c764cbc14f9669b88837ca1490cca17c31607",
    # Ethereum USDC / USDT / DAI
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
    "0xdac17f958d2ee523a2206206994597c13d831ec7",
    "0x6b175474e89094c44da98b954eedeac495271d0f",
}


def coingecko_api_key() -> str:
    return (os.environ.get("COINGECKO_API_KEY") or "").strip()


def uses_pro_api() -> bool:
    return bool(coingecko_api_key())


def onchain_base_url() -> str:
    if uses_pro_api():
        return _COINGECKO_PRO_ONCHAIN_BASE
    return _GECKOTERMINAL_PUBLIC_BASE


def onchain_headers() -> dict[str, str]:
    key = coingecko_api_key()
    if not key:
        return {}
    return {_PRO_API_KEY_HEADER: key}


def onchain_url(path: str) -> str:
    """Build a full URL for an onchain path like ``/networks/eth/pools/...``."""
    if not path.startswith("/"):
        path = "/" + path
    return onchain_base_url() + path


def onchain_get(
    path: str,
    *,
    params: Optional[dict] = None,
    timeout: float = 8,
) -> requests.Response:
    """GET an onchain endpoint with Pro auth when configured."""
    headers = onchain_headers()
    return requests.get(
        onchain_url(path),
        params=params,
        headers=headers or None,
        timeout=timeout,
    )


def clear_caches() -> None:
    """Test helper — drop in-memory price/volume caches."""
    _TOKEN_PRICE_CACHE.clear()
    _POOL_VOLUME_CACHE.clear()
    _COINBASE_SPOT_CACHE.clear()


def _normalize_symbol(symbol: Optional[str]) -> str:
    if not symbol:
        return ""
    return symbol.upper().replace(" ", "")


def is_usd_stable(address: Optional[str] = None, symbol: Optional[str] = None) -> bool:
    """True for USD-pegged stables (not BTC wrappers)."""
    if address and address.lower() in _USD_STABLE_ADDRESSES:
        return True
    return _normalize_symbol(symbol) in _USD_STABLE_SYMBOLS


def coinbase_product_for(
    address: Optional[str] = None,
    symbol: Optional[str] = None,
) -> Optional[str]:
    """Return a Coinbase ``BASE-USD`` product id, or None if unlisted."""
    if address:
        product = _COINBASE_PRODUCT_BY_ADDRESS.get(address.lower())
        if product:
            return product
    sym = _normalize_symbol(symbol)
    if not sym:
        return None
    return _COINBASE_PRODUCT_BY_SYMBOL.get(sym)


def fetch_coinbase_spot_usd(product: str) -> Optional[float]:
    """USD spot for a Coinbase product (e.g. ``ETH-USD``).

    Uses a short fresh TTL and serves last-good within stale max age on
    errors. Returns None when Coinbase has no usable price (caller should
    fall back to CoinGecko).
    """
    if not product:
        return None
    now = time.time()
    cached = _COINBASE_SPOT_CACHE.get(product)
    if cached and "price" in cached:
        age = now - cached["fetched_at"]
        if age < _COINBASE_SPOT_CACHE_TTL:
            return cached["price"]

    url = _COINBASE_SPOT_URL.format(product=product)
    try:
        resp = requests.get(url, timeout=_COINBASE_TIMEOUT)
        if resp.status_code == 404:
            logger.info("Coinbase has no spot product %s", product)
            return None
        resp.raise_for_status()
        amount = resp.json().get("data", {}).get("amount")
        if amount is None:
            raise ValueError(f"missing amount for {product}")
        price = float(amount)
        _COINBASE_SPOT_CACHE[product] = {"price": price, "fetched_at": now}
        return price
    except Exception as e:
        logger.warning("Coinbase spot fetch failed (%s): %s", product, e)
        if cached and "price" in cached and (now - cached["fetched_at"]) < _COINBASE_SPOT_STALE_MAX_AGE:
            logger.warning(
                "Serving stale Coinbase spot for %s (age=%.0fs)",
                product,
                now - cached["fetched_at"],
            )
            return cached["price"]
        return None


def _get_gecko_token_prices_usd(addresses: list, gecko_network: str) -> dict:
    """CoinGecko / GeckoTerminal onchain USD prices (fallback path)."""
    if not addresses:
        return {}
    unique = sorted(set(a.lower() for a in addresses))
    cache_key = gecko_network
    cached = _TOKEN_PRICE_CACHE.get(cache_key)
    now = time.time()

    if cached and "prices" in cached:
        age = now - cached["fetched_at"]
        if age < _TOKEN_PRICE_CACHE_TTL:
            return {addr: cached["prices"][addr] for addr in unique if addr in cached["prices"]}

    path = f"/simple/networks/{gecko_network}/token_price/{','.join(unique)}"
    try:
        resp = onchain_get(path, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        token_prices = data.get("data", {}).get("attributes", {}).get("token_prices", {}) or {}
        parsed = {addr.lower(): float(price) for addr, price in token_prices.items() if price is not None}
        # Merge into prior map so a partial batch does not drop other tokens.
        merged = dict(cached["prices"]) if cached and "prices" in cached else {}
        merged.update(parsed)
        _TOKEN_PRICE_CACHE[cache_key] = {"prices": merged, "fetched_at": now}
        return {addr: merged[addr] for addr in unique if addr in merged}
    except Exception as e:
        logger.warning("Onchain price fetch failed (%s): %s", gecko_network, e)
        if cached and "prices" in cached and (now - cached["fetched_at"]) < _TOKEN_PRICE_STALE_MAX_AGE:
            logger.warning(
                "Serving stale onchain prices for %s (age=%.0fs)",
                gecko_network,
                now - cached["fetched_at"],
            )
            return {addr: cached["prices"][addr] for addr in unique if addr in cached["prices"]}
        return {}


def get_token_prices_usd(
    addresses: list,
    gecko_network: str = "base",
    symbols: Optional[dict] = None,
) -> dict:
    """USD prices keyed by lowercased token address.

    Resolution order per token: USD-stable peg → Coinbase spot → CoinGecko
    onchain. ``symbols`` is an optional ``{address: symbol}`` map (any case)
    used to route wrappers like WETH/cbBTC and long-tail tickers.

    On Coinbase/network errors, returns last-good Coinbase spots and/or the
    last successful Gecko map when still within stale max age.
    """
    if not addresses:
        return {}
    unique = sorted(set(a.lower() for a in addresses))
    symbol_by_addr: dict[str, str] = {}
    if symbols:
        for addr, sym in symbols.items():
            if addr is None:
                continue
            symbol_by_addr[str(addr).lower()] = sym

    result: dict[str, float] = {}
    need_gecko: list[str] = []
    # product → [addresses]
    coinbase_addrs: dict[str, list[str]] = {}

    for addr in unique:
        sym = symbol_by_addr.get(addr)
        if is_usd_stable(addr, sym):
            result[addr] = 1.0
            continue
        product = coinbase_product_for(addr, sym)
        if product:
            coinbase_addrs.setdefault(product, []).append(addr)
        else:
            need_gecko.append(addr)

    for product, addrs in coinbase_addrs.items():
        price = fetch_coinbase_spot_usd(product)
        if price is not None:
            for addr in addrs:
                result[addr] = price
        else:
            # Coinbase miss / error with no stale → Gecko fallback.
            need_gecko.extend(addrs)

    if need_gecko:
        gecko = _get_gecko_token_prices_usd(need_gecko, gecko_network)
        for addr, price in gecko.items():
            # Prefer Coinbase/stable already resolved; only fill gaps.
            result.setdefault(addr, price)

    return {addr: result[addr] for addr in unique if addr in result}


def get_pool_volume_usd(pool_address: str, days: int, gecko_network: str = "base") -> list:
    """Daily OHLCV volume candles for a pool.

    Failures keep the last successful candle list (with a short refetch
    cooldown) instead of replacing it with a failure-only entry.
    """
    cache_key = f"{gecko_network}:{pool_address.lower()}:{days}"
    cached = _POOL_VOLUME_CACHE.get(cache_key)
    now = time.time()

    if cached:
        cooldown_until = cached.get("cooldown_until") or 0
        if now < cooldown_until:
            if "candles" in cached:
                return cached["candles"]
            raise RuntimeError(
                f"Pool volume fetch on cooldown after a recent failure ({pool_address})"
            )
        if "candles" in cached and (now - cached["fetched_at"]) < _POOL_VOLUME_CACHE_TTL:
            return cached["candles"]

    try:
        path = f"/networks/{gecko_network}/pools/{pool_address}/ohlcv/day"
        resp = onchain_get(
            path,
            params={"aggregate": 1, "limit": days, "currency": "usd"},
            timeout=5,
        )
        resp.raise_for_status()
        data = resp.json()
        ohlcv_list = data.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
        candles = sorted(
            ({"ts": row[0], "volume_usd": row[5]} for row in ohlcv_list),
            key=lambda c: c["ts"],
        )
        _POOL_VOLUME_CACHE[cache_key] = {"candles": candles, "fetched_at": now}
        return candles
    except Exception:
        if cached and "candles" in cached:
            _POOL_VOLUME_CACHE[cache_key] = {
                "candles": cached["candles"],
                "fetched_at": cached["fetched_at"],
                "cooldown_until": now + _POOL_VOLUME_FAILURE_COOLDOWN,
                "stale": True,
            }
            logger.warning(
                "Pool volume fetch failed for %s; serving stale candles",
                pool_address,
            )
            return cached["candles"]
        _POOL_VOLUME_CACHE[cache_key] = {
            "failed": True,
            "fetched_at": now,
            "cooldown_until": now + _POOL_VOLUME_FAILURE_COOLDOWN,
        }
        raise


def get_pool_volume_24h_usd(pool_address: str, gecko_network: str = "base") -> float:
    """Rolling 24h pool volume in USD.

    Prefer the pool attribute ``volume_usd.h24``; fall back to summing the
    last 24 hourly OHLCV candles. Transient errors keep the last good value.
    """
    cache_key = f"{gecko_network}:{pool_address.lower()}:24h"
    cached = _POOL_VOLUME_CACHE.get(cache_key)
    now = time.time()

    if cached:
        cooldown_until = cached.get("cooldown_until") or 0
        if now < cooldown_until:
            if "volume_24h_usd" in cached:
                return cached["volume_24h_usd"]
            raise RuntimeError(
                f"Pool 24h volume fetch on cooldown after a recent failure ({pool_address})"
            )
        if "volume_24h_usd" in cached and (now - cached["fetched_at"]) < _POOL_VOLUME_CACHE_TTL:
            return cached["volume_24h_usd"]

    try:
        volume_24h = None
        pool_path = f"/networks/{gecko_network}/pools/{pool_address}"
        resp = onchain_get(pool_path, timeout=5)
        resp.raise_for_status()
        attrs = resp.json().get("data", {}).get("attributes", {}) or {}
        vol_attr = attrs.get("volume_usd")
        if isinstance(vol_attr, dict) and vol_attr.get("h24") is not None:
            volume_24h = float(vol_attr["h24"])
        elif vol_attr is not None and not isinstance(vol_attr, dict):
            volume_24h = float(vol_attr)

        if volume_24h is None:
            ohlcv_path = f"/networks/{gecko_network}/pools/{pool_address}/ohlcv/hour"
            resp = onchain_get(
                ohlcv_path,
                params={"aggregate": 1, "limit": 24, "currency": "usd"},
                timeout=5,
            )
            resp.raise_for_status()
            ohlcv_list = resp.json().get("data", {}).get("attributes", {}).get("ohlcv_list", [])
            if not ohlcv_list:
                raise RuntimeError(f"No 24h volume data for pool {pool_address}")
            volume_24h = sum(float(row[5]) for row in ohlcv_list)

        _POOL_VOLUME_CACHE[cache_key] = {"volume_24h_usd": volume_24h, "fetched_at": now}
        return volume_24h
    except Exception:
        if cached and "volume_24h_usd" in cached:
            _POOL_VOLUME_CACHE[cache_key] = {
                "volume_24h_usd": cached["volume_24h_usd"],
                "fetched_at": cached["fetched_at"],
                "cooldown_until": now + _POOL_VOLUME_FAILURE_COOLDOWN,
                "stale": True,
            }
            logger.warning(
                "Pool 24h volume fetch failed for %s; serving stale value",
                pool_address,
            )
            return cached["volume_24h_usd"]
        _POOL_VOLUME_CACHE[cache_key] = {
            "failed": True,
            "fetched_at": now,
            "cooldown_until": now + _POOL_VOLUME_FAILURE_COOLDOWN,
        }
        raise

"""CoinGecko Pro / GeckoTerminal onchain HTTP helpers.

When ``COINGECKO_API_KEY`` is set, requests go to CoinGecko's Pro onchain
API (``https://pro-api.coingecko.com/api/v3/onchain/...``) with the
``x-cg-pro-api-key`` header. Otherwise calls fall back to the public
keyless GeckoTerminal API (``https://api.geckoterminal.com/api/v2/...``).

Path suffixes match between the two hosts (minus the ``/onchain`` prefix
on Pro). Caching keeps last-good prices and pool volumes across transient
errors / rate limits so callers do not blank USD values and APRs to ``—``.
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

# Fresh price TTL — positions response is already cached ~2 minutes; this
# further batches token_price calls so we stay well under Basic's
# 100k credits/month.
_TOKEN_PRICE_CACHE_TTL = 300
# How long a prior successful price map may be served after a fetch error.
_TOKEN_PRICE_STALE_MAX_AGE = 3600

_POOL_VOLUME_CACHE_TTL = 1800
_POOL_VOLUME_FAILURE_COOLDOWN = 600

_TOKEN_PRICE_CACHE: dict[str, dict[str, Any]] = {}
_POOL_VOLUME_CACHE: dict[str, dict[str, Any]] = {}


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


def get_token_prices_usd(addresses: list, gecko_network: str = "base") -> dict:
    """USD prices keyed by lowercased token address.

    On network/rate-limit errors, returns the last successful map for this
    network when it is still within ``_TOKEN_PRICE_STALE_MAX_AGE``.
    """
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

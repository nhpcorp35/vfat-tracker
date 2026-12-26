"""usd_range_prices: peg USD stables at $1; don't scale by gecko USDC wobble."""

from __future__ import annotations

import os
import sys
import types
import unittest
from unittest.mock import patch

# Match test_auth: stub heavy native deps before importing app.
os.environ.setdefault("PASSWORD", "test-password-secret")
os.environ.pop("SESSION_SECRET", None)
os.environ.pop("USERNAME", None)

if "web3" not in sys.modules:
    web3_mod = types.ModuleType("web3")

    class _Web3:
        @staticmethod
        def to_checksum_address(addr):
            return addr

        class HTTPProvider:
            def __init__(self, *a, **k):
                pass

        def __init__(self, *a, **k):
            pass

        def is_connected(self):
            return False

    web3_mod.Web3 = _Web3
    sys.modules["web3"] = web3_mod

if "vfat_adapter" not in sys.modules:
    va_mod = types.ModuleType("vfat_adapter")
    va_mod.CHAINS = {
        "base": {"protocols": {"uniswap": {}}, "gecko_network": "base"},
    }
    va_mod.PANCAKE_MASTERCHEF_V3 = "0x0000000000000000000000000000000000000000"
    va_mod.CAKE_TOKEN_BASE = "0x0000000000000000000000000000000000000000"
    va_mod.MASTERCHEF_V3_ABI = []
    va_mod.AERODROME_GAUGE_ABI = []
    va_mod.AERODROME_KNOWN_TOKEN_IDS = []
    sys.modules["vfat_adapter"] = va_mod

if "vs_hold" not in sys.modules:
    vh_mod = types.ModuleType("vs_hold")
    vh_mod.compute_vs_hold = lambda *a, **k: {}
    sys.modules["vs_hold"] = vh_mod

with patch("threading.Thread") as _thread_cls:
    _thread_cls.return_value.start = lambda: None
    import app as tracker  # noqa: E402

usd_range_prices = tracker.usd_range_prices
_is_usd_stable = tracker._is_usd_stable


class UsdStableDetectTest(unittest.TestCase):
    def test_known_stables(self):
        self.assertTrue(_is_usd_stable("USDC"))
        self.assertTrue(_is_usd_stable("usdc"))
        self.assertTrue(_is_usd_stable("USDT"))
        self.assertTrue(_is_usd_stable("DAI"))
        self.assertFalse(_is_usd_stable("WETH"))
        self.assertFalse(_is_usd_stable("cbBTC"))
        self.assertFalse(_is_usd_stable(None))


class UsdRangePricesTest(unittest.TestCase):
    def test_weth_usdc_ignores_gecko_usdc_price(self):
        # Pool is already USDC per WETH. Gecko saying USDC=$0.995 must NOT
        # drag ETH from 1579 down to ~1571 (the Dec 26 portfolio bug).
        pool_cur, pool_lo, pool_hi = 1579.0, 1471.0, 1740.0
        lo, hi, cur, quote = usd_range_prices(
            "WETH", "USDC", pool_cur, pool_lo, pool_hi,
            price0=1579.0, price1=0.995,
        )
        self.assertEqual(quote, "WETH")
        self.assertAlmostEqual(cur, 1579.0)
        self.assertAlmostEqual(lo, 1471.0)
        self.assertAlmostEqual(hi, 1740.0)

    def test_weth_usdc_ignores_gecko_usdc_above_one(self):
        lo, hi, cur, quote = usd_range_prices(
            "WETH", "USDC", 1579.0, 1471.0, 1740.0,
            price0=1580.0, price1=1.0035,
        )
        self.assertEqual(quote, "WETH")
        self.assertAlmostEqual(cur, 1579.0)
        self.assertAlmostEqual(lo, 1471.0)
        self.assertAlmostEqual(hi, 1740.0)

    def test_weth_usdc_works_without_gecko_prices(self):
        # Stable quote no longer depends on CoinGecko availability.
        lo, hi, cur, quote = usd_range_prices(
            "WETH", "USDC", 1579.0, 1471.0, 1740.0,
            price0=None, price1=None,
        )
        self.assertEqual(quote, "WETH")
        self.assertAlmostEqual(cur, 1579.0)
        self.assertAlmostEqual(lo, 1471.0)
        self.assertAlmostEqual(hi, 1740.0)

    def test_usdc_vvv_inverts_with_stable_pegged_at_one(self):
        # Pool = VVV per USDC (token1/token0). Quote USD per VVV = 1/pool.
        # price0 (gecko USDC=0.995) must NOT scale the result.
        pool_cur = 0.03  # VVV per USDC → ~$33.33 per VVV
        pool_lo, pool_hi = 0.02857, 0.04296  # ≈ $35.00 – $23.28 inverted
        lo, hi, cur, quote = usd_range_prices(
            "USDC", "VVV", pool_cur, pool_lo, pool_hi,
            price0=0.995, price1=33.0,
        )
        self.assertEqual(quote, "VVV")
        self.assertAlmostEqual(cur, 1.0 / pool_cur)
        self.assertAlmostEqual(lo, 1.0 / pool_hi)
        self.assertAlmostEqual(hi, 1.0 / pool_lo)
        self.assertLess(lo, hi)

    def test_weth_cbbtc_still_scales_by_btc_usd(self):
        # Neither side is a USD stable — keep (cbBTC/WETH) × cbBTC USD.
        pool_cur = 0.018  # cbBTC per WETH
        btc_usd = 87555.0
        lo, hi, cur, quote = usd_range_prices(
            "WETH", "cbBTC", pool_cur, 0.016, 0.020,
            price0=1576.0, price1=btc_usd,
        )
        self.assertEqual(quote, "WETH")
        self.assertAlmostEqual(cur, pool_cur * btc_usd)
        self.assertAlmostEqual(lo, 0.016 * btc_usd)
        self.assertAlmostEqual(hi, 0.020 * btc_usd)

    def test_both_volatile_requires_price1(self):
        lo, hi, cur, quote = usd_range_prices(
            "WETH", "cbBTC", 0.018, 0.016, 0.020,
            price0=1576.0, price1=None,
        )
        self.assertIsNone(lo)
        self.assertIsNone(hi)
        self.assertIsNone(cur)
        self.assertIsNone(quote)

    def test_invalid_inputs(self):
        self.assertEqual(
            usd_range_prices("WETH", "USDC", 0, 1, 2, 1, 1),
            (None, None, None, None),
        )
        self.assertEqual(
            usd_range_prices("WETH", "USDC", None, 1, 2, 1, 1),
            (None, None, None, None),
        )


class RangeWidthPctTest(unittest.TestCase):
    def test_allen_full_is_twice_half(self):
        lo, hi = 1471.0, 1740.0
        half = (hi - lo) / (hi + lo) * 100.0
        full = half * 2.0
        # Matches screenshot case: half ≈ 8.4%, full ≈ 16.8%.
        self.assertAlmostEqual(half, 8.377, places=2)
        self.assertAlmostEqual(full, 16.755, places=2)


class UsdRangeHtmlTest(unittest.TestCase):
    def test_width_label_format_in_index(self):
        path = os.path.join(os.path.dirname(__file__), "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("formatRangeWidthLabel", html)
        self.assertIn("WIDTH ${Number(full).toFixed(1)}% (±${Number(half).toFixed(1)}%)", html)
        self.assertNotIn("sleeve", html.lower())


if __name__ == "__main__":
    unittest.main()

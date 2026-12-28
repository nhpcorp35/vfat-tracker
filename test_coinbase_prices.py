"""Coinbase-primary spot pricing, Gecko fallback, stable peg, short TTL."""

import os
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.pop("COINGECKO_API_KEY", None)

import coingecko as cg  # noqa: E402

WETH_BASE = "0x4200000000000000000000000000000000000006"
USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
CBBTC_BASE = "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf"
VVV_BASE = "0xacfE6019Ed1A7Dc6f7B508C02d1b04ec88cC21bf"
AERO_POST_MERGER = "0x3f5bF3EdAc59d650D8fDf9657a71F2f904A3a4Ee"
AERO_LEGACY = "0x940181a94A35A4569E4529A3CDfB74e38FD98631"
XAERO = "0x6cdda0e730744dc6ff67654b35350adad05ecee7"
LONG_TAIL = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


class CoinbaseRoutingTestCase(unittest.TestCase):
    def setUp(self):
        cg.clear_caches()

    def tearDown(self):
        cg.clear_caches()

    def test_product_by_symbol_wrappers(self):
        self.assertEqual(cg.coinbase_product_for(symbol="WETH"), "ETH-USD")
        self.assertEqual(cg.coinbase_product_for(symbol="cbBTC"), "BTC-USD")
        self.assertEqual(cg.coinbase_product_for(symbol="WBTC"), "BTC-USD")
        self.assertEqual(cg.coinbase_product_for(symbol="VVV"), "VVV-USD")
        self.assertEqual(cg.coinbase_product_for(symbol="SOL"), "SOL-USD")
        self.assertEqual(cg.coinbase_product_for(symbol="TAO"), "TAO-USD")
        self.assertEqual(cg.coinbase_product_for(symbol="AERO"), "AERO-USD")
        self.assertEqual(cg.coinbase_product_for(symbol="xAERO"), "AERO-USD")
        self.assertIsNone(cg.coinbase_product_for(symbol="RANDOM"))

    def test_product_by_known_address(self):
        self.assertEqual(cg.coinbase_product_for(address=WETH_BASE), "ETH-USD")
        self.assertEqual(cg.coinbase_product_for(address=CBBTC_BASE), "BTC-USD")
        self.assertEqual(cg.coinbase_product_for(address=VVV_BASE), "VVV-USD")
        self.assertEqual(cg.coinbase_product_for(address=AERO_POST_MERGER), "AERO-USD")
        self.assertEqual(cg.coinbase_product_for(address=AERO_LEGACY), "AERO-USD")
        self.assertEqual(cg.coinbase_product_for(address=XAERO), "AERO-USD")

    def test_usd_stable_detection(self):
        self.assertTrue(cg.is_usd_stable(symbol="USDC"))
        self.assertTrue(cg.is_usd_stable(address=USDC_BASE))
        self.assertFalse(cg.is_usd_stable(symbol="WETH"))
        self.assertFalse(cg.is_usd_stable(symbol="cbBTC"))


class CoinbaseSpotCacheTestCase(unittest.TestCase):
    def setUp(self):
        cg.clear_caches()

    def tearDown(self):
        cg.clear_caches()

    @patch("coingecko.requests.get")
    def test_spot_fetch_and_fresh_ttl(self, mock_get):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"data": {"amount": "2500.5", "base": "ETH", "currency": "USD"}}
        mock_get.return_value = resp

        self.assertEqual(cg.fetch_coinbase_spot_usd("ETH-USD"), 2500.5)
        self.assertEqual(mock_get.call_count, 1)
        self.assertIn("ETH-USD", mock_get.call_args.args[0])

        # Within TTL — no second HTTP call.
        self.assertEqual(cg.fetch_coinbase_spot_usd("ETH-USD"), 2500.5)
        self.assertEqual(mock_get.call_count, 1)

        # Expire fresh TTL → refetch.
        cg._COINBASE_SPOT_CACHE["ETH-USD"]["fetched_at"] = (
            time.time() - (cg._COINBASE_SPOT_CACHE_TTL + 1)
        )
        resp.json.return_value = {"data": {"amount": "2510.0", "base": "ETH", "currency": "USD"}}
        self.assertEqual(cg.fetch_coinbase_spot_usd("ETH-USD"), 2510.0)
        self.assertEqual(mock_get.call_count, 2)

    @patch("coingecko.requests.get")
    def test_spot_stale_on_error(self, mock_get):
        ok = MagicMock()
        ok.status_code = 200
        ok.raise_for_status = MagicMock()
        ok.json.return_value = {"data": {"amount": "100.0"}}
        mock_get.return_value = ok
        self.assertEqual(cg.fetch_coinbase_spot_usd("VVV-USD"), 100.0)

        cg._COINBASE_SPOT_CACHE["VVV-USD"]["fetched_at"] = (
            time.time() - (cg._COINBASE_SPOT_CACHE_TTL + 1)
        )
        fail = MagicMock()
        fail.status_code = 503
        fail.raise_for_status.side_effect = Exception("503")
        mock_get.return_value = fail
        self.assertEqual(cg.fetch_coinbase_spot_usd("VVV-USD"), 100.0)

    @patch("coingecko.requests.get")
    def test_spot_404_returns_none(self, mock_get):
        resp = MagicMock()
        resp.status_code = 404
        mock_get.return_value = resp
        self.assertIsNone(cg.fetch_coinbase_spot_usd("NOTALISTED-USD"))


class GetTokenPricesPrimaryTestCase(unittest.TestCase):
    def setUp(self):
        cg.clear_caches()
        os.environ.pop("COINGECKO_API_KEY", None)

    def tearDown(self):
        cg.clear_caches()
        os.environ.pop("COINGECKO_API_KEY", None)

    @patch("coingecko._get_gecko_token_prices_usd")
    @patch("coingecko.fetch_coinbase_spot_usd")
    def test_coinbase_primary_for_majors(self, mock_cb, mock_gecko):
        mock_cb.side_effect = lambda product: {"ETH-USD": 2500.0, "BTC-USD": 90000.0}[product]

        prices = cg.get_token_prices_usd(
            [WETH_BASE, CBBTC_BASE],
            "base",
            symbols={WETH_BASE: "WETH", CBBTC_BASE: "cbBTC"},
        )
        self.assertEqual(prices[WETH_BASE.lower()], 2500.0)
        self.assertEqual(prices[CBBTC_BASE.lower()], 90000.0)
        mock_gecko.assert_not_called()
        self.assertEqual(mock_cb.call_count, 2)

    @patch("coingecko._get_gecko_token_prices_usd")
    @patch("coingecko.fetch_coinbase_spot_usd")
    def test_stablecoin_pegged_at_one(self, mock_cb, mock_gecko):
        prices = cg.get_token_prices_usd(
            [USDC_BASE],
            "base",
            symbols={USDC_BASE: "USDC"},
        )
        self.assertEqual(prices, {USDC_BASE.lower(): 1.0})
        mock_cb.assert_not_called()
        mock_gecko.assert_not_called()

    @patch("coingecko._get_gecko_token_prices_usd")
    @patch("coingecko.fetch_coinbase_spot_usd")
    def test_gecko_fallback_for_unlisted(self, mock_cb, mock_gecko):
        mock_gecko.return_value = {LONG_TAIL: 0.42}
        prices = cg.get_token_prices_usd(
            [LONG_TAIL],
            "base",
            symbols={LONG_TAIL: "WEIRD"},
        )
        self.assertEqual(prices, {LONG_TAIL: 0.42})
        mock_cb.assert_not_called()
        mock_gecko.assert_called_once()
        self.assertEqual(mock_gecko.call_args.args[0], [LONG_TAIL])

    @patch("coingecko._get_gecko_token_prices_usd")
    @patch("coingecko.fetch_coinbase_spot_usd")
    def test_gecko_fallback_when_coinbase_fails(self, mock_cb, mock_gecko):
        mock_cb.return_value = None
        mock_gecko.return_value = {WETH_BASE.lower(): 2499.0}
        prices = cg.get_token_prices_usd([WETH_BASE], "base", symbols={WETH_BASE: "WETH"})
        self.assertEqual(prices, {WETH_BASE.lower(): 2499.0})
        mock_cb.assert_called_once_with("ETH-USD")
        mock_gecko.assert_called_once()

    @patch("coingecko._get_gecko_token_prices_usd")
    @patch("coingecko.fetch_coinbase_spot_usd")
    def test_mixed_batch_coinbase_stable_and_gecko(self, mock_cb, mock_gecko):
        mock_cb.return_value = 35.0
        mock_gecko.return_value = {LONG_TAIL: 1.25}
        prices = cg.get_token_prices_usd(
            [VVV_BASE, USDC_BASE, LONG_TAIL],
            "base",
            symbols={VVV_BASE: "VVV", USDC_BASE: "USDC", LONG_TAIL: "LONG"},
        )
        self.assertEqual(prices[VVV_BASE.lower()], 35.0)
        self.assertEqual(prices[USDC_BASE.lower()], 1.0)
        self.assertEqual(prices[LONG_TAIL], 1.25)
        mock_cb.assert_called_once_with("VVV-USD")
        # Only the long-tail address is passed to Gecko.
        self.assertEqual(mock_gecko.call_args.args[0], [LONG_TAIL])

    @patch("coingecko._get_gecko_token_prices_usd")
    @patch("coingecko.fetch_coinbase_spot_usd")
    def test_address_map_works_without_symbols(self, mock_cb, mock_gecko):
        mock_cb.return_value = 2600.0
        prices = cg.get_token_prices_usd([WETH_BASE], "base")
        self.assertEqual(prices[WETH_BASE.lower()], 2600.0)
        mock_cb.assert_called_once_with("ETH-USD")
        mock_gecko.assert_not_called()

    def test_cache_ttls_are_short(self):
        """Regression guard: spot must not sit stale for multi-minute windows."""
        self.assertLessEqual(cg._COINBASE_SPOT_CACHE_TTL, 15)
        self.assertLessEqual(cg._TOKEN_PRICE_CACHE_TTL, 15)
        self.assertGreaterEqual(cg._COINBASE_SPOT_CACHE_TTL, 10)
        self.assertGreaterEqual(cg._TOKEN_PRICE_CACHE_TTL, 10)


class AppCacheTtlTestCase(unittest.TestCase):
    def test_positions_cache_ttl_tightened(self):
        import app as tracker

        self.assertLessEqual(tracker.CACHE_TTL, 30)
        self.assertGreaterEqual(tracker.CACHE_TTL, 10)


if __name__ == "__main__":
    unittest.main()

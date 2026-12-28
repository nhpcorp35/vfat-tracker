"""Tests for CoinGecko Pro / GeckoTerminal onchain routing and stale caches.

Long-tail / unmapped addresses still hit the Gecko path (Coinbase is covered
in test_coinbase_prices.py)."""

import os
import time
import unittest
from unittest.mock import MagicMock, patch

# Ensure a clean env for routing tests before importing coingecko.
os.environ.pop("COINGECKO_API_KEY", None)

import coingecko as cg  # noqa: E402


class OnchainRoutingTestCase(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("COINGECKO_API_KEY", None)
        cg.clear_caches()

    def test_public_fallback_when_key_unset(self):
        os.environ.pop("COINGECKO_API_KEY", None)
        self.assertFalse(cg.uses_pro_api())
        self.assertEqual(cg.onchain_base_url(), "https://api.geckoterminal.com/api/v2")
        self.assertEqual(cg.onchain_headers(), {})
        self.assertEqual(
            cg.onchain_url("/simple/networks/base/token_price/0xabc"),
            "https://api.geckoterminal.com/api/v2/simple/networks/base/token_price/0xabc",
        )

    def test_pro_routing_and_header_when_key_set(self):
        os.environ["COINGECKO_API_KEY"] = "test-pro-key"
        self.assertTrue(cg.uses_pro_api())
        self.assertEqual(cg.onchain_base_url(), "https://pro-api.coingecko.com/api/v3/onchain")
        self.assertEqual(cg.onchain_headers(), {"x-cg-pro-api-key": "test-pro-key"})
        self.assertEqual(
            cg.onchain_url("/networks/eth/pools/0xpool"),
            "https://pro-api.coingecko.com/api/v3/onchain/networks/eth/pools/0xpool",
        )

    def test_blank_key_falls_back_to_public(self):
        os.environ["COINGECKO_API_KEY"] = "   "
        self.assertFalse(cg.uses_pro_api())
        self.assertEqual(cg.onchain_headers(), {})

    @patch("coingecko.requests.get")
    def test_onchain_get_attaches_pro_header(self, mock_get):
        os.environ["COINGECKO_API_KEY"] = "secret-key"
        mock_get.return_value = MagicMock(status_code=200)
        cg.onchain_get("/networks/base/pools/0x1", params={"x": 1}, timeout=3)
        mock_get.assert_called_once_with(
            "https://pro-api.coingecko.com/api/v3/onchain/networks/base/pools/0x1",
            params={"x": 1},
            headers={"x-cg-pro-api-key": "secret-key"},
            timeout=3,
        )

    @patch("coingecko.requests.get")
    def test_onchain_get_public_omits_headers(self, mock_get):
        os.environ.pop("COINGECKO_API_KEY", None)
        mock_get.return_value = MagicMock(status_code=200)
        cg.onchain_get("/simple/networks/base/token_price/0xabc")
        kwargs = mock_get.call_args.kwargs
        self.assertIsNone(kwargs.get("headers"))
        self.assertTrue(
            mock_get.call_args.args[0].startswith("https://api.geckoterminal.com/api/v2/")
        )


class TokenPriceCacheTestCase(unittest.TestCase):
    def setUp(self):
        cg.clear_caches()
        os.environ.pop("COINGECKO_API_KEY", None)

    def tearDown(self):
        cg.clear_caches()
        os.environ.pop("COINGECKO_API_KEY", None)

    @patch("coingecko.onchain_get")
    def test_price_fetch_success_and_fresh_cache(self, mock_get):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {
            "data": {"attributes": {"token_prices": {"0xAaa": "1.5", "0xbbb": "2.0"}}}
        }
        mock_get.return_value = resp

        prices = cg.get_token_prices_usd(["0xAaa", "0xBBB"], "base")
        self.assertEqual(prices, {"0xaaa": 1.5, "0xbbb": 2.0})
        self.assertEqual(mock_get.call_count, 1)

        # Fresh cache — no second HTTP call.
        prices2 = cg.get_token_prices_usd(["0xaaa"], "base")
        self.assertEqual(prices2, {"0xaaa": 1.5})
        self.assertEqual(mock_get.call_count, 1)

    @patch("coingecko.onchain_get")
    def test_stale_prices_preserved_on_transient_error(self, mock_get):
        ok = MagicMock()
        ok.raise_for_status = MagicMock()
        ok.json.return_value = {
            "data": {"attributes": {"token_prices": {"0xaaa": "10.0"}}}
        }
        mock_get.return_value = ok
        self.assertEqual(cg.get_token_prices_usd(["0xaaa"], "base"), {"0xaaa": 10.0})

        # Expire fresh TTL but keep within stale max age.
        cg._TOKEN_PRICE_CACHE["base"]["fetched_at"] = time.time() - (cg._TOKEN_PRICE_CACHE_TTL + 1)

        fail = MagicMock()
        fail.raise_for_status.side_effect = Exception("429 Too Many Requests")
        mock_get.return_value = fail

        prices = cg.get_token_prices_usd(["0xaaa"], "base")
        self.assertEqual(prices, {"0xaaa": 10.0})

    @patch("coingecko.onchain_get")
    def test_empty_on_error_without_prior_cache(self, mock_get):
        fail = MagicMock()
        fail.raise_for_status.side_effect = Exception("timeout")
        mock_get.return_value = fail
        self.assertEqual(cg.get_token_prices_usd(["0xaaa"], "base"), {})


class PoolVolumeCacheTestCase(unittest.TestCase):
    def setUp(self):
        cg.clear_caches()
        os.environ.pop("COINGECKO_API_KEY", None)

    def tearDown(self):
        cg.clear_caches()
        os.environ.pop("COINGECKO_API_KEY", None)

    @patch("coingecko.onchain_get")
    def test_ohlcv_success(self, mock_get):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {
            "data": {"attributes": {"ohlcv_list": [[100, 1, 2, 3, 4, 50.0], [90, 1, 2, 3, 4, 25.0]]}}
        }
        mock_get.return_value = resp
        candles = cg.get_pool_volume_usd("0xpool", 7, "base")
        self.assertEqual(candles, [{"ts": 90, "volume_usd": 25.0}, {"ts": 100, "volume_usd": 50.0}])
        path = mock_get.call_args.args[0]
        self.assertIn("/networks/base/pools/0xpool/ohlcv/day", path)

    @patch("coingecko.onchain_get")
    def test_ohlcv_preserves_stale_on_error(self, mock_get):
        ok = MagicMock()
        ok.raise_for_status = MagicMock()
        ok.json.return_value = {
            "data": {"attributes": {"ohlcv_list": [[1, 0, 0, 0, 0, 99.0]]}}
        }
        mock_get.return_value = ok
        first = cg.get_pool_volume_usd("0xpool", 7, "base")
        self.assertEqual(first[0]["volume_usd"], 99.0)

        key = "base:0xpool:7"
        cg._POOL_VOLUME_CACHE[key]["fetched_at"] = time.time() - (cg._POOL_VOLUME_CACHE_TTL + 1)

        fail = MagicMock()
        fail.raise_for_status.side_effect = Exception("429")
        mock_get.return_value = fail
        stale = cg.get_pool_volume_usd("0xpool", 7, "base")
        self.assertEqual(stale[0]["volume_usd"], 99.0)
        self.assertTrue(cg._POOL_VOLUME_CACHE[key].get("stale"))

    @patch("coingecko.onchain_get")
    def test_volume_24h_from_pool_attribute(self, mock_get):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {
            "data": {"attributes": {"volume_usd": {"h24": "1234.5"}}}
        }
        mock_get.return_value = resp
        vol = cg.get_pool_volume_24h_usd("0xpool", "eth")
        self.assertEqual(vol, 1234.5)
        self.assertIn("/networks/eth/pools/0xpool", mock_get.call_args.args[0])

    @patch("coingecko.onchain_get")
    def test_volume_24h_preserves_stale_on_error(self, mock_get):
        ok = MagicMock()
        ok.raise_for_status = MagicMock()
        ok.json.return_value = {
            "data": {"attributes": {"volume_usd": {"h24": "500"}}}
        }
        mock_get.return_value = ok
        self.assertEqual(cg.get_pool_volume_24h_usd("0xpool", "base"), 500.0)

        key = "base:0xpool:24h"
        cg._POOL_VOLUME_CACHE[key]["fetched_at"] = time.time() - (cg._POOL_VOLUME_CACHE_TTL + 1)

        fail = MagicMock()
        fail.raise_for_status.side_effect = Exception("502")
        mock_get.return_value = fail
        self.assertEqual(cg.get_pool_volume_24h_usd("0xpool", "base"), 500.0)

    @patch("coingecko.onchain_get")
    def test_volume_24h_raises_without_prior_cache(self, mock_get):
        fail = MagicMock()
        fail.raise_for_status.side_effect = Exception("429")
        mock_get.return_value = fail
        with self.assertRaises(Exception):
            cg.get_pool_volume_24h_usd("0xpool", "base")


if __name__ == "__main__":
    unittest.main()

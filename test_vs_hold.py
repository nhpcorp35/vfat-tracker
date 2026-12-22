"""Unit tests for LP vs Hold start-window behavior.

Covers the Dec 1, 2026 cutoff: cached start blocks from earlier windows
must not stick, block_at must land on/after the cutoff, and the USD math
must treat only post-cutoff start holdings + flows as capital.
"""
import sys
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

# vs_hold imports web3 / vfat_adapter at module load; stub them so these
# unit tests run without compiling native web3 wheels in slim CI images.
if "web3" not in sys.modules:
    web3_mod = types.ModuleType("web3")

    class _Web3:
        @staticmethod
        def to_checksum_address(addr):
            return addr

    web3_mod.Web3 = _Web3
    sys.modules["web3"] = web3_mod

if "vfat_adapter" not in sys.modules:
    va_mod = types.ModuleType("vfat_adapter")
    va_mod.CHAINS = {}
    va_mod.PANCAKE_MASTERCHEF_V3 = "0x0000000000000000000000000000000000000000"
    va_mod.CAKE_TOKEN_BASE = "0x0000000000000000000000000000000000000000"
    va_mod.MASTERCHEF_V3_ABI = []
    va_mod.AERODROME_GAUGE_ABI = []
    va_mod.AERODROME_KNOWN_TOKEN_IDS = []
    sys.modules["vfat_adapter"] = va_mod

# test_auth (and similar) may have left a lightweight vs_hold stub in
# sys.modules; always load the real module for these unit tests.
_prior = sys.modules.get("vs_hold")
if _prior is not None and not hasattr(_prior, "block_at"):
    del sys.modules["vs_hold"]

import vs_hold as vh  # noqa: E402


# 2026-12-01 00:00 UTC — same default as app.VS_HOLD_START_TS
DEC1_2026_TS = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
SEP12_2026_TS = int(datetime(2026, 9, 12, tzinfo=timezone.utc).timestamp())


class FakeBlock:
    def __init__(self, ts):
        self._ts = ts

    def __getitem__(self, key):
        if key == "timestamp":
            return self._ts
        raise KeyError(key)


class FakeEth:
    def __init__(self, timestamps_by_block=None, block_number=None, timestamp_fn=None):
        self._ts = dict(timestamps_by_block or {})
        self._timestamp_fn = timestamp_fn
        self.block_number = block_number if block_number is not None else max(self._ts)

    def get_block(self, n):
        if self._timestamp_fn is not None:
            return FakeBlock(self._timestamp_fn(n))
        return FakeBlock(self._ts[n])


class FakeW3:
    def __init__(self, timestamps_by_block=None, block_number=None, timestamp_fn=None):
        self.eth = FakeEth(timestamps_by_block, block_number=block_number, timestamp_fn=timestamp_fn)


class TestStartTimestampDefault(unittest.TestCase):
    def test_dec1_2026_unix(self):
        self.assertEqual(DEC1_2026_TS, 1796083200)

    def test_app_default_literal_is_dec1(self):
        """Production default in app.py must be Dec 1 2026 UTC (not Sep 12)."""
        import pathlib
        import re
        src = pathlib.Path(__file__).with_name("app.py").read_text()
        m = re.search(
            r'VS_HOLD_START_TS = int\(os\.environ\.get\("VS_HOLD_START_TS", "(\d+)"\)\)',
            src,
        )
        self.assertIsNotNone(m, "VS_HOLD_START_TS default not found in app.py")
        self.assertEqual(int(m.group(1)), DEC1_2026_TS)
        self.assertNotIn("1789171200", src)  # old Sep 12 default must be gone

    def test_ui_formats_dec1_from_start_ts(self):
        """static/index.html fmtVsHoldSince must render Dec 1 for the new cutoff."""
        import pathlib
        import re
        html = pathlib.Path(__file__).with_name("static").joinpath("index.html").read_text()
        self.assertIn("fmtVsHoldSince", html)
        self.assertIn("vs_hold_start_ts", html)
        self.assertNotIn("since Sep 12", html)
        # Fallback unix in the formatter matches Dec 1.
        self.assertRegex(html, r"1796083200")


class TestPositionCardPnlColumn(unittest.TestCase):
    """Position cards must surface P&L as a full-size stat column, not tiny text under holdings."""

    @classmethod
    def setUpClass(cls):
        import pathlib
        cls.html = pathlib.Path(__file__).with_name("static").joinpath("index.html").read_text()

    def _pos_grid_section(self):
        """Extract the pos-grid template block from renderPositions."""
        import re
        m = re.search(
            r'<div class="pos-grid">(?P<body>.*?)</div>\s*<div class="fees-row">',
            self.html,
            re.DOTALL,
        )
        self.assertIsNotNone(m, "pos-grid block not found in static/index.html")
        return m.group("body")

    def test_dedicated_pnl_stat_column_present(self):
        grid = self._pos_grid_section()
        self.assertIn('stat-label">P&amp;L<', grid)
        self.assertIn("${pnlBlock}", grid)
        # Dollar + % use large .stat-value typography with pnl color class (built above the grid).
        self.assertIn('stat-value ${pnl.cls}', self.html)
        self.assertIn("${pnl.usdStr}", self.html)
        self.assertIn("${pnl.pctStr}", self.html)
        self.assertIn("const pnlBlock = pnl", self.html)

    def test_no_tiny_pnl_under_current_holdings(self):
        grid = self._pos_grid_section()
        self.assertNotIn("pnl-sub", grid)
        self.assertNotIn("${pnlLine}", grid)
        self.assertNotIn("PnL collecting baseline", self.html)
        # Holdings cell should still show amounts + USD, without a nested PnL line.
        self.assertIn("Current Holdings", grid)
        self.assertIn("${holdingsLine}", grid)
        self.assertNotRegex(
            grid,
            r'Current Holdings</div>\s*\$\{pnl',
            msg="P&L must not sit directly under Current Holdings",
        )

    def test_baseline_missing_shows_em_dash(self):
        """While baseline is still collecting, the P&L column shows — (not tiny helper text)."""
        self.assertIn('stat-value dim">—</div>', self.html)
        self.assertNotIn("class=\"pnl-sub", self.html)

    def test_fmt_pnl_exposes_usd_and_pct_separately(self):
        """fmtPnl returns usdStr/pctStr so the card can render them as large stacked stats."""
        import re
        m = re.search(r"function fmtPnl\(usd, pct\) \{(?P<body>.*?)\n\}", self.html, re.DOTALL)
        self.assertIsNotNone(m, "fmtPnl not found")
        body = m.group("body")
        self.assertIn("usdStr", body)
        self.assertIn("pctStr", body)
        self.assertIn("return { cls, usdStr, pctStr, text }", body)


class TestCachedStartBlock(unittest.TestCase):
    def test_reuses_block_when_start_ts_matches(self):
        prior = {
            "start_ts": DEC1_2026_TS,
            "chains": {"base": {"start_block": 42000000, "vs_hold_usd": 1.0}},
        }
        self.assertEqual(vh.cached_start_block(prior, "base", DEC1_2026_TS), 42000000)

    def test_invalidates_sep12_cache_when_cutoff_moves_to_dec1(self):
        """The production bug: Sep-12 start_block stuck after changing VS_HOLD_START_TS."""
        prior = {
            "start_ts": SEP12_2026_TS,
            "chains": {"base": {"start_block": 51190927, "vs_hold_usd": -70.46}},
        }
        self.assertIsNone(vh.cached_start_block(prior, "base", DEC1_2026_TS))

    def test_invalidates_when_cache_missing_start_ts(self):
        prior = {"chains": {"base": {"start_block": 51190927}}}
        self.assertIsNone(vh.cached_start_block(prior, "base", DEC1_2026_TS))

    def test_empty_cache(self):
        self.assertIsNone(vh.cached_start_block({}, "base", DEC1_2026_TS))


class TestBlockAtCutoff(unittest.TestCase):
    def test_block_at_finds_first_on_or_after_dec1(self):
        # Synthetic chain: blocks 1..5 straddle Dec 1.
        # block 3 is exactly Dec 1; block 2 is 1s before.
        ts = {
            1: DEC1_2026_TS - 100,
            2: DEC1_2026_TS - 1,
            3: DEC1_2026_TS,
            4: DEC1_2026_TS + 12,
            5: DEC1_2026_TS + 24,
        }
        w3 = FakeW3(ts)
        self.assertEqual(vh.block_at(w3, DEC1_2026_TS), 3)

    def test_block_at_skips_all_pre_dec1_blocks(self):
        # Contiguous chain so binary search mids always exist.
        first_ok = 12
        def ts_for(n):
            if n < first_ok:
                return DEC1_2026_TS - (first_ok - n) * 3600
            return DEC1_2026_TS + (n - first_ok) + 1

        w3 = FakeW3(block_number=15, timestamp_fn=ts_for)
        start = vh.block_at(w3, DEC1_2026_TS)
        self.assertEqual(start, first_ok)
        self.assertGreaterEqual(w3.eth.get_block(start)["timestamp"], DEC1_2026_TS)
        self.assertLess(w3.eth.get_block(start - 1)["timestamp"], DEC1_2026_TS)


class TestResultMath(unittest.TestCase):
    def test_result_usd_basic(self):
        # now 100, withdrawn 10, deposited 5, start 80 → (100+10-5)-80 = 25
        self.assertAlmostEqual(vh.result_usd(100, 10, 5, 80), 25.0)

    def test_result_pct_uses_start_plus_deposits(self):
        # vs_hold -70.46 on capital 903.33 ≈ -7.80%
        pct = vh.result_pct(-70.46, 800.0, 103.33)
        self.assertAlmostEqual(pct, -7.80, places=2)

    def test_result_pct_zero_capital(self):
        self.assertIsNone(vh.result_pct(1.0, 0.0, 0.0))


class TestPreDec1Exclusion(unittest.TestCase):
    """Simulated Sickle portfolios: only Dec-1 start state + post-cutoff flows count."""

    def test_pre_dec1_only_position_does_not_affect_start_holdings(self):
        """A position closed before Dec 1 is absent from start holdings → not in vs_hold."""
        # At Dec 1 start_block the Sickle holds nothing from the old Sep position.
        start_holdings_usd = 0.0
        now_usd = 137.57          # current WETH/USDC position
        deposited_usd = 136.23    # funded after Dec 1
        withdrawn_usd = 0.0
        res = vh.result_usd(now_usd, withdrawn_usd, deposited_usd, start_holdings_usd)
        # Gain ≈ fees, not the large Sep→Dec IL that showed up with a Sep 12 start.
        self.assertAlmostEqual(res, 1.34, places=2)

    def test_sep12_start_would_include_earlier_il(self):
        """Contrast: measuring from Sep 12 start holdings pulls in earlier IL."""
        start_holdings_usd = 903.33  # Sickle value on Sep 12 (includes later-closed positions)
        now_usd = 435.79
        deposited_usd = 50.0
        withdrawn_usd = 446.08       # withdrawals of closed positions etc.
        # (435.79 + 446.08 - 50) - 903.33 ≈ -71.46 — same order as the Sep-12 UI number
        res = vh.result_usd(now_usd, withdrawn_usd, deposited_usd, start_holdings_usd)
        self.assertLess(res, -50)

    def test_wallet_flows_request_from_dec1_block_not_earlier(self):
        """wallet_flows must pass fromBlock = start_block so pre-cutoff transfers are omitted."""
        captured = []

        def fake_transfers(rpc_url, **kw):
            captured.append(kw)
            return []

        with patch.object(vh, "_transfers", side_effect=fake_transfers):
            vh.wallet_flows("https://example.invalid", "base",
                            "0x" + "11" * 20, "0x" + "22" * 20, from_block=99_000_000)

        self.assertTrue(captured)
        for kw in captured:
            self.assertEqual(kw["fromBlock"], hex(99_000_000))

    def test_resolve_path_recomputes_block_after_cutoff_change(self):
        """End-to-end of the cache check used by compute_and_cache_vs_hold."""
        old_block = 51190927
        new_block = 52000001
        prior = {
            "start_ts": SEP12_2026_TS,
            "chains": {"base": {"start_block": old_block}},
        }
        cached = vh.cached_start_block(prior, "base", DEC1_2026_TS)
        self.assertIsNone(cached)

        def ts_for(n):
            # Linear ramp so binary search can land exactly on new_block.
            # new_block is the first with timestamp >= DEC1_2026_TS.
            if n < new_block:
                return DEC1_2026_TS - (new_block - n)
            return DEC1_2026_TS + (n - new_block)

        w3 = FakeW3(block_number=new_block + 10, timestamp_fn=ts_for)
        resolved = vh.block_at(w3, DEC1_2026_TS)
        self.assertEqual(resolved, new_block)
        self.assertNotEqual(resolved, old_block)


class TestValueHelpers(unittest.TestCase):
    def test_allowed_tokens_keeps_majors_drops_spam(self):
        usdc = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
        spam = "0x1111111111111111111111111111111111111111"
        symbols = {usdc: "USDC", spam: "AIRDROP"}
        allowed = vh.allowed_tokens({usdc, spam}, position_tokens=set(), symbols=symbols)
        self.assertIn(usdc, allowed)
        self.assertNotIn(spam, allowed)


if __name__ == "__main__":
    unittest.main()

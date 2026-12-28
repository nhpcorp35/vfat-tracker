"""Aerodrome Slipstream: dynamic discovery + fee_tier / estimated APR.

Covers the gap that left newly minted Slipstream positions invisible:
BASE_PROTOCOLS["aerodrome"] used known_exists_only + a hardcoded
tokenId list. Discovery must pick up Sickle-held AND gauge-staked
positions, drop burned / zero-liquidity / transferred-away ones, and
fee_tier must come from pool.fee() (not positions()' tickSpacing).
"""
from __future__ import annotations

import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

# Stub web3 before importing vfat_adapter (same pattern as test_vs_hold).
# to_checksum_address is called at module import for every constant.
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

# Always load the real adapter — other tests may have left a stub.
_prior_va = sys.modules.get("vfat_adapter")
if _prior_va is not None and not hasattr(_prior_va, "discover_aerodrome_token_ids"):
    del sys.modules["vfat_adapter"]

import vfat_adapter as va  # noqa: E402


SICKLE = "0xSickle0000000000000000000000000000000001"
GAUGE = "0xGauge00000000000000000000000000000000001"
OTHER = "0xOther00000000000000000000000000000000001"
NPM = va.AERODROME_NPM

# positions() tuple: nonce, operator, t0, t1, tickSpacing, tl, tu, liquidity, ...
def _pos(liquidity, tick_spacing=50):
    return (
        0,
        "0x0",
        "0xToken0",
        "0xToken1",
        tick_spacing,
        -100,
        100,
        liquidity,
        0,
        0,
        0,
        0,
    )


class FakeFn:
    def __init__(self, value=None, side_effect=None):
        self._value = value
        self._side_effect = side_effect

    def call(self, *a, **k):
        if self._side_effect is not None:
            return self._side_effect(*a, **k)
        return self._value


class FakeContract:
    """Minimal eth.contract stand-in; functions.<name>() returns FakeFn."""

    def __init__(self, address, owners=None, positions=None, staked=None):
        self.address = address
        self._owners = owners or {}
        self._positions = positions or {}
        self._staked = staked or {}  # (depositor, tid) -> bool

        class _Fns:
            pass

        self.functions = _Fns()
        self.functions.ownerOf = lambda tid: FakeFn(
            side_effect=lambda **kw: self._owner_of(tid)
        )
        self.functions.positions = lambda tid: FakeFn(
            side_effect=lambda **kw: self._positions_of(tid)
        )
        self.functions.stakedContains = lambda depositor, tid: FakeFn(
            side_effect=lambda **kw: self._staked.get((depositor, tid), False)
        )
        self.functions.earned = lambda account, tid: FakeFn(value=0)
        self.functions.rewardToken = lambda: FakeFn(value="0xAERO")

    def _owner_of(self, tid):
        if tid not in self._owners:
            raise Exception("ERC721: invalid token ID — nonexistent token")
        return self._owners[tid]

    def _positions_of(self, tid):
        if tid not in self._positions:
            raise Exception("no position")
        return self._positions[tid]


class FakeProvider:
    def __init__(self, transfers_by_page):
        # list of pages; each page is a list of token-id ints
        self._pages = transfers_by_page

    def make_request(self, method, params):
        assert method == "alchemy_getAssetTransfers"
        p = params[0]
        page_key = p.get("pageKey")
        idx = int(page_key) if page_key else 0
        ids = self._pages[idx] if idx < len(self._pages) else []
        transfers = [{"erc721TokenId": hex(tid)} for tid in ids]
        result = {"transfers": transfers}
        if idx + 1 < len(self._pages):
            result["pageKey"] = str(idx + 1)
        return {"result": result}


class FakeEth:
    def __init__(self, contracts):
        self._contracts = contracts  # address -> FakeContract

    def contract(self, address, abi=None):
        key = address
        if key not in self._contracts:
            # Unknown address acting as a non-gauge owner: stakedContains reverts
            c = FakeContract(address)
            c.functions.stakedContains = lambda *a: FakeFn(
                side_effect=lambda **kw: (_ for _ in ()).throw(Exception("not a gauge"))
            )
            return c
        return self._contracts[key]


class FakeW3:
    def __init__(self, provider, contracts):
        self.provider = provider
        self.eth = FakeEth(contracts)


class DiscoverAerodromeTestCase(unittest.TestCase):
    def _run(self, candidate_ids, owners, positions, staked=None, gauge_address=GAUGE):
        npm = FakeContract(NPM, owners=owners, positions=positions)
        contracts = {NPM: npm}
        if staked is not None:
            contracts[gauge_address] = FakeContract(
                gauge_address, owners={}, positions={}, staked=staked
            )
        w3 = FakeW3(FakeProvider([candidate_ids]), contracts)
        return va.discover_aerodrome_token_ids(w3, SICKLE, NPM)

    def test_includes_unstaked_sickle_held_position(self):
        ids = self._run(
            candidate_ids=[101],
            owners={101: SICKLE},
            positions={101: _pos(liquidity=1_000)},
        )
        self.assertEqual(ids, [101])

    def test_includes_gauge_staked_when_staked_contains(self):
        ids = self._run(
            candidate_ids=[202],
            owners={202: GAUGE},
            positions={202: _pos(liquidity=2_000)},
            staked={(SICKLE, 202): True},
        )
        self.assertEqual(ids, [202])

    def test_excludes_gauge_held_nft_staked_by_someone_else(self):
        """Avoid false positives: same gauge, different depositor."""
        ids = self._run(
            candidate_ids=[303],
            owners={303: GAUGE},
            positions={303: _pos(liquidity=3_000)},
            staked={(OTHER, 303): True, (SICKLE, 303): False},
        )
        self.assertEqual(ids, [])

    def test_excludes_zero_liquidity_closed_position(self):
        ids = self._run(
            candidate_ids=[404],
            owners={404: SICKLE},
            positions={404: _pos(liquidity=0)},
        )
        self.assertEqual(ids, [])

    def test_excludes_burned_nonexistent_token(self):
        # Candidate from a past Transfer-to, but NFT was burned.
        ids = self._run(
            candidate_ids=[505],
            owners={},  # ownerOf raises nonexistent
            positions={505: _pos(liquidity=1)},
        )
        self.assertEqual(ids, [])

    def test_excludes_transferred_away_to_non_gauge(self):
        ids = self._run(
            candidate_ids=[606],
            owners={606: OTHER},
            positions={606: _pos(liquidity=1_000)},
        )
        self.assertEqual(ids, [])

    def test_mixed_candidates_filter_cleanly(self):
        ids = self._run(
            candidate_ids=[1, 2, 3, 4, 5],
            owners={
                1: SICKLE,   # unstaked keep
                2: GAUGE,    # our stake keep
                3: GAUGE,    # someone else's stake drop
                4: SICKLE,   # zero liq drop
                # 5 burned — absent from owners
            },
            positions={
                1: _pos(100),
                2: _pos(200),
                3: _pos(300),
                4: _pos(0),
                5: _pos(500),
            },
            staked={(SICKLE, 2): True, (SICKLE, 3): False},
        )
        self.assertEqual(ids, [1, 2])

    def test_protocol_config_uses_dynamic_aerodrome(self):
        cfg = va.PROTOCOLS["aerodrome"]
        self.assertEqual(cfg["discovery"], "dynamic_aerodrome")
        self.assertNotIn("known_token_ids", cfg)


class AerodromeFeeTierAprTestCase(unittest.TestCase):
    """fee_tier must be pool.fee(), never positions()' tickSpacing."""

    def test_fetch_position_aerodrome_sets_fee_tier_from_pool_fee(self):
        tick_spacing = 50  # what positions() returns in the fee slot on Uniswap forks
        live_fee = 500     # 0.05% — what pool.fee() returns

        npm = MagicMock()
        npm.functions.positions.return_value.call.return_value = _pos(
            liquidity=1_000, tick_spacing=tick_spacing
        )
        npm.functions.ownerOf.return_value.call.return_value = SICKLE

        factory = MagicMock()
        factory.functions.getPool.return_value.call.return_value = "0xPool"

        pool = MagicMock()
        # slot0: sqrtPriceX96, tick, ...
        pool.functions.slot0.return_value.call.return_value = (
            2**96, 0, 0, 0, 0, True
        )
        pool.functions.fee.return_value.call.return_value = live_fee
        pool.functions.unstakedFee.return_value.call.side_effect = Exception("no unstakedFee")
        pool.functions.liquidity.return_value.call.return_value = 10_000
        pool.functions.feeGrowthGlobal0X128.return_value.call.return_value = 0
        pool.functions.feeGrowthGlobal1X128.return_value.call.return_value = 0
        # ticks: Aerodrome 10-field shape; feeGrowthOutside at idx 3,4
        tick_data = (0, 0, 0, 0, 0, 0, 0, 0, 0, True)
        pool.functions.ticks.return_value.call.return_value = tick_data

        def contract_side_effect(address, abi=None):
            if address == va.AERODROME_NPM:
                return npm
            if address == va.AERODROME_POOL_FACTORY:
                return factory
            return pool

        w3 = MagicMock()
        w3.eth.contract.side_effect = contract_side_effect

        with patch.object(va, "_token_meta", return_value=("T0", 18)):
            result = va.fetch_position_aerodrome(w3, 999, sickle_address=SICKLE)

        self.assertEqual(result["fee_tier"], live_fee)
        self.assertNotEqual(result["fee_tier"], tick_spacing)
        # Sanity: APR fee fraction uses Uniswap-style 1e-6 units
        self.assertEqual(result["fee_tier"] / 1_000_000, 0.0005)
        self.assertNotEqual(tick_spacing / 1_000_000, 0.0005)

    def test_attach_estimated_apr_uses_fee_tier_not_tick_spacing(self):
        """Import attach_estimated_apr via app with the same stubs other
        app tests use, and confirm Aerodrome-style fee_tier=500 yields
        the 0.05% fee fraction (tickSpacing=50 would be 100x too small)."""
        os.environ.setdefault("PASSWORD", "test-password-secret")
        os.environ.pop("SESSION_SECRET", None)
        os.environ.pop("USERNAME", None)

        if "vs_hold" not in sys.modules:
            vh_mod = types.ModuleType("vs_hold")
            vh_mod.compute_vs_hold = lambda *a, **k: {}
            sys.modules["vs_hold"] = vh_mod

        # Ensure CHAINS is present for attach_estimated_apr's gecko lookup
        if not getattr(va, "CHAINS", None):
            va.CHAINS = {"base": {"gecko_network": "base", "protocols": {}}}

        with patch("threading.Thread") as thread_cls:
            thread_cls.return_value.start = lambda: None
            # Re-import only if needed; prefer already-loaded app from other tests
            if "app" not in sys.modules or not hasattr(sys.modules["app"], "attach_estimated_apr"):
                import app as tracker
            else:
                tracker = sys.modules["app"]

        positions = [{
            "chain": "base",
            "pool_address": "0xpool",
            "in_range": True,
            "pool_active_liquidity": 1_000_000,
            "liquidity": 100_000,
            "position_value_usd": 10_000.0,
            "fee_tier": 500,  # live Aerodrome fee, NOT tickSpacing 50
        }]
        with patch.object(tracker, "get_pool_volume_24h_usd", return_value=1_000_000.0):
            out = tracker.attach_estimated_apr(positions)

        # daily pool fees = 1_000_000 * (500/1e6) = 500
        # share = 0.1 → your daily = 50 → APR = 50/10000*365*100 = 182.5%
        self.assertAlmostEqual(out[0]["estimated_fees_per_day_usd"], 50.0)
        self.assertAlmostEqual(out[0]["estimated_apr_pct"], 182.5)

        # Contrast: if tickSpacing (50) were wrongly used as fee_tier
        wrong = [{
            **positions[0],
            "fee_tier": 50,
            "estimated_apr_pct": None,
            "estimated_fees_per_day_usd": None,
        }]
        with patch.object(tracker, "get_pool_volume_24h_usd", return_value=1_000_000.0):
            bad = tracker.attach_estimated_apr(wrong)
        self.assertAlmostEqual(bad[0]["estimated_fees_per_day_usd"], 5.0)
        self.assertNotAlmostEqual(
            out[0]["estimated_apr_pct"], bad[0]["estimated_apr_pct"]
        )


AERO_SICKLE = "0x7664c1834794255fd83a6b8f091cdcacfb4d390c"
AERO_GAUGE = "0xb16dfcc911ec996273bf8aea481ae0ac202fbdea"
AERO_NPM = "0x4857DB576eE0e45F10525eC59527BfD10beeC60b"


class AeroSlipstreamTestCase(unittest.TestCase):
    """Post-merger Aero contracts: different NPM, gauge earned() shape,
    and no rewardToken() on the gauge."""

    def test_protocol_config_registers_aero_alongside_legacy(self):
        self.assertIn("aerodrome", va.PROTOCOLS)
        self.assertIn("aero", va.PROTOCOLS)
        self.assertEqual(va.PROTOCOLS["aero"]["npm"], va.AERO_NPM)
        self.assertEqual(va.PROTOCOLS["aero"]["factory"], va.AERO_POOL_FACTORY)
        self.assertEqual(va.PROTOCOLS["aero"]["discovery"], "dynamic_aerodrome")
        self.assertNotEqual(va.AERO_NPM, va.AERODROME_NPM)

    def test_discovers_gauge_staked_aero_nft(self):
        npm = FakeContract(
            va.AERO_NPM,
            owners={10271677: AERO_GAUGE},
            positions={10271677: _pos(liquidity=132729048583666)},
        )
        gauge = FakeContract(
            AERO_GAUGE,
            staked={(AERO_SICKLE, 10271677): True},
        )
        w3 = FakeW3(FakeProvider([[10271677]]), {va.AERO_NPM: npm, AERO_GAUGE: gauge})
        ids = va.discover_aerodrome_token_ids(w3, AERO_SICKLE, va.AERO_NPM)
        self.assertEqual(ids, [10271677])

    def test_legacy_npm_does_not_claim_new_aero_nft_as_ours(self):
        """ID 10271677 on the legacy NPM is an unrelated position; discovery
        is per-NPM so querying legacy must not return it for this Sickle."""
        npm = FakeContract(
            va.AERODROME_NPM,
            owners={10271677: "0x8d27bdf28b333b7b3e89f88d951ca2831bca8cda"},
            positions={10271677: _pos(liquidity=0)},
        )
        w3 = FakeW3(FakeProvider([[10271677]]), {va.AERODROME_NPM: npm})
        ids = va.discover_aerodrome_token_ids(w3, AERO_SICKLE, va.AERODROME_NPM)
        self.assertEqual(ids, [])

    def test_fetch_position_aero_uses_new_gauge_earned_and_fixed_aero_token(self):
        live_fee = 646
        pending_raw = 49920171797951369

        npm = MagicMock()
        npm.functions.positions.return_value.call.return_value = _pos(
            liquidity=132729048583666, tick_spacing=50
        )
        npm.functions.ownerOf.return_value.call.return_value = AERO_GAUGE

        factory = MagicMock()
        factory.functions.getPool.return_value.call.return_value = (
            "0xc5de7f0514e7531dea5d71a30597c4cf131f533a"
        )

        pool = MagicMock()
        pool.functions.slot0.return_value.call.return_value = (2**96, 240352, 0, 0, 0, True)
        pool.functions.fee.return_value.call.return_value = live_fee
        pool.functions.unstakedFee.return_value.call.return_value = 50_000
        pool.functions.liquidity.return_value.call.return_value = 10**18
        pool.functions.stakedLiquidity.return_value.call.return_value = 4 * 10**17
        pool.functions.feeGrowthGlobal0X128.return_value.call.return_value = 0
        pool.functions.feeGrowthGlobal1X128.return_value.call.return_value = 0
        pool.functions.ticks.return_value.call.return_value = (0, 0, 0, 0, 0, 0, 0, 0, 0, True)

        gauge = MagicMock()
        gauge.functions.earned.return_value.call.return_value = pending_raw
        # New gauge has no rewardToken(); calling it must not be required.
        gauge.functions.rewardToken.side_effect = AssertionError("rewardToken must not be called")

        def contract_side_effect(address, abi=None):
            if address == va.AERO_NPM:
                return npm
            if address == va.AERO_POOL_FACTORY:
                return factory
            if address == AERO_GAUGE:
                return gauge
            return pool

        w3 = MagicMock()
        w3.eth.contract.side_effect = contract_side_effect

        with patch.object(va, "_token_meta", side_effect=lambda w3, addr: (
            ("AERO", 18) if addr == va.AERO_TOKEN else ("T", 18)
        )), patch.object(va, "slipstream_gauge_reward_rate_wei", return_value=12345):
            result = va.fetch_position_aero(w3, 10271677, sickle_address=AERO_SICKLE)

        self.assertEqual(result["fee_tier"], live_fee)
        self.assertNotEqual(result["fee_tier"], 50)
        self.assertEqual(result["unstaked_fee"], 50_000)
        self.assertTrue(result["is_staked"])
        self.assertEqual(result["reward_token_address"], va.AERO_TOKEN)
        self.assertEqual(result["reward_token_symbol"], "AERO")
        self.assertAlmostEqual(result["pending_reward"], pending_raw / 10**18)
        self.assertEqual(result["pool_staked_liquidity"], 4 * 10**17)
        self.assertEqual(result["reward_rate_wei"], 12345)
        self.assertEqual(result["gauge_address"], AERO_GAUGE)
        gauge.functions.earned.assert_called_with(AERO_SICKLE, [10271677])

    def test_unstaked_aero_apr_applies_unstaked_fee_cut(self):
        os.environ.setdefault("PASSWORD", "test-password-secret")
        if "app" not in sys.modules or not hasattr(sys.modules["app"], "attach_estimated_apr"):
            with patch("threading.Thread") as thread_cls:
                thread_cls.return_value.start = lambda: None
                import app as tracker
        else:
            tracker = sys.modules["app"]

        positions = [{
            "chain": "base",
            "protocol": "aero",
            "pool_address": "0xpool",
            "in_range": True,
            "is_staked": False,
            "pool_active_liquidity": 1_000_000,
            "liquidity": 100_000,
            "position_value_usd": 10_000.0,
            "fee_tier": 1000,          # 0.10%
            "unstaked_fee": 50_000,    # 5% of unstaked LP fees withheld
        }]
        with patch.object(tracker, "get_pool_volume_24h_usd", return_value=1_000_000.0):
            out = tracker.attach_estimated_apr(positions)
        # fee_fraction = 0.001 * 0.95 = 0.00095
        # daily pool fees = 950; share 0.1 → 95; APR = 95/10000*365*100 = 346.75
        self.assertAlmostEqual(out[0]["estimated_fees_per_day_usd"], 95.0)
        self.assertAlmostEqual(out[0]["estimated_apr_pct"], 346.75)
        self.assertEqual(out[0]["apr_source"], "fees")


class AeroEmissionsAprTestCase(unittest.TestCase):
    """Live gauge emissions APR for staked Aero / Aerodrome positions."""

    def test_emissions_rewards_per_day_in_range(self):
        # 1 AERO/sec, position owns 10% of staked liquidity → 8640 AERO/day
        daily = va.emissions_rewards_per_day(
            reward_rate_wei=10**18,
            position_liquidity=100,
            pool_staked_liquidity=1000,
            in_range=True,
        )
        self.assertAlmostEqual(daily, 8640.0)

    def test_emissions_rewards_per_day_out_of_range_is_zero(self):
        daily = va.emissions_rewards_per_day(
            reward_rate_wei=10**18,
            position_liquidity=100,
            pool_staked_liquidity=1000,
            in_range=False,
        )
        self.assertEqual(daily, 0.0)

    def test_emissions_rewards_per_day_zero_staked_liquidity(self):
        daily = va.emissions_rewards_per_day(
            reward_rate_wei=10**18,
            position_liquidity=100,
            pool_staked_liquidity=0,
            in_range=True,
        )
        self.assertEqual(daily, 0.0)

    def test_emissions_rewards_per_day_expired_or_zero_rate(self):
        daily = va.emissions_rewards_per_day(
            reward_rate_wei=0,
            position_liquidity=100,
            pool_staked_liquidity=1000,
            in_range=True,
        )
        self.assertEqual(daily, 0.0)

    def test_legacy_gauge_reward_rate_zero_when_epoch_ended(self):
        gauge = MagicMock()
        gauge.functions.periodFinish.return_value.call.return_value = 1_000
        gauge.functions.rewardRate.return_value.call.return_value = 5 * 10**18

        w3 = MagicMock()
        w3.eth.contract.return_value = gauge
        w3.eth.get_block.return_value = {"timestamp": 2_000}  # past periodFinish

        rate = va.legacy_gauge_reward_rate_wei(w3, AERO_GAUGE)
        self.assertEqual(rate, 0)
        gauge.functions.rewardRate.assert_not_called()

    def test_legacy_gauge_reward_rate_reads_when_epoch_active(self):
        gauge = MagicMock()
        gauge.functions.periodFinish.return_value.call.return_value = 3_000
        gauge.functions.rewardRate.return_value.call.return_value = 7 * 10**17

        w3 = MagicMock()
        w3.eth.contract.return_value = gauge
        w3.eth.get_block.return_value = {"timestamp": 2_000}

        rate = va.legacy_gauge_reward_rate_wei(w3, AERO_GAUGE)
        self.assertEqual(rate, 7 * 10**17)

    def test_leaf_voter_point_vp_applies_slope_decay(self):
        # bias=1000, slope=10/sec, 20s elapsed → bias_now=800 + permanent=50
        vp = va._leaf_voter_point_vp((1000, 10, 100, 50), now_ts=120)
        self.assertEqual(vp, 850)

    def test_leaf_voter_reward_rate_wei(self):
        gauge = MagicMock()
        gauge.functions.voter.return_value.call.return_value = "0xVoter"

        voter = MagicMock()
        voter.functions.isActivated.return_value.call.return_value = True
        voter.functions.emissionsPerVP.return_value.call.return_value = 10**10  # 1e10
        # gaugeStates → point at index 8: bias=1e18, slope=0, ts=now, permanent=1e18
        # VP = 2e18; rate = 1e10 * 2e18 / 1e18 = 2e10
        voter.functions.gaugeStates.return_value.call.return_value = (
            0, 0, 0, True, True, 0, 0, 0, (10**18, 0, 1_000, 10**18)
        )

        def contract_side_effect(address, abi=None):
            names = {
                (i.get("name") if isinstance(i, dict) else None)
                for i in (abi or [])
            }
            if "emissionsPerVP" in names:
                return voter
            return gauge

        w3 = MagicMock()
        w3.eth.contract.side_effect = contract_side_effect
        w3.eth.get_block.return_value = {"timestamp": 1_000}

        rate = va.leaf_voter_reward_rate_wei(w3, AERO_GAUGE)
        self.assertEqual(rate, 2 * 10**10)

    def _load_tracker(self):
        os.environ.setdefault("PASSWORD", "test-password-secret")
        if "vs_hold" not in sys.modules:
            vh_mod = types.ModuleType("vs_hold")
            vh_mod.compute_vs_hold = lambda *a, **k: {}
            sys.modules["vs_hold"] = vh_mod
        if not getattr(va, "CHAINS", None):
            va.CHAINS = {"base": {"gecko_network": "base", "protocols": {}}}
        with patch("threading.Thread") as thread_cls:
            thread_cls.return_value.start = lambda: None
            if "app" not in sys.modules or not hasattr(sys.modules["app"], "attach_estimated_apr"):
                import app as tracker
            else:
                tracker = sys.modules["app"]
        return tracker

    def test_attach_estimated_apr_staked_aero_uses_emissions(self):
        tracker = self._load_tracker()
        # rate 1 AERO/sec, 10% of staked liq, $0.50/AERO, $100 position
        # daily tokens = 8640; daily USD = 4320; APR = 4320/100*365*100 = 1_576_800%
        positions = [{
            "chain": "base",
            "protocol": "aero",
            "pool_address": "0xpool",
            "in_range": True,
            "is_staked": True,
            "liquidity": 100_000,
            "pool_staked_liquidity": 1_000_000,
            "pool_active_liquidity": 1_000_000,
            "position_value_usd": 100.0,
            "reward_rate_wei": 10**18,
            "reward_token_price_usd": 0.50,
            "fee_tier": 646,
        }]
        with patch.object(tracker, "get_pool_volume_24h_usd", return_value=1_000_000.0) as vol:
            out = tracker.attach_estimated_apr(positions)
        vol.assert_not_called()  # staked emissions path skips fee volume
        self.assertEqual(out[0]["apr_source"], "emissions")
        self.assertAlmostEqual(out[0]["estimated_rewards_per_day_usd"], 4320.0)
        self.assertAlmostEqual(out[0]["estimated_fees_per_day_usd"], 4320.0)
        self.assertAlmostEqual(out[0]["estimated_apr_pct"], 1_576_800.0)

    def test_attach_estimated_apr_staked_out_of_range_is_zero(self):
        tracker = self._load_tracker()
        positions = [{
            "chain": "base",
            "protocol": "aero",
            "pool_address": "0xpool",
            "in_range": False,
            "is_staked": True,
            "liquidity": 100_000,
            "pool_staked_liquidity": 1_000_000,
            "position_value_usd": 100.0,
            "reward_rate_wei": 10**18,
            "reward_token_price_usd": 0.50,
        }]
        out = tracker.attach_estimated_apr(positions)
        self.assertEqual(out[0]["apr_source"], "emissions")
        self.assertEqual(out[0]["estimated_apr_pct"], 0.0)
        self.assertEqual(out[0]["estimated_rewards_per_day_usd"], 0.0)
        self.assertEqual(out[0]["estimated_fees_per_day_usd"], 0.0)

    def test_attach_estimated_apr_staked_expired_epoch_is_zero(self):
        tracker = self._load_tracker()
        positions = [{
            "chain": "base",
            "protocol": "aerodrome",
            "pool_address": "0xpool",
            "in_range": True,
            "is_staked": True,
            "liquidity": 100_000,
            "pool_staked_liquidity": 1_000_000,
            "position_value_usd": 100.0,
            "reward_rate_wei": 0,  # periodFinish passed / inactive gauge
            "reward_token_price_usd": 0.50,
        }]
        out = tracker.attach_estimated_apr(positions)
        self.assertEqual(out[0]["estimated_apr_pct"], 0.0)
        self.assertEqual(out[0]["estimated_rewards_per_day_usd"], 0.0)

    def test_attach_estimated_apr_staked_zero_staked_liquidity(self):
        tracker = self._load_tracker()
        positions = [{
            "chain": "base",
            "protocol": "aero",
            "pool_address": "0xpool",
            "in_range": True,
            "is_staked": True,
            "liquidity": 100_000,
            "pool_staked_liquidity": 0,
            "position_value_usd": 100.0,
            "reward_rate_wei": 10**18,
            "reward_token_price_usd": 0.50,
        }]
        out = tracker.attach_estimated_apr(positions)
        self.assertEqual(out[0]["estimated_apr_pct"], 0.0)

    def test_pending_reward_usd_from_aero_price(self):
        tracker = self._load_tracker()
        positions = [{
            "chain": "base",
            "protocol": "aero",
            "token0": {"address": "0xusdc", "symbol": "USDC"},
            "token1": {"address": "0xvvv", "symbol": "VVV"},
            "amount0": 10.0,
            "amount1": 1.0,
            "uncollected_fees0": 0.0,
            "uncollected_fees1": 0.0,
            "current_price": 1.0,
            "price_lower": 0.5,
            "price_upper": 1.5,
            "reward_token_address": va.AERO_TOKEN,
            "reward_token_symbol": "AERO",
            "pending_reward": 2.5,
            "in_range": True,
        }]
        prices = {
            "0xusdc": 1.0,
            "0xvvv": 40.0,
            va.AERO_TOKEN.lower(): 0.40,
        }
        with patch.object(tracker, "get_token_prices_usd", return_value=prices):
            # enrich_with_usd groups by chain; CHAINS must include gecko_network
            if "base" not in getattr(va, "CHAINS", {}):
                va.CHAINS = {"base": {"gecko_network": "base", "protocols": {}}}
            out = tracker.enrich_with_usd(positions)
        self.assertAlmostEqual(out[0]["pending_reward_usd"], 1.0)
        self.assertAlmostEqual(out[0]["reward_token_price_usd"], 0.40)

    def test_fetch_position_aero_sets_staked_liquidity_and_reward_rate(self):
        npm = MagicMock()
        npm.functions.positions.return_value.call.return_value = _pos(
            liquidity=132729048583666, tick_spacing=50
        )
        npm.functions.ownerOf.return_value.call.return_value = AERO_GAUGE

        factory = MagicMock()
        factory.functions.getPool.return_value.call.return_value = (
            "0xc5de7f0514e7531dea5d71a30597c4cf131f533a"
        )

        pool = MagicMock()
        pool.functions.slot0.return_value.call.return_value = (2**96, 0, 0, 0, 0, True)
        pool.functions.fee.return_value.call.return_value = 500
        pool.functions.unstakedFee.return_value.call.return_value = 50_000
        pool.functions.liquidity.return_value.call.return_value = 10**18
        pool.functions.stakedLiquidity.return_value.call.return_value = 5 * 10**17
        pool.functions.feeGrowthGlobal0X128.return_value.call.return_value = 0
        pool.functions.feeGrowthGlobal1X128.return_value.call.return_value = 0
        pool.functions.ticks.return_value.call.return_value = (0, 0, 0, 0, 0, 0, 0, 0, 0, True)

        gauge = MagicMock()
        gauge.functions.earned.return_value.call.return_value = 10**17

        def contract_side_effect(address, abi=None):
            if address == va.AERO_NPM:
                return npm
            if address == va.AERO_POOL_FACTORY:
                return factory
            if address == AERO_GAUGE:
                return gauge
            return pool

        w3 = MagicMock()
        w3.eth.contract.side_effect = contract_side_effect

        with patch.object(va, "_token_meta", side_effect=lambda w3, addr: (
            ("AERO", 18) if addr == va.AERO_TOKEN else ("T", 18)
        )), patch.object(va, "slipstream_gauge_reward_rate_wei", return_value=250_860_163_123_809_051):
            result = va.fetch_position_aero(w3, 10271677, sickle_address=AERO_SICKLE)

        self.assertTrue(result["is_staked"])
        self.assertEqual(result["pool_staked_liquidity"], 5 * 10**17)
        self.assertEqual(result["reward_rate_wei"], 250_860_163_123_809_051)
        self.assertEqual(result["gauge_address"], AERO_GAUGE)
        self.assertAlmostEqual(result["pending_reward"], 0.1)


if __name__ == "__main__":
    unittest.main()

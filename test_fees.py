"""Regression: live uncollected fees must use uint256 wrap, not Q128.

Uniswap V3 feeGrowth* values are uint256 Q128 fixed-point accumulators.
They routinely exceed 2**128. Solidity subtracts them with uint256 wrap
(mod 2**256). Wrapping at Q128 instead truncates high bits and
under-reports fees — reproduced on Base Uniswap V3 #7068788 (USDC/VVV),
where token1 feeGrowth was already > Q128 while token0 was not.
"""
from __future__ import annotations

import sys
import types
import unittest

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

_prior_va = sys.modules.get("vfat_adapter")
if _prior_va is not None and not hasattr(_prior_va, "_live_fee_growth_inside"):
    del sys.modules["vfat_adapter"]

import vfat_adapter as va  # noqa: E402


# Frozen Base Uniswap V3 #7068788 (USDC/VVV 0.30%) pool/position snapshot.
# Captured against mainnet.base.org; collect() at the same block returned
# exactly these raw fee amounts. Values are self-consistent for the math
# under test — they do not need a live RPC.
_SNAP = {
    "current_tick": 240208,
    "tick_lower": 238200,
    "tick_upper": 242280,
    "liquidity": 262469614417276,
    "tokens_owed0": 0,
    "tokens_owed1": 287765717868101,
    "fee_growth_inside0_last": 40164878179051395434315751941552,
    "fee_growth_inside1_last": 1494550493089420017686773231369888452516854,
    "fee_growth_global0": 642525134873712229880833547531434,
    "fee_growth_global1": 103766637139338840621580924897530233252341948,
    "lower_outside0": 525745583668515453815834943926097,
    "lower_outside1": 99067551064623984856405404238408666065744605,
    "upper_outside0": 75230069575081023216282205276135,
    "upper_outside1": 3168170933652577083225464502723936054352090,
    # Simulated collect((7068788, owner, max, max)) at the snapshot block.
    "collect0": 1067984,           # 1.067984 USDC (6 decimals)
    "collect1": 28336868638542789,  # 0.028336... VVV (18 decimals)
}


def _owed_with_mod(mod: int, tokens_owed, liquidity, inside, inside_last) -> int:
    """Old (buggy when mod=Q128) / reference owed formula."""
    return tokens_owed + liquidity * ((inside - inside_last) % mod) // va.Q128


class FeeGrowthUint256WrapTestCase(unittest.TestCase):
    def test_fee_growth_inside_keeps_bits_above_q128(self):
        """When feeGrowthGlobal1 > Q128, inside1 must NOT be truncated to Q128."""
        self.assertGreater(_SNAP["fee_growth_global1"], va.Q128)
        self.assertGreater(_SNAP["fee_growth_inside1_last"], va.Q128)

        inside0, inside1 = va._live_fee_growth_inside(
            _SNAP["current_tick"], _SNAP["tick_lower"], _SNAP["tick_upper"],
            _SNAP["fee_growth_global0"], _SNAP["fee_growth_global1"],
            _SNAP["lower_outside0"], _SNAP["lower_outside1"],
            _SNAP["upper_outside0"], _SNAP["upper_outside1"],
        )

        # Token0 growth still fits under Q128 — either wrap agrees.
        self.assertLess(inside0, va.Q128)
        # Token1 growth does not; truncating at Q128 is exactly the bug.
        self.assertGreater(inside1, va.Q128)
        self.assertNotEqual(inside1, inside1 % va.Q128)
        self.assertEqual(inside1 % va.U256, inside1)

    def test_live_tokens_owed_matches_collect_when_delta_exceeds_q128(self):
        """#7068788 snapshot: VVV fee delta since last touch exceeds Q128,
        so mod-Q128 under-reports while uint256 wrap matches collect()."""
        inside0, inside1 = va._live_fee_growth_inside(
            _SNAP["current_tick"], _SNAP["tick_lower"], _SNAP["tick_upper"],
            _SNAP["fee_growth_global0"], _SNAP["fee_growth_global1"],
            _SNAP["lower_outside0"], _SNAP["lower_outside1"],
            _SNAP["upper_outside0"], _SNAP["upper_outside1"],
        )

        owed0 = va._live_tokens_owed(
            _SNAP["tokens_owed0"], _SNAP["liquidity"],
            inside0, _SNAP["fee_growth_inside0_last"],
        )
        owed1 = va._live_tokens_owed(
            _SNAP["tokens_owed1"], _SNAP["liquidity"],
            inside1, _SNAP["fee_growth_inside1_last"],
        )

        self.assertEqual(owed0, _SNAP["collect0"])
        self.assertEqual(owed1, _SNAP["collect1"])

        # Prove the old wrap is what caused the under-report on token1.
        buggy1 = _owed_with_mod(
            va.Q128,
            _SNAP["tokens_owed1"], _SNAP["liquidity"],
            inside1 % va.Q128,  # also how the old inside helper truncated
            _SNAP["fee_growth_inside1_last"],
        )
        self.assertLess(buggy1, _SNAP["collect1"])
        # USDC side happened to match even under the bug (growth < Q128).
        buggy0 = _owed_with_mod(
            va.Q128,
            _SNAP["tokens_owed0"], _SNAP["liquidity"],
            inside0, _SNAP["fee_growth_inside0_last"],
        )
        self.assertEqual(buggy0, _SNAP["collect0"])

    def test_live_tokens_owed_delta_above_q128_not_truncated(self):
        """mulDiv uses the full uint256 growth delta, not delta % Q128."""
        # Synthetic: delta == 2*Q128 → 2 raw tokens per liquidity unit.
        # Truncating the delta at Q128 yields 0.
        liquidity = 10
        inside_last = 0
        inside = 2 * va.Q128
        got = va._live_tokens_owed(0, liquidity, inside, inside_last)
        self.assertEqual(got, 2 * liquidity)
        truncated = 0 + liquidity * ((inside - inside_last) % va.Q128) // va.Q128
        self.assertEqual(truncated, 0)
        self.assertGreater(got, truncated)


if __name__ == "__main__":
    unittest.main()

"""
vfat_adapter.py

On-chain fetch logic for vfat/Sickle-held Uniswap V3 positions on Base.

Architecture (all confirmed against real chain state via discover.py /
discover_position.py before this was written):
  - Each wallet has one Sickle per chain: SickleFactory.sickles(wallet).
  - The Sickle directly holds the Uniswap V3 position NFT (no gauge/
    staking connector, for this protocol specifically — Aerodrome's
    Slipstream positions ARE gauge-staked, confirmed via a real
    harvestFor transaction; that's a separate adapter, not this one).
  - The NPM is NOT ERC721Enumerable, so tokenId discovery goes through
    Alchemy's indexed alchemy_getAssetTransfers API, not raw
    eth_getLogs (which is capped at a 10-block range on the free tier
    — confirmed via the provider's own error message).
  - A past Transfer-to doesn't mean still-held: candidates are
    re-checked via ownerOf(), and a burned (fully-closed) position
    reverts there rather than erroring — handled as an expected
    outcome, not a crash.

Fee math: live uncollected fees require feeGrowthGlobal (pool-level)
and feeGrowthOutside (per-tick) in addition to the position's own
feeGrowthInsideLast/tokensOwed — the position struct alone only has
fees as of the last on-chain touch (deposit/withdraw/collect), not
real-time. feeGrowth* are uint256 Q128 fixed-point values; arithmetic
wraps at 2**256 (Solidity uint256), never at Q128 — wrapping at Q128
under-reports fees once an accumulator exceeds 2**128. This mirrors
the overhaul described in the user's own lptracker.info project notes
(subgraph-based -> direct on-chain RPC, validated against simulated
NPM collect() and vfat.io).
"""

from web3 import Web3

UNISWAP_V3_NPM = Web3.to_checksum_address("0x03a520b32C04BF3bEEf7BEb72E919cf822Ed34f1")
UNISWAP_V3_FACTORY = Web3.to_checksum_address("0x33128a8fC17869897dcE68Ed026d694621f6FDfD")
PANCAKE_V3_NPM = Web3.to_checksum_address("0x46A15B0b27311cedF172AB29E4f4766fbE7F4364")
PANCAKE_V3_FACTORY = Web3.to_checksum_address("0x0BFbCF9fa4f9C56B0F40a671Ad40E0805A091865")
SICKLE_FACTORY = Web3.to_checksum_address("0x71D234A3e1dfC161cc1d081E6496e76627baAc31")

# Optimism: Uniswap V3 was deployed at the canonical cross-chain address
# here (unlike Base, which has its own unique deployment) — verified
# against Uniswap's own deploys.md and an independent subgraph docs
# page, both agreeing exactly.
OPTIMISM_UNISWAP_V3_NPM = Web3.to_checksum_address("0xC36442b4a4522E871399CD717aBDD847Ab11FE88")
OPTIMISM_UNISWAP_V3_FACTORY = Web3.to_checksum_address("0x1F98431c8aD98523631AE4a59f267346ea31F984")
# Same canonical cross-chain deployment as Optimism's — Uniswap V3 uses
# this address on mainnet, Optimism, Polygon, and Arbitrum alike.
MAINNET_UNISWAP_V3_NPM = OPTIMISM_UNISWAP_V3_NPM
MAINNET_UNISWAP_V3_FACTORY = OPTIMISM_UNISWAP_V3_FACTORY

# No verified SickleFactory address for Optimism, and no reliable
# discovery mechanism either — Alchemy's enhanced APIs aren't available
# on this chain's free public RPCs, Etherscan's NFT-transfer endpoint
# is paid-only for Optimism, and raw eth_getLogs proved unreliable
# (the same 10,000-block range succeeded once and failed minutes later
# with a different error, on the same public endpoint). Given that, the
# Sickle address and its known position(s) are supplied directly by the
# user (verified independently: 45 bytes of bytecode — a real
# contract — and confirmed via vfat.io's own UI to hold this exact
# tokenId), not derived. Adding a new Optimism position later means
# adding its tokenId here — there's no way to auto-discover it.
OPTIMISM_SICKLE_ADDRESS = Web3.to_checksum_address("0x62aba0f25eb30993b577885b32c1b2a572000573")
OPTIMISM_KNOWN_TOKEN_IDS = {
    "uniswap": [1130651],
}

# Ethereum mainnet: same story as Optimism — no verified SickleFactory
# found (three different "SickleFactory"-source contracts turned up on
# Etherscan; all three reverted on sickles() for this wallet, so none
# of them is it). Rather than keep guessing, derived the Sickle address
# directly: called ownerOf() on the known tokenId itself, which IS the
# custody address — no factory resolution needed at all.
MAINNET_SICKLE_ADDRESS = Web3.to_checksum_address("0x099Dc375859cD0c93125FfEde5158e276C01219f")
MAINNET_KNOWN_TOKEN_IDS = {
    "uniswap": [1357998],
}

# Aerodrome Slipstream (Base) — a genuinely different shape, not just a
# type mismatch like Pancake's. All verified directly against
# aerodrome-finance/slipstream's own GitHub interfaces and cross-checked
# on-chain (discover_aerodrome.py), not assumed:
#   - positions() returns tickSpacing where Uniswap/Pancake return fee —
#     same tuple length, different field. Fee is dynamic per-pool, read
#     separately via fee() — not built here; not needed for value/range.
#   - slot0() has only 6 fields (uint160, int24, uint16, uint16, uint16,
#     bool) — feeProtocol is dropped entirely, not just retyped.
#   - ticks() has 10 fields, not 8 — stakedLiquidityNet inserted right
#     after liquidityNet, and rewardGrowthOutsideX128 inserted right
#     after feeGrowthOutside1X128 (both confirmed from BaseScan's
#     verified source for the SlipStream Quoter contract, which
#     documents the same ICLPool interface).
#   - Positions are NOT uniformly gauge-staked: the Sickle may hold the
#     NFT directly, OR transfer it into an ICLGauge (which records the
#     Sickle as depositor via stakedContains). Discovery therefore
#     cannot just check ownerOf == Sickle — see
#     discover_aerodrome_token_ids().
#   - AERO emissions for staked positions are read via gauge.earned().
# Addresses confirmed from aerodrome-finance/slipstream's own deployment
# table (GitHub), not just a BaseScan label — the "PoolFactory" and
# "PoolImplementation" addresses looked similar enough on BaseScan to
# almost use the wrong one.
AERODROME_NPM = Web3.to_checksum_address("0x827922686190790b37229fd06084350E74485b72")
AERODROME_POOL_FACTORY = Web3.to_checksum_address("0x5e7BB104d84c7CB9B682AaC2F3d509f5F406809A")

# Aero Slipstream (Base) — deployed with the Oct 22, 2026 Aero merger.
# Addresses from Aero docs (app.aero.xyz/docs/security) and verified
# on-chain against NFT 10271677 / pool 0xc5de7f05…533a:
#   NPM positions()/ownerOf, pool slot0()/ticks()/fee()/unstakedFee(),
#   factory getPool(tokenA,tokenB,int24), gauge stakedContains + earned.
# Pool views match legacy Slipstream shapes (12-field NPM positions with
# tickSpacing, 6-field slot0, 10-field ticks, live fee() in pips). The
# gauge does NOT: earned() is (account, tokenIds[]) not (account, tokenId),
# and rewardToken() reverts — emissions are the AERO token below.
AERO_NPM = Web3.to_checksum_address("0x4857DB576eE0e45F10525eC59527BfD10beeC60b")
AERO_POOL_FACTORY = Web3.to_checksum_address("0x9CB220581b91b0C83223012FE69688b92aD07a76")
AERO_TOKEN = Web3.to_checksum_address("0x3f5bF3EdAc59d650D8fDf9657a71F2f904A3a4Ee")

# Reward/staking contracts for emissions tracking. Both confirmed
# directly against real positions, not assumed:
#   - Pancake: checked ownerOf() on the live position (#2121660) —
#     it's held directly, NOT staked in MasterChefV3. This wiring is
#     ready for if/when it IS staked, but reports not-staked (no
#     pending CAKE) for the current position, correctly.
#   - Aerodrome: some positions are gauge-staked (owner = ICLGauge),
#     others sit on the Sickle — is_staked is per-position, not assumed
#     uniform.
PANCAKE_MASTERCHEF_V3 = Web3.to_checksum_address("0xC6A2Db661D5a5690172d8eB0a7DEA2d3008665A3")
CAKE_TOKEN_BASE = Web3.to_checksum_address("0x3055913c90Fcc1a6CE9a358911721eEb942013A1")

MASTERCHEF_V3_ABI = [
    {"inputs": [{"internalType": "uint256", "name": "_tokenId", "type": "uint256"}], "name": "pendingCake",
     "outputs": [{"internalType": "uint256", "name": "reward", "type": "uint256"}], "stateMutability": "view", "type": "function"},
]

# ICLGauge — confirmed against aerodrome-finance/slipstream's ICLGauge.
# earned() mirrors MasterChefV3's pendingCake(); stakedContains() is
# how discovery proves a gauge-held NFT belongs to THIS Sickle (and not
# some other depositor whose NFT happens to sit in the same gauge).
AERODROME_GAUGE_ABI = [
    {"inputs": [{"internalType": "address", "name": "account", "type": "address"},
                {"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
     "name": "earned", "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "rewardToken", "outputs": [{"internalType": "address", "name": "", "type": "address"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "depositor", "type": "address"},
                {"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
     "name": "stakedContains", "outputs": [{"internalType": "bool", "name": "", "type": "bool"}],
     "stateMutability": "view", "type": "function"},
    # Legacy ICLGauge emissions rate (wei/sec). Absent / reverts on
    # post-merger Aero gauges — those use LeafVoter instead.
    {"inputs": [], "name": "rewardRate", "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "periodFinish", "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
]

# New Aero CLGauge — confirmed live against 0xb16dfcc9…bdea.
# earned(account, tokenId) and rewardToken() both revert on this gauge.
# Emissions rate is NOT on the gauge (rewardRate/periodFinish were removed
# post-merger); it comes from LeafVoter via voter() — see
# slipstream_gauge_reward_rate_wei().
AERO_GAUGE_ABI = [
    {"inputs": [{"internalType": "address", "name": "_account", "type": "address"},
                {"internalType": "uint256[]", "name": "_tokenIds", "type": "uint256[]"}],
     "name": "earned", "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "_depositor", "type": "address"},
                {"internalType": "uint256", "name": "_tokenId", "type": "uint256"}],
     "name": "stakedContains", "outputs": [{"internalType": "bool", "name": "", "type": "bool"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "voter", "outputs": [{"internalType": "address", "name": "", "type": "address"}],
     "stateMutability": "view", "type": "function"},
]

# LeafVoter — post-merger emissions source. Instantaneous gauge reward
# rate (wei/sec) = emissionsPerVP * currentVotingPower / 1e18, verified
# live against gauge 0xb16dfcc9…bdea matching projectedCumulativeRewardShare
# growth (~0.25 AERO/s on that gauge at check time).
LEAF_VOTER_ABI = [
    {"inputs": [], "name": "emissionsPerVP",
     "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "_gauge", "type": "address"}],
     "name": "isActivated", "outputs": [{"internalType": "bool", "name": "", "type": "bool"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "_gauge", "type": "address"}],
     "name": "gaugeStates",
     "outputs": [
         {"internalType": "uint128", "name": "_ceiling", "type": "uint128"},
         {"internalType": "uint128", "name": "_claimed", "type": "uint128"},
         {"internalType": "uint48", "name": "_lastSettlement", "type": "uint48"},
         {"internalType": "bool", "name": "_isRegistered", "type": "bool"},
         {"internalType": "bool", "name": "_isActivated", "type": "bool"},
         {"internalType": "uint128", "name": "_surplus", "type": "uint128"},
         {"internalType": "uint256", "name": "_lastIndex", "type": "uint256"},
         {"internalType": "uint256", "name": "_lastTimeIndex", "type": "uint256"},
         {"components": [
             {"internalType": "int128", "name": "bias", "type": "int128"},
             {"internalType": "int128", "name": "slope", "type": "int128"},
             {"internalType": "uint48", "name": "ts", "type": "uint48"},
             {"internalType": "uint128", "name": "permanentStakeBalance", "type": "uint128"},
         ], "internalType": "struct ILeafVoter.Point", "name": "_point", "type": "tuple"},
     ],
     "stateMutability": "view", "type": "function"},
]

# Both protocols confirmed empirically (not assumed) to hold their NFT
# directly in the Sickle — no gauge/farm staking layer, unlike
# Aerodrome's Slipstream positions (confirmed staked via a real
# harvestFor transaction) or, in principle, a Pancake position staked
# in MasterChefV3 for CAKE (checked directly: this wallet's Pancake
# position has zero MasterChefV3 balance, all balance sits on the NPM).
# PROTOCOLS is assembled further down, once UNISWAP_POOL_ABI and
# PANCAKE_POOL_ABI both exist.

Q128 = 2 ** 128
# Uniswap V3 stores feeGrowth* as uint256 Q128 fixed-point values.
# Those accumulators routinely exceed 2**128; Solidity subtraction wraps
# at 2**256, NOT at Q128. Using % Q128 truncates the high bits and
# under-reports live uncollected fees (seen on Base USDC/VVV #7068788
# where token1 feeGrowth was already > Q128).
U256 = 2 ** 256

SICKLE_FACTORY_ABI = [
    {
        "inputs": [{"internalType": "address", "name": "", "type": "address"}],
        "name": "sickles",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
]

NPM_ABI = [
    {
        "inputs": [{"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
        "name": "ownerOf",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
        "name": "positions",
        "outputs": [
            {"internalType": "uint96", "name": "nonce", "type": "uint96"},
            {"internalType": "address", "name": "operator", "type": "address"},
            {"internalType": "address", "name": "token0", "type": "address"},
            {"internalType": "address", "name": "token1", "type": "address"},
            {"internalType": "uint24", "name": "fee", "type": "uint24"},
            {"internalType": "int24", "name": "tickLower", "type": "int24"},
            {"internalType": "int24", "name": "tickUpper", "type": "int24"},
            {"internalType": "uint128", "name": "liquidity", "type": "uint128"},
            {"internalType": "uint256", "name": "feeGrowthInside0LastX128", "type": "uint256"},
            {"internalType": "uint256", "name": "feeGrowthInside1LastX128", "type": "uint256"},
            {"internalType": "uint128", "name": "tokensOwed0", "type": "uint128"},
            {"internalType": "uint128", "name": "tokensOwed1", "type": "uint128"},
        ],
        "stateMutability": "view",
        "type": "function",
    },
]

FACTORY_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "tokenA", "type": "address"},
            {"internalType": "address", "name": "tokenB", "type": "address"},
            {"internalType": "uint24", "name": "fee", "type": "uint24"},
        ],
        "name": "getPool",
        "outputs": [{"internalType": "address", "name": "pool", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
]

UNISWAP_POOL_ABI = [
    {
        "inputs": [],
        "name": "slot0",
        "outputs": [
            {"internalType": "uint160", "name": "sqrtPriceX96", "type": "uint160"},
            {"internalType": "int24", "name": "tick", "type": "int24"},
            {"internalType": "uint16", "name": "observationIndex", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinality", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinalityNext", "type": "uint16"},
            {"internalType": "uint8", "name": "feeProtocol", "type": "uint8"},
            {"internalType": "bool", "name": "unlocked", "type": "bool"},
        ],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "feeGrowthGlobal0X128",
        "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "feeGrowthGlobal1X128",
        "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "int24", "name": "tick", "type": "int24"}],
        "name": "ticks",
        "outputs": [
            {"internalType": "uint128", "name": "liquidityGross", "type": "uint128"},
            {"internalType": "int128", "name": "liquidityNet", "type": "int128"},
            {"internalType": "uint256", "name": "feeGrowthOutside0X128", "type": "uint256"},
            {"internalType": "uint256", "name": "feeGrowthOutside1X128", "type": "uint256"},
            {"internalType": "int56", "name": "tickCumulativeOutside", "type": "int56"},
            {"internalType": "uint160", "name": "secondsPerLiquidityOutsideX128", "type": "uint160"},
            {"internalType": "uint32", "name": "secondsOutside", "type": "uint32"},
            {"internalType": "bool", "name": "initialized", "type": "bool"},
        ],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "liquidity",
        "outputs": [{"internalType": "uint128", "name": "", "type": "uint128"}],
        "stateMutability": "view",
        "type": "function",
    },
]

# PancakeSwap V3's pool declares feeProtocol as uint32, not Uniswap's
# uint8 — confirmed by fetching the raw slot0() bytes and decoding
# both ways rather than assuming the fork kept every field identical.
# Everything else about the pool interface matches.
PANCAKE_POOL_ABI = [
    {
        "inputs": [],
        "name": "slot0",
        "outputs": [
            {"internalType": "uint160", "name": "sqrtPriceX96", "type": "uint160"},
            {"internalType": "int24", "name": "tick", "type": "int24"},
            {"internalType": "uint16", "name": "observationIndex", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinality", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinalityNext", "type": "uint16"},
            {"internalType": "uint32", "name": "feeProtocol", "type": "uint32"},
            {"internalType": "bool", "name": "unlocked", "type": "bool"},
        ],
        "stateMutability": "view",
        "type": "function",
    },
] + UNISWAP_POOL_ABI[1:]  # feeGrowthGlobal0/1X128 and ticks() are identical across both

# Aerodrome Slipstream: positions() has tickSpacing where Uniswap/Pancake
# have fee (same tuple length otherwise) — needs its own NPM_ABI entry
# rather than reusing NPM_ABI's positions().
AERODROME_NPM_ABI = [
    {
        "inputs": [{"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
        "name": "ownerOf",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
        "name": "positions",
        "outputs": [
            {"internalType": "uint96", "name": "nonce", "type": "uint96"},
            {"internalType": "address", "name": "operator", "type": "address"},
            {"internalType": "address", "name": "token0", "type": "address"},
            {"internalType": "address", "name": "token1", "type": "address"},
            {"internalType": "int24", "name": "tickSpacing", "type": "int24"},
            {"internalType": "int24", "name": "tickLower", "type": "int24"},
            {"internalType": "int24", "name": "tickUpper", "type": "int24"},
            {"internalType": "uint128", "name": "liquidity", "type": "uint128"},
            {"internalType": "uint256", "name": "feeGrowthInside0LastX128", "type": "uint256"},
            {"internalType": "uint256", "name": "feeGrowthInside1LastX128", "type": "uint256"},
            {"internalType": "uint128", "name": "tokensOwed0", "type": "uint128"},
            {"internalType": "uint128", "name": "tokensOwed1", "type": "uint128"},
        ],
        "stateMutability": "view",
        "type": "function",
    },
]

AERODROME_FACTORY_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "tokenA", "type": "address"},
            {"internalType": "address", "name": "tokenB", "type": "address"},
            {"internalType": "int24", "name": "tickSpacing", "type": "int24"},
        ],
        "name": "getPool",
        "outputs": [{"internalType": "address", "name": "pool", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
]

AERODROME_POOL_ABI = [
    {
        "inputs": [],
        "name": "slot0",
        "outputs": [
            {"internalType": "uint160", "name": "sqrtPriceX96", "type": "uint160"},
            {"internalType": "int24", "name": "tick", "type": "int24"},
            {"internalType": "uint16", "name": "observationIndex", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinality", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinalityNext", "type": "uint16"},
            {"internalType": "bool", "name": "unlocked", "type": "bool"},
        ],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "fee",
        "outputs": [{"internalType": "uint24", "name": "", "type": "uint24"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "feeGrowthGlobal0X128",
        "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "feeGrowthGlobal1X128",
        "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "int24", "name": "tick", "type": "int24"}],
        "name": "ticks",
        "outputs": [
            {"internalType": "uint128", "name": "liquidityGross", "type": "uint128"},
            {"internalType": "int128", "name": "liquidityNet", "type": "int128"},
            {"internalType": "int128", "name": "stakedLiquidityNet", "type": "int128"},
            {"internalType": "uint256", "name": "feeGrowthOutside0X128", "type": "uint256"},
            {"internalType": "uint256", "name": "feeGrowthOutside1X128", "type": "uint256"},
            {"internalType": "uint256", "name": "rewardGrowthOutsideX128", "type": "uint256"},
            {"internalType": "int56", "name": "tickCumulativeOutside", "type": "int56"},
            {"internalType": "uint160", "name": "secondsPerLiquidityOutsideX128", "type": "uint160"},
            {"internalType": "uint32", "name": "secondsOutside", "type": "uint32"},
            {"internalType": "bool", "name": "initialized", "type": "bool"},
        ],
        "stateMutability": "view",
        "type": "function",
    },
    {
        # Confirmed against ICLPoolState's own function list (found
        # earlier tonight) as a getter distinct from stakedLiquidity()
        # — should be the combined active total (staked + unstaked),
        # same semantic as Uniswap/Pancake's liquidity(). Verifying
        # against the real pool before trusting it, not assuming —
        # Aerodrome has surprised us twice already tonight.
        "inputs": [],
        "name": "liquidity",
        "outputs": [{"internalType": "uint128", "name": "", "type": "uint128"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        # In-range staked liquidity only — the denominator for a
        # staked position's share of gauge emissions. Verified live on
        # VVV/USDC pool 0xc5de7f05…533a (distinct from liquidity()).
        "inputs": [],
        "name": "stakedLiquidity",
        "outputs": [{"internalType": "uint128", "name": "", "type": "uint128"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        # Aero Slipstream: share of unstaked LP fees withheld, in pips
        # (live VVV/USDC pool returned 50000 = 5%). Absent on some
        # legacy pools — callers must tolerate a revert.
        "inputs": [],
        "name": "unstakedFee",
        "outputs": [{"internalType": "uint24", "name": "", "type": "uint24"}],
        "stateMutability": "view",
        "type": "function",
    },
]

import functools

# PROTOCOLS/OPTIMISM_PROTOCOLS/MAINNET_PROTOCOLS/CHAINS are assembled at
# the end of this file, once fetch_position and fetch_position_aerodrome
# both exist — they reference those functions directly.

ERC20_ABI = [
    {"inputs": [], "name": "symbol", "outputs": [{"internalType": "string", "name": "", "type": "string"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "decimals", "outputs": [{"internalType": "uint8", "name": "", "type": "uint8"}], "stateMutability": "view", "type": "function"},
]

_symbol_decimals_cache = {}


def _token_meta(w3, address):
    key = address.lower()
    if key in _symbol_decimals_cache:
        return _symbol_decimals_cache[key]
    c = w3.eth.contract(address=Web3.to_checksum_address(address), abi=ERC20_ABI)
    meta = (c.functions.symbol().call(), c.functions.decimals().call())
    _symbol_decimals_cache[key] = meta
    return meta


def resolve_sickle(w3, wallet: str):
    """Returns the Sickle address for a wallet, or None if none deployed."""
    factory = w3.eth.contract(address=SICKLE_FACTORY, abi=SICKLE_FACTORY_ABI)
    addr = factory.functions.sickles(Web3.to_checksum_address(wallet)).call()
    if addr == "0x0000000000000000000000000000000000000000":
        return None
    return addr


def check_known_token_ids(w3, sickle_address: str, npm_address: str, token_ids: list) -> list:
    """For chains with no reliable discovery mechanism (see CHAINS'
    'known' discovery method): confirms each supplied tokenId is still
    held by the given address, same ownerOf()-revert-means-burned
    handling as the dynamic path. Does NOT discover new positions —
    a position not in the supplied list is invisible to this chain
    until someone adds its tokenId."""
    npm = w3.eth.contract(address=npm_address, abi=NPM_ABI)
    current_ids = []
    for tid in token_ids:
        try:
            owner = npm.functions.ownerOf(tid).call()
        except Exception as e:
            if "nonexistent token" in str(e):
                continue  # burned — normal lifecycle, not an error
            raise
        if owner == sickle_address:
            current_ids.append(tid)
    return current_ids


def _alchemy_erc721_token_ids_to(w3, to_address: str, npm_address: str) -> set:
    """All ERC721 tokenIds ever transferred TO `to_address` on
    `npm_address`, via Alchemy's indexed transfer API (NOT raw
    eth_getLogs — see module docstring). Past Transfer-to does NOT
    mean still-held — callers must re-check ownership."""
    candidate_ids = set()
    page_key = None
    while True:
        params = {
            "fromBlock": "0x0",
            "toBlock": "latest",
            "toAddress": to_address,
            "contractAddresses": [npm_address],
            "category": ["erc721"],
            "withMetadata": False,
            "excludeZeroValue": False,
        }
        if page_key:
            params["pageKey"] = page_key
        resp = w3.provider.make_request("alchemy_getAssetTransfers", [params])
        if "error" in resp:
            raise RuntimeError(f"alchemy_getAssetTransfers failed: {resp['error']}")
        for t in resp["result"]["transfers"]:
            token_id_hex = t.get("erc721TokenId")
            if token_id_hex:
                candidate_ids.add(int(token_id_hex, 16))
        page_key = resp["result"].get("pageKey")
        if not page_key:
            break
    return candidate_ids


def discover_current_token_ids(w3, sickle_address: str, npm_address: str = UNISWAP_V3_NPM) -> list:
    """Finds tokenIds currently held by the Sickle on the given NFT
    position manager, via Alchemy's indexed transfer API (NOT raw
    eth_getLogs — see module docstring). Confirms current ownership per
    candidate; a burned (fully withdrawn) position is skipped, not an
    error."""
    npm = w3.eth.contract(address=npm_address, abi=NPM_ABI)
    candidate_ids = _alchemy_erc721_token_ids_to(w3, sickle_address, npm_address)

    current_ids = []
    for tid in sorted(candidate_ids):
        try:
            owner = npm.functions.ownerOf(tid).call()
        except Exception as e:
            if "nonexistent token" in str(e):
                continue  # burned — normal lifecycle, not an error
            raise
        if owner == sickle_address:
            current_ids.append(tid)
    return current_ids


def discover_aerodrome_token_ids(w3, sickle_address: str, npm_address: str = AERODROME_NPM,
                                  block_identifier="latest") -> list:
    """Dynamic discovery for Aerodrome Slipstream positions belonging
    to a Sickle — both unstaked (NFT still held by the Sickle) AND
    gauge-staked (NFT transferred into an ICLGauge that records this
    Sickle as depositor).

    Candidates come from Alchemy transfers TO the Sickle (same shape
    as Uniswap/Pancake discovery). Each candidate is then filtered:
      - burned (ownerOf reverts with nonexistent) → skip
      - liquidity == 0 (closed / fully withdrawn) → skip
      - owner == Sickle → include (unstaked)
      - owner.stakedContains(Sickle, tokenId) == True → include (ours,
        gauge-staked). stakedContains is what prevents picking up
        another user's NFT that happens to sit in the same gauge.
      - otherwise → transferred away; skip

    `block_identifier` lets vs_hold re-check ownership at a historical
    block while still using Alchemy's all-time transfer index for
    candidates."""
    npm = w3.eth.contract(address=npm_address, abi=AERODROME_NPM_ABI)
    candidate_ids = _alchemy_erc721_token_ids_to(w3, sickle_address, npm_address)
    call_kw = {} if block_identifier == "latest" else {"block_identifier": block_identifier}

    current_ids = []
    for tid in sorted(candidate_ids):
        try:
            owner = npm.functions.ownerOf(tid).call(**call_kw)
        except Exception as e:
            if "nonexistent token" in str(e):
                continue  # burned — normal lifecycle, not an error
            raise

        try:
            pos = npm.functions.positions(tid).call(**call_kw)
        except Exception:
            continue
        # positions(): nonce, operator, token0, token1, tickSpacing,
        # tickLower, tickUpper, liquidity, ...
        if pos[7] == 0:
            continue  # closed / fully withdrawn

        if owner == sickle_address:
            current_ids.append(tid)
            continue

        # Gauge-staked for THIS Sickle only — stakedContains is the
        # depositor check; a bare ownerOf != Sickle would also match
        # positions transferred to an unrelated address.
        try:
            gauge = w3.eth.contract(address=owner, abi=AERODROME_GAUGE_ABI)
            if gauge.functions.stakedContains(sickle_address, tid).call(**call_kw):
                current_ids.append(tid)
        except Exception:
            continue  # not a gauge, or not our stake
    return current_ids


ERC721_ENUMERABLE_ABI = [
    {"inputs": [{"name": "owner", "type": "address"}], "name": "balanceOf",
     "outputs": [{"name": "", "type": "uint256"}], "stateMutability": "view", "type": "function"},
    {"inputs": [{"name": "owner", "type": "address"}, {"name": "index", "type": "uint256"}],
     "name": "tokenOfOwnerByIndex", "outputs": [{"name": "", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
]


def discover_via_enumeration(w3, owner_address: str, npm_address: str) -> list:
    """Live discovery for chains with no Alchemy indexed-transfer API
    (Optimism has no Alchemy access here) and where raw eth_getLogs
    proved unreliable (documented flakiness — this module's own
    earlier notes). Uses standard ERC-721 Enumerable functions instead
    — balanceOf + tokenOfOwnerByIndex — plain eth_calls, not log
    filtering, so it isn't exposed to that same reliability problem.
    Uniswap's NonfungiblePositionManager implements this extension on
    every chain it's deployed to, confirmed directly against Optimism's
    real deployment before relying on it here.

    Replaces the previous hardcoded-token-id-list approach for
    Optimism, which went stale and silently hid the position entirely
    the first time it was rebalanced (confirmed directly: a real
    rebalance minted a new NFT the hardcoded list had no way to know
    about)."""
    npm = w3.eth.contract(address=npm_address, abi=NPM_ABI + ERC721_ENUMERABLE_ABI)
    balance = npm.functions.balanceOf(owner_address).call()
    return [npm.functions.tokenOfOwnerByIndex(owner_address, i).call() for i in range(balance)]


def _tick_to_sqrt_price(tick: int) -> float:
    return 1.0001 ** (tick / 2)


def _amounts_for_liquidity(sqrt_price, sqrt_lower, sqrt_upper, liquidity):
    """Standard Uniswap V3 liquidity->amounts math, three regimes
    depending on where current price sits relative to the range."""
    if sqrt_price <= sqrt_lower:
        amount0 = liquidity * (1 / sqrt_lower - 1 / sqrt_upper)
        amount1 = 0
    elif sqrt_price < sqrt_upper:
        amount0 = liquidity * (1 / sqrt_price - 1 / sqrt_upper)
        amount1 = liquidity * (sqrt_price - sqrt_lower)
    else:
        amount0 = 0
        amount1 = liquidity * (sqrt_upper - sqrt_lower)
    return amount0, amount1


def _live_fee_growth_inside(current_tick, tick_lower, tick_upper,
                             fee_growth_global0, fee_growth_global1,
                             lower_outside0, lower_outside1,
                             upper_outside0, upper_outside1):
    """Uniswap V3's feeGrowthInside calc — the piece that makes fees
    real-time instead of stale-as-of-last-touch. Mirrors the reference
    implementation (Tick.getFeeGrowthInside).

    Takes feeGrowthOutside values directly rather than a raw ticks()
    tuple — Aerodrome's ticks() has 10 fields in a different order
    than Uniswap/Pancake's 8 (stakedLiquidityNet and
    rewardGrowthOutsideX128 inserted at specific positions, not
    appended), so positional tuple-unpacking here would silently grab
    the wrong fields for that protocol instead of erroring.

    All subtractions wrap at 2**256 (Solidity uint256), never at Q128."""

    if current_tick >= tick_lower:
        below0, below1 = lower_outside0, lower_outside1
    else:
        below0 = (fee_growth_global0 - lower_outside0) % U256
        below1 = (fee_growth_global1 - lower_outside1) % U256

    if current_tick < tick_upper:
        above0, above1 = upper_outside0, upper_outside1
    else:
        above0 = (fee_growth_global0 - upper_outside0) % U256
        above1 = (fee_growth_global1 - upper_outside1) % U256

    inside0 = (fee_growth_global0 - below0 - above0) % U256
    inside1 = (fee_growth_global1 - below1 - above1) % U256
    return inside0, inside1


def _live_tokens_owed(tokens_owed, liquidity, fee_growth_inside, fee_growth_inside_last):
    """tokensOwed as of last touch + fees accrued since, matching
    NonfungiblePositionManager's collect() / _updatePosition math.

    FullMath.mulDiv(feeGrowthInside - feeGrowthInsideLast, liquidity, Q128)
    with uint256 wrap on the growth delta — NOT mod Q128. Growth deltas
    can exceed Q128 when feeGrowth accumulators are already multi-Q128."""
    delta = (fee_growth_inside - fee_growth_inside_last) % U256
    return tokens_owed + (liquidity * delta) // Q128


def fetch_position(w3, token_id: int, npm_address: str = UNISWAP_V3_NPM, factory_address: str = UNISWAP_V3_FACTORY,
                    pool_abi: list = UNISWAP_POOL_ABI) -> dict:
    """Full position data for one Uniswap-V3-shaped NFT (works for any
    fork sharing the same NonfungiblePositionManager/Pool interface —
    confirmed for PancakeSwap V3, which is a close fork), including
    LIVE uncollected fees (not just tokensOwed-as-of-last-touch)."""
    npm = w3.eth.contract(address=npm_address, abi=NPM_ABI)
    pos = npm.functions.positions(token_id).call()
    (nonce, operator, token0, token1, fee, tick_lower, tick_upper,
     liquidity, fee_growth_inside0_last, fee_growth_inside1_last,
     tokens_owed0, tokens_owed1) = pos

    sym0, dec0 = _token_meta(w3, token0)
    sym1, dec1 = _token_meta(w3, token1)

    factory = w3.eth.contract(address=factory_address, abi=FACTORY_ABI)
    pool_address = factory.functions.getPool(token0, token1, fee).call()
    pool = w3.eth.contract(address=Web3.to_checksum_address(pool_address), abi=pool_abi)

    slot0 = pool.functions.slot0().call()
    sqrt_price_x96, current_tick = slot0[0], slot0[1]
    sqrt_price = sqrt_price_x96 / (2 ** 96)
    pool_active_liquidity = pool.functions.liquidity().call()

    fee_growth_global0 = pool.functions.feeGrowthGlobal0X128().call()
    fee_growth_global1 = pool.functions.feeGrowthGlobal1X128().call()
    lower_tick_data = pool.functions.ticks(tick_lower).call()
    upper_tick_data = pool.functions.ticks(tick_upper).call()
    # Uniswap/Pancake shape: (liquidityGross, liquidityNet, feeGrowthOutside0X128, feeGrowthOutside1X128, ...)
    lower_outside0, lower_outside1 = lower_tick_data[2], lower_tick_data[3]
    upper_outside0, upper_outside1 = upper_tick_data[2], upper_tick_data[3]

    fee_growth_inside0, fee_growth_inside1 = _live_fee_growth_inside(
        current_tick, tick_lower, tick_upper,
        fee_growth_global0, fee_growth_global1,
        lower_outside0, lower_outside1, upper_outside0, upper_outside1,
    )

    # Live uncollected = tokensOwed (as of last touch) + liquidity *
    # growth in feeGrowthInside SINCE that last touch.
    live_owed0 = _live_tokens_owed(
        tokens_owed0, liquidity, fee_growth_inside0, fee_growth_inside0_last
    )
    live_owed1 = _live_tokens_owed(
        tokens_owed1, liquidity, fee_growth_inside1, fee_growth_inside1_last
    )

    sqrt_lower = _tick_to_sqrt_price(tick_lower)
    sqrt_upper = _tick_to_sqrt_price(tick_upper)
    amt0_raw, amt1_raw = _amounts_for_liquidity(sqrt_price, sqrt_lower, sqrt_upper, liquidity)

    decimal_adjustment = 10 ** (dec0 - dec1)
    current_price = (sqrt_price ** 2) * decimal_adjustment
    price_lower = (sqrt_lower ** 2) * decimal_adjustment
    price_upper = (sqrt_upper ** 2) * decimal_adjustment

    in_range = tick_lower <= current_tick < tick_upper

    return {
        "token_id": token_id,
        "pool_address": pool_address,
        "token0": {"address": token0, "symbol": sym0, "decimals": dec0},
        "token1": {"address": token1, "symbol": sym1, "decimals": dec1},
        "fee_tier": fee,
        "tick_lower": tick_lower,
        "tick_upper": tick_upper,
        "current_tick": current_tick,
        "in_range": in_range,
        "liquidity": liquidity,
        "pool_active_liquidity": pool_active_liquidity,
        "amount0": amt0_raw / (10 ** dec0),
        "amount1": amt1_raw / (10 ** dec1),
        "current_price": current_price,
        "price_lower": price_lower,
        "price_upper": price_upper,
        "uncollected_fees0": live_owed0 / (10 ** dec0),
        "uncollected_fees1": live_owed1 / (10 ** dec1),
        "is_staked": False,
        "reward_token_address": None,
        "reward_token_symbol": None,
        "pending_reward": None,
    }


def fetch_position_pancake_with_rewards(w3, token_id: int) -> dict:
    """Wraps fetch_position() with a MasterChefV3 staking check —
    checked directly against the real position (#2121660): it's held
    on the NPM directly right now, NOT staked, so this correctly
    reports is_staked=False / pending_reward=None today. Activates
    automatically (no code change needed) if the position is ever
    staked in MasterChefV3 later — pendingCake() is a direct pending-
    reward view, same pattern as Aerodrome's gauge earned()."""
    p = fetch_position(w3, token_id, PANCAKE_V3_NPM, PANCAKE_V3_FACTORY, PANCAKE_POOL_ABI)

    npm = w3.eth.contract(address=PANCAKE_V3_NPM, abi=NPM_ABI)
    owner = npm.functions.ownerOf(token_id).call()
    if owner == PANCAKE_MASTERCHEF_V3:
        p["is_staked"] = True
        try:
            mc = w3.eth.contract(address=PANCAKE_MASTERCHEF_V3, abi=MASTERCHEF_V3_ABI)
            pending_raw = mc.functions.pendingCake(token_id).call()
            cake_symbol, cake_dec = _token_meta(w3, CAKE_TOKEN_BASE)
            p["reward_token_address"] = CAKE_TOKEN_BASE
            p["reward_token_symbol"] = cake_symbol
            p["pending_reward"] = pending_raw / (10 ** cake_dec)
        except Exception:
            pass  # leave pending_reward as None rather than guess
    return p


def _leaf_voter_point_vp(point, now_ts: int) -> int:
    """Current voting power from a LeafVoter Point (bias/slope/ts/permanent)."""
    if point is None:
        return 0
    # web3 may return a tuple/list or an AttributeDict-like object.
    if hasattr(point, "bias"):
        bias, slope, ts, permanent = point.bias, point.slope, point.ts, point.permanentStakeBalance
    else:
        bias, slope, ts, permanent = point[0], point[1], point[2], point[3]
    bias = int(bias)
    slope = int(slope)
    ts = int(ts)
    permanent = int(permanent)
    elapsed = max(0, int(now_ts) - ts)
    bias_now = bias - slope * elapsed
    if bias_now < 0:
        bias_now = 0
    return bias_now + permanent


def leaf_voter_reward_rate_wei(w3, gauge_address: str) -> int:
    """Instantaneous emissions rate (wei/sec) for a post-merger Aero gauge.

    LeafVoter has no rewardRate() — rate = emissionsPerVP * VP / 1e18,
    where VP is the gauge's decaying+permanent voting power at now.
    Returns 0 when the gauge is inactive or has no voting power.
    """
    gauge = w3.eth.contract(
        address=Web3.to_checksum_address(gauge_address), abi=AERO_GAUGE_ABI
    )
    voter_addr = gauge.functions.voter().call()
    voter = w3.eth.contract(address=Web3.to_checksum_address(voter_addr), abi=LEAF_VOTER_ABI)
    if not voter.functions.isActivated(gauge_address).call():
        return 0
    emissions_per_vp = int(voter.functions.emissionsPerVP().call())
    if emissions_per_vp == 0:
        return 0
    state = voter.functions.gaugeStates(gauge_address).call()
    # outputs: ceiling, claimed, lastSettlement, isRegistered, isActivated,
    # surplus, lastIndex, lastTimeIndex, point
    point = state[8] if len(state) > 8 else state[-1]
    now_ts = int(w3.eth.get_block("latest")["timestamp"])
    vp = _leaf_voter_point_vp(point, now_ts)
    if vp <= 0:
        return 0
    return emissions_per_vp * vp // (10 ** 18)


def legacy_gauge_reward_rate_wei(w3, gauge_address: str) -> int:
    """Legacy ICLGauge rewardRate (wei/sec), zeroed when the epoch ended."""
    gauge = w3.eth.contract(
        address=Web3.to_checksum_address(gauge_address), abi=AERODROME_GAUGE_ABI
    )
    period_finish = int(gauge.functions.periodFinish().call())
    now_ts = int(w3.eth.get_block("latest")["timestamp"])
    if now_ts >= period_finish:
        return 0
    return int(gauge.functions.rewardRate().call())


def slipstream_gauge_reward_rate_wei(w3, gauge_address: str, gauge_kind: str = "aero") -> int:
    """Effective AERO/xAERO emissions rate (wei/sec) for a Slipstream gauge.

    - aero (post-merger): LeafVoter emissionsPerVP × voting power
    - legacy: gauge.rewardRate() if periodFinish > now, else 0
    """
    try:
        if gauge_kind == "aero":
            return leaf_voter_reward_rate_wei(w3, gauge_address)
        return legacy_gauge_reward_rate_wei(w3, gauge_address)
    except Exception:
        return 0


def emissions_rewards_per_day(
    reward_rate_wei: int,
    position_liquidity: int,
    pool_staked_liquidity: int,
    *,
    in_range: bool,
) -> float:
    """Daily reward tokens for a staked in-range position.

    daily = (rewardRate / 1e18) * 86400 * (position_liq / pool_staked_liq)
    Zero when out of range, no staked liquidity, or no emissions rate.
    """
    if (
        not in_range
        or not reward_rate_wei
        or not pool_staked_liquidity
        or not position_liquidity
    ):
        return 0.0
    return (reward_rate_wei / 1e18) * 86400 * (position_liquidity / pool_staked_liquidity)


def fetch_position_aerodrome(w3, token_id: int, sickle_address: str = None,
                             npm_address: str = None, factory_address: str = None,
                             gauge_kind: str = "legacy") -> dict:
    """Aerodrome / Aero Slipstream position data. Deliberately NOT a
    call to fetch_position() with swapped constants — the shapes
    genuinely differ (tickSpacing vs fee in positions(), a 6-field
    slot0, a 10-field ticks() with fields in different positions),
    verified directly against the Slipstream interfaces rather than
    assumed from the Pancake precedent.

    `gauge_kind`:
      - "legacy": Aerodrome ICLGauge — earned(account, tokenId) and
        rewardToken().
      - "aero": post-merger Aero CLGauge — earned(account, tokenIds[])
        and a fixed AERO reward token (rewardToken() reverts).

    Emissions: if sickle_address is given and owner != Sickle, treat
    the owner as a gauge and read pending rewards. is_staked reflects
    each position's actual owner, not a uniform assumption."""
    npm_address = npm_address or AERODROME_NPM
    factory_address = factory_address or AERODROME_POOL_FACTORY
    npm = w3.eth.contract(address=npm_address, abi=AERODROME_NPM_ABI)
    pos = npm.functions.positions(token_id).call()
    (nonce, operator, token0, token1, tick_spacing, tick_lower, tick_upper,
     liquidity, fee_growth_inside0_last, fee_growth_inside1_last,
     tokens_owed0, tokens_owed1) = pos

    sym0, dec0 = _token_meta(w3, token0)
    sym1, dec1 = _token_meta(w3, token1)

    factory = w3.eth.contract(address=factory_address, abi=AERODROME_FACTORY_ABI)
    pool_address = factory.functions.getPool(token0, token1, tick_spacing).call()
    pool = w3.eth.contract(address=Web3.to_checksum_address(pool_address), abi=AERODROME_POOL_ABI)

    slot0 = pool.functions.slot0().call()
    sqrt_price_x96, current_tick = slot0[0], slot0[1]
    sqrt_price = sqrt_price_x96 / (2 ** 96)
    dynamic_fee = pool.functions.fee().call()
    pool_active_liquidity = pool.functions.liquidity().call()
    pool_staked_liquidity = None
    try:
        pool_staked_liquidity = int(pool.functions.stakedLiquidity().call())
    except Exception:
        pass
    unstaked_fee = None
    try:
        unstaked_fee = pool.functions.unstakedFee().call()
    except Exception:
        pass

    fee_growth_global0 = pool.functions.feeGrowthGlobal0X128().call()
    fee_growth_global1 = pool.functions.feeGrowthGlobal1X128().call()
    lower_tick_data = pool.functions.ticks(tick_lower).call()
    upper_tick_data = pool.functions.ticks(tick_upper).call()
    # Aerodrome shape: (liquidityGross, liquidityNet, stakedLiquidityNet,
    # feeGrowthOutside0X128, feeGrowthOutside1X128, rewardGrowthOutsideX128, ...)
    # feeGrowthOutside is at index 3,4 here — NOT 2,3 like Uniswap/Pancake,
    # because stakedLiquidityNet is inserted before it.
    lower_outside0, lower_outside1 = lower_tick_data[3], lower_tick_data[4]
    upper_outside0, upper_outside1 = upper_tick_data[3], upper_tick_data[4]

    fee_growth_inside0, fee_growth_inside1 = _live_fee_growth_inside(
        current_tick, tick_lower, tick_upper,
        fee_growth_global0, fee_growth_global1,
        lower_outside0, lower_outside1, upper_outside0, upper_outside1,
    )

    live_owed0 = _live_tokens_owed(
        tokens_owed0, liquidity, fee_growth_inside0, fee_growth_inside0_last
    )
    live_owed1 = _live_tokens_owed(
        tokens_owed1, liquidity, fee_growth_inside1, fee_growth_inside1_last
    )

    sqrt_lower = _tick_to_sqrt_price(tick_lower)
    sqrt_upper = _tick_to_sqrt_price(tick_upper)
    amt0_raw, amt1_raw = _amounts_for_liquidity(sqrt_price, sqrt_lower, sqrt_upper, liquidity)

    decimal_adjustment = 10 ** (dec0 - dec1)
    current_price = (sqrt_price ** 2) * decimal_adjustment
    price_lower = (sqrt_lower ** 2) * decimal_adjustment
    price_upper = (sqrt_upper ** 2) * decimal_adjustment

    in_range = tick_lower <= current_tick < tick_upper

    # AERO emissions: only meaningful for a staked position, and only
    # if we know which Sickle staked it. Owner-not-Sickle is our signal
    # that it's in a gauge; earned() reverting (owner isn't actually a
    # valid gauge, or some other edge case) degrades to None rather
    # than crashing the whole position fetch.
    is_staked = False
    pending_reward_raw = None
    reward_token_address = None
    gauge_address = None
    reward_rate_wei = None
    if sickle_address is not None:
        owner = npm.functions.ownerOf(token_id).call()
        if owner != sickle_address:
            is_staked = True
            gauge_address = owner
            try:
                if gauge_kind == "aero":
                    gauge = w3.eth.contract(address=owner, abi=AERO_GAUGE_ABI)
                    pending_reward_raw = gauge.functions.earned(sickle_address, [token_id]).call()
                    reward_token_address = AERO_TOKEN
                else:
                    gauge = w3.eth.contract(address=owner, abi=AERODROME_GAUGE_ABI)
                    pending_reward_raw = gauge.functions.earned(sickle_address, token_id).call()
                    reward_token_address = gauge.functions.rewardToken().call()
            except Exception:
                pass  # owner wasn't a gauge implementing this interface, or call reverted
            reward_rate_wei = slipstream_gauge_reward_rate_wei(w3, owner, gauge_kind)

    pending_reward = None
    reward_token_symbol = None
    if pending_reward_raw is not None and reward_token_address is not None:
        reward_token_symbol, reward_dec = _token_meta(w3, reward_token_address)
        pending_reward = pending_reward_raw / (10 ** reward_dec)

    return {
        "token_id": token_id,
        "pool_address": pool_address,
        "token0": {"address": token0, "symbol": sym0, "decimals": dec0},
        "token1": {"address": token1, "symbol": sym1, "decimals": dec1},
        # Live pool.fee() (uint24, same 1e-6 units as Uniswap fee tiers).
        # NOT tickSpacing from positions() — that field is int24 spacing
        # (e.g. 50), and mistaking it for fee_tier would wreck APR math
        # in attach_estimated_apr (fee_tier / 1_000_000).
        "fee_tier": dynamic_fee,
        "unstaked_fee": unstaked_fee,
        "tick_lower": tick_lower,
        "tick_upper": tick_upper,
        "current_tick": current_tick,
        "in_range": in_range,
        "liquidity": liquidity,
        "pool_active_liquidity": pool_active_liquidity,
        "pool_staked_liquidity": pool_staked_liquidity,
        "amount0": amt0_raw / (10 ** dec0),
        "amount1": amt1_raw / (10 ** dec1),
        "current_price": current_price,
        "price_lower": price_lower,
        "price_upper": price_upper,
        "is_staked": is_staked,
        "gauge_address": gauge_address,
        "reward_rate_wei": reward_rate_wei,
        "reward_token_address": reward_token_address,
        "reward_token_symbol": reward_token_symbol,
        "pending_reward": pending_reward,
        "uncollected_fees0": live_owed0 / (10 ** dec0),
        "uncollected_fees1": live_owed1 / (10 ** dec1),
    }


def fetch_position_aero(w3, token_id: int, sickle_address: str = None) -> dict:
    """Post-merger Aero Slipstream fetch — same pool/NPM shapes as
    legacy Aerodrome, different NPM/factory addresses and gauge ABI."""
    return fetch_position_aerodrome(
        w3, token_id, sickle_address=sickle_address,
        npm_address=AERO_NPM, factory_address=AERO_POOL_FACTORY,
        gauge_kind="aero",
    )


PROTOCOLS = {
    "uniswap": {
        "npm": UNISWAP_V3_NPM, "factory": UNISWAP_V3_FACTORY, "label": "Uniswap V3",
        "discovery": "dynamic",
        "fetch_fn": functools.partial(fetch_position, npm_address=UNISWAP_V3_NPM,
                                       factory_address=UNISWAP_V3_FACTORY, pool_abi=UNISWAP_POOL_ABI),
    },
    "pancake": {
        "npm": PANCAKE_V3_NPM, "factory": PANCAKE_V3_FACTORY, "label": "PancakeSwap V3",
        "discovery": "dynamic",
        "fetch_fn": fetch_position_pancake_with_rewards,
    },
    "aerodrome": {
        "npm": AERODROME_NPM, "factory": AERODROME_POOL_FACTORY, "label": "Aerodrome Slipstream",
        # Ownership varies (Sickle directly OR an ICLGauge) — see
        # discover_aerodrome_token_ids(). Not plain "dynamic", which
        # only keeps ownerOf == Sickle and would drop gauge-staked NFTs.
        "discovery": "dynamic_aerodrome",
        "fetch_fn": fetch_position_aerodrome,
    },
    "aero": {
        "npm": AERO_NPM, "factory": AERO_POOL_FACTORY, "label": "Aero Slipstream",
        "discovery": "dynamic_aerodrome",
        "fetch_fn": fetch_position_aero,
    },
}

OPTIMISM_PROTOCOLS = {
    "uniswap": {
        "npm": OPTIMISM_UNISWAP_V3_NPM, "factory": OPTIMISM_UNISWAP_V3_FACTORY, "label": "Uniswap V3",
        "discovery": "enumerate_owner",
        "expected_owner": OPTIMISM_SICKLE_ADDRESS,
        "fetch_fn": functools.partial(fetch_position, npm_address=OPTIMISM_UNISWAP_V3_NPM,
                                       factory_address=OPTIMISM_UNISWAP_V3_FACTORY, pool_abi=UNISWAP_POOL_ABI),
    },
}

MAINNET_PROTOCOLS = {
    "uniswap": {
        "npm": MAINNET_UNISWAP_V3_NPM, "factory": MAINNET_UNISWAP_V3_FACTORY, "label": "Uniswap V3",
        "discovery": "known_owner_check",
        "known_token_ids": MAINNET_KNOWN_TOKEN_IDS["uniswap"],
        "expected_owner": MAINNET_SICKLE_ADDRESS,
        "fetch_fn": functools.partial(fetch_position, npm_address=MAINNET_UNISWAP_V3_NPM,
                                       factory_address=MAINNET_UNISWAP_V3_FACTORY, pool_abi=UNISWAP_POOL_ABI),
    },
}

# Each chain resolves its Sickle differently: Base has a verified
# factory (SickleFactory.sickles(wallet)); Optimism and mainnet don't,
# so a fixed known Sickle address is used there instead (see the
# OPTIMISM_*/MAINNET_* comments above) — shown for reference/display,
# not used for per-protocol discovery (each protocol carries its own
# 'discovery' mode — Base mixes plain 'dynamic' Uniswap/Pancake with
# Aerodrome's 'dynamic_aerodrome' gauge-aware path).
CHAINS = {
    "base": {
        "label": "Base",
        "gecko_network": "base",
        "protocols": PROTOCOLS,
        "sickle_resolution": "dynamic",
    },
    "optimism": {
        "label": "Optimism",
        "gecko_network": "optimism",
        "protocols": OPTIMISM_PROTOCOLS,
        "sickle_resolution": "fixed",
        "fixed_sickle_address": OPTIMISM_SICKLE_ADDRESS,
    },
    "mainnet": {
        "label": "Ethereum",
        "gecko_network": "eth",
        "protocols": MAINNET_PROTOCOLS,
        "sickle_resolution": "fixed",
        "fixed_sickle_address": MAINNET_SICKLE_ADDRESS,
    },
}

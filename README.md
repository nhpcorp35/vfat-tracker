# vfat-tracker

Tracks vfat/Sickle-held Uniswap-V3-shaped LP positions across chains and serves a small dashboard at [vfat.lptracker.info](https://vfat.lptracker.info).

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in secrets
python app.py
```

## Market data / spot prices

USD token prices resolve in this order:

1. **USD stables** (USDC, USDT, …) → pegged at `$1.00`
2. **Coinbase** public spot (`https://api.coinbase.com/v2/prices/{PRODUCT}/spot`, no API key) for listed majors — ETH/WETH, BTC/WBTC/cbBTC, VVV, SOL, TAO, AERO, CAKE, OP, …
3. **CoinGecko onchain** fallback for long-tail tokens, or when Coinbase errors/times out

| `COINGECKO_API_KEY` | Onchain / volume base URL | Auth |
|---|---|---|
| set (Pro / Basic paid) | `https://pro-api.coingecko.com/api/v3/onchain/...` | `x-cg-pro-api-key` header |
| unset (local / free) | `https://api.geckoterminal.com/api/v2/...` | none |

Pool volume and estimated APR still use CoinGecko / GeckoTerminal. Set `COINGECKO_API_KEY` in Railway (or `.env`) to the CoinGecko Basic/Pro key. Do not commit the key.

Caches: Coinbase/Gecko spot ~15s fresh TTL (stale kept on errors); positions response ~20s. Transient failures keep last-good prices/volumes so the UI does not flash `—` blanks.

## Tests

```bash
python3 -m unittest discover -s . -p 'test_*.py'
```

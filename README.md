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

## CoinGecko / market data

USD prices, pool volume, and estimated APR come from CoinGecko’s onchain (GeckoTerminal) API.

| `COINGECKO_API_KEY` | Base URL | Auth |
|---|---|---|
| set (Pro / Basic paid) | `https://pro-api.coingecko.com/api/v3/onchain/...` | `x-cg-pro-api-key` header |
| unset (local / free) | `https://api.geckoterminal.com/api/v2/...` | none |

Set `COINGECKO_API_KEY` in Railway (or `.env`) to the CoinGecko Basic/Pro key. Do not commit the key. Responses are cached (prices ~5 minutes, pool volume ~30 minutes); on transient errors the last good prices/volumes are kept so the UI does not flash `—` blanks.

## Tests

```bash
python3 -m unittest test_auth.py test_vs_hold.py test_coingecko.py
```

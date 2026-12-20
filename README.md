# PoolProof

**Discipline: Precision** · Code Olympics Winter Championship 2026

Exact integer quotes for constant-product AMM pools, with a test suite
that tries to break them before you do.

Every amount is an integer in the token's smallest unit, exactly as it
sits on chain. No float ever enters a calculation. A float quote is how
a trading bot bleeds one rounding error at a time, and how an auditor
finds it. PoolProof exists so a quote can be checked to the wei, by a
human, a bot, or a judge with hostile inputs.

## Run it

Python 3.10 or newer, standard library only. Nothing to install.

```bash
python3 -m poolproof quote < examples/quote.json
python3 -m poolproof route < examples/route.json
```

```json
{
  "token_in": "WETH",
  "token_out": "USDC",
  "amount_in": "1000000000000000000",
  "amount_out": "2988020943",
  "fee_bps": 30,
  "price_impact_bps": 39,
  "spot_price": "3/1000000000",
  "execution_price": "2988020943/1000000000000000000",
  "min_amount_out": "2973080838"
}
```

Commands: `quote`, `exact-out`, `route`, `lp-mint`, `lp-burn`. Each
takes one JSON request, as an argument or on stdin, and answers with
JSON. Amounts may be integers or decimal strings; strings are the safe
way to send values above 2^53, where JSON numbers stop being exact in
most tools. Invalid input exits with code 2 and a JSON error that says
what was wrong. Never a traceback.

As a library:

```python
from poolproof import Pool, quote_exact_in, find_best_route

pool = Pool("WETH", "USDC", 1000 * 10**18, 3_000_000 * 10**6, fee_bps=30)
quote = quote_exact_in(pool, "WETH", 10**18)
assert quote.amount_out == 2_988_020_943
```

## Run the tests

```bash
python3 -m unittest discover -s tests
```

39 tests, under a second, no dependencies. Three layers:

- **Known vectors and brute-force proofs** (`tests/test_core.py`). On
  small pools the suite checks the formulas against exhaustive search:
  an exact-output quote is the *minimal* input that buys the output
  (one wei less fails), and an exact-input quote is maximal (one wei
  more out would break the constant-product invariant).
- **Seeded property tests** (`tests/test_properties.py`). 10,000 random
  pools check that k never decreases, bigger inputs never buy less,
  round trips never profit, and price impact stays sane. The seed is
  fixed, so a failure reproduces exactly.
- **Hostile input** (`tests/test_core.py`, `tests/test_cli.py`). The
  parser and the CLI envelope are fed booleans where integers belong,
  floats, NaN, duplicate JSON keys, deeply nested JSON, oversized
  input, drain attempts, dust trades, and amounts at the uint256 edge.

The suite already earned its keep during the build: it caught the
amount parser accepting `"10\n"`, because `$` in a regex also matches
before a trailing newline. The fix and the regression test are both in
the history.

## Decisions

- **Exact ceiling, not formula plus one.** The reference AMM
  implementation adds a defensive `+ 1` to exact-output quotes.
  PoolProof computes the true ceiling, so the quoted input is provably
  minimal. The brute-force tests prove it rather than assert it.
- **Rounding always favours the pool**, matching on-chain behaviour:
  outputs floor, required inputs ceil, slippage bounds floor for
  minimum-out and ceil for maximum-in.
- **Dust is an error, not a zero.** A trade whose output rounds to
  zero raises `DustTrade` instead of quoting nothing for something.
- **Routing is exhaustive, not greedy.** Simple paths up to 4 hops over
  at most 64 pools, best output wins, ties break toward fewer hops then
  the lexicographically smaller path. At this scale exhaustive search
  always terminates fast and cannot miss the route a greedy hop choice
  would.
- **Strict amount grammar.** Digits only. No sign, spaces, underscores,
  hex, exponents, leading zeros, or non-ASCII digits. Anything looser
  is how one parser's `1_000` becomes another parser's surprise.
- **First LP mint locks the minimum.** `sqrt(a*b) - 1000`, the standard
  defence against share-price inflation. Unbalanced deposits mint by
  the smaller side, so the excess is donated, not dilutive.

## Edge cases covered

Zero and dust amounts; buying the entire reserve; amounts at and past
uint256; bool, float, NaN and stringly-typed amounts; empty, padded,
control-character and overlong token names; zero, negative and float
reserves; fees from 0 to 9999 bps; routes with cycles, no route, hop
and pool caps; first-mint minimum liquidity; burning more shares than
exist; duplicate JSON keys; non-finite JSON numbers; unknown and
missing fields; input over 1 MB.

## What it does not handle

- Concentrated liquidity (Uniswap v3 style ticks). This is the
  constant-product model only.
- Token decimals. Amounts are raw smallest units; converting for
  display is the caller's job, deliberately, so nothing rounds twice.
- Live pool state. Reserves are inputs. Fetching them needs an RPC
  endpoint and a key, and judges should not need either to check math.
- Fees above 9999 bps, routes over 4 hops, or more than 64 pools.
  These raise clear errors instead of degrading quietly.

## How AI tools were used

Built solo by Yusron Nizar with an AI coding agent (Muse) as pair
programmer, inside the event window. The agent drafted the core math,
CLI and tests from a brief we shaped together; every formula was then
checked against brute-force and property tests rather than trusted,
which is how the parser bug above surfaced. Design decisions, scope
cuts and final code are mine, and I can explain every line.

"""Command line interface: JSON in, JSON out, errors that say why.

Amounts in JSON may be integers or decimal strings. Strings are the
safe way to send values above 2**53, where JSON numbers stop being
exact in most tools. Floats are rejected outright: a quote computed
from ``1e18`` as a float is already wrong before the math starts.

Exit codes: 0 on success, 2 on any invalid input. Errors are a JSON
object on stderr, never a traceback.
"""

from __future__ import annotations

import json
import sys

from .core import (
    Pool,
    PoolProofError,
    burn_liquidity,
    find_best_route,
    max_amount_in,
    min_amount_out,
    mint_liquidity,
    quote_exact_in,
    quote_exact_out,
)

MAX_INPUT_BYTES = 1_000_000

COMMANDS = ("quote", "exact-out", "route", "lp-mint", "lp-burn")


class CliError(PoolProofError):
    """The request envelope itself was malformed."""


def _reject_constant(value: str) -> None:
    raise CliError(f"non-finite JSON number is not allowed: {value}")


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise CliError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def parse_request(raw: str) -> dict:
    if len(raw.encode("utf-8", "surrogatepass")) > MAX_INPUT_BYTES:
        raise CliError("input is larger than 1 MB")
    try:
        data = json.loads(
            raw,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except CliError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise CliError(f"invalid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise CliError("request must be a JSON object")
    return data


def _require(data: dict, field: str) -> object:
    if field not in data:
        raise CliError(f"missing field: {field}")
    return data[field]


def _reject_unknown(data: dict, allowed: set[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise CliError(f"unknown field(s): {', '.join(unknown)}")


def _pool_from(data: object) -> Pool:
    if not isinstance(data, dict):
        raise CliError("pool must be a JSON object")
    _reject_unknown(data, {"token_a", "token_b", "reserve_a", "reserve_b", "fee_bps"})
    return Pool(
        token_a=_require(data, "token_a"),  # type: ignore[arg-type]
        token_b=_require(data, "token_b"),  # type: ignore[arg-type]
        reserve_a=_require(data, "reserve_a"),  # type: ignore[arg-type]
        reserve_b=_require(data, "reserve_b"),  # type: ignore[arg-type]
        fee_bps=data.get("fee_bps", 30),  # type: ignore[arg-type]
    )


def _quote_payload(quote) -> dict:
    return {
        "token_in": quote.token_in,
        "token_out": quote.token_out,
        "amount_in": str(quote.amount_in),
        "amount_out": str(quote.amount_out),
        "fee_bps": quote.fee_bps,
        "price_impact_bps": quote.price_impact_bps,
        "spot_price": f"{quote.spot_price.numerator}/{quote.spot_price.denominator}",
        "execution_price": (
            f"{quote.execution_price.numerator}/{quote.execution_price.denominator}"
        ),
    }


def run(command: str, data: dict) -> dict:
    if command in ("quote", "exact-out"):
        _reject_unknown(
            data, {"pool", "token_in", "amount_in", "amount_out", "slippage_bps"}
        )
        pool = _pool_from(_require(data, "pool"))
        token_in = _require(data, "token_in")
        if command == "quote":
            quote = quote_exact_in(pool, token_in, _require(data, "amount_in"))  # type: ignore[arg-type]
            payload = _quote_payload(quote)
            if "slippage_bps" in data:
                payload["min_amount_out"] = str(
                    min_amount_out(quote.amount_out, data["slippage_bps"])
                )
            return payload
        quote = quote_exact_out(pool, token_in, _require(data, "amount_out"))  # type: ignore[arg-type]
        payload = _quote_payload(quote)
        if "slippage_bps" in data:
            payload["max_amount_in"] = str(
                max_amount_in(quote.amount_in, data["slippage_bps"])
            )
        return payload

    if command == "route":
        _reject_unknown(data, {"pools", "token_in", "token_out", "amount_in", "max_hops"})
        raw_pools = _require(data, "pools")
        if not isinstance(raw_pools, list):
            raise CliError("pools must be a JSON array")
        pools = [_pool_from(item) for item in raw_pools]
        route = find_best_route(
            pools,
            _require(data, "token_in"),  # type: ignore[arg-type]
            _require(data, "token_out"),  # type: ignore[arg-type]
            _require(data, "amount_in"),
            data.get("max_hops", 3),  # type: ignore[arg-type]
        )
        return {
            "path": list(route.path),
            "amount_in": str(route.amount_in),
            "amount_out": str(route.amount_out),
            "hops": [
                {
                    "pool_index": hop.pool_index,
                    "token_in": hop.token_in,
                    "token_out": hop.token_out,
                    "amount_in": str(hop.amount_in),
                    "amount_out": str(hop.amount_out),
                }
                for hop in route.hops
            ],
        }

    if command == "lp-mint":
        _reject_unknown(data, {"pool", "total_supply", "amount_a", "amount_b"})
        pool = _pool_from(_require(data, "pool"))
        minted = mint_liquidity(
            pool,
            _require(data, "total_supply"),
            _require(data, "amount_a"),
            _require(data, "amount_b"),
        )
        return {"liquidity_minted": str(minted)}

    if command == "lp-burn":
        _reject_unknown(data, {"pool", "total_supply", "shares"})
        pool = _pool_from(_require(data, "pool"))
        amount_a, amount_b = burn_liquidity(
            pool, _require(data, "total_supply"), _require(data, "shares")
        )
        return {"amount_a": str(amount_a), "amount_b": str(amount_b)}

    raise CliError(f"unknown command: {command!r} (expected one of {COMMANDS})")


USAGE = """usage: python3 -m poolproof <command> [json]

commands: quote, exact-out, route, lp-mint, lp-burn
The JSON request comes from the argument, or from stdin when omitted.
See examples/ and the README for request shapes.
"""


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] in ("-h", "--help"):
        sys.stdout.write(USAGE)
        return 0 if args else 2
    command = args[0]
    try:
        if len(args) > 2:
            raise CliError("expected at most one JSON argument")
        raw = args[1] if len(args) == 2 else sys.stdin.read(MAX_INPUT_BYTES + 1)
        payload = run(command, parse_request(raw))
    except PoolProofError as exc:
        json.dump({"error": type(exc).__name__, "message": str(exc)}, sys.stderr)
        sys.stderr.write("\n")
        return 2
    json.dump(payload, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

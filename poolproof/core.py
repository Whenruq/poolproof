"""Exact integer math for constant-product AMM pools.

Every amount is an integer in the token's smallest unit, exactly as it
would be on chain. No float ever enters a calculation: a float quote is
how trading bots lose money one rounding error at a time, and how
auditors earn it back.

The formulas follow the Uniswap v2 constant-product model with a
per-pool fee in basis points. Where the reference implementation adds
a defensive ``+ 1``, this module computes the true ceiling instead, so
an exact-output quote is provably the smallest input that works. The
test suite proves that by brute force on small pools.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt

UINT256_MAX = 2**256 - 1
BPS_DENOMINATOR = 10_000
MAX_FEE_BPS = 9_999
MAX_TOKEN_LENGTH = 64
MAX_POOLS = 64
MAX_HOPS_LIMIT = 4
MINIMUM_LIQUIDITY = 1_000

_AMOUNT_RE = re.compile(r"(0|[1-9][0-9]*)")


class PoolProofError(ValueError):
    """Base class for every error this library raises on bad input."""


class InvalidAmount(PoolProofError):
    """An amount was the wrong type, malformed, or out of range."""


class InvalidPool(PoolProofError):
    """A pool definition was malformed."""


class InsufficientLiquidity(PoolProofError):
    """The pool cannot satisfy the trade at any price."""


class DustTrade(PoolProofError):
    """The trade is so small that it rounds to zero."""


class NoRoute(PoolProofError):
    """No path of pools connects the two tokens."""


def parse_amount(value: object, name: str = "amount") -> int:
    """Parse an amount from an int or a strict decimal string.

    Strings exist because JSON numbers above 2**53 lose precision in
    most tools, so serious callers send big integers as text. The
    grammar is deliberately narrow: digits only, no sign, no spaces,
    no underscores, no hex, no exponent, no leading zeros. Anything
    looser is how ``"1_000"`` or ``" 10 "`` slips past one parser and
    means something else to the next.
    """
    if isinstance(value, bool):
        raise InvalidAmount(f"{name} must be an integer, not a boolean")
    if isinstance(value, int):
        amount = value
    elif isinstance(value, str):
        if len(value) > 78:
            raise InvalidAmount(f"{name} has too many digits")
        # fullmatch, not match with $: $ also matches before a trailing
        # newline, which would let "10\n" through as an amount.
        if not _AMOUNT_RE.fullmatch(value):
            raise InvalidAmount(f"{name} is not a plain decimal integer: {value!r}")
        amount = int(value)
    else:
        raise InvalidAmount(
            f"{name} must be an integer or decimal string, got {type(value).__name__}"
        )
    if amount < 0:
        raise InvalidAmount(f"{name} must not be negative")
    if amount > UINT256_MAX:
        raise InvalidAmount(f"{name} exceeds the uint256 range")
    return amount


def _require_positive(amount: int, name: str) -> int:
    if amount == 0:
        raise InvalidAmount(f"{name} must be greater than zero")
    return amount


def _validate_token(token: object, name: str) -> str:
    if not isinstance(token, str):
        raise InvalidPool(f"{name} must be a string")
    if not token or token != token.strip():
        raise InvalidPool(f"{name} must be non-empty without surrounding spaces")
    if len(token) > MAX_TOKEN_LENGTH:
        raise InvalidPool(f"{name} is longer than {MAX_TOKEN_LENGTH} characters")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
        raise InvalidPool(f"{name} contains control characters")
    return token


def _validate_fee(fee_bps: object) -> int:
    if isinstance(fee_bps, bool) or not isinstance(fee_bps, int):
        raise InvalidPool("fee_bps must be an integer")
    if not 0 <= fee_bps <= MAX_FEE_BPS:
        raise InvalidPool(f"fee_bps must be between 0 and {MAX_FEE_BPS}")
    return fee_bps


@dataclass(frozen=True)
class Pool:
    """One constant-product pool between two tokens."""

    token_a: str
    token_b: str
    reserve_a: int
    reserve_b: int
    fee_bps: int = 30

    def __post_init__(self) -> None:
        _validate_token(self.token_a, "token_a")
        _validate_token(self.token_b, "token_b")
        if self.token_a == self.token_b:
            raise InvalidPool("a pool needs two different tokens")
        for name in ("reserve_a", "reserve_b"):
            reserve = parse_amount(getattr(self, name), name)
            _require_positive(reserve, name)
            object.__setattr__(self, name, reserve)
        _validate_fee(self.fee_bps)

    def reserves_for(self, token_in: str) -> tuple[int, int, str]:
        """Return (reserve_in, reserve_out, token_out) for a trade direction."""
        _validate_token(token_in, "token_in")
        if token_in == self.token_a:
            return self.reserve_a, self.reserve_b, self.token_b
        if token_in == self.token_b:
            return self.reserve_b, self.reserve_a, self.token_a
        raise InvalidPool(f"token {token_in!r} is not in this pool")

    def other_token(self, token: str) -> str | None:
        if token == self.token_a:
            return self.token_b
        if token == self.token_b:
            return self.token_a
        return None

    @property
    def k(self) -> int:
        return self.reserve_a * self.reserve_b


@dataclass(frozen=True)
class Quote:
    token_in: str
    token_out: str
    amount_in: int
    amount_out: int
    fee_bps: int
    price_impact_bps: int
    spot_price: Fraction
    execution_price: Fraction


def _price_impact_bps(reserve_in: int, reserve_out: int,
                      amount_in: int, amount_out: int) -> int:
    """How much worse than spot the execution price is, in bps, floored.

    Computed as an exact fraction first, so the floor is the only
    rounding that ever happens.
    """
    spot = Fraction(reserve_out, reserve_in)
    execution = Fraction(amount_out, amount_in)
    impact = (1 - execution / spot) * BPS_DENOMINATOR
    return impact.numerator // impact.denominator


def quote_exact_in(pool: Pool, token_in: str, amount_in: object) -> Quote:
    """Quote selling exactly ``amount_in`` of ``token_in``.

    The output is floored, in the pool's favour, matching on-chain
    behaviour. A trade whose output rounds to zero is rejected as
    dust instead of silently quoting nothing for something.
    """
    amount = _require_positive(parse_amount(amount_in, "amount_in"), "amount_in")
    reserve_in, reserve_out, token_out = pool.reserves_for(token_in)
    amount_in_after_fee = amount * (BPS_DENOMINATOR - pool.fee_bps)
    numerator = amount_in_after_fee * reserve_out
    denominator = reserve_in * BPS_DENOMINATOR + amount_in_after_fee
    amount_out = numerator // denominator
    if amount_out == 0:
        raise DustTrade("amount_in is too small: output rounds to zero")
    if amount_out >= reserve_out:  # unreachable in exact math; kept as a guard
        raise InsufficientLiquidity("output would drain the pool")
    return Quote(
        token_in=token_in,
        token_out=token_out,
        amount_in=amount,
        amount_out=amount_out,
        fee_bps=pool.fee_bps,
        price_impact_bps=_price_impact_bps(reserve_in, reserve_out, amount, amount_out),
        spot_price=Fraction(reserve_out, reserve_in),
        execution_price=Fraction(amount_out, amount),
    )


def quote_exact_out(pool: Pool, token_in: str, amount_out: object) -> Quote:
    """Quote buying exactly ``amount_out``; returns the minimal input.

    The input is the exact ceiling of the inverted formula, not the
    formula plus one. The tests verify minimality directly: one wei
    less input must fail to buy the requested output.
    """
    wanted = _require_positive(parse_amount(amount_out, "amount_out"), "amount_out")
    reserve_in, reserve_out, token_out = pool.reserves_for(token_in)
    if wanted >= reserve_out:
        raise InsufficientLiquidity(
            "amount_out must be smaller than the pool reserve"
        )
    numerator = reserve_in * wanted * BPS_DENOMINATOR
    denominator = (reserve_out - wanted) * (BPS_DENOMINATOR - pool.fee_bps)
    amount_in = -(-numerator // denominator)  # exact ceiling
    if amount_in > UINT256_MAX:
        raise InsufficientLiquidity("required input exceeds the uint256 range")
    return Quote(
        token_in=token_in,
        token_out=token_out,
        amount_in=amount_in,
        amount_out=wanted,
        fee_bps=pool.fee_bps,
        price_impact_bps=_price_impact_bps(reserve_in, reserve_out, amount_in, wanted),
        spot_price=Fraction(reserve_out, reserve_in),
        execution_price=Fraction(wanted, amount_in),
    )


def min_amount_out(amount_out: object, slippage_bps: object) -> int:
    """The smallest output to accept given a slippage tolerance.

    Floored, because accepting a fraction more than the tolerance
    allows is still accepting more than the tolerance allows.
    """
    amount = parse_amount(amount_out, "amount_out")
    bps = _validate_slippage(slippage_bps)
    return amount * (BPS_DENOMINATOR - bps) // BPS_DENOMINATOR


def max_amount_in(amount_in: object, slippage_bps: object) -> int:
    """The largest input to pay given a slippage tolerance. Ceiled."""
    amount = parse_amount(amount_in, "amount_in")
    bps = _validate_slippage(slippage_bps)
    numerator = amount * (BPS_DENOMINATOR + bps)
    return -(-numerator // BPS_DENOMINATOR)


def _validate_slippage(slippage_bps: object) -> int:
    if isinstance(slippage_bps, bool) or not isinstance(slippage_bps, int):
        raise InvalidAmount("slippage_bps must be an integer")
    if not 0 <= slippage_bps <= BPS_DENOMINATOR:
        raise InvalidAmount(f"slippage_bps must be between 0 and {BPS_DENOMINATOR}")
    return slippage_bps


@dataclass(frozen=True)
class Hop:
    pool_index: int
    token_in: str
    token_out: str
    amount_in: int
    amount_out: int


@dataclass(frozen=True)
class Route:
    hops: tuple[Hop, ...]
    amount_in: int
    amount_out: int

    @property
    def path(self) -> tuple[str, ...]:
        return (self.hops[0].token_in,) + tuple(h.token_out for h in self.hops)


def find_best_route(pools: list[Pool], token_in: str, token_out: str,
                    amount_in: object, max_hops: int = 3) -> Route:
    """Find the route that returns the most ``token_out``.

    Exhaustive search over simple paths (no token visited twice),
    which is the honest algorithm at this scale: with the pool and
    hop caps below it always terminates quickly, and it cannot miss
    the best route the way a greedy hop-by-hop choice can. Ties break
    toward fewer hops, then the lexicographically smaller path, so
    the answer is deterministic.
    """
    _validate_token(token_in, "token_in")
    _validate_token(token_out, "token_out")
    if token_in == token_out:
        raise InvalidPool("token_in and token_out must differ")
    if isinstance(max_hops, bool) or not isinstance(max_hops, int):
        raise InvalidAmount("max_hops must be an integer")
    if not 1 <= max_hops <= MAX_HOPS_LIMIT:
        raise InvalidAmount(f"max_hops must be between 1 and {MAX_HOPS_LIMIT}")
    if not isinstance(pools, (list, tuple)):
        raise InvalidPool("pools must be a list")
    if len(pools) > MAX_POOLS:
        raise InvalidPool(f"at most {MAX_POOLS} pools per route search")
    for pool in pools:
        if not isinstance(pool, Pool):
            raise InvalidPool("every pool must be a Pool")
    amount = _require_positive(parse_amount(amount_in, "amount_in"), "amount_in")

    best: Route | None = None

    def consider(route: Route) -> None:
        nonlocal best
        if best is None:
            best = route
            return
        key = (-route.amount_out, len(route.hops), route.path)
        best_key = (-best.amount_out, len(best.hops), best.path)
        if key < best_key:
            best = route

    def walk(current: str, current_amount: int,
             visited: frozenset[str], hops: tuple[Hop, ...]) -> None:
        if current == token_out and hops:
            consider(Route(hops=hops, amount_in=amount, amount_out=current_amount))
            return
        if len(hops) >= max_hops:
            return
        for index, pool in enumerate(pools):
            nxt = pool.other_token(current)
            if nxt is None or nxt in visited:
                continue
            try:
                quote = quote_exact_in(pool, current, current_amount)
            except DustTrade:
                continue
            hop = Hop(index, current, nxt, current_amount, quote.amount_out)
            walk(nxt, quote.amount_out, visited | {nxt}, hops + (hop,))

    walk(token_in, amount, frozenset({token_in}), ())
    if best is None:
        raise NoRoute(f"no route from {token_in!r} to {token_out!r}")
    return best


def mint_liquidity(pool: Pool, total_supply: object,
                   amount_a: object, amount_b: object) -> int:
    """LP tokens minted for adding ``amount_a``/``amount_b`` to ``pool``.

    The first deposit mints ``sqrt(a*b)`` minus the permanently locked
    minimum, the standard defence against share-price inflation. Later
    deposits mint the smaller of the two proportional shares, floored,
    so an unbalanced deposit donates its excess to existing holders
    instead of diluting them.
    """
    supply = parse_amount(total_supply, "total_supply")
    a = _require_positive(parse_amount(amount_a, "amount_a"), "amount_a")
    b = _require_positive(parse_amount(amount_b, "amount_b"), "amount_b")
    if supply == 0:
        minted = isqrt(a * b) - MINIMUM_LIQUIDITY
        if minted <= 0:
            raise DustTrade("first deposit is too small to mint liquidity")
        return minted
    minted = min(a * supply // pool.reserve_a, b * supply // pool.reserve_b)
    if minted == 0:
        raise DustTrade("deposit is too small to mint liquidity")
    return minted


def burn_liquidity(pool: Pool, total_supply: object,
                   shares: object) -> tuple[int, int]:
    """Tokens returned for burning ``shares`` LP tokens, both floored."""
    supply = _require_positive(parse_amount(total_supply, "total_supply"),
                                "total_supply")
    burned = _require_positive(parse_amount(shares, "shares"), "shares")
    if burned > supply:
        raise InvalidAmount("shares exceed the total supply")
    amount_a = burned * pool.reserve_a // supply
    amount_b = burned * pool.reserve_b // supply
    if amount_a == 0 or amount_b == 0:
        raise DustTrade("shares are too small to redeem both tokens")
    return amount_a, amount_b

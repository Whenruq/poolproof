"""Core math tests: known vectors, brute-force proofs, hostile input."""

import unittest
from fractions import Fraction

from poolproof import (
    DustTrade,
    InsufficientLiquidity,
    InvalidAmount,
    InvalidPool,
    NoRoute,
    Pool,
    burn_liquidity,
    find_best_route,
    max_amount_in,
    min_amount_out,
    mint_liquidity,
    parse_amount,
    quote_exact_in,
    quote_exact_out,
)

UINT256_MAX = 2**256 - 1


class KnownVectors(unittest.TestCase):
    def test_uniswap_style_quote(self):
        # 1 WETH into 1000 WETH / 3,000,000 USDC (6dp) at 0.30% fee.
        pool = Pool("WETH", "USDC", 1000 * 10**18, 3_000_000 * 10**6, 30)
        quote = quote_exact_in(pool, "WETH", 10**18)
        self.assertEqual(quote.amount_out, 2_988_020_943)
        self.assertEqual(quote.spot_price, Fraction(3, 10**9))
        self.assertEqual(quote.price_impact_bps, 39)

    def test_zero_fee_simple_pool(self):
        pool = Pool("A", "B", 1000, 1000, 0)
        # out = 100*1000/1100 = 90.90... floored to 90
        self.assertEqual(quote_exact_in(pool, "A", 100).amount_out, 90)
        self.assertEqual(quote_exact_in(pool, "B", 100).amount_out, 90)

    def test_exact_out_inverts_exact_in(self):
        pool = Pool("A", "B", 10**6, 4 * 10**6, 30)
        forward = quote_exact_in(pool, "A", 10_000)
        backward = quote_exact_out(pool, "A", forward.amount_out)
        self.assertLessEqual(backward.amount_in, 10_000)

    def test_slippage_bounds(self):
        self.assertEqual(min_amount_out(10_000, 50), 9_950)
        self.assertEqual(min_amount_out(101, 50), 100)  # floored
        self.assertEqual(max_amount_in(10_000, 50), 10_050)
        self.assertEqual(max_amount_in(101, 50), 102)  # ceiled
        self.assertEqual(min_amount_out(10_000, 0), 10_000)
        self.assertEqual(min_amount_out(10_000, 10_000), 0)


class BruteForceProofs(unittest.TestCase):
    """On small pools, check the formulas against exhaustive search."""

    def test_exact_out_is_minimal(self):
        for reserve_in, reserve_out in [(100, 100), (37, 911), (1000, 3), (5, 5)]:
            for fee in (0, 30, 100, 9999):
                pool = Pool("A", "B", reserve_in, reserve_out, fee)
                for wanted in range(1, reserve_out):
                    quote = quote_exact_out(pool, "A", wanted)
                    # The quoted input buys at least the wanted output...
                    bought = quote_exact_in(pool, "A", quote.amount_in)
                    self.assertGreaterEqual(bought.amount_out, wanted)
                    # ...and one wei less does not (unless input is 1).
                    if quote.amount_in > 1:
                        try:
                            less = quote_exact_in(pool, "A", quote.amount_in - 1)
                            self.assertLess(less.amount_out, wanted)
                        except DustTrade:
                            pass

    def test_exact_in_is_maximal(self):
        # Output is the floor: out+1 would break the constant product
        # invariant once the fee-adjusted input is credited.
        for reserve_in, reserve_out, fee in [(100, 100, 0), (1000, 777, 30),
                                             (13, 10**5, 5)]:
            pool = Pool("A", "B", reserve_in, reserve_out, fee)
            for amount in (1, 2, 7, 50, 999, 10**6):
                try:
                    quote = quote_exact_in(pool, "A", amount)
                except DustTrade:
                    continue
                credited = amount * (10_000 - fee)
                # (reserve_in*10000 + credited) * (reserve_out - out) >= k*10000
                lhs = (reserve_in * 10_000 + credited) * (
                    reserve_out - quote.amount_out
                )
                self.assertGreaterEqual(lhs, reserve_in * reserve_out * 10_000)
                lhs_plus = (reserve_in * 10_000 + credited) * (
                    reserve_out - quote.amount_out - 1
                )
                self.assertLess(lhs_plus, reserve_in * reserve_out * 10_000)


class HostileAmounts(unittest.TestCase):
    def test_parse_amount_accepts(self):
        self.assertEqual(parse_amount(0), 0)
        self.assertEqual(parse_amount("0"), 0)
        self.assertEqual(parse_amount(str(UINT256_MAX)), UINT256_MAX)
        self.assertEqual(parse_amount(10**30), 10**30)

    def test_parse_amount_rejects(self):
        bad = [
            True, False, 1.0, 1e18, float("nan"), None, [], {}, b"10",
            -1, UINT256_MAX + 1, "", " ", " 10", "10 ", "+10", "-10",
            "01", "00", "1_000", "0x10", "1e3", "1.0", "١٢٣", "１２",
            "9" * 79, "\t10", "10\n",
        ]
        for value in bad:
            with self.assertRaises(InvalidAmount, msg=repr(value)):
                parse_amount(value)

    def test_zero_and_dust(self):
        pool = Pool("A", "B", 10**18, 10**18, 30)
        with self.assertRaises(InvalidAmount):
            quote_exact_in(pool, "A", 0)
        with self.assertRaises(DustTrade):
            quote_exact_in(pool, "A", 1)
        with self.assertRaises(InvalidAmount):
            quote_exact_out(pool, "A", 0)

    def test_drain_attempts(self):
        pool = Pool("A", "B", 1000, 1000, 30)
        with self.assertRaises(InsufficientLiquidity):
            quote_exact_out(pool, "A", 1000)
        with self.assertRaises(InsufficientLiquidity):
            quote_exact_out(pool, "A", 1001)
        # Buying all but one wei works, at a brutal price.
        quote = quote_exact_out(pool, "A", 999)
        self.assertGreater(quote.amount_in, 900_000)

    def test_huge_input_stays_exact(self):
        pool = Pool("A", "B", UINT256_MAX // 2, UINT256_MAX // 3, 30)
        quote = quote_exact_in(pool, "A", UINT256_MAX // 4)
        self.assertLess(quote.amount_out, pool.reserve_b)
        self.assertGreater(quote.amount_out, 0)


class HostilePools(unittest.TestCase):
    def test_pool_validation(self):
        bad_pools = [
            ("A", "A", 100, 100, 30),          # same token
            ("", "B", 100, 100, 30),           # empty token
            (" A", "B", 100, 100, 30),         # padded token
            ("A\x00", "B", 100, 100, 30),      # control character
            ("A" * 65, "B", 100, 100, 30),     # token too long
            (1, "B", 100, 100, 30),            # token not a string
            ("A", "B", 0, 100, 30),            # zero reserve
            ("A", "B", 100, -5, 30),           # negative reserve
            ("A", "B", 100.0, 100, 30),        # float reserve
            ("A", "B", True, 100, 30),         # bool reserve
            ("A", "B", 100, 100, -1),          # negative fee
            ("A", "B", 100, 100, 10_000),      # 100% fee
            ("A", "B", 100, 100, 30.0),        # float fee
            ("A", "B", 100, 100, True),        # bool fee
        ]
        for args in bad_pools:
            with self.assertRaises((InvalidPool, InvalidAmount), msg=repr(args)):
                Pool(*args)

    def test_unknown_token(self):
        pool = Pool("A", "B", 100, 100)
        with self.assertRaises(InvalidPool):
            quote_exact_in(pool, "C", 10)
        with self.assertRaises(InvalidPool):
            quote_exact_in(pool, None, 10)


class Routing(unittest.TestCase):
    def setUp(self):
        self.pools = [
            Pool("WETH", "USDC", 1000, 2_900_000, 30),
            Pool("WETH", "DAI", 1000, 3_010_000, 30),
            Pool("DAI", "USDC", 5_000_000, 5_000_000, 5),
        ]

    def test_two_hop_can_win(self):
        route = find_best_route(self.pools, "WETH", "USDC", 10)
        self.assertEqual(route.path, ("WETH", "DAI", "USDC"))
        self.assertEqual(route.amount_out, 29_522)
        self.assertEqual(len(route.hops), 2)

    def test_max_hops_one_forces_direct(self):
        route = find_best_route(self.pools, "WETH", "USDC", 10, max_hops=1)
        self.assertEqual(route.path, ("WETH", "USDC"))

    def test_no_route(self):
        with self.assertRaises(NoRoute):
            find_best_route(self.pools, "WETH", "DOGE", 10)
        with self.assertRaises(NoRoute):
            find_best_route([], "WETH", "USDC", 10)

    def test_cycles_do_not_loop(self):
        pools = self.pools + [Pool("USDC", "WETH", 10**7, 3000, 0)]
        route = find_best_route(pools, "WETH", "USDC", 10, max_hops=4)
        self.assertEqual(len(set(route.path)), len(route.path))

    def test_route_validation(self):
        with self.assertRaises(InvalidPool):
            find_best_route(self.pools, "WETH", "WETH", 10)
        with self.assertRaises(InvalidAmount):
            find_best_route(self.pools, "WETH", "USDC", 10, max_hops=0)
        with self.assertRaises(InvalidAmount):
            find_best_route(self.pools, "WETH", "USDC", 10, max_hops=99)
        with self.assertRaises(InvalidPool):
            find_best_route([Pool("A", "B", 1, 1)] * 65, "A", "B", 1)
        with self.assertRaises(InvalidPool):
            find_best_route(["not a pool"], "A", "B", 1)


class Liquidity(unittest.TestCase):
    def test_first_mint_locks_minimum(self):
        pool = Pool("A", "B", 10_000, 40_000)
        # sqrt(10000*40000) = 20000, minus 1000 locked.
        self.assertEqual(mint_liquidity(pool, 0, 10_000, 40_000), 19_000)

    def test_first_mint_too_small(self):
        pool = Pool("A", "B", 100, 100)
        with self.assertRaises(DustTrade):
            mint_liquidity(pool, 0, 100, 100)

    def test_proportional_mint_takes_minimum(self):
        pool = Pool("A", "B", 10_000, 40_000)
        # Balanced: 10% more of each mints 10% of supply.
        self.assertEqual(mint_liquidity(pool, 20_000, 1_000, 4_000), 2_000)
        # Unbalanced: the smaller side decides.
        self.assertEqual(mint_liquidity(pool, 20_000, 1_000, 400), 200)

    def test_burn_round_trip_never_profits(self):
        pool = Pool("A", "B", 10_000, 40_000)
        minted = mint_liquidity(pool, 0, 10_000, 40_000)
        amount_a, amount_b = burn_liquidity(pool, minted + 1_000, minted)
        self.assertLess(amount_a, 10_000)
        self.assertLess(amount_b, 40_000)

    def test_burn_validation(self):
        pool = Pool("A", "B", 10_000, 40_000)
        with self.assertRaises(InvalidAmount):
            burn_liquidity(pool, 20_000, 20_001)
        with self.assertRaises(InvalidAmount):
            burn_liquidity(pool, 0, 1)
        with self.assertRaises(DustTrade):
            burn_liquidity(Pool("A", "B", 10**9, 10**9), 10**12, 1)


if __name__ == "__main__":
    unittest.main()

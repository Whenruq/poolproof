"""CLI tests: the envelope is hostile until proven otherwise."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from poolproof.cli import main, parse_request, run
from poolproof.core import PoolProofError

POOL = {
    "token_a": "WETH",
    "token_b": "USDC",
    "reserve_a": "1000000000000000000000",
    "reserve_b": "3000000000000",
    "fee_bps": 30,
}


def call(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


class CliHappyPath(unittest.TestCase):
    def test_quote(self):
        request = {"pool": POOL, "token_in": "WETH",
                   "amount_in": "1000000000000000000", "slippage_bps": 50}
        code, out, _ = call(["quote", json.dumps(request)])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["amount_out"], "2988020943")
        self.assertEqual(payload["min_amount_out"], "2973080838")

    def test_exact_out(self):
        request = {"pool": POOL, "token_in": "WETH", "amount_out": "2988020943"}
        payload = run("exact-out", request)
        self.assertLessEqual(int(payload["amount_in"]), 10**18)

    def test_route_and_lp(self):
        route = run("route", {
            "pools": [POOL], "token_in": "WETH", "token_out": "USDC",
            "amount_in": "1000000000000000000",
        })
        self.assertEqual(route["path"], ["WETH", "USDC"])
        minted = run("lp-mint", {
            "pool": POOL, "total_supply": "0",
            "amount_a": "1000000000000000000000", "amount_b": "3000000000000",
        })
        self.assertGreater(int(minted["liquidity_minted"]), 0)
        burned = run("lp-burn", {
            "pool": POOL, "total_supply": "2000000000000000000",
            "shares": "1000000000000000000",
        })
        self.assertEqual(burned["amount_a"], "500000000000000000000")


class CliHostileInput(unittest.TestCase):
    def assert_cli_error(self, args):
        code, _, err = call(args)
        self.assertEqual(code, 2, args)
        self.assertIn("error", json.loads(err))

    def test_malformed_json(self):
        self.assert_cli_error(["quote", "{not json"])
        self.assert_cli_error(["quote", ""])
        self.assert_cli_error(["quote", "[1, 2, 3]"])
        self.assert_cli_error(["quote", '"just a string"'])
        self.assert_cli_error(["quote", "null"])

    def test_duplicate_keys_rejected(self):
        raw = '{"pool": {}, "pool": {}}'
        with self.assertRaises(PoolProofError):
            parse_request(raw)

    def test_non_finite_numbers_rejected(self):
        for raw in ('{"amount_in": NaN}', '{"amount_in": Infinity}',
                    '{"amount_in": -Infinity}'):
            with self.assertRaises(PoolProofError, msg=raw):
                parse_request(raw)

    def test_float_amount_rejected(self):
        request = {"pool": POOL, "token_in": "WETH", "amount_in": 1e18}
        self.assert_cli_error(["quote", json.dumps(request)])

    def test_unknown_and_missing_fields(self):
        self.assert_cli_error(["quote", json.dumps({"pool": POOL})])
        request = {"pool": POOL, "token_in": "WETH", "amount_in": "10",
                   "surprise": True}
        self.assert_cli_error(["quote", json.dumps(request)])
        bad_pool = dict(POOL, admin=True)
        request = {"pool": bad_pool, "token_in": "WETH", "amount_in": "10"}
        self.assert_cli_error(["quote", json.dumps(request)])

    def test_unknown_command_and_extra_args(self):
        self.assert_cli_error(["swap", "{}"])
        self.assert_cli_error(["quote", "{}", "{}"])
        code, _, _ = call([])
        self.assertEqual(code, 2)

    def test_deeply_nested_json(self):
        raw = '{"a": ' * 500 + "1" + "}" * 500
        code, _, err = call(["quote", raw])
        self.assertEqual(code, 2)
        self.assertIn("error", json.loads(err))

    def test_oversized_input(self):
        raw = '{"pool": "' + "x" * 1_100_000 + '"}'
        with self.assertRaises(PoolProofError):
            parse_request(raw)


if __name__ == "__main__":
    unittest.main()

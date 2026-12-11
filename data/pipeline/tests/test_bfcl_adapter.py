import ast
import unittest

from data_pipeline.adapters.bfcl import archived_turns, literal_call, state_value
from data_pipeline.io import digest


class BFCLParsingTest(unittest.TestCase):
    def test_native_archive_turn_shape(self):
        raw = {"messages": [{"role": "user", "content": "Find Nvidia"},
                            {"role": "assistant", "content": ["[get_stock_info(symbol='NVDA')]", "Found it."]}]}
        self.assertEqual(archived_turns(raw), [{"calls": [
            {"name": "get_stock_info", "arguments": {"symbol": "NVDA"}, "requestor": "assistant"}
        ], "text": ["Found it."]}])

    def test_only_literal_arguments(self):
        for bad in ("get_stock_info(symbol=some_other_call())", "get_stock_info(symbol=symbol)", "x.get_stock_info()"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                literal_call(ast.parse(bad, mode="eval").body)

    def test_native_snapshot_preserves_mixed_key_types(self):
        mixed = {12446: "Open", "12446": "Cancelled", "symbols": {"NVDA", "AAPL"}}
        self.assertEqual(digest(state_value(mixed)), digest(state_value(dict(reversed(list(mixed.items()))))))
        self.assertNotEqual(digest(state_value(mixed)), digest(state_value({"12446": "Cancelled"})))

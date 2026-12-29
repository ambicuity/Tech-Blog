"""Tests for bounds.py, plus the measured mcp 2.4.1 SDK bounds.

The SDK tests skip when mcp is not installed; the bounds tests are
stdlib only. Run: python -m unittest test_bounds -v
"""

import json
import unittest

from bounds import (
    check_arguments,
    check_body,
    check_elicitation,
    check_result_size,
    json_depth,
    safe_log_value,
)

try:
    import pydantic_core
    from mcp_types import ElicitResult

    HAVE_SDK = True
except ImportError:
    HAVE_SDK = False


class JsonDepthTests(unittest.TestCase):
    def test_flat_object(self):
        self.assertEqual(json_depth(b'{"a": 1}'), 1)

    def test_nested_arrays(self):
        self.assertEqual(json_depth(b"[[[1]]]"), 3)

    def test_brackets_inside_strings_do_not_count(self):
        self.assertEqual(json_depth(b'{"a": "[[[[{"}'), 1)

    def test_escaped_quote_keeps_string_open(self):
        self.assertEqual(json_depth(rb'{"a": "x\"[[["}'), 1)

    def test_escaped_backslash_before_quote(self):
        self.assertEqual(json_depth(rb'{"a": "x\\", "b": [1]}'), 2)

    def test_empty_body(self):
        self.assertEqual(json_depth(b""), 0)


class BodyTests(unittest.TestCase):
    def test_clean_body_passes(self):
        self.assertEqual(check_body(b'{"query": "x"}'), [])

    def test_oversized_body_rejected_before_depth_scan(self):
        findings = check_body(b"[" * 2_000_000)
        self.assertEqual([f.bound for f in findings], ["body_bytes"])

    def test_deep_body_rejected(self):
        findings = check_body(b"[" * 100 + b"1" + b"]" * 100)
        self.assertEqual([f.bound for f in findings], ["json_depth"])

    def test_depth_at_limit_passes(self):
        body = b"[" * 32 + b"1" + b"]" * 32
        self.assertEqual(check_body(body), [])


class ArgumentTests(unittest.TestCase):
    def test_clean_arguments_pass(self):
        self.assertEqual(check_arguments({"query": "x", "limit": 10}), [])

    def test_non_object_arguments_rejected(self):
        findings = check_arguments(["not", "an", "object"])  # type: ignore[arg-type]
        self.assertEqual(findings[0].bound, "argument_type")

    def test_too_many_keys(self):
        findings = check_arguments({f"k{i}": i for i in range(65)})
        self.assertIn("argument_keys", [f.bound for f in findings])

    def test_long_string(self):
        findings = check_arguments({"query": "x" * 32_769})
        self.assertEqual([f.bound for f in findings], ["argument_string"])

    def test_long_list(self):
        findings = check_arguments({"ids": list(range(257))})
        self.assertIn("argument_list", [f.bound for f in findings])

    def test_deep_nesting(self):
        value: dict = {}
        cursor = value
        for _ in range(40):
            cursor["next"] = {}
            cursor = cursor["next"]
        findings = check_arguments(value)
        self.assertIn("argument_depth", [f.bound for f in findings])

    def test_nested_string_checked(self):
        findings = check_arguments({"filters": {"note": "x" * 40_000}})
        self.assertEqual([f.bound for f in findings], ["argument_string"])


class ElicitationTests(unittest.TestCase):
    def test_none_content_passes(self):
        self.assertEqual(check_elicitation(None), [])

    def test_at_sdk_cap_passes(self):
        self.assertEqual(check_elicitation({"tags": ["a"] * 1000}), [])

    def test_over_sdk_cap_rejected(self):
        findings = check_elicitation({"tags": ["a"] * 1001})
        self.assertEqual([f.bound for f in findings], ["elicit_list"])

    def test_tighter_form_cap(self):
        findings = check_elicitation({"tags": ["a"] * 13}, max_list=12)
        self.assertEqual([f.bound for f in findings], ["elicit_list"])


class ResultAndLogTests(unittest.TestCase):
    def test_small_result_passes(self):
        self.assertEqual(check_result_size({"rows": [1, 2, 3]}), [])

    def test_big_result_rejected(self):
        findings = check_result_size({"rows": ["x" * 1000] * 1000})
        self.assertEqual([f.bound for f in findings], ["result_bytes"])

    def test_unserializable_result_rejected(self):
        findings = check_result_size({"rows": {1, 2, 3}})
        self.assertEqual([f.bound for f in findings], ["result_serializable"])

    def test_log_redacts_before_truncating(self):
        rendered = safe_log_value({"api_key": "sk-live-example", "q": "x" * 9000})
        self.assertNotIn("sk-live-example", rendered)
        self.assertIn("[redacted]", rendered)
        self.assertIn("truncated", rendered)

    def test_deep_log_value_does_not_raise(self):
        value: dict = {}
        cursor = value
        for _ in range(2000):
            cursor["next"] = {}
            cursor = cursor["next"]
        self.assertIn("too deep", safe_log_value(value))

    def test_log_short_value_unchanged_shape(self):
        self.assertEqual(json.loads(safe_log_value({"q": "x"})), {"q": "x"})


@unittest.skipUnless(HAVE_SDK, "mcp 2.4.1 not installed")
class SdkBoundsTests(unittest.TestCase):
    """The SDK behaviour this article is written against, measured."""

    def test_pydantic_core_accepts_depth_200(self):
        pydantic_core.from_json(b"[" * 200 + b"1" + b"]" * 200)

    def test_pydantic_core_rejects_depth_201(self):
        with self.assertRaises(ValueError):
            pydantic_core.from_json(b"[" * 201 + b"1" + b"]" * 201)

    def test_stdlib_json_accepts_far_deeper(self):
        json.loads(b"[" * 1000 + b"1" + b"]" * 1000)

    def test_elicit_result_accepts_1000(self):
        result = ElicitResult(action="accept", content={"tags": ["a"] * 1000})
        self.assertEqual(len(result.content["tags"]), 1000)

    def test_elicit_result_rejects_1001(self):
        with self.assertRaises(Exception):
            ElicitResult(action="accept", content={"tags": ["a"] * 1001})


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import unittest

from app.core.saved_queries import (
    MAX_SAVED_QUERIES,
    decode,
    encode,
    remove,
    upsert,
)


class SavedQueryCodecTest(unittest.TestCase):
    def test_encode_decode_roundtrip(self) -> None:
        pairs = [("崩溃", "crash -tag:Test"), ("网络", "/timeout \\d+ms/")]
        self.assertEqual(decode(encode(pairs)), pairs)

    def test_decode_skips_bad_entries(self) -> None:
        items = ["名字\t查询", "没有分隔符", "\t只有查询", "只有名字\t", "  \t  ", "b\ta\tb"]
        self.assertEqual(decode(items), [("名字", "查询"), ("b", "a\tb")])

    def test_decode_accepts_single_string_and_none(self) -> None:
        self.assertEqual(decode(None), [])
        self.assertEqual(decode([]), [])
        self.assertEqual(decode("x\ty"), [("x", "y")])

    def test_upsert_moves_to_front_and_replaces_case_insensitively(self) -> None:
        pairs = [("A", "a"), ("B", "b")]
        self.assertEqual(upsert(pairs, "b", "b2"), [("b", "b2"), ("A", "a")])
        self.assertEqual(upsert(pairs, "C", "c"), [("C", "c"), ("A", "a"), ("B", "b")])

    def test_upsert_ignores_empty(self) -> None:
        pairs = [("A", "a")]
        self.assertEqual(upsert(pairs, " ", "x"), pairs)
        self.assertEqual(upsert(pairs, "x", " "), pairs)

    def test_upsert_caps_size(self) -> None:
        pairs = [(f"n{i}", f"q{i}") for i in range(MAX_SAVED_QUERIES)]
        result = upsert(pairs, "new", "query")
        self.assertEqual(len(result), MAX_SAVED_QUERIES)
        self.assertEqual(result[0], ("new", "query"))
        self.assertNotIn((f"n{MAX_SAVED_QUERIES - 1}", f"q{MAX_SAVED_QUERIES - 1}"), result)

    def test_remove(self) -> None:
        pairs = [("A", "a"), ("B", "b")]
        self.assertEqual(remove(pairs, "b"), [("A", "a")])
        self.assertEqual(remove(pairs, "missing"), pairs)


if __name__ == "__main__":
    unittest.main()

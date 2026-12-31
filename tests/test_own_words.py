"""The person's own words in notices: pa.own_words, pa.quote_words and the notices that carry them (pa.card_ask_notice,
pa.panel_notice, pa_phone.push_notice), checked on tests/samples/own-words.json, the vectors the panel's harnesses
(tests/store/run.mjs, tests/panel/run.mjs) check store.js against, so the two sides give the same strings.

Run from tests/: python3 -m unittest -v test_own_words
"""
import json
import os
import unittest

import test_pa_worker as w
from test_pa_card_numbers import pa_phone
from test_pa_worker import pa

setUpModule = w.setUpModule
tearDownModule = w.tearDownModule

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "samples", "own-words.json"), encoding="utf-8") as fh:
    VECTORS = json.load(fh)["vectors"]
ASK = "card c1: the person asks a question about it (not an answer), in their own words: "
OTHER = "card c1 answered Other, in the person's own words: "
CONTROLS = {chr(c) for c in list(range(0x00, 0x0A)) + list(range(0x0B, 0x20)) + list(range(0x7F, 0xA0))} | {"\u2028", "\u2029"}


def words_of(notice, prefix):
    """The words a notice carries, decoded as the Project Agent decodes them: the JSON string after the prefix."""
    assert notice.startswith(prefix), notice
    return json.loads(notice[len(prefix):])


class Vectors(unittest.TestCase):
    def test_the_vectors_are_there(self):
        names = {v["name"] for v in VECTORS}
        for name in ("h1-many-lines", "h2-long-word", "h3-quotes-backslashes", "h4-empty-lines", "h5-pasted-block",
                     "h6-notice-inside", "h7-quote-last", "h8-option-like", "cut-with-breaks", "cut-code-points"):
            self.assertIn(name, names)

    def test_own_words(self):
        for v in VECTORS:
            with self.subTest(v["name"]):
                self.assertEqual(pa.own_words(v["typed"]), v["words"])
                self.assertEqual(pa.own_words(v["words"]), v["words"], "applied twice gives the same words")
                self.assertFalse(CONTROLS & set(v["words"]), "no control character is left")

    def test_card_ask_notice(self):
        for v in VECTORS:
            if v["ask"] is None:
                continue
            with self.subTest(v["name"]):
                notice = pa.card_ask_notice("c1", pa.own_words(v["typed"]))
                self.assertEqual(notice, v["ask"])
                self.assertNotIn("\n", notice)
                self.assertEqual(words_of(notice, ASK), v["words"])
                self.assertTrue(notice.endswith('"'))

    def test_panel_notice_other(self):
        for v in VECTORS:
            if v["other"] is None:
                continue
            with self.subTest(v["name"]):
                notice = pa.panel_notice("c1", {"answer": "Other", "other": True, "note": v["typed"]})
                self.assertEqual(notice, v["other"])
                self.assertNotIn("\n", notice)

    def test_push_notice_other_has_the_same_words(self):
        card = {"id": "d-p", "kind": "push", "push": {}}
        for v in VECTORS:
            if v["other"] is None:
                continue
            with self.subTest(v["name"]):
                notice, unknown = pa_phone.push_notice("c1", card, "Other", v["typed"], 0,
                                                       {"ok": True, "answer": "Other", "result": None}, "")
                self.assertFalse(unknown)
                self.assertEqual(notice, v["other"].replace("answered Other,", "answered Other (nothing was pushed),", 1))

    def test_h3_a_typed_backslash_n_is_not_a_break(self):
        typed = 'say "yes" \\n is not a break \\\\ "'
        notice = pa.card_ask_notice("c1", pa.own_words(typed))
        self.assertTrue(notice.endswith('in their own words: "say \\"yes\\" \\\\n is not a break \\\\\\\\ \\""'), notice)
        self.assertEqual(words_of(notice, ASK), typed)
        self.assertNotIn("\n", words_of(notice, ASK))

    def test_h7_the_only_unescaped_quote_after_the_opening_one_is_last(self):
        notice = pa.card_ask_notice("c1", 'a "b" c"')
        body = notice[len(ASK) + 1:]
        unescaped = [i for i, ch in enumerate(body) if ch == '"' and (i == 0 or body[i - 1] != "\\")]
        self.assertEqual(unescaped, [len(body) - 1])
        self.assertTrue(notice.endswith('\\""'))

    def test_h4_nothing_typed(self):
        self.assertEqual(pa.own_words("\n\n   \n\t\r\n"), "")
        self.assertEqual(pa.own_words(None), "")


if __name__ == "__main__":
    unittest.main()

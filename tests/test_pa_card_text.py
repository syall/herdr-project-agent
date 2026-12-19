"""Card text: the shared line convention (pa.card_blocks) and the readability check (pa-doctor --card).

Run: python3 -m unittest -v tests/test_pa_card_text.py
tests/samples/card-text-cases.json holds the convention's cases; the store harness checks cardtext.js against the same
file. The doctor tests use test_pa_worker's temp homes and stub hc: no real space is read.
"""
import contextlib
import io
import json
import os
import unittest

import test_pa_worker as w
from test_pa_worker import Base, dump, pa

setUpModule = w.setUpModule
tearDownModule = w.tearDownModule

CASES = os.path.join(w.HERE, "samples", "card-text-cases.json")

D099_BEFORE = {
    "question": "t-025 access check: a rule placed outside the page parts the parser reads counts as absent (a false 'has'; "
                "no real page has it). One more fix round before its publish card?",
    "context": "Round 3 (t6k2 F1, J3): the parser in check.py:214 reads only the first two parts, so a rule placed after them "
               "counts as absent; t6k1 found it at c055a50 and the fix is one line in the same function plus a test that "
               "pins it, and the brake says one more round is allowed before the publish card; F2 is a Recorded limit "
               "(the report wording) and nothing is a Must fix beyond F1, so the choice is whether to run that round now "
               "or publish with F1 written down as a limit on the card and the rest left for later work.",
    "options": [{"label": "Fix first", "detail": "Rebase on main, one fix round for F1, then a recheck by t6k3."},
                {"label": "Keep as a limit", "detail": "Record F1 as RL1 and open the publish card at c055a50."}],
}
D099_AFTER = {
    "question": "The access checker has one small known gap. Fix it before you publish, or publish with it written down?",
    "context": "The access check (task t-025) is ready to publish except for one gap the last review found.\n\n"
               "- The change: CR-1001 (https://reviews.example.com/CR-1001)\n"
               "- The gap: when a page puts its access rule outside the parts the checker reads, the checker says the page has no rule.\n"
               "- No real page does this today, so nobody is affected now.\n"
               "- The fix is small: one more change and one more check, about an hour.\n\n"
               "I recommend fixing it first: it is cheap, and the publish card then has no known gaps.\n\n"
               "Details: REVIEW.md",
    "options": [{"label": "Fix it first", "detail": "The gap is fixed and checked; then you get the publish card with no known gaps."},
                {"label": "Publish with the gap noted", "detail": "You get the publish card now; the gap is listed on it as a known limit."}],
}
CHAT_BEFORE = "t-216 r3: t6k2 Verdict must fix (1), F1 env -u/timeout/sudo prefixes bypass the guard; opened d-339 (A/B/C), rec A."
CHAT_AFTER = ("The pa-phone guard task (t-216) needs a decision from you. Its last review found three ways of starting a command "
              "that still get past the worker guard. I opened a card with the choices; I recommend fixing them, a one-line change.")
DONE_AFTER = ("Finished: faster check rounds (t-211). Merged, pushed to main and installed. Accepted known limits: the guard "
              "does not see osascript; a leftover listed in two spaces has no title.")
# d-341 and d-342 as the person answered them, with the workspace and app names made generic.
D341 = {
    "question": "In the company Slack workspace, how should you talk to each project's agent?",
    "context": "Background:\n- Today, in the sandbox workspace, each project has its own private channel, like #herdr-myproject.\n"
               "- The company rates each Slack permission an app asks for. Reading private channels is rated High, which needs a "
               "security review and a privacy review before the app is approved.\n- Lower ratings are approved automatically.\n\n"
               "What each choice means day to day:\n- @-mention: same private channels as now, but you start every message with "
               "@herdr-me, thread replies too, or the agent never sees it.\n- Direct message only: one chat with the app for every "
               "project; you start each message with the project's name, like \"myproject: ...\".\n- Private channels, full: exactly like "
               "today, after the two reviews (weeks, and the outcome is not certain).\n- Public channels: no @-mention needed, but "
               "everyone in the company can find the channel and read your agents' replies and cards.\n\n"
               "Full design: spec.md, the Open questions section.",
    "options": [{"label": "Private channels, @-mention each message", "detail": "Rated Low, approved automatically. Same channels as today; every message needs @herdr-me."},
                {"label": "Direct message only", "detail": "Approved automatically. One chat for all projects; start each message with the project's name."},
                {"label": "Private channels, after the reviews", "detail": "Works exactly like today. You go through a security review and a privacy review first."},
                {"label": "Public channels", "detail": "Rated Medium. No @-mention needed, but anyone in the company can read the channels."}],
}
D342 = {
    "question": "Which Slack workspace should the app live in?",
    "context": "- The app goes in one workspace; that is where you will see its chats and channels.\n- Pick the one you use every "
               "day for work.\n\nFull design: spec.md, the Open questions section.",
    "options": [{"label": "Company workspace", "detail": "The company workspace."}, {"label": "Cloud workspace", "detail": "The cloud workspace."}],
}

MUST_WARN = ["F1", "J3", "Q2", "R10", "RL1", "MF-1", "N2", "t6k1", "t2cr", "r3", "round 3", "Round 3", "c055a50", "spec.md:12",
             "pa_hooks.py:3214", "Recorded limits", "must fix", "Must fix", "the brake", "CR-123456", "PR #42"]
MUST_NOT_WARN = ["t-216", "d-339", "#herdr-myproject", "@herdr-me", "UTF-8", "x86", "spec.md", "2026-12-18T00:44:56Z", "14:05Z",
                 "3 files", "R&D", "deadbeef", "4178649", "CR-123456 (https://reviews.example.com/CR-123456)",
                 "PR #42: https://github.com/o/r/pull/42"]


def card(context, question="What should happen?", details=("It happens.",)):
    return {"question": question, "context": context, "options": [{"label": "L{}".format(i), "detail": d} for i, d in enumerate(details)]}


class Blocks(unittest.TestCase):
    def test_shared_cases(self):
        with open(CASES) as f:
            doc = json.load(f)
        self.assertEqual(doc["version"], 1)
        self.assertGreater(len(doc["cases"]), 30)
        for c in doc["cases"]:
            with self.subTest(c["name"]):
                self.assertEqual(pa.card_blocks(c["text"]), c["blocks"])

    def test_not_text(self):
        self.assertEqual(pa.card_blocks(None), [])
        self.assertEqual(pa.card_blocks(12), [])


class Hints(unittest.TestCase):
    def test_must_warn(self):
        for word in MUST_WARN:
            with self.subTest(word):
                self.assertNotEqual(pa.card_hints(card("The change is ready ({}).".format(word))), [])

    def test_must_not_warn(self):
        for word in MUST_NOT_WARN:
            with self.subTest(word):
                self.assertEqual(pa.card_hints(card("The change is ready ({}).".format(word))), [])

    def test_known_miss(self):
        self.assertEqual(pa.card_hints(card("At 4178649 the change was ready.")), [])

    def test_names_what_it_found(self):
        hints = pa.card_hints(D099_BEFORE)
        text = "\n".join(hints)
        self.assertIn("bare ids: ", text)
        for word in ("F1", "J3", "t6k1", "t6k2", "Round 3", "c055a50", "check.py:214"):
            self.assertIn(word, text)
        self.assertIn("core terms: ", text)
        for word in ("the brake", "Recorded limit", "Must fix"):
            self.assertIn(word, text)
        self.assertTrue(any(h.startswith("long line") for h in hints), hints)

    def test_at_most_eight_of_each(self):
        hints = pa.card_hints(card(" ".join("F{}".format(i) for i in range(20))))
        self.assertEqual(hints, ["bare ids: " + ", ".join("F{}".format(i) for i in range(8))])

    def test_chat_before_as_context(self):
        self.assertNotEqual(pa.card_hints(card(CHAT_BEFORE)), [])

    def test_good_texts(self):
        for name, c in (("d-099 after", D099_AFTER), ("chat after", card(CHAT_AFTER)), ("finished after", card(DONE_AFTER)),
                        ("d-341", D341), ("d-342", D342)):
            with self.subTest(name):
                self.assertEqual(pa.card_hints(c), [])

    def test_shape(self):
        self.assertEqual(pa.card_hints(card("\n".join("line {}".format(i) for i in range(12)))), [])
        hints = pa.card_hints(card("\n".join("line {}".format(i) for i in range(13))))
        self.assertEqual(hints, ["context has 13 lines: keep it to about 10"])
        self.assertEqual(pa.card_hints(card("x" * 300)), [])
        self.assertEqual(pa.card_hints(card("ok", question="q" * 301)), ["long line (301 characters) in the question"])
        self.assertEqual(pa.card_hints(card("ok", details=("d" * 301,))), ['long line (301 characters) in option "L0"'])

    def test_reads_only_the_shown_fields(self):
        c = card("Fine.")
        c.update(evidence=["F1 c055a50"], note="F1 must fix", task="t6k1", recommendation="L0")
        self.assertEqual(pa.card_hints(c), [])

    def test_link_on_the_same_line_only(self):
        hints = pa.card_hints(card("The change: CR-123456\nLink: https://reviews.example.com/CR-123456"))
        self.assertEqual(hints, ["change requests with no link next to them: CR-123456"])

    def test_a_link_is_not_an_id(self):
        for url in ("https://example.com:3000/dashboard", "http://localhost:8080/x", "https://h.example/r3/F1/c055a50b/a.py:12"):
            with self.subTest(url):
                self.assertEqual(pa.card_hints(card("The dashboard: {}.".format(url))), [])
        self.assertEqual(pa.card_hints(card("See https://h.example/x and pa.py:12.")), ["bare ids: pa.py:12"])

    def test_odd_cards(self):
        self.assertEqual(pa.card_hints({}), [])
        self.assertEqual(pa.card_hints({"question": 3, "context": ["F1"], "options": [None, {"detail": 5}]}), [])


class WritingExamples(unittest.TestCase):
    """The core's writing reference shows the same good texts these tests say read plainly."""

    def test_after_texts_are_in_the_reference(self):
        with open(os.path.join(w.HERE, "..", "runtime", "core", "reference", "writing.md")) as f:
            text = f.read()
        for words in [CHAT_AFTER, DONE_AFTER, "question: " + D099_AFTER["question"]] + D099_AFTER["context"].split("\n") + \
                ["- {}: {}".format(o["label"], o["detail"]) for o in D099_AFTER["options"]]:
            self.assertIn(words, text)


class DoctorCard(Base):
    def run_pa(self, *argv):
        out, err, code = io.StringIO(), io.StringIO(), 0
        import sys
        saved = sys.argv
        sys.argv = ["pa-doctor"] + list(argv)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    pa.main()
                except pa.Problem as e:
                    print("pa-doctor: {}".format(e), file=sys.stderr)
                    code = 2
                except SystemExit as e:
                    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 2)
        finally:
            sys.argv = saved
        return code, out.getvalue(), err.getvalue()

    def put(self, cid, body, where="decisions", status="open", **extra):
        c = dict(body, id=cid, status=status, created="2026-12-18T00:00:00Z", **extra)
        dump(c, os.path.join(self.dir, where, cid + ".json"))

    def test_hints_for_a_card(self):
        self.put("d-1", D099_BEFORE)
        code, out, _err = self.run_pa("--space", "sp1", "--card", "d-1")
        self.assertEqual(code, 0)
        self.assertIn("bare ids: ", out)
        self.assertNotIn("reads plainly", out)

    def test_reads_plainly(self):
        self.put("d-2", D099_AFTER)
        code, out, _err = self.run_pa("--space", "sp1", "--card", "d-2")
        self.assertEqual((code, out.strip()), (0, "d-2 (c1): reads plainly"))

    def test_archived_card(self):
        self.put("d-3", D099_BEFORE, where=pa.ARCHIVE, status="answered", answer="Fix first")
        code, out, _err = self.run_pa("--space", "sp1", "--card", "d-3")
        self.assertEqual(code, 0)
        self.assertIn("bare ids: ", out)

    def test_missing_card(self):
        code, out, err = self.run_pa("--space", "sp1", "--card", "d-404")
        self.assertEqual(code, 1)
        self.assertIn("no card d-404", out + err)

    def test_hostile_ids(self):
        outside = os.path.join(self.dir, "x.json")
        dump(D099_BEFORE, outside)
        for cid in ("../x", "/etc/passwd", "-x", "", "d-1/../../x", "d-1\n"):
            with self.subTest(cid):
                code, out, err = self.run_pa("--space", "sp1", "--card=" + cid)
                self.assertEqual(code, 2, (out, err))
                self.assertNotIn("bare ids", out)

    def test_plain_doctor_notes_open_hand_written_cards(self):
        self.put("d-5", D099_BEFORE)
        self.put("d-6", D099_AFTER)
        self.put("d-7", D099_BEFORE, status="answered", answer="Fix first")
        self.put("d-8", D099_BEFORE, kind="queue")
        self.put("d-9", D099_BEFORE, worktree={"path": "/x"})
        _code, out, _err = self.run_pa("--space", "sp1")
        self.assertIn("d-5 does not read plainly", out)
        for cid in ("d-6", "d-7", "d-8", "d-9"):
            self.assertNotIn(cid + " does not read plainly", out)


if __name__ == "__main__":
    unittest.main()

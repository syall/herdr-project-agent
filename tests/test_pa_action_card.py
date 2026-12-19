"""Action cards: a decision card with the options Done and Won't do (Other… as always) and an optional copy text, for
a step the person must take themselves. Its shape, pa-doctor --card, Slack's rendering (the copy text in a code
block, and alone in the card's thread), pa-phone's card screen and the core prompts that say when to open one.

Run: python3 -m unittest -v tests/test_pa_action_card.py
The Slack fakes are tests/test_pa_slack_live.py's.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_slack_live as T  # noqa: E402

sl, pa, pa_phone = T.sl, T.pa, T.pa_phone
SPACE, DM, CH = T.SPACE, T.DM, T.CH
COPY = "pa-install-all --profile work && echo 'done <ok>'"
BAR = ("an action card only when the person must act or decide; everything else (updates, finished tasks, FYIs) stays "
       "a plain message.")


def action(cid="d-act", copy=COPY, **kw):
    c = T.card(cid, question="Install the new tools on this machine?",
               options=[{"label": "Done", "detail": "you ran it; I check the install"},
                        {"label": "Won't do", "detail": "I leave the tools as they are"}], **kw)
    if copy is not None:
        c["copy"] = copy
    return c


def tearDownModule():
    T.tearDownModule()


class Shape(unittest.TestCase):
    def test_pa_doctor_reads_an_action_card_plainly(self):
        c = action(copy="pa-install-all t-123 abc1234f https://x.example/a CR-12 " + "x" * 400)
        self.assertEqual(pa.card_hints(c), [])  # the copy text is a command, not prose: never hinted
        self.assertTrue(pa.hand_written(c))  # the same answer path as any card the Project Agent writes

    def test_the_writing_reference_gives_the_shape_and_the_bar(self):
        root = os.path.join(T.REPO, "runtime", "core")
        with open(os.path.join(root, "reference", "writing.md"), encoding="utf-8") as f:
            writing = " ".join(f.read().split())
        with open(os.path.join(root, "orchestrator.md"), encoding="utf-8") as f:
            orch = " ".join(f.read().split())
        for text in ('"copy"', "Done", "Won't do", "## Action cards"):
            self.assertIn(text, writing)
        self.assertIn(BAR, orch)
        self.assertIn("one card per ask", orch)


class Slack(T.Inbox):
    def cards(self):
        return [action()]

    def test_posted_in_full_in_the_dm_as_any_card(self):
        self.lst.scan_cards()
        first = [b for b in self.api.bodies() if b.get("blocks") and not b.get("thread_ts")][0]
        self.assertEqual((first["channel"], first["text"]), (DM, "Card d-act · Proj: Install the new tools on this machine?"))

    def test_posted_in_full_the_copy_is_a_code_block_and_its_own_message_in_the_thread(self):
        self.link()
        ts = self.lst.repost(SPACE, "d-act", CH)
        card_post, head, copy_post = [b for b in self.api.bodies() if b["channel"] == CH][-3:]
        self.assertEqual((head["thread_ts"], head["text"]), (ts, sl.COPY_HEAD))  # marked as the person's to send
        self.assertEqual(card_post["ts"] if "ts" in card_post else ts, ts)
        texts = [b["text"]["text"] for b in card_post["blocks"] if b["type"] == "section"]
        self.assertIn("```pa-install-all --profile work &amp;&amp; echo 'done &lt;ok&gt;'```", texts)
        labels = [e["text"]["text"] for b in card_post["blocks"] if b.get("block_id") == "card" for e in b["elements"]]
        self.assertEqual(labels, ["Done", "Won't do", "Other…"])
        self.assertEqual((copy_post["thread_ts"], T.shown(copy_post), copy_post["mrkdwn"]), (ts, COPY, False))

    def test_in_the_dm_too_and_an_answer_is_any_answer(self):
        self.lst.repost(SPACE, "d-act", DM)
        b = self.api.bodies()[-1]
        self.assertEqual((b["channel"], T.shown(b), b.get("mrkdwn")), (DM, COPY, False))  # Slack shows it decoded
        self.assertTrue(b["thread_ts"])
        e = self.lst.state["cards"][SPACE + "/d-act"]
        p = T.click_env_for(e, "opt-1", self.clock.t)["payload"]
        self.lst.interactive(p)
        c = T.card_json("d-act")
        self.assertEqual((c["status"], c["answer"]), ("answered", "Won't do"))

    def test_a_rerender_posts_no_second_copy(self):
        self.lst.repost(SPACE, "d-act", DM)
        before = len(self.api.bodies())
        c = T.card_json("d-act")
        c["question"] = "Install them now?"
        pa.write_json(os.path.join(self.d, "decisions", "d-act.json"), c)
        self.lst.scan_cards()
        self.assertEqual(len(self.api.bodies()), before)
        self.assertIn("```", json.dumps(self.api.updates()[-1]["blocks"]))

    def test_no_copy_or_a_bad_one_is_a_plain_card(self):
        for copy in (None, "", "   ", 3, ["x"], {"a": 1}):
            with self.subTest(copy=copy):
                c = action(copy=None)
                if copy is not None:
                    c["copy"] = copy
                pa.write_json(os.path.join(self.d, "decisions", "d-act.json"), c)
                before = len(self.api.bodies())
                ts = self.lst.repost(SPACE, "d-act", DM)
                posts = self.api.bodies()[before:]
                self.assertEqual(len(posts), 1)
                self.assertNotIn("```", json.dumps(posts[0]["blocks"]))
                self.assertTrue(ts)

    def test_a_long_copy_is_cut_in_the_card_and_whole_alone(self):
        long = "x" * 5000
        c = action(copy=long)
        pa.write_json(os.path.join(self.d, "decisions", "d-act.json"), c)
        self.lst.repost(SPACE, "d-act", DM)
        card_post, head, copy_post = self.api.bodies()[-3:]
        self.assertEqual(head["text"], sl.COPY_HEAD)
        self.assertTrue(all(len(b["text"]["text"]) <= sl.SECTION_MAX for b in card_post["blocks"] if b["type"] == "section"))
        self.assertEqual(copy_post["text"], long[:sl.SAY_MAX])


class Phone(unittest.TestCase):
    def test_the_card_screen_shows_the_copy_text_on_its_own_lines(self):
        ui = pa_phone.App(None, now=lambda: T.NOW)
        body = ui.card_body({"id": "d-act", "card": action(copy="line one\nline two")})
        k = body.index("To copy:")
        self.assertEqual(body[k + 1:k + 3], ["line one", "line two"])
        plain = ui.card_body({"id": "d-act", "card": action(copy=None)})
        self.assertNotIn("To copy:", plain)


if __name__ == "__main__":
    unittest.main()

"""pa-slack-live's Home tab, the DM look and Markdown, and cards on demand (runtime/tools/pa_slack_live.py,
pa_slack_ws.py): md_to_mrkdwn, the agent message attachment and the sender name, pa-slack-say --task, the roster's
Home fields, home_view, views.publish, the Home buttons and boxes, cards and show me.

Run: python3 -m unittest -v tests/test_pa_slack_home.py
The fakes are tests/test_pa_slack_live.py's (temp homes, a Slack API recorder, hc and pa-push-main recorders).
"""
import json
import os
import re
import shutil
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import card_find  # noqa: E402
import test_pa_slack_live as T  # noqa: E402

sl, pa, pa_phone = T.sl, T.pa, T.pa_phone
SPACE, SPACE2, DM, OWNER, TEAM, ENT, NOW = T.SPACE, T.SPACE2, T.DM, T.OWNER, T.TEAM, T.ENT, T.NOW


def tearDownModule():
    T.tearDownModule()


# ---- D12: md_to_mrkdwn (R19, H18, H19) ---------------------------------------------------------------------------

class Markdown(unittest.TestCase):
    def md(self, text):
        return sl.md_to_mrkdwn(text)

    def test_r19_each_conversion(self):
        for text, want in (
                ("**bold** and __bold__", "*bold* and *bold*"),
                ("*it* and _it_", "_it_ and _it_"),
                ("~~gone~~", "~gone~"),
                ("***both***", "*_both_*"),
                ("# Title", "*Title*"),
                ("###### Six **x** ##", "*Six x*"),
                ("- a\n  * b\n    + c", "\u2022 a\n\u2003\u2003\u25e6 b\n\u2003\u2003\u2003\u2003\u25aa c"),
                ("1. one\n2. two", "1. one\n2. two"),
                ("use `a **b** <c>` here", "use `a **b** &lt;c&gt;` here"),
                ("```python\nx = **y** <!here>\n```", "```\nx = **y** &lt;!here&gt;\n```"),
                ("> quoted *x*", "> quoted _x_"),
                ("---", "\u2014\u2014\u2014"),
                ("* * *", "\u2014\u2014\u2014"),
                ("| a | b |\n|---|:-:|\n| 1 | 2 |", "```\n| a | b |\n|---|:-:|\n| 1 | 2 |\n```"),
                ("[site](https://x.example/a?b=1&c=2)", "<https://x.example/a?b=1&amp;c=2|site>"),
                ("[site](http://x.example)", "<http://x.example|site>"),
                ("a\n\n\nb", "a\n\nb")):
            with self.subTest(text=text):
                self.assertEqual(self.md(text), want)

    def test_h18_markup_shows_as_typed(self):
        for text, want in (
                ("<!channel> <@U123> <https://x|y> &amp;", "&lt;!channel&gt; &lt;@U123&gt; &lt;https://x|y&gt; &amp;amp;"),
                ("[a](javascript:alert(1))", "[a](javascript:alert(1))"),
                ("[a](https://x|y)", "a (https://x|y)"),
                ("[a](https://x>y)", "a (https://x&gt;y)"),
                ("[a](<https://x>)", "a (&lt;https://x&gt;)"),
                ("[](https://x)", " (https://x)"),
                ("[a](https://x) ](b)", "<https://x|a> ](b)")):
            with self.subTest(text=text):
                got = self.md(text)
                self.assertEqual(got, want)
                made = [m for m in __import__("re").findall(r"<[^>]*>", got)]
                self.assertTrue(all(m.startswith("<http") and "|" in m for m in made), made)

    def test_h19_odd_inputs(self):
        cases = ["**x", "***x***", "#hashtag", "# ", "* ", "2 * 3 * 4", "_snake_case_name_", "```\nopen fence **x**",
                 "a\r\nb\r\n", "a\tb", "y" * 4000, "|" + "|".join("c" * 3 for _ in range(60)) + "|\n|" + "---|" * 60]
        for text in cases:
            with self.subTest(text=text[:20]):
                got = self.md(text)
                outside = __import__("re").sub(r"```.*?(```|\Z)", "", got, flags=__import__("re").S)
                self.assertNotIn("**", outside)
                self.assertFalse(any(line.startswith("#") and line != "#hashtag" for line in outside.split("\n")), got)
                for piece in sl.split_sections(got):
                    self.assertLessEqual(len(piece), sl.SECTION_MAX)
        self.assertEqual(self.md("#hashtag"), "#hashtag")
        self.assertEqual(self.md("2 * 3 * 4"), "2 * 3 * 4")
        self.assertEqual(self.md("_snake_case_name_"), "_snake_case_name_")
        self.assertEqual(self.md("```\nopen fence **x**"), "```\nopen fence **x**\n```")
        self.assertEqual(self.md("a\r\nb"), "a\nb")
        self.assertEqual(self.md("**x"), "x")

    def test_fences_holding_backtick_runs_stay_one_block(self):
        for text in ("~~~\n```\n<b>\n~~~\nafter **bold**", "````\n```\nx\n````\nafter **bold**",
                     "```\na ``` b\n```\nafter **bold**", "~~~\n``````\n~~~\nafter **bold**",
                     "| a ``` |\n|---|\n| 1 |\n\nafter **bold**"):
            with self.subTest(text=text):
                got = self.md(text)
                self.assertEqual(got.count("```"), 2, repr(got))
                self.assertTrue(got.endswith("```\nafter *bold*"), repr(got))
                big = self.md(text.replace("\n", "\n" + "\n".join(["z" * 50] * 4) + "\n", 1))
                for piece in sl.split_sections(big, limit=100):
                    self.assertEqual(piece.count("```") % 2, 0, repr(piece))

    def test_sections_keep_entities_links_and_code_whole(self):
        text = self.md("&" * 2000)  # 10000 characters of &amp;
        pieces = sl.split_sections(text)
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(p.endswith(";") for p in pieces), [p[-6:] for p in pieces])
        link = "x" * 2990 + " [a](https://example.com/" + "p" * 40 + ")"
        pieces = sl.split_sections(self.md(link))
        self.assertTrue(pieces[1].startswith("<https://example.com/"), pieces[1][:30])
        code = self.md("```\n" + "\n".join(["y" * 100] * 70) + "\n```")
        pieces = sl.split_sections(code)
        self.assertGreater(len(pieces), 1)
        for p in pieces:
            self.assertTrue(p.startswith("```") and p.endswith("```"), (p[:5], p[-5:]))
            self.assertLessEqual(len(p), sl.SECTION_MAX)


# ---- D16: status lines on Home, not in the DM (R24) -------------------------------------------------------------

def written(p):
    """The UTC epoch an outbox file's name says it was written at."""
    return int(os.path.basename(p).split("-", 1)[0]) / 1e9


class StatusLines(T.Inbox):
    def row(self, lst=None, name="Proj"):
        """The space's row and, after a newline, its status line (as the row showed it before)."""
        blocks = (lst or self.lst).home_view()
        title = next(x for x in texts(blocks) if ("*{}* \u00b7 ".format(name)) in x and "box.example" not in x)
        line = status_of(blocks, name)
        return title + ("\n" + line if line else "")

    def test_r24_status_line_on_home_not_in_the_dm(self):
        before = len(self.api.bodies())
        p = sl.say(SPACE, "started **t-12**: <!here> the build", status=True, task="t-12")
        self.lst.flush_outbox()
        self.assertEqual(len(self.api.bodies()), before)  # nothing posted
        self.assertEqual(os.listdir(sl.path("outbox")), [])
        when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(written(p)))
        self.assertEqual(self.row().split("\n", 1)[1],
                         "{} \u00b7 t-12 \u00b7 started **t-12**: &lt;!here&gt; the build".format(when))
        self.assertNotIn("\n", self.row(name="Other"))  # no line yet
        p = sl.say(SPACE, "still working\non it", status=True)
        self.lst.flush_outbox()
        when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(written(p)))
        self.assertEqual(self.row().split("\n", 1)[1], when + " \u00b7 still working on it")  # the latest only
        self.lst.save_kept()
        again = self.listener(state=sl.read_state())
        self.assertEqual(self.row(again).split("\n", 1)[1], when + " \u00b7 still working on it")
        sl.say(SPACE, "t-12 finished: merged", task="t-12")  # unmarked: the DM as before
        self.lst.flush_outbox()
        self.assertEqual(len(self.api.bodies()), before + 1)
        self.assertEqual(self.row().split("\n", 1)[1], when + " \u00b7 still working on it")

    def test_a_long_status_shows_in_full_in_as_many_blocks_as_it_needs(self):
        sl.say(SPACE, "y" * 2500, status=True)
        self.lst.flush_outbox()
        self.assertTrue(self.row().split("\n", 1)[1].endswith(" \u00b7 " + "y" * 2500), self.row()[-20:])
        for text in ("&" * 2000, "z" * 3800):  # each & is 5 characters once escaped
            p = sl.say(SPACE, text, status=True)
            self.lst.flush_outbox()
            blocks = self.lst.home_view()
            k = next(k for k, b in enumerate(blocks) if b["type"] == "section"
                     and b["text"]["text"].startswith("Status "))
            shown = [blocks[k]["text"]["text"]]
            for b in blocks[k + 1:]:
                if b["type"] != "section" or b["text"]["text"].startswith(("Status ", "In the DM")):
                    break
                self.assertIs(b.get("expand"), True)
                shown.append(b["text"]["text"])
            self.assertIs(blocks[k].get("expand"), True)
            self.assertTrue(all(len(x) <= sl.SECTION_MAX and "\u2026" not in x for x in shown), [len(x) for x in shown])
            # the first break is the space before the one long word, the others fall between its entities
            self.assertEqual(shown[0], "Status {} \u00b7".format(time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(written(p)))))
            self.assertEqual("".join(shown[1:]), sl.escape(text))
        r = json.loads(self.lst.roster()[1])
        self.assertEqual(r["agents"][0]["line"]["text"], "z" * 3800)  # the roster carries it whole

    def test_r24_hostile_status_lines(self):
        sl.say(SPACE, "x" * 3800, status=True)
        self.lst.flush_outbox()
        self.assertEqual(self.lst.state["lines"][SPACE]["text"], "x" * 3800)  # kept whole
        box = sl.path("outbox")
        for bad in ({"space": SPACE, "text": "a\x1bb", "status": True}, {"space": SPACE, "text": "", "status": True},
                    {"space": SPACE, "text": "a", "status": True, "task": "../x"},
                    {"space": SPACE, "text": "a", "status": True, "copy": True},
                    {"space": SPACE2, "text": "a", "status": True}):
            sl.write_private(os.path.join(box, "{}-{}-{}.json".format(time.time_ns(), SPACE, "0" * 8)), bad)
            self.lst.flush_outbox()
            self.assertEqual(self.lst.state["lines"][SPACE]["text"], "x" * 3800, bad)
        self.assertNotIn("\n", self.row(name="Other"))  # a file of Proj's cannot set Other's line
        for name in ("9" * 200 + "-" + SPACE + "-00000000.json", "x.json", "1-" + SPACE + "-0000000g.json"):
            sl.write_private(os.path.join(box, name), {"space": SPACE, "text": "odd name", "status": True})
            self.lst.flush_outbox()
            self.assertNotIn("odd name", self.row(), name)

    def test_r24_say_refuses_status_with_card_copy_or_thread(self):
        err = T.io.StringIO()
        for extra in (["--card", "d-1"], ["--copy"], ["--thread", "1.1"]):
            with self.subTest(extra=extra), T.contextlib.redirect_stderr(err), \
                    T.contextlib.redirect_stdout(T.io.StringIO()), T.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}):
                self.assertEqual(sl.main_say(["--space", SPACE, "--status"] + extra, T.io.BytesIO(b"hi\n")), 1)
        self.assertRaises(sl.Refused, sl.say, SPACE, "hi", copy=True, status=True)
        self.assertRaises(sl.Refused, sl.say, SPACE, None, card="d-1", status=True)
        self.assertFalse(os.path.isdir(sl.path("outbox")) and os.listdir(sl.path("outbox")))
        with T.contextlib.redirect_stdout(T.io.StringIO()), T.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}):
            self.assertEqual(sl.main_say(["--space", SPACE, "--status", "--task", "t-1"], T.io.BytesIO(b"hi\n")), 0)
        p = os.path.join(sl.path("outbox"), os.listdir(sl.path("outbox"))[0])
        self.assertEqual(json.load(open(p)), {"space": SPACE, "text": "hi", "copy": False, "task": "t-1", "status": True})


# ---- D11, D13: the agent's look in the DM, its own sender name (R18, R20, H17, H20) -----------------------------

def scoped(api, scopes):
    """api with Slack's X-OAuth-Scopes header on every reply (call_api's _scopes)."""
    def call(method, token, body=None, timeout=None):
        return dict(api(method, token, body, timeout), _scopes=scopes)
    return call


class Look(T.Inbox):
    def agent_posts(self):
        return [b for b in self.api.bodies() if (b.get("blocks") or [{}])[-1].get("block_id") == "foot"]

    def say(self, text, **kw):
        sl.say(SPACE, text, **kw)
        self.lst.flush_outbox()
        return self.agent_posts()[-1]

    def test_d1_top_level_blocks_with_header_body_and_context(self):
        b = self.say("hello **x** <!here>", task="t-12")
        self.assertNotIn("attachments", b)
        self.assertNotIn("username", b)
        emoji = self.lst.agent_look(SPACE, "Proj")
        self.assertIn(emoji, sl.EMOJI)
        self.assertEqual(b["text"], "[Proj] hello **x** &lt;!here&gt;")
        head, body, foot = b["blocks"]
        self.assertEqual(head["text"], {"type": "mrkdwn", "text": emoji + " *Proj*"})
        self.assertNotIn("expand", head)
        self.assertEqual((body["type"], body["expand"]), ("section", True))
        self.assertEqual(body["text"]["text"], "hello *x* &lt;!here&gt;")
        self.assertEqual((foot["type"], foot["elements"][0]["text"]), ("context", "box.example \u00b7 t-12"))
        self.assertEqual(self.say("again")["blocks"][-1]["elements"][0]["text"], "box.example")
        self.assertEqual([c[0] for c in self.api.calls].count("auth.test"), 1)  # the scopes are read once
        self.assertFalse(hasattr(sl, "COLORS"))

    def test_d1_fallback_text_is_the_first_line_escaped(self):
        b = self.say("line <@U123> & one\nline two")
        self.assertEqual(b["text"], "[Proj] line &lt;@U123&gt; &amp; one")
        self.assertEqual(T.shown(b), "[Proj] line <@U123> & one\nline two")

    def test_r18_same_look_on_two_listeners_and_long_text_in_sections(self):
        other = self.listener(state=dict(self.lst.state))
        self.assertEqual(other.agent_look(SPACE, "Proj"), self.lst.agent_look(SPACE, "Proj"))
        self.assertEqual(self.lst.agent_look(SPACE, "Proj"), self.lst.agent_look(SPACE, "Proj"))
        b = self.say("&" * 3800)
        sections = [x for x in b["blocks"] if x["type"] == "section" and x.get("block_id") != "head"]
        self.assertGreater(len(sections), 1)
        self.assertTrue(all(len(x["text"]["text"]) <= sl.SECTION_MAX and x["expand"] is True for x in sections))

    def test_d1_the_look_file_with_an_old_color_key(self):
        pa.write_json(sl.look_path(), {"agents": {"Proj": {"emoji": ":tada:", "color": "#123456"},
                                                  "Other": {"emoji": "<!here>", "color": "red"}},
                                       "machines": {"box": "My box", "bad": "\x1b", "long": "x" * 61}})
        self.lst.look_at = None
        self.assertEqual(self.lst.agent_look(SPACE, "Proj"), ":tada:")
        self.assertIn(self.lst.agent_look(SPACE2, "Other"), sl.EMOJI)
        self.assertEqual(sl.read_look()["agents"], {"Proj": {"emoji": ":tada:"}})
        self.assertEqual([self.lst.machine_label(m) for m in ("box", "bad", "long", "mac")], ["My box", "bad", "long", "mac"])
        self.assertNotIn("color", json.dumps(self.say("hi")))
        with open(sl.look_path(), "w") as f:
            f.write("not json")
        self.lst.look_at = None
        self.assertIn(self.lst.agent_look(SPACE, "Proj"), sl.EMOJI)
        os.unlink(sl.look_path())

    def profile(self, body, name="tl"):
        """Writes profiles/<name>/profile.json (a dict gets the fields load_profile needs) and returns the env that
        makes it the default profile."""
        d = os.path.join(pa.ROOT, "profiles", name)
        os.makedirs(d, exist_ok=True)
        if isinstance(body, dict):
            body = dict({"name": name, "claude": ["claude"], "codex": ["codex"]}, **body)
        with open(os.path.join(d, "profile.json"), "w") as f:
            f.write(body if isinstance(body, str) else json.dumps(body))
        self.addCleanup(lambda: os.path.lexists(sl.look_path()) and os.unlink(sl.look_path()))
        self.addCleanup(shutil.rmtree, d, True)
        return mock.patch.dict(os.environ, {"HERDR_PA_PROFILE": name})

    def look_file(self, value):
        if os.path.lexists(sl.look_path()):
            os.unlink(sl.look_path())
        if value is not None:
            with open(sl.look_path(), "w") as f:
                f.write(value if isinstance(value, str) else json.dumps(value))

    def test_u3_profile_labels_when_the_look_file_has_none(self):
        with self.profile({"slackLook": {"machines": {"desktop": "Work box", "mac": "Mac"}}}):
            self.look_file(None)
            self.assertEqual(sl.read_look(), {"agents": {}, "machines": {"desktop": "Work box", "mac": "Mac"}, "order": []})
            self.look_file({"agents": {"Proj": {"emoji": ":tada:", "color": "#123456"}}})
            self.assertEqual(sl.read_look(), {"agents": {"Proj": {"emoji": ":tada:"}},
                                              "machines": {"desktop": "Work box", "mac": "Mac"}, "order": []})
            for raw in ([1, 2], "\"machines\"", "not json", 3, None):
                with self.subTest(look=raw):
                    self.look_file(raw)
                    self.assertEqual(sl.read_look()["machines"], {"desktop": "Work box", "mac": "Mac"})
            self.lst.look_at = None
            self.assertEqual([self.lst.machine_label(m) for m in ("desktop", "mac", "box")],
                             ["Work box", "Mac", "box"])

    def test_u3_the_look_file_wins_for_each_machine_it_names(self):
        with self.profile({"slackLook": {"machines": {"desktop": "Work box", "mac": "Mac", "x": "X"}}}):
            self.look_file({"machines": {"desktop": "Big box", "mac": "\x1b", "x": "", "y": "x" * 61, "new": "New"}})
            self.assertEqual(sl.read_look()["machines"],
                             {"desktop": "Big box", "mac": "Mac", "x": "X", "new": "New"})

    def test_u3_bad_profile_labels_are_dropped(self):
        labels = {"ok": "Fine", "n": 3, "none": None, "e": "", "sp": "   ", "long": "x" * 61, "ctl": "a\x07b",
                  "nl": "a\nb", "list": ["Mac"], "sixty": "y" * 60}
        with self.profile({"slackLook": {"machines": labels}}):
            self.look_file(None)
            self.assertEqual(sl.read_look()["machines"], {"ok": "Fine", "sixty": "y" * 60})

    def test_u3_profile_shapes_that_give_no_labels(self):
        today = {"agents": {}, "machines": {"box": "My box"}, "order": []}
        for body in ({}, {"slackLook": None}, {"slackLook": []}, {"slackLook": "Mac"}, {"slackLook": {}},
                     {"slackLook": {"machines": None}}, {"slackLook": {"machines": ["mac", "Mac"]}},
                     {"slackLook": {"machines": "Mac"}}, {"name": "other", "slackLook": {"machines": {"box": "P"}}},
                     [{"slackLook": {"machines": {"box": "P"}}}], "\"tl\"", "not json", "", "\xff"):
            with self.subTest(profile=body), self.profile(body):
                self.look_file({"machines": {"box": "My box"}})
                self.assertEqual(sl.read_look(), today)
        for env in ({"HERDR_PA_PROFILE": "../x"}, {"HERDR_PA_PROFILE": "nosuch"}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                self.assertEqual(sl.read_look(), today)
        self.look_file(None)

    def test_u3_deeply_nested_files_give_defaults(self):
        deep = "[" * 100000 + "]" * 100000
        with self.profile(deep):
            self.look_file({"machines": {"box": "My box"}})
            self.assertEqual(sl.read_look(), {"agents": {}, "machines": {"box": "My box"}, "order": []})
        with self.profile({"slackLook": {"machines": {"desktop": "Work box"}}}):
            self.look_file(deep)
            self.assertEqual(sl.read_look(), {"agents": {}, "machines": {"desktop": "Work box"}, "order": []})
            self.lst.look_at = None
            self.assertEqual(self.lst.machine_label("desktop"), "Work box")
        self.look_file(None)

    def test_u3_a_linked_look_file_is_ignored_and_profile_labels_stay(self):
        with self.profile({"slackLook": {"machines": {"desktop": "Work box"}}}):
            self.look_file(None)
            target = os.path.join(pa.ROOT, "elsewhere-look.json")
            pa.write_json(target, {"machines": {"desktop": "Linked", "mac": "Linked"}, "agents": {"Proj": {"emoji": ":x:"}}})
            os.symlink(target, sl.look_path())
            self.assertEqual(sl.read_look(), {"agents": {}, "machines": {"desktop": "Work box"}, "order": []})
            os.unlink(target)

    def test_h20_names_with_markup(self):
        make = T.make_space
        make(name="a*b_<c>&d")
        b = self.say("hi")
        head = b["blocks"][0]["text"]
        self.assertEqual((head["type"], head["text"].split(" ", 1)[1]), ("plain_text", "a*b_<c>&d"))
        self.assertIn(head["text"].split(" ", 1)[0], sl.EMOJI)
        self.assertEqual(b["text"], "[a*b_&lt;c&gt;&amp;d] hi")
        make(name="x<y>&z")
        head = self.say("hi")["blocks"][0]["text"]
        self.assertEqual(head["text"].split(" ", 1)[1], "*x&lt;y&gt;&amp;z*")

    def test_r20_granted_scope_names_the_sender(self):
        self.lst.api = scoped(self.api, "im:history,chat:write,chat:write.customize")
        b = self.say("hi")
        emoji = self.lst.agent_look(SPACE, "Proj")
        self.assertEqual((b["username"], b["icon_emoji"]), ("Proj", emoji))
        self.assertEqual([x.get("block_id") for x in b["blocks"]], [None, "foot"])  # no header; the context stays
        self.assertNotIn("attachments", b)

    def test_r20_no_scope_keeps_the_header_and_missing_scope_falls_back_once(self):
        self.lst.api = scoped(self.api, "im:history,chat:write")
        b = self.say("hi")
        self.assertNotIn("username", b)
        self.assertEqual(b["blocks"][0]["block_id"], "head")
        self.lst.customize = True  # granted, then taken away: Slack refuses the fields once
        api = self.api

        def refuse(method, token, body=None, timeout=None):
            if method == "chat.postMessage" and "username" in (body or {}):
                api.calls.append((method, token, body))
                return {"ok": False, "error": "missing_scope"}
            return api(method, token, body, timeout)
        self.lst.api = refuse
        before = len(self.api.calls)
        b = self.say("again")
        self.assertEqual(b["blocks"][0]["block_id"], "head")
        self.assertEqual(len(self.api.calls) - before, 2)
        before = len(self.api.calls)
        self.say("third")
        self.assertEqual(len(self.api.calls) - before, 1)
        self.assertFalse(self.lst.customize)

    def test_r18_channel_gets_the_body_without_header_and_copy_is_plain(self):
        self.link()
        sl.say(SPACE, "**bold** <!here>")
        sl.say(SPACE, "**raw**", copy=True)
        self.lst.flush_outbox()
        chan = [b for b in self.api.bodies() if b["channel"] == T.CH]
        self.assertEqual(chan[-3]["text"], "[Proj] **bold** &lt;!here&gt;")  # what a notification shows
        self.assertIn("*bold* &lt;!here&gt;", [b["text"]["text"] for b in chan[-3]["blocks"] if b["type"] == "section"])
        self.assertNotIn("attachments", chan[-3])
        self.assertEqual((chan[-1]["text"], chan[-1]["mrkdwn"]), ("**raw**", False))

    def test_h17_task_refused(self):
        err = T.io.StringIO()
        for task in ("../x", "-x", "", "x" * 33, "t 1", "<!here>", "t\u00e9"):
            with self.subTest(task=task), T.contextlib.redirect_stderr(err), \
                    T.contextlib.redirect_stdout(T.io.StringIO()), T.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}):
                self.assertEqual(sl.main_say(["--space", SPACE, "--task=" + task], T.io.BytesIO(b"hi\n")), 1)
                self.assertRaises(sl.Refused, sl.say, SPACE, "hi", task=task)
        self.assertFalse(os.path.isdir(sl.path("outbox")) and os.listdir(sl.path("outbox")))
        with T.contextlib.redirect_stdout(T.io.StringIO()), T.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}):
            self.assertEqual(sl.main_say(["--space", SPACE, "--task", "t-239.b_1"], T.io.BytesIO(b"hi\n")), 0)
        p = os.path.join(sl.path("outbox"), os.listdir(sl.path("outbox"))[0])
        self.assertEqual(json.load(open(p))["task"], "t-239.b_1")
        bad = dict(json.load(open(p)), task="../x")
        with open(p, "w") as f:
            json.dump(bad, f)
        before = len(self.api.bodies())
        self.lst.flush_outbox()
        self.assertEqual(self.api.bodies()[before:], [])
        self.assertEqual(os.listdir(sl.path("outbox")), [])  # discarded as bad


# ---- the Home tab on the socket transport (machine "-") ----------------------------------------------------------

def home_env(aid, value, at, user=OWNER, team=TEAM, vtype="home", ctype="view", actions=None, n=[0]):
    n[0] += 1
    a = {"type": "button", "action_id": aid, "value": value, "block_id": "h2"}
    if at is not None:
        a["action_ts"] = at if isinstance(at, str) else "{:.6f}".format(at)
    p = {"type": "block_actions", "user": {"id": user, "team_id": team}, "team": {"id": team}, "enterprise": {"id": ENT},
         "container": {"type": ctype, "view_id": "V1"}, "view": {"type": vtype, "id": "V1", "blocks": []},
         "trigger_id": "trig-h{}".format(n[0]), "actions": [a] if actions is None else actions}
    if ctype == "message":
        p["container"] = {"type": "message", "channel_id": T.CH, "message_ts": "1.1"}
    return {"envelope_id": "henv-{}".format(n[0]), "type": "interactive", "payload": p}


NO_APP = object()


def opened_env(n, user=OWNER, channel=DM, tab="home", team=TEAM, eid=None, app=NO_APP):
    env = {"envelope_id": "oenv-{}".format(n), "type": "events_api", "payload": {
        "type": "event_callback", "team_id": team, "enterprise_id": ENT, "event_id": eid or "EvH{:05d}".format(n),
        "event": {"type": "app_home_opened", "user": user, "channel": channel, "tab": tab, "view": {}}}}
    if app is not NO_APP:
        env["payload"]["api_app_id"] = app
    return env


def texts(blocks):
    out = []
    for b in blocks:
        if b["type"] in ("section", "header"):
            out.append(b["text"]["text"])
        elif b["type"] == "context":
            out.append(b["elements"][0]["text"])
    return out


def buttons(blocks):
    return [(e["action_id"], e["value"]) for b in blocks for e in (b["elements"] if b["type"] == "actions" else
                                                                  [b["accessory"]] if "accessory" in b else []) if "value" in e]


def heads(blocks):
    """Each machine's title row text, without its bold marks."""
    return [b["text"]["text"].strip("*") for b in blocks if b.get("block_id", "").startswith("m")]


CARD_SECTION = re.compile(r"(Card \S+|c\d+) \u00b7 ")


def card_start(d, cid):
    """The start of a Home card section's text for card cid of the space in d: its number when cards.json gives it."""
    n = pa.card_index(d)["numbers"].get(cid)
    return "c{} ".format(n) if n else "Card {} ".format(cid)


def status_of(blocks, name):
    """The status line under a space's row (named name), else None."""
    k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and "*{}* \u00b7 ".format(name) in b["text"]["text"]
             and not b.get("block_id", "").startswith("m"))
    for b in blocks[k + 1:]:
        if b["type"] == "section" and b["text"]["text"].startswith("Status "):
            return b["text"]["text"][len("Status "):]
        if b["type"] == "section" and not CARD_SECTION.match(b["text"]["text"]):  # the next row or machine
            return None
    return None


class HomeBase(T.ClickBase):
    def cards(self):
        return super().cards() + [T.card("d-new", created="2026-12-17T11:00:00Z", question="<!here> **new**\nsecond line"),
                                  T.card("d-p", created="2026-12-17T09:00:00Z", kind="push")]

    def setUp(self):
        super().setUp()
        self.pushes_before = len(self.push.calls)
        self.lst.section()  # the links to the threads made so far, asked once, before a case counts calls

    def at(self, age=0):
        return self.clock.t - age

    def press(self, aid, value, age=0, **kw):
        return self.deliver(home_env(aid, value, self.at(age), **kw))

    def value(self, cid="d-1", agent=None, machine="-", space=SPACE):
        return "{}:{}:{}:{}".format(machine, agent or space, cid, T.sha(T.card_text(cid, space))[:12])

    def submit(self, token, words, callback):
        self.n += 1
        env = {"envelope_id": "hsub-{}".format(self.n), "type": "interactive", "payload": {
            "type": "view_submission", "user": {"id": OWNER, "team_id": TEAM}, "team": {"id": TEAM},
            "enterprise": {"id": ENT}, "view": {"callback_id": callback, "private_metadata": token,
                                                "state": {"values": {"words": {"w": {"value": words}}}}}}}
        return self.deliver(env)

    def opened_box(self, aid, value):
        before = len(self.api.calls)
        self.press(aid, value)
        calls = [c for c in self.api.calls[before:] if c[0] == "views.open"]
        self.assertEqual(len(calls), 1, self.api.calls[before:])
        return calls[0][2]["view"]

    def nothing_written(self):
        for cid in ("d-1", "d-new", "d-p", "d-wt", "d-r"):
            self.assertEqual(T.card_json(cid)["status"], "open", cid)


class HomeView(HomeBase):
    def row(self, t, name):
        return next(k for k, x in enumerate(t) if "*{}* \u00b7 ".format(name) in x)

    def test_d1_rows_with_their_cards_under_them_escaped_and_no_now(self):
        blocks = self.lst.home_view()
        t = texts(blocks)
        self.assertEqual(t[0], "*box.example \u00b7 \u270b 5 need you*")  # five open cards, no one blocked
        self.assertNotIn("Needs you", t)
        proj, other = self.row(t, "Proj"), self.row(t, "Other")
        self.assertTrue(t[proj].endswith("*Proj* \u00b7 idle"), t[proj])
        self.assertTrue(t[other].endswith("*Other* \u00b7 idle"), t[other])
        under = t[proj + 1:other]
        # numbered oldest first (d-p, then d-1, d-r, d-wt by id, then d-new), listed in that order
        self.assertEqual([x.split(" ")[0] for x in under], ["c1", "c2", "c3", "c4", "c5"])
        self.assertTrue(under[4].startswith("c5 \u00b7 Proj \u00b7 2026-12-17 11:00Z\n&lt;!here&gt; *new*"), under[4])
        self.assertIn("\nsecond line\n", under[4])  # the whole card
        self.assertEqual(len([x for x in t if " \u00b7 Proj \u00b7 2026-12-17" in x]), 5)  # each card once
        b = buttons(blocks)
        row = "-:" + SPACE
        self.assertEqual([x for x in b if x[1] in (row, row + ":channel")],
                         [("home-start", row)])
        self.assertIn(("home-refresh", "-:needs"), b)
        v = self.value()
        self.assertSame([x for x in b if x[1] in (v, v + ":channel")],
                         [("home-opt-0", v), ("home-opt-1", v), ("home-other", v)])
        vp = self.value("d-p")
        self.assertEqual([x for x in b if x[1].startswith(vp)], [])  # a push card with no live message: no answers
        self.assertFalse([x for x in b if x[0] == "home-show"])
        dumped = json.dumps(blocks)
        self.assertNotIn("<!here>", dumped)
        self.clock.t += 3 * 86400
        self.assertEqual(self.lst.home_view(), blocks)  # nothing in it is now

    def test_d1_blocked_rows_show_the_hand_and_keep_their_buttons(self):
        self.hc.status = "blocked"
        self.lst.statuses_at = None
        blocks = self.lst.home_view()
        t = texts(blocks)
        self.assertEqual(t[0], "*box.example \u00b7 \u270b 7 need you*")  # 2 blocked agents and 5 cards
        self.assertTrue(t[self.row(t, "Proj")].endswith("*Proj* \u00b7 \u270b blocked \u00b7 waiting on you"))
        self.assertTrue(t[self.row(t, "Other")].endswith("*Other* \u00b7 \u270b blocked \u00b7 waiting on you"))
        b = buttons(blocks)
        self.assertIn(("home-start", "-:" + SPACE), b)
        self.assertIn(("home-start", "-:" + SPACE2), b)

    def test_d1_stopped_and_done_rows_have_buttons_and_their_latest_status(self):
        line = {"text": "old news", "at": NOW - 60, "task": None}
        self.lst.state["lines"] = {SPACE: dict(line), SPACE2: dict(line)}
        self.lst.statuses = {SPACE: "stopped", SPACE2: "done"}
        self.lst.statuses_at = self.clock.m
        blocks = self.lst.home_view()
        t = texts(blocks)
        self.assertTrue(t[self.row(t, "Proj")].endswith("*Proj* \u00b7 stopped"), t)
        self.assertEqual(status_of(blocks, "Proj"), sl.full_time(NOW - 60) + " \u00b7 old news")  # the latest, live or not
        self.assertEqual(status_of(blocks, "Other"), sl.full_time(NOW - 60) + " \u00b7 old news")
        b = buttons(blocks)
        for space in (SPACE, SPACE2):
            self.assertIn(("home-start", "-:" + space), b)
            self.assertNotIn(("home-refresh", "-:" + space), b)

    def test_d1_a_closed_space_never_shows(self):
        pa.set_closed(SPACE2, True)
        t = texts(self.lst.home_view())
        self.assertFalse([x for x in t if "*Other*" in x])
        pa.set_closed(SPACE2, False)
        self.assertTrue([x for x in texts(self.lst.home_view()) if "*Other*" in x])

    def test_d1_cards_with_no_row_come_after_the_rows(self):
        sec = {"agents": [{"name": "Proj", "status": "running", "emoji": None, "space": SPACE}],
               "cards": [{"agent": "Gone", "id": "g-1", "q": "q", "created": NOW, "sha": "0" * 12, "opts": ["x"]},
                         {"agent": "Proj", "space": SPACE, "id": "p-1", "q": "q", "created": NOW - 1, "sha": "0" * 12,
                          "opts": ["x"]}]}
        self.lst.section = lambda: sec
        t = texts(self.lst.home_view())
        self.assertEqual([x.split(" ")[1] for x in t if x.startswith("Card ")], ["p-1", "g-1"])
        self.assertLess(self.row(t, "Proj"), t.index(next(x for x in t if x.startswith("Card p-1"))))

    def test_h13_forty_agents_sixty_cards(self):
        sec = {"agents": [{"name": "a{}".format(k), "status": "running", "emoji": ":gear:"} for k in range(40)],
               "cards": [{"agent": "a1", "id": "c-{}".format(k), "q": "q", "created": NOW - k, "sha": "0" * 12,
                          "opts": ["x"]} for k in range(60)]}
        self.lst.section = lambda: sec
        blocks = self.lst.home_view()
        self.assertLessEqual(len(blocks), 100)
        t = texts(blocks)
        cards = len([x for x in t if x.startswith("Card ")])
        rows = len([x for x in t if x.endswith("\u00b7 live")])
        self.assertGreater(cards, 0)
        self.assertEqual(t[-1], "{} more not shown: send `agents all` or `cards` in the DM".format(100 - cards - rows))

    def test_h13_blocked_rows_and_cards_are_kept_first(self):
        sec = {"agents": [{"name": "r{}".format(k), "status": "running", "emoji": None} for k in range(80)] +
                         [{"name": "b{}".format(k), "status": "blocked", "emoji": None} for k in range(10)],
               "cards": [{"agent": "r1", "id": "c-{}".format(k), "q": "q", "created": NOW - k, "sha": "0" * 12,
                          "opts": None} for k in range(20)]}
        self.lst.section = lambda: sec
        t = texts(self.lst.home_view())
        self.assertEqual(len([x for x in t if x.endswith("\u270b blocked \u00b7 waiting on you")]), 10)
        self.assertEqual(len([x for x in t if x.startswith("Card ")]), 20)
        self.assertTrue(t[-1].endswith("more not shown: send `agents all` or `cards` in the DM"), t[-1])

    def test_r23_view_within_the_publish_size_and_the_button_cap(self):
        name = "A" * 64
        sec = {"agents": [{"name": name, "status": "running", "emoji": ":gear:", "space": SPACE, "channel": T.CH}],
               "cards": [{"agent": name, "space": SPACE, "id": "c{:02d}".format(k) + "x" * 76, "q": "&" * 150,
                          "created": NOW - k, "sha": "0" * 12,
                          "opts": ["o{:02d}".format(i) + "y" * 69 for i in range(sl.HOME_BUTTONS)]} for k in range(49)]}
        self.lst.section = lambda: sec
        blocks = self.lst.home_view()
        size = len(json.dumps({"type": "home", "blocks": blocks}, sort_keys=True).encode("utf-8"))
        self.assertLessEqual(size, 250000)
        self.assertLessEqual(len(blocks), 100)
        self.assertTrue(all(len(b["elements"]) <= 25 for b in blocks if b["type"] == "actions"))
        self.assertIn(24, [len(b["elements"]) for b in blocks if b["type"] == "actions"])  # options, Other…, Post card
        shown = len([x for x in texts(blocks) if x.startswith("Card ")])
        self.assertGreater(shown, 0)
        self.assertTrue(texts(blocks)[-1].endswith("more not shown: send `agents all` or `cards` in the DM") or
                        shown == 49, texts(blocks)[-1])

    def test_r22_an_answered_card_leaves_home(self):
        self.assertEqual(self.press("home-opt-1", self.value("d-new")), [])
        self.assertEqual(T.card_json("d-new")["answer"], "Beta")
        t = texts(self.lst.home_view())
        self.assertNotIn("d-new", " ".join(t))
        self.assertEqual(t[0], "*box.example \u00b7 \u270b 4 need you*")

    def test_r22_nothing_needs_you_no_count(self):
        sec = {"agents": [{"name": "Proj", "status": "running", "emoji": None, "space": SPACE}], "cards": []}
        self.lst.section = lambda: sec
        self.assertEqual(texts(self.lst.home_view())[0], "*box.example*")


class HomeLinks(HomeBase):
    CHAN = "slack://channel?team={}&id={}".format(TEAM, T.CH)
    WEB = "https://slack.com/app_redirect?channel={}&team={}".format(T.CH, TEAM)

    def setUp(self):
        super().setUp()
        self.lst.state["dm"] = DM
        self.lst.config["team"] = TEAM

    def urls(self, blocks):
        """The links that depend on the team and the deep-link form (a card's Open thread is Slack's own permalink)."""
        return [e["url"] for b in blocks if b["type"] == "actions" for e in b["elements"] if "url" in e
                and e["action_id"] != "home-card-open"]

    def publishes(self, before):
        return [c[2]["view"] for c in self.api.calls[before:] if c[0] == "views.publish"]

    def test_d1_open_channel_is_the_only_link(self):
        self.assertEqual(self.urls(self.lst.home_view()), [self.CHAN])
        self.assertEqual(sl.channel_link(T.CH, TEAM, False), self.WEB)

    def test_r8_a_refused_deep_link_falls_back_to_the_web_link_at_once(self):
        api, refused = self.api, []

        def call(method, token, body=None, timeout=None):
            if method == "views.publish" and "slack://" in json.dumps(body):
                api.calls.append((method, token, body))
                refused.append(1)
                return {"ok": False, "error": "invalid_blocks"}
            return api(method, token, body, timeout)
        self.lst.api = call
        before = len(self.api.calls)
        self.lst.home_due(force=True)
        views = self.publishes(before)
        self.assertEqual(len(views), 2)
        self.assertEqual(self.urls(views[1]["blocks"]), [self.WEB])
        self.assertFalse(self.lst.home_native)
        self.assertSame(self.lst.home_sent, T.json.dumps(views[1], sort_keys=True))
        self.lst.home_due(force=True)
        self.assertEqual(len(refused), 1)  # the web link from then on

    def test_r8_other_publish_errors_keep_the_deep_link(self):
        for code in ("internal_error", "not_authed", "ratelimited_x"):
            with self.subTest(code=code):
                self.api.replies = [{"ok": False, "error": code}]
                self.lst.home_failed_at = None
                before = len(self.api.calls)
                self.lst.home_due(force=True)
                self.assertEqual(len(self.publishes(before)), 1)
                self.assertTrue(self.lst.home_native)

    def test_d3_dm_team_and_app_patterns_are_spelled_once(self):
        with open(sl.__file__, encoding="utf-8") as f:
            src = f.read()
        for pattern in ('r"D[A-Z0-9]{2,20}"', 'r"T[A-Z0-9]{2,20}"', 'r"A[A-Z0-9]{2,20}"'):
            self.assertEqual(src.count(pattern), 1, pattern)

    def test_d3_hostile_teams_give_no_url_and_the_view_publishes(self):
        for team in [None, "", "E123ABC", "t123abc", "T12" + "&x=1", "T123\n", "T" + "A" * 21, "../T123", " T123", 123]:
            with self.subTest(team=team):
                self.assertIsNone(sl.channel_link(T.CH, team))
                self.lst.config["team"] = team
                before = len(self.api.calls)
                self.lst.home_due(force=True)
                pub = self.publishes(before)
                self.assertEqual(len(pub), 1)
                self.assertEqual(self.urls(pub[0]["blocks"]), [])

    def test_d2_an_older_views_show_in_dm_click_still_reposts(self):
        for value in (self.value("d-r"), self.value("d-r", agent="Proj")):  # a space id, and an older view's name
            with self.subTest(value=value):
                a = {"type": "button", "action_id": "home-show", "value": value, "block_id": "h2",
                     "action_ts": "{:.6f}".format(self.at()), "url": "slack://channel?team={}&id={}".format(TEAM, DM)}
                got = self.deliver(home_env("home-show", None, None, actions=[a]))
                self.assertEqual(got, ["c3 · Proj: Which one?"])
                self.assertEqual(self.api.bodies()[-1]["channel"], DM)


APP = "A0ABC123"
HOSTILE_APPS = [NO_APP, None, "", "a0abc", "A", "A0", "A0ABC/../x", "A0ABC 1", "-A0ABC", " A0ABC", "A0ABC\n", 123,
                ["A0ABC123"], {"id": "A0ABC123"}, "A1&tab=home", "A1=x", "A1?x", "A1#x", "slack://app", "D0ABC123",
                "A" + "B" * 21, "A0ABC\uff11", "../A0ABC"]


class AppId(HomeBase):
    """The app id, saved from app_home_opened: a new card's notice links the app's Home tab by it."""

    def setUp(self):
        super().setUp()
        self.lst.state["dm"] = DM
        self.lst.config["team"] = TEAM
        self.lst.state.pop("app", None)

    def test_d1_the_app_id_is_saved_from_app_home_opened(self):
        self.lst.handle_envelope(opened_env(1, app=APP))
        self.assertEqual(self.lst.state.get("app"), APP)
        self.assertEqual(sl.read_state().get("app"), APP)  # written to state.json

    def test_d1_saved_from_the_messages_tab_too(self):
        self.lst.handle_envelope(opened_env(2, tab="messages", app=APP))
        self.assertEqual(self.lst.state.get("app"), APP)

    def test_d1_hostile_app_ids_are_refused_and_state_unchanged(self):
        for k, bad in enumerate(HOSTILE_APPS):
            with self.subTest(app=bad):
                self.lst.state.pop("app", None)
                self.lst.handle_envelope(opened_env(100 + k, app=bad))
                self.assertNotIn("app", self.lst.state)
                self.assertNotIn("app", sl.read_state())

    def test_d1_a_hand_edited_malformed_app_is_dropped_by_read_state(self):
        for bad in HOSTILE_APPS:
            if bad is NO_APP:
                continue
            with self.subTest(app=bad):
                state = dict(sl.read_state(), app=bad)
                sl.write_private(sl.path("state.json"), state)
                self.assertNotIn("app", sl.read_state())
        sl.write_private(sl.path("state.json"), dict(sl.read_state(), app=APP))
        self.assertEqual(sl.read_state()["app"], APP)

    def test_d1_a_saved_app_id_is_never_overwritten(self):
        self.lst.handle_envelope(opened_env(1, app=APP))
        self.lst.handle_envelope(opened_env(2, app="A0OTHER99"))
        self.assertEqual(self.lst.state.get("app"), APP)
        self.assertEqual(sl.read_state().get("app"), APP)

    def test_d1_events_refused_for_sender_or_workspace_save_no_app_id(self):
        self.lst.handle_envelope(opened_env(1, user=T.OTHER_USER, app=APP))
        self.lst.handle_envelope(opened_env(2, team="T0OTHER1", app=APP))
        self.assertNotIn("app", self.lst.state)

    def test_d2_new_cards_are_posted_in_full_in_the_dm(self):
        self.lst.state["app"] = APP
        self.lst.state["cards"] = {}
        before = len(self.api.calls)
        self.lst.scan_cards()
        posts = [c[2] for c in self.api.calls[before:] if c[0] == "chat.postMessage" and c[2].get("blocks")]
        self.assertEqual(len(posts), 5)
        for b in posts:
            self.assertEqual(b["channel"], DM)
            self.assertRegex(b["text"], r"^c[1-5] \u00b7 Proj: ")
            self.assertFalse([e for x in b["blocks"] if x["type"] == "actions" for e in x["elements"] if "url" in e])
        self.assertTrue(any(x.startswith("c2 \u00b7 Proj") for x in texts(self.lst.home_view())))  # and still on Home


class HomePublish(HomeBase):
    def publishes(self):
        return [b for m, _t, b in self.api.calls if m == "views.publish"]

    def test_d2_opened_publishes_once_then_on_change_and_waits_after_failure(self):
        self.lst.handle_envelope(opened_env(1))
        p = self.publishes()
        self.assertEqual(len(p), 1)
        self.assertEqual((p[0]["user_id"], p[0]["view"]["type"]), (OWNER, "home"))
        self.assertTrue(sl.read_state()["home"])
        self.clock.m += sl.SCAN_EVERY
        self.lst.home_due()
        self.assertEqual(len(self.publishes()), 1)  # unchanged: nothing
        T.make_space(cards=self.cards() + [T.card("d-9", created="2026-12-17T12:00:00Z")])
        self.clock.m += sl.SCAN_EVERY
        self.lst.home_due()
        self.assertEqual(len(self.publishes()), 2)
        self.api.errors[("views.publish", None)] = "not_enabled"
        T.make_space(cards=self.cards())
        self.clock.m += sl.SCAN_EVERY
        self.lst.home_due()
        self.assertEqual(len(self.publishes()), 3)
        for _k in range(5):
            self.clock.m += sl.SCAN_EVERY
            self.lst.home_due()
        self.assertEqual(len(self.publishes()), 3)  # no sooner than 60 s
        self.clock.m += 60
        self.lst.home_due()
        self.assertEqual(len(self.publishes()), 4)

    def test_d2_no_publish_before_the_tab_was_opened(self):
        self.clock.m += sl.SCAN_EVERY
        self.lst.home_due()
        self.assertEqual(self.publishes(), [])

    def test_h15_events_that_do_not_publish_or_save(self):
        lst = self.listener()  # no DM saved
        self.lst = lst
        for n, env in enumerate([opened_env(10, user=T.OTHER_USER), opened_env(11, team="T0OTHER1"),
                                 opened_env(12, tab="messages", channel="C0CHAN0001")], 10):
            lst.handle_envelope(env)
        self.assertEqual(self.publishes(), [])
        self.assertIsNone(lst.state["dm"])
        for bad in ("C0CHAN0001", "G0GROUP001", "../D1", ""):
            lst.handle_envelope(opened_env(100 + len(bad), tab="messages", channel=bad))
            self.assertIsNone(lst.state["dm"], bad)
        before = len(self.api.posts())
        lst.handle_envelope(opened_env(30, tab="messages", channel="D0DMNEW01"))
        self.assertEqual(lst.state["dm"], "D0DMNEW01")  # learnt silently
        self.assertEqual(len(self.api.posts()), before)
        lst.handle_envelope(opened_env(31, channel="D0DMOTHER"))
        self.assertEqual(lst.state["dm"], "D0DMNEW01")  # never replaced
        self.assertEqual(len(self.publishes()), 1)
        lst.handle_envelope(opened_env(32, eid="EvH00031"))  # repeated event id
        self.assertEqual(len(self.publishes()), 1)

    def test_h16_ratelimited_waits_as_call_does(self):
        self.api.replies = [{"ok": False, "error": "ratelimited", "retry_after": 9}]
        self.lst.handle_envelope(opened_env(40))
        self.assertIn(9, self.clock.slept)
        self.assertEqual(len(self.publishes()), 2)  # the first refused, then sent


class HomeButtons(HomeBase):
    def test_r9_socket_box_open_failure_is_told(self):
        self.api.errors[("views.open", None)] = "expired_trigger_id"
        self.assertEqual(self.press("home-msg", "-:Proj"), ["Could not open the box (expired_trigger_id); click again."])
        self.assertEqual(self.lst.boxes, {})

    def test_d3_a_cards_message_to_a_closed_card_or_a_bad_value(self):
        c = T.card_json("d-r")
        c.update(status="withdrawn")
        token = self.opened_box("home-msg", self.value("d-r"))["private_metadata"]
        pa.write_json(os.path.join(self.d, "decisions", "d-r.json"), c)
        before = len(self.hc.sends())
        got = self.submit(token, "hi", "pa-message")
        self.assertTrue(got and got[0].startswith("Not sent: type it yourself in "), got)
        self.assertEqual(len(self.hc.sends()), before)
        sha12 = T.sha(T.card_text())[:12]
        for value in ("-:Proj:d-1:" + sha12, "-:{}:../x:{}".format(SPACE, sha12), "-:{}:d-1:{}:dm".format(SPACE, sha12)):
            with self.subTest(value=value):
                self.silent_press("home-msg", value)

    def silent_press(self, aid, value):
        before = len(self.api.calls)
        self.assertEqual(self.press(aid, value), [])
        self.assertFalse([c for c in self.api.calls[before:] if c[0] == "views.open"])
    def test_h8_bad_submissions(self):
        token = self.opened_box("home-msg", "-:Proj")["private_metadata"]
        self.assertEqual(self.submit(token, "x", "pa-other"), [])  # the other kind's callback: dropped, box kept
        for words in ("", "   ", "x" * 3001):
            got = self.submit(token, words, "pa-message")
            self.assertTrue(got and got[0].startswith("Not sent: type it yourself in "), got)
            token = self.opened_box("home-msg", "-:Proj")["private_metadata"]
        self.clock.m += sl.BOX_LIFE + 1
        self.assertEqual(self.submit(token, "late", "pa-message"), ["The box expired; click Message again."])
        self.assertEqual(self.submit("f" * 32, "x", "pa-message"), ["The box expired; click Message again."])
        token = self.opened_box("home-other", self.value())["private_metadata"]
        self.assertEqual(self.submit(token, "x", "pa-message"), [])
        self.nothing_written()

    def test_d4_option_other_and_show(self):
        got = self.press("home-opt-1", self.value())
        c = T.card_json()
        self.assertEqual((c["status"], c["answer"], c["answeredBy"]), ("answered", "Beta", "person, in Slack (herdr-me)"))
        self.assertEqual(self.hc.sends()[-1], ["send", "t9", "--", "card d-1 answered: Beta"])
        self.assertTrue(self.api.updates()[-1]["text"].startswith(self.said("Card d-1 · answered Beta")))  # its message closed
        self.assertEqual(got, [])
        self.assertNotIn("c2 \u00b7", " ".join(texts(self.lst.home_view())))
        self.assertEqual(self.press("home-opt-0", self.value("d-new")), [])
        self.assertEqual(T.card_json("d-new")["answer"], "Alpha")
        token = self.opened_box("home-other", self.value("d-wt"))["private_metadata"]
        self.assertEqual(self.submit(token, "  my words  ", "pa-other"), [])
        self.assertEqual((T.card_json("d-wt")["answer"], T.card_json("d-wt")["note"]), ("Other", "my words"))
        got = self.press("home-show", self.value("d-r"))
        self.assertEqual(got, ["c3 · Proj: Which one?"])
        self.assertEqual(self.api.bodies()[-1]["channel"], DM)

    def test_h10_stale_or_unanswerable_cards_write_nothing(self):
        old = self.value()
        c = T.card_json()
        c["question"] = "Changed?"
        pa.write_json(os.path.join(self.d, "decisions", "d-1.json"), c)
        self.assertEqual(self.press("home-opt-0", old), ["Not answered: card d-1 changed; Home shows it as it is now."])
        got = self.press("home-opt-0", self.value("d-p"))  # a push value with no facts bound to it
        self.assertTrue(got and got[0].startswith("Not answered: the push facts Home showed are not the card's now"), got)
        self.assertEqual(self.press("home-opt-5", self.value()), ["Not answered: card d-1 has no option 5."])
        v = self.value("d-wt")
        c = T.card_json("d-wt")
        c.update(status="answered", answer="Keep")
        pa.write_json(os.path.join(self.d, "decisions", "d-wt.json"), c)
        self.assertEqual(self.press("home-opt-0", v), ["Not answered: card d-wt is no longer open."])
        v = self.value("d-r")
        with open(os.path.join(self.d, "decisions", "d-r.json"), "w") as f:
            f.write("broken")
        self.assertEqual(self.press("home-opt-0", v), ["Not answered: card d-r is no longer open."])
        self.assertEqual(T.card_json("d-1")["status"], "open")
        self.assertEqual(T.card_json("d-p")["status"], "open")
        self.assertEqual([c[0] for c in self.push.calls[self.pushes_before:]], ["check"])  # shown again; nothing ran

    def test_d4b_answered_in_the_dm_then_clicked_on_home(self):
        v = self.value()
        self.assertEqual(self.click("d-1", "opt-0"), [])
        self.assertEqual(T.card_json()["answer"], "Alpha")
        self.assertNotIn("Card d-1 \u00b7", " ".join(texts(self.lst.home_view())))
        self.assertEqual(self.press("home-opt-1", v), ["Not answered: card d-1 is no longer open."])
        self.assertEqual(T.card_json()["answer"], "Alpha")

    def test_home_action_acts_only_on_its_own_kinds(self):
        sha12 = T.sha(T.card_text("d-1", SPACE))[:12]
        for kind in ("msg", "other", "opt-0", "x"):
            with self.subTest(kind=kind):
                self.lst.home_action(("home", kind, "Proj", "d-1", sha12, None, None))
                self.nothing_written()


class HomeLayout(HomeBase):
    """The person's Home layout: a 🔄 on the machine's title row only, a short count and no list at the machine level,
    and inside a space its latest status (with its time), then Open channel and Start thread, then its cards."""

    def space_blocks(self, blocks, name="Proj"):
        start = next(k for k, b in enumerate(blocks) if b["type"] == "section" and "*{}* \u00b7 ".format(name) in b["text"]["text"]
                     and not b.get("block_id", "").startswith("m"))
        end = next(k for k in range(start + 1, len(blocks)) if blocks[k]["type"] == "actions"
                   and any(e["action_id"] == "home-start" and e.get("value") == "-:" + SPACE for e in blocks[k]["elements"]))
        return blocks[start:end + 1]

    def test_machine_title_row_has_its_refresh_and_only_a_count(self):
        blocks = self.lst.home_view()
        head = blocks[0]
        self.assertEqual(head["type"], "section")
        self.assertEqual(head["text"]["text"], "*box.example \u00b7 \u270b 5 need you*")
        acc = head["accessory"]
        self.assertEqual((acc["action_id"], acc["value"], acc["text"]["text"]),
                         ("home-refresh", "-:needs", "\U0001f504 Refresh machine"))
        self.assertFalse([b for b in blocks if b["type"] == "actions" and [e.get("value") for e in b["elements"]] == ["-:needs"]])
        self.assertNotIn("Needs you", " ".join(texts(blocks)))

    def test_a_space_is_divider_title_status_buttons_then_each_card_after_a_divider(self):
        self.lst.state["lines"] = {SPACE: {"text": "working on t-1", "at": NOW - 60, "task": "t-1"}}
        blocks = self.lst.home_view()
        start = blocks.index(self.space_blocks(blocks)[0])
        end = next((k for k in range(start + 1, len(blocks)) if blocks[k]["type"] == "divider" and not (
            blocks[k + 1]["type"] == "section" and " \u00b7 Proj \u00b7 " in blocks[k + 1]["text"]["text"])), len(blocks))
        part = blocks[start - 1:end]
        title = part[1]
        # no Refresh space (the machine's Refresh does the same); the Hide of its cards
        self.assertEqual((title["accessory"]["action_id"], title["accessory"]["value"], title["accessory"]["text"]["text"]),
                         ("home-fold", SPACE + ":hide", "Hide 5 cards"))
        self.assertTrue(title["text"]["text"].endswith("*Proj* \u00b7 idle"), title["text"]["text"])
        kinds = [("card" if b["type"] == "section" and " \u00b7 Proj \u00b7 " in b["text"]["text"] else b["type"]) for b in part]
        self.assertEqual(kinds[:4], ["divider", "section", "section", "actions"], kinds)
        self.assertEqual(part[2]["text"]["text"], "Status {} \u00b7 t-1 \u00b7 working on t-1".format(sl.full_time(NOW - 60)))
        self.assertEqual([e["action_id"] for e in part[3]["elements"]], ["home-chan", "home-start"])
        cards = " ".join(kinds[4:]).replace("divider card actions", "C").replace("divider card", "C").split()
        self.assertEqual(cards, ["C"] * 5, kinds)  # each card after its own divider, nothing of the space after them

    def test_a_home_card_is_two_blocks_options_other_then_open_thread(self):
        T.make_space(cards=[T.card("d-1", recommendation="Beta", context="long context here")])
        self.lst.statuses_at = None
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith("c1 "))
        section, actions = blocks[k], blocks[k + 1]
        self.assertEqual(section["text"]["text"].split("\n")[1:], ["Which one?", "", "long context here", "",
                                                                     "\u2022 Alpha: a", "\u2022 Beta: b", "Recommended: Beta"])
        self.assertEqual(actions["type"], "actions")
        ids = [e["action_id"] for e in actions["elements"]]
        self.assertEqual(ids, ["home-opt-0", "home-opt-1", "home-other", "home-card-open"])
        self.assertEqual([e.get("style") for e in actions["elements"]], [None, "primary", None, None])
        self.assertFalse([b for b in blocks[k + 2:] if "home-opt-0" in str(b)])  # one row of options per card
        r = json.loads(self.lst.roster()[0])
        self.assertEqual(r["cards"][0]["rec"], 1)
        for bad in (2, -1, True, "1", None):
            r["cards"][0]["rec"] = bad
            got = sl.roster_of({"name": "mac", "value": json.dumps(dict(r, machine="mac")), "modified": NOW}, NOW)
            self.assertNotIn("rec", got["cards"][0], bad)

    def links(self, blocks):
        return [(e["action_id"], e["text"]["text"], e["url"]) for b in blocks if b["type"] == "actions"
                for e in b["elements"] if "url" in e]

    def card_ids(self, blocks, cid):
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(card_start(self.d, cid)))
        return [e["action_id"] for e in blocks[k + 1]["elements"]] if blocks[k + 1]["type"] == "actions" else []

    def asked_for(self, before, ts):
        return len([1 for m, _t, b in self.api.calls[before:] if m == "chat.getPermalink" and b["message_ts"] == ts])

    def test_open_channel_and_start_thread_and_no_open_dm_per_space(self):
        self.lst.state["app"] = APP
        part = self.space_blocks(self.lst.home_view())
        self.assertEqual([e["action_id"] for e in part[-1]["elements"]], ["home-chan", "home-start"])
        self.assertIn(("home-chan", "Open channel", "slack://channel?team={}&id={}".format(TEAM, T.CH)), self.links(part))
        self.assertNotIn("home-open-dm", json.dumps(part))  # the one Open DM is Home's first block
        self.lst.home_native = False
        self.assertIn(("home-chan", "Open channel", sl.channel_link(T.CH, TEAM, False)),
                      self.links(self.space_blocks(self.lst.home_view())))

    def test_a_cards_open_thread_is_its_messages_permalink_fetched_once(self):
        msg = self.lst.state["cards"][SPACE + "/d-1"]
        self.lst.permalinks = {}
        before = len(self.api.calls)
        for _ in range(3):
            blocks = self.lst.home_view()
        self.assertEqual(self.asked_for(before, msg["ts"]), 1)
        url = "https://acme.slack.com/archives/{}/p{}".format(msg["channel"], msg["ts"].replace(".", ""))
        self.assertIn(("home-card-open", "Open thread", url), self.links(blocks))
        self.api.errors[("chat.getPermalink", msg["channel"])] = "message_not_found"
        self.lst.permalinks = {}
        before = len(self.api.calls)
        for _ in range(3):
            blocks = self.lst.home_view()
        self.assertEqual(self.card_ids(blocks, "d-1"), ["home-opt-0", "home-opt-1", "home-other", "home-card-post"])
        self.assertEqual(self.asked_for(before, msg["ts"]), 1)  # no link when the call fails, and not asked again at once

    def test_a_failed_permalink_is_asked_again_after_a_few_minutes(self):
        msg = self.lst.state["cards"][SPACE + "/d-1"]
        self.lst.permalinks = {}
        self.api.errors[("chat.getPermalink", msg["channel"])] = "ratelimited"
        before = len(self.api.calls)
        self.lst.home_view()
        self.assertEqual(self.asked_for(before, msg["ts"]), 1)
        del self.api.errors[("chat.getPermalink", msg["channel"])]
        self.clock.m += 299
        self.assertNotIn("home-card-open", self.card_ids(self.lst.home_view(), "d-1"))
        self.assertEqual(self.asked_for(before, msg["ts"]), 1)
        self.clock.m += 1
        self.assertIn("home-card-open", self.card_ids(self.lst.home_view(), "d-1"))
        self.assertEqual(self.asked_for(before, msg["ts"]), 2)
        self.lst.home_view()
        self.assertEqual(self.asked_for(before, msg["ts"]), 2)  # a link is kept
        self.assertEqual(sl.PERMALINK_RETRY, 300)

    def test_a_permalink_must_be_slacks(self):
        for bad in ("http://acme.slack.com/archives/C1/p1", "https://acme.slack.com.evil.example/archives/C1/p1",
                    "https://evil.example/archives/C1/p1", "javascript:alert(1)", "https://acme.slack.com/archives/C1/p1 x",
                    "https://acme.slack.com/archives/C1/p1" + "1" * 400, 3, None):
            with self.subTest(bad=bad):
                self.assertFalse(sl.permalink_ok(bad))
        for good in ("https://acme.slack.com/archives/C0CHAN0001/p1797500000000200",
                     "https://acme.enterprise.slack.com/archives/D0DM00001/p1797500000000200?thread_ts=1797500000.000100&cid=D0DM00001"):
            self.assertTrue(sl.permalink_ok(good), good)

    def test_the_live_state_and_a_stopped_agents_last_status(self):
        self.hc.status = "working"
        self.lst.statuses_at = None
        self.assertTrue(self.space_blocks(self.lst.home_view())[0]["text"]["text"].endswith("*Proj* \u00b7 working"))
        self.lst.state["lines"] = {SPACE: {"text": "done for today", "at": NOW - 600, "task": None}}
        self.hc.status = "idle"
        with mock.patch.object(pa, "launcher_alive", lambda *a, **k: False):
            self.lst.statuses_at = None
            part = self.space_blocks(self.lst.home_view())
        self.assertTrue(part[0]["text"]["text"].endswith("*Proj* \u00b7 stopped"))
        self.assertEqual(part[-2]["text"]["text"], "Status {} \u00b7 done for today".format(sl.full_time(NOW - 600)))

    def test_a_live_agent_is_never_shown_as_running(self):
        for hc_status, word in (("idle", "idle"), ("done", "idle"), ("working", "working"),
                                ("blocked", "\u270b blocked \u00b7 waiting on you")):
            self.hc.status = hc_status
            self.lst.statuses_at = None
            view = self.lst.home_view()
            self.assertTrue(self.space_blocks(view)[0]["text"]["text"].endswith("*Proj* \u00b7 " + word), hc_status)
            self.assertNotIn("running", json.dumps(view), hc_status)

    def test_every_forced_publish_reads_the_statuses_again(self):
        self.lst.status_words()
        self.hc.status = "working"
        before = len(self.api.calls)
        self.deliver(opened_env(7))
        views = [c[2]["view"] for c in self.api.calls[before:] if c[0] == "views.publish"]
        self.assertTrue(self.space_blocks(views[-1]["blocks"])[0]["text"]["text"].endswith("*Proj* \u00b7 working"))

def term(address, parent=None, status="working", state="live"):
    """An hc ls terminal: an agent with a status, started by parent."""
    t = {"address": address, "agent": "claude-code", "state": state, "status": status, "turn": 0}
    if parent:
        t["parent"] = parent
    return t


class HomeWorkers(HomeBase):
    """A space's state counts its workers: hc ls terminals whose parent chain reaches its Project Agent's (t9)."""
    space_blocks = HomeLayout.space_blocks

    def title(self, terminals, pa_status="idle"):
        self.hc.status, self.hc.terminals = pa_status, terminals
        self.lst.statuses_at = None
        return self.space_blocks(self.lst.home_view())[0]["text"]["text"]

    def test_an_idle_agent_with_a_working_worker_reads_working(self):
        self.assertTrue(self.title([term("t9", status="idle"), term("t20", "t9")]).endswith(
            "*Proj* \u00b7 working \u00b7 1 worker working"))
        self.assertTrue(self.title([term("t20", "t9"), term("t21", "t9"), term("t22", "t9", "idle")]).endswith(
            "*Proj* \u00b7 working \u00b7 2 workers working"))
        self.assertTrue(self.title([term("t20", "t9")], "working").endswith(
            "*Proj* \u00b7 working \u00b7 1 worker working"))
        self.assertEqual(self.lst.section()["agents"][0]["state"], "working")

    def test_all_idle_reads_idle_and_only_its_own_workers_count(self):
        self.assertTrue(self.title([term("t9", status="idle"), term("t20", "t9", "idle"), term("t21", "t9", "done")])
                        .endswith("*Proj* \u00b7 idle"))
        others = [term("t30", "t8"), term("t31"), term("t32", "t9", state="finished"),
                  term("other-box/t9"), term("t33", "other-box/t9"), term("t40", "t41"), term("t41", "t40")]
        self.assertTrue(self.title(others).endswith("*Proj* \u00b7 idle"), others)
        self.assertTrue(self.title([term("t20", "t9", "idle"), term("t21", "t20"), term("t22", "t22")]).endswith(
            "*Proj* \u00b7 working \u00b7 1 worker working"))  # a worker's own worker counts

    def test_a_blocked_worker_reads_blocked_and_needs_you(self):
        text = self.title([term("t20", "t9", "blocked"), term("t21", "t9")])
        self.assertTrue(text.endswith("*Proj* \u00b7 \u270b blocked \u00b7 1 worker waiting on you \u00b7 1 worker working"), text)
        t = texts(self.lst.home_view())
        self.assertEqual(t[0], "*box.example \u00b7 \u270b 6 need you*")  # five open cards and the blocked worker
        text = self.title([term("t20", "t9", "blocked")], "blocked")
        self.assertTrue(text.endswith("*Proj* \u00b7 \u270b blocked \u00b7 waiting on you"), text)

    def test_a_machine_with_no_herdr_app_counts_them_from_hc_alone(self):
        self.assertFalse(os.path.exists(os.path.join(pa.ROOT, "gui-spaces.json")))
        self.assertTrue(self.title([term("t20", "t9")]).endswith("*Proj* \u00b7 working \u00b7 1 worker working"))
        self.assertIn(["ls", "--all", "--json"], self.hc.calls)

    def test_workers_of_the_agents_earlier_terminals_count(self):
        d = T.space_dir()
        agent = pa.read_json_safe(os.path.join(d, "agent.json"))
        for terminals in (["t5", 3, None, "t9"], "t5", 7, None):
            pa.write_json(os.path.join(d, "agent.json"), dict(agent, terminals=terminals))
            text = self.title([term("t20", "t5"), term("t21", "t6")])
            self.assertTrue(text.endswith("*Proj* \u00b7 working \u00b7 1 worker working" if isinstance(terminals, list)
                                          else "*Proj* \u00b7 idle"), (terminals, text))

    def test_a_worker_under_a_finished_worker_counts(self):
        self.assertTrue(self.title([term("t20", "t9", state="finished"), term("t21", "t20")]).endswith(
            "*Proj* \u00b7 working \u00b7 1 worker working"))

    def test_hc_ls_failing_leaves_the_agents_own_state(self):
        for out in (None, "not json", "[]", '{"terminals": 3}', '{"terminals": [3, null]}'):
            with self.subTest(out=out), mock.patch.object(self.hc, "terminals", None):
                real = self.hc.__call__
                with mock.patch.object(pa_phone, "call_hc", lambda argv, timeout=30: (0, out, "") if argv[0] == "ls"
                                       and out is not None else real(argv, timeout)):
                    self.lst.statuses_at = None
                    self.hc.status = "working"
                    text = self.space_blocks(self.lst.home_view())[0]["text"]["text"]
                self.assertTrue(text.endswith("*Proj* \u00b7 working"), text)

    def test_counts_do_not_hurry_a_roster_put(self):
        a = json.dumps({"agents": [{"name": "Proj", "state": "idle"}]})
        b = json.dumps({"agents": [{"name": "Proj", "state": "working", "workers": {"working": 2, "blocked": 0}}]})
        self.assertEqual(sl.stateless(a), sl.stateless(b))


class HomeRefusals(HomeBase):
    def silent(self, env):
        before_api, before_hc = len(self.api.calls), len(self.hc.sends())
        self.assertEqual(self.deliver(env), [])
        self.assertEqual(len(self.api.calls), before_api)
        self.assertEqual(len(self.hc.sends()), before_hc)
        self.nothing_written()

    def test_h1_not_the_person(self):
        v = self.value()
        for kw in ({"user": T.OTHER_USER}, {"team": "T0OTHER1"}):
            self.silent(home_env("home-opt-0", v, self.at(), **kw))
            self.silent(home_env("home-msg", "-:Proj", self.at(), **kw))
        env = home_env("home-opt-0", v, self.at())
        env["payload"]["enterprise"] = {"id": "E0OTHER01"}
        self.silent(env)
        env = home_env("home-opt-0", v, self.at())
        del env["payload"]["team"]
        env["payload"]["user"]["team_id"] = "T0WRONG01"
        self.silent(env)

    def test_h2_h4_values_that_do_not_fit_or_name_another_machine(self):
        sha12 = T.sha(T.card_text())[:12]
        for machine in ("Desktop", "desktop ", "desk top", "desktop\n", "", "--", "desktop", "mac"):
            self.silent(home_env("home-msg", machine + ":Proj", self.at()))
            self.silent(home_env("home-opt-0", "{}:Proj:d-1:{}".format(machine, sha12), self.at()))
        for value in ("-:Proj:../x:" + sha12, "-:Proj:-x:" + sha12, "-:Proj:d/1:" + sha12, "-:Proj:d:1:" + sha12,
                      "-:Proj:" + "d" * 81 + ":" + sha12, "-:Proj:d-1:" + sha12.upper(), "-:Proj:d-1:" + sha12[:11],
                      "-:Proj:d-1:" + sha12 + "0", "-:Proj:d-1:" + "g" * 12, "-:Proj:d-1:" + sha12 + ":x",
                      "-:Proj:d-1:" + sha12 + "x" * 2000):
            self.silent(home_env("home-opt-0", value, self.at()))
        v = self.value()
        for aid in ("home-opt-01", "home-opt-100", "home-opt--1", "home-opt-", "home-nope"):
            self.silent(home_env(aid, v, self.at()))

    def test_h3_agent_parts(self):
        for agent in ("..", "../x", "/abs", "-x", "", "x" * 65, "Pr\u00f3j"):
            self.silent(home_env("home-msg", "-:" + agent, self.at()))
            self.silent(home_env("home-thread", "-:" + agent, self.at()))
        self.silent(home_env("home-thread", "-:" + SPACE, self.at()))  # gone
        self.lst.config["aliases"] = {"pj": SPACE}
        for agent in ("pj", "proj", "PROJ", "Nobody", "sp9zzzzzzzzzzzz"):
            self.assertEqual(self.press("home-msg", "-:" + agent), ["Not done: no agent is named {}.".format(agent)])
        T.make_space("sp3cccccccccccc", name="Proj", terminal="t7")
        self.assertEqual(self.press("home-msg", "-:Proj"), ["Not done: Proj names more than one agent."])
        self.assertEqual(self.press("home-opt-0", self.value(agent="Proj")), ["Not done: Proj names more than one agent."])
        self.assertEqual(self.press("home-opt-1", self.value("d-new")), [])  # by space id: one agent
        self.assertEqual(T.card_json("d-new")["answer"], "Beta")
        T.card_json("d-new")
        self.assertFalse([c for c in self.api.calls if c[0] == "views.open"])
    def test_h5_containers_and_views(self):
        v = self.value()
        self.silent(home_env("home-opt-0", v, self.at(), ctype="message"))
        self.silent(home_env("opt-0", T.sha(T.card_text())[:12] + ":0", self.at()))
        self.silent(home_env("other", T.sha(T.card_text())[:12], self.at()))
        self.silent(home_env("home-opt-0", v, self.at(), vtype="modal"))
        a = {"type": "button", "action_id": "home-opt-0", "value": v, "action_ts": "{:.6f}".format(self.at())}
        self.silent(home_env("home-opt-0", v, self.at(), actions=[a, a]))

    def test_h6_ages(self):
        v = self.value()
        self.assertTrue(self.press("home-opt-0", v, age=121)[0].startswith("Not acted on: the click is from "))
        self.silent(home_env("home-opt-0", v, None))
        self.silent(home_env("home-opt-0", v, "soon"))
        self.nothing_written()

    def test_h7_twice(self):
        env = home_env("home-opt-1", self.value("d-new"), self.at())
        before = len(self.hc.sends())
        self.assertEqual(self.deliver(env), [])
        self.assertEqual(self.deliver(json.loads(json.dumps(env))), [])
        self.assertEqual(len(self.hc.sends()), before + 1)


# ---- two machines on the queue transport -------------------------------------------------------------------------

class HomeTwo(T.Two):
    def setUp(self):
        super().setUp()
        for lst in self.m.values():
            lst.scan_cards()
        self.sync()

    def value(self, machine, agent, cid, space):
        return "{}:{}:{}:{}".format(machine, agent, cid, T.sha(T.card_text(cid, space))[:12])

    def relay_box(self, env, token):
        return {"type": "relay_box", "token": token, "error": None, "envelope": env}

    def test_the_other_machines_worker_counts_ride_its_roster(self):
        mac = self.m["mac"]
        self.hc.terminals = [term("t20", "t8"), term("t21", "t8", "blocked")]
        mac.statuses_at = None
        head, full, _left = mac.roster()
        for text in (head, full):
            self.assertLessEqual(len(text.encode("utf-8")), sl.ROSTER_HEAD_MAX if text is head else sl.ROSTER_MAX)
            a = json.loads(text)["agents"][0]
            self.assertEqual((a["state"], a["workers"]), ("working", {"working": 1, "blocked": 1}))
        now = self.clock.t
        r = sl.roster_of({"name": "mac", "modified": now, "value": sl.stamp(head, now)}, now)
        self.assertEqual(r["agents"][0]["workers"], {"working": 1, "blocked": 1})
        self.rosters["mac"] = (head, now)
        self.sync("desktop")
        t = texts(self.m["desktop"].home_view())
        self.assertTrue(any(x.endswith("*MacAgent* \u00b7 \u270b blocked \u00b7 1 worker waiting on you \u00b7 "
                                       "1 worker working") for x in t), t)
        for bad in ({"working": True}, {"working": -1}, {"working": 1000}, {"working": "2"}, [1], "x",
                    {"working": 1, "blocked": 1, "x": 3}):
            got = sl.roster_of({"name": "mac", "modified": now, "value": sl.stamp(json.dumps(dict(
                json.loads(head), agents=[dict(json.loads(head)["agents"][0], workers=bad)])), now)}, now)
            self.assertEqual(got["agents"][0].get("workers"), None if bad != {"working": 1, "blocked": 1, "x": 3}
                             else {"working": 1, "blocked": 1}, bad)

    def test_an_older_listener_reads_a_roster_with_workers(self):
        mac = self.m["mac"]
        self.hc.terminals = [term("t20", "t8")]
        mac.statuses_at = None
        head = mac.roster()[0]
        now = self.clock.t
        old = {k: v for k, v in json.loads(head)["agents"][0].items() if k in (
            "name", "aliases", "channel", "status", "emoji", "space", "spaceName", "state", "line")}
        self.assertEqual(old["state"], "working")  # what an older reader, which keeps only the keys it knows, shows
        self.assertIsNotNone(sl.roster_of({"name": "mac", "modified": now, "value": sl.stamp(head, now)}, now))

    def test_the_other_machines_live_state_rides_its_roster(self):
        r = json.loads(self.rosters["mac"][0])
        self.assertEqual(r["agents"][0]["state"], "idle")
        r["agents"][0]["state"] = "working"
        self.rosters["mac"] = (json.dumps(r), self.clock.t)
        self.sync("desktop")
        self.assertTrue(any(x.endswith("*MacAgent* \u00b7 working") for x in texts(self.m["desktop"].home_view())))
        for bad in ("busy", 3, None, "<b>"):
            r["agents"][0]["state"] = bad
            self.rosters["mac"] = (json.dumps(r), self.clock.t)
            self.sync("desktop")
            self.assertTrue(any(x.endswith("*MacAgent* \u00b7 live") for x in texts(self.m["desktop"].home_view())), bad)
            self.assertNotIn("running", json.dumps(self.m["desktop"].home_view()), bad)

    def test_d1_both_sections_sorted_with_labels(self):
        pa.write_json(sl.look_path(), {"machines": {"desktop": "Big box", "mac": "Mac"}})
        lst = self.m["desktop"]
        lst.look_at = None
        blocks = lst.home_view()
        t = texts(blocks)
        names = [x.split(" \u00b7 ")[0] for x in heads(blocks)]
        self.assertEqual(names, ["Big box", "Mac"])
        mac = next(k for k, x in enumerate(t) if x.startswith("*Mac"))
        self.assertTrue(any(x.startswith("c1 \u00b7 MacAgent") for x in t[mac:]), t)
        b = buttons(blocks)
        self.assertIn(("home-start", "mac:" + T.MAC_SPACE), b)
        self.assertIn(("home-start", "desktop:" + SPACE), b)
        self.assertIn(("home-opt-0", self.value("mac", T.MAC_SPACE, "d-9", T.MAC_SPACE)), b)
        os.unlink(sl.look_path())
    def test_r22_each_machine_counts_and_lists_its_own(self):
        lst = self.m["desktop"]
        t = texts(lst.home_view())
        mac = next(k for k, x in enumerate(t) if x.startswith("*mac"))
        self.assertEqual(t[mac], "*mac \u00b7 \u270b 1 need you*")
        self.assertIn("c1 \u00b7 MacAgent", " ".join(t[mac:]))
        self.assertNotIn("c1 \u00b7 MacAgent", " ".join(t[:mac]))
        v = self.value("mac", T.MAC_SPACE, "d-9", T.MAC_SPACE)
        self.assertEqual(len([x for x in buttons(lst.home_view()) if x == ("home-opt-0", v)]), 1)
        r = json.loads(self.rosters["mac"][0])
        r["agents"][0]["status"] = "blocked"
        self.rosters["mac"] = (json.dumps(r), self.clock.t)
        self.sync("desktop")
        t = texts(lst.home_view())
        mac = next(k for k, x in enumerate(t) if x.startswith("*mac"))
        self.assertEqual(t[mac], "*mac \u00b7 \u270b 2 need you*")
        self.assertTrue(any(x.endswith("*MacAgent* \u00b7 \u270b blocked \u00b7 waiting on you") for x in t[mac:]), t)
        self.age("mac", 700)
        self.sync("desktop")
        blocks = lst.home_view()
        t = texts(blocks)
        mac = next(k for k, x in enumerate(t) if "mac" in x and x.startswith("*\U0001f4a4"))
        self.assertTrue(t[mac].startswith("*\U0001f4a4 mac"), t[mac])
        self.assertTrue(any(x.endswith("*MacAgent* \u00b7 \U0001f4a4 blocked \u00b7 machine offline") for x in t[mac:]), t)
        self.assertIn("c1 \u00b7 MacAgent", " ".join(t[mac:]))
        self.assertFalse([x for x in buttons(blocks) if x[0].startswith("home-opt") and x[1].startswith("mac:")])
        self.assertIn(("home-start", "mac:" + T.MAC_SPACE), buttons(blocks))  # an offline machine's row keeps Start thread
    def test_spaces_and_cards_each_start_after_a_divider_on_both_machines(self):
        for space, lst in ((SPACE, self.m["desktop"]), (T.MAC_SPACE, self.m["mac"])):
            sl.say(space, "s" * 3500, status=True)
            lst.flush_outbox()
        self.sync()
        blocks = self.m["desktop"].home_view()
        self.assertLessEqual(len(blocks), sl.HOME_BLOCKS)
        rows = [k for k, b in enumerate(blocks) if b["type"] == "section" and not b.get("block_id", "").startswith("m")
                and re.search(r"\*(Proj|MacAgent)\* \u00b7 ", b["text"]["text"])]
        cards = [k for k, b in enumerate(blocks) if b["type"] == "section" and CARD_SECTION.match(b["text"]["text"])]
        self.assertEqual(len(rows), 2)
        self.assertGreater(len(cards), 1)
        for k in rows + cards:
            self.assertEqual(blocks[k - 1]["type"], "divider", blocks[k]["text"]["text"][:40])
        machines = [k for k, b in enumerate(blocks) if b.get("block_id", "").startswith("m")]
        self.assertEqual(len(machines), 2)
        self.assertEqual(blocks[machines[1] - 1]["type"], "divider")  # a line between machines too
        for b in blocks:
            if b["type"] == "section":
                self.assertIs(b.get("expand"), True, b["text"]["text"][:40])
                self.assertLessEqual(len(b["text"]["text"]), sl.SECTION_MAX)
            if b["type"] == "context":
                self.assertFalse(b["elements"][0]["text"].startswith("Status "))
        starts = [k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith("Status ")]
        self.assertEqual(len(starts), 2)
        for k in starts:
            shown = [blocks[k]["text"]["text"]]
            for b in blocks[k + 1:]:
                if b["type"] != "section":
                    break
                shown.append(b["text"]["text"])
            self.assertTrue(shown[0].endswith(" \u00b7"), shown[0])  # the break before the one long word
            self.assertEqual("".join(shown[1:]), "s" * 3500, [len(x) for x in shown])

    def test_r24_status_lines_in_the_roster(self):
        p = sl.say(SPACE, "started t-5", status=True, task="t-5")
        self.m["desktop"].flush_outbox()
        text, _full, _left = self.m["desktop"].roster()
        a = json.loads(text)["agents"][0]
        self.assertEqual(a["line"], {"text": "started t-5", "at": written(p), "task": "t-5"})
        self.rosters["desktop"] = (text, self.clock.t)
        self.sync("mac")
        when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(written(p)))
        blocks = self.m["mac"].home_view()
        rows = [x for x in texts(blocks) if "*Proj* \u00b7 idle" in x]
        self.assertEqual(rows, ["{}*Proj* \u00b7 idle".format(a["emoji"] + " ")])
        self.assertEqual(status_of(blocks, "Proj"), "{} \u00b7 t-5 \u00b7 started t-5".format(when))
        good = json.loads(self.rosters["mac"][0])
        for line in ("x", {"text": 3, "at": 1.0, "task": None}, {"text": "a\x1b", "at": 1.0, "task": None},
                     {"text": "y" * (sl.SAY_MAX + 1), "at": 1.0, "task": None}, {"text": "a", "at": "1", "task": None},
                     {"text": "a", "at": True, "task": None}, {"text": "a", "at": 1.0, "task": "../x"},
                     {"text": "", "at": 1.0, "task": None}):
            with self.subTest(line=line):
                r = dict(good, agents=[dict(good["agents"][0], line=line)])
                self.rosters["mac"] = (json.dumps(r), self.clock.t)
                self.sync("desktop")
                agents = self.m["desktop"].others()["mac"]["agents"]
                self.assertEqual((agents[0]["name"], agents[0].get("line")), ("MacAgent", None))
        sl.say(SPACE, "z" * 100, status=True)
        self.m["desktop"].flush_outbox()
        many = [(SPACE, "agent-{:02d}-{}".format(k, "x" * 50), "/d") for k in range(20)]
        self.m["desktop"].spaces = lambda: many
        text, _full, left = self.m["desktop"].roster()
        r = json.loads(text)
        self.assertLessEqual(len(text.encode()), 4096)
        self.assertEqual((left, len(r["agents"])), (0, 20))  # a line gives way before its agent
        self.assertTrue(any("line" not in a for a in r["agents"]) and any("line" in a for a in r["agents"]))

    def test_d4b_answered_on_the_other_machine_leaves_the_view(self):
        self.assertIn("c1 \u00b7 MacAgent", " ".join(texts(self.m["desktop"].home_view())))
        c = T.card_json("d-9", T.MAC_SPACE)
        c.update(status="answered", answer="Beta", answered=T.today("09:00"), answeredBy="person, in the panel")
        pa.write_json(os.path.join(self.d2, "decisions", "d-9.json"), c)
        self.clock.m += sl.SCAN_EVERY
        self.sync()
        self.assertNotIn("c1 \u00b7 MacAgent", " ".join(texts(self.m["desktop"].home_view())))

    def test_h14_offline_and_older_code(self):
        self.age("mac", 700)
        self.sync("desktop")
        t = texts(self.m["desktop"].home_view())
        when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(self.clock.t - 700))
        self.assertIn("offline, last check-in " + when, t)
        self.assertEqual({x[0] for x in buttons(self.m["desktop"].home_view()) if x[1].startswith("mac:")},
                         {"home-start", "home-refresh"})  # its row keeps Start thread, its title Refresh; cards none
        old = {"v": 1, "machine": "mac", "host": "mac.example", "agents": [{"name": "MacAgent", "aliases": [], "channel": None}]}
        self.rosters["mac"] = (json.dumps(old), self.clock.t)
        self.sync("desktop")
        blocks = self.m["desktop"].home_view()
        self.assertIn("update this machine for buttons", texts(blocks))
        self.assertFalse([x for x in buttons(blocks) if x[1].startswith("mac:")])

    def test_h12_hostile_roster(self):
        bad = {"v": 1, "machine": "mac", "host": "mac.example", "home": 1,
               "agents": [{"name": "MacAgent", "aliases": [], "channel": None, "status": "evil", "emoji": "<!here>"},
                          {"name": "x<!here>", "aliases": [], "channel": None}],
               "cards": [{"agent": "MacAgent", "id": "d-a", "q": "q" * 151, "created": None, "sha": "0" * 12, "opts": None},
                         {"agent": "MacAgent", "id": "d-b", "q": "q", "created": None, "sha": "0" * 12, "opts": ["x"] * 24},
                         {"agent": "MacAgent", "id": "d-c", "q": "q", "created": None, "sha": "0" * 12, "opts": ["x" * 76]},
                         {"agent": "MacAgent", "id": "d-d", "q": "q", "created": None, "sha": "0" * 12, "opts": [3]},
                         {"agent": "Nobody", "id": "d-e", "q": "q", "created": None, "sha": "0" * 12, "opts": None},
                         {"agent": "MacAgent", "id": "../x", "q": "q", "created": None, "sha": "0" * 12, "opts": None},
                         {"agent": "MacAgent", "id": "d-f", "q": "q", "created": None, "sha": "G" * 12, "opts": None},
                         {"agent": "MacAgent", "id": "d-ok", "q": "<!here> <@U1>", "created": None, "sha": "0" * 12,
                          "opts": None}]}
        self.rosters["mac"] = (json.dumps(bad), self.clock.t)
        self.sync("desktop")
        r = self.m["desktop"].others()["mac"]
        self.assertEqual([c["id"] for c in r["cards"]], ["d-ok"])
        self.assertEqual((r["agents"][0]["status"], r["agents"][0]["emoji"]), (None, None))
        t = " ".join(texts(self.m["desktop"].home_view()))
        self.assertIn("*MacAgent* \u00b7 unknown", t)
        self.assertNotIn("<!here>", t)
        self.assertNotIn("<@U1>", t)
        big = dict(bad, cards=[], agents=[{"name": "a" * 60, "aliases": ["b" * 60] * 300, "channel": None}])
        self.rosters["mac"] = (json.dumps(big), self.clock.t)
        self.sync("desktop")
        self.assertEqual(self.m["desktop"].others(), {})  # over ROSTER_MAX bytes: refused whole

    def test_d6_roster_cards_after_agents_within_the_cap(self):
        T.make_space(SPACE, name="Proj", terminal="t9", cards=[
            T.card("d-{:02d}".format(k), question="q" * 140, created="2026-12-17T10:{:02d}:00Z".format(k)) for k in range(40)])
        text, _full, left = self.m["desktop"].roster()
        r = json.loads(text)
        self.assertLessEqual(len(text.encode()), 4096)
        self.assertEqual((left, r["home"], [a["name"] for a in r["agents"]]), (0, 1, ["Proj"]))
        self.assertGreater(r["cardsLeft"], 0)
        self.assertEqual(len(r["cards"]) + r["cardsLeft"], 40)
        self.assertEqual(r["cards"][0]["id"], "d-00")  # the agent's order: oldest first by default
        self.rosters["desktop"] = (text, self.clock.t)
        self.sync("mac")
        self.assertIn("and {} more cards: send `cards` in the DM".format(r["cardsLeft"]), texts(self.m["mac"].home_view()))

    def test_r10_only_the_primary_publishes(self):
        got = self.both(opened_env(50))
        self.assertEqual(got, {"desktop": [], "mac": []})
        pubs = {n: [c for c in lst.t_api.calls if c[0] == "views.publish"] for n, lst in self.m.items()}
        self.assertEqual((len(pubs["desktop"]), len(pubs["mac"])), (1, 0))
        self.assertTrue(self.m["mac"].state["home"])  # it takes over when the desktop is offline
        self.age("desktop", 700)
        self.sync("mac")
        self.clock.m += sl.SCAN_EVERY
        self.m["mac"].home_due()
        self.assertEqual(len([c for c in self.m["mac"].t_api.calls if c[0] == "views.publish"]), 1)

    def test_r8_r9_an_old_message_box_only_on_its_machine_and_it_sends_nothing(self):
        env = home_env("home-msg", "desktop:Proj", self.clock.t)
        got = self.both(env)  # a plain click on the queue transport: no box (H9)
        self.assertEqual(got, {"desktop": [], "mac": []})
        self.assertEqual([lst.boxes for lst in self.m.values()], [{}, {}])
        self.assertFalse([c for lst in self.m.values() for c in lst.t_api.calls if c[0] == "views.open"])
        self.both(self.relay_box(env, "a" * 32))
        self.assertEqual(self.m["desktop"].boxes["a" * 32]["kind"], "message")
        self.assertIn("a" * 32, self.m["mac"].foreign)
        sub = T.submit_env("a" * 32, words="hello")
        sub["payload"]["view"]["callback_id"] = "pa-message"
        got = self.both(sub)
        self.assertEqual(got["mac"], [])
        self.assertEqual(len(got["desktop"]), 1)
        self.assertTrue(got["desktop"][0].startswith("Not sent: type it yourself in "), got)
        self.assertEqual((len(self.sends("t9")), len(self.sends("t8"))), (0, 0))
        self.both(self.relay_box(env, "b" * 32))
        self.assertEqual(self.both(self.relay_box(env, "b" * 32)), {"desktop": [], "mac": []})  # H7: one token once

    def test_r9_relay_box_errors_and_old_clicks(self):
        box = dict(self.relay_box(home_env("home-other", self.value("desktop", "Proj", "d-1", SPACE), self.clock.t),
                                  "c" * 32), error="expired_trigger_id")
        got = self.both(box)
        self.assertEqual(got, {"desktop": ["Could not open the box (expired_trigger_id); click again."], "mac": []})
        self.assertEqual(self.m["desktop"].boxes, {})
        got = self.both(self.relay_box(home_env("home-msg", "desktop:Proj", self.clock.t - 200), "d" * 32))
        self.assertTrue(got["desktop"][0].startswith("Not acted on: the click is from "), got)
        self.assertEqual((got["mac"], self.m["desktop"].boxes), ([], {}))
        got = self.both(self.relay_box(home_env("home-msg", "desktop:Nobody", self.clock.t), "e" * 32))
        self.assertEqual(got, {"desktop": ["Not done: no agent is named Nobody."], "mac": []})

    def test_r8_card_click_acted_on_by_its_owner_only(self):
        v = self.value("mac", "MacAgent", "d-9", T.MAC_SPACE)
        got = self.both(home_env("home-opt-0", v, self.clock.t))
        self.assertEqual(got["desktop"], [])
        self.assertEqual(T.card_json("d-9", T.MAC_SPACE)["answer"], "Alpha")
        self.assertFalse([c for c in self.m["desktop"].t_api.calls if c[0] in ("chat.postMessage", "chat.update")
                          and c[2].get("ts")])

    def test_h25_show_me_on_two_machines(self):
        got = self.dm("show me d-zz")
        self.assertEqual(got, {"desktop": ["No card d-zz on desktop, and no open card d-zz on mac."], "mac": []})
        got = self.dm("show me d-9")
        self.assertEqual((got["desktop"], got["mac"]), ([], ["c1 · MacAgent: Which one?"]))
        c = T.card_json("d-9", T.MAC_SPACE)
        c.update(status="answered", answer="Beta", answered=T.today("09:00"), answeredBy="person, in the panel")
        pa.write_json(os.path.join(self.d2, "decisions", "d-9.json"), c)
        self.sync()
        got = self.dm("show me d-9")
        self.assertEqual(got["desktop"], ["No card d-9 on desktop, and no open card d-9 on mac."])
        self.assertTrue(got["mac"][0].startswith(card_find.said(self.d2, "Card d-9 · answered Beta (person, in the panel, ")), got)
        self.age("mac", 700)
        self.sync("desktop")
        got = self.dm("show me d-zz")
        self.assertTrue(got["desktop"][0].startswith("No card d-zz on desktop, and no open card d-zz on mac (mac is "
                                                     "offline, last check-in "), got)
        got = self.dm("show me")
        self.assertEqual(got, {"desktop": ["Write: show me <card>."], "mac": []})


# ---- show me on one machine (R21, H21 to H24), threads under agent posts (R16) ------------------------------------

class ShowMe(T.ClickBase):
    def test_h21_grammar(self):
        for text in ("show me", "show me d-1 now", "show d-1", "show"):
            self.assertEqual(self.send(text), ["Write: show me <card>."], text)
        for cid in ("../x", "/etc/passwd", "d-1.json", "d-1/", "-x", ".", "d" * 81, "*d-1*", "`d-1`", "d\u20101"):
            self.assertSame(self.send("show me " + cid), ["{} is not a card id.".format(cid[:80])], cid)
        self.assertEqual(self.send("show me d 1"), ["Write: show me <card>."])
        self.assertEqual(self.send("show me <mailto:d@x|d-1>"), ["Write: show me <card>."])  # rendered: d-1 (mailto:d@x)
        self.assertEqual(self.send("show me <mailto:d@x>"), ["mailto:d@x is not a card id."])
        self.assertTrue(self.send("show me d\u200b-1")[0].startswith("Not delivered"))

    def test_r21_open_closed_and_case(self):
        got = self.send("SHOW ME d-1")
        self.assertEqual(got, ["c1 · Proj: Which one?"])
        self.assertEqual(len(self.api.bodies()[-1]["blocks"]), 2)
        self.assertEqual(self.send("show me D-1"), ["No card D-1."])  # H22: exact name only
        c = T.card_json()
        c.update(status="answered", answer="Alpha", answered=T.today("09:35"), answeredBy="person, in the panel")
        pa.write_json(os.path.join(self.d, "decisions", "d-1.json"), c)
        self.assertEqual(self.send("show me d-1"), ["Card d-1 · answered Alpha (person, in the panel, 09:35Z)"])
        self.assertIn("show me <card>  one card (its answer if it is closed); c12 alone too", sl.HELP)

    def test_r21_a_card_shown_then_answered_closes_its_earlier_message(self):
        old = self.entry("d-1")
        self.send("show me d-1")
        new = self.entry("d-1")
        self.assertNotEqual(old["ts"], new["ts"])
        self.assertEqual(self.click("d-1", "opt-1"), [])
        self.assertEqual(T.card_json()["answer"], "Beta")
        self.assertNotIn("Card d-1 \u00b7", " ".join(texts(self.lst.home_view())))

    def test_h23_links_folders_and_broken(self):
        folder = os.path.join(self.d, "decisions")
        os.symlink(os.path.join(T.TMP, "secret.json"), os.path.join(folder, "d-ln.json"))
        os.makedirs(os.path.join(folder, "d-dir.json"))
        with open(os.path.join(folder, "d-bad.json"), "w") as f:
            f.write("{")
        self.assertEqual(self.send("show me d-ln"), ["Card d-ln of Proj cannot be shown: its file is a link: not read."])
        self.assertEqual(self.send("show me d-dir"), ["Card d-dir of Proj cannot be shown: it is not a file."])
        self.assertEqual(self.send("show me d-bad"), ["Card d-bad of Proj cannot be shown: broken: not a JSON card."])

    def test_h24_old_and_in_a_thread(self):
        self.clock.t += 400
        got = self.send("show me d-1", ts="{:.6f}".format(self.clock.t - 200))
        self.assertTrue(got[0].startswith("Not acted on (sent "), got)
        ts = self.entry("d-1")["ts"]
        self.assertEqual(self.send("show me d-1", thread_ts=ts), ["c1 · Proj: Which one?"])


class Docs(unittest.TestCase):
    def test_d7_readme_and_agent_docs(self):
        with open(os.path.join(T.REPO, "README.md"), encoding="utf-8") as f:
            section = " ".join(f.read().split("## Slack, live")[1].split("\n## ")[0].split())
        for text in ("home_tab_enabled: true", "app_home_opened", "chat:write.customize", "Home tab", "**Start thread**",
                     "a new card is posted in full in the DM", "show me <card-id>", "--task <id>", "slack-look.json", "new bot token"):
            self.assertIn(text, section)
        for parts in (("runtime", "core", "orchestrator.md"), ("runtime", "core", "reference", "phone.md")):
            with open(os.path.join(T.REPO, *parts), encoding="utf-8") as f:
                self.assertIn("--task <", f.read(), parts[-1])
        self.assertIn("`✋ <n> need you`", section)
        self.assertIn("**Open channel**", section)
        self.assertIn("`pa-space close <name or id>`", section)
        self.assertIn("--status", section)
        for parts in (("runtime", "core", "orchestrator.md"), ("runtime", "core", "reference", "phone.md")):
            with open(os.path.join(T.REPO, *parts), encoding="utf-8") as f:
                text = " ".join(f.read().split())
            for words in ("--status", "a task started, still working, nothing new"):
                self.assertIn(words, text, parts[-1])
        with open(os.path.join(T.REPO, "runtime", "core", "orchestrator.md"), encoding="utf-8") as f:
            orch = " ".join(f.read().split())
        self.assertIn("Read `reference/phone.md` before using a message channel.", orch)
        self.assertIn("Never look a Slack id up or edit its file.", orch)


class AgentThreads(T.Inbox):
    def test_r16_replies_under_any_agent_post_reach_it(self):
        sl.say(SPACE, "first")
        self.lst.flush_outbox()
        sl.say(SPACE, "second")
        self.lst.flush_outbox()
        posts = [b for b in self.api.bodies() if (b.get("blocks") or [{}])[-1].get("block_id") == "foot"]
        self.assertEqual(len(posts), 2)
        self.assertTrue(all("thread_ts" not in b for b in posts))
        older = [t for t, r in self.lst.state["threads"].items() if r["text"] == "first"][0]
        self.assertEqual(self.send("about the first", thread_ts=older), ["Sent to Proj."])
        self.assertEqual(self.hc.sends()[-1][1], "t9")
        sl.say(SPACE, "third")
        self.lst.flush_outbox()
        self.assertNotIn("thread_ts", self.api.bodies()[-1])


# ---- the whole status line and the whole card on Home ------------------------------------------------------------

SHOT = ("API-Ref space: running its own measured disk survey. It paused new sweep batches and asked you whether each "
        "batch may clear its build output once results are saved; the answer is on its card in the DM, and nothing "
        "else waits on it.")
PROSE = " ".join("Sentence {} says what the agent did next, and why it chose to.".format(i) for i in range(120))


def joined(pieces):
    """The pieces' words in order: what a reader sees once the blocks' breaks are ignored."""
    return " ".join(" ".join(pieces).split())


class SplitText(unittest.TestCase):
    def check(self, text, limit=sl.SECTION_MAX):
        pieces = sl.split_text(text, limit)
        self.assertTrue(all(0 < len(x) <= limit for x in pieces), [len(x) for x in pieces])
        self.assertTrue(all("\u2026" not in x for x in pieces))
        return pieces

    def test_one_piece_where_it_fits(self):
        self.assertEqual(self.check("a\n\nb c"), ["a\n\nb c"])

    def test_paragraphs_then_lines_then_sentences_then_words(self):
        paras = "\n\n".join(["p{} ".format(i) + "w" * 40 for i in range(6)])
        pieces = self.check(paras, 100)
        self.assertTrue(all(x.startswith("p") and x.endswith("w") for x in pieces), pieces)
        self.assertEqual(joined(pieces), joined([paras]))
        lines = "\n".join("line {} ".format(i) + "v" * 30 for i in range(9))
        self.assertTrue(all(x.startswith("line ") for x in self.check(lines, 100)))
        pieces = self.check(PROSE, 300)
        self.assertTrue(all(x.startswith("Sentence ") and x.endswith("to.") for x in pieces), pieces[:2])
        self.assertEqual(joined(pieces), PROSE)
        words = " ".join("word{}".format(i) for i in range(200))
        pieces = self.check(words, 100)
        self.assertEqual(joined(pieces), words)  # no word cut in two

    def test_hostile_text_never_breaks_an_entity_a_link_or_a_fence(self):
        link = "<https://x.example/a|a label with many words in it>"
        text = sl.md_to_mrkdwn(" ".join(["<!here> & [a label with many words in it](https://x.example/a)"] * 40))
        self.assertIn(link, text)
        pieces = self.check(text, 200)
        for x in pieces:
            self.assertEqual(x.count("<"), x.count(">"), x)
            self.assertNotRegex(x, r"&[a-z]*\Z")
        self.assertEqual(joined(pieces), " ".join(text.split()))
        code = sl.md_to_mrkdwn("before\n```\n" + "\n".join("code line {}".format(i) for i in range(60)) + "\n```\nafter")
        pieces = self.check(code, 200)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(x.count("```") % 2 == 0 for x in pieces), pieces)
        long_word = "z" * 450
        self.assertEqual("".join(self.check(long_word, 200)), long_word)  # one word over a block: the only cut left


class WholeOnHome(HomeBase):
    CONTEXT = "Why it matters:\n\n" + PROSE + "\n\n```\nlog line one\nlog line two\n```"
    KEEP = "keep the logs " * 40

    def cards(self):
        return super().cards() + [T.card(
            "d-big", created="2026-12-17T12:00:00Z", question="Clear the build output?\nSecond line of the question.",
            context=self.CONTEXT, recommendation="Alpha",
            options=[{"label": "Alpha", "detail": self.KEEP}, {"label": "Beta", "detail": "clear them all"}]),
            T.card("d-copy", created="2026-12-17T12:30:00Z", question="Run it?", copy="pa-thing --flag <!here>",
                   options=[{"label": "Done"}])]

    def unit(self, blocks, cid):
        """A card's sections on Home and the block after them."""
        head = sl.card_head(next(e for e in pa_phone.open_cards(T.space_dir(SPACE)) if e["id"] == cid)) + " \u00b7 "
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(head))
        out = [blocks[k]]
        for b in blocks[k + 1:]:
            if b["type"] != "section" or CARD_SECTION.match(b["text"]["text"]) or "*Other*" in b["text"]["text"] \
                    or b["text"]["text"].startswith("Status "):
                break
            out.append(b)
        return out, blocks[k + len(out)] if k + len(out) < len(blocks) else None

    def test_status_over_a_block_shows_whole_split_at_sentences(self):
        sl.say(SPACE, SHOT, status=True)
        self.lst.flush_outbox()
        self.assertIn(" \u00b7 " + SHOT, [b["text"]["text"][-len(SHOT) - 3:] for b in self.lst.home_view()
                                          if b["type"] == "section"])
        sl.say(SPACE, PROSE[:3800], status=True)
        self.lst.flush_outbox()
        blocks = [b for b in self.lst.home_view() if b["type"] == "section"]
        k = next(k for k, b in enumerate(blocks) if b["text"]["text"].startswith("Status "))
        shown = [b["text"]["text"] for b in blocks[k:k + 2]]
        self.assertTrue(all(b.get("expand") is True for b in blocks[k:k + 2]))
        self.assertTrue(all(len(x) <= sl.SECTION_MAX and "\u2026" not in x for x in shown), shown)
        self.assertTrue(shown[0].endswith("."), shown[0][-20:])  # split at a sentence end
        self.assertTrue(joined(shown).endswith(" \u00b7 " + " ".join(PROSE[:3800].split())))
        r = json.loads(self.lst.roster()[1])
        self.assertEqual(r["agents"][0]["line"]["text"], " ".join(PROSE[:3800].split()))  # the roster carries it whole

    def test_a_card_shows_whole_as_the_dm_card_does(self):
        blocks = self.lst.home_view()
        unit, after = self.unit(blocks, "d-big")
        text = [b["text"]["text"] for b in unit]
        self.assertGreater(len(unit), 1)
        self.assertTrue(all(len(x) <= sl.SECTION_MAX and "\u2026" not in x and b.get("expand") is True
                            for x, b in zip(text, unit)))
        got = joined(text)
        for part in ("Clear the build output? Second line of the question.", "Why it matters:", " ".join(PROSE.split()),
                     "log line one", "\u2022 Alpha: " + " ".join(self.KEEP.split()),
                     "\u2022 Beta: clear them all", "Recommended: Alpha"):
            self.assertIn(part, got)
        self.assertEqual(after["type"], "actions")  # its buttons still follow it
        unit, _after = self.unit(blocks, "d-copy")
        self.assertEqual(len(unit), 1)  # a card that fits one section stays one section
        self.assertIn("```pa-thing --flag &lt;!here&gt;```", unit[0]["text"]["text"])
        self.assertNotIn("<!here>", json.dumps(blocks))
        short, _after = self.unit(blocks, "d-1")
        self.assertEqual([b["text"]["text"].split("\n", 1)[1] for b in short],
                         ["Which one?\n\u2022 Alpha: a\n\u2022 Beta: b"])

    def test_the_roster_carries_the_whole_card_in_parts(self):
        full = json.loads(self.lst.roster()[1])
        big = next(c for c in full["cards"] if c["id"] == "d-big")
        self.assertNotIn("whole", big)  # one path: every card's whole text goes in parts
        got = {}
        for start in range(40):
            self.lst.parts_from = start
            for p in json.loads(self.lst.roster()[1]).get("parts", []):
                if p["card"] == "d-big" and p["sha"] == big["sha"] and p["of"] == big["of"]:
                    got[p["n"]] = p["text"]
        self.assertEqual(sorted(got), list(range(big["of"])))
        w = json.loads("".join(got[n] for n in range(big["of"])))
        self.assertEqual(w["context"], self.CONTEXT)
        self.assertTrue(sl.whole_ok(w))
        for bad in ({"question": 1}, {"question": "q", "options": [["a"]]}, {"question": "a\x1bb"},
                    {"question": "q", "copy": ["x"]}, "text", dict(w, extra="x")):
            self.assertFalse(sl.whole_ok(bad), bad)


if __name__ == "__main__":
    unittest.main()

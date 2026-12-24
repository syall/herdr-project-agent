"""pa-slack-live's Home tab: each space's Show/Hide of its cards (runtime/tools/pa_slack_live.py): the row's
home-fold button, state.json's folded list, the click's grammar and that it is never a card answer.

Run: python3 -m unittest -v tests/test_pa_slack_fold.py
The fakes are tests/test_pa_slack_live.py's; the Home helpers tests/test_pa_slack_home.py's.
"""
import copy
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_slack_home as H  # noqa: E402
import test_pa_slack_live as T  # noqa: E402

sl, pa = T.sl, T.pa
SPACE, SPACE2, OWNER, TEAM, NOW = T.SPACE, T.SPACE2, T.OWNER, T.TEAM, T.NOW
HIDE, SHOW = SPACE + ":hide", SPACE + ":show"


def tearDownModule():
    T.tearDownModule()


def row_block(blocks, name):
    return next(b for b in blocks if b["type"] == "section" and "*{}* \u00b7 ".format(name) in b["text"]["text"]
                and not b.get("block_id", "").startswith("m"))


def fold_of(blocks, name):
    acc = row_block(blocks, name).get("accessory")
    return (acc["action_id"], acc["value"], acc["text"]["text"]) if acc else None


def card_count(blocks, agent):
    return len([b for b in blocks if b["type"] == "section" and " \u00b7 {} \u00b7 2026-12-17".format(agent)
                in b["text"]["text"]])


def strip_fold(blocks):
    out = copy.deepcopy(blocks)
    for b in out:
        if b.get("accessory", {}).get("action_id") == "home-fold":
            del b["accessory"]
    return out


class FoldBase(H.HomeBase):
    """Proj (SPACE) with two open cards, Other (SPACE2) with one."""

    def cards(self):
        return [T.card("d-1"), T.card("d-2", created="2026-12-17T11:00:00Z")]

    def setUp(self):
        super().setUp()
        T.make_space(SPACE2, name="Other", terminal="t8", cards=[T.card("e-1")])
        self.lst.statuses_at = None
        self.lst.save_state()

    def publishes(self):
        return [b["view"] for m, _t, b in self.api.calls if m == "views.publish"]

    def files(self):
        out = {}
        for d in (self.d, self.d2):
            folder = os.path.join(d, "decisions")
            for f in sorted(os.listdir(folder)):
                with open(os.path.join(folder, f), "rb") as fh:
                    out[os.path.join(folder, f)] = fh.read()
        return out

    def state_bytes(self):
        with open(sl.path("state.json"), "rb") as f:
            return f.read()

    def refused(self, cases, **kw):
        state, files = self.state_bytes(), self.files()
        calls = len(self.api.calls)
        for aid, value in cases:
            with self.subTest(aid=aid, value=value):
                self.assertEqual(self.press(aid, value, **kw), [])
                self.assertEqual(self.lst.state.get("folded", []), [])
                self.assertEqual(self.state_bytes(), state)
        self.assertEqual([c for c in self.api.calls[calls:] if c[0] != "chat.getPermalink"], [])
        self.assertEqual(self.files(), files)

    def restarted(self):
        return sl.Listener(dict(T.CONFIG, aliases=dict(T.CONFIG["aliases"])), dict(T.TOKENS), api=self.api,
                           now=self.clock.now, mono=self.clock.mono, sleep=self.clock.sleep, push_tool=self.push)


class FoldView(FoldBase):
    def test_v1_default_rows_with_cards_carry_hide_and_every_card_is_drawn(self):
        blocks = self.lst.home_view()
        self.assertEqual(fold_of(blocks, "Proj"), ("home-fold", HIDE, "Hide 2 cards"))
        self.assertEqual(fold_of(blocks, "Other"), ("home-fold", SPACE2 + ":hide", "Hide 1 card"))
        self.assertEqual((card_count(blocks, "Proj"), card_count(blocks, "Other")), (2, 1))
        folds = [b for b in blocks if "home-fold" in json.dumps(b)]
        self.assertEqual(len(folds), 2)  # only the two row titles
        self.assertEqual(blocks[0]["accessory"]["action_id"], "home-refresh")  # the machine's Refresh as it was
        self.assertEqual(row_block(blocks, "Proj")["accessory"]["type"], "button")

    def test_r1_a_row_without_cards_has_no_control_and_rowless_cards_always_show(self):
        T.make_space(SPACE2, name="Other", terminal="t8")
        self.lst.statuses_at = None
        self.assertIsNone(fold_of(self.lst.home_view(), "Other"))
        sec = {"agents": [{"name": "Proj", "status": "running", "emoji": None, "space": SPACE}],
               "cards": [{"agent": "Gone", "id": "g-1", "q": "q", "created": NOW, "sha": "0" * 12, "opts": ["x"]}]}
        self.lst.section = lambda: sec
        self.lst.state["folded"] = [SPACE]
        blocks = self.lst.home_view()
        self.assertIsNone(fold_of(blocks, "Proj"))
        self.assertTrue([x for x in H.texts(blocks) if x.startswith("Card g-1 ")])
        sec["agents"][0]["space"] = "not-a-space"
        self.assertNotIn("home-fold", json.dumps(self.lst.home_view()))

    def test_v2_hide_then_show(self):
        before = self.lst.home_view()
        self.assertEqual(self.press("home-fold", HIDE), [])
        self.assertEqual(self.lst.state["folded"], [SPACE])
        self.assertEqual(sl.read_state()["folded"], [SPACE])
        pubs = self.publishes()
        self.assertEqual(len(pubs), 1)
        blocks = pubs[0]["blocks"]
        self.assertEqual(fold_of(blocks, "Proj"), ("home-fold", SHOW, "Show 2 cards"))
        self.assertEqual(card_count(blocks, "Proj"), 0)
        self.assertEqual(card_count(blocks, "Other"), 1)
        self.assertIn(("home-start", "-:" + SPACE), H.buttons(blocks))  # the row keeps its tail
        self.assertEqual(self.press("home-fold", SHOW), [])
        self.assertEqual(sl.read_state()["folded"], [])
        self.assertEqual(self.publishes()[-1]["blocks"], before)

    def test_v2_hide_is_idempotent(self):
        self.press("home-fold", HIDE)
        self.press("home-fold", HIDE)
        self.assertEqual(self.lst.state["folded"], [SPACE])
        self.press("home-fold", SHOW)
        self.press("home-fold", SHOW)
        self.assertEqual(self.lst.state["folded"], [])

    def test_v3_persists_across_publishes_and_a_restart(self):
        self.press("home-fold", HIDE)
        self.lst.state["home"] = True
        self.lst.home_sent = None
        self.clock.m += sl.SCAN_EVERY
        self.lst.home_due()
        self.assertEqual(card_count(self.publishes()[-1]["blocks"], "Proj"), 0)
        self.lst.home_due(force=True)
        self.assertEqual(card_count(self.publishes()[-1]["blocks"], "Proj"), 0)
        again = self.restarted()
        blocks = again.home_view()
        self.assertEqual(fold_of(blocks, "Proj"), ("home-fold", SHOW, "Show 2 cards"))
        self.assertEqual(card_count(blocks, "Proj"), 0)

    def test_v4_header_counts_every_card_hidden_or_not(self):
        head = H.texts(self.lst.home_view())[0]
        self.press("home-fold", HIDE)
        self.assertEqual(card_count(self.lst.home_view(), "Proj"), 0)
        self.assertEqual(H.texts(self.lst.home_view())[0], head)
        self.assertIn("\u270b 3 need you", head)

    def test_v4_budget_with_some_spaces_hidden(self):
        spaces = ["sp{:08x}".format(k) for k in range(40)]
        sec = {"agents": [{"name": "a{}".format(k), "status": "running", "emoji": ":gear:", "space": spaces[k]}
                          for k in range(40)],
               "cards": [{"agent": "a{}".format(k % 4), "space": spaces[k % 4], "id": "c-{}".format(k), "q": "q",
                          "created": NOW - k, "sha": "0" * 12, "opts": ["x"]} for k in range(60)]}
        self.lst.section = lambda: sec
        self.lst.state["folded"] = spaces[:2]
        blocks = self.lst.home_view()
        self.assertLessEqual(len(blocks), sl.HOME_BLOCKS)
        self.assertLessEqual(len(json.dumps({"type": "home", "blocks": blocks})), sl.HOME_BYTES)
        t = H.texts(blocks)
        self.assertEqual(t[0], "*box.example \u00b7 \u270b 60 need you*")
        shown = [x for x in t if x.startswith("Card ")]
        self.assertFalse([x for x in shown if " \u00b7 a0 \u00b7 " in x or " \u00b7 a1 \u00b7 " in x])
        rows = len([x for x in t if x.endswith("\u00b7 live")])
        more = int(t[-1].split(" ")[0]) if t[-1].endswith("more not shown: send `agents all` or `cards` in the DM") else 0
        self.assertEqual(len(shown) + rows + more, 40 + 30)  # hidden cards are not counted as not shown
        self.assertEqual(fold_of(blocks, "a0")[1:], (spaces[0] + ":show", "Show 15 cards"))

    def test_r2_hide_counts_the_cards_drawn_when_the_budget_drops_some(self):
        spaces = ["sp{:08x}".format(k) for k in range(40)]
        sec = {"agents": [{"name": "a{}".format(k), "status": "blocked" if k < 8 else "running", "emoji": ":gear:",
                           "space": spaces[k]} for k in range(40)],
               "cards": [{"agent": "a{}".format(k % 8), "space": spaces[k % 8], "id": "c-{}".format(k), "q": "q " * k,
                          "created": NOW - k, "sha": "0" * 12, "opts": ["x"]} for k in range(120)]}
        self.lst.section = lambda: sec
        self.lst.state["folded"] = spaces[:1]
        blocks = self.lst.home_view()
        t = H.texts(blocks)
        self.assertTrue(t[-1].endswith("more not shown: send `agents all` or `cards` in the DM"), t[-1])
        drawn_rows = 0
        for k in range(1, 8):
            drawn = len([x for x in t if x.startswith("Card ") and " \u00b7 a{} \u00b7 ".format(k) in x])
            with self.subTest(space=k, drawn=drawn):
                if not [b for b in blocks if b["type"] == "section" and "*a{}* \u00b7 ".format(k) in b["text"]["text"]]:
                    self.assertEqual(drawn, 0)
                    continue
                drawn_rows += 1
                self.assertEqual(fold_of(blocks, "a{}".format(k)), None if not drawn else (
                    "home-fold", spaces[k] + ":hide", "Hide {} card{}".format(drawn, "s" * (drawn != 1))))
        self.assertTrue(drawn_rows)
        self.assertLess(len([x for x in t if x.startswith("Card ")]), 7 * 15)  # the budget dropped some
        self.assertEqual(fold_of(blocks, "a0")[1:], (spaces[0] + ":show", "Show 15 cards"))

    def test_v1_every_other_block_equals_the_view_before_folding(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "slack_fold_base_view.json"),
                  encoding="utf-8") as f:
            base = json.load(f)
        self.assertEqual(json.loads(json.dumps(strip_fold(self.lst.home_view()))), base)

    def test_v8_no_now(self):
        self.press("home-fold", HIDE)
        blocks = self.lst.home_view()
        self.assertEqual(fold_of(blocks, "Proj")[1], SHOW)
        self.clock.t += 3 * 86400
        self.clock.m += 3 * 86400
        self.assertEqual(self.lst.home_view(), blocks)


class FoldNeverAnswers(FoldBase):
    def test_v5_a_fold_click_answers_nothing_posts_nothing_tells_no_one(self):
        files, cards = self.files(), copy.deepcopy(self.lst.state["cards"])
        sends, posts, calls = len(self.hc.sends()), len(self.api.posts()), len(self.api.calls)
        with mock.patch.object(sl.Listener, "answer") as answer, mock.patch.object(sl.Listener, "click") as click, \
                mock.patch.object(sl.Listener, "home_answer") as home_answer:
            self.assertEqual(self.press("home-fold", HIDE), [])
            self.assertEqual(self.lst.state["folded"], [SPACE])  # acted on
            self.assertEqual(self.press("home-fold", SHOW), [])
        for m in (answer, click, home_answer):
            m.assert_not_called()
        self.assertEqual(self.files(), files)
        self.assertEqual(self.lst.state["cards"], cards)
        self.assertEqual(sl.read_state()["cards"], cards)
        self.assertEqual((len(self.hc.sends()), len(self.api.posts())), (sends, posts))
        self.assertFalse([c for c in self.api.calls[calls:] if c[0] not in ("views.publish", "chat.getPermalink")])

    def test_h5_card_values_never_fold_and_fold_values_never_answer(self):
        bad = [("home-fold", self.value("d-1")), ("home-opt-0", HIDE), ("home-other", HIDE),
               ("home-card-post", HIDE), ("home-fold", "-:" + SPACE)]
        self.refused(bad)


class FoldRefusals(FoldBase):
    def test_h1_values(self):
        long = "sp" + "a" * 65
        self.refused([("home-fold", v) for v in (
            "", "hide", SPACE + ":HIDE", SPACE + ":hide ", " " + SPACE + ":hide", SPACE + ":hide\n", SPACE + ":toggle",
            SPACE + ":", "-:" + SPACE + ":hide", SPACE + ":hide:x", "SP" + SPACE[2:] + ":hide", "sp1234567:hide",
            long + ":hide", "../" + SPACE + ":hide", SPACE + "/..:hide", "sp\uff11" + SPACE[3:] + ":hide",
            "sp\u0661" + SPACE[3:] + ":hide", None, 1, [HIDE])])

    def test_h1_the_value_parses_to_its_space_and_state(self):
        for space in (SPACE, "sp" + "0123456789abcdef" * 4):
            for word, hide in (("hide", True), ("show", False)):
                with self.subTest(space=space, word=word):
                    p = H.home_env("home-fold", space + ":" + word, self.clock.t)["payload"]
                    got = self.lst.home_check(p, p["actions"][0], "home-fold", space + ":" + word)
                    self.assertEqual((got[:3], got[7]), (("home", "fold", space), {"hide": hide}))

    def test_h2_action_ids(self):
        self.refused([(aid, HIDE) for aid in ("Home-fold", "home-fold ", "home-folds", "home_fold", "fold")])

    def test_h3_not_the_home_view(self):
        self.refused([("home-fold", HIDE)], ctype="message")
        self.refused([("home-fold", HIDE)], vtype="modal")
        a = {"type": "button", "action_id": "home-fold", "value": HIDE, "action_ts": "{:.6f}".format(self.clock.t)}
        self.refused([("home-fold", HIDE)], actions=[a, dict(a)])

    def test_h4_senders(self):
        self.refused([("home-fold", HIDE)], user=T.OTHER_USER)
        self.refused([("home-fold", HIDE)], team="T0OTHER1")
        env = H.home_env("home-fold", HIDE, self.clock.t)
        env["payload"]["enterprise"] = {"id": "E0OTHER01"}
        state = self.state_bytes()
        self.assertEqual(self.deliver(env), [])
        self.assertEqual((self.lst.state.get("folded", []), self.state_bytes(), self.publishes()), ([], state, []))

    def test_h7_an_unknown_space_is_recorded_bounded_and_home_publishes(self):
        other = "sp" + "e" * 12
        self.press("home-fold", other + ":hide")
        self.assertEqual(sl.read_state()["folded"], [other])
        self.assertEqual(len(self.publishes()), 1)
        many = ["sp{:08x}".format(k) for k in range(sl.FOLDED_KEPT + 5)]
        for s in many:
            self.lst.state["folded"] = sl.folded_with(self.lst.state["folded"], s, True)
        self.assertEqual(len(self.lst.state["folded"]), sl.FOLDED_KEPT)
        self.assertEqual(self.lst.state["folded"][-1], many[-1])
        self.assertNotIn(other, self.lst.state["folded"])  # the oldest dropped


class FoldState(FoldBase):
    def write(self, folded):
        s = json.loads(self.state_bytes())
        s["folded"] = folded
        sl.write_private(sl.path("state.json"), s)

    def test_h6_hand_edited_state(self):
        cases = [("x", []), ({"a": 1}, []), (True, []), (None, []), ([1, None, SPACE], [SPACE]),
                 (["../x", "SP" + SPACE[2:], SPACE + " ", SPACE2], [SPACE2]), ([SPACE, SPACE2, SPACE], [SPACE, SPACE2]),
                 (["sp{:08x}".format(k) for k in range(sl.FOLDED_KEPT + 3)],
                  ["sp{:08x}".format(k) for k in range(3, sl.FOLDED_KEPT + 3)])]
        for raw, want in cases:
            with self.subTest(raw=str(raw)[:40]):
                self.write(raw)
                self.assertEqual(sl.read_state()["folded"], want)
                lst = self.restarted()
                before = len(self.publishes())
                lst.home_due(force=True)
                self.assertEqual(len(self.publishes()), before + 1)

    def test_h6_symlinked_state_is_refused(self):
        self.write([SPACE])
        real = sl.path("state.json")
        moved = real + ".real"
        os.replace(real, moved)
        os.symlink(moved, real)
        try:
            self.assertEqual(sl.read_state()["folded"], [])
        finally:
            os.remove(real)
            os.replace(moved, real)

    def test_h6_absent_is_shown(self):
        s = json.loads(self.state_bytes())
        s.pop("folded", None)
        sl.write_private(sl.path("state.json"), s)
        self.assertEqual(sl.read_state()["folded"], [])
        self.assertEqual(fold_of(self.restarted().home_view(), "Proj"), ("home-fold", HIDE, "Hide 2 cards"))


class FoldTwo(T.Two):
    def setUp(self):
        super().setUp()
        for lst in self.m.values():
            lst.scan_cards()
        self.sync()

    def test_v7_every_machine_records_only_the_primary_publishes(self):
        self.assertTrue(self.m["desktop"].primary())
        got = self.both(H.home_env("home-fold", SPACE + ":hide", self.clock.t))
        self.assertEqual(got, {"desktop": [], "mac": []})
        for lst in self.m.values():
            self.assertEqual(lst.state["folded"], [SPACE])
        pubs = {n: [c for c in lst.t_api.calls if c[0] == "views.publish"] for n, lst in self.m.items()}
        self.assertEqual((len(pubs["desktop"]), len(pubs["mac"])), (1, 0))
        blocks = pubs["desktop"][0][2]["view"]["blocks"]
        self.assertEqual(fold_of(blocks, "Proj"), ("home-fold", SPACE + ":show", "Show 1 card"))
        self.assertEqual(card_count(blocks, "Proj"), 0)
        self.assertEqual(fold_of(blocks, "MacAgent"), ("home-fold", T.MAC_SPACE + ":hide", "Hide 1 card"))
        self.assertEqual(self.hc.sends(), [])
        got = self.both(H.home_env("home-fold", T.MAC_SPACE + ":hide", self.clock.t - 10 * 86400))  # a late click
        self.assertEqual(got, {"desktop": [], "mac": []})
        for lst in self.m.values():
            self.assertEqual(lst.state["folded"], [SPACE, T.MAC_SPACE])


if __name__ == "__main__":
    unittest.main()

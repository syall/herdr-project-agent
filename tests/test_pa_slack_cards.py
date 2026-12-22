"""pa-slack-live's card numbers and card order (runtime/tools/pa_slack_live.py): c<n> on card messages and Home, the
DM's card words (show me, one word, <agent> <card>, card, answer, other), alias, the roster's number and rank, and
the agent's order on Home and in `cards`.

Run: python3 -m unittest -v tests/test_pa_slack_cards.py
The fakes are tests/test_pa_slack_live.py's (temp homes, a Slack API recorder, hc and pa-push-main recorders).
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_slack_live as T  # noqa: E402
import test_pa_slack_home as H  # noqa: E402

sl, pa, pa_phone = T.sl, T.pa, T.pa_phone
SPACE, SPACE2, DM = T.SPACE, T.SPACE2, T.DM


def tearDownModule():
    T.tearDownModule()


def cards_doc(d, numbers, order=None, last=None):
    pa.write_json(os.path.join(d, "cards.json"), {"version": 1, "last": last or max(numbers.values()), "numbers": numbers,
                                                  "order": order or []})


class Base(T.ClickBase):
    """Proj holds d-1 (c1), d-r (c2), d-wt (c3): one created time, so the seed numbers them by id."""

    def post_heads(self, got_from):
        return [b["blocks"][0]["text"]["text"].split("\n")[0] for b in self.api.bodies()[got_from:]]


class Heads(Base):
    def test_r3_card_message_head_and_notification_text(self):
        n = len(self.api.bodies())
        got = self.send("show me d-1")
        self.assertEqual(got, ["c1 \u00b7 Proj: Which one?"])
        self.assertTrue(self.post_heads(n)[0].startswith("c1 in Proj \u00b7 t-1 \u00b7 "), self.post_heads(n))

    def test_r3_a_card_with_no_number_shows_its_id(self):
        T.make_space(cards=[T.card("d-1")])
        pa.write_text(os.path.join(self.d, "cards.json"), "not json")
        self.assertEqual(self.send("show me d-1"), ["Card d-1 \u00b7 Proj: Which one?"])

    def test_r3_home_head(self):
        t = H.texts(self.lst.home_view())
        under = [x for x in t if x.startswith("c") and " \u00b7 Proj \u00b7 " in x]
        self.assertEqual([x.split(" ")[0] for x in under], ["c1", "c2", "c3"])
        self.assertTrue(under[0].startswith("c1 \u00b7 Proj \u00b7 2026-12-17 10:00Z"), under[0])


class Words(Base):
    def test_r4_show_me_number_forms(self):
        for word in ("c1", "C1", "1"):
            self.assertEqual(self.send("show me " + word), ["c1 \u00b7 Proj: Which one?"], word)
        self.assertEqual(self.send("show me c2"), ["c2 \u00b7 Proj: Which one?"])

    def test_r4_one_word(self):
        for word in ("c1", "C1"):
            self.assertEqual(self.send(word), ["c1 \u00b7 Proj: Which one?"], word)
        got = self.send("1")
        self.assertTrue(got[0].startswith("Not delivered"), got)
        got = self.send("c1 x")
        self.assertTrue(got[0].startswith("Not delivered"), got)

    def test_r4_agent_and_number(self):
        for text in ("Proj c1", "proj C1", "Proj 1"):
            self.assertEqual(self.send(text), ["c1 \u00b7 Proj: Which one?"], text)
        self.lst.config["aliases"] = {"pj": SPACE}
        self.assertEqual(self.send("pj c3"), ["c3 \u00b7 Proj: Which one?"])
        for text in ("Proj c1 x", "Nobody c1", "Proj d-1", "Proj c0"):
            got = self.send(text)
            self.assertTrue(got[0].startswith("Not delivered"), (text, got))
        self.assertEqual(self.send("show c1"), ["Write: show me <card>."])
        self.assertEqual(self.hc.sends(), [], "no word reached an agent")

    def test_r4_not_numbers_are_ids(self):
        for word in ("c0", "0", "c012", "012", "cc12", "c12c", "c-12", "c9999999999"):
            self.assertEqual(self.send("show me " + word), ["No card {}.".format(word)], word)
        for word in ("c12.0", "c\uff11", "\uff11", "-c1", "--1", "c+1", "../d-1",
                     "/tmp/d-1", "d-1.json", "decisions/d-1"):
            self.assertSame(self.send("show me " + word), ["{} is not a card id.".format(word)], word)
        self.assertEqual(self.send("show me c1e3"), ["No card c1e3."])

    def test_r4_a_file_named_like_a_number_is_never_shown_for_it(self):
        T.make_space(cards=[T.card("d-1"), T.card("c2", question="The file c2")])
        cards_doc(self.d, {"d-1": 2, "c2": 1})
        self.assertEqual(self.send("show me c2"), ["c2 \u00b7 Proj: Which one?"])
        self.assertEqual(self.send("c2"), ["c2 \u00b7 Proj: Which one?"])
        self.assertEqual(self.send("show me c1"), ["c1 \u00b7 Proj: The file c2"])

    def test_r4_one_number_on_two_cards(self):
        T.make_space(cards=[T.card("d-1"), T.card("d-2", question="Second?")])
        cards_doc(self.d, {"d-1": 5, "d-2": 5})
        got = self.send("show me c5")
        self.assertEqual(sorted(got), ["c5 \u00b7 Proj: Second?", "c5 \u00b7 Proj: Which one?"])
        got = self.send("card Proj c5")
        self.assertEqual(len(got), 1)
        self.assertIn("d-1", got[0])
        self.assertIn("d-2", got[0])
        got = self.send("answer Proj c5 Alpha")
        self.assertIn("d-1", got[0])
        self.assertIn("d-2", got[0])
        self.assertEqual(T.card_json("d-1")["status"], "open")

    def test_r4_card_answer_other_take_numbers(self):
        self.assertEqual(self.send("card Proj c1"), ["c1 \u00b7 Proj: Which one?"])
        self.assertEqual(self.send("card Proj 1"), ["c1 \u00b7 Proj: Which one?"])
        self.assertEqual(self.send("card Proj c9"), ["No card c9 in Proj."])
        self.send("answer Proj C1 Beta")
        c = T.card_json("d-1")
        self.assertEqual((c["status"], c["answer"]), ("answered", "Beta"))
        self.send("show me c3")
        self.send("other Proj 3 keep it for now")
        c = T.card_json("d-wt")
        self.assertEqual((c["status"], c["answer"], c["note"]), ("answered", "Other", "keep it for now"))
        self.assertEqual(self.send("answer Proj c7 Alpha"), ["No open card c7 in Proj."])
        self.assertEqual(self.send("answer Proj -c1 Alpha"), ["-c1 is not a card id."])

    def test_r4_alias_of_the_number_form_refused_and_an_old_one_still_relays(self):
        got = self.send("alias c12 Proj")
        self.assertTrue(got[0].startswith("Not saved: "), got)
        self.assertIn("card number", got[0])
        self.assertNotIn("c12", sl.read_config()["aliases"])
        config = sl.read_config()
        config["aliases"]["c12"] = SPACE
        sl.write_private(sl.path("config.json"), config)
        self.lst.config = sl.read_config()
        self.assertEqual(self.send("c12: hello"), ["Sent to Proj."])
        self.assertEqual(self.hc.sends()[-1][1], "t9")

    def test_r4_help_says_what_a_card_is(self):
        self.assertEqual(sl.HELP.count("<card> is its number (c12, or 12) or its id"), 1)
        self.assertIn("show me <card>", sl.HELP)
        self.assertIn("in the agent's order", sl.HELP)


class Order(Base):
    def cards(self):
        return [T.card("d-1", created="2026-12-17T10:00:00Z"), T.card("d-2", created="2026-12-17T11:00:00Z"),
                T.card("d-3", created="2026-12-17T09:00:00Z")]

    def test_r7_section_ranks_and_home_follow_the_agents_order(self):
        sec = self.lst.section()
        mine = [(c["id"], c["number"], c["rank"]) for c in sec["cards"] if c["space"] == SPACE]
        self.assertEqual(mine, [("d-3", 1, 0), ("d-1", 2, 1), ("d-2", 3, 2)], "oldest first by default")
        doc = pa.read_json(os.path.join(self.d, "cards.json"))
        doc["order"] = ["d-2"]
        pa.write_json(os.path.join(self.d, "cards.json"), doc)
        mine = [(c["id"], c["rank"]) for c in self.lst.section()["cards"] if c["space"] == SPACE]
        self.assertEqual(mine, [("d-2", 0), ("d-3", 1), ("d-1", 2)])
        t = [x.split(" ")[0] for x in H.texts(self.lst.home_view()) if " \u00b7 Proj \u00b7 " in x]
        self.assertEqual(t, ["c3", "c1", "c2"])
        roster = json.loads(self.lst.fill(self.lst.section(), [], {}, 1 << 20)[0])
        self.assertEqual([(c["id"], c["number"], c["rank"]) for c in roster["cards"]],
                         [("d-2", 3, 0), ("d-3", 1, 1), ("d-1", 2, 2)])

    def test_r7_fill_keeps_each_spaces_top_cards_first(self):
        sec = {"agents": [{"name": "A", "status": "running"}, {"name": "B", "status": "running"}], "cards": [
            {"agent": "A", "id": "a-3", "rank": 2, "created": 1}, {"agent": "B", "id": "b-1", "rank": 0, "created": 9},
            {"agent": "A", "id": "a-1", "rank": 0, "created": 5}, {"agent": "B", "id": "b-2", "rank": 1, "created": 2},
            {"agent": "A", "id": "a-2", "rank": 1, "created": 3}]}
        r = json.loads(self.lst.fill(sec, [], {}, 1 << 20)[0])
        self.assertEqual([c["id"] for c in r["cards"]], ["a-1", "b-1", "b-2", "a-2", "a-3"])

    def test_r7_cards_command_in_the_agents_order_and_more_line_by_number(self):
        T.make_space(cards=[T.card("d-{:02d}".format(i), created="2026-12-17T10:{:02d}:00Z".format(i)) for i in range(27)])
        got = self.send("cards Proj")
        self.assertEqual(len(got), 26)
        self.assertTrue(got[0].startswith("c1 \u00b7 Proj"), got[0])
        self.assertTrue(got[24].startswith("c25 \u00b7 Proj"), got[24])
        self.assertIn("2 more: Proj c26, Proj c27", got[-1])
        self.assertIn("card <agent> <card> shows one", got[-1])


class Rosters(unittest.TestCase):
    def entry(self, **card):
        c = {"agent": "MacAgent", "id": "d-9", "sha": "0" * 12, "q": "Q", "created": None}
        c.update(card)
        r = {"v": 1, "machine": "mac", "host": "mac.example", "agents": [{"name": "MacAgent", "aliases": []}], "cards": [c]}
        return {"name": "mac", "modified": T.NOW, "value": json.dumps(r)}

    def test_r3_roster_number_and_rank_validated(self):
        got = sl.roster_of(self.entry(number=12, rank=3), T.NOW)["cards"][0]
        self.assertEqual((got["number"], got["rank"]), (12, 3))
        for bad in (True, "12", 0, 1e3, 1000000000, 9999999999, -1, None, 1.0):
            with self.subTest(number=bad):
                self.assertNotIn("number", sl.roster_of(self.entry(number=bad), T.NOW)["cards"][0])
        for bad in (True, "1", -1, 10 ** 6 + 1, 1.0, None):
            with self.subTest(rank=bad):
                self.assertNotIn("rank", sl.roster_of(self.entry(rank=bad), T.NOW)["cards"][0])
        self.assertEqual(sl.roster_of(self.entry(rank=10 ** 6), T.NOW)["cards"][0]["rank"], 10 ** 6)


class WholeAcrossMachines(T.Two):
    """A card on mac too long for one roster shows whole on desktop's Home: its parts come in turn, roster by roster."""
    BIG = "\n\n".join("Paragraph {}: caf\u00e9 \u2014 \u2713 \U0001f680 ".format(i) + H.PROSE[:700] for i in range(40))

    def question(self, cid):
        return "Question " + cid + "?"

    def mk(self, cid, context):
        return T.card(cid, question=self.question(cid), context=context)

    def card_text(self, cid="d-9"):
        """Card cid's sections on desktop's Home."""
        blocks = self.m["desktop"].home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and H.CARD_SECTION.match(b["text"]["text"])
                 and " \u00b7 MacAgent \u00b7 " in b["text"]["text"].split("\n")[0]
                 and b["text"]["text"].split("\n")[1:2] == [self.question(cid)])
        out = []
        for b in blocks[k:]:
            if b["type"] != "section" or out and H.CARD_SECTION.match(b["text"]["text"]):
                break
            out.append(b["text"]["text"])
        return out

    def turn(self, until, most=40):
        """Rosters written and read each PART_EVERY until until() holds (at most most times)."""
        for _ in range(most):
            self.clock.m += sl.PART_EVERY
            self.clock.t += sl.PART_EVERY
            self.sync()
            if until():
                return

    def test_a_card_over_the_roster_limit_shows_whole_on_the_other_machine(self):
        T.make_space(T.MAC_SPACE, name="MacAgent", terminal="t8", cards=[self.mk("d-9", self.BIG)])
        self.sync()
        self.assertIn("comes with its machine's next rosters", " ".join(self.card_text()))
        self.turn(lambda: "Paragraph 39:" in " ".join(self.card_text()))
        shown = self.card_text()
        self.assertTrue(all(len(x) <= sl.SECTION_MAX and "\u2026" not in x for x in shown))
        self.assertIn(H.joined([sl.md_to_mrkdwn(self.BIG)]), H.joined(shown))
        self.assertNotIn("next rosters", " ".join(shown))
        puts = [r for op, r in self.m["mac"].t_prog.calls if op == "roster-put"]
        self.assertTrue(all(len(r["full"].encode()) <= sl.ROSTER_MAX for r in puts if "full" in r))
        self.assertGreater(len(puts), 3)  # it took several rosters

    def test_other_open_cards_never_starve_the_card_over_the_limit(self):
        mid = H.PROSE[:2500]
        small = [self.mk("d-{}".format(i), "Card {} context: ".format(i) + mid) for i in range(5)]
        T.make_space(T.MAC_SPACE, name="MacAgent", terminal="t8", cards=small + [self.mk("d-9", self.BIG)])
        ids = ["d-{}".format(i) for i in range(5)] + ["d-9"]

        def all_whole():
            return all("only its first line" not in " ".join(self.card_text(cid)) for cid in ids)
        self.sync()
        self.turn(all_whole)
        self.assertIn(H.joined([sl.md_to_mrkdwn(self.BIG)]), H.joined(self.card_text("d-9")))
        for i in range(5):
            self.assertIn(H.joined(["Card {} context: ".format(i) + mid]), H.joined(self.card_text("d-{}".format(i))))
        puts = [r for op, r in self.m["mac"].t_prog.calls if op == "roster-put"]
        self.assertTrue(all(len(r["full"].encode()) <= sl.ROSTER_MAX for r in puts if "full" in r))

    def test_a_card_whose_whole_will_not_come_says_only_its_first_line(self):
        T.make_space(T.MAC_SPACE, name="MacAgent", terminal="t8", cards=[self.mk("d-9", self.BIG)])
        self.sync()
        r = json.loads(self.rosters["mac"][2])  # an older machine's roster: no parts, no whole
        r.pop("parts", None)
        for c in r["cards"]:
            c.pop("of", None)
            c.pop("whole", None)
        text = json.dumps(r)
        self.rosters["mac"] = (text, self.clock.t, text)
        self.m["desktop"].parts = {}
        self.sync("desktop")
        shown = " ".join(self.card_text())
        self.assertIn("(only its first line: its machine does not send the whole card)", shown)
        self.assertNotIn("next rosters", shown)

    def test_a_card_over_parts_max_says_only_its_first_line(self):
        T.make_space(T.MAC_SPACE, name="MacAgent", terminal="t8", cards=[self.mk("d-9", self.BIG)])
        with mock.patch.object(sl, "PARTS_MAX", 2):
            self.sync()
            self.turn(lambda: False, most=3)
            shown = " ".join(self.card_text())
        self.assertIn("(only its first line: its machine does not send the whole card)", shown)
        self.assertNotIn("next rosters", shown)

    def test_a_reader_holds_at_most_parts_kept_and_says_what_it_could_not_read(self):
        small = [self.mk("d-{}".format(i), "Card {} context: ".format(i) + H.PROSE[:2500]) for i in range(3)]
        T.make_space(T.MAC_SPACE, name="MacAgent", terminal="t8", cards=small + [self.mk("d-9", self.BIG)])
        desk = self.m["desktop"]

        def held():
            return sum(len(json.dumps(v["whole"], sort_keys=True, separators=(",", ":"))) if "whole" in v
                       else sum(len(t) for t in v.get("got", {}).values())
                       for got in desk.parts.values() for v in got.values())
        bound = len(json.dumps(sl.card_whole(self.mk("d-9", self.BIG), None, [("Alpha", "a"), ("Beta", "b")]),
                               sort_keys=True, separators=(",", ":"))) + 1000
        with mock.patch.object(sl, "PARTS_KEPT", bound):
            self.sync()
            seen = []

            def done():
                seen.append(held())
                return "could not be read here" in " ".join(self.card_text("d-9"))
            self.turn(done)
        self.assertLessEqual(max(seen), bound)
        self.assertIn("(only its first line: the whole card could not be read here)", " ".join(self.card_text("d-9")))
        self.assertNotIn("only its first line", " ".join(self.card_text("d-0")))

    def test_bad_parts_are_refused(self):
        T.make_space(T.MAC_SPACE, name="MacAgent", terminal="t8", cards=[self.mk("d-9", self.BIG)])
        self.sync()
        full = json.loads(self.rosters["mac"][2])
        self.assertTrue(full["parts"])
        good = full["parts"][0]
        for bad in (dict(good, n=-1), dict(good, n=good["of"]), dict(good, of=sl.PARTS_MAX + 1), dict(good, text=3),
                    dict(good, card="../x"), dict(good, sha="z"), dict(good, text="x" * (sl.PART_BYTES + 1)), "x"):
            text = json.dumps(dict(full, parts=[bad]))
            r = sl.roster_of({"name": "mac", "value": text, "full": text, "modified": T.NOW}, T.NOW)
            self.assertEqual(r["parts"], [], bad)


class TwoMachines(T.Two):
    def test_r4_agent_and_number_routed_to_its_machine(self):
        for lst in self.m.values():
            lst.scan_cards()
        self.sync()
        got = self.dm("MacAgent c1")
        self.assertEqual(self.actors(got), ["mac"])
        self.assertEqual(got["mac"], ["c1 \u00b7 MacAgent: Which one?"])
        got = self.dm("Proj c1")
        self.assertEqual(self.actors(got), ["desktop"])

    def test_r4_agent_colon_and_a_number_form_still_relays(self):
        self.m["mac"].config["aliases"] = {"mac": T.MAC_SPACE}
        self.sync()
        for text in ("MacAgent: 12", "MacAgent: c3", "macagent: C3", "mac: 2", "MacAgent:  c1", "MacAgent:12"):
            sends = len(self.sends("t8"))
            got = self.dm(text)
            self.assertEqual((got["desktop"], got["mac"]), ([], ["Sent to MacAgent."]), text)
            self.assertEqual(len(self.sends("t8")), sends + 1, text)
        got = self.dm("Proj: c1")
        self.assertEqual((got["desktop"], got["mac"]), (["Sent to Proj."], []))

    def test_r4_a_target_spelling_no_machine_has_is_answered_once(self):
        for lst in self.m.values():
            lst.scan_cards()
        self.sync()
        for text in ("MacAgent. c1", "MacAgent, 1", "-x c1", "nosuch c1"):
            got = self.dm(text)
            self.assertEqual(self.actors(got), ["desktop"], text)
            self.assertTrue(got["desktop"][0].startswith("Not delivered"), (text, got))
            self.assertEqual(self.sends("t8"), [], text)

    def test_r3_new_primary_reading_an_old_roster(self):
        for lst in self.m.values():
            lst.scan_cards()
        self.sync()
        desk = self.m["desktop"]
        r = json.loads(self.rosters["mac"][0])
        for c in r["cards"]:
            c.pop("number", None)
            c.pop("rank", None)
        r["cards"] = [dict(r["cards"][0], id="d-8", created=T.NOW - 10, sha="1" * 12), dict(r["cards"][0], created=T.NOW - 100)]
        self.rosters["mac"] = (json.dumps(r), self.clock.t)
        self.sync("desktop")
        t = [x for x in H.texts(desk.home_view()) if " \u00b7 MacAgent \u00b7 " in x]
        self.assertEqual([x.split(" \u00b7 ")[0] for x in t], ["Card d-9", "Card d-8"], "by id, oldest first")
        self.assertEqual(self.dm("show me c1")["desktop"][:1], ["c1 \u00b7 Proj: Which one?"])


class NoFolder(unittest.TestCase):
    def test_r1_a_space_with_no_folder_here_names_the_card_by_its_id(self):
        with mock.patch.object(sl.pa_phone, "space_folder", return_value=None):
            self.assertEqual(sl.card_name_in("sp0gone", "d-wt-batch-1"), "d-wt-batch-1")



if __name__ == "__main__":
    unittest.main()

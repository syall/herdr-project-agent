"""pa-slack-live: the person's words stay their own (no re-post, 📤 on their own message, in a channel too), Home's
Start thread, push and queue cards with their buttons on Home bound to the facts shown, an Open thread per card,
minimal Home buttons, the agent's name on copy posts, copy text marked as the person's to send, status lines whole,
the scopes and each roster's code in status, answered cards leaving Home at once, and a stale full roster.

Run: python3 -m unittest -v tests/test_pa_slack_t258.py
The fakes are tests/test_pa_slack_live.py's, test_pa_slack_home.py's and test_pa_slack_gui.py's.
"""
import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_slack_live as T  # noqa: E402
import test_pa_slack_home as H  # noqa: E402
import test_pa_slack_gui as G  # noqa: E402

sl, pa, pa_phone = T.sl, T.pa, T.pa_phone
SPACE, SPACE2, MAC_SPACE, DM, CH, OWNER, NOW = T.SPACE, T.SPACE2, T.MAC_SPACE, T.DM, T.CH, T.OWNER, T.NOW
SEEN = "0123456789abcdef0123456789abcdef01234567"
SEEN2 = "fedcba9876543210fedcba9876543210fedcba98"
STARTED = "New thread with {}: write your message here, in this thread."
COPY_HEAD = "Copy and send this yourself (the app did not run it):"


def tearDownModule():
    T.tearDownModule()


def actions(blocks):
    """Every element of every actions block, and every accessory."""
    return [e for b in blocks for e in (b["elements"] if b["type"] == "actions" else
                                        [b["accessory"]] if "accessory" in b else [])]


def shown_head(d, cid, agent):
    """Card cid's head (number or id, then its agent) as json.dumps writes it in a view."""
    return json.dumps(H.card_start(d, cid) + "\u00b7 " + agent + " ")[1:-1]


class Base(H.HomeBase):
    """HomeBase (socket transport, machine "-"): Proj (SPACE) linked to CH, Other (SPACE2) unlinked; every card
    posted in CH; pa-push-main's check gives SEEN."""

    def setUp(self):
        super().setUp()
        self.push.seen = SEEN
        self.show()
        self.posted = set()

    def record(self, scopes=None):
        """Slack replies with scopes (None: no header); every ts Slack gave a post kept in self.posted."""
        api, posted = self.api, self.posted

        def call(method, token, body=None, timeout=None):
            r = api(method, token, body, timeout)
            if method == "chat.postMessage" and r.get("ok"):
                posted.add(r["ts"])
            return dict(r, _scopes=scopes) if scopes is not None else r
        self.lst.api = call
        self.lst.customize = self.lst.react = None

    def reactions(self, before=0):
        return [(b["timestamp"], b["name"]) for m, _t, b in self.api.calls[before:] if m == "reactions.add"]

    def ts(self):
        return "{:.6f}".format(self.clock.t + 1)  # the envelope's ts: its clock step is 1 s

    def runs(self):
        return [c for c in self.push.calls if c[0] == "run"]

    def no_own_post_reacted(self):
        self.assertFalse([t for t, _n in self.reactions() if t in self.posted], self.reactions())


# ---- R1: the 📤 on the person's own message, in a channel too ------------------------------------------------------

class R1Channel(Base):
    def test_r1_a_channel_message_gets_the_sent_reaction_on_itself(self):
        self.record("chat:write,reactions:write")
        before, ts = len(self.hc.sends()), self.ts()
        self.assertEqual(self.chan("hello", ts=ts), [])
        self.assertEqual(self.reactions(), [(ts, sl.SENT_EMOJI)])
        self.assertEqual(len(self.hc.sends()), before + 1)
        self.no_own_post_reacted()

    def test_r1_a_thread_reply_under_a_listener_post_reacts_on_the_reply(self):
        self.record("chat:write,reactions:write")
        root, ts = self.entry("d-1")["ts"], self.ts()
        self.chan("about this", thread_ts=root, ts=ts)
        self.assertEqual(self.reactions(), [(ts, sl.SENT_EMOJI)])
        self.assertIn("(reply in thread {}".format(root), self.hc.sends()[-1][3])

    def test_r1_others_bots_and_subtypes_get_nothing(self):
        self.record("chat:write,reactions:write")
        before = len(self.hc.sends())
        for kw in ({"user": T.OTHER_USER}, {"bot_id": "B0BOT0001"}, {"subtype": "me_message"},
                   {"app_id": "A0APP0001"}):
            with self.subTest(kw=kw):
                self.chan("hi", **kw)
        self.assertEqual((self.reactions(), len(self.hc.sends())), ([], before))

    def test_r1_a_mention_and_its_message_are_one_reaction_and_one_hand(self):
        self.record("chat:write,reactions:write")
        before, ts = len(self.hc.sends()), self.ts()
        self.chan("hi <@U0BOT0001>", ts=ts)
        self.chan("hi <@U0BOT0001>", ts=ts, type="app_mention")
        self.assertEqual((self.reactions(), len(self.hc.sends())), ([(ts, sl.SENT_EMOJI)], before + 1))

    def test_r1_without_reactions_the_channel_is_told_once(self):
        self.record("chat:write")
        self.assertEqual(self.chan("hello"), ["Sent to Proj."])
        self.assertEqual(self.api.bodies()[-1]["channel"], CH)
        self.assertIs(self.lst.react, False)
        self.lst.api = H.scoped(self.api, "chat:write")
        self.api.replies = [{"ok": False, "error": "missing_scope"}]
        self.lst.react = True
        self.assertEqual(self.chan("again"), ["Sent to Proj."])
        self.assertIs(self.lst.react, False)

    def test_r5_a_top_level_channel_message_is_the_threads_root(self):
        ts = self.ts()
        self.chan("start here", ts=ts)
        self.assertIn(", ts {})".format(ts), self.hc.sends()[-1][3])
        self.assertEqual((self.lst.state["threads"][ts]["space"], self.lst.state["threads"][ts]["channel"]), (SPACE, CH))

    def test_r1_the_dm_is_as_before(self):
        self.record("chat:write,reactions:write")
        ts = self.ts()
        self.assertEqual(self.send("Proj: hi", ts=ts), [])
        self.assertEqual(self.reactions(), [(ts, sl.SENT_EMOJI)])
        self.no_own_post_reacted()


# ---- R2: nothing is re-posted for the person -----------------------------------------------------------------------

class R2NoRepost(Base):
    def box(self, aid, value, **kw):
        before = len(self.api.calls)
        self.deliver(H.home_env(aid, value, self.at(), **kw))
        calls = [c for c in self.api.calls[before:] if c[0] == "views.open"]
        self.assertEqual(len(calls), 1, self.api.calls[before:])
        return calls[0][2]["view"]["private_metadata"]

    def refused(self, token, words="my own words"):
        self.record("chat:write,reactions:write,chat:write.customize")
        before, sends = len(self.api.calls), len(self.hc.sends())
        self.submit(token, words, "pa-message")
        posts = [b for m, _t, b in self.api.calls[before:] if m == "chat.postMessage"]
        self.assertEqual(len(posts), 1, posts)
        self.assertEqual(posts[0]["channel"], DM)
        if words.strip():
            self.assertNotIn(words, posts[0]["text"])
        self.assertNotIn("username", posts[0])
        self.assertEqual(len(self.hc.sends()), sends)
        self.assertEqual(self.reactions(before), [])
        return posts[0]["text"]

    def test_r2_an_old_message_box_posts_nothing_and_says_where_to_type(self):
        text = self.refused(self.box("home-msg", "-:" + SPACE))
        self.assertTrue(text.startswith("Not sent: type it yourself in "), text)
        self.assertIn("app_redirect?channel=" + CH, text)  # the agent's channel

    def test_r2_a_dm_box_for_an_unlinked_agent_points_at_the_dm(self):
        text = self.refused(self.box("home-msg", "-:" + SPACE2))
        self.assertTrue(text.startswith("Not sent: type it yourself in "), text)
        self.assertIn("app_redirect?", text)

    def test_r2_a_cards_box_points_at_the_cards_thread(self):
        link = self.lst.permalink(self.entry("d-r")["ts"], CH)
        text = self.refused(self.box("home-msg", self.value("d-r") + ":channel"))
        self.assertIn(link, text)

    def test_r2_a_channel_reply_box_points_at_its_thread(self):
        root = self.entry("d-1")["ts"]
        env = H.home_env("home-msg", "-:" + SPACE, self.at(), ctype="message")
        env["payload"]["container"]["message_ts"] = root
        before = len(self.api.calls)
        self.deliver(env)
        token = [c for c in self.api.calls[before:] if c[0] == "views.open"][0][2]["view"]["private_metadata"]
        self.assertIn(self.lst.permalink(root, CH), self.refused(token))

    def test_r2_empty_and_oversize_words_are_one_refusal(self):
        for words in ("", " ", "x" * 3001):
            with self.subTest(n=len(words)):
                self.refused(self.box("home-msg", "-:" + SPACE), words)

    def test_r2_no_new_post_or_view_has_the_message_box_button(self):
        self.record("chat:write")
        self.lst.cmd_link([SPACE2, T.CH2])
        sl.say(SPACE, "news", task="t-1")
        self.lst.flush_outbox()
        self.show()
        ids = [e.get("action_id") for b in self.api.bodies() for e in actions(b.get("blocks") or [])]
        ids += [e.get("action_id") for e in actions(self.lst.home_view())]
        self.assertNotIn("home-msg", ids)
        self.assertNotIn("home-open-dm", ids)


# ---- R3, R12, R14: Home rows: minimal buttons, the hint, Start thread ----------------------------------------------

class R12Rows(Base):
    def row_tail(self, name):
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and "*{}* \u00b7 ".format(name) in b["text"]["text"])
        out, card = [blocks[k]], False
        for b in blocks[k + 1:]:  # the row, then its cards (each a section and its actions), then its tail
            if b["type"] == "section":
                if not H.CARD_SECTION.match(b["text"]["text"]):
                    break
                card = True
            elif b["type"] == "actions" and card:
                card = False
            else:
                card = False
                out.append(b)
        return out

    def test_r12_a_linked_row_has_open_channel_and_start_thread_only(self):
        tail = self.row_tail("Proj")
        self.assertEqual(tail[0]["accessory"]["action_id"], "home-fold")  # the row's Hide/Show of its cards
        els = actions(tail[1:])
        self.assertEqual([e["action_id"] for e in els], ["home-chan", "home-start"])
        self.assertEqual(els[1]["value"], "-:" + SPACE)
        self.assertEqual(els[1]["text"]["text"], "Start thread")
        self.assertFalse([b for b in tail if b["type"] == "context" and "In the DM write" in b["elements"][0]["text"]])

    def test_r15_only_the_machine_has_refresh(self):
        blocks = self.lst.home_view()
        refresh = [b for b in blocks if "accessory" in b and b["accessory"]["action_id"] != "home-fold"]
        self.assertEqual([b["accessory"]["value"] for b in refresh], ["-:needs"])
        self.assertTrue(refresh[0]["block_id"].startswith("m"))

    def test_r18_an_unlinked_row_has_start_thread_and_no_dm_hint(self):
        tail = self.row_tail("Other")
        self.assertEqual([e["action_id"] for e in actions(tail)], ["home-start"])
        self.assertNotIn("In the DM write", json.dumps(tail))  # Start thread says the same

    def test_r12_a_card_has_its_options_other_and_open_thread(self):
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(H.card_start(self.d, "d-1")))
        els = blocks[k + 1]["elements"]
        self.assertEqual([e["action_id"] for e in els], ["home-opt-0", "home-opt-1", "home-other", "home-card-open"])
        self.assertEqual(els[-1]["text"]["text"], "Open thread")
        self.assertEqual(els[-1]["url"], self.lst.permalink(self.entry("d-1")["ts"], CH))

    def test_r14_start_thread_posts_a_root_under_the_agent_and_keeps_it(self):
        self.record("chat:write,chat:write.customize,reactions:write")
        publishes = len([c for c in self.api.calls if c[0] == "views.publish"])
        self.lst.state["home"] = True
        before = len(self.api.calls)
        self.press("home-start", "-:" + SPACE)
        posts = [b for m, _t, b in self.api.calls[before:] if m == "chat.postMessage"]
        self.assertEqual(len(posts), 1, posts)
        p = posts[0]
        self.assertEqual((p["channel"], p["text"], p["username"]), (CH, STARTED.format("Proj"), "Proj"))
        self.assertNotIn("thread_ts", p)
        root = [t for t, r in self.lst.state["threads"].items() if r["text"] == STARTED.format("Proj")]
        self.assertEqual(len(root), 1)
        self.assertGreater(len([c for c in self.api.calls if c[0] == "views.publish"]), publishes)
        sends, ts = len(self.hc.sends()), self.ts()
        self.chan("my own words", thread_ts=root[0], ts=ts)
        self.assertEqual(len(self.hc.sends()), sends + 1)
        self.assertIn("(reply in thread {}".format(root[0]), self.hc.sends()[-1][3])
        self.assertEqual(self.reactions(before)[-1], (ts, sl.SENT_EMOJI))
        self.no_own_post_reacted()

    def test_r14_unlinked_starts_in_the_dm_and_its_reply_is_handed(self):
        self.record("chat:write,reactions:write")
        before = len(self.api.calls)
        self.press("home-start", "-:" + SPACE2)
        p = [b for m, _t, b in self.api.calls[before:] if m == "chat.postMessage"][-1]
        self.assertEqual((p["channel"], p["text"]), (DM, STARTED.format("Other")))
        root = [t for t, r in self.lst.state["threads"].items() if r["space"] == SPACE2][-1]
        ts = self.ts()
        self.send("hello", thread_ts=root, ts=ts)
        self.assertEqual(self.hc.sends()[-1][1], "t8")
        self.assertEqual(self.reactions(before)[-1], (ts, sl.SENT_EMOJI))

    def test_r14_hostile_start_values(self):
        before = len(self.api.bodies())
        for value in ("mac:" + SPACE, "-:sp7eeeeeeeeeeee", "-:" + SPACE + ":x", "-:", "-:../x", "--help"):
            with self.subTest(value=value):
                self.press("home-start", value)
        self.assertFalse([b for b in self.api.bodies()[before:] if b["channel"] != DM])
        self.assertFalse([b for b in self.api.bodies()[before:] if b.get("text", "").startswith("New thread")])
        self.press("home-start", "-:" + SPACE, user=T.OTHER_USER)
        self.press("home-start", "-:" + SPACE, age=sl.CARD_AGE + 5)
        self.assertFalse([b for b in self.api.bodies()[before:] if b.get("text", "").startswith("New thread")])

    def test_r18_own_no_agent_row_has_the_hint_on_socket(self):
        lists = {"": [{"id": G.NO_PA, "name": "No PA"}]}
        self.lst.gui = lambda: lists
        self.lst.event_ts = "1797500001.000000"
        self.assertEqual(self.lst.app_space("No PA: hi", self.lst.rows()), (G.NO_PA, "No PA", "hi"))
        texts = [e.get("text", "") for b in self.lst.home_view() if b["type"] == "context" for e in b["elements"]]
        self.assertIn("In the DM write `No PA: &lt;text&gt;`", texts)


# ---- R4: `<name>: <text>` in the DM for a space with no Project Agent ------------------------------------------------

class R4AppSpace(T.Two):
    """As test_pa_slack_gui.Gui: desktop runs the Herdr app, whose list has NO_PA with no registry entry."""

    def setUp(self):
        super().setUp()
        self.lists = {"": [{"id": SPACE, "name": "App Proj"}, {"id": G.NO_PA, "name": "No PA"}],
                      "macbox": [{"id": MAC_SPACE, "name": "App Mac"}, {"id": G.MAC_ONLY, "name": "Mac only"}]}
        self.m["desktop"].gui = lambda: self.lists
        self.m["desktop"].roster_write_at = None
        self.sync()
        self.lst = self.m["desktop"]
        self.lst.react = True

    def test_r4_an_exact_app_space_name_waits_on_the_persons_message(self):
        env = self.envelope("No PA: hello there")
        ts = env["payload"]["event"]["ts"]
        self.both(env, only=["desktop"])
        w = self.lst.state["waiting"][-1]
        self.assertEqual((w["space"], w["root"], w["words"], w["channel"]), (G.NO_PA, ts, "hello there", DM))
        adds = [b for m, _t, b in self.lst.t_api.calls if m == "reactions.add"]
        self.assertEqual(adds, [{"channel": DM, "timestamp": ts, "name": sl.WAIT_EMOJI}])
        self.assertFalse([b for b in self.lst.t_api.bodies() if "hello there" in (b.get("text") or "")])

    def test_r4_other_spellings_do_not_wait(self):
        for text in ("no pa: x", "No  PA: x", ": x", "--x: y", "Mac only: x", "No PA:"):
            with self.subTest(text=text):
                self.both(self.envelope(text), only=["desktop"])
        self.assertEqual(self.lst.state["waiting"], [])

    def test_r4_the_wait_is_delivered_with_the_sent_reaction_on_the_persons_message(self):
        env = self.envelope("No PA: hello there")
        ts = env["payload"]["event"]["ts"]
        self.both(env, only=["desktop"])
        lst = self.lst
        sends = len(self.hc.sends())
        lst.waiting_at = None
        lst.waiting_due()
        self.assertEqual(len(self.hc.sends()), sends)  # no Project Agent yet: kept, and nothing starts one
        T.make_space(G.NO_PA, name="Fresh", terminal="t7")
        lst.rows = lambda: [r for r in sl.Listener.rows(lst) if r["space"] in (SPACE, G.NO_PA)]

        def hc(argv, timeout=30):
            if argv[0] == "get" and argv[1] == "t7":
                return 0, json.dumps({"state": "live", "labels": {"herdr.pa": G.NO_PA}, "status": {"state": "idle"}}), ""
            return self.hc(argv, timeout)
        with T.mock.patch.object(pa_phone, "call_hc", hc):
            lst.waiting_at = lst.statuses_at = None
            lst.waiting_due()
            handed = [c for c in self.hc.sends() if c[1] == "t7"]
            self.assertTrue(handed and "hello there" in " ".join(handed[-1]), self.hc.sends())
            lst.waiting_at = None
            lst.waiting_due()
            self.assertEqual([c for c in self.hc.sends() if c[1] == "t7"], handed)  # handed once
        adds = [(b["timestamp"], b["name"]) for m, _t, b in lst.t_api.calls if m == "reactions.add"]
        self.assertEqual(adds[-1], (ts, sl.SENT_EMOJI))
        self.assertEqual(lst.state["waiting"], [])

    def agent_gets(self, text, app_name, alias=None):
        row = next(r for r in self.lst.rows() if sl.running(r))
        if alias:
            self.lst.config.setdefault("aliases", {})[alias.lower()] = row["space"]
        self.lists[""][1]["name"] = app_name
        sends = len(self.hc.sends())
        self.both(self.envelope(text), only=["desktop"])
        self.assertEqual(self.lst.state["waiting"], [])
        self.assertTrue([c for c in self.hc.sends()[sends:] if c[1] == row["terminal"]], self.hc.sends()[sends:])

    def test_r4_an_agents_name_wins_over_the_same_app_space_name(self):
        name = next(r for r in self.lst.rows() if sl.running(r))["name"]
        self.agent_gets("{}: hello agent".format(name), name)

    def test_r4_an_agents_name_in_another_case_wins(self):
        name = next(r for r in self.lst.rows() if sl.running(r))["name"]
        self.agent_gets("{}: hello agent".format(name.upper()), name.upper())

    def test_r4_an_alias_wins_over_the_same_app_space_name(self):
        self.agent_gets("nopa: hello agent", "nopa", alias="nopa")


# ---- R6: an Open thread or a Post card per Home card ---------------------------------------------------------------

class R6CardLinks(Base):
    def card_els(self, cid):
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(H.card_start(self.d, cid)))
        return blocks[k + 1]["elements"]

    def test_r6_a_gone_card_gets_post_card_and_it_reposts(self):
        self.entry("d-1")["gone"] = True
        els = self.card_els("d-1")
        self.assertEqual(els[-1]["action_id"], "home-card-post")
        self.assertSame((els[-1]["text"]["text"], els[-1]["value"]), ("Post card", self.value("d-1")))
        before = len(self.api.bodies())
        self.press("home-card-post", self.value("d-1"))
        posted = self.api.bodies()[before:]
        self.assertTrue([b for b in posted if b["channel"] == CH and b["text"].startswith(H.card_start(self.d, "d-1"))], posted)
        self.assertFalse(self.entry("d-1")["gone"])
        self.assertEqual(self.card_els("d-1")[-1]["action_id"], "home-card-open")

    def test_r6_post_card_hostile_values(self):
        before = len(self.api.bodies())
        stale = "-:{}:d-1:{}".format(SPACE, "0" * 12)
        for value in (stale, "mac:{}:d-1:{}".format(SPACE, T.sha(T.card_text())[:12]), "-:{}:d-zz:{}".format(SPACE, "0" * 12),
                      "-:{}:../d-1:{}".format(SPACE, "0" * 12)):
            with self.subTest(value=value):
                self.press("home-card-post", value)
        self.assertFalse([b for b in self.api.bodies()[before:] if b["channel"] == CH])

    def test_r6_twenty_two_options_fit_one_block(self):
        c = T.card("d-big", options=[{"label": "o{}".format(i)} for i in range(sl.HOME_BUTTONS)])
        pa.write_json(os.path.join(self.d, "decisions", "d-big.json"), c)
        self.show()
        els = self.card_els("d-big")
        self.assertLessEqual(len(els), 25)
        self.assertEqual(els[-1]["action_id"], "home-card-open")

    def test_r6_a_roster_link_must_be_slacks(self):
        r = {"v": 1, "machine": "mac", "host": "mac.example", "home": 1,
             "agents": [{"name": "MacAgent", "aliases": [], "channel": None, "space": MAC_SPACE}],
             "cards": [{"agent": "MacAgent", "space": MAC_SPACE, "id": "d-9", "q": "Q", "created": None,
                        "sha": "0" * 12, "opts": ["Yes"], "link": link} for link in
                       ("https://acme.slack.com/archives/C0CHAN0001/p1797500000000100", "javascript:alert(1)",
                        "https://evil.example/archives/C0CHAN0001/p1", "https://acme.slack.com/archives/C1/p1" + "0" * 3000)]}
        got = sl.roster_of({"name": "mac", "value": json.dumps(r), "modified": NOW}, NOW)
        self.assertEqual([c.get("link") for c in got["cards"]],
                         ["https://acme.slack.com/archives/C0CHAN0001/p1797500000000100", None, None, None])


# ---- R7: push and queue cards with their buttons on Home, bound to what was shown ---------------------------------

class R7Push(Base):
    def push_value(self, seen12=None, cid="d-p"):
        v = self.value(cid)
        return v + ":" + (SEEN[:12] if seen12 is None else seen12)

    def test_r7_section_carries_opts_facts_and_seen12(self):
        c = next(c for c in self.lst.section()["cards"] if c["id"] == "d-p")
        self.assertEqual(c["opts"], ["Push", "Not now"])
        self.assertEqual(c["seen12"], SEEN[:12])
        self.assertTrue(c["facts"] and len(c["facts"]) <= 8 and all(len(x) <= sl.FACT_MAX and "\n" not in x for x in c["facts"]))

    def test_r7_home_shows_the_facts_and_values_carry_seen12(self):
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(H.card_start(self.d, "d-p")))
        self.assertIn("Ready to push.", blocks[k]["text"]["text"])
        els = blocks[k + 1]["elements"]
        self.assertEqual([e["action_id"] for e in els][:3], ["home-opt-0", "home-opt-1", "home-other"])
        self.assertSame(els[0]["value"], self.push_value())
        other = next(e for e in actions(blocks) if e["action_id"] == "home-opt-0" and ":d-1:" in e.get("value", ""))
        self.assertSame(other["value"], self.value("d-1"))  # other cards keep four fields

    def test_r7_push_with_the_shown_seen_runs_once(self):
        self.press("home-opt-0", self.push_value())
        runs = self.runs()
        self.assertEqual(len(runs), 1, self.push.calls)
        self.assertEqual(runs[0], pa_phone.run_argv("d-p", "Push", SPACE, SEEN, None))

    def test_r7_not_now_needs_no_seen(self):
        self.press("home-opt-1", self.value("d-p"))
        self.assertEqual(self.runs(), [pa_phone.run_argv("d-p", "Not now", SPACE, None, None)])

    def test_r7_hostile_values_run_nothing(self):
        bad = [self.value("d-p"), self.push_value("0" * 12), self.push_value("zzzzzzzzzzzz"), self.push_value(SEEN[:12].upper()),
               self.push_value(SEEN[:11]), self.push_value(SEEN[:13]), self.push_value() + ":x",
               self.push_value(SEEN2[:12])]
        for value in bad:
            with self.subTest(value=value):
                self.press("home-opt-0", value)
        self.assertEqual(self.runs(), [])
        self.unchanged("d-p")

    def test_r7_a_stale_sha_a_gone_card_or_another_member_run_nothing(self):
        stale = "-:{}:d-p:{}:{}".format(SPACE, "0" * 12, SEEN[:12])
        self.press("home-opt-0", stale)
        self.press("home-opt-0", self.push_value(), user=T.OTHER_USER)
        del self.lst.state["cards"][SPACE + "/d-p"]
        self.press("home-opt-0", self.push_value())
        self.assertEqual(self.runs(), [])

    def test_r7_a_changed_check_is_refused_and_shown_again(self):
        self.push.seen = SEEN2
        before = len(self.api.updates())
        got = self.press("home-opt-0", self.push_value())
        self.assertEqual(self.runs(), [])
        self.assertTrue(any("changed" in x for x in got), got)
        self.assertGreater(len(self.api.updates()), before)  # show_again re-rendered it

    def test_r7_an_untracked_push_card_has_no_buttons(self):
        del self.lst.state["cards"][SPACE + "/d-p"]
        c = next(c for c in self.lst.section()["cards"] if c["id"] == "d-p")
        self.assertIsNone(c["opts"])

    def roster_card(self, **kw):
        c = {"agent": "MacAgent", "space": MAC_SPACE, "id": "d-9", "q": "Push?", "created": None, "sha": "0" * 12,
             "opts": ["Push", "Not now"], "facts": ["Ready to push."], "seen12": SEEN[:12]}
        c.update(kw)
        for k in [k for k, v in c.items() if v is KEEP_OUT]:
            del c[k]
        r = {"v": 1, "machine": "mac", "host": "mac.example", "home": 1,
             "agents": [{"name": "MacAgent", "aliases": [], "channel": None, "space": MAC_SPACE}], "cards": [c]}
        got = sl.roster_of({"name": "mac", "value": json.dumps(r), "modified": NOW}, NOW)["cards"]
        return got[0] if got else None

    def test_r7_roster_facts_and_seen12(self):
        good = self.roster_card()
        self.assertEqual((good["opts"], good["facts"], good["seen12"]), (["Push", "Not now"], ["Ready to push."], SEEN[:12]))
        for kw in ({"facts": KEEP_OUT}, {"facts": ["x"] * 9}, {"facts": ["x" * (sl.FACT_MAX + 1)]}, {"facts": ["a\nb"]},
                   {"facts": "x"}, {"facts": [3]}):
            with self.subTest(kw=list(kw)):
                got = self.roster_card(**kw)
                self.assertTrue(got is None or got["opts"] is None, got)
        self.assertIsNone(self.roster_card(seen12="XYZ").get("seen12"))

    def test_r7_a_long_check_line_shows_whole_on_home(self):
        why = " ".join("Reason {} the remote moved on.".format(i) for i in range(40))
        push = self.push

        def check_refuses(argv, timeout):
            code, out, said = push(argv, timeout)
            return (code, dict(out, ok=False, refusal={"check": "C9", "message": why}), said) if argv[0] == "check" \
                else (code, out, said)
        self.lst.push_tool = check_refuses
        self.show()
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(H.card_start(self.d, "d-p")))
        unit = []
        for b in blocks[k:]:
            if b["type"] != "section" or unit and H.CARD_SECTION.match(b["text"]["text"]):
                break
            unit.append(b["text"]["text"])
        self.assertIn("Push is not possible now: " + why, H.joined(unit))
        self.assertTrue(all("\u2026" not in x and len(x) <= sl.SECTION_MAX for x in unit), unit)
        self.assertSame(blocks[k + len(unit)]["elements"][0]["value"], self.push_value())  # still bound to what it shows

    def test_r7_escaped_facts_too_long_drop_the_options_not_the_limit(self):
        facts = ["<&>" * 50] * 8
        self.assertTrue(sl.facts_ok(facts))
        self.lst.state["cards"][SPACE + "/d-p"]["facts"] = facts
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(H.card_start(self.d, "d-p")))
        self.assertLessEqual(len(blocks[k]["text"]["text"]), sl.SECTION_MAX)
        self.assertTrue(all(len(b["text"]["text"]) <= sl.SECTION_MAX for b in blocks if b["type"] == "section"))
        els = blocks[k + 1]["elements"] if blocks[k + 1]["type"] == "actions" else []
        self.assertFalse([e for e in els if e["action_id"].startswith("home-opt-") or e["action_id"] == "home-other"], els)

    def test_r7_facts_that_fit_keep_their_options(self):
        facts = ["<&>" * 20] * 8  # 960 characters escaped
        self.lst.state["cards"][SPACE + "/d-p"]["facts"] = facts
        blocks = self.lst.home_view()
        k = next(k for k, b in enumerate(blocks) if b["type"] == "section" and b["text"]["text"].startswith(H.card_start(self.d, "d-p")))
        self.assertIn(sl.escape("<&>" * 20), blocks[k]["text"]["text"])
        self.assertEqual([e["action_id"] for e in blocks[k + 1]["elements"]][:3], ["home-opt-0", "home-opt-1", "home-other"])


KEEP_OUT = object()


# ---- R8, R13: the agent's name on copy posts; copy text marked as the person's to send ----------------------------

class R8Copy(Base):
    def test_r13_card_copy_text_is_marked_and_under_the_agent(self):
        c = T.card("d-c", copy="link Herdr", options=[{"label": "Done"}])
        pa.write_json(os.path.join(self.d, "decisions", "d-c.json"), c)
        self.lst.customize, self.lst.react = True, False
        ts = self.lst.repost(SPACE, "d-c", DM)
        thread = [b for b in self.api.bodies() if b.get("thread_ts") == ts]
        self.assertEqual([b["text"] for b in thread], [COPY_HEAD, "link Herdr"])
        self.assertEqual([b.get("username") for b in thread], ["Proj", "Proj"])
        self.assertIs(thread[1].get("mrkdwn"), False)

    def test_r8_say_copy_carries_the_sender_and_falls_back_once(self):
        self.lst.customize, self.lst.react = True, False
        sl.say(SPACE, "pa-x --flag", copy=True)
        self.lst.flush_outbox()
        copies = [b for b in self.api.bodies() if b.get("text") in ("pa-x --flag", COPY_HEAD)]
        self.assertEqual([b.get("username") for b in copies], ["Proj", "Proj"])
        self.api.replies = [{"ok": False, "error": "missing_scope"}]
        before = len(self.api.bodies())
        sl.say(SPACE, "pa-y", copy=True)
        self.lst.flush_outbox()
        got = self.api.bodies()[before:]
        self.assertEqual(got[0].get("username"), "Proj")
        self.assertNotIn("username", got[1])
        self.assertEqual(got[0]["text"], got[1]["text"])
        self.assertEqual(got[-1]["text"], "pa-y")

    def test_r8_without_the_scope_one_post_under_the_app(self):
        self.lst.customize, self.lst.react = False, False
        before = len(self.api.bodies())
        sl.say(SPACE, "pa-z", copy=True)
        self.lst.flush_outbox()
        got = self.api.bodies()[before:]
        self.assertEqual([b["text"] for b in got], [COPY_HEAD, "pa-z"])
        self.assertFalse([b for b in got if "username" in b])


# ---- R9: status lines whole; scopes and each roster's code in status ------------------------------------------------

class R9Status(T.Two):
    def test_r9_a_long_line_survives_store_roster_and_home(self):
        mac = self.m["mac"]
        text = "word " * 560  # 2800 characters
        sl.say(MAC_SPACE, text.strip(), status=True)
        mac.flush_outbox()
        self.assertEqual(mac.state["lines"][MAC_SPACE]["text"], text.strip())
        mac.roster_write_at = None
        self.sync()
        a = next(a for a in self.m["desktop"].others()["mac"]["agents"] if a["name"] == "MacAgent")
        self.assertEqual(a["line"]["text"], text.strip())
        shown = [x for x in H.texts(self.m["desktop"].home_view()) if x.startswith("Status ")]
        self.assertTrue(any(x.endswith(text.strip()) for x in shown), [len(x) for x in shown])

    def test_r9_a_cut_line_at_store(self):
        mac = self.m["mac"]
        sl.say(MAC_SPACE, "y" * sl.SAY_MAX, status=True)
        mac.flush_outbox()
        line = mac.state["lines"][MAC_SPACE]["text"]
        self.assertEqual(line, "y" * sl.SAY_MAX)  # kept whole

    def test_r9_scopes_in_status(self):
        lst = self.m["desktop"]
        lst.api = H.scoped(lst.t_api, "chat:write,chat:write.customize")
        lst.customize = lst.react = None
        lst.scopes()
        lst.save_status()
        self.assertEqual((lst.status["customize"], lst.status["react"]), (True, False))
        self.assertIn("scopes: customize yes, reactions no", sl.status_lines(NOW))
        lst.customize = lst.react = None
        lst.save_status()
        self.assertIn("scopes: customize unknown, reactions unknown", sl.status_lines(NOW))

    def test_r9_each_rosters_code(self):
        want = hashlib.sha1(open(sl.__file__, "rb").read()).hexdigest()[:12]
        self.assertEqual(json.loads(self.rosters["mac"][0])["code"], want)
        desk = self.m["desktop"]
        self.assertEqual(desk.status["rosters"][0]["code"], want)
        desk.save_status()
        line = next(x for x in sl.status_lines(NOW) if x.startswith("mac (host"))
        self.assertIn("code " + want, line)
        self.assertNotIn("(other code)", line)
        for code, word in (("abcdefabcdef", "(other code)"), (None, "older"), ("XYZ", "older"), ("abc", "older")):
            with self.subTest(code=code):
                r = json.loads(self.rosters["mac"][0])
                r.pop("at", None)
                if code is None:
                    r.pop("code")
                else:
                    r["code"] = code
                self.rosters["mac"] = (json.dumps(r), self.clock.t)
                self.sync("desktop")
                desk.save_status()
                line = next(x for x in sl.status_lines(NOW) if x.startswith("mac (host"))
                self.assertIn(word, line)


# ---- R10: an answered card leaves Home at once ---------------------------------------------------------------------

class R10Answered(T.Two):
    def test_r10_the_owner_writes_its_roster_in_the_same_pass(self):
        mac = self.m["mac"]
        row = next(r for r in mac.rows() if r["space"] == MAC_SPACE)
        entry = next(e for e in row["cards"] if e["id"] == "d-9")
        mac.answer(row, entry, "Alpha", None, None)
        puts = len([1 for op, _r in mac.t_prog.calls if op == "roster-put"])
        mac.roster_due()
        self.assertEqual(len([1 for op, _r in mac.t_prog.calls if op == "roster-put"]), puts + 1)
        self.assertNotIn("d-9", [c["id"] for c in json.loads(self.rosters["mac"][0])["cards"]])

    def test_r10_the_primary_reads_again_soon_after_a_click_it_does_not_own(self):
        desk = self.m["desktop"]
        self.sync()
        value = "mac:{}:d-9:{}".format(MAC_SPACE, "0" * 12)
        env = H.home_env("home-opt-0", value, self.clock.t)
        self.both(env, only=["desktop"])
        lists = len([1 for op, _r in desk.t_prog.calls if op == "roster-list"])
        self.clock.m += sl.ROSTER_SOON
        desk.roster_check_at = None
        desk.roster_due()
        self.assertEqual(len([1 for op, _r in desk.t_prog.calls if op == "roster-list"]), lists + 1)

    def test_r10_the_primary_republishes_after_its_own_answer(self):
        desk = self.m["desktop"]
        desk.state["home"] = True
        desk.home_due(force=True)
        row = next(r for r in desk.rows() if r["space"] == SPACE)
        entry = next(e for e in row["cards"] if e["id"] == "d-1")
        before = len([c for c in desk.t_api.calls if c[0] == "views.publish"])
        desk.answer(row, entry, "Alpha", None, None)
        pubs = [c for c in desk.t_api.calls if c[0] == "views.publish"][before:]
        self.assertEqual(len(pubs), 1)
        self.assertNotIn(shown_head(self.d1, "d-1", "Proj"), json.dumps(pubs[0][2]))


# ---- R11: Open channel whichever machine links it; a stale stored full is not read -------------------------------

class R11Rosters(T.Two):
    def test_r11_the_other_machines_channel_shows_open_channel(self):
        mac = self.m["mac"]
        mac.config["channels"] = {MAC_SPACE: CH}
        mac.roster_write_at = None
        self.sync()
        els = actions(self.m["desktop"].home_view())
        self.assertIn(("home-chan", sl.channel_link(CH, T.TEAM)), [(e["action_id"], e.get("url")) for e in els])

    def entry(self, head_at, full_at, full_cards):
        base = {"v": 1, "machine": "mac", "host": "mac.example", "home": 1,
                "agents": [{"name": "MacAgent", "aliases": [], "channel": None, "space": MAC_SPACE}], "cards": []}
        head = dict(base, **({"at": head_at} if head_at is not None else {}))
        full = dict(base, cards=full_cards, **({"at": full_at} if full_at is not None else {}))
        return {"name": "mac", "value": json.dumps(head), "full": json.dumps(full), "modified": NOW}

    def test_r11_a_full_older_than_the_head_is_not_read(self):
        c = [{"agent": "MacAgent", "space": MAC_SPACE, "id": "d-9", "q": "Q", "created": None, "sha": "0" * 12, "opts": None}]
        self.assertEqual(sl.roster_of(self.entry(NOW, NOW - 60, c), NOW)["cards"], [])
        self.assertEqual(len(sl.roster_of(self.entry(NOW, NOW, c), NOW)["cards"]), 1)
        self.assertEqual(len(sl.roster_of(self.entry(None, None, c), NOW)["cards"]), 1)  # older code: full first
        self.assertEqual(len(sl.roster_of(self.entry(NOW, None, c), NOW)["cards"]), 0)

    def test_r11_the_stamp_never_forces_a_write(self):
        mac = self.m["mac"]
        puts = len([1 for op, _r in mac.t_prog.calls if op == "roster-put"])
        for _ in range(3):
            self.clock.m += sl.SCAN_EVERY
            self.clock.t += sl.SCAN_EVERY
            mac.roster_due()
        self.assertEqual(len([1 for op, _r in mac.t_prog.calls if op == "roster-put"]), puts)
        self.assertTrue(sl.is_number(json.loads(self.rosters["mac"][0])["at"]))


# ---- R10: Home's cards follow decisions/ on both machines with no Refresh ------------------------------------------

class R10Follow(T.Two):
    """Both listeners run their work passes as the worker does (one every second of the clocks); desktop, the
    primary, publishes Home. A card changes in decisions/ outside Slack (the panel, a withdraw, a new card)."""

    def setUp(self):
        super().setUp()
        for lst in self.m.values():
            lst.state["home"] = True
            lst.roster_write_at = lst.roster_read_at = lst.roster_check_at = None  # sync() left them in the future
        self.passes(3)

    def passes(self, seconds):
        for _ in range(int(seconds)):
            self.clock.m += 1
            self.clock.t += 1
            for lst in self.m.values():
                lst.work(None)

    def published(self):
        pubs = [b for m, _t, b in self.m["desktop"].t_api.calls if m == "views.publish"]
        return json.dumps(pubs[-1]["view"]) if pubs else ""

    def until(self, test, most):
        for k in range(most):
            if test(self.published()):
                return k
            self.passes(1)
        self.fail("not within {} s: {}".format(most, self.published()[:300]))

    def head(self, cid):
        """How the published view shows card cid's head: Proj's d-* on desktop, MacAgent's d-9 and d-10 on mac."""
        return shown_head(self.d1, cid, "Proj") if cid == "d-1" else shown_head(self.d2, cid, "MacAgent")

    def card_file(self, d, cid, **kw):
        p = os.path.join(d, "decisions", cid + ".json")
        c = json.load(open(p)) if os.path.exists(p) else T.card(cid)
        c.update(kw)
        pa.write_json(p, c)

    def test_r10_the_other_machines_answered_withdrawn_and_new_cards_follow(self):
        self.assertIn(self.head("d-9"), self.published())
        self.card_file(self.d2, "d-9", status="answered", answer="Alpha")
        self.until(lambda v: self.head("d-9") not in v, sl.ROSTER_READ_EVERY + 2 * sl.SCAN_EVERY + 2)
        self.card_file(self.d2, "d-10", created="2026-12-17T12:00:00Z")
        self.until(lambda v: self.head("d-10") in v, sl.ROSTER_READ_EVERY + 2 * sl.SCAN_EVERY + 2)
        self.card_file(self.d2, "d-10", status="withdrawn")
        self.until(lambda v: self.head("d-10") not in v, sl.ROSTER_READ_EVERY + 2 * sl.SCAN_EVERY + 2)

    def test_r11_a_store_that_keeps_an_older_full_does_not_keep_the_card(self):
        prog, kept = self.m["mac"].t_prog, {}
        real = prog.__call__

        def keeping(op, request):  # a put whose full is refused or not sent leaves the older full in place
            before = self.rosters.get("mac")
            got = real(op, request)
            if op == "roster-put" and before and len(before) > 2 and len(self.rosters["mac"]) == 2:
                self.rosters["mac"] += (before[2],)
                kept["n"] = kept.get("n", 0) + 1
            return got
        self.m["mac"].program = keeping
        self.m["mac"].config["channels"] = {MAC_SPACE: CH}
        self.m["mac"].roster_write_at = None
        self.passes(1)
        r = json.loads(self.rosters["mac"][0])
        self.rosters["mac"] = (self.rosters["mac"][0], self.rosters["mac"][1], json.dumps(dict(r, at=r["at"] - 1)))
        prog.full_error = "TooLarge"
        self.card_file(self.d2, "d-9", status="answered", answer="Alpha")
        self.until(lambda v: self.head("d-9") not in v, sl.ROSTER_READ_EVERY + 2 * sl.SCAN_EVERY + 2)
        self.assertTrue(kept)
        self.assertIn(json.dumps(sl.channel_link(CH, T.TEAM))[1:-1], self.published())

    def test_r10_the_primarys_own_cards_follow_within_a_scan(self):
        self.assertIn(self.head("d-1"), self.published())
        self.card_file(self.d1, "d-1", status="answered", answer="Alpha")
        self.until(lambda v: self.head("d-1") not in v, sl.SCAN_EVERY + 2)


class R19TopOpenDm(Base):
    """One Open DM, Home's very first block, above every machine."""

    def setUp(self):
        super().setUp()
        self.lst.state["app"] = H.APP
        self.lst.config["team"] = T.TEAM

    def dms(self, blocks):
        return [e for e in actions(blocks) if e["action_id"] == "home-open-dm"]

    def test_r19_it_is_first_once_and_links_to_the_dm(self):
        blocks = self.lst.home_view()
        self.assertEqual(blocks[0]["type"], "actions")
        self.assertEqual([(e["text"]["text"], e["url"]) for e in blocks[0]["elements"]],
                         [("Open DM", "slack://app?team={}&id={}&tab=messages".format(T.TEAM, H.APP))])
        self.assertEqual(len(self.dms(blocks)), 1)
        self.assertTrue(blocks[1].get("block_id", "").startswith("m"), blocks[1])  # then the first machine's title
        self.lst.home_native = False
        self.assertEqual(self.dms(self.lst.home_view())[0]["url"],
                         "https://slack.com/app_redirect?app={}&team={}".format(H.APP, T.TEAM))

    def test_r19_no_app_or_team_no_button(self):
        for app, team in ((None, T.TEAM), ("A0ABC/../x", T.TEAM), (H.APP, None), (H.APP, "T12&x=1")):
            with self.subTest(app=app, team=team):
                self.lst.state["app"], self.lst.config["team"] = app, team
                blocks = self.lst.home_view()
                self.assertEqual(self.dms(blocks), [])
                self.assertTrue(blocks[0].get("block_id", "").startswith("m"), blocks[0])

    def test_r19_home_keeps_slacks_block_limit(self):
        sec = {"agents": [{"name": "a{}".format(k), "status": "running", "emoji": None} for k in range(40)],
               "cards": [{"agent": "a1", "id": "c-{}".format(k), "q": "q", "created": NOW - k, "sha": "0" * 12,
                          "opts": ["x"]} for k in range(60)]}
        self.lst.section = lambda: sec
        blocks = self.lst.home_view()
        self.assertLessEqual(len(blocks), sl.HOME_BLOCKS)
        self.assertGreaterEqual(len(blocks), sl.HOME_BLOCKS - 2)  # filled but for less than the smallest unit
        self.assertEqual(len(self.dms(blocks)), 1)
        self.assertEqual(blocks[0]["elements"][0]["action_id"], "home-open-dm")
        self.assertTrue(H.texts(blocks)[-1].endswith("more not shown: send `agents all` or `cards` in the DM"))

    def test_r19_its_click_does_nothing(self):
        before, sends = len(self.api.calls), len(self.hc.sends())
        self.assertEqual(self.press("home-open-dm", None), [])
        self.assertEqual((self.api.calls[before:], len(self.hc.sends())), ([], sends))


class R20New(Base):
    """The DM command new: a menu of the running agents; a pick does what that agent's Start thread does."""

    def setUp(self):
        super().setUp()
        self.menus = []  # (body, ts Slack gave it) of each menu post
        api = self.api

        def call(method, token, body=None, timeout=None):
            r = api(method, token, body, timeout)
            if method == "chat.postMessage" and r.get("ok") and "new-pick" in json.dumps(body.get("blocks") or []):
                self.menus.append((body, r["ts"]))
            return r
        self.lst.api = call

    def options(self, body):
        sel = [e for b in body["blocks"] if b["type"] == "actions" for e in b["elements"]]
        self.assertEqual([(e["type"], e["action_id"]) for e in sel], [("static_select", "new-pick")])
        return [(o["text"]["text"], o["value"]) for o in sel[0]["options"]]

    def new(self):
        n = len(self.menus)
        self.send("new")
        self.assertEqual(len(self.menus), n + 1)
        return self.menus[-1]

    def pick(self, value, ts, channel=DM, at=None, ctype="message", **extra):
        a = dict({"type": "static_select", "action_id": "new-pick", "block_id": "new",
                  "selected_option": {"text": {"type": "plain_text", "text": "x"}, "value": value},
                  "action_ts": "{:.6f}".format(at or self.clock.t)}, **extra)
        p = {"type": "block_actions", "user": {"id": OWNER, "team_id": T.TEAM}, "team": {"id": T.TEAM},
             "enterprise": {"id": T.ENT}, "channel": {"id": channel}, "trigger_id": "trig-new",
             "container": {"type": ctype, "channel_id": channel, "message_ts": ts}, "message": {"ts": ts},
             "actions": [a]}
        self.n += 1
        return self.deliver({"envelope_id": "new-{}".format(self.n), "type": "interactive", "payload": p})

    def stop(self, space):
        real = self.lst.rows
        self.lst.rows = lambda: [dict(r, status="stopped") if r["space"] == space else r for r in real()]

    def test_r20_new_posts_a_menu_of_the_running_agents_with_start_threads_values(self):
        body, _ts = self.new()
        self.assertEqual(body["channel"], DM)
        self.assertEqual(body["text"], "Start a thread with\u2026")
        self.assertEqual(sorted(self.options(body)), [("Other", "-:" + SPACE2), ("Proj", "-:" + SPACE)])
        starts = sorted(e["value"] for e in actions(self.lst.home_view()) if e["action_id"] == "home-start")
        self.assertEqual(sorted(v for _n, v in self.options(body)), starts)
        self.assertFalse([e for e in actions(self.lst.home_view()) if e["action_id"] == "new-pick"])  # not on Home
        self.assertIn("\nnew  ", sl.HELP)

    def test_r20_new_with_more_words_is_not_the_command(self):
        for text in ("new thread", "new Proj", "new: hi", "renew", "news"):
            with self.subTest(text=text):
                self.send(text)
        self.assertEqual(self.menus, [])

    def test_r20_a_stopped_agent_is_not_offered_and_none_running_is_told(self):
        self.stop(SPACE2)
        self.assertEqual(self.options(self.new()[0]), [("Proj", "-:" + SPACE)])
        self.stop(SPACE)
        self.assertEqual(self.send("new"), ["No agent is running."])

    def test_r20_a_pick_starts_the_thread_and_the_menu_says_who_once(self):
        _body, ts = self.new()
        before = len(self.api.calls)
        self.assertEqual(self.pick("-:" + SPACE2, ts), [STARTED.format("Other")])
        posts = [b for m, _t, b in self.api.calls[before:] if m == "chat.postMessage"]
        self.assertEqual([(b["channel"], b["text"]) for b in posts], [(DM, STARTED.format("Other"))])
        self.assertNotIn("thread_ts", posts[0])
        updates = [b for m, _t, b in self.api.calls[before:] if m == "chat.update"]
        self.assertEqual([(b["channel"], b["ts"], b["text"], b["blocks"]) for b in updates],
                         [(DM, ts, "Started a thread with Other.", [])])
        root = [t for t, r in self.lst.state["threads"].items() if r["space"] == SPACE2][-1]
        self.send("hello", thread_ts=root)
        self.assertEqual(self.hc.sends()[-1][1], "t8")
        self.assertEqual(self.pick("-:" + SPACE, ts), ["Not started: that menu was used; send new again."])

    def test_r20_a_pick_after_the_agent_stopped_is_start_threads_refusal(self):
        _body, ts = self.new()
        self.stop(SPACE2)
        before = len(self.api.calls)
        self.assertEqual(self.pick("-:" + SPACE2, ts), ["Not started: Other is stopped."])
        self.assertEqual(self.press("home-start", "-:" + SPACE2), ["Not started: Other is stopped."])
        self.assertFalse([b for m, _t, b in self.api.calls[before:] if m == "chat.update"
                          or m == "chat.postMessage" and b["text"].startswith("New thread with")])

    def test_r20_forged_or_odd_picks_start_nothing(self):
        _body, ts = self.new()
        before, sends = len(self.api.bodies()), len(self.hc.sends())
        for value in ("mac:" + SPACE, "-:Proj", "-:../x", "-:" + SPACE + ":x", "-:", "", "-:" + SPACE.upper(),
                      " -:" + SPACE, "-:" + SPACE + "\n"):
            with self.subTest(value=value):
                self.assertEqual(self.pick(value, ts), [])
        for kw in ({"selected_option": None}, {"selected_option": {"value": 3}}, {"selected_option": "-:" + SPACE},
                   {"type": "button"}, {"channel": CH}, {"ctype": "view"}):
            with self.subTest(kw=kw):
                self.assertEqual(self.pick("-:" + SPACE, ts, **kw), [])
        self.assertEqual(self.pick("-:" + SPACE, "x"), [])
        self.assertEqual(self.api.bodies()[before:], [])
        self.assertEqual(len(self.hc.sends()), sends)
        self.assertEqual(self.pick("-:sp3cccccccccccc", ts), ["Not done: no agent is named sp3cccccccccccc."])
        late = self.pick("-:" + SPACE, ts, at=self.clock.t - 200)
        self.assertTrue(late and late[0].startswith("Not acted on: the click is from "), late)
        self.assertFalse([b for b in self.api.bodies()[before:] if b["text"].startswith("New thread with")])

    def test_r20_at_most_100_options(self):
        self.lst.rows = lambda: [{"name": "a{:03d}".format(k), "space": "sp{:013x}".format(k), "status": "running",
                                  "terminal": "t9"} for k in range(150)]
        options = self.options(self.new()[0])
        self.assertEqual(len(options), 100)
        self.assertEqual(len({v for _n, v in options}), 100)
        self.assertTrue(all(len(n) <= 75 for n, _v in options))

    def test_r20_two_agents_named_alike_are_told_apart(self):
        real = self.lst.rows
        self.lst.rows = lambda: [dict(r, name="Twin") for r in real()]
        names = [n for n, _v in self.options(self.new()[0])]
        self.assertEqual(len(set(names)), 2, names)
        self.assertTrue(all(n.startswith("Twin \u00b7 ") for n in names), names)

    def test_r20_a_used_menu_stays_used_after_a_restart(self):
        _body, ts = self.new()
        self.assertEqual(self.pick("-:" + SPACE2, ts), [STARTED.format("Other")])
        self.lst.save_state()
        self.lst = self.listener(state=sl.read_state())
        threads = dict(self.lst.state["threads"])
        self.assertEqual(self.pick("-:" + SPACE, ts), ["Not started: that menu was used; send new again."])
        self.assertEqual(self.lst.state["threads"], threads)


class R20NewTwo(T.Two):
    def test_r20_the_menu_lists_both_machines_and_only_the_owner_acts_on_a_pick(self):
        got = self.dm("new")
        self.assertEqual(got, {"desktop": ["Start a thread with\u2026"], "mac": []})  # the primary answers
        body = [b for b in self.m["desktop"].t_api.bodies() if b.get("blocks") and "new-pick" in json.dumps(b["blocks"])][-1]
        sel = [e for b in body["blocks"] if b["type"] == "actions" for e in b["elements"]][0]
        self.assertEqual(sorted((o["text"]["text"], o["value"]) for o in sel["options"]),
                         [("MacAgent", "mac:" + MAC_SPACE), ("Proj", "desktop:" + SPACE)])
        a = {"type": "static_select", "action_id": "new-pick", "block_id": "new", "action_ts": "{:.6f}".format(self.clock.t),
             "selected_option": {"text": {"type": "plain_text", "text": "MacAgent"}, "value": "mac:" + MAC_SPACE}}
        p = {"type": "block_actions", "user": {"id": OWNER, "team_id": T.TEAM}, "team": {"id": T.TEAM},
             "enterprise": {"id": T.ENT}, "channel": {"id": DM}, "trigger_id": "trig-new2", "actions": [a],
             "container": {"type": "message", "channel_id": DM, "message_ts": "1797500000.000100"}}
        got = self.both({"envelope_id": "new-two", "type": "interactive", "payload": p})
        self.assertEqual(got, {"desktop": [], "mac": [STARTED.format("MacAgent")]})


class R17Hashtag(T.Inbox):
    """link <agent> #channel: Slack's channel mention gives the id; a plain #name is told how to pick it."""

    def test_r17_a_mention_with_a_label_links_its_channel(self):
        got = self.send("link Proj <#{}|proj-room>".format(T.CH2))
        self.assertEqual(got[-1], "Linked Proj to {}.".format(T.CH2))
        self.assertEqual(sl.read_config()["channels"], {SPACE: T.CH2})

    def test_r17_a_mention_without_a_label_links_its_channel(self):
        self.assertEqual(self.send("link Proj <#{}>".format(T.CH3))[-1], "Linked Proj to {}.".format(T.CH3))
        self.assertEqual(sl.read_config()["channels"], {SPACE: T.CH3})

    def test_r17_a_mention_with_an_empty_label_links_its_channel(self):
        self.assertEqual(self.send("link Proj <#{}|>".format(T.CH2))[-1], "Linked Proj to {}.".format(T.CH2))

    def test_r17_a_mention_of_the_dm_or_a_malformed_one_links_nothing(self):
        before = self.config_bytes()
        for value in ("<#{}>".format(DM), "<#{}|dm>".format(DM), "<#c0chan0002>", "<#C0CHAN0002", "<#C0CHAN0002|x",
                      "<#>", "<#|x>", "<#C0CHAN0002|a|b>", "<#C0CHAN0002>x", "x<#C0CHAN0002>", "<#C123>",
                      "<#C0CHAN0002/../x>", "<#U0123ABCD>", "<@C0CHAN0002>", "<#-C0CHAN002>", "<#C0CHAN0002\x07>"):
            with self.subTest(value=value):
                got = self.send("link Proj " + value)
                self.assertTrue(got and got[-1].startswith(("Not linked: ", "Not delivered: ")), got)
        self.assertEqual(self.config_bytes(), before)
        self.assertEqual(self.non_dm_posts(), [])
        self.assertEqual(self.send("link Proj <#>")[-1][:12], "Not linked: ")  # not link Proj alone: nothing is made
        self.assertFalse([c for c in self.api.calls if c[0] == "conversations.create"])

    def test_r17_a_plain_hash_name_is_told_how_to_pick_the_channel(self):
        before = self.config_bytes()
        for value in ("#proj-room", "#", "#C0CHAN0002"):
            with self.subTest(value=value):
                got = self.send("link Proj " + value)
                self.assertEqual(got, ["Not linked: {} is not a channel Slack recognised. Type # and pick the channel "
                                       "from Slack's list, or give its id (the channel's details, About, Channel ID)."
                                       .format(value)])
        before_calls = [c for c in self.api.calls if c[0].startswith("conversations.")]
        self.assertEqual(before_calls, [])  # no channel is listed or looked up
        self.assertEqual(self.config_bytes(), before)

    def test_r17_help_names_the_hash_form(self):
        self.assertIn("link <agent> #channel", sl.HELP)


if __name__ == "__main__":
    unittest.main()

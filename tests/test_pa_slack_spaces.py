"""pa-slack-live's private channel per space and the Home tab of every open space: link <agent> creating the channel,
Reply and @mention in a channel, a message seen twice handed once, messages kept for an agent that is not free, the
waiting reactions, Refresh, rosters with names with spaces and over the cap, a space closed in the app, the
publisher's failover, an agent's messages in its task's thread, and the four setups of machines and Herdr apps.

Run: python3 -m unittest -v tests/test_pa_slack_spaces.py
The fakes are tests/test_pa_slack_live.py's and tests/test_pa_slack_home.py's.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_slack_live as T  # noqa: E402
import test_pa_slack_home as H  # noqa: E402

sl, pa, pa_phone = T.sl, T.pa, T.pa_phone
SPACE, SPACE2, MAC_SPACE, DM, CH, CH2, TEAM, NOW = T.SPACE, T.SPACE2, T.MAC_SPACE, T.DM, T.CH, T.CH2, T.TEAM, T.NOW
NEW = "G0NEWCHAN1"
TLA = "Learning Plan 2026"


def tearDownModule():
    T.tearDownModule()


class LinkCreates(T.Inbox):
    def created(self, cid=NEW):
        return {"ok": True, "channel": {"id": cid}}

    def test_r1_link_agent_makes_invites_and_links(self):
        self.api.replies = [self.created(), {"ok": True}]
        got = self.send("link Proj")
        made = [b for m, _t, b in self.api.calls if m == "conversations.create"]
        self.assertEqual(made, [{"name": "herdr-me-proj", "is_private": True}])
        invites = [b for m, _t, b in self.api.calls if m == "conversations.invite"]
        self.assertEqual(invites, [{"channel": NEW, "users": T.OWNER}])
        self.assertEqual(sl.read_config()["channels"], {SPACE: NEW})
        self.assertEqual(got, ["Linked: this channel talks to Proj.", "Created and linked <#{}> to Proj.".format(NEW)])
        linked = [b for b in self.api.bodies() if b["channel"] == NEW][0]
        self.assertEqual([e["value"] for e in linked["blocks"][-1]["elements"]], ["-:" + SPACE])  # its Reply button

    def test_r1_a_taken_name_is_tried_once_more_with_a_suffix(self):
        self.api.replies = [{"ok": False, "error": "name_taken"}, self.created(), {"ok": True}]
        self.send("link Proj")
        names = [b["name"] for m, _t, b in self.api.calls if m == "conversations.create"]
        self.assertEqual(names[0], "herdr-me-proj")
        self.assertRegex(names[1], r"\Aherdr-me-proj-[0-9a-f]{4}\Z")

    def test_r1_refusals_save_nothing(self):
        before = self.config_bytes()
        way5 = "create a private channel yourself, /invite @herdr-me, and send link Proj <channel-id>."
        for replies, want in (
                ([{"ok": False, "error": "missing_scope"}], "Not created: the app has no groups:write (README); or " + way5),
                ([{"ok": False, "error": "restricted_action"}], "Not created (restricted_action); " + way5),
                ([{"ok": True, "channel": {"id": "../x"}}], "Not created (bad_response); " + way5),
                ([{"ok": True, "channel": {"id": DM}}], "Not created (bad_response); " + way5),
                ([{"ok": True, "channel": "G0NEWCHAN1"}], "Not created (bad_response); " + way5),
                ([{"ok": True}], "Not created (bad_response); " + way5),
                ([self.created(), {"ok": False, "error": "cant_invite"}],
                 "Not linked: channel {} was made but you could not be invited (cant_invite).".format(NEW))):
            with self.subTest(want=want):
                self.api.replies = list(replies)
                self.assertEqual(self.send("link Proj")[-1], want)
                self.assertEqual(self.config_bytes(), before)
        self.link()
        self.assertEqual(self.send("link Proj")[-1], "Not created: Proj is linked to <#{}>; unlink it first.".format(CH))

    def test_r1_a_second_link_after_a_failed_invite_uses_the_channel_made(self):
        self.api.replies = [self.created(), {"ok": False, "error": "cant_invite"}]
        self.send("link Proj")
        self.api.replies = [{"ok": True}]
        got = self.send("link Proj")
        self.assertEqual([m for m, _t, _b in self.api.calls if m == "conversations.create"], ["conversations.create"])
        self.assertEqual([b["channel"] for m, _t, b in self.api.calls if m == "conversations.invite"], [NEW, NEW])
        self.assertEqual(sl.read_config()["channels"], {SPACE: NEW})
        self.assertEqual(got[-1], "Created and linked <#{}> to Proj.".format(NEW))
        self.send("unlink Proj")
        self.api.replies = [self.created("G0NEWCHAN2"), {"ok": True}]
        self.send("link Proj")  # once linked, the channel made is forgotten: a new link makes a new one
        self.assertEqual(sl.read_config()["channels"], {SPACE: "G0NEWCHAN2"})

    def test_r1_a_channel_made_and_gone_before_the_retry_is_made_again(self):
        self.api.replies = [self.created(), {"ok": False, "error": "cant_invite"}]
        self.send("link Proj")
        self.api.replies = [{"ok": False, "error": "channel_not_found"}, self.created("G0NEWCHAN2"), {"ok": True}]
        self.send("link Proj")
        self.assertEqual(sl.read_config()["channels"], {SPACE: "G0NEWCHAN2"})

    def test_r1_already_in_channel_still_links(self):
        self.api.replies = [self.created(), {"ok": False, "error": "already_in_channel"}]
        self.send("link Proj")
        self.assertEqual(sl.read_config()["channels"], {SPACE: NEW})

    def test_r2_channel_names(self):
        for app, agent, want in (("herdr-me", "Proj", "herdr-me-proj"), ("Herdr Me", "A  b__c", "herdr-me-a-b__c"),
                                 ("x", "../..", "x"), (None, "<!here>", "here"), ("", "", "pa"), ("a", "-" * 90, "a"),
                                 ("a", "b" * 90, "a-" + "b" * 72), ("a", "\u00e9t\u00e9", "a-t")):
            with self.subTest(agent=agent):
                name = sl.channel_name(app, agent)
                self.assertEqual(name, want)
                self.assertRegex(name, r"\A[a-z0-9][a-z0-9_-]{0,73}\Z")


class ChannelTalk(T.Inbox):
    def setUp(self):
        super().setUp()
        self.link()

    def reply_env(self, value, ts="1797500000.000100", thread=None, channel=CH, at=None):
        p = {"type": "block_actions", "user": {"id": T.OWNER, "team_id": TEAM}, "team": {"id": TEAM},
             "enterprise": {"id": T.ENT}, "channel": {"id": channel},
             "container": {"type": "message", "channel_id": channel, "message_ts": ts},
             "message": {"ts": ts}, "trigger_id": "trig",
             "actions": [{"type": "button", "action_id": "home-msg", "value": value,
                          "action_ts": "{:.6f}".format(at or self.clock.t)}]}
        if thread:
            p["container"]["thread_ts"] = thread
        return p

    def test_r4_agent_messages_in_the_channel_carry_reply(self):
        sl.say(SPACE, "news")
        self.lst.flush_outbox()
        b = [b for b in self.api.bodies() if b["channel"] == CH][-1]
        self.assertEqual(b["blocks"][-1]["elements"][0]["value"], "-:" + SPACE)
        self.assertEqual(b["blocks"][-1]["block_id"], "reply")

    def test_r5_a_reply_click_opens_the_box_for_that_thread_only(self):
        got = self.lst.click_check(self.reply_env("-:" + SPACE, thread="1797500000.000001"))
        self.assertEqual(got[:3], ("home", "msg", SPACE))
        self.assertEqual(got[7], {"channel": CH, "thread": "1797500000.000001"})
        self.assertEqual(self.lst.click_check(self.reply_env("-:" + SPACE))[7]["thread"], "1797500000.000100")
        for p in (self.reply_env("-:" + SPACE2), self.reply_env("mac:" + SPACE), self.reply_env("-:" + SPACE, channel=CH2),
                  self.reply_env("-:Proj"), self.reply_env("-:../x"), self.reply_env("-:" + SPACE + ":channel"),
                  self.reply_env("-:" + SPACE, ts="x"), self.reply_env("-:" + SPACE, ts="")):
            with self.subTest(value=p["actions"][0]["value"], ch=p["container"]["channel_id"]):
                self.assertEqual(self.lst.click_check(p)[0], "drop")
        p = self.reply_env("-:" + SPACE)
        p["channel"]["id"] = CH2
        self.assertEqual(self.lst.click_check(p), ("drop", "channel"))
        late = self.lst.click_check(self.reply_env("-:" + SPACE, at=self.clock.t - 200))
        self.assertEqual(late[0], "tell")

    def test_r6_an_app_mention_in_a_linked_channel_is_a_message_once(self):
        self.api.replies = [{"ok": True, "user_id": "U0BOT0001"}]
        ts = "{:.6f}".format(self.clock.t + 1)
        env = self.envelope("<@U0BOT0001> hello there", channel=CH, ts=ts, channel_type="channel", type="app_mention")
        before = len(self.hc.sends())
        self.lst.handle_envelope(env)
        self.assertEqual(len(self.hc.sends()), before + 1)
        self.assertTrue(self.hc.sends()[-1][3].endswith(" hello there"), self.hc.sends()[-1])
        twin = self.envelope("<@U0BOT0001> hello there", channel=CH, ts=ts, channel_type="group")
        self.lst.handle_envelope(twin)  # the same message as a message event: handed once (R7)
        self.assertEqual(len(self.hc.sends()), before + 1)

    def test_r6_a_mention_elsewhere_or_from_someone_else_does_nothing(self):
        before = len(self.hc.sends())
        for kw in (dict(channel=CH2), dict(channel=DM), dict(channel=CH, user=T.OTHER_USER)):
            with self.subTest(kw=kw):
                self.lst.handle_envelope(self.envelope("<@U0BOT0001> hi", type="app_mention", **kw))
        self.assertEqual(len(self.hc.sends()), before)


class Waiting(H.HomeBase):
    def message(self, words="hi", value=None):
        token = self.opened_box("home-msg", value or "-:" + SPACE)["private_metadata"]
        return self.submit(token, words, "pa-message")

    def test_u2_kept_with_the_hourglass_then_delivered_and_the_hourglass_removed(self):
        self.lst.api = H.scoped(self.api, "chat:write,reactions:write")
        self.hc.status = "blocked"
        self.assertEqual(self.message(), ["Proj: hi"])  # no text: the reaction says it waits
        root = self.lst.state["waiting"][0]["root"]
        adds = [b for m, _t, b in self.api.calls if m == "reactions.add"]
        self.assertEqual(adds, [{"channel": DM, "timestamp": root, "name": "hourglass_flowing_sand"}])
        before = len(self.hc.sends())
        self.hc.status = "running"
        self.clock.m += sl.SCAN_EVERY
        self.lst.waiting_due()
        self.assertEqual(len(self.hc.sends()), before + 1)
        removes = [b for m, _t, b in self.api.calls if m == "reactions.remove"]
        self.assertEqual(removes, [{"channel": DM, "timestamp": root, "name": "hourglass_flowing_sand"}])
        self.assertEqual([b["name"] for m, _t, b in self.api.calls if m == "reactions.add"],
                         ["hourglass_flowing_sand", "outbox_tray"])

    def test_u2_a_stopped_agent_keeps_it_across_a_restart_and_nothing_starts_it(self):
        real = self.lst.rows
        self.lst.rows = lambda: [dict(r, status="stopped", terminal=None) for r in real()]
        self.assertEqual(self.message(), ["Proj: hi", "Waiting: Proj is stopped; it gets this when it is next running."])
        self.lst.save_state()
        self.assertEqual([w["words"] for w in sl.read_state()["waiting"]], ["hi"])
        calls = len(self.hc.calls)
        self.clock.m += sl.SCAN_EVERY
        self.lst.waiting_due()
        self.assertFalse([c for c in self.hc.calls[calls:] if c[0] not in ("ls", "get")])  # read only: never started
        again = self.listener(state=sl.read_state())
        again.config = sl.read_config()
        again.waiting_due()
        self.assertTrue(self.hc.sends()[-1][3].endswith(" hi"))
        self.assertEqual(again.state["waiting"], [])

    def test_u2_a_hand_edited_waiting_list_is_read_safely(self):
        good = {"space": SPACE, "name": "Proj", "words": "w", "sent": NOW, "channel": DM, "root": "1797500000.000100",
                "thread": None}
        bad = [dict(good, space="../x"), dict(good, words=3), dict(good, sent="x"), dict(good, root="x"), "x",
               dict(good, thread="x"), {k: v for k, v in good.items() if k != "root"}]
        sl.write_private(sl.path("state.json"), dict(sl.read_state(), waiting=bad + [good]))
        self.assertEqual(sl.read_state()["waiting"], [good])

    def test_u2_the_oldest_kept_message_dropped_for_a_new_one_is_told(self):
        good = {"space": SPACE, "name": "Proj", "words": "OLDEST", "sent": NOW, "channel": DM,
                "root": "1797500000.000100", "thread": None}
        self.lst.state["waiting"] = [good] + [dict(good, words="w{}".format(k), root="17975000{:02d}.000100".format(k))
                                              for k in range(1, sl.WAITING_KEPT)]
        self.hc.status = "blocked"
        before = len(self.api.calls)
        self.message("newest")
        words = [w["words"] for w in self.lst.state["waiting"]]
        self.assertEqual((len(words), words[0], words[-1]), (sl.WAITING_KEPT, "w1", "newest"))
        told = [b for m, _t, b in self.api.calls[before:] if m == "chat.postMessage" and "OLDEST" in T.shown(b)]
        self.assertEqual([b["channel"] for b in told], [DM])
        self.assertIn("Not kept", T.shown(told[0]))


class Refresh(H.HomeBase):
    def test_r_refresh_a_row_or_a_section_publishes_now_and_tells_no_agent(self):
        sends = len(self.hc.sends())
        for value in ("-:" + SPACE, "-:needs"):
            with self.subTest(value=value):
                before = len(self.api.calls)
                self.assertEqual(self.press("home-refresh", value), [])
                calls = [c[0] for c in self.api.calls[before:]]
                self.assertIn("views.publish", calls)
                self.assertNotIn("chat.postMessage", calls)
        self.assertEqual(len(self.hc.sends()), sends)

    def test_r_bad_refresh_values_are_dropped(self):
        for value in ("-:../x", "-:", "x" * 20 + ":" + SPACE, "-:" + SPACE + ":channel"):
            with self.subTest(value=value):
                before = len(self.api.calls)
                self.assertEqual(self.press("home-refresh", value), [])
                self.assertNotIn("views.publish", [c[0] for c in self.api.calls[before:]])


class HomeMachines(T.Two):
    def roster(self, name):
        return json.loads(self.rosters[name][0])

    def put(self, name, roster):
        self.rosters[name] = (json.dumps(roster), self.clock.t)
        self.sync("desktop")

    def view(self, name="desktop"):
        return H.texts(self.m[name].home_view())

    def test_tla_a_space_name_with_spaces_is_listed(self):
        r = self.roster("mac")
        r["agents"][0].update(name=TLA, spaceName=TLA)
        self.put("mac", r)
        t = self.view()
        self.assertTrue(any(x.endswith("*{}* \u00b7 idle".format(TLA)) for x in t), t)
        self.assertIn(("home-msg", "mac:" + MAC_SPACE), H.buttons(self.m["desktop"].home_view()))

    def test_roster_cap_counts_what_is_left_and_under_it_every_agent_shows(self):
        many = [(SPACE, "agent {:03d} {}".format(k, "x" * 50), "/d") for k in range(300)]
        self.m["desktop"].spaces = lambda: many
        head, text, left = self.m["desktop"].roster()
        r = json.loads(text)
        self.assertLessEqual(len(text.encode()), sl.ROSTER_MAX)
        self.assertEqual((r["agentsLeft"], len(r["agents"]) + left), (left, 300))
        self.assertGreater(left, 0)
        self.rosters["desktop"] = (head, self.clock.t, text)
        self.sync("mac")
        self.assertEqual(self.m["mac"].others()["desktop"]["agentsLeft"], left)
        r["agents"] = r["agents"][:5]  # a Home with room for the note
        self.rosters["desktop"] = (head, self.clock.t, json.dumps(r))
        self.sync("mac")
        t = self.view("mac")
        self.assertIn("{} more on desktop not shown".format(left), t)
        few = many[:5]
        self.m["desktop"].spaces = lambda: few
        text, _full, left = self.m["desktop"].roster()
        self.assertEqual((left, [a["name"] for a in json.loads(text)["agents"]]), (0, [n for _s, n, _d in few]))

    def test_an_older_listeners_roster_and_values_still_work(self):
        old = {"v": 1, "machine": "mac", "host": "mac.example", "home": 1,
               "agents": [{"name": "MacAgent", "aliases": [], "channel": None, "status": "running", "emoji": None}],
               "cards": [{"agent": "MacAgent", "id": "d-9", "q": "Which one?", "created": NOW, "sha": "0" * 12,
                          "opts": ["Alpha", "Beta"]}], "cardsLeft": 0}
        self.put("mac", old)
        blocks = self.m["desktop"].home_view()
        t = H.texts(blocks)
        self.assertTrue(any(x.endswith("*MacAgent* \u00b7 live") for x in t))  # no state: live, never running
        self.assertTrue(any(x.startswith("Card d-9") for x in t))
        self.assertIn(("home-opt-0", "mac:MacAgent:d-9:" + "0" * 12), H.buttons(blocks))  # by name, as it was
        self.assertFalse([x for x in H.buttons(blocks) if x[0] == "home-msg" and x[1].startswith("mac:")])
        del old["home"]
        self.put("mac", old)
        self.assertIn("update this machine for buttons", self.view())
        mac = self.m["mac"]
        sha12 = T.sha(T.card_text("d-9", MAC_SPACE))[:12]
        p = H.home_env("home-show", "mac:MacAgent:d-9:" + sha12, self.clock.t)["payload"]
        self.assertEqual(mac.click_check(p)[:4], ("home", "show", "MacAgent", "d-9"))  # an older view's Show in DM
        p = H.home_env("home-msg", "mac:MacAgent", self.clock.t)["payload"]
        self.assertEqual(mac.click_check(p)[:3], ("home", "msg", "MacAgent"))

    def test_a_space_closed_in_the_app_on_another_machine_is_closed_on_its_own(self):
        pa.write_json(os.path.join(pa.ROOT, "gui-closed.json"),
                      {"v": 1, "closed": [{"id": SPACE, "at": NOW * 1000 - 1000}, {"id": "../x", "at": NOW * 1000}]})
        text, _full, _left = self.m["mac"].roster()
        os.unlink(os.path.join(pa.ROOT, "gui-closed.json"))
        self.assertEqual(json.loads(text)["closed"], [{"id": SPACE, "at": NOW * 1000 - 1000}])
        self.rosters["mac"] = (text, self.clock.t)
        self.sync("desktop")
        reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json"))
        entry = next(a for a in reg["agents"] if a["space"] == SPACE)
        self.assertIn("closed", entry)
        self.assertFalse([x for x in self.view() if "*Proj*" in x])
        self.assertEqual(self.m["desktop"].section()["agents"], [])
        pa.set_closed(SPACE, False)

    def test_an_old_close_is_not_read(self):
        pa.write_json(os.path.join(pa.ROOT, "gui-closed.json"),
                      {"v": 1, "closed": [{"id": SPACE, "at": (NOW - 8 * 86400) * 1000}]})
        self.assertEqual(sl.read_closed(NOW), [])
        os.unlink(os.path.join(pa.ROOT, "gui-closed.json"))

    def closed_by_mac(self, at):
        pa.write_json(os.path.join(pa.ROOT, "gui-closed.json"), {"v": 1, "closed": [{"id": SPACE, "at": at}]})
        text, _full, _left = self.m["mac"].roster()
        os.unlink(os.path.join(pa.ROOT, "gui-closed.json"))
        self.rosters["mac"] = (text, self.clock.t)
        self.sync("desktop")

    def entry(self):
        return next(a for a in pa.read_json_safe(os.path.join(pa.ROOT, "registry.json"))["agents"] if a["space"] == SPACE)

    def opened_at(self, epoch):
        pa.registry_update(lambda agents: [dict(a, opened=pa.iso_time(epoch)) if a.get("space") == SPACE else a
                                           for a in agents])

    def test_a_space_reopened_on_its_own_machine_stays_open_until_a_later_close(self):
        self.addCleanup(pa.set_closed, SPACE, False)
        self.closed_by_mac(NOW * 1000 - 50000)
        self.assertIn("closed", self.entry())
        pa.set_closed(SPACE, False)  # pa-space open
        self.assertNotIn("closed", self.entry())
        self.assertIn("opened", self.entry())
        self.opened_at(NOW - 10)
        for _ in range(2):
            self.clock.t += 60
            self.closed_by_mac(NOW * 1000 - 50000)  # the same close, still in gui-closed.json
            self.assertNotIn("closed", self.entry())
        self.closed_by_mac(NOW * 1000 - 5000)  # closed in the app again, after the reopen
        self.assertIn("closed", self.entry())

    def test_a_close_older_than_the_spaces_start_is_not_applied(self):
        self.addCleanup(pa.set_closed, SPACE, False)
        self.opened_at(NOW - 10)  # its Project Agent started after the close
        self.closed_by_mac(NOW * 1000 - 20000)
        self.assertNotIn("closed", self.entry())

    def test_the_roster_names_each_close_with_its_time(self):
        pa.write_json(os.path.join(pa.ROOT, "gui-closed.json"), {"v": 1, "closed": [{"id": SPACE, "at": NOW * 1000 - 1000}]})
        text, _full, _left = self.m["mac"].roster()
        os.unlink(os.path.join(pa.ROOT, "gui-closed.json"))
        self.assertEqual(json.loads(text)["closed"], [{"id": SPACE, "at": NOW * 1000 - 1000}])
        for bad in ([SPACE], [{"id": "../x", "at": 1}], [{"id": SPACE, "at": "x"}], [{"id": SPACE, "at": True}], "x"):
            with self.subTest(bad=bad):
                r = self.roster("mac")
                r["closed"] = bad
                self.assertEqual(sl.roster_of({"name": "mac", "value": json.dumps(r), "modified": self.clock.t},
                                              self.clock.t)["closed"], [])

    def test_an_older_roster_card_with_23_options_is_shown(self):
        old = {"v": 1, "machine": "mac", "host": "mac.example", "home": 1,
               "agents": [{"name": "MacAgent", "aliases": [], "channel": None, "status": "running", "emoji": None}],
               "cards": [{"agent": "MacAgent", "id": "d-23", "q": "Pick", "created": NOW, "sha": "0" * 12,
                          "opts": ["o{}".format(k) for k in range(23)]}], "cardsLeft": 0}
        self.put("mac", old)
        blocks = self.m["desktop"].home_view()
        self.assertTrue(any(x.startswith("Card d-23") for x in H.texts(blocks)))
        for b in blocks:
            if b["type"] == "actions":
                self.assertLessEqual(len(b["elements"]), 25)

    def test_failover_one_publisher_at_a_time_and_given_back(self):
        desk, mac = self.m["desktop"], self.m["mac"]
        self.assertEqual((desk.primary(), mac.primary()), (True, False))
        self.age("desktop", 700)
        self.sync("mac")
        self.assertEqual(mac.primary(), True)  # desktop is offline: mac publishes
        self.sync()
        self.assertEqual((desk.primary(), mac.primary()), (True, False))  # back: given back

    def test_setup_a_no_herdr_app_anywhere_home_from_rosters_alone(self):
        t = self.view()
        self.assertTrue(any(x.endswith("*MacAgent* \u00b7 idle") for x in t))
        self.assertTrue(any(x.endswith("*Proj* \u00b7 idle") for x in t))

    def test_setup_c_two_herdr_apps_union_of_their_space_names(self):
        r = self.roster("mac")
        r["agents"][0]["spaceName"] = "Mac space"
        self.put("mac", r)
        self.m["desktop"].status_words()
        self.m["desktop"].space_names[SPACE] = "Desk space"
        self.m["desktop"].statuses_at = self.clock.m
        t = self.view()
        self.assertTrue(any("*Mac space \u00b7 MacAgent*" in x for x in t), t)
        self.assertTrue(any("*Desk space \u00b7 Proj*" in x for x in t), t)

    def test_setup_d_one_app_one_remote_machine(self):
        r = self.roster("mac")
        r["agents"][0]["spaceName"] = "Mac space"
        self.put("mac", r)
        t = self.view()
        self.assertTrue(any("*Mac space \u00b7 MacAgent*" in x for x in t), t)
        self.assertTrue(any(x.endswith("*Proj* \u00b7 idle") for x in t), t)

    def test_each_section_comes_from_its_own_machine_only(self):
        r = self.roster("mac")
        r["agents"][0]["status"] = "done"
        self.put("mac", r)  # the mac's own section is what its roster says, not what this machine's files say
        self.assertTrue(any(x.endswith("*MacAgent* \u00b7 idle") for x in self.view()))
        self.assertEqual([s for s, _n, _d in self.m["desktop"].spaces()], [SPACE])

    def test_same_names_on_two_machines_are_keyed_by_space(self):
        r = self.roster("mac")
        r["agents"][0]["name"] = "Proj"
        self.put("mac", r)
        b = H.buttons(self.m["desktop"].home_view())
        self.assertIn(("home-msg", "desktop:" + SPACE), b)
        self.assertIn(("home-msg", "mac:" + MAC_SPACE), b)
        self.assertNotIn("names more than one agent", " ".join(self.view()))

    def test_section_order_from_the_look_file_else_this_machine_first(self):
        heads = [x.split(" \u00b7 ")[0] for x in H.heads(self.m["mac"].home_view())]
        self.assertEqual(heads, ["mac", "desktop"])
        pa.write_json(sl.look_path(), {"order": ["desktop", "mac"]})
        self.m["mac"].look_at = None
        heads = [x.split(" \u00b7 ")[0] for x in H.heads(self.m["mac"].home_view())]
        self.assertEqual(heads, ["desktop", "mac"])
        os.unlink(sl.look_path())


class TaskThreads(T.Inbox):
    def test_one_thread_per_task_in_the_channel(self):
        self.link()
        sl.say(SPACE, "started", task="t-1")
        sl.say(SPACE, "halfway", task="t-1")
        sl.say(SPACE, "no task")
        sl.say(SPACE, "other task", task="t-2")
        sl.say(SPACE, "pa-install-all", copy=True, task="t-2")
        self.lst.flush_outbox()
        posts = [(b["text"], b.get("thread_ts")) for b in self.api.bodies() if b["channel"] == CH]
        roots = {t: ts for t, ts in self.lst.state["tasks"][SPACE].items()}
        self.assertEqual(posts, [("[Proj] started", None), ("[Proj] halfway", roots["t-1"]), ("[Proj] no task", None),
                                 ("[Proj] other task", None), ("To copy, the next message:", roots["t-2"]),
                                 ("pa-install-all", roots["t-2"])])
        self.lst.save_state()
        self.assertEqual(sl.read_state()["tasks"], {SPACE: roots})

    def test_a_copy_item_first_in_its_task_starts_the_thread(self):
        self.link()
        sl.say(SPACE, "pa-install-all", copy=True, task="t-3")
        sl.say(SPACE, "done", task="t-3")
        self.lst.flush_outbox()
        posts = [(b["text"], b.get("thread_ts")) for b in self.api.bodies() if b["channel"] == CH]
        head = self.lst.state["tasks"][SPACE]["t-3"]
        self.assertEqual(posts, [("To copy, the next message:", None), ("pa-install-all", head), ("[Proj] done", head)])

    def test_no_channel_the_dm_as_before(self):
        sl.say(SPACE, "started", task="t-1")
        sl.say(SPACE, "more", task="t-1")
        self.lst.flush_outbox()
        dm = [(T.shown(b), b.get("thread_ts")) for b in self.api.bodies() if b["channel"] == DM][-2:]
        self.assertEqual(dm, [("[Proj] started", None), ("[Proj] more", None)])

    def test_hand_edited_task_threads(self):
        sl.write_private(sl.path("state.json"), dict(sl.read_state(), tasks={
            SPACE: {"t-1": "1797500000.000100", "../x": "1.1", "t-2": "x"}, "../y": {"t-1": "1.1"}, SPACE2: "x"}))
        self.assertEqual(sl.read_state()["tasks"], {SPACE: {"t-1": "1797500000.000100"}})


class WhereLabel(unittest.TestCase):
    """The Herdr app's name of a space: the part of its terminal's where label before " / "."""

    def status(self, info, space=SPACE):
        row = {"terminal": "t9", "space": space, "directory": "/d"}
        reply = (0, json.dumps(info), "")
        with T.mock.patch.object(pa_phone, "call_hc", lambda argv, *a, **k: reply), \
                T.mock.patch.object(pa_phone.pa, "launcher_alive", lambda d, t, **k: True):
            return pa_phone.terminal_status(row)

    def info(self, where=None, space=SPACE, state="live"):
        labels = {"herdr.pa": space}
        if where is not None:
            labels["where"] = where
        return {"state": state, "labels": labels, "agentStatus": "idle"}

    def test_names_from_the_where_label(self):
        for where, want in (("Herdr Mods / Herdr", "Herdr Mods"), ("Port Move on East / Port-Move-Migration", "Port Move on East"),
                            (TLA + " / tab", TLA), ("  a   b  / c / d", "a b"), ("plain", "plain")):
            with self.subTest(where=where):
                self.assertEqual(self.status(self.info(where))[1], want)

    def test_no_name_from_a_bad_label_or_another_terminal(self):
        for where in ("", " / x", "a\x1bb / c", "x" * 81 + " / y", 3, ["a"]):
            with self.subTest(where=where):
                self.assertIsNone(self.status(self.info(where))[1])
        self.assertEqual(self.status(self.info("A / b", space=SPACE2)), ("stopped", None))
        self.assertEqual(self.status(self.info("A / b", state="dead")), ("stopped", None))
        self.assertEqual(self.status(self.info())[1], None)


WAY5 = "create a private channel yourself, /invite @herdr-me, and send link Proj <channel-id>."
BOT = "U0BOT0001"


class DoneWhenLink(T.Inbox):
    """spec.md Done when: link arguments, create and invite replies, channel names."""

    def creates(self, before):
        return [b for m, _t, b in self.api.calls[before:] if m == "conversations.create"]

    def test_link_arguments(self):
        for text, want in (("link", "Write: link <agent> [<channel-id>]."), ("link a b c", "Write: link <agent> [<channel-id>].")):
            with self.subTest(text=text):
                self.assertEqual(self.send(text), [want])
        before = len(self.api.calls)
        self.assertTrue(self.send("link Nobody")[-1].startswith("Not linked: "))
        self.assertEqual(self.creates(before), [])
        for cid in ("D12345678", "c12345678", "C123456", "C12345678ABCD", "../C123", "-C1234567", DM):
            with self.subTest(cid=cid):
                self.assertTrue(self.send("link Proj " + cid)[-1].startswith("Not linked: "))
        self.assertFalse(sl.read_config().get("channels"))

    def test_bad_create_replies_and_codes(self):
        before = self.config_bytes()
        bad = [{"ok": True, "channel": {}}, {"ok": True, "channel": {"id": "D12345678"}},
               {"ok": True, "channel": {"id": "C1234"}}, {"ok": True, "channel": {"id": "C12345678/../x"}},
               {"ok": True, "channel": {"id": "C" + "1" * 12}}, {"ok": True, "channel": {"id": 12345678}}]
        cases = [([r], "Not created (bad_response); " + WAY5) for r in bad] + [
            ([{"ok": False, "error": "service_unavailable"}], "Not created (service_unavailable); " + WAY5),
            ([{"ok": False, "error": "<b>x</b>"}], "Not created (unknown_error); " + WAY5),
            ([{"ok": False, "error": "name_taken"}, {"ok": False, "error": "name_taken"}], "Not created (name_taken); " + WAY5)]
        for replies, want in cases:
            with self.subTest(replies=replies):
                self.api.replies = list(replies)
                n = len(self.api.calls)
                self.assertEqual(self.send("link Proj")[-1], want)
                self.assertEqual(self.config_bytes(), before)
                self.assertFalse([1 for m, _t, _b in self.api.calls[n:] if m == "conversations.invite"])
                self.assertEqual(len(self.creates(n)), 2 if len(replies) == 2 else 1)

    def test_invite_refusals_save_nothing(self):
        before = self.config_bytes()
        for code in ("not_in_channel", "user_not_found", "missing_scope"):
            with self.subTest(code=code):
                self.lst.state["made"].clear()  # each a first link <agent>: no channel made before
                self.api.replies = [{"ok": True, "channel": {"id": NEW}}, {"ok": False, "error": code}]
                self.assertEqual(self.send("link Proj")[-1],
                                 "Not linked: channel {} was made but you could not be invited ({}).".format(NEW, code))
                self.assertEqual(self.config_bytes(), before)
                self.assertEqual(self.lst.state["made"], {SPACE: NEW})

    def test_names(self):
        for app, agent, want in (("herdr-me", "Proj.Main", "herdr-me-proj-main"), ("x", "A__b--c", "x-a__b-c"),
                                 ("herdr-me", "X", "herdr-me-x")):
            with self.subTest(agent=agent):
                self.assertEqual(sl.channel_name(app, agent), want)
        self.assertLessEqual(len(sl.channel_name("a", "b" * 80)), 74)


class DoneWhenMention(T.Inbox):
    """spec.md Done when: app_mention and the dedupe of one message seen twice."""

    def setUp(self):
        super().setUp()
        self.link()
        self.lst.bot_user = BOT

    def mention(self, text="<@{}> hi".format(BOT), **kw):
        kw.setdefault("channel", CH)
        return self.envelope(text, type="app_mention", **kw)

    def handed(self, env):
        before = len(self.hc.sends())
        self.lst.handle_envelope(env)
        return [s[3] for s in self.hc.sends()[before:]]

    def test_dropped_mentions(self):
        old = self.envelope("x")["payload"]["event_id"]
        self.lst.handle_envelope(self.mention(eid=old))
        cases = [dict(user=T.OTHER_USER), dict(bot_id="B1"), dict(bot_profile={}), dict(app_id="A1"),
                 dict(subtype="channel_join"), dict(team="T0OTHER01"), dict(ent="E0OTHER01"), dict(eid=old),
                 dict(channel=DM), dict(channel=CH2), dict(text=5), dict(ts="x")]
        for kw in cases:
            with self.subTest(kw=kw):
                text = kw.pop("text", "<@{}> hi".format(BOT))
                env = self.mention(text, **kw)
                if kw.get("ts") == "x":
                    env["payload"]["event"].pop("ts")
                n = len(self.api.posts())
                self.assertEqual(self.handed(env), [])
                self.assertEqual(self.api.posts()[n:], [])

    def test_told_mentions(self):
        n = len(self.api.posts())
        self.assertEqual(self.handed(self.mention(ts="{:.6f}".format(self.clock.t + 1 - 700))), [])
        self.assertTrue(self.api.posts()[n:][0].startswith("Not delivered (sent "), self.api.posts()[n:])
        for text, want in (("<@{}>".format(BOT), "Not delivered: it is empty."),
                           ("<@{}|herdr>".format(BOT), "Not delivered: it is empty."),
                           ("<@{}> a\x07b".format(BOT), "Not delivered: it has a control character."),
                           ("<@{}> ".format(BOT) + "x" * 4001, "Not delivered: it is longer than 4000 characters.")):
            with self.subTest(text=text[:20]):
                n = len(self.api.posts())
                self.assertEqual(self.handed(self.mention(text)), [])
                self.assertEqual(self.api.posts()[n:], [want])

    def test_mention_text_and_thread(self):
        got = self.handed(self.mention("ask <@{}> about <@UOTHER0001> <!channel>".format(BOT)))
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].endswith("ask  about @UOTHER0001 @channel") or got[0].endswith("ask about @UOTHER0001 @channel"), got)
        self.assertNotIn("<", got[0])
        root = "{:.6f}".format(self.clock.t - 5)
        got = self.handed(self.mention("<@{}> and this".format(BOT), thread_ts=root))
        self.assertIn("(reply in thread {}".format(root), got[0])

    def test_one_message_twice_in_either_order_with_one_between(self):
        for first in ("app_mention", "message"):
            with self.subTest(first=first):
                self.clock.t += 10
                ts = "{:.6f}".format(self.clock.t)
                kind = {"app_mention": dict(type="app_mention"), "message": dict(channel_type="group")}
                a = self.envelope("<@{}> one".format(BOT), channel=CH, ts=ts, **kind[first])
                b = self.envelope("two", channel=CH, channel_type="group")
                again = self.envelope("<@{}> one".format(BOT), channel=CH, ts=ts,
                                      **kind["message" if first == "app_mention" else "app_mention"])
                self.assertEqual(len(self.handed(a)), 1)
                self.assertEqual(len(self.handed(b)), 1)
                n = len(self.api.posts())
                self.assertEqual(self.handed(again), [])
                self.assertFalse([p for p in self.api.posts()[n:] if "arrived after" in p])


class DoneWhenReply(T.Inbox):
    """spec.md Done when: the channel Reply button is on top-level channel posts and cards only."""

    def cards(self):
        return (T.card("d-24", options=[{"label": "O{}".format(i), "detail": ""} for i in range(24)]),)

    def setUp(self):
        super().setUp()
        self.link()

    def test_a_card_with_24_options_keeps_every_block_at_25(self):
        self.show()
        post = [b for b in self.api.bodies() if b["channel"] == CH and b.get("blocks")][-1]
        actions = [b for b in post["blocks"] if b["type"] == "actions"]
        self.assertTrue(all(len(b["elements"]) <= 25 for b in actions), [len(b["elements"]) for b in actions])
        self.assertEqual(actions[-1]["block_id"], "reply")

    def test_no_reply_on_copy_thread_or_dm_posts(self):
        sl.say(SPACE, "news")
        self.lst.flush_outbox()
        root = [b for b in self.api.bodies() if b["channel"] == CH][-1]
        n = len(self.api.bodies())
        sl.say(SPACE, "cmd --x", copy=True)
        sl.say(SPACE, "more", thread=[t for t, r in self.lst.state["threads"].items() if r["space"] == SPACE][-1])
        self.lst.flush_outbox()
        self.lst.config["channels"] = {}
        sl.say(SPACE, "to the dm")
        self.lst.flush_outbox()
        later = self.api.bodies()[n:]
        self.assertTrue(later)
        for b in later:
            if b["channel"] == CH and not b.get("thread_ts") and b.get("mrkdwn") is not False:
                continue
            with self.subTest(text=b["text"][:30]):
                self.assertFalse([x for x in b.get("blocks") or [] if x.get("block_id") == "reply"], b)
        self.assertTrue(root["blocks"][-1]["block_id"] == "reply")


class DoneWhenHome(H.HomeBase):
    """spec.md Done when: Home Message values dropped silently, Message in channel when the channel is gone."""

    def test_values_dropped_silently(self):
        row = "-:" + SPACE
        for value in (row + ":Channel", row + ":chan", row + ":channel:x", row + ":", row + ":dm", "mac:" + SPACE + ":channel"):
            with self.subTest(value=value):
                before = len(self.api.calls)
                self.assertEqual(self.press("home-msg", value), [])
                self.assertFalse([c for c in self.api.calls[before:] if c[0] == "views.open"])
        for aid in ("home-thread", "home-chan"):
            with self.subTest(aid=aid):
                before, sends = len(self.api.calls), len(self.hc.sends())
                self.assertEqual(self.press(aid, row), [])
                self.assertEqual((self.api.calls[before:], len(self.hc.sends())), ([], sends))

    def test_message_in_channel_unlinked_or_refused(self):
        token = self.opened_box("home-msg", "-:{}:channel".format(SPACE))["private_metadata"]
        self.lst.config["channels"] = {}
        sends = len(self.hc.sends())
        self.assertEqual(self.submit(token, "hi", "pa-message"), ["Not sent: Proj has no channel now; click Message in DM."])
        self.assertEqual(len(self.hc.sends()), sends)
        self.lst.config = sl.read_config()
        self.api.errors[("chat.postMessage", T.CH)] = "is_archived"
        token = self.opened_box("home-msg", "-:{}:channel".format(SPACE))["private_metadata"]
        self.assertEqual(self.submit(token, "hi", "pa-message")[-1], "Not sent: channel {} refused it (is_archived).".format(T.CH))
        self.assertEqual(self.api.bodies()[-1]["channel"], DM)
        self.assertEqual(len(self.hc.sends()), sends)


class TsDocs(unittest.TestCase):
    def test_the_agent_is_told_to_answer_in_the_messages_thread(self):
        with open(os.path.join(T.REPO, "runtime", "core", "reference", "phone.md"), encoding="utf-8") as f:
            text = " ".join(f.read().split())
        self.assertIn("A `[Slack]` message marked `(sent <time>, ts <ts>)` is top level: answer it in its own thread with "
                      "`pa-slack-say --space <id> --thread <ts>`", text)


class ChannelDocs(unittest.TestCase):
    """R10: groups:history and message.groups are optional, for typing plainly in a linked channel; HELP says how a
    linked channel is read once, and points to that README text."""

    def section(self):
        with open(os.path.join(T.REPO, "README.md"), encoding="utf-8") as f:
            return " ".join(f.read().split("## Slack, live")[1].split("\n## ")[0].split())

    def test_readme_says_groups_history_is_optional(self):
        s = self.section()
        required = s.split("Eight bot scopes")[1].split("optional")[0]
        self.assertNotIn("groups:history", required)
        self.assertIn("`groups:history` (with the `message.groups` event): you may type in a linked channel without "
                      "@mentioning the app", s)

    def test_help_says_how_a_linked_channel_is_read_once(self):
        self.assertNotIn("every message goes to its agent", sl.HELP)
        self.assertIn("unless it has groups:history (README)", sl.HELP)
        self.assertEqual([x for x in sl.HELP.splitlines() if len(x) > 120], [])


if __name__ == "__main__":
    unittest.main()

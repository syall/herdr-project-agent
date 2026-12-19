"""pa-slack-live: 💤 on the person's own message for an offline machine, rosters with a head and a full text, and Home
from the Herdr app's spaces (gui-spaces.json, carried in the roster's gui), with the mixed-version cases.

Run: python3 -m unittest -v tests/test_pa_slack_gui.py
The fakes are tests/test_pa_slack_live.py's and tests/test_pa_slack_home.py's.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_slack_live as T  # noqa: E402
import test_pa_slack_home as H  # noqa: E402

sl, pa = T.sl, T.pa
SPACE, MAC_SPACE, DM, CH, NOW = T.SPACE, T.MAC_SPACE, T.DM, T.CH, T.NOW


def tearDownModule():
    T.tearDownModule()


class Offline(T.Two):
    """mac's roster is 12 min old: desktop, the primary, holds messages for MacAgent."""

    def setUp(self):
        super().setUp()
        self.lst = self.m["desktop"]
        self.lst.react = self.lst.customize = True
        self.age("mac", 12 * 60)
        self.sync("desktop")

    def reactions(self, before=0):
        return [b for m, _t, b in self.lst.t_api.calls[before:] if m == "reactions.add"]

    def test_r5_a_dm_message_for_an_offline_machine_gets_zzz_and_no_text(self):
        env = self.envelope("MacAgent: hi")
        ts = env["payload"]["event"]["ts"]
        got = self.both(env, only=["desktop"])
        self.assertEqual(got, {"desktop": []})
        self.assertEqual(self.reactions(), [{"channel": DM, "timestamp": ts, "name": "zzz"}])
        self.assertEqual(sl.OFFLINE_EMOJI, "zzz")
        env = self.envelope("MacAgent: again")  # each message gets its own, no throttle
        self.assertEqual(self.both(env, only=["desktop"]), {"desktop": []})
        self.assertEqual([r["timestamp"] for r in self.reactions()], [ts, env["payload"]["event"]["ts"]])

    def test_r5_a_channel_message_for_an_offline_machine_gets_zzz_on_it(self):
        self.m["mac"].config["channels"] = {MAC_SPACE: CH}
        self.m["mac"].roster_write_at = None
        self.sync()
        self.age("mac", 12 * 60)
        self.sync("desktop")
        env = self.envelope("hello", channel=CH, channel_type="channel")
        self.assertEqual(self.both(env, only=["desktop"]), {"desktop": []})
        self.assertEqual(self.reactions(), [{"channel": CH, "timestamp": env["payload"]["event"]["ts"], "name": "zzz"}])

    def test_r5_failures_fall_back_to_the_text_notice(self):
        for code, text in (("already_reacted", False), ("internal_error", True), ("missing_scope", True)):
            with self.subTest(code=code):
                self.lst.react, self.lst.noticed = True, {}
                self.lst.t_api.errors[("reactions.add", DM)] = code
                got = self.both(self.envelope("MacAgent: hi"), only=["desktop"])["desktop"]
                self.assertEqual(bool(got), text, got)
                if text:
                    self.assertTrue(got[0].startswith("MacAgent is on mac, not seen since "), got)
                self.assertEqual(self.lst.react, code != "missing_scope")
        self.lst.t_api.errors.clear()
        before = len(self.lst.t_api.calls)
        got = self.both(self.envelope("MacAgent: once more"), only=["desktop"])  # react off: the notice's throttle
        self.assertEqual((got, self.reactions(before)), ({"desktop": []}, []))

    def test_r5_a_ts_that_does_not_fit_gets_the_text(self):
        for ts in (None, "", "abc"):
            with self.subTest(ts=ts):
                self.lst.noticed = {}
                before = len(self.lst.t_api.calls)
                self.lst.offline("MacAgent", "mac", DM, ts)
                self.assertEqual(self.reactions(before), [])
                self.assertTrue(self.lst.t_api.posts()[-1].startswith("MacAgent is on mac, not seen since "))

    def test_r5_a_fresh_roster_or_a_machine_that_is_not_the_primary_does_nothing(self):
        self.sync()
        before = len(self.lst.t_api.calls)
        self.lst.offline("MacAgent", "mac", DM, "1797500000.000100")
        self.assertEqual(self.lst.t_api.calls[before:], [])
        mac = self.m["mac"]
        mac.react, mac.primary = True, lambda: False
        self.age("desktop", 12 * 60)
        self.sync("mac")
        before = len(mac.t_api.calls)
        mac.offline("Proj", "desktop", DM, "1797500000.000100")
        self.assertEqual(mac.t_api.calls[before:], [])

    def test_r6_a_box_for_an_offline_machine_keeps_the_text(self):
        token = "f" * 32
        self.lst.foreign[token], self.lst.foreign_msg[token] = self.clock.m, "mac"
        p = {"type": "view_submission", "user": {"id": T.OWNER, "team_id": T.TEAM}, "team": {"id": T.TEAM},
             "enterprise": {"id": T.ENT}, "view": {"callback_id": "pa-message", "private_metadata": token,
                                                   "state": {"values": {"words": {"w": {"value": "hi"}}}}}}
        before = len(self.lst.t_api.calls)
        self.assertEqual(self.lst.click_check(p), ("tell", None, "Kept: mac is offline; delivered when it is back."))
        self.assertEqual(self.reactions(before), [])


class Rosters(T.Two):
    """A roster as a head (ROSTER_HEAD_MAX, what an older listener reads) and a full text (ROSTER_MAX)."""

    def many(self, n=80):
        return [(SPACE, "agent-{:03d}-{}".format(k, "x" * 50), "/d") for k in range(n)]

    def puts(self, name="desktop"):
        return [r for op, r in self.m[name].t_prog.calls if op == "roster-put"]

    def test_r8_a_roster_that_fits_the_head_is_sent_alone(self):
        self.assertEqual((sl.ROSTER_HEAD_MAX, sl.ROSTER_MAX), (4096, 16000))
        put = self.puts()[-1]
        self.assertEqual(sorted(put), ["machine", "roster"])
        head, full, left = self.m["desktop"].roster()
        self.assertEqual((head, full, left), (put["roster"], put["roster"], 0))

    def test_r9_head_and_full_from_one_fill_at_the_two_caps(self):
        lst = self.m["desktop"]
        lst.spaces = lambda: self.many()
        head, full, left = lst.roster()
        h, f = json.loads(head), json.loads(full)
        self.assertLessEqual(len(head.encode()), 4096)
        self.assertLessEqual(len(full.encode()), 16000)
        self.assertGreater(len(full.encode()), 4096)
        self.assertEqual(len(f["agents"]) + left, 80)
        self.assertEqual((f["agentsLeft"], left), (0, 0))
        self.assertGreater(h["agentsLeft"], 0)
        self.assertEqual(h["agents"], f["agents"][:len(h["agents"])])  # the same order
        lst.roster_write_at = None
        lst.roster_check_at = None
        lst.roster_due()
        put = self.puts()[-1]
        self.assertEqual((put["roster"], put["full"]), (head, full))
        lst.spaces = lambda: self.many(300)
        head, full, left = lst.roster()
        self.assertLessEqual(len(full.encode()), 16000)
        self.assertGreater(left, 0)
        self.assertEqual(json.loads(full)["agentsLeft"], left)
        self.assertEqual(lst.status["rosterLeftOut"], None)
        lst.roster_check_at = None
        lst.roster_due()
        self.assertEqual(lst.status["rosterLeftOut"], left)

    def test_r9_the_full_is_read_by_the_other_machine(self):
        self.m["desktop"].spaces = lambda: self.many()
        self.m["desktop"].roster_write_at = None
        self.sync()
        r = self.m["mac"].others()["desktop"]
        self.assertEqual((len(r["agents"]), r["agentsLeft"]), (80, 0))
        self.assertNotIn("more on desktop not shown", " ".join(H.texts(self.m["mac"].home_view())))

    def test_r9_full_error_is_shown_until_a_put_without_it(self):
        lst = self.m["desktop"]
        lst.spaces = lambda: self.many()
        for code, shown in (("AccessDeniedException", "AccessDeniedException"), ("<b>", "failed"), ("x" * 70, "failed"),
                            (3, "failed")):
            with self.subTest(code=code):
                lst.t_prog.full_error = code
                lst.roster_write_at = lst.roster_check_at = None
                lst.roster_due()
                self.assertEqual(lst.status["rosterFull"], shown)
                self.assertIn("roster: only the first 4096 bytes are shared ({})".format(shown), self.status_lines(lst))
        lst.t_prog.full_error = None
        lst.roster_write_at = lst.roster_check_at = None
        lst.roster_due()
        self.assertIsNone(lst.status["rosterFull"])
        self.assertFalse([x for x in self.status_lines(lst) if "only the first" in x])

    def status_lines(self, lst):
        return sl.queue_status(lst.status, NOW)

    def test_r9_mv3_an_old_stack_falls_back_to_the_head(self):
        lst = self.m["desktop"]
        lst.spaces = lambda: self.many()
        lst.t_prog.full_error = "AccessDeniedException"
        self.sync()
        r = self.m["mac"].others()["desktop"]
        self.assertGreater(r["agentsLeft"], 0)  # the head: what fits 4096
        self.assertEqual(len(self.rosters["desktop"]), 2)

    def test_r9_mv2_an_old_program_drops_the_full(self):
        lst = self.m["desktop"]
        lst.spaces = lambda: self.many()
        lst.t_prog.old = True
        self.sync()
        r = self.m["mac"].others()["desktop"]
        self.assertGreater(r["agentsLeft"], 0)
        self.assertIsNone(lst.status["rosterFull"])

    def test_r9_queue_limits(self):
        self.assertEqual((sl.QUEUE_LIMITS["roster-put"][0], sl.QUEUE_LIMITS["roster-list"][0]), (90, 45))

    def test_r10_full_first_then_the_head(self):
        good = json.loads(self.rosters["mac"][0])
        head = json.dumps(good)
        full = json.dumps(dict(good, agents=[dict(good["agents"][0], spaceName="From full")]))
        entry = {"name": "mac", "value": head, "modified": self.clock.t}
        self.assertEqual(sl.roster_of(dict(entry, full=full), NOW)["agents"][0].get("spaceName"), "From full")
        bad_fulls = (3, None, "x" * 16001, "not json", "[]", json.dumps(dict(good, machine="desktop")),
                     json.dumps(dict(good, v=2)), json.dumps(dict(good, host="bad host")),
                     json.dumps(dict(good, pad="y" * 16000)))
        for bad in bad_fulls:
            with self.subTest(full=str(bad)[:40]):
                r = sl.roster_of(dict(entry, full=bad), NOW)
                self.assertIsNotNone(r)
                self.assertNotEqual(r["agents"][0].get("spaceName"), "From full")
        self.assertEqual(sl.roster_of(dict(entry, value="nope", full=full), NOW)["agents"][0]["spaceName"], "From full")
        self.assertIsNone(sl.roster_of(dict(entry, value="nope", full="nope"), NOW))
        big = json.dumps(dict(good, pad="y" * 9000))
        self.assertIsNotNone(sl.roster_of(dict(entry, value=big), NOW))  # a head up to ROSTER_MAX
        self.assertIsNone(sl.roster_of(dict(entry, value=json.dumps(dict(good, pad="y" * 16000))), NOW))

    def test_r9_a_state_only_change_is_put_at_most_once_a_minute(self):
        lst = self.m["desktop"]
        base = json.loads(lst.roster()[0])

        def texts(state, name="Proj"):
            r = dict(base, agents=[dict(a, state=state, name=name) for a in base["agents"]])
            text = json.dumps(r, sort_keys=True, separators=(",", ":"))
            return text, text, 0
        lst.roster = lambda: texts("idle")
        lst.roster_write_at = lst.roster_check_at = None
        lst.roster_due()
        n = len(self.puts())
        for step, state, put in ((30, "working", False), (29, "idle", False), (1, "working", True), (5, "idle", False)):
            with self.subTest(step=step, state=state):
                self.clock.m += step
                lst.roster = lambda s=state: texts(s)
                lst.roster_check_at = None
                lst.roster_due()
                self.assertEqual(len(self.puts()), n + put)
                n = len(self.puts())
        self.clock.m += 5  # any other change: at once
        lst.roster = lambda: texts("working", "Renamed")
        lst.roster_check_at = None
        lst.roster_due()
        self.assertEqual(len(self.puts()), n + 1)
        self.assertIn("Renamed", self.puts()[-1]["roster"])
        self.assertEqual(sl.ROSTER_STATE_EVERY, 60)

    def test_mv1_mv5_an_entry_without_full_reads_as_today(self):
        entry = {"name": "mac", "value": self.rosters["mac"][0], "modified": self.clock.t}
        self.assertEqual(sl.roster_of(entry, NOW)["agents"][0]["name"], "MacAgent")
        head, _full, _left = self.m["desktop"].roster()
        self.assertLessEqual(len(head.encode()), 4096)  # what an older listener reads, at today's cap


NO_PA, MAC_ONLY = "sp9cccccccccccc", "sp8dddddddddddd"  # spaces the app has, with no registry entry


class GuiFile(T.Base):
    """read_gui: gui-spaces.json on this machine, the keeper's list of the Herdr app's spaces."""

    def setUp(self):
        super().setUp()
        self.clear()
        self.addCleanup(self.clear)

    def clear(self):
        os.remove(self.write(""))

    def write(self, value):
        p = os.path.join(pa.ROOT, "gui-spaces.json")
        if os.path.islink(p) or os.path.isfile(p):
            os.remove(p)
        elif os.path.isdir(p):
            os.rmdir(p)
        with open(p, "w") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))
        return p

    def entry(self, spaces, at=None):
        return {"at": NOW * 1000 if at is None else at, "spaces": spaces}

    def test_r16_a_good_file(self):
        self.write({"v": 1, "machines": {"": self.entry([{"id": SPACE, "name": "Proj"}, {"id": NO_PA}]),
                                         "macbox": self.entry([{"id": MAC_SPACE, "name": "Mac things"}])}})
        self.assertEqual(sl.read_gui(NOW), {"": [{"id": SPACE, "name": "Proj"}, {"id": NO_PA}],
                                            "macbox": [{"id": MAC_SPACE, "name": "Mac things"}]})

    def test_r16_mv6_mv9_files_ignored_whole(self):
        self.assertEqual(sl.read_gui(NOW), {})  # no file (an older mod)
        good = {"": self.entry([{"id": SPACE}])}
        for bad in ("not json", "[]", {"v": 2, "machines": good}, {"v": "1", "machines": good}, {"v": 1, "machines": []},
                    {"v": 1, "machines": {"k{}".format(i): self.entry([]) for i in range(17)}},
                    {"v": 1, "machines": {"a": self.entry([{"id": SPACE}] * 40), "b": self.entry([{"id": NO_PA}] * 25)}}):
            with self.subTest(bad=str(bad)[:60]):
                self.write(bad)
                self.assertEqual(sl.read_gui(NOW), {})
        p = self.write({"v": 1, "machines": good})
        os.rename(p, p + ".real")
        os.symlink(p + ".real", p)
        self.assertEqual(sl.read_gui(NOW), {})  # a symlink
        os.remove(p)
        os.mkdir(p)
        self.assertEqual(sl.read_gui(NOW), {})  # a folder
        os.rmdir(p)

    def test_r16_keys_dropped(self):
        ok = [{"id": SPACE}]
        machines = {"": self.entry(ok), "k" * 65: self.entry(ok), "a\nb": self.entry(ok),
                    "nat": {"spaces": ok}, "str": {"at": "1", "spaces": ok}, "old": self.entry(ok, (NOW - 8 * 86400) * 1000),
                    "ahead": self.entry(ok, (NOW + 2 * 86400) * 1000), "nolist": {"at": NOW * 1000, "spaces": {}},
                    "k" * 64: self.entry(ok), "week": self.entry(ok, (NOW - 6 * 86400) * 1000)}
        self.write({"v": 1, "machines": machines})
        self.assertEqual(sorted(sl.read_gui(NOW)), sorted(["", "k" * 64, "week"]))

    def test_r16_entries_and_names(self):
        spaces = [{"id": "../" + SPACE}, {"id": "SPabcdef01"}, {"id": "sp" + "a" * 7}, {"id": "mac/" + SPACE}, {"id": 3}, 3,
                  {"id": SPACE, "name": "first"}, {"id": SPACE, "name": "second"}]
        for i, name in enumerate(("R&D", "<b>x</b>", "a|b", "a\nb", "n" * 81, "", 3)):
            spaces.append({"id": "sp{:010x}".format(i + 1), "name": name})
        self.write({"v": 1, "machines": {"": self.entry(spaces)}})
        got = sl.read_gui(NOW)[""]
        self.assertEqual(got[0], {"id": SPACE, "name": "first"})
        self.assertEqual(got[1:], [{"id": "sp{:010x}".format(i + 1)} for i in range(7)])

    def test_r16_gui_lists_reads_a_roster_value_the_same_way(self):
        self.assertEqual(sl.gui_lists({"": [{"id": SPACE, "name": "<b>"}, {"id": "x"}]}), {"": [{"id": SPACE}]})
        for bad in ([], "x", None, {"k{}".format(i): [] for i in range(17)}, {"a": [{"id": SPACE}] * 65}):
            self.assertEqual(sl.gui_lists(bad), {})


class Gui(T.Two):
    """desktop runs the Herdr app: its list covers itself ("") and mac (the app's machine "macbox")."""

    def setUp(self):
        super().setUp()
        self.lists = {"": [{"id": SPACE, "name": "App Proj"}, {"id": NO_PA, "name": "No PA"}],
                      "macbox": [{"id": MAC_SPACE, "name": "App Mac"}, {"id": MAC_ONLY, "name": "Mac only"}]}
        self.base = {n: json.dumps(self.m[n].home_view()) for n in self.m}
        self.m["desktop"].gui = lambda: self.lists
        self.m["desktop"].roster_write_at = None
        self.sync()

    def view(self, name="desktop"):
        return self.m[name].home_view()

    def row(self, blocks, text):
        return [b for b in blocks if b["type"] == "section" and text in b["text"]["text"]]

    def test_r16_the_list_rides_the_roster(self):
        self.assertEqual(json.loads(self.rosters["desktop"][0])["gui"], self.lists)
        self.assertEqual(self.m["mac"].others()["desktop"]["gui"], self.lists)
        self.assertNotIn("gui", json.loads(self.rosters["mac"][0]))  # no file there: no key

    def test_r16_a_list_too_big_for_the_roster_is_left_out_whole(self):
        lst = self.m["desktop"]
        lst.gui = lambda: {"k{}".format(i): [{"id": "sp{:010x}".format(i * 8 + j), "name": "n" * 80} for j in range(4)]
                           for i in range(16)}
        lst.spaces = lambda: [(SPACE, "agent-{:03d}-{}".format(k, "x" * 50), "/d") for k in range(110)]
        head, full, _left = lst.roster()
        self.assertNotIn("gui", json.loads(head))
        self.assertTrue("gui" not in json.loads(full) or len(json.loads(full)["gui"]) == 16)

    def test_r16_a_rosters_gui_is_used_for_7_days(self):
        entry = {"name": "desktop", "value": self.rosters["desktop"][0]}
        for age, want in ((7 * 86400 - 1, self.lists), (7 * 86400, {}), (13 * 86400, {})):
            with self.subTest(age=age):
                r = sl.roster_of(dict(entry, modified=NOW - age), NOW)
                self.assertEqual((r["gui"], r["agents"][0]["name"]), (want, "Proj"))

    def test_r9_cards_fill_the_head_before_the_gui(self):
        lst = self.m["desktop"]
        agents = [{"name": "agent{}".format(i), "aliases": [], "channel": None, "status": "running", "emoji": None,
                   "space": "sp{:010x}".format(i)} for i in range(10)]
        cards = [{"agent": "agent{}".format(i % 10), "space": "sp{:010x}".format(i % 10), "id": "d-{}".format(i),
                  "q": "Question number {} about something to decide here".format(i) + "x" * 60,
                  "created": 1797400000 + i, "sha": "0" * 12, "opts": ["Yes", "No"]} for i in range(12)]
        gui = {"": [{"id": "sp{:010x}".format(i), "name": "Space name {}".format(i)} for i in range(30)]}
        sec = {"agents": agents, "cards": cards}
        bare = json.loads(lst.fill(sec, [], {}, sl.ROSTER_HEAD_MAX)[0])
        head = json.loads(lst.fill(sec, [], gui, sl.ROSTER_HEAD_MAX)[0])
        full = json.loads(lst.fill(sec, [], gui, sl.ROSTER_MAX)[0])
        self.assertEqual((len(bare["cards"]), bare["cardsLeft"]), (12, 0))
        self.assertEqual((head["cards"], head["cardsLeft"]), (bare["cards"], 0))
        self.assertNotIn("gui", head)  # no room left after the cards
        self.assertEqual((full["gui"], len(full["cards"])), (gui, 12))

    def test_r17_cover_on_both_machines(self):
        want = {"desktop": {SPACE: "App Proj", NO_PA: "No PA"}, "mac": {MAC_SPACE: "App Mac", MAC_ONLY: "Mac only"}}
        self.assertEqual(self.m["desktop"].gui_cover(), want)
        self.assertEqual(self.m["mac"].gui_cover(), want)

    def test_r17_keys_that_map_to_no_machine_or_two_are_ignored(self):
        pi = {"v": 1, "machine": "pi", "host": "pi.example", "home": 1,
              "agents": [{"name": "PiAgent", "aliases": [], "channel": None, "space": MAC_SPACE}]}
        self.rosters["pi"] = (json.dumps(pi), self.clock.t)
        self.sync("desktop")
        self.lists = {"x": [{"id": NO_PA}], "two": [{"id": MAC_SPACE}]}
        self.assertEqual(self.m["desktop"].gui_cover(), {})
        self.lists = {"mine": [{"id": SPACE}]}  # the writer's own spaces under a name: not the writer, so no machine
        self.assertEqual(self.m["desktop"].gui_cover(), {})

    def test_r17_the_empty_key_covers_its_writer_and_names_come_first_by_machine(self):
        self.m["mac"].gui = lambda: {"": [{"id": MAC_SPACE, "name": "Mac's own"}]}
        self.m["mac"].roster_write_at = None
        self.sync()
        cover = self.m["desktop"].gui_cover()
        self.assertEqual(cover["mac"][MAC_SPACE], "App Mac")  # desktop's list first by machine name
        self.lists = {"": [{"id": SPACE}]}
        self.assertEqual(self.m["desktop"].gui_cover()["mac"], {MAC_SPACE: "Mac's own"})

    def test_r18_rows_named_and_spaces_with_no_project_agent(self):
        blocks = self.view()
        t = H.texts(blocks)
        self.assertTrue(any("*App Proj \u00b7 Proj* \u00b7 idle" in x for x in t), t)
        self.assertTrue(any("*App Mac \u00b7 MacAgent* \u00b7 idle" in x for x in t), t)
        for name, space, token in (("No PA", NO_PA, "desktop"), ("Mac only", MAC_ONLY, "mac")):
            row = self.row(blocks, "*{}* \u00b7 no Project Agent".format(name))
            self.assertEqual(len(row), 1, t)
            k = blocks.index(row[0])
            self.assertEqual(row[0]["accessory"]["value"], "{}:{}".format(token, space))
            self.assertEqual(H.buttons(blocks[k:k + 2]), [("home-refresh", "{}:{}".format(token, space)),
                                                          ("home-msg", "{}:{}".format(token, space))])
            self.assertEqual([e["action_id"] for e in blocks[k + 1]["elements"]], ["home-msg"])  # no links
        on_mac = H.texts(self.view("mac"))
        self.assertTrue(set(x for x in t if "no Project Agent" in x) <= set(on_mac), on_mac)

    def test_r18_a_space_the_app_no_longer_has_goes_with_its_cards(self):
        self.lists = {"": [{"id": NO_PA}], "macbox": self.lists["macbox"]}
        t = H.texts(self.view())
        self.assertFalse([x for x in t if "*Proj*" in x or "App Proj" in x], t)
        self.assertFalse([x for x in t if x.startswith("Card d-1")], t)
        self.assertNotIn("need you", H.heads(self.view())[0])  # desktop's count without d-1
        self.lists = {"": [], "macbox": self.lists["macbox"]}
        self.assertNotIn("need you", H.heads(self.view())[0])
        self.assertFalse([x for x in H.texts(self.view()) if "\u00b7 idle" in x and "Mac" not in x])

    def test_r18_a_stopped_space_shows_the_apps_name_and_markup_is_escaped(self):
        self.lists[""][0]["name"] = "Proj"
        self.lists[""][1]["name"] = "R and D"
        with T.mock.patch.object(pa, "launcher_alive", lambda *a, **k: False):
            self.m["desktop"].statuses_at = None
            t = H.texts(self.view())
        self.assertTrue(any(x.endswith("*Proj* \u00b7 stopped") for x in t), t)
        self.lists[""] = [{"id": NO_PA}]
        self.assertIn("*{}* \u00b7 no Project Agent".format(NO_PA), " ".join(H.texts(self.view())))

    def test_r18_mv5_mv6_uncovered_machines_are_as_today(self):
        self.lists = {}
        self.m["desktop"].roster_write_at = None
        self.sync()
        self.assertEqual(json.dumps(self.view()), self.base["desktop"])
        self.assertEqual(json.dumps(self.view("mac")), self.base["mac"])

    def test_r18_a_machine_without_home_buttons_shows_the_row_bare(self):
        r = json.loads(self.rosters["mac"][0])
        del r["home"]
        self.rosters["mac"] = (json.dumps(r), self.clock.t)
        self.sync("desktop")
        blocks = self.view()
        row = self.row(blocks, "*Mac only* \u00b7 no Project Agent")
        self.assertEqual(len(row), 1)
        self.assertNotIn("accessory", row[0])
        self.assertFalse([x for x in H.buttons(blocks) if x[1] == "mac:" + MAC_ONLY])

    def test_r18_limits_hold_with_many_gui_rows(self):
        self.lists = {"": [{"id": "sp{:010x}".format(i), "name": "space {}".format(i)} for i in range(64)]}
        blocks = self.view()
        self.assertLessEqual(len(blocks), sl.HOME_BLOCKS)
        self.assertLessEqual(len(json.dumps({"type": "home", "blocks": blocks})), sl.HOME_BYTES)

    def got(self, space, extra=None):
        return ("home", "msg", space, None, None, None, "trig", extra or {"to": "dm"})

    def test_r19_the_box_for_a_space_with_no_project_agent(self):
        lst = self.m["desktop"]
        box, context = lst.home_box(self.got(NO_PA))
        self.assertEqual((box["space"], box["name"], box["to"], box.get("gui"), context), (NO_PA, "No PA", "dm", True, "To No PA"))
        self.assertEqual(lst.home_box(self.got(NO_PA, {"to": "channel"})), (None, "Not done: No PA has no Project Agent; click Message."))
        self.assertEqual(lst.home_box(self.got(MAC_ONLY)), (None, "Not done: no agent is named {}.".format(MAC_ONLY)))
        self.assertEqual(lst.home_box(self.got("sp7eeeeeeeeeeee")), (None, "Not done: no agent is named sp7eeeeeeeeeeee."))
        self.assertEqual(self.m["mac"].home_box(self.got(MAC_ONLY))[0]["name"], "Mac only")

    def test_r19_mv8_a_click_on_another_or_an_older_machine(self):
        mac = self.m["mac"]
        p = H.home_env("home-msg", "desktop:" + NO_PA, self.clock.t)["payload"]
        self.assertEqual(mac.click_check(p)[0], "drop")  # desktop's own
        mac.gui_cover = lambda: {}  # an older listener: no cover
        self.assertEqual(mac.home_box(self.got(MAC_ONLY)), (None, "Not done: no agent is named {}.".format(MAC_ONLY)))

    def test_r19_the_message_waits_for_a_project_agent(self):
        lst = self.m["desktop"]
        lst.react = lst.customize = True
        box, _c = lst.home_box(self.got(NO_PA))
        before = len(lst.t_api.calls)
        lst.home_message(box, "hello there")
        calls = lst.t_api.calls[before:]
        root = [b for m, _t, b in calls if m == "chat.postMessage"]
        self.assertEqual([(b["channel"], b["text"]) for b in root], [(DM, "No PA: hello there")])
        self.assertNotIn("thread_ts", root[0])
        self.assertEqual([b["name"] for m, _t, b in calls if m == "reactions.add"], [sl.WAIT_EMOJI])
        w = lst.state["waiting"][-1]
        self.assertEqual((w["space"], w["name"], w["words"], w["channel"]), (NO_PA, "No PA", "hello there", DM))
        self.assertTrue(sl.waiting_item(w))
        lst.react = False
        lst.home_message(box, "again")
        self.assertEqual(lst.t_api.posts()[-1], "Waiting: No PA has no Project Agent yet; it gets this when one runs.")
        sends = len(self.hc.sends())
        lst.waiting_at = None
        lst.waiting_due()
        self.assertEqual(len(self.hc.sends()), sends)  # never starts an agent
        T.make_space(NO_PA, name="Fresh", terminal="t7")
        lst.rows = lambda: [r for r in sl.Listener.rows(lst) if r["space"] in (SPACE, NO_PA)]

        def hc(argv, timeout=30):
            if argv[0] == "get" and argv[1] == "t7":
                self.hc.calls.append(argv)
                return 0, json.dumps({"state": "live", "labels": {"herdr.pa": NO_PA}, "status": {"state": "idle"}}), ""
            return self.hc(argv, timeout)
        with T.mock.patch.object(T.pa_phone, "call_hc", hc):
            lst.react, lst.waiting_at, lst.statuses_at = True, None, None
            lst.waiting_due()
            got = [c for c in self.hc.sends() if c[1] == "t7"]
            self.assertEqual(len(got), 2, self.hc.sends())
            self.assertIn("hello there", " ".join(got[0]))
            self.assertEqual(lst.state["waiting"], [])
            lst.waiting_at = None
            lst.waiting_due()
            self.assertEqual(len([c for c in self.hc.sends() if c[1] == "t7"]), 2)  # handed once


class Readme(unittest.TestCase):
    def test_r7_r8_r20_the_readme_says_so(self):
        with open(os.path.join(T.REPO, "README.md"), encoding="utf-8") as f:
            text = " ".join(f.read().split())
        for words in ("gets 💤 (`zzz`): it waits in that machine's queue, the 💤 stays",
                      '`{"fullError": <code>}` when the roster was stored and the full text was not.',
                      "A program that knows nothing of `full` ignores it",
                      "`~/.config/herdr-pa/gui-spaces.json`", "`<name> · no Project Agent`",
                      "A list is used for 7 days after the app last wrote it",
                      "quit and reopen the Herdr app (or reload the mod)",
                      "`roster: only the first 4096 bytes are shared`",
                      "(4 KB on a stack that does not take more"):
            self.assertIn(words, text)
        self.assertNotRegex(text, r"groups:read")


if __name__ == "__main__":
    unittest.main()

"""pa-slack-live: the New thread global shortcut (callback pa-new): a placeholder form opened at once, filled with
new's picker by one listener, and its submission starting a thread as Home's Start thread does.

Run: python3 -m unittest -v tests/test_pa_slack_t260.py
The fakes are tests/test_pa_slack_live.py's, test_pa_slack_home.py's and test_pa_slack_t258.py's.
"""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_slack_live as T  # noqa: E402
import test_pa_slack_t258 as R  # noqa: E402

sl = T.sl
SPACE, SPACE2, MAC_SPACE, DM, CH, OWNER, TEAM, ENT = T.SPACE, T.SPACE2, T.MAC_SPACE, T.DM, T.CH, T.OWNER, T.TEAM, T.ENT
STARTED = R.STARTED
EXPIRED = "Not started: the New thread form expired; open it again."
TOKEN = re.compile(r"[0-9a-f]{32}")
PLACEHOLDER = "Finding your agents\u2026 If this stays, close it and send `new` in the DM."
HELP_LINE = "New thread (the + / \u26a1 menu in Slack's message box): the same picker in a small form"


def tearDownModule():
    T.tearDownModule()


def shortcut(callback="pa-new", ptype="shortcut", user=OWNER, team=TEAM, ent=ENT, trigger="trig-sc", drop=()):
    p = {"type": ptype, "callback_id": callback, "trigger_id": trigger, "action_ts": "1797500000.000001",
         "user": {"id": user, "team_id": team}, "team": {"id": team}, "enterprise": {"id": ent}}
    for k in drop:
        p.pop(k, None)
    return p


VIEWS = iter(range(10 ** 6))


def submission(value, meta, vtype="modal", callback="pa-new", user=OWNER, values=None, drop_state=False, view_id=None):
    view = {"type": vtype, "id": view_id or "V{}".format(next(VIEWS)), "callback_id": callback, "private_metadata": meta, "external_id": "e" * 32,
            "state": {"values": values if values is not None else {"agent": {"a": {
                "type": "static_select", "selected_option": {"text": {"type": "plain_text", "text": "x"},
                                                             "value": value}}}}}}
    if drop_state:
        view.pop("state")
    if meta is None:
        view.pop("private_metadata")
    return {"type": "view_submission", "user": {"id": user, "team_id": TEAM}, "team": {"id": TEAM},
            "enterprise": {"id": ENT}, "view": view}


def old_cmd_new_options(lst):
    """cmd_new's options as the code before this change built them (V6: the menu is byte-identical)."""
    picks = [(r["name"], lst.machine, "{}:{}".format(lst.token(), r["space"])) for r in lst.rows()
             if sl.running(r) and r["terminal"]]
    for m, r in sorted(lst.others().items()):
        if r.get("code") is not None and lst.fresh(r):
            picks += [(a["name"], m, "{}:{}".format(m, a["space"])) for a in r["agents"]
                      if a.get("status") in ("running", "blocked", "done") and isinstance(a.get("space"), str)
                      and sl.SPACE_ID.fullmatch(a["space"])]
    twice = {n for n, _m, _v in picks if sum(n == x for x, _o, _w in picks) > 1}
    return [{"text": {"type": "plain_text", "text": sl.cut(sl.one_line(" \u00b7 ".join(
        [n] + ([lst.machine_label(m)] if m else []) + [v.partition(":")[2]] if n in twice else [n])), 72)},
             "value": v} for n, m, v in picks[:sl.PICK_MAX]]


def select(view):
    inputs = [b for b in view["blocks"] if b["type"] == "input"]
    if not inputs:
        return None
    assert len(inputs) == 1 and inputs[0]["block_id"] == "agent", inputs
    return inputs[0]


class Socket(R.Base):
    """Socket transport (machine "-"): Proj (SPACE) linked to CH, Other (SPACE2) unlinked, both running."""

    def env(self, payload):
        self.n += 1
        return {"envelope_id": "sc-{}".format(self.n), "type": "interactive", "payload": payload}

    def since(self, before, method):
        return [b for m, _t, b in self.api.calls[before:] if m == method]

    def menu_options(self):
        before = len(self.api.calls)
        self.send("new")
        body = [b for b in self.since(before, "chat.postMessage") if "new-pick" in json.dumps(b.get("blocks") or [])][-1]
        return [e for b in body["blocks"] if b["type"] == "actions" for e in b["elements"]][0]["options"]

    def open_and_fill(self, payload=None):
        before = len(self.api.calls)
        self.deliver(self.env(payload or shortcut()))
        return self.since(before, "views.open"), self.since(before, "views.update")

    def submit(self, value, meta="now", **kw):
        meta = str(int(self.clock.t)) if meta == "now" else meta
        return self.deliver(self.env(submission(value, meta, **kw)))

    def roots(self, before):
        return [b for b in self.since(before, "chat.postMessage") if b.get("text", "").startswith("New thread with")]

    def stop(self, space):
        real = self.lst.rows
        self.lst.rows = lambda: [dict(r, status="stopped") if r["space"] == space else r for r in real()]


class V1Socket(Socket):
    def test_v1_the_shortcut_opens_the_placeholder_then_fills_it_with_news_picker(self):
        before, before_t = len(self.api.calls), self.clock.t
        opens, updates = self.open_and_fill()
        self.assertEqual(len(opens), 1, self.api.calls[before:])
        self.assertEqual(opens[0]["trigger_id"], "trig-sc")
        view = opens[0]["view"]
        token = view["external_id"]
        self.assertTrue(TOKEN.fullmatch(token), token)
        self.assertEqual((view["type"], view["callback_id"], view["title"]["text"]), ("modal", "pa-new", "New thread"))
        self.assertNotIn("submit", view)
        self.assertIsNone(select(view))
        self.assertIn(PLACEHOLDER, json.dumps(view, ensure_ascii=False))
        self.assertIn(("views.open", sl.BOX_TIMEOUT), self.api.timeouts[before:])
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["external_id"], token)
        filled = updates[0]["view"]
        self.assertEqual((filled["type"], filled["callback_id"], filled["submit"]["text"], filled["close"]["text"]),
                         ("modal", "pa-new", "Start", "Cancel"))
        block = select(filled)
        self.assertEqual((block["label"]["text"], block["element"]["type"], block["element"]["action_id"]),
                         ("Agent", "static_select", "a"))
        self.assertTrue(re.fullmatch(r"[0-9]+", filled["private_metadata"]), filled["private_metadata"])
        self.assertTrue(int(before_t) <= int(filled["private_metadata"]) <= self.clock.t)  # the fill's own now
        self.assertEqual(block["element"]["options"], self.menu_options())
        self.assertEqual(sorted(o["value"] for o in block["element"]["options"]), ["-:" + SPACE, "-:" + SPACE2])
        opened_at = [m for m, _t in self.api.times[before:]].index("views.open")
        self.assertLess(opened_at, [m for m, _t in self.api.times[before:]].index("views.update"))

    def test_v1_none_running_fills_a_form_with_no_input_and_no_submit(self):
        self.stop(SPACE)
        self.stop(SPACE2)
        _opens, updates = self.open_and_fill()
        view = updates[0]["view"]
        self.assertIsNone(select(view))
        self.assertNotIn("submit", view)
        self.assertIn("No agent is running.", json.dumps(view))

    def test_v1_box_view_kind_new_is_the_placeholder(self):
        token = "c" * 32
        self.assertEqual(sl.pa_slack_ws.box_view("ignored", token, "new"), sl.pa_slack_ws.new_view(token))
        view = sl.pa_slack_ws.new_view(token)
        self.assertEqual((view["external_id"], view["callback_id"]), (token, "pa-new"))
        self.assertNotIn("submit", view)

    def test_h1_h2_h3_other_shortcuts_open_and_fill_nothing(self):
        cases = [dict(callback="pa-New"), dict(callback="pa-new "), dict(callback="pa-new\n"), dict(callback=""),
                 dict(drop=("callback_id",)), dict(callback=["pa-new"]), dict(callback=7),
                 dict(ptype="message_action"), dict(user=T.OTHER_USER), dict(team="T0OTHER1"), dict(ent="E0OTHER1")]
        for kw in cases:
            with self.subTest(kw=kw):
                before = len(self.api.calls)
                self.assertEqual(self.deliver(self.env(shortcut(**kw))), [])
                self.assertEqual(self.api.calls[before:], [])
        p = shortcut()
        p["team"] = None
        p["user"].pop("team_id")
        before = len(self.api.calls)
        self.assertEqual(self.deliver(self.env(p)), [])
        self.assertEqual(self.api.calls[before:], [])


class V3Submit(Socket):
    def test_v3_a_submission_starts_the_thread_as_start_thread_does(self):
        self.record("chat:write,chat:write.customize,reactions:write")
        self.lst.state["home"] = True
        publishes = len(self.since(0, "views.publish"))
        before = len(self.api.calls)
        self.submit("-:" + SPACE)
        posts = self.since(before, "chat.postMessage")
        self.assertEqual(len(posts), 1, posts)
        p = posts[0]
        self.assertEqual((p["channel"], p["text"], p["username"]), (CH, STARTED.format("Proj"), "Proj"))
        self.assertNotIn("thread_ts", p)
        root = [t for t, r in self.lst.state["threads"].items() if r["text"] == STARTED.format("Proj")]
        self.assertEqual(len(root), 1)
        self.assertGreater(len(self.since(0, "views.publish")), publishes)
        sends = len(self.hc.sends())
        self.chan("my own words", thread_ts=root[0], ts=self.ts())
        self.assertEqual(len(self.hc.sends()), sends + 1)

    def test_v3_same_as_a_home_start_click(self):
        self.record("chat:write,chat:write.customize")
        before = len(self.api.calls)
        self.submit("-:" + SPACE2)
        mine = [(b["channel"], b["text"], b.get("username")) for b in self.since(before, "chat.postMessage")]
        before = len(self.api.calls)
        self.press("home-start", "-:" + SPACE2)
        home = [(b["channel"], b["text"], b.get("username")) for b in self.since(before, "chat.postMessage")]
        self.assertEqual(mine, home)
        self.assertEqual(mine[0][:2], (DM, STARTED.format("Other")))


class V4Refusals(Socket):
    def refused(self, *a, told=(), **kw):
        before, sends = len(self.api.calls), len(self.hc.sends())
        got = self.submit(*a, **kw)
        self.assertEqual(self.roots(before), [])
        self.assertEqual(len(self.hc.sends()), sends)
        self.assertEqual(got, list(told))

    def test_h8_a_home_view_or_another_callback(self):
        self.refused("-:" + SPACE, vtype="home")
        self.refused("-:" + SPACE, vtype=None)
        self.refused("-:" + SPACE, callback="pa-new ")
        self.refused("-:" + SPACE, callback="pa-New")

    def test_h9_malformed_state(self):
        sel = {"type": "static_select", "selected_option": {"value": "-:" + SPACE}}
        for values in ({}, {"agent": {}}, {"agent": {"b": sel}}, {"agent": {"a": {}}},
                       {"agent": {"a": {"selected_option": None}}}, {"agent": {"a": {"selected_option": "-:" + SPACE}}},
                       {"agent": {"a": {"selected_option": {}}}}, {"agent": {"a": {"selected_option": {"value": ""}}}},
                       {"agent": {"a": {"selected_option": {"value": 3}}}}, {"agent": "-:" + SPACE},
                       {"words": {"w": {"value": "-:" + SPACE}}}, []):
            with self.subTest(values=values):
                self.refused("-:" + SPACE, values=values)
        self.refused("-:" + SPACE, drop_state=True)

    def test_h10_value_spellings(self):
        for prefix in ("-", "mac"):
            for value in ("{}:sp123", "{}:SP1AAAAAAAAAAAA", "{}:" + SPACE + "/x", "{}:../" + SPACE, "{}:/abs/" + SPACE,
                          "{}:" + SPACE + ":x", " {}:" + SPACE, "{}:" + SPACE + " ", "{}:", "{}:" + SPACE + "\n",
                          "{}:" + SPACE + "\nx"):
                with self.subTest(value=value.format(prefix)):
                    self.refused(value.format(prefix))
        for value in ("MAC:" + SPACE, "-x:" + SPACE, ":" + SPACE, "--help", "-:Proj"):
            with self.subTest(value=value):
                self.refused(value)

    def test_h11_h12_another_machine_or_the_wrong_token(self):
        self.refused("mac:" + SPACE)
        self.refused("desktop:" + SPACE)

    def test_h13_not_in_the_registry_or_not_running(self):
        self.refused("-:sp3cccccccccccc", told=["Not done: no agent is named sp3cccccccccccc."])
        self.stop(SPACE2)
        self.refused("-:" + SPACE2, told=["Not started: Other is stopped."])

    def test_h14_fill_times(self):
        now = int(self.clock.t)
        for meta in (None, "", "abc", "1e9", "-5", "12.5", "1" * 30, " {}".format(now), "{}\n".format(now), "0x10",
                     "\u0661\u0662"):
            with self.subTest(meta=meta):
                self.refused("-:" + SPACE, meta)
        for ahead in (3600, 61, -601, -sl.BOX_LIFE - 1, None):  # the clock moves on between cases: read it each time
            with self.subTest(ahead=ahead):
                meta = 0 if ahead is None else int(self.clock.t) + ahead
                self.refused("-:" + SPACE, str(meta), told=[EXPIRED])

    def test_h14_the_window_edges_start(self):
        for ahead in (-sl.BOX_LIFE, 60):
            with self.subTest(ahead=ahead):
                self.clock.t = float(int(self.clock.t))
                before = len(self.api.calls)
                self.submit("-:" + SPACE2, str(int(self.clock.t) + ahead))
                self.assertEqual(len(self.roots(before)), 1)

    def test_h15_the_same_envelope_twice_is_one_thread(self):
        env = self.env(submission("-:" + SPACE2, str(int(self.clock.t))))
        before = len(self.api.calls)
        self.deliver(env)
        self.deliver(json.loads(json.dumps(env)))
        self.assertEqual(len(self.roots(before)), 1)

    def test_h15_one_form_under_two_envelopes_is_one_thread(self):
        before = len(self.api.calls)
        self.submit("-:" + SPACE2, view_id="VSAME")
        self.submit("-:" + SPACE2, view_id="VSAME")
        self.assertEqual(len(self.roots(before)), 1)

    def test_h15_a_form_without_a_view_id_starts_nothing(self):
        for vid in ("", 7, None, "drop"):
            with self.subTest(vid=vid):
                payload = submission("-:" + SPACE2, str(int(self.clock.t)))
                if vid == "drop":
                    payload["view"].pop("id")
                else:
                    payload["view"]["id"] = vid
                before = len(self.api.calls)
                self.deliver(self.env(payload))
                self.assertEqual(self.roots(before), [])

    def test_h16_another_member(self):
        self.refused("-:" + SPACE, user=T.OTHER_USER)


class V5Failures(Socket):
    def test_h4_no_trigger_is_told_and_nothing_is_filled(self):
        for kw in (dict(trigger=""), dict(drop=("trigger_id",)), dict(trigger=None)):
            with self.subTest(kw=kw):
                before = len(self.api.calls)
                got = self.deliver(self.env(shortcut(**kw)))
                self.assertEqual(got, ["Could not open the New thread form (invalid_trigger_id); try again."])
                self.assertEqual(self.since(before, "views.open") + self.since(before, "views.update"), [])

    def test_v5_open_failure_is_one_dm_line(self):
        self.api.replies = [{"ok": False, "error": "expired_trigger_id"}]
        before = len(self.api.calls)
        got = self.deliver(self.env(shortcut()))
        self.assertEqual(got, ["Could not open the New thread form (expired_trigger_id); try again."])
        self.assertEqual(self.since(before, "views.update"), [])
        self.assertEqual(self.api.bodies()[-1]["channel"], DM)

    def test_v5_fill_failure_is_one_dm_line(self):
        self.api.errors[("views.update", None)] = "not_found"
        got = self.deliver(self.env(shortcut()))
        self.assertEqual(got, ["Could not fill the New thread form (not_found); close it and send `new`."])
        self.assertEqual(self.api.bodies()[-1]["channel"], DM)


class V6Unchanged(Socket):
    def test_v6_news_menu_is_byte_identical(self):
        want = old_cmd_new_options(self.lst)
        self.assertEqual(json.dumps(self.menu_options()), json.dumps(want))
        real = self.lst.rows
        self.lst.rows = lambda: [dict(r, name="Twin") for r in real()]
        self.assertEqual(json.dumps(self.menu_options()), json.dumps(old_cmd_new_options(self.lst)))
        self.lst.rows = lambda: [{"name": "a{:03d}".format(k), "space": "sp{:013x}".format(k), "status": "running",
                                  "terminal": "t9"} for k in range(150)]
        self.assertEqual(json.dumps(self.menu_options()), json.dumps(old_cmd_new_options(self.lst)))

    def test_v6_new_with_none_running_is_as_before(self):
        self.stop(SPACE)
        self.stop(SPACE2)
        self.assertEqual(self.send("new"), ["No agent is running."])


class V9Docs(unittest.TestCase):
    def section(self):
        with open(os.path.join(T.REPO, "README.md"), encoding="utf-8") as f:
            return f.read().split("## Slack, live")[1].split("\n## ")[0]

    def test_v9_the_manifest_has_the_shortcut_and_commands(self):
        s = self.section()
        manifest = s.split("```yaml")[1].split("```")[0]
        self.assertIn("reactions:write, reactions:read, files:read, commands]}}", manifest)
        self.assertIn("shortcuts:", manifest)
        self.assertIn("{name: New thread, type: global, callback_id: pa-new, description: Start a thread with an agent}",
                      manifest)
        self.assertNotIn("slash_commands", s)
        self.assertNotIn("message_action", manifest)
        self.assertIn("Ten bot scopes", " ".join(s.split()))

    def test_v9_help_and_the_dm_paragraph_name_the_shortcut(self):
        self.assertIn("\n" + HELP_LINE + "\n", sl.HELP)
        self.assertIn(HELP_LINE, " ".join(self.section().split()))
        self.assertEqual([x for x in sl.HELP.splitlines() if len(x) > 120], [])


# ---- the queue transport: the relay opened the placeholder; the primary fills it -----------------------------------

class Queue(T.Two):
    def relay_box(self, token="b" * 32, error=None, payload=None):
        self.n += 1
        return {"type": "relay_box", "token": token, "error": error,
                "envelope": {"envelope_id": "rq-{}".format(self.n), "type": "interactive",
                             "payload": payload or shortcut()}}

    def updates(self, name, before=0):
        return [b for m, _t, b in self.m[name].t_api.calls[before:] if m == "views.update"]

    def opens(self, name):
        return [b for m, _t, b in self.m[name].t_api.calls if m == "views.open"]

    def test_v2_the_primary_fills_and_the_other_does_not(self):
        got = self.both(self.relay_box("b" * 32))
        self.assertEqual(got, {"desktop": [], "mac": []})
        ups = self.updates("desktop")
        self.assertEqual(len(ups), 1)
        self.assertEqual(ups[0]["external_id"], "b" * 32)
        options = select(ups[0]["view"])["element"]["options"]
        self.assertEqual(sorted((o["text"]["text"], o["value"]) for o in options),
                         [("MacAgent", "mac:" + MAC_SPACE), ("Proj", "desktop:" + SPACE)])
        self.assertEqual(options, old_cmd_new_options(self.m["desktop"]))
        self.assertEqual(self.updates("mac"), [])  # H6
        self.assertEqual(self.opens("desktop") + self.opens("mac"), [])

    def test_v2_none_running_has_no_input_and_no_submit(self):
        d = self.m["desktop"]
        d.rows, d.rosters = (lambda: []), {}
        self.both(self.relay_box(), only=["desktop"])
        view = self.updates("desktop")[0]["view"]
        self.assertIsNone(select(view))
        self.assertNotIn("submit", view)

    def test_r6_the_relays_open_error_is_told_by_the_primary_only(self):
        got = self.both(self.relay_box("c" * 32, error="invalid_trigger_id"))
        self.assertEqual(got, {"desktop": ["Could not open the New thread form (invalid_trigger_id); try again."],
                               "mac": []})
        self.assertEqual(self.updates("desktop") + self.updates("mac"), [])
        got = self.both(self.relay_box("d" * 32, error="bad code!"))
        self.assertEqual(got["desktop"], ["Could not open the New thread form (unknown_error); try again."])

    def test_h5_bad_tokens_repeats_and_old_boxes(self):
        for token in ("B" * 32, "b" * 31, "b" * 33, "g" * 32, None, 7):
            with self.subTest(token=token):
                env = self.relay_box()
                env["token"] = token
                self.both(env)
        env = self.relay_box()
        env.pop("token")
        self.both(env)
        self.assertEqual(self.updates("desktop"), [])
        self.both(self.relay_box("e" * 32))
        self.both(self.relay_box("e" * 32))
        self.assertEqual(len(self.updates("desktop")), 1)
        d = self.m["desktop"]
        d.queued_at = self.clock.t - sl.CARD_AGE - 1
        self.both(self.relay_box("f" * 32), only=["desktop"])
        self.assertEqual(len(self.updates("desktop")), 1)
        d.queued_at = self.clock.t - 10
        self.both(self.relay_box("1" * 32), only=["desktop"])
        self.assertEqual(len(self.updates("desktop")), 2)

    def test_h1_h2_h3_in_a_relay_box_fill_nothing(self):
        for k, kw in enumerate((dict(callback="pa-New"), dict(callback="pa-new "), dict(drop=("callback_id",)),
                                dict(ptype="message_action"), dict(user=T.OTHER_USER), dict(team="T0OTHER1"))):
            with self.subTest(kw=kw):
                self.both(self.relay_box("{:032x}".format(k + 100), payload=shortcut(**kw)))
        self.assertEqual(self.updates("desktop") + self.updates("mac"), [])

    def test_h7_a_raw_shortcut_on_the_queue_is_dropped(self):
        got = self.both({"envelope_id": "raw-1", "type": "interactive", "payload": shortcut()})
        self.assertEqual(got, {"desktop": [], "mac": []})
        for name in self.m:
            self.assertEqual([c for c in self.m[name].t_api.calls if c[0] in ("views.open", "views.update")], [])

    def sub(self, value, meta=None):
        self.n += 1
        return {"envelope_id": "qs-{}".format(self.n), "type": "interactive",
                "payload": submission(value, str(int(self.clock.t)) if meta is None else meta)}

    def test_v3_only_the_named_machine_starts(self):
        got = self.both(self.sub("mac:" + MAC_SPACE))
        self.assertEqual(got, {"desktop": [], "mac": [STARTED.format("MacAgent")]})
        got = self.both(self.sub("desktop:" + SPACE))
        self.assertEqual(got, {"desktop": [STARTED.format("Proj")], "mac": []})

    def test_h11_an_offline_machine_is_told_by_the_primary(self):
        self.age("mac", sl.FRESH + 5)
        self.sync("desktop")
        got = self.both(self.sub("mac:" + MAC_SPACE), only=["desktop"])
        self.assertEqual(got, {"desktop": ["Not started: mac is offline."]})

    def test_h12_the_socket_token_on_the_queue(self):
        got = self.both(self.sub("-:" + SPACE))
        self.assertEqual(got, {"desktop": [], "mac": []})

    def test_h14_expired_is_told_by_the_named_machine_only(self):
        got = self.both(self.sub("mac:" + MAC_SPACE, str(int(self.clock.t) - 601)))
        self.assertEqual(got, {"desktop": [], "mac": [EXPIRED]})

    def test_v7_logs_carry_no_token_or_payload_text(self):
        self.both(self.relay_box("9" * 32))
        self.both({"envelope_id": "raw-2", "type": "interactive", "payload": shortcut(trigger="trig-secret")})
        self.both(self.sub("mac:" + MAC_SPACE, "garbage-meta"))
        self.m["desktop"].t_api.errors[("views.update", None)] = "not_found"
        self.both(self.relay_box("8" * 32))
        with open(sl.path("listener.log")) as f:
            text = f.read()
        for secret in ("9" * 32, "8" * 32, "trig-secret", "trig-sc", "garbage-meta"):
            self.assertNotIn(secret, text)
        self.assertIn("box not from relay", text)


if __name__ == "__main__":
    unittest.main()

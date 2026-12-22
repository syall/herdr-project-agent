"""t-140: a queue card that also pushes (spec Part A, R1-R9), and the person's standing permission to merge and push
in push-allow.json (Part B, R10-R14; t-211: no rule grants it).

Run: python3 -m unittest -v tests/test_pa_merge_push.py
Every case runs in scratch repositories under a mkdtemp folder and a fake space (tests/queue_fixtures.py, MBase of
tests/test_pa_queue_merge.py). The only remote is a bare repository under that folder (file://). The push tool's
callers are given as an environment and an ancestor list (the test seam C0 reads); no real panel, agent, space or
push. "The push tool" below is pa_push.py; its run is called as a function, never from a shell.
"""
import fcntl
import json
import os
import stat
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from queue_fixtures import *  # noqa: F401,F403
from queue_fixtures import setUpModule, tearDownModule  # noqa: F401
from test_pa_queue_merge import MBase, review_file  # noqa: E402

LIMITS = "Recorded limits: t-A none; t-B none; t-C none"
ALLP = "Merge all in order and push"
CONTEXT_PUSH = "Your answer also pushes the merged commits; the panel shows what it would push."
CONTEXT_TODAY = "Nothing is pushed yet: a push card follows."
PERSON_ENV = {"HOME": TEST_ENV["HOME"], "PATH": "/usr/bin:/bin"}
PANEL_TREE = [{"pid": 31, "comm": "/Users/p/.local/bin/herdr-core", "args": "/Users/p/.local/bin/herdr-core"},
              {"pid": 1, "comm": "/sbin/launchd", "args": "/sbin/launchd"}]
PA_ENV = {"HOME": TEST_ENV["HOME"], "PATH": "/usr/bin:/bin", "CLAUDECODE": "1", "HC_TERMINAL_ID": "t0"}
PA_TREE = [{"pid": 21, "comm": "claude", "args": "claude"}, {"pid": 31, "comm": "/Users/p/.local/bin/herdr-core", "args": "herdr-core"},
           {"pid": 1, "comm": "/sbin/launchd", "args": "/sbin/launchd"}]
RULE = "r-standing-approval-to-merge-and-push-in-t"  # the old rule: a stop line that names it counts for both
ON = "merge-push"  # what a merge on the permission records (merged[] and journal), and its stop lines' permission
RULE_TEXT = ("In this space, the person's standing approval stands in for the merge card and the push card. When a "
             "merge-queue entry has passed pa-gate and its checks, the Project Agent merges it with pa-queue merge, pushes "
             "it with pa-push-main, then runs pa-install-all. If entries are stacked, a short review must first find "
             "them independent. Each merge, push and install is reported to the person in one line. It stops, and falls "
             "back to cards, on a hold, an Other answer or note on any card, a failed check or gate, a commit after the "
             "checked commit, or a push pa-push-main refuses. Every refusal pa-push-main has today stays: allowlist, "
             "fast-forward only, the gate's commit.")
EARLY = "2000-01-01T00:00:00Z"
LATER = "2999-01-01T00:00:00Z"


def args_of(**kw):
    base = {"action": None, "path": None, "space": None, "url": None, "branch": None, "note": None, "pre_push": None,
            "onoff": None}
    base.update(kw)
    return type("Args", (), base)()


class Base(MBase):
    """MBase, plus a stand-in push tool on PATH (only where a case asks for it) and the push tool's callers."""

    def setUp(self):
        super().setUp()
        self.saved_path = os.environ.get("PATH", "")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.saved_lock_wait = pa_queue.LOCK_WAIT

    def tearDown(self):
        os.environ["PATH"] = self.saved_path
        pa_queue.LOCK_WAIT = self.saved_lock_wait
        super().tearDown()

    def tool_on_path(self):
        path = os.path.join(self.bin, "pa-push-main")
        write(path, "#!/bin/sh\nexit 0\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        os.environ["PATH"] = self.bin + os.pathsep + self.saved_path

    def set_up_push(self):
        self.allow()
        self.tool_on_path()

    def two(self, suites=("t-A", "t-B")):
        a = self.joined("t-A", "fa.txt")
        b = self.joined("t-B", "fb.txt")
        if suites:
            self.passed(*suites)
        return a, b

    def check(self, cid="d-queue-1", env=None, tree=None):
        return pa_push.check_card(self.dir, SPACE, self.cid(cid), PERSON_ENV if env is None else env, PANEL_TREE if tree is None else tree)

    def run_card(self, label, cid="d-queue-1", seen=None, note=None, env=None, tree=None):
        if seen is None:
            seen = self.check(cid)["seen"]
        return pa_push.run_push(SPACE, self.cid(cid), label, note, seen, PERSON_ENV if env is None else env, PANEL_TREE if tree is None else tree)

    def all_journal(self):
        path = os.path.join(self.dir, "journal.jsonl")
        return [json.loads(l) for l in read(path).splitlines() if l.strip()] if os.path.exists(path) else []

    def push_cards(self):
        """The push cards in decisions/, by the names d-push-<task>-<n> they had before c<n> ids."""
        folder = os.path.join(self.dir, "decisions")
        old = {v: k for k, v in card_find.old_names(self.dir).items()}
        return sorted(old.get(n[:-5], n[:-5]) for n in os.listdir(folder) if old.get(n[:-5], n[:-5]).startswith("d-push-"))


# ---- R1: pa-queue card marks a pushing card ------------------------------------------------------------

class A1Card(Base):
    def test_a1_1_a_pushing_card(self):
        self.set_up_push()
        self.two()
        code, out, err = self.make_card(LIMITS)
        self.assertEqual(code, 0, out + err)
        c = self.card("d-queue-1")
        self.assertEqual(c["queue"]["push"], {"version": 1, "path": self.proj, "url": self.url, "branch": "main"})
        self.assertEqual([o["label"] for o in c["options"]], [ALLP, "Merge up to t-A and push", "Not now"])
        self.assertEqual([o["count"] for o in c["options"]], [2, 1, 0])
        self.assertEqual(c["recommendation"], ALLP)
        self.assertEqual(c["question"], "Merge 2 finished changes into main of proj, in order, then push main?")
        self.assertEqual(c["options"][0]["detail"], 'Merges t-A "T", t-B "T" into main, then pushes main.')
        self.assertEqual(c["options"][1]["detail"], 'Merges t-A "T" into main, then pushes main.')
        self.assertEqual(c["options"][2]["detail"], "Nothing merges or is pushed.")
        self.assertIn(CONTEXT_PUSH, c["context"])
        self.assertNotIn(CONTEXT_TODAY, c["context"])
        self.assertIn(LIMITS, c["context"])

    def today(self):
        code, out, err = self.make_card(LIMITS)
        self.assertEqual(code, 0, out + err)
        c = self.card("d-queue-1")
        self.assertNotIn("push", c["queue"])
        self.assertEqual([o["label"] for o in c["options"]], ["Merge all in order", "Merge up to t-A", "Not now"])
        self.assertEqual(c["options"][-1]["detail"], "Nothing merges.")
        self.assertEqual(c["recommendation"], "Merge all in order")
        self.assertEqual(c["question"], "Merge 2 finished changes into main of proj, in order?")
        self.assertEqual(c["options"][0]["detail"], 'Merges t-A "T", t-B "T" into main.')
        self.assertIn(CONTEXT_TODAY, c["context"])
        self.assertNotIn(CONTEXT_PUSH, c["context"])

    def test_a1_2_no_allowlist(self):
        self.tool_on_path()
        self.two()
        self.today()

    def test_a1_2_allowlist_off(self):
        self.set_up_push()
        allow = os.path.join(pa.ROOT, "push-allow.json")
        data = pa.read_json(allow)
        data["enabled"] = False
        dump(data, allow)
        self.two()
        self.today()

    def test_a1_2_entry_off(self):
        self.set_up_push()
        allow = os.path.join(pa.ROOT, "push-allow.json")
        data = pa.read_json(allow)
        data["repos"][0]["enabled"] = False
        dump(data, allow)
        self.two()
        self.today()

    def test_a1_2_entry_for_another_space(self):
        self.set_up_push()
        allow = os.path.join(pa.ROOT, "push-allow.json")
        data = pa.read_json(allow)
        data["repos"][0]["space"] = "sp2"
        dump(data, allow)
        self.two()
        self.today()

    def test_a1_2_tool_not_on_path(self):
        self.allow()
        self.two()
        self.today()

    def test_a1_3_and_push_labels_approve_by_count(self):
        self.set_up_push()
        self.two()
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        path = os.path.join(self.dir, "decisions", self.cid("d-queue-1") + ".json")
        c = pa.read_json(path)
        c.update(status="answered", answer="Merge up to t-A and push", answered=pa.now(), answeredBy="person, in the panel")
        dump(c, path)
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.approval("t-A")["card"], self.cid("d-queue-1"))
        self.assertIsNone(self.approval("t-B"))


# ---- R2: the push tool's check of a pushing queue card -------------------------------------------------

class A2Check(Base):
    def setUp(self):
        super().setUp()
        self.set_up_push()

    def test_a2_1_two_stacked_passed_entries(self):
        a, b = self.two()
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        r = self.check()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["kind"], "queue")
        opt = r["options"][0]
        self.assertEqual(opt["label"], ALLP)
        self.assertEqual(opt["mergeNow"], ["t-A", "t-B"])
        self.assertIsNone(opt["waits"])
        self.assertTrue(opt["push"]["ok"], opt["push"])
        self.assertEqual([c["sha"] for c in opt["push"]["commits"]], [b, a])
        self.assertEqual(opt["push"]["commit"], b)
        self.assertEqual(opt["extra"], [])
        self.assertEqual(r["options"][1]["mergeNow"], ["t-A"])
        self.assertEqual([c["sha"] for c in r["options"][1]["push"]["commits"]], [a])
        self.assertEqual(len(r["options"]), 2)
        self.assertEqual((r["facts"]["url"], r["facts"]["branch"], r["facts"]["remoteNow"], r["facts"]["localNow"]),
                         (self.url, "main", self.m0, self.m0))
        self.assertTrue(isinstance(r["seen"], str) and len(r["seen"]) == 64)
        self.assertTrue(r["caller"]["ok"], r["caller"])
        self.assertEqual(self.check()["seen"], r["seen"], "the token is stable while nothing changes")

    def test_a2_2_the_second_suite_not_passed(self):
        self.two(suites=("t-A",))
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        r = self.check()
        opt = r["options"][0]
        self.assertEqual(opt["mergeNow"], ["t-A"])
        self.assertEqual(opt["waits"]["task"], "t-B")
        self.assertIn("suite", opt["waits"]["why"])
        self.assertTrue(opt["push"]["ok"])
        self.assertEqual([c["sha"] for c in opt["push"]["commits"]], [self.tip("t-A")])

    def test_a2_3_allowlist_removed_after_the_card(self):
        self.two()
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        os.remove(os.path.join(pa.ROOT, "push-allow.json"))
        r = self.check()
        opt = r["options"][0]
        self.assertEqual(opt["mergeNow"], ["t-A", "t-B"])
        self.assertFalse(opt["push"]["ok"])
        self.assertEqual(opt["push"]["refusal"]["check"], "C6a")

    def test_a2_4_the_check_writes_nothing(self):
        self.two()
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        before, refs = snapshot(self.dir), self.refs()
        self.check()
        self.assertEqual(snapshot(self.dir), before)
        self.assertEqual(self.refs(), refs)

    def test_a2_6_the_tool_run_as_a_script(self):  # D15: run as a script, the queue tool shares this module
        import subprocess
        self.two()
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "pa_push.py"), "main", "check", self.cid("d-queue-1"), "--space", SPACE, "--json"],
                           cwd=self.tmp, env=dict(os.environ, HERDR_PA_HOME=pa.ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True)
        out = json.loads(r.stdout or "{}")
        self.assertTrue(out.get("ok"), r.stdout + r.stderr)
        self.assertEqual(out["options"][0]["mergeNow"], ["t-A", "t-B"])

    def test_a2_5_a_queue_card_that_does_not_push(self):
        os.environ["PATH"] = self.saved_path
        self.two()
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        r = self.check()
        self.assertFalse(r["ok"])
        self.assertEqual(r["refusal"]["check"], "C3")
        self.assertIn("not a pushing queue card", r["refusal"]["message"])


# ---- R3, R5, R6: the run on a pushing queue card ------------------------------------------------------

class A3Run(Base):
    def setUp(self):
        super().setUp()
        self.set_up_push()

    def ready(self, suites=("t-A", "t-B")):
        a, b = self.two(suites)
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        return a, b

    def test_a3_1_merge_and_push(self):
        a, b = self.ready()
        code, out = self.run_card(ALLP)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ref("main"), b)
        self.assertEqual(self.remote(), "refs/heads/main " + b)
        self.assertEqual(self.merged(), ["t-A", "t-B"])
        c = self.card("d-queue-1")
        self.assertEqual((c["status"], c["answer"], c["answeredBy"]), ("answered", ALLP, "person, in the panel"))
        res = c["queue"]["push"]["result"]
        self.assertEqual((res["state"], res["from"], res["to"]), ("pushed", self.m0, b))
        self.assertEqual(res["merged"], ["t-A", "t-B"])
        self.assertEqual(len(self.journal("merge")), 2)
        pushes = [l for l in self.all_journal() if l.get("trigger") == "panel" and l.get("decision") == self.cid("d-queue-1")]
        self.assertEqual(len(pushes), 1, pushes)
        self.assertEqual(pushes[0]["by"], "person")
        self.assertEqual((pushes[0]["push"]["from"], pushes[0]["push"]["to"]), (self.m0, b))
        self.assertEqual(self.push_cards(), [])
        self.assertTrue(out["ok"] and out["done"], out)
        self.assertIn("merged t-A, t-B", out["message"])
        self.assertIn("pushed {} main".format(self.url), out["message"])

    def test_a3_2_a_stale_token(self):
        self.ready()
        refs, remote = self.refs(), self.remote()
        code, out = self.run_card(ALLP, seen="0" * 64)
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C12")
        self.assertIn("look at the card again", out["refusal"]["message"])
        self.assertEqual((self.refs(), self.remote()), (refs, remote))
        self.assertIsNone(self.approval("t-A"))
        c = self.card("d-queue-1")
        self.assertEqual(c["status"], "open")
        self.assertNotIn("applied", c["queue"])
        self.assertEqual(c["queue"]["attempts"][-1]["check"], "C12")

    def test_a3_3_agent_callers_are_refused(self):
        self.ready()
        seen = self.check()["seen"]
        before = snapshot(self.dir)
        for env, tree in ((dict(PERSON_ENV, CLAUDECODE="1"), PANEL_TREE),
                          (PERSON_ENV, [{"pid": 9, "comm": "claude", "args": "claude"}] + PANEL_TREE),
                          (dict(PERSON_ENV, HC_TERMINAL_ID="t0"), PANEL_TREE)):
            code, out = self.run_card(ALLP, seen=seen, env=env, tree=tree)
            self.assertEqual(code, 1, out)
            self.assertEqual(out["refusal"]["check"], "C0")
        self.assertEqual(snapshot(self.dir), before)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a3_4_not_now_and_other(self):
        self.ready()
        refs = self.refs()
        code, out = self.run_card("Other", seen="")
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C5")
        self.assertEqual(self.card("d-queue-1")["status"], "open")
        code, out = self.run_card("Other", seen="", note="merge only A, and do not push yet")
        self.assertEqual(code, 0, out)
        c = self.card("d-queue-1")
        self.assertEqual((c["status"], c["answer"], c.get("other")), ("answered", "Other", True))
        self.assertEqual(self.refs(), refs)
        code, out2, err = self.refresh()
        self.assertEqual(self.merged(), [], out2 + err)
        self.assertIsNone(self.approval("t-A"))

    def test_a3_4b_not_now(self):
        self.ready()
        refs = self.refs()
        code, out = self.run_card("Not now", seen="")
        self.assertEqual(code, 0, out)
        c = self.card("d-queue-1")
        self.assertEqual((c["status"], c["answer"]), ("answered", "Not now"))
        self.assertEqual(self.refs(), refs)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.refresh()
        self.assertEqual(self.merged(), [])

    def test_a3_4c_a_label_not_on_the_card(self):
        self.ready()
        code, out = self.run_card("Push")
        self.assertEqual((code, out["refusal"]["check"]), (1, "C5"))

    def test_a3_5_the_queue_lock_held(self):
        self.ready()
        seen = self.check()["seen"]
        pa_queue.LOCK_WAIT = 0.3
        refs = self.refs()
        with open(os.path.join(self.dir, ".queue.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            code, out = self.run_card(ALLP, seen=seen)
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C2")
        self.assertIn("another queue command is running; try again", out["refusal"]["message"])
        self.assertEqual(self.refs(), refs)
        self.assertEqual(self.card("d-queue-1")["status"], "open")

    def test_a3_5b_the_push_lock_held(self):
        self.ready()
        seen = self.check()["seen"]
        refs = self.refs()
        with open(os.path.join(self.dir, ".push.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            code, out = self.run_card(ALLP, seen=seen)
        self.assertEqual((code, out["refusal"]["check"]), (1, "C2"), out)
        self.assertEqual(self.refs(), refs)
        self.assertEqual(self.card("d-queue-1")["status"], "open")
        # and the queue lock was let go: a queue command runs now
        self.assertEqual(self.refresh("--no-merge")[0], 0)

    def test_a3_6_a_commit_after_the_check_stops_the_merge(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        self.assertEqual(self.make_card("Recorded limits: t-A none")[0], 0)
        seen = self.check()["seen"]
        real = pa_queue.apply_cards

        def late(ctx, rec):
            self.change("t-A", "fa.txt", "later\n")
            return real(ctx, rec)
        with mock.patch.object(pa_queue, "apply_cards", late):
            code, out = self.run_card("Merge all in order and push", seen=seen)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.merged(), [])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.assertIn("a commit after the check", self.approval("t-A")["void"])
        res = self.card("d-queue-1")["queue"]["push"]["result"]
        self.assertEqual(res["state"], "none")

    # R5 rows
    def test_a5_1_nothing_could_merge(self):
        self.two(suites=())
        self.assertEqual(self.make_card(LIMITS)[0], 0)
        code, out = self.run_card(ALLP)
        self.assertEqual(code, 0, out)
        c = self.card("d-queue-1")
        self.assertEqual(c["status"], "answered")
        self.assertEqual(c["queue"]["push"]["result"]["state"], "none")
        self.assertEqual(self.approval("t-A")["card"], self.cid("d-queue-1"))
        self.assertEqual(self.merged(), [])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.assertEqual(self.push_cards(), [])
        # later, its suite passes and refresh merges it: a push card follows (Q1)
        self.passed("t-A", "t-B")
        code, out2, err = self.refresh()
        self.assertEqual(self.merged(), ["t-A", "t-B"], out2 + err)
        self.assertEqual(self.push_cards(), ["d-push-t-B-1"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a5_2_refused_before_the_push(self):
        a, b = self.ready()
        allow = os.path.join(pa.ROOT, "push-allow.json")
        data = pa.read_json(allow)
        data["repos"][0]["prePush"] = ["/bin/sh", "-c", "exit 3"]
        dump(data, allow)
        code, out = self.run_card(ALLP)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ref("main"), b)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        res = self.card("d-queue-1")["queue"]["push"]["result"]
        self.assertEqual((res["state"], res["check"]), ("refused", "C13"))
        self.assertEqual(res["pushCard"], self.cid("d-push-t-B-1"))
        self.assertEqual(self.push_cards(), ["d-push-t-B-1"])
        self.assertIn(self.said("push card d-push-t-B-1 opened"), out["message"])

    def test_a5_3_git_push_failed(self):
        a, b = self.ready()
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        write(hook, "#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        code, out = self.run_card(ALLP)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ref("main"), b)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        res = self.card("d-queue-1")["queue"]["push"]["result"]
        self.assertEqual(res["state"], "failed")
        self.assertEqual(self.push_cards(), ["d-push-t-B-1"])

    def test_a5_4_read_back_differs(self):
        a, b = self.ready()
        real = pa_push.read_remote
        calls = []

        def odd(s, path, url, branch):
            calls.append(real(s, path, url, branch))
            return "f" * 40
        with mock.patch.object(pa_push, "read_remote", odd):
            code, out = self.run_card(ALLP)
        self.assertEqual(code, 0, out)
        res = self.card("d-queue-1")["queue"]["push"]["result"]
        self.assertEqual(res["state"], "unknown")
        self.assertEqual(self.push_cards(), [])
        self.assertIn("look at the remote", res["message"])

    def test_a6_1_local_main_ahead_of_the_remote(self):
        hand = self.on_main("README", "by hand\n")
        a, b = self.ready()
        code, out = self.run_card(ALLP)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ref("main"), b)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        res = self.card("d-queue-1")["queue"]["push"]["result"]
        self.assertEqual(res["state"], "refused")
        self.assertIn("local main has commits that are not from this card: 1; a push card lists them", res["message"])
        p = self.card(res["pushCard"])
        self.assertIn("- {} main README (not from a queued task)".format(hand[:7]), p["context"])

    def test_a6_2_the_check_shows_the_extra_commit(self):
        hand = self.on_main("README", "by hand\n")
        self.ready()
        self.assertEqual(self.check()["options"][0]["extra"], [hand])

    def test_a9_allowlist_removed_after_the_card(self):
        a, b = self.ready()
        os.remove(os.path.join(pa.ROOT, "push-allow.json"))
        code, out = self.run_card(ALLP)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ref("main"), b)
        res = self.card("d-queue-1")["queue"]["push"]["result"]
        self.assertEqual((res["state"], res["check"]), ("refused", "C6a"))
        self.assertIsNone(res["pushCard"])
        self.assertIn("pushing is the person's step", res["message"])
        self.assertEqual(self.push_cards(), [])

    def test_a3_7_the_card_form_from_an_agent_is_still_refused(self):  # A14.5
        self.ready()
        code, out = self.run_card(ALLP, seen="x", env=PA_ENV, tree=PA_TREE)
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"))


# ---- R8: conversation answers -------------------------------------------------------------------------

class A8Decide(Base):
    def setUp(self):
        super().setUp()
        self.set_up_push()
        self.joined("t-A", "fa.txt")
        self.assertEqual(self.make_card("Recorded limits: t-A none")[0], 0)

    def test_a8_1_refused(self):
        code, out, err = self.run_main(pa, ["pa-decide", "d-queue-1", "--answer", ALLP, "--quote", "yes please", "--space", SPACE])
        self.assertNotEqual(code, 0, out + err)
        self.assertIn("a queue card that pushes is answered in the panel", out + err)
        self.assertEqual(self.card("d-queue-1")["status"], "open")

    def test_a8_2_withdraw_allowed(self):
        code, out, err = self.run_main(pa, ["pa-decide", "d-queue-1", "--withdraw", "--why", "moot", "--space", SPACE])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.card("d-queue-1")["status"], "withdrawn")

    def test_a8_3_withdraw_waits_for_the_push_lock(self):
        with open(os.path.join(self.dir, ".push.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            with mock.patch.object(pa, "PUSH_LOCK_WAIT", 0.2):
                code, out, err = self.run_main(pa, ["pa-decide", "d-queue-1", "--withdraw", "--why", "moot", "--space", SPACE])
        self.assertNotEqual(code, 0, out + err)
        self.assertEqual(self.card("d-queue-1")["status"], "open")


# ---- Part B: the person's standing permission (R10-R14) ---------------------------------------------------

def person_rule(**over):
    r = {"id": RULE, "title": "Standing approval to merge and push", "text": RULE_TEXT, "why": "the person's", "appliesTo": "all",
         "status": "active", "order": 113, "source": "person",
         "history": [{"at": EARLY, "by": "person", "change": "created"}, {"at": EARLY, "by": "person", "change": "edited"}],
         "needsAttention": "the tools cannot follow it until t-140 ships"}
    r.update(over)
    return r


PERSON_SHELL = [{"pid": 11, "comm": "/bin/zsh", "args": "-zsh"}, {"pid": 1, "comm": "/sbin/launchd", "args": "launchd"}]


class Standing(Base):
    def setUp(self):
        super().setUp()
        self.allow()
        self.turn("on", at=EARLY)

    def rules(self, rules, directory=None):
        dump({"version": 1, "rules": rules}, os.path.join(directory or self.dir, "rules.json"))

    def turn(self, onoff, at=None, env=None, tree=None, path=None):
        """The person's pa-push-allow standing on|off --space SPACE [--path P], since = at (pa.now() patched) when given."""
        args = args_of(action="standing", onoff=onoff, space=SPACE, path=path)
        with mock.patch("sys.stdout"), mock.patch("sys.stderr"), mock.patch.object(pa, "now", return_value=at or pa.now()):
            return pa_push.allow_change(args, PERSON_ENV if env is None else env, PERSON_SHELL if tree is None else tree)

    def resume(self):
        """The person turns it on again: a later since (ahead of every line the case wrote, within the 300 s allowed)."""
        self.turn("on", at=pa.iso_time(int(time.time()) + 200))

    def entry_of_allow(self):
        return pa.read_json(os.path.join(pa.ROOT, "push-allow.json"))["repos"][0]

    def in_force(self):
        return pa_push.standing_on(SPACE, self.proj)

    def not_in_force(self, words):
        with self.assertRaises(pa_push.Refused) as e:
            self.in_force()
        self.assertIn(words, e.exception.message)

    def smerge(self):
        return self.queue("merge", "--repo", self.proj, "--standing")

    def spush(self, env=None, tree=None, cwd=None):
        return pa_push.run_standing(SPACE, self.proj, PA_ENV if env is None else env, PA_TREE if tree is None else tree,
                                    cwd=cwd or self.tmp)

    def standing_merged(self):
        return [m["task"] for m in self.qrepo().get("merged") or [] if m.get("standing") == ON]

    def stops(self):
        return [l for l in self.all_journal() if l.get("standing") == "stopped"]

    def stacked_need(self, tid):
        """The rule's independence need of a stacked entry (fix round 3: needs.stacked, beside a carry need)."""
        needs = self.entry(tid).get("needs") or {}
        return needs.get("stacked") or needs.get("independence")

    def independence(self, tid):
        reviewer = tid + "i"
        self.add_worker(tid, reviewer, "reviewer")
        need = self.stacked_need(tid)
        write(os.path.join(self.evidence(tid), need["file"]), review_file(self.tip(tid), reviewer, "pass", "yes"))
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)


class A10Permission(Standing):
    def test_a10_1_on_since_the_persons_command(self):
        self.assertEqual(self.entry_of_allow()["standing"], {"since": EARLY})
        entry, since = self.in_force()
        self.assertEqual((os.path.realpath(entry["path"]), since), (self.proj, pa.parse_time(EARLY)))

    def test_a10_2_off(self):
        self.assertEqual(self.turn("off"), 0)
        self.assertNotIn("standing", self.entry_of_allow())
        self.not_in_force("has not turned it on")

    def test_a10_2_no_rule_is_read(self):  # a rule that is off, edited or another's changes nothing
        for rules in ([person_rule(status="off")], [person_rule(text=RULE_TEXT + " Also on Sundays.")],
                      [person_rule(source="orchestrator", history=[{"at": EARLY, "by": "orchestrator", "change": "proposed"}])], []):
            with self.subTest(rules=rules):
                self.rules(rules)
                self.in_force()

    def test_a10_2_a_repo_without_an_entry(self):
        with self.assertRaises(pa_push.Refused) as e:
            pa_push.standing_on(SPACE, self.tmp)
        self.assertIn("no allowlist entry", e.exception.message)

    def test_a10_2_the_old_binding_is_never_in_force(self):
        allow = os.path.join(pa.ROOT, "push-allow.json")
        data = pa.read_json(allow)
        data["repos"][0]["standing"] = {"rule": RULE, "textSha": pa_push.text_sha(RULE_TEXT)}
        dump(data, allow)
        self.assertIsNone(pa_push.validate(data))
        self.not_in_force("rules are gone; the person runs pa-push-allow migrate")

    def test_a10_3_turning_it_on_from_an_agent_shell(self):
        before = snapshot(os.path.join(pa.ROOT, "push-allow.json"))
        self.assertEqual(self.turn("on", env=dict(PERSON_ENV, CLAUDECODE="1")), 1)
        self.assertEqual(self.turn("on", tree=PA_TREE), 1)
        self.assertEqual(snapshot(os.path.join(pa.ROOT, "push-allow.json")), before)

    def test_a10_5_the_allowlist_validates_the_permission(self):
        allow = os.path.join(pa.ROOT, "push-allow.json")
        data = pa.read_json(allow)
        data["repos"][0]["standing"] = {"rule": RULE}
        self.assertIn("standing", pa_push.validate(data))
        data["repos"][0]["standing"] = {"since": EARLY, "more": 1}
        self.assertIn("standing", pa_push.validate(data))


class A11Merge(Standing):
    def test_a11_1_two_stacked_entries_merge_on_the_rule(self):
        a, b = self.two()
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertIn("independence", out)
        self.assertEqual(self.stops(), [])
        self.independence("t-B")
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), ["t-A", "t-B"], out + err)
        self.assertEqual(self.ref("main"), b)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.assertEqual(self.push_cards(), [])
        lines = self.journal("merge")
        self.assertEqual([l["task"] for l in lines], ["t-A", "t-B"])
        for l in lines:
            self.assertEqual(l["standing"], ON)
            self.assertNotIn("textSha", l)
            self.assertNotIn("rule", l)
        m = self.qrepo()["merged"]
        self.assertEqual([(x.get("card"), x.get("standing")) for x in m], [(None, ON), (None, ON)])
        self.assertNotIn("textSha", m[0])
        self.assertIn("next: pa-push-main run --standing --repo", out)

    def test_a11_1b_the_independence_review_sees_what_it_is_stacked_on(self):  # fix round 2, REVIEW-2 MF-1
        a, b = self.two()
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        need = self.stacked_need("t-B")
        self.assertNotEqual(need["oldBase"], need["newBase"], need)
        self.assertEqual((need["oldBase"], need["newBase"]), (self.m0, a), need)
        stacked_on = sh(self.proj, "git", "diff", "--name-only", need["oldBase"], need["newBase"]).split()
        self.assertEqual(stacked_on, ["fa.txt"])
        change = sh(self.proj, "git", "diff", "--name-only", need["newBase"], need["tip"]).split()
        self.assertEqual(change, ["fb.txt"])
        self.assertIn("what it is stacked on: git diff {} {}".format(self.m0, a), out)
        question = [l for l in out.splitlines() if l.strip().startswith("question:")]
        self.assertEqual(len(question), 1, out)
        self.assertIn("stacked on", question[0])
        self.assertNotIn("since its passing suite", question[0])

    def test_a11_2_permission_off(self):
        self.two()
        self.turn("off")
        before, refs = snapshot(self.qfile()), self.refs()
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertIn("has not turned it on", err)
        self.assertEqual(snapshot(self.qfile()), before)
        self.assertEqual(self.refs(), refs)

    def test_a11_3_entry_2_suite_still_running(self):
        self.two(suites=("t-A",))
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertEqual([e["task"] for e in self.entries()], ["t-B"])
        self.assertIsNone(self.approval("t-B"))
        self.assertEqual(self.stops(), [])

    def test_a11_4_refresh_never_merges_on_the_permission(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        code, out, err = self.refresh()
        self.assertEqual(self.merged(), [], out + err)
        # a standing approval left over (a crash) is void at the next refresh
        self.set_entries(lambda r: r["entries"][0].update(approval={
            "standing": ON, "answeredAt": pa.now(), "commit": r["entries"][0]["checked"]["commit"],
            "change": r["entries"][0]["checked"]["change"], "sequence": r["entries"][0]["checked"]["sequence"],
            "added": r["entries"][0]["added"], "instance": r["entries"][0]["instance"], "void": None}))
        code, out, err = self.refresh()
        self.assertEqual(self.merged(), [], out + err)
        self.assertTrue(self.approval("t-A")["void"])

    def test_a11_5_a_void_cause_writes_the_stop(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        self.change("t-A", "fa.txt", "later\n")
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.merged(), [])
        s = self.stops()
        self.assertEqual(len(s), 1)
        self.assertEqual((s[0]["permission"], s[0].get("rule")), (ON, None))
        self.assertIn("a commit after the check", s[0]["why"])
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertIn("stopped", err)

    def test_a11_6_high_tier_waits_for_a_card(self):  # Q2
        self.joined("t-A", "fa.txt")
        led = self.ledger()
        next(t for t in led["tasks"] if t["id"] == "t-A")["tier"] = "high"
        self.set_ledger(led)
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.merged(), [], out + err)
        self.assertIn("high tier", out)
        self.assertEqual(self.stops(), [])

    def test_a11_7_a_paused_task_or_an_open_card_waits(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        dump({"id": "d-9", "task": "t-A", "status": "open", "question": "Q?", "options": [{"label": "A"}]},
             os.path.join(self.dir, "decisions", "d-9.json"))
        code, out, err = self.smerge()
        self.assertEqual(self.merged(), [], out + err)
        self.assertIn("open card", out)
        os.remove(os.path.join(self.dir, "decisions", "d-9.json"))
        led = self.ledger()
        next(t for t in led["tasks"] if t["id"] == "t-A")["paused"] = True
        self.set_ledger(led)
        code, out, err = self.smerge()
        self.assertEqual(self.merged(), [], out + err)
        self.assertIn("paused", out)

    def test_a11_8_recorded_limits_in_the_report(self):  # Q3
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        write(os.path.join(self.evidence("t-A"), "REVIEW.md"), "text\n- **Recorded limit** RL-1: slow on big repos; follow-up t-200\n")
        self.gate("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertIn("RL-1: slow on big repos; follow-up t-200", out)
        self.assertIn("; last check's Recorded limits: ", out)  # orchestrator.md (REVIEW r3 F1)
        self.assertNotIn("findings accepted", out)

    def test_a11_8_report_reads_only_the_last_round(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        write(os.path.join(self.evidence("t-A"), "REVIEW.md"), "# review\nF1 **Recorded limit**: RL-OLD fixed in round 2\n"
              "Verdict: pass\n\n## Round 2 review\n```\n## Round 9\n```\nF1 **Recorded limit**: RL-NEW kept\nVerdict: pass\n")
        verify = os.path.join(self.evidence("t-A"), "VERIFY.md")
        with open(verify, encoding="utf-8") as fh:
            checked = fh.read()  # the fixture's pass, with its Checked: line, is the last round
        write(verify, "F1 **Recorded limit**: VL-OLD fixed\n\n## Round 2 (diff)\nNo finding.\n" + checked)
        self.gate("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertIn("; last check's Recorded limits: F1 **Recorded limit**: RL-NEW kept", out)
        self.assertNotIn("RL-OLD", out)
        self.assertNotIn("VL-OLD", out)

    def test_a11_8_no_findings_accepted_in_the_report(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        self.gate("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertIn("; no Recorded limits in the last check", out)
        self.assertNotIn("findings accepted", out)

    def test_a11_8_report_lists_finding_lines_only(self):  # VERIFY r3 F1
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        write(os.path.join(self.evidence("t-A"), "REVIEW.md"), "## Round 2 review\n"
              "- REVIEW F4: recheck step 4 says \"each finding (Must fix, Recorded limit or Nit)\". PROSE-1\n"
              "Labels: a VERIFY.md that contains \"recorded limit\" PROSE-2\n"
              "Matching only `**Recorded limit**` in place of the bare phrase. PROSE-3\n"
              "## Recorded limits\n"
              "- F1 **Recorded limit**: A-DASH\n"
              "F2 **Recorded limit**: B-BARE\n"
              "- **Recorded limit** C-LABEL-FIRST\n"
              "1. F3 **Recorded limit:** D-NUMBERED\n"
              "- F4 __Recorded limit__: E-UNDERSCORE\n"
              "- F5 **Nit**: not a Recorded limit F-NIT\n")
        self.gate("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        for kept in ("A-DASH", "B-BARE", "C-LABEL-FIRST", "D-NUMBERED", "E-UNDERSCORE"):
            self.assertIn(kept, out)
        for prose in ("PROSE-1", "PROSE-2", "PROSE-3", "F-NIT"):
            self.assertNotIn(prose, out)

    def test_a11_8_round_heading_at_any_level(self):  # REVIEW r3 F2
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        write(os.path.join(self.evidence("t-A"), "REVIEW.md"), "# review\nF1 **Recorded limit**: RL-R1\n"
              "# Round 2 review\nF1 **Recorded limit**: RL-R2\n"
              "# Round 3 review\nF1 **Recorded limit**: RL-R3\n### Round 2 findings\n- closed\n")
        self.gate("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertIn("RL-R3", out)
        self.assertNotIn("RL-R1", out)
        self.assertNotIn("RL-R2", out)


class A11StackedOrder(Standing):
    """Fix round 3: on a stacked entry, merge_check's stops come first, then the stacked review that names this pair
    and asks its own question, then the merge; the push card plans for the last merge of the run."""

    def carry_review(self, tid):
        reviewer = tid + "c"
        self.add_worker(tid, reviewer, "reviewer")
        need = self.entry(tid)["needs"]["independence"]
        write(os.path.join(self.evidence(tid), need["file"]), review_file(self.tip(tid), reviewer, "pass", "yes"))
        return need

    def test_a11_1c_a_carry_review_is_not_the_stacked_review(self):  # REVIEW-r2-1 MF-1
        self.joined("t-X", "fx.txt")
        a_old = self.joined("t-A", "fa.txt")
        self.joined("t-B", "fb.txt")
        self.suite("t-X", 1)
        self.suite("t-A", 0)
        self.suite("t-B", 0)
        code, out, err = self.refresh("--no-merge")
        self.assertEqual([e["task"] for e in self.entries()], ["t-A", "t-B"], out + err)
        for t in ("t-A", "t-B"):
            self.gate(t)
        self.carry_review("t-A")
        carry = self.carry_review("t-B")
        self.assertEqual((carry["oldBase"], carry["newBase"]), (a_old, self.tip("t-A")), carry)
        code, out, err = self.refresh("--no-merge")
        self.assertEqual([e["state"] for e in self.entries()], ["passed", "passed"], out + err)
        # t-163 R1 (d-291 Q4): a Merge up to t-A card would hold t-B back from the rule; this card lists t-A only
        code, out, err = self.queue("card", "--repo", self.proj, "--limits", LIMITS, "--max", "1")
        self.assertEqual(code, 0, out + err)
        self.answer("d-queue-1", "Merge all in order")
        code, out, err = self.merge()
        self.assertEqual(self.merged(), ["t-A"], out + err)
        a_from = self.qrepo()["merged"][-1]["from"]
        remote = self.remote()
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), [], out + err)
        self.assertEqual(self.remote(), remote)
        self.assertIn("waits at t-B", out)
        self.assertEqual(self.stops(), [])
        needs = self.entry("t-B")["needs"]
        self.assertEqual(needs["independence"]["oldBase"], a_old, needs)  # the carry need is kept
        self.assertTrue(needs["stacked"]["standing"], needs)
        self.assertEqual((needs["stacked"]["oldBase"], needs["stacked"]["newBase"]), (a_from, self.tip("t-A")), needs)
        self.assertNotEqual(needs["stacked"]["file"], needs["independence"]["file"], needs)
        self.assertIn("what it is stacked on: git diff {} {}".format(a_from, self.tip("t-A")), out)
        # the stacked review, recorded with its pair, lets the rule merge it
        self.independence("t-B")
        line = [r for r in pa_hooks.review_runs(self.dir) if r.get("task") == "t-B" and r.get("standing")]
        self.assertEqual(len(line), 1)
        self.assertEqual((line[0]["oldBase"], line[0]["newBase"]), (a_from, self.tip("t-A")))
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), ["t-B"], out + err)

    def test_a11_5b_a_commit_after_the_check_on_a_stacked_entry_stops(self):  # REVIEW-r2-2 MF-1 (probe P1)
        a, b = self.two()
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.change("t-B", "fb.txt", "later\n")
        new = self.tip("t-B")
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        s = self.stops()
        self.assertEqual(len(s), 1, out + err)
        self.assertIn("a commit after the check", s[0]["why"])
        self.assertNotIn("Checked: " + new, out)
        needs = self.entry("t-B").get("needs") or {}
        self.assertFalse(any(isinstance(n, dict) and n.get("tip") == new for n in needs.values()), needs)

    def test_a11_5c_a_failing_gate_on_a_stacked_entry_stops(self):  # REVIEW-r2-2 MF-1
        a, b = self.two()
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        os.remove(os.path.join(self.evidence("t-B"), "REVIEW.md"))
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertNotIn("SHORT-REVIEW-t-B", out)
        s = self.stops()
        self.assertEqual(len(s), 1, out + err)
        self.assertIn("the gate fails now", s[0]["why"])

    def card_entry_stops(self, spoil, words):
        """Fix round 4, REVIEW-r3-2 MF-1 (probe P2): a card-approved front entry that fails for an R13 cause in a
        --standing run writes the stop; the next run refuses on it, though the branch is back at its checked tip."""
        a = self.joined("t-A", "fa.txt")
        self.passed("t-A")
        self.approve()
        self.refresh("--no-merge")
        self.assertEqual(self.approval("t-A").get("card"), self.cid("d-queue-1"))
        undo = spoil(a)
        remote = self.remote()
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.merged(), [], out + err)
        s = self.stops()
        self.assertEqual(len(s), 1, out + err)
        self.assertIn(words, s[0]["why"])
        self.assertEqual(s[0].get("task"), "t-A", s)
        undo()
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertIn("stopped", err)
        self.assertEqual(self.merged(), [], out + err)
        self.assertEqual(self.remote(), remote)

    def test_a11_5d_a_commit_after_the_check_on_a_card_entry_stops(self):  # REVIEW-r3-2 MF-1 (probe P2)
        def spoil(a):
            self.change("t-A", "fa.txt", "later\n")
            return lambda: sh(self.trees["t-A"], "git", "reset", "-q", "--hard", a)
        self.card_entry_stops(spoil, "a commit after the check")

    def test_a11_5e_a_failing_gate_on_a_card_entry_stops(self):  # REVIEW-r3-2 MF-1
        def spoil(a):
            path = os.path.join(self.evidence("t-A"), "REVIEW.md")
            text = read(path)
            os.remove(path)
            return lambda: write(path, text)
        self.card_entry_stops(spoil, "the gate fails now")

    def not_independent(self, verdict, ind):
        """Fix round 4, VERIFY MF-r3-1: a stacked review that does not find t-B independent stops the rule."""
        a, b = self.two()
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.add_worker("t-B", "t-Bi", "reviewer")
        need = self.stacked_need("t-B")
        write(os.path.join(self.evidence("t-B"), need["file"]), review_file(self.tip("t-B"), "t-Bi", verdict, ind))
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)
        remote = self.remote()
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertEqual(self.ref("main"), a)
        self.assertEqual(self.remote(), remote)
        s = self.stops()
        self.assertEqual(len(s), 1, out + err)
        self.assertIn("did not find it independent", s[0]["why"])
        self.assertIn("stopped at t-B: its independence review did not find it independent; its approval is void", out)
        self.assertTrue(self.approval("t-B") and self.approval("t-B").get("void"), self.approval("t-B"))
        ev = [l for l in self.all_journal() if l.get("event") == "merge-stopped" and l.get("task") == "t-B"]
        self.assertEqual(len(ev), 1, ev)

    def test_a11_1d_a_stacked_review_saying_not_independent_stops(self):  # VERIFY MF-r3-1
        self.not_independent("pass", "no")

    def test_a11_1e_a_stacked_review_with_must_fix_stops(self):  # VERIFY MF-r3-1
        self.not_independent("must fix (1)", "yes")

    def test_a11_9_a_card_merge_after_a_rule_merge_opens_the_push_card(self):  # REVIEW-r2-2 MF-2 (probe P6)
        a, b = self.two()
        self.approve()
        self.refresh("--no-merge")
        # t-163 R3: a void card approval now waits for a new card (and voiding it stops the rule); t-A's approval is
        # taken away instead, so the rule merges t-A and the card merges t-B
        self.set_entries(lambda r: r["entries"][0].update(approval=None))
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual([(m["task"], m.get("standing")) for m in self.qrepo()["merged"]], [("t-A", ON), ("t-B", None)])
        self.assertEqual(self.ref("main"), b)
        self.assertNotIn("push card not opened", out)
        cards = self.push_cards()
        self.assertEqual(len(cards), 1, out + err)
        card = pa.read_json(os.path.join(self.dir, "decisions", self.cid(cards[0]) + ".json"))
        self.assertIn(b, json.dumps(card))


class A13Stops(Standing):
    def setUp(self):
        super().setUp()
        self.joined("t-A", "fa.txt")
        self.passed("t-A")

    def refused(self, words):
        before, refs = snapshot(self.qfile()), self.refs()
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertIn(words, err)
        self.assertEqual(self.merged(), [])
        self.assertEqual(self.refs(), refs)

    def test_a13_1_a_hold(self):
        pa_hooks.append_journal(self.dir, {"by": "person", "hold": "on"})
        self.refused("hold")
        self.assertEqual(len(self.stops()), 1)

    def raw_journal(self, *lines):
        with open(os.path.join(self.dir, "journal.jsonl"), "a", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")

    def stops_around_broken_lines(self):
        out = []
        for line in read(os.path.join(self.dir, "journal.jsonl")).splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if value.get("standing") == "stopped":
                out.append(value)
        return out

    def test_a13_1b_a_torn_hold_line_stops_as_pa_places_reads_it(self):  # fix round 2, REVIEW-2 MF-2
        self.raw_journal('{"by": "person", "hold": "o')
        self.refused("hold is unknown")
        self.assertEqual(len(self.stops_around_broken_lines()), 1)

    def test_a13_1c_a_broken_line_after_the_last_hold_line_stops(self):  # fix round 2, REVIEW-2 MF-2
        pa_hooks.append_journal(self.dir, {"by": "person", "hold": "off"})
        self.raw_journal("not json")
        code, out = self.spush()
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        self.assertIn("hold is unknown", out["refusal"]["message"])
        self.assertEqual(len(self.stops_around_broken_lines()), 1)
        self.assertEqual(self.merged(), [])

    def merges(self):
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertEqual(self.stops(), [])

    def test_a13_2_an_other_answer_on_a_queue_card_does_not_stop_it(self):  # t-262 R1
        dump({"id": "d-8", "task": "t-Z", "kind": "queue", "status": "answered", "answer": "Other", "other": True, "note": "wait",
              "answered": pa.now(), "question": "Q?", "options": []}, os.path.join(self.dir, "decisions-archive", "d-8.json"))
        self.merges()

    def test_a13_3_a_note_written_in_the_panel_does_not_stop_it(self):  # t-262 R1
        dump({"id": "d-8", "task": "t-Z", "kind": "queue", "status": "answered", "answer": "Yes", "note": "but slowly", "answeredBy": "person, in the panel",
              "answered": pa.now(), "question": "Q?", "options": []}, os.path.join(self.dir, "decisions", "d-8.json"))
        self.merges()

    def test_a13_4_no_card_stops_it_before_or_after_since(self):  # t-262 R1
        for cid, at in (("d-8", EARLY), ("d-9", pa.now())):
            dump({"id": cid, "task": "t-A", "kind": "queue", "status": "answered", "answer": "Other", "other": True,
                  "note": "wait", "answered": at, "question": "Q?", "options": []},
                 os.path.join(self.dir, "decisions", cid + ".json"))
        self.turn("on", at="2000-06-01T00:00:00Z")
        self.merges()

    def test_a13_5_resume_when_the_person_turns_it_on_again(self):
        pa_hooks.append_journal(self.dir, {"by": "agent", "trigger": "standing", "standing": "stopped", "permission": ON, "why": "x"})
        self.refused("stopped")
        self.resume()
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)


class A14Push(Standing):
    def merged_two(self):
        a, b = self.two()
        self.smerge()
        self.independence("t-B")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A", "t-B"], out + err)
        return a, b

    def test_a14_1_one_push_of_the_permissions_merges(self):
        a, b = self.merged_two()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + b)
        lines = [l for l in self.all_journal() if l.get("trigger") == "standing" and l.get("push")]
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["by"], lines[0]["standing"], lines[0]["push"]["from"], lines[0]["push"]["to"]), ("agent", ON, self.m0, b))
        self.assertNotIn("textSha", lines[0])
        self.assertIn("next: what the space's rules say after a push", out["message"])
        self.assertEqual(self.push_cards(), [])
        self.assertEqual(self.stops(), [])

    def test_a14_2_a_worker_is_refused(self):
        self.merged_two()
        wt = self.trees["t-A"]
        dump({"task": "t-A", "space": SPACE}, os.path.join(wt, ".claude", "pa-task.json"))
        code, out = self.spush(cwd=wt)
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        code, out = self.spush(env=dict(PA_ENV, HC_TERMINAL_ID="t-Ab"))
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        code, out = self.spush(env=dict(PA_ENV, HC_TERMINAL_ID="t77"))
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a14_2b_the_panel_or_the_person_may_not_use_this_form(self):
        self.merged_two()
        code, out = self.spush(env=PERSON_ENV, tree=PANEL_TREE)
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a14_2c_a_person_in_the_pas_terminal_is_not_an_agent(self):  # fix round 2, VERIFY MF-1
        self.merged_two()
        code, out = self.spush(env=dict(PERSON_ENV, HC_TERMINAL_ID="t0"), tree=PANEL_TREE)
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        self.assertIn("not an agent", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a14_3_permission_off_or_stopped(self):
        self.merged_two()
        self.turn("off")
        code, out = self.spush()
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        self.assertIn("has not turned it on", out["refusal"]["message"])
        self.turn("on", at=EARLY)
        pa_hooks.append_journal(self.dir, {"by": "agent", "trigger": "standing", "standing": "stopped", "permission": ON, "why": "x"})
        code, out = self.spush()
        self.assertEqual((code, out["refusal"]["check"]), (1, "C0"), out)
        self.assertIn("stopped", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def refused_with(self, *checks):
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertIn(out["refusal"]["check"], checks, out)
        self.assertEqual(self.remote().split()[-1] != "", True)
        self.assertEqual(len(self.stops()), 1)

    def test_a14_4_a_commit_after_the_gate(self):
        self.merged_two()
        self.change("t-B", "fb.txt", "later\n")
        self.refused_with("C8a", "C8f")
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a14_4_local_main_ahead_of_the_merged_tip(self):
        self.merged_two()
        self.on_main("README", "by hand\n")
        self.refused_with("C10a")
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a14_4_remote_not_an_ancestor(self):
        self.merged_two()
        other = os.path.join(self.tmp, "other-clone")
        sh(self.tmp, "git", "clone", "-q", "-b", "main", self.url, other)
        sh(other, "git", "config", "user.name", "t")
        sh(other, "git", "config", "user.email", "t@example.invalid")
        write(os.path.join(other, "z.txt"), "z\n")
        sh(other, "git", "add", "z.txt")
        sh(other, "git", "commit", "-q", "-m", "elsewhere")
        sh(other, "git", "push", "-q", "origin", "main")
        moved = self.remote()
        self.refused_with("C11c")
        self.assertEqual(self.remote(), moved)

    def test_a14_4_a_url_rewrite(self):
        self.merged_two()
        sh(self.proj, "git", "config", "url.file:///elsewhere/.insteadOf", self.url)
        self.refused_with("C7b", "C7c")

    def test_a14_4_allowlist_off(self):
        self.merged_two()
        allow = os.path.join(pa.ROOT, "push-allow.json")
        data = pa.read_json(allow)
        data["enabled"] = False
        dump(data, allow)
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertIn(out["refusal"]["check"], ("C0", "C6c"))
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_a14_6_commits_not_merged_on_the_permission(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        self.approve(cid="d-queue-1")
        code, out, err = self.merge()
        self.assertEqual(self.merged(), ["t-A"], out + err)
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertIn("not merged on the permission", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)


class ArchivedTask(Standing):
    """A merge record of a task pa-ledger archive moved to ledger-archive.json is that task's, not an unknown task's."""

    merged_two = A14Push.merged_two

    def move(self, *tids, archive=True):
        """Takes tids out of ledger.json; into ledger-archive.json when archive, else nowhere."""
        led = self.ledger()
        moved = [t for t in led["tasks"] if t["id"] in tids]
        led["tasks"] = [t for t in led["tasks"] if t["id"] not in tids]
        self.set_ledger(led)
        if archive:
            path = os.path.join(self.dir, "ledger-archive.json")
            kept = (pa.read_json(path) or {}).get("tasks") or [] if os.path.exists(path) else []
            dump({"version": 1, "tasks": kept + [dict(t, state="done", archived=pa.now()) for t in moved]}, path)

    def archive_done(self, *tids):
        """As the work of tids ends and pa-ledger archive moves them: worktrees removed and marked removed, workers
        finished, state done, then pa-ledger archive itself."""
        led = self.ledger()
        for t in led["tasks"]:
            if t["id"] in tids:
                sh(self.proj, "git", "worktree", "remove", "--force", t["worktree"])
                t.update(state="done", worktrees=[{"path": t["worktree"], "job": "main", "removed": pa.now()}],
                         workers=[dict(w, finished=True) for w in t["workers"]])
        self.set_ledger(led)
        with mock.patch("sys.stdout"):
            pa.cmd_ledger(args_of(space=SPACE, dry_run=False))
        self.assertEqual(sorted(t["id"] for t in pa.read_ledger_archive(self.dir)[0]), sorted(tids))
        self.assertEqual([t["id"] for t in self.ledger()["tasks"] if t["id"] in tids], [])

    def test_already_after_pa_ledger_archive(self):
        a, b = self.merged_two()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.archive_done("t-A", "t-B")
        code, out = self.spush()
        self.assertEqual((code, out["result"]["state"], out["result"]["to"]), (0, "already", b), out)
        self.assertEqual(self.remote(), "refs/heads/main " + b)
        self.assertEqual(self.stops(), [])

    def test_new_commits_of_an_archived_task_keep_every_check(self):
        self.merged_two()
        self.archive_done("t-A", "t-B")
        code, out = self.spush()
        self.assertEqual((code, out["refusal"]["check"]), (1, "C8g"), out)
        self.assertIn("not found", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.assertEqual(len(self.stops()), 1)

    def test_move_keeps_what_an_earlier_move_archived(self):
        self.merged_two()
        self.move("t-A")
        self.move("t-B")
        self.assertEqual([t["id"] for t in pa.read_ledger_archive(self.dir)[0]], ["t-A", "t-B"])

    def test_archived_tasks_of_the_push_are_found(self):
        a, b = self.merged_two()
        self.move("t-A", "t-B")
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + b)
        self.assertEqual(self.stops(), [])

    def test_an_archived_last_merge_already_pushed_is_already(self):
        a, b = self.merged_two()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.move("t-A", "t-B")
        code, out = self.spush()
        self.assertEqual((code, out["result"]["state"]), (0, "already"), out)
        self.assertEqual(self.stops(), [])

    def test_a_task_in_neither_file_is_still_refused(self):
        self.merged_two()
        self.move("t-A")
        self.move("t-B", archive=False)
        code, out = self.spush()
        self.assertEqual((code, out["refusal"]["check"]), (1, "C8a"), out)
        self.assertEqual(out["refusal"]["message"], "no task t-B in this space's ledger")
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.assertEqual(len(self.stops()), 1)


class LimitForms(unittest.TestCase):
    """REVIEW r4 F1, VERIFY r4 F2: every spelling of a Recorded limit finding line in this space's evidence is listed;
    prose and section titles that only name the label are not."""

    KEPT = ["- **Recorded limit L1** (accepted, no follow-up): K01",
            "1. **Recorded limit (accepted, no follow-up): K02**",
            "- **Recorded limit (accepted)**: K03",
            "- **RL1 Recorded limit:** K04",
            "**Recorded limit 1 (D5): K05**",
            "### F2 — Recorded limit (accepted): K06",
            "### L2 Recorded limit: K07",
            "- **L1 Recorded limit (complicates J2/J3).** K08",
            "### RL-1 (Recorded limit): K09",
            "1. **Recorded limit** — K10",
            "**F2 Recorded limit: K11.**",
            "### 2. Recorded limit — K12",
            "- **RL-J2-1 / RL-J2-2 Recorded limits** (builder's): K13",
            "- **REVIEW round 4 RL2 Recorded limit:** K14",
            "R1. **Recorded limit**: K15",
            "- Recorded limit: K16",
            "**R3-1: Recorded limit, a test gap.** K17",
            "- VERIFY r3 F1 **Recorded limit**: K18",
            "**F1 Recorded limit**: K19",
            "### RL4: Recorded limit. K20",
            "- **L-r2-3 Recorded limit.** K21",
            "- **RL-a Recorded limit: K22**",
            "- F1 **Recorded limit**: K23",
            "1. F3 **Recorded limit:** K24",
            # found by the round 5 probe over this space's evidence (t-007, t-020, t-070, t-130)
            "### F6 — Refuses ordinary work. Recorded limit K25",
            "**M1 — allows more than the spec — recorded limit: K26.**",
            "*Test gap. Recorded limit (the code is right).* K27",
            "- **N-1 Nit / Recorded limit (very narrow race)**: K28",
            "- Judged **Recorded limit (RL6)**, not Must fix. K29",
            "- **REVIEW RL3 (round 1 RL2) Recorded limit:** K30",
            "- **REVIEW RL1 / round 3 RL4 / round 4 RL4 Recorded limit:** K31"]
    SKIPPED = ["- REVIEW F4: recheck step 4 says \"each finding (Must fix, Recorded limit or Nit)\". S01",
               "Labels: a VERIFY.md that contains \"recorded limit\" S02",
               "Matching only `**Recorded limit**` in place of the bare phrase. S03",
               "- F5 **Nit**: not a Recorded limit S04",
               "No Must fix. Recorded limits from rounds 1 and 2 are not re-raised S05",
               "### Recorded limit (new) S06",
               "### Recorded limits to fix: each one is closed S07",
               "Recorded limits (carried, unchanged by this round): S08",
               "  Recorded limit with C2's follow-up. S09",
               "A Recorded limit is a finding that does not block S10",
               "Round 1's Recorded limit (an Other answered twice) S11",
               "No Must fix, no Recorded limit. S12",
               "- The Recorded limits of rounds 1 to 4 stand S13",
               "### Nit / recorded limits S14",
               "- Must fix: none. Recorded limits: RL-1, RL-2 S15",
               "**Narrowing (d-067). Pass, with one Recorded limit (F2).** S16",
               "- **RL2 (left open)**: a fair Recorded limit. S17",
               "- **MF-1 The queue card can drop Recorded limits silently S18",
               "- F4 to F7 are recorded limits for spec S19"]

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        os.makedirs(os.path.join(self.tmp, "evidence", "t-A"))

    def limits(self, text):
        with open(os.path.join(self.tmp, "evidence", "t-A", "REVIEW.md"), "w") as f:
            f.write(text)
        return "\n".join(pa_queue.recorded_limits(self.tmp, "t-A"))

    def test_each_finding_form_is_listed(self):
        for line in self.KEPT:
            with self.subTest(line=line):
                self.assertIn(line.split()[-1].strip("*."), self.limits("## Round 1\n" + line + "\n"))

    def test_prose_and_titles_are_not_listed(self):
        for line in self.SKIPPED:
            with self.subTest(line=line):
                self.assertEqual(self.limits("## Round 1\n" + line + "\n"), "")

    def test_a_round_1_title_does_not_hide_later_rounds(self):  # VERIFY r4 F1, REVIEW r4 F2
        text = ("# t-x VERIFY Round 1\n- F1 **Recorded limit**: OLD\n## Round 2 (diff a..b)\n- F1 **Recorded limit**: MID\n"
                "## Round 3 (diff b..c)\n- F1 **Recorded limit**: NEW\n")
        self.assertEqual(self.limits(text), "F1 **Recorded limit**: NEW")

    # REVIEW r5 F1, VERIFY r5 F1: lines the free-form reader over-lists; under the one form they are prose.
    OVER = ["Recorded limits from round 1 (F2, F3): carried", "- F1 — Must fix. Recorded limit downgraded",
            "**Verdict: pass. Recorded limits: none**", "**Verdict. Recorded limits are carried.**",
            "- R1 Recorded limits must be listed in the report", "### V3 Recorded limits",
            "*Recorded limits are accepted per r-finish-tasks.*", "- round 4 Recorded limits stand",
            "- F4 **Recorded limit**: an old-form line", "- REVIEW F5 [Recorded limit] not the form",
            "  - F6 [Recorded limit] indented", "- F7 [recorded limit] lower case", "- F8 [Recorded limit]",
            "- F9 [Recorded limit]: a colon is not the form"]

    def test_fixed_form_lists_only_its_recorded_limit_lines(self):
        body = "\n".join(self.OVER) + "\n- F1 [Must fix] a\n- F2 [Recorded limit] KEEP\n- F3 [Nit] n\n```\n" \
            "- F10 [Recorded limit] FENCED\n```\n"
        self.assertEqual(self.limits("## Round 6 review\n" + body), "F2 [Recorded limit] KEEP")
        self.assertEqual(self.limits("# t-x review\n" + body), "F2 [Recorded limit] KEEP")  # no heading: the lines
        self.assertEqual(self.limits("## Round 5 review (diff a..b)\n- F1 **Recorded limit**: OLD\n## Round 6 check\n"
                                     "- F1 [Recorded limit] NEW\n- F12 [Recorded limit] TWO\n"),
                         "F1 [Recorded limit] NEW\nF12 [Recorded limit] TWO")

    def test_form_lines_under_the_old_headings(self):  # VERIFY r6 F1, REVIEW r6 F1-F2, VERIFY r6 F4
        self.assertEqual(self.limits("## Round 5 (diff a..b)\n- F1 [Recorded limit] R5\n## Round 6 (diff b..c)\n"
                                     "- F1 [Recorded limit] R6\n"), "F1 [Recorded limit] R6")
        # a form round, then a later round in the old heading and old lines: the later round, by the old reader
        self.assertEqual(self.limits("## Round 6 verify\n- F1 [Recorded limit] R6\n## Round 7 (diff c..d)\n"
                                     "- F1 **Recorded limit**: R7\n"), "F1 **Recorded limit**: R7")
        self.assertEqual(self.limits("## Round 6 review\n- F1 [Recorded limit] R6\n## Round 7 recheck (diff a..b)\n"
                                     "- F1 [Recorded limit] R7\n" + "\n".join(self.OVER) + "\n"), "F1 [Recorded limit] R7")
        self.assertEqual(self.limits("## Round 2 check\n- F1 [Recorded limit] MAIN\n## Round 3 check j2\n"
                                     "- F1 [Recorded limit] J2\n"), "F1 [Recorded limit] J2")  # the job word

    def test_a_file_with_the_form_lists_none_from_a_round_without_findings(self):
        self.assertEqual(self.limits("## Round 5 check\n- F1 [Recorded limit] OLD\n## Round 6 verify\n" +
                                     "\n".join(self.OVER) + "\n"), "")

    def test_a_file_before_the_form_is_read_as_before(self):  # old evidence of tasks in flight
        self.assertEqual(self.limits("## Round 5 review (diff a..b)\n- F1 **Recorded limit**: OLD\n"),
                         "F1 **Recorded limit**: OLD")
        self.assertEqual(self.limits("## Round 2 review\n- F1 **Recorded limit**: EXACT-HEADING\n"),
                         "F1 **Recorded limit**: EXACT-HEADING")  # t-168's heading, findings not in the form


class A14PushJob(Standing):
    """A standing push gates the job(s) the queue merged, not the task's main job."""

    def job_tree(self, tid, job, f, start="main"):
        """A recorded job of tid: its own worktree on <tid>-<job> from start, one commit, VERIFY-<job>.md and
        REVIEW-<job>.md, its pa-gate --job, its queue entry and a passed suite."""
        wt = os.path.join(self.tmp, "wt-{}-{}".format(tid, job))
        sh(self.proj, "git", "worktree", "add", "-q", "-b", "{}-{}".format(tid, job), wt, start)
        self.trees[tid + "/" + job] = wt
        write(os.path.join(wt, f), job + "\n")
        sh(wt, "git", "add", f)
        sh(wt, "git", "commit", "-q", "-m", "{} job {}".format(tid, job))
        led = self.ledger()
        t = next(t for t in led["tasks"] if t["id"] == tid)
        t["worktrees"] = (t.get("worktrees") or [{"path": t["worktree"], "job": "main"}]) + [{"path": wt, "job": job}]
        self.set_ledger(led)
        self.job_round(tid, job, wt)
        return wt

    def job_round(self, tid, job, wt):
        """The job's checked state at its worktree's HEAD: VERIFY-<job>.md and REVIEW-<job>.md, its pa-gate --job,
        its queue entry and a passed suite."""
        ev = self.evidence(tid)
        write(os.path.join(ev, "VERIFY-{}.md".format(job)), "text\nChecked: {}\nVerdict: pass\n".format(sh(wt, "git", "rev-parse", "HEAD")))
        write(os.path.join(ev, "REVIEW-{}.md".format(job)), "text\n")
        write(os.path.join(ev, "COMMIT-{}.md".format(job)), sh(wt, "git", "log", "-1", "--format=%B", "HEAD") + "\n")
        code, out, err = self.run_main(pa_hooks, ["pa-gate", tid, "--job", job, "--space", SPACE])
        self.assertEqual(code, 0, out + err)
        code, out, err = self.queue("add", tid, "--job", job, "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        found = pa_suite_module.pins(types.SimpleNamespace(**vars(pa_hooks)), wt)
        stamp = pa.now()
        pa_hooks.suite_record(self.dir, {"task": tid, "root": wt}, "full", 0, 1.0, found, {"start": stamp, "end": stamp})
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)

    def merged_job(self, job, f):
        wt = self.job_tree("t-J", job, f)
        code, out, err = self.smerge()
        self.assertEqual([(m["task"], m.get("job")) for m in self.qrepo().get("merged") or [] if m.get("standing") == ON][-1:],
                         [("t-J", job)], out + err)
        return wt

    def main_job_mid_fix(self):
        self.change("t-J", "fj0.txt", "mid-fix\n")

    def setUp(self):
        super().setUp()
        self.task("t-J", [("fj0.txt", "main job\n")])

    def test_vp1_a_job_merged_on_the_rule_is_gated_as_that_job(self):
        wt = self.merged_job("j2", "fj2.txt")
        self.main_job_mid_fix()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + sh(wt, "git", "rev-parse", "HEAD"))
        self.assertEqual(self.stops(), [])

    def test_vp1b_the_push_card_after_a_jobs_merge_gates_that_job(self):
        wt = self.merged_job("j2", "fj2.txt")
        self.main_job_mid_fix()
        with pa_push.push_lock(self.dir):
            card, _replaced = pa_push.plan_card(self.dir, SPACE, "t-J", self.proj)
        self.assertEqual((card["push"].get("job"), card["push"]["commit"], card["evidence"]),
                         ("j2", sh(wt, "git", "rev-parse", "HEAD"), ["GATE-j2.json", "REVIEW-j2.md"]))
        report = self.check(card["id"])
        self.assertTrue(report["ok"], report)

    def test_vp2_the_jobs_content_moved_after_its_gate_refuses(self):
        wt = self.merged_job("j2", "fj2.txt")
        write(os.path.join(wt, "fj2.txt"), "later\n")
        sh(wt, "git", "add", "fj2.txt")
        sh(wt, "git", "commit", "-q", "-m", "later")
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertIn(out["refusal"]["check"], ("C8a", "C8f"), out)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.assertEqual(len(self.stops()), 1)

    def test_vp3_the_main_job_is_gated_as_before(self):
        self.add("t-J")
        self.passed("t-J")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-J"], out + err)
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + self.tip("t-J"))

    def two_jobs(self):
        w2 = self.merged_job("j2", "fj2.txt")
        w3 = self.merged_job("j3", "fj3.txt")
        return w2, w3

    def test_vp4_two_merged_jobs_both_pass(self):
        w2, w3 = self.two_jobs()
        self.main_job_mid_fix()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + sh(w3, "git", "rev-parse", "HEAD"))

    def test_vp4_two_merged_jobs_the_earlier_one_moved_refuses(self):
        w2, w3 = self.two_jobs()
        write(os.path.join(w2, "fj2.txt"), "later\n")
        sh(w2, "git", "add", "fj2.txt")
        sh(w2, "git", "commit", "-q", "-m", "later")
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C8a", out)
        self.assertIn("job j2", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # A (task, job) merged twice in the batch is checked at its last merge, the tip its GATE file pins, never at an earlier one

    def job_merged_twice(self, job, f):
        """job merged on the rule, then its next round (one more commit, checked, gated, queued, suite) merged too."""
        wt = self.merged_job(job, f)
        write(os.path.join(wt, f), "round 2\n")
        sh(wt, "git", "add", f)
        sh(wt, "git", "commit", "-q", "-m", "{} round 2".format(job))
        self.job_round("t-J", job, wt)
        code, out, err = self.smerge()
        self.assertEqual([(m["task"], m.get("job")) for m in self.qrepo().get("merged") or [] if m.get("standing") == ON],
                         [("t-J", job), ("t-J", job)], out + err)
        return wt

    def test_r3_a_job_merged_twice_then_another_job_of_the_task(self):
        self.job_merged_twice("j2", "fj2.txt")
        w3 = self.merged_job("j3", "fj3.txt")
        self.main_job_mid_fix()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + sh(w3, "git", "rev-parse", "HEAD"))
        self.assertEqual(self.stops(), [])

    def test_r3_a_job_merged_twice_then_another_task(self):
        self.job_merged_twice("j2", "fj2.txt")
        b = self.joined("t-B", "fb.txt")
        self.passed("t-B")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged()[-1:], ["t-B"], out + err)
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + b)

    def test_r3_a_job_merged_twice_then_moved_refuses(self):  # the fix checks the last merge, still fail-closed
        w2 = self.job_merged_twice("j2", "fj2.txt")
        self.merged_job("j3", "fj3.txt")
        write(os.path.join(w2, "fj2.txt"), "later\n")
        sh(w2, "git", "add", "fj2.txt")
        sh(w2, "git", "commit", "-q", "-m", "later")
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C8a", out)
        self.assertIn("job j2", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # A caller that knows the job, the main job included, gates that job, never a stale merged record of another job at local main's tip

    def pushed_job_then_main_ready(self):
        """t-J job j2 merged on the rule and pushed; t-J's main job rebased onto main and gated. j2's tip."""
        wt = self.merged_job("j2", "fj2.txt")
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        j2tip = sh(wt, "git", "rev-parse", "HEAD")
        self.assertEqual(self.remote(), "refs/heads/main " + j2tip)
        sh(self.trees["t-J"], "git", "rebase", "-q", "main")
        self.checked("t-J")
        code, out, _err = self.gate("t-J")
        self.assertEqual(code, 0, out)
        return j2tip

    def main_entry_card(self):
        self.add("t-J")
        self.passed("t-J")
        self.turn("off")
        self.tool_on_path()
        code, out, err = self.make_card("Recorded limits: t-J none")
        self.assertEqual(code, 0, out + err)
        return self.queue_cards()[-1]

    def test_r2_queue_card_check_of_a_job_entry_gates_that_job(self):
        wt = self.job_tree("t-J", "j2", "fj2.txt")
        self.main_job_mid_fix()
        self.turn("off")
        self.tool_on_path()
        code, out, err = self.make_card("Recorded limits: t-J none")
        self.assertEqual(code, 0, out + err)
        opt = self.check(self.queue_cards()[0])["options"][0]
        self.assertTrue(opt["push"]["ok"], opt["push"])
        self.assertEqual(opt["push"]["commit"], sh(wt, "git", "rev-parse", "HEAD"))

    def test_r2_queue_card_check_of_the_main_entry_after_a_pushed_job(self):
        self.pushed_job_then_main_ready()
        opt = self.check(self.main_entry_card())["options"][0]
        self.assertEqual(opt["mergeNow"], ["t-J"])
        self.assertTrue(opt["push"]["ok"], opt["push"])
        self.assertEqual(opt["push"]["commit"], self.tip("t-J"))

    def test_r2_queue_card_run_pushes_what_its_check_showed(self):
        self.pushed_job_then_main_ready()
        cid = self.main_entry_card()
        r = self.check(cid)
        opt = r["options"][0]
        code, out = self.run_card(opt["label"], cid, seen=r["seen"])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + self.tip("t-J"))
        self.assertEqual(opt["push"]["commit"], self.tip("t-J"), opt["push"])

    def test_r2_plan_of_the_main_job_ahead_of_local_main(self):  # pa-push-main plan t-J
        self.pushed_job_then_main_ready()
        with pa_push.push_lock(self.dir):
            card, _replaced = pa_push.plan_card(self.dir, SPACE, "t-J", self.proj)
        self.assertEqual((card["push"]["job"], card["push"]["commit"], card["evidence"]),
                         ("main", self.tip("t-J"), ["GATE.json", "REVIEW.md"]))
        report = self.check(card["id"])
        self.assertTrue(report["ok"], report)

    def test_r2_a_card_naming_a_job_that_is_not_a_job_id_refuses(self):  # the class: a job spelling gather misreads
        self.pushed_job_then_main_ready()
        with pa_push.push_lock(self.dir):
            card, _replaced = pa_push.plan_card(self.dir, SPACE, "t-J", self.proj)
        path = pa_push.card_file(self.dir, card["id"])
        data = pa.read_json(path)
        data["push"]["job"] = "../j2"
        dump(data, path)
        report = self.check(card["id"])
        self.assertFalse(report["ok"], report)
        self.assertEqual(report["refusal"]["check"], "C8a", report)


    # The plan command: with no job named, the default job's gate ahead of
    # local main wins even when it no longer passes (implied_job does not run the gate): the person's plan of the task
    # refuses C8a naming the main job, fail-closed, while the Project Agent's path, which names the job, pushes j2

    def test_r4_plan_with_the_main_gate_ahead_but_failing_refuses_and_the_standing_push_gates_j2(self):
        wt = self.merged_job("j2", "fj2.txt")
        sh(self.trees["t-J"], "git", "rebase", "-q", "main")
        self.checked("t-J")
        code, out, _err = self.gate("t-J")
        self.assertEqual(code, 0, out)
        self.main_job_mid_fix()
        with pa_push.push_lock(self.dir):
            with self.assertRaises(pa_push.Refused) as e:
                pa_push.plan_card(self.dir, SPACE, "t-J", self.proj)
        self.assertEqual(e.exception.check, "C8a", e.exception.message)
        self.assertIn("the full gate for t-J does not pass now", e.exception.message)
        self.assertEqual(self.push_cards(), [])
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + sh(wt, "git", "rev-parse", "HEAD"))


class A14PushBatch(Standing):
    """Every task the queue merged into the push is re-gated."""

    merged_two = A14Push.merged_two

    def test_r2_an_earlier_task_of_the_batch_moved_after_its_merge_refuses(self):
        self.merged_two()
        self.change("t-A", "fa.txt", "later\n")
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C8a", out)
        self.assertIn("t-A", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
        self.assertEqual(len(self.stops()), 1)

    def test_r2_an_earlier_task_of_the_batch_without_its_gate_refuses(self):
        self.merged_two()
        os.remove(os.path.join(self.evidence("t-A"), "GATE.json"))
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertIn(out["refusal"]["check"], ("C8a", "C8b"), out)
        self.assertIn("t-A", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # A task merged twice in the batch is checked at its last merge

    def merge_round(self, tid, f, text):
        """tid's next round: one more commit, checked, gated, queued, suite passed, merged on the rule."""
        self.change(tid, f, text)
        self.checked(tid)
        self.assertEqual(self.gate(tid)[0], 0)
        self.add(tid)
        self.passed(tid)
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged()[-2:], [tid, tid], out + err)

    def merged_twice(self, f="fa2.txt"):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.merge_round("t-A", f, "round 2\n")

    def test_r3_p1_earlier_task_merged_twice_then_another_task(self):
        self.merged_twice()
        b = self.joined("t-B", "fb.txt")
        self.passed("t-B")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A", "t-A", "t-B"], out + err)
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + b)
        self.assertEqual(self.stops(), [])

    def test_r3_reviewer_probe_same_file_round_then_another_task(self):
        self.merged_twice("fa.txt")
        b = self.joined("t-B", "fb.txt")
        self.passed("t-B")
        self.smerge()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + b)

    def test_r3_p1_control_pushed_as_the_task_merged_twice(self):
        self.merged_twice()
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + self.tip("t-A"))

    def test_r3_earlier_task_merged_twice_then_moved_refuses(self):
        self.merged_twice()
        self.joined("t-B", "fb.txt")
        self.passed("t-B")
        self.smerge()
        self.change("t-A", "fa.txt", "later\n")
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C8a", out)
        self.assertIn("t-A", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # A record pa-queue wrote for a hand merge is re-gated like
    # any other merged record (a push card's check; a standing push refuses a commit not merged on the rule before
    # this); its tip is the entry branch's tip, so a gated branch merged by hand goes through and one whose gate is
    # gone refuses (fail-closed: the push never carries a task's commit unchecked)

    def hand_merged_then_rule(self):
        self.two()
        sh(self.proj, "git", "merge", "-q", "--ff-only", "t-A-x")
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)
        self.assertEqual([(m["task"], m.get("by")) for m in self.qrepo()["merged"]], [("t-A", "hand")])
        if self.entry("t-B").get("needs"):
            self.independence("t-B")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-B"], out + err)

    def card_check(self):
        with pa_push.push_lock(self.dir):
            card, _replaced = pa_push.plan_card(self.dir, SPACE, "t-B", self.proj)
        self.assertEqual([i["task"] for i in card["push"].get("batch") or []], ["t-A", "t-B"], card["push"])
        return self.check(card["id"])

    def test_r3_a_hand_merged_gated_task_in_the_batch_goes_through(self):
        self.hand_merged_then_rule()
        report = self.card_check()
        self.assertTrue(report["ok"], report)

    def test_r3_a_hand_merged_task_without_its_gate_refuses(self):
        self.hand_merged_then_rule()
        with pa_push.push_lock(self.dir):
            card, _replaced = pa_push.plan_card(self.dir, SPACE, "t-B", self.proj)
        os.remove(os.path.join(self.evidence("t-A"), "GATE.json"))
        report = self.check(card["id"])
        self.assertFalse(report["ok"], report)
        self.assertIn(report["refusal"]["check"], ("C8a", "C8b"), report)
        self.assertIn("t-A", report["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # A hand-merged task whose worktree moved on after the hand merge refuses a
    # push card for another task, naming the task (fail-closed, the same rule as a queue merge that moved)
    def test_r4_a_hand_merged_task_moved_after_its_merge_refuses(self):
        self.hand_merged_then_rule()
        with pa_push.push_lock(self.dir):
            card, _replaced = pa_push.plan_card(self.dir, SPACE, "t-B", self.proj)
        self.change("t-A", "fa.txt", "later\n")
        report = self.check(card["id"])
        self.assertFalse(report["ok"], report)
        self.assertEqual(report["refusal"]["check"], "C8a", report)
        self.assertIn("for t-A job main", report["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # A task merged twice is gated at its last merge; that gate covers
    # the earlier merge only when the later tip holds it. The queue path always does (the later entry is rebased onto
    # main, which holds the earlier merge): pinned here. A later merge that does not hold the earlier one (a branch
    # rewritten and merged by hand with a merge commit) refuses C8e, naming both tips.
    def test_r4_queue_merged_twice_the_later_tip_holds_the_earlier(self):
        self.merged_twice()
        first, second = [m["tip"] for m in self.qrepo()["merged"] if m["task"] == "t-A"]
        self.assertEqual(sh(self.proj, "git", "merge-base", "--is-ancestor", first, second), "")

    def test_r4_an_earlier_merge_the_later_one_does_not_hold_refuses(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.change("t-A", "fa2.txt", "round 2\n")
        self.checked("t-A")
        self.assertEqual(self.gate("t-A")[0], 0)
        self.add("t-A")  # pa-queue rebases the entry onto main, which holds the first merge: rewrite it after
        sh(self.trees["t-A"], "git", "reset", "-q", "--hard", self.m0)
        self.change("t-A", "fa2.txt", "rewritten\n")
        self.checked("t-A")
        self.assertEqual(self.gate("t-A")[0], 0)
        sh(self.proj, "git", "merge", "-q", "--no-ff", "-m", "hand merge", "t-A-x")
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)
        merged = self.qrepo()["merged"]
        self.assertEqual([(m["task"], m.get("by")) for m in merged], [("t-A", "queue"), ("t-A", "hand")], merged)
        first, second = merged[0]["tip"], merged[1]["tip"]
        self.assertNotEqual(sh(self.proj, "git", "merge-base", first, second), first)
        self.joined("t-B", "fb.txt")
        self.passed("t-B")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A", "t-B"], out + err)
        with pa_push.push_lock(self.dir):
            with self.assertRaises(pa_push.Refused) as e:
                pa_push.plan_card(self.dir, SPACE, "t-B", self.proj)
        self.assertEqual(e.exception.check, "C8e", e.exception.message)
        self.assertIn("t-A", e.exception.message)
        self.assertIn(first[:12], e.exception.message)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # With several failing batch items the refusal names the oldest merge first
    def test_r4_two_failing_earlier_tasks_name_the_oldest(self):
        self.merged_two()
        self.joined("t-C", "fc.txt")
        self.passed("t-C")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A", "t-B", "t-C"], out + err)
        self.change("t-A", "fa.txt", "later\n")
        self.change("t-B", "fb.txt", "later\n")
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C8a", out)
        self.assertIn("for t-A job main", out["refusal"]["message"])
        self.assertNotIn("t-B", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # The pushed (task, job)'s own merges in the batch get the same
    # ancestor check as any other (task, job)'s earlier merges, against the commit its gate pins (the push commit).
    # gather never builds such a batch (queue_labels only takes a tip the push commit holds), so the batch is
    # widened here with a merge of the pushed task at a commit the push does not hold.
    def test_r5_the_pushed_tasks_own_merge_the_push_does_not_hold_refuses(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        sh(self.proj, "git", "branch", "side", self.m0)
        sh(self.proj, "git", "checkout", "-q", "side")
        write(os.path.join(self.proj, "fside.txt"), "side\n")
        sh(self.proj, "git", "add", "fside.txt")
        sh(self.proj, "git", "commit", "-q", "-m", "side")
        side = self.ref("side")
        sh(self.proj, "git", "checkout", "-q", "main")
        real = pa_push.queue_labels

        def wider(s, path, remote, commit, merged):
            labels, batch = real(s, path, remote, commit, merged)
            return labels, [{"task": "t-A", "job": None, "tip": side, "count": 1}] + batch

        with pa_push.push_lock(self.dir), mock.patch.object(pa_push, "queue_labels", wider):
            with self.assertRaises(pa_push.Refused) as e:
                pa_push.plan_card(self.dir, SPACE, "t-A", self.proj)
        self.assertEqual(e.exception.check, "C8e", e.exception.message)
        self.assertIn(side, e.exception.message)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_r5_the_pushed_tasks_own_merges_held_by_the_push_go_through(self):  # pin: the queue path, merged twice
        self.merged_twice()
        with pa_push.push_lock(self.dir):
            card, _replaced = pa_push.plan_card(self.dir, SPACE, "t-A", self.proj)
        self.assertEqual([i["task"] for i in card["push"].get("batch") or []], ["t-A", "t-A"], card["push"])
        report = self.check(card["id"])
        self.assertTrue(report["ok"], report)

    # "Oldest first" is by each (task, job)'s first merge: a batch
    # A1, B1, A2, C with A and B both failing names A
    def merge_next(self, tid, f, text=None):
        if text is None:
            self.joined(tid, f)
        else:  # the next round starts from main, which holds t-B now (as a worker's rebase would)
            sh(self.trees[tid], "git", "reset", "-q", "--hard", self.ref("main"))
            self.change(tid, f, text)
            self.checked(tid)
            self.assertEqual(self.gate(tid)[0], 0)
            self.add(tid)
        self.passed(tid)
        code, out, err = self.smerge()
        if self.standing_merged()[-1:] != [tid] and (self.entry(tid).get("needs") or {}):
            self.independence(tid)
            code, out, err = self.smerge()
        self.assertEqual(self.standing_merged()[-1:], [tid], out + err)

    def test_r5_oldest_first_is_by_the_first_merge(self):
        self.merge_next("t-A", "fa.txt")
        self.merge_next("t-B", "fb.txt")
        self.merge_next("t-A", "fa2.txt", "round 2\n")
        self.merge_next("t-C", "fc.txt")
        self.assertEqual(self.standing_merged(), ["t-A", "t-B", "t-A", "t-C"])
        self.change("t-A", "fa.txt", "later\n")
        self.change("t-B", "fb.txt", "later\n")
        code, out = self.spush()
        self.assertEqual(code, 1, out)
        self.assertEqual(out["refusal"]["check"], "C8a", out)
        self.assertIn("for t-A job main", out["refusal"]["message"])
        self.assertNotIn("t-B", out["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)


    # A batch tip that is not a commit id is not held, in both ancestor checks. gather never builds such a batch
    # (queue_labels drops it), so the batch is widened with a mock. A short id of a held commit (and HEAD) would be
    # held if it reached git: these fail if held() stops checking the tip is a commit id.
    NOT_IDS = (None, "--all", "HEAD", "main", "")

    def widened(self, pushed, extra, also=None):
        real = pa_push.queue_labels

        def wider(s, path, remote, commit, merged):
            labels, batch = real(s, path, remote, commit, merged)
            return labels, extra + (also(batch) if also else batch)

        with pa_push.push_lock(self.dir), mock.patch.object(pa_push, "queue_labels", wider):
            with self.assertRaises(pa_push.Refused) as e:
                pa_push.plan_card(self.dir, SPACE, pushed, self.proj)
        return e.exception

    def test_r6_d23_the_pushed_tasks_merge_at_a_non_commit_tip_refuses(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        for tip in self.NOT_IDS + (self.m0[:12],):
            with self.subTest(tip=tip):
                e = self.widened("t-A", [{"task": "t-A", "job": None, "tip": tip, "count": 1}])
                self.assertEqual(e.check, "C8e", e.message)
                self.assertIn("does not hold", e.message)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    def test_r6_d23_an_earlier_merge_at_a_non_commit_tip_refuses(self):
        self.merged_two()
        for tip in self.NOT_IDS + (self.m0[:12],):
            with self.subTest(tip=tip):
                e = self.widened("t-B", [{"task": "t-A", "job": None, "tip": tip, "count": 1}])
                self.assertEqual(e.check, "C8e", e.message)
                self.assertIn("t-A job main was merged at", e.message)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)

    # held() checks the holding tip too. A last merged tip that is not a commit id
    # (a short id, pinned so by a GATE file edited by hand) does not hold an earlier merge, even one git would resolve.
    def test_r6_a_last_merge_at_a_non_commit_tip_holds_nothing(self):
        self.merged_two()
        a = [m["tip"] for m in self.qrepo()["merged"] if m["task"] == "t-A"][0]
        path = os.path.join(self.evidence("t-A"), "GATE.json")
        with open(path) as f:
            gate = json.load(f)
        for c in gate["commits"]:
            if c.get("commit") == a:
                c["commit"] = a[:12]
        write(path, json.dumps(gate))

        def short_last(batch):
            return [dict(i, tip=a[:12]) if i["task"] == "t-A" and i["tip"] == a else i for i in batch]

        e = self.widened("t-B", [{"task": "t-A", "job": None, "tip": a, "count": 1}], short_last)
        self.assertEqual(e.check, "C8e", e.message)
        self.assertIn("t-A job main was merged at " + a, e.message)
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)


if __name__ == "__main__":
    unittest.main()

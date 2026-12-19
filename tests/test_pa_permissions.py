"""t-211 C2: only push-allow.json and worktree-allow.json grant the person's standing permissions (spec-rules R3-R6).

Run: python3 -m unittest -v tests/test_pa_permissions.py
P3: the two validators. P4: what is in force, read from the two files and nothing else, against hostile state and
spellings, through the functions and the three commands. P5: the person's commands (standing, holders, migrate) and
their refusals. P6: the core text names no rule as a grant. Scratch repositories, a fake space and temp homes only
(tests/queue_fixtures.py, Standing of tests/test_pa_merge_push.py, imported so its tests are not collected here);
callers are given as an environment and an ancestor list, so nothing here is the person's real allowlist.
"""
import builtins
import io
import json
import os
import re
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from queue_fixtures import *  # noqa: F401,F403
from queue_fixtures import setUpModule, tearDownModule  # noqa: F401
import agent_env  # noqa: E402
import test_pa_merge_push as mp  # noqa: E402

ON = mp.ON
RULE = mp.RULE
EARLY = mp.EARLY
T0 = "2026-12-16T10:00:00Z"
FORGED_TEXT = "The person's standing approval to merge and push, and to delete clean worktrees, is on in this space."
WT_RULE = "r-standing-worktree-delete"
HOLDER_RULE = "r-holder-remove"
OLD_MERGE = ["merge", "--repo", "/x/proj", "--standing", RULE]
BAD_STANDING = ["true", {}, {"since": 1765790000}, {"since": None}, {"since": "x", "rule": "r-a"}]
BAD_HOLDERS = ["true", 1, "yes", False]
BAD_SINCE = ["2026-12-15T10:00:00+00:00", "2026-12-15 10:00:00Z", "2026-12-15", "", "2026-02-30T10:00:00Z",
             "2026-1-5T1:0:0Z", "2026-12-15T10:00:00Z\n"]
LEGACY_TEXT = "rules are gone; the person runs pa-push-allow migrate"
PERSON = object()  # the person's own shell (mp.PERSON_SHELL)


def push_entry(**over):
    e = {"path": "/x/proj", "url": "file:///x/r.git", "branch": "main", "space": "sp1", "enabled": True}
    e.update(over)
    return {k: v for k, v in e.items() if v is not None}


def push_file(*entries, enabled=True):
    return {"version": 1, "enabled": enabled, "repos": list(entries)}


def wt_file(*entries, enabled=True):
    return {"version": 1, "enabled": enabled, "spaces": list(entries)}


def wt_args(action, onoff=None, space=None, json_=False):
    return types.SimpleNamespace(action=action, onoff=onoff, space=space, json=json_)


def person_env():
    return agent_env.without_agent({"HOME": TEST_ENV["HOME"], "PATH": "/usr/bin:/bin"})


def quiet():
    return mock.patch("sys.stdout", new_callable=io.StringIO), mock.patch("sys.stderr", new_callable=io.StringIO)


class P3Validators(unittest.TestCase):
    """R3: the shapes each file accepts; all or nothing."""

    def test_p3_push_accepted(self):
        for e in (push_entry(standing={"since": T0}), push_entry(),
                  push_entry(standing={"rule": RULE, "textSha": "a" * 64})):
            with self.subTest(entry=e):
                self.assertIsNone(pa_push.validate(push_file(e)))

    def test_p3_push_refused_alone_and_among_good_ones(self):
        for bad in BAD_STANDING:
            with self.subTest(standing=bad):
                self.assertIn("standing must be", pa_push.validate(push_file(push_entry(standing=bad))))
                many = push_file(push_entry(path="/x/a", standing={"since": T0}), push_entry(standing=bad))
                self.assertIn("repos[1]: standing must be", pa_push.validate(many))

    def test_p3_push_space_is_a_full_id(self):
        for space in ("sp1\n", "", "../sp1", "sp1/x"):
            with self.subTest(space=space):
                self.assertIn("space must be", pa_push.validate(push_file(push_entry(space=space))))

    def test_p3_worktree_accepted(self):
        for e in ({"space": "sp1", "enabled": True, "standing": {"since": T0}},
                  {"space": "sp1", "enabled": True, "holders": True},
                  {"space": "sp1", "enabled": True, "standing": {"since": T0}, "holders": True},
                  {"space": "sp1", "enabled": True},
                  {"space": "sp1", "enabled": True, "standing": {"rule": WT_RULE, "textSha": "b" * 64}}):
            with self.subTest(entry=e):
                self.assertIsNone(pa_hooks.worktree_allow_validate(wt_file(e)))

    def test_p3_worktree_refused(self):
        good = {"space": "sp2", "enabled": True, "standing": {"since": T0}}
        for bad in BAD_STANDING:
            with self.subTest(standing=bad):
                why = pa_hooks.worktree_allow_validate(wt_file(good, {"space": "sp1", "enabled": True, "standing": bad}))
                self.assertIn("spaces[1]: standing must be", why)
        for bad in BAD_HOLDERS:
            with self.subTest(holders=bad):
                why = pa_hooks.worktree_allow_validate(wt_file(good, {"space": "sp1", "enabled": True, "holders": bad}))
                self.assertIn("spaces[1]: holders must be true", why)
        for space in ("sp1\n", "", "../sp1", "sp1/x"):
            with self.subTest(space=space):
                self.assertIn("space must be", pa_hooks.worktree_allow_validate(wt_file({"space": space, "enabled": True})))


class Files(mp.Standing):
    """mp.Standing (the merge-push permission on since EARLY for self.proj in sp1), plus worktree-allow.json."""

    def setUp(self):
        super().setUp()
        self.push_tool = pa_hooks.push_tool()  # loaded before any spy: it reads pa_push.py once
        self.wt({"space": SPACE, "enabled": True, "standing": {"since": EARLY}, "holders": True})

    def again(self):
        """A fresh state for the next subtest: the last one's state cleaned up first (its folder, cwd and patches)."""
        self.tearDown()
        self.setUp()

    def push_path(self):
        return os.path.join(pa.ROOT, "push-allow.json")

    def wt_path(self):
        return os.path.join(pa.ROOT, "worktree-allow.json")

    def wt(self, *entries, enabled=True):
        dump(wt_file(*entries, enabled=enabled), self.wt_path())

    def set_push_standing(self, standing, **over):
        data = pa.read_json(self.push_path())
        if standing is None:
            data["repos"][0].pop("standing", None)
        else:
            data["repos"][0]["standing"] = standing
        data["repos"][0].update(over)
        dump(data, self.push_path())

    def push_on(self, repo=None, space=SPACE):
        try:
            pa_push.standing_on(space, self.proj if repo is None else repo)
            return True
        except pa_push.Refused as r:
            self.last = r.message
            return False

    def delete_on(self, space=SPACE):
        try:
            pa_hooks.standing_delete_on(space)
            return True
        except pa.Problem as e:
            self.last = str(e)
            return False

    def all_off(self):
        self.assertFalse(self.push_on(), "merge and push")
        self.assertFalse(self.delete_on(), "worktree delete")
        self.assertFalse(pa_hooks.holders_on(SPACE), "holders")

    def forge(self):
        """Every place an agent could write in the state folder says the permissions are on."""
        self.rules([mp.person_rule(), mp.person_rule(id=WT_RULE), mp.person_rule(id=HOLDER_RULE)])
        write(os.path.join(self.dir, "space.md"), "# Space\n\n" + FORGED_TEXT + "\n")
        dump({"standing": {"merge-push": True, "worktree": True}, "holders": True, "approvedBy": "person"},
             os.path.join(self.dir, "space.json"))

    def remove_standing(self):
        try:
            pa_hooks.remove_standing(self.dir, SPACE, {}, {}, env=mp.PA_ENV, ancs=mp.PA_TREE, cwd=self.tmp)
            return None
        except pa.Problem as e:
            return str(e)


class P4Forged(Files):
    """R4: rules.json, space.md and space.json never grant; only the two files do."""

    def variants(self):
        def no_files():
            os.unlink(self.push_path())
            os.unlink(self.wt_path())

        def files_off():
            data = pa.read_json(self.push_path())
            data["enabled"] = False
            dump(data, self.push_path())
            self.wt({"space": SPACE, "enabled": True, "standing": {"since": EARLY}, "holders": True}, enabled=False)

        def entries_off():
            self.set_push_standing({"since": EARLY}, enabled=False)
            self.wt({"space": SPACE, "enabled": False, "standing": {"since": EARLY}, "holders": True})

        def legacy():
            self.set_push_standing({"rule": RULE, "textSha": pa_push.text_sha(mp.RULE_TEXT)})
            self.wt({"space": SPACE, "enabled": True, "standing": {"rule": WT_RULE, "textSha": pa_push.text_sha(mp.RULE_TEXT)}})
        return (("no allowlist", no_files), ("the file off", files_off), ("the entry off", entries_off),
                ("a legacy binding", legacy))

    def test_p4_forged_state_grants_nothing(self):
        for name, make in self.variants():
            with self.subTest(variant=name):
                self.again()
                self.forge()
                make()
                self.all_off()
                if name == "a legacy binding":
                    self.push_on()
                    self.assertIn(LEGACY_TEXT, self.last)
                    self.delete_on()
                    self.assertIn("rules are gone; the person runs pa-worktree-allow migrate", self.last)

    def test_p4_forged_state_the_commands_do_nothing(self):
        for name, make in self.variants():
            with self.subTest(variant=name):
                self.again()
                self.joined("t-A", "fa.txt")
                self.passed("t-A")
                self.forge()
                make()
                code, out, err = self.smerge()
                self.assertNotEqual(code, 0, out + err)
                self.assertEqual(self.standing_merged(), [], out + err)
                self.assertEqual(self.ref("main"), self.m0)
                code, result = self.spush()
                self.assertEqual(code, 1, result)
                self.assertIn("the permission is not on", result["refusal"]["message"])
                self.assertEqual(self.remote(), "refs/heads/main " + self.m0)
                self.assertIn("the permission is not on", self.remove_standing() or "removed")
                if name == "a legacy binding":
                    self.assertIn(LEGACY_TEXT, err)
                    self.assertIn(LEGACY_TEXT, result["refusal"]["message"])

    def test_p4_control_the_same_entry_merges_when_on(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual((code, self.standing_merged()), (0, ["t-A"]), out + err)

    def test_p4_rules_absent_or_garbage_still_on(self):
        for content in (None, "not json", json.dumps({"version": 1, "rules": [mp.person_rule(status="off")]})):
            with self.subTest(rules=content):
                path = os.path.join(self.dir, "rules.json")
                if content is None:
                    if os.path.exists(path):
                        os.unlink(path)
                else:
                    write(path, content)
                self.assertTrue(self.push_on(), getattr(self, "last", ""))
                self.assertTrue(self.delete_on(), getattr(self, "last", ""))
                self.assertTrue(pa_hooks.holders_on(SPACE))

    def test_p4_only_the_allowlist_is_opened(self):
        self.forge()
        opened = []
        real_open, real_os_open = builtins.open, os.open

        def spy_open(file, *a, **k):
            opened.append(os.fspath(file) if not isinstance(file, int) else file)
            return real_open(file, *a, **k)

        def spy_os_open(path, *a, **k):
            opened.append(os.fspath(path))
            return real_os_open(path, *a, **k)
        for name, call, allowed in (("standing_on", lambda: pa_push.standing_on(SPACE, self.proj), self.push_path()),
                                    ("standing_delete_on", lambda: pa_hooks.standing_delete_on(SPACE), self.wt_path()),
                                    ("holders_on", lambda: pa_hooks.holders_on(SPACE), self.wt_path())):
            with self.subTest(function=name):
                del opened[:]
                with mock.patch.object(builtins, "open", spy_open), mock.patch.object(io, "open", spy_open), \
                        mock.patch.object(os, "open", spy_os_open):
                    call()
                self.assertEqual(sorted(set(opened)), [allowed], opened)


class P4Since(Files):
    """R4: since is pa.now()'s form, at most 300 s ahead of the reader."""

    def test_p4_since_boundary(self):
        now = 1800000000
        self.assertEqual(pa_push.since_time({"since": pa.iso_time(now + 300)}, now=now), (now + 300, None))
        t, why = pa_push.since_time({"since": pa.iso_time(now + 301)}, now=now)
        self.assertIsNone(t)
        self.assertIn("in the future", why)

    def test_p4_since_far_ahead_is_off_in_both_files(self):
        ahead = pa.iso_time(int(time.time()) + 400)
        self.set_push_standing({"since": ahead})
        self.wt({"space": SPACE, "enabled": True, "standing": {"since": ahead}})
        self.assertFalse(self.push_on())
        self.assertIn("in the future", self.last)
        self.assertFalse(self.delete_on())
        self.assertIn("in the future", self.last)

    def test_p4_since_hostile_forms(self):
        for s in BAD_SINCE:
            with self.subTest(since=s):
                self.set_push_standing({"since": s})
                self.wt({"space": SPACE, "enabled": True, "standing": {"since": s}})
                self.assertIsNone(pa_push.validate(pa.read_json(self.push_path())), "a string is a valid shape")
                self.assertFalse(self.push_on())
                self.assertIn("is not a UTC time in the form YYYY-MM-DDTHH:MM:SSZ", self.last)
                self.assertFalse(self.delete_on())
                self.assertIn("is not a UTC time", self.last)


class P4Stops(Files):
    """R4: which stop lines and cards stop which permission."""

    SINCE = pa.parse_time(T0)

    def line(self, **fields):
        with open(os.path.join(self.dir, "journal.jsonl"), "a") as f:
            f.write(json.dumps(dict({"standing": "stopped", "why": "x"}, **fields)) + "\n")

    def stopped(self, area):
        return bool(pa_push.standing_stops(self.dir, self.SINCE, area))

    def reset(self):
        path = os.path.join(self.dir, "journal.jsonl")
        if os.path.exists(path):
            os.unlink(path)

    def test_p4_stop_lines(self):
        before = pa.iso_time(self.SINCE - 1)
        after = pa.iso_time(self.SINCE + 60)
        for fields, mp_stops, wt_stops in (
                ({"permission": "merge-push", "at": T0}, True, False),
                ({"permission": "merge-push", "at": after}, True, False),
                ({"permission": "merge-push", "at": before}, False, False),
                ({"permission": "worktree", "at": after}, False, True),
                ({"permission": "worktree", "at": before}, False, False),
                ({"permission": "merge-push"}, True, False),
                ({"permission": "merge-push", "at": "x"}, True, False),
                ({"rule": RULE, "at": after}, True, True),
                ({"rule": RULE, "at": before}, False, False),
                ({"permission": "everything", "at": after}, True, True),
                ({"permission": None, "at": after}, True, True),
                ({"at": after}, True, True)):
            with self.subTest(line=fields):
                self.reset()
                self.line(**fields)
                self.assertEqual((self.stopped("merge-push"), self.stopped("worktree")), (mp_stops, wt_stops))

    def test_p4_a_rule_card_stops_neither(self):
        answered = pa.iso_time(self.SINCE + 60)
        dump({"id": "d-1", "status": "answered", "answered": answered, "question": "Q?", "options": [], "answer": "Other",
              "other": True, "note": "wait", "rule": RULE}, os.path.join(self.dir, "decisions", "d-1.json"))
        self.assertFalse(self.stopped("merge-push"))
        self.assertFalse(self.stopped("worktree"))

    def test_p4_a_card_with_a_rule_that_is_not_an_id_stops_neither(self):  # t-262 R1
        answered = pa.iso_time(self.SINCE + 60)
        dump({"id": "d-1", "status": "answered", "answered": answered, "question": "Q?", "options": [], "answer": "Other",
              "other": True, "note": "wait", "rule": RULE.upper()}, os.path.join(self.dir, "decisions", "d-1.json"))
        self.assertFalse(self.stopped("merge-push"))
        self.assertFalse(self.stopped("worktree"))

    def test_p4_the_stop_names_the_resume(self):
        self.line(permission="worktree", at=T0)
        why, fresh = pa_push.standing_stops(self.dir, self.SINCE, "worktree")
        self.assertFalse(fresh)
        self.assertIn("Turn on in the panel or pa-worktree-allow standing on --space sp1", why)


class P4Spellings(Files):
    """R4: repository spellings and space ids."""

    def test_p4_repo_spellings_on(self):
        parent, name = os.path.split(self.proj)
        os.makedirs(os.path.join(parent, "a"), exist_ok=True)
        link = os.path.join(self.tmp, "link-to-proj")
        os.symlink(self.proj, link)
        with mock.patch.dict(os.environ, {"HOME": parent}):
            for repo in ("~/" + name, self.proj + "/", os.path.join(parent, ".", name),
                         os.path.join(parent, "a", "..", name), link):
                with self.subTest(repo=repo):
                    self.assertTrue(self.push_on(repo), getattr(self, "last", ""))

    def test_p4_repo_spellings_off(self):
        for repo in (self.proj.upper(), self.proj + "x", "", os.path.dirname(self.proj)):
            with self.subTest(repo=repo):
                self.assertFalse(self.push_on(repo))

    def test_p4_space_ids_off(self):
        for space in ("", "../sp1", "sp1/x", "sp1\n", "sp9", None, "-sp1"):
            with self.subTest(space=space):
                self.assertFalse(self.push_on(space=space))
                self.assertIn("is not a space of this PA home", self.last)
                self.assertFalse(self.delete_on(space=space))
                self.assertIn("is not a space of this PA home", self.last)
                self.assertFalse(pa_hooks.holders_on(space))

    def test_p4_an_entry_of_another_space_does_not_count(self):
        os.makedirs(os.path.join(pa.ROOT, "spaces", "sp2"))
        self.set_push_standing({"since": EARLY}, space="sp2")
        self.wt({"space": "sp2", "enabled": True, "standing": {"since": EARLY}, "holders": True})
        self.all_off()
        self.assertTrue(self.push_on(space="sp2"))

    def test_p4_merge_in_a_folder_whose_agent_names_another_space(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        agent = pa.read_json(os.path.join(self.dir, "agent.json"))
        agent["space"] = "sp2"
        dump(agent, os.path.join(self.dir, "agent.json"))
        code, out, err = self.smerge()
        self.assertNotEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), [], out + err)

    def test_p4_two_entries_for_one_repo_and_space(self):
        data = pa.read_json(self.push_path())
        for second in (dict(data["repos"][0]), dict(data["repos"][0], path=self.proj + "/"),
                       dict(data["repos"][0], path=os.path.join(os.path.dirname(self.proj), ".", os.path.basename(self.proj)))):
            with self.subTest(second=second["path"]):
                dump(dict(data, repos=[data["repos"][0], second]), self.push_path())
                self.assertIn("listed twice", pa_push.validate(pa.read_json(self.push_path())))
                self.assertFalse(self.push_on())
                self.assertIn("not valid", self.last)
        self.wt({"space": SPACE, "enabled": True, "standing": {"since": EARLY}}, {"space": SPACE, "enabled": True})
        self.assertFalse(self.delete_on())
        self.assertIn("listed twice", self.last)


class P4Records(Files):
    """R4: what a standing merge records, and an old record is not pushed on the permission."""

    def test_p4_merge_record_and_journal(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        rec = [m for m in self.qrepo()["merged"] if m["task"] == "t-A"][0]
        self.assertEqual(rec.get("standing"), ON)
        self.assertNotIn("textSha", rec)
        line = self.journal("merge")[-1]
        self.assertEqual(line.get("standing"), ON)
        self.assertNotIn("textSha", line)

    def test_p4_a_record_with_an_old_rule_id_is_not_pushed(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        self.assertEqual(self.smerge()[0], 0)
        path = os.path.join(self.dir, "queue.json")
        text = open(path).read()
        self.assertIn('"standing": "merge-push"', text)
        write(path, text.replace('"standing": "merge-push"', '"standing": "{}"'.format(RULE)))
        code, result = self.spush()
        self.assertEqual(code, 1, result)
        self.assertIn("not merged on the permission", result["refusal"]["message"])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)


class Tools(Files):
    """The tools run as the person runs them: a new process, with the temp homes and no agent variables."""

    def run_tool(self, script, *argv):
        env = dict(agent_env.without_agent(dict(os.environ)), **TEST_ENV)
        for k in ("HC_TERMINAL_ID", "HC_SOCKET"):
            env.pop(k, None)
        r = subprocess.run([sys.executable, script] + list(argv), env=env, cwd=self.tmp, capture_output=True,
                           text=True, timeout=120)
        return r.returncode, r.stdout, r.stderr

    def link(self, name):
        path = os.path.join(self.bin, name)
        if not os.path.exists(path):
            os.symlink(os.path.join(TOOLS, "pa_hooks.py"), path)
        return path


class P4OldArgv(Tools):
    """R4: the old --standing <rule id> forms exit 2 and change nothing."""

    def test_p4_old_argv_exit_2(self):
        self.joined("t-A", "fa.txt")
        self.passed("t-A")
        before = snapshot(self.push_path(), self.wt_path(), os.path.join(self.dir, "queue.json"))
        queue, push, wt = os.path.join(TOOLS, "pa_queue.py"), os.path.join(TOOLS, "pa_push.py"), self.link("pa-worktree")
        cases = [(queue, ["merge", "--repo", self.proj, "--standing", RULE, "--space", SPACE]),
                 (push, ["main", "run", "--standing", RULE, "--repo", self.proj, "--space", SPACE]),
                 (wt, ["remove", "--standing", WT_RULE, "--space", SPACE])]
        for value in ("", "r-x"):
            cases += [(queue, ["merge", "--repo", self.proj, "--standing=" + value, "--space", SPACE]),
                      (push, ["main", "run", "--standing=" + value, "--repo", self.proj, "--space", SPACE]),
                      (wt, ["remove", "--standing=" + value, "--space", SPACE])]
        for script, argv in cases:
            with self.subTest(tool=os.path.basename(script), argv=argv):
                code, out, err = self.run_tool(script, *argv)
                self.assertEqual(code, 2, out + err)
        self.assertEqual(snapshot(self.push_path(), self.wt_path(), os.path.join(self.dir, "queue.json")), before)
        self.assertEqual(self.standing_merged(), [])
        self.assertEqual(self.remote(), "refs/heads/main " + self.m0)


class Cmds(Files):
    """The person's commands called as functions, with a given caller and pa.now()."""

    def push_cmd(self, action, onoff=None, space=SPACE, path=None, env=None, tree=PERSON, at=T0):
        args = mp.args_of(action=action, onoff=onoff, space=space, path=path)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err), mock.patch.object(pa, "now", return_value=at):
            code = pa_push.allow_change(args, person_env() if env is None else env, mp.PERSON_SHELL if tree is PERSON else tree)
        return code, out.getvalue(), err.getvalue()

    def wt_cmd(self, action, onoff=None, space=SPACE, env=None, tree=PERSON, at=T0):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err), mock.patch.object(pa, "now", return_value=at), \
                mock.patch.object(self.push_tool, "ancestors", lambda *a, **k: None):
            code = pa_hooks.cmd_worktree_allow(wt_args(action, onoff, space), person_env() if env is None else env,
                                               mp.PERSON_SHELL if tree is PERSON else tree)
        return code, out.getvalue(), err.getvalue()

    def two_entries(self):
        other = os.path.join(self.tmp, "proj2")
        os.makedirs(other)
        data = pa.read_json(self.push_path())
        data["repos"].append(dict(data["repos"][0], path=other))
        for e in data["repos"]:
            e.pop("standing", None)
        dump(data, self.push_path())
        return other


class P5Commands(Cmds):
    """R5: the person's commands write only what they say, with a backup; refusals change nothing."""

    def test_p5_push_standing_on_off(self):
        other = self.two_entries()
        before = open(self.push_path()).read()
        for old in [n for n in os.listdir(pa.ROOT) if ".bak-" in n]:
            os.unlink(os.path.join(pa.ROOT, old))
        code, out, err = self.push_cmd("standing", "on")
        self.assertEqual(code, 0, err)
        self.assertEqual([e.get("standing") for e in pa.read_json(self.push_path())["repos"]], [{"since": T0}] * 2)
        self.assertEqual(open(self.push_path() + ".bak-pa-push-allow").read(), before)
        self.assertEqual(self.push_cmd("standing", "off", path=other)[0], 0)
        self.assertEqual([e.get("standing") for e in pa.read_json(self.push_path())["repos"]], [{"since": T0}, None])
        later = "2026-12-16T11:00:00Z"
        self.assertEqual(self.push_cmd("standing", "on", path=self.proj + "/", at=later)[0], 0)
        repos = pa.read_json(self.push_path())["repos"]
        self.assertEqual([e.get("standing") for e in repos], [{"since": later}, None])
        self.assertEqual(len(repos), 2)
        self.assertEqual(self.push_cmd("standing", "off")[0], 0)
        self.assertTrue(all("standing" not in e for e in pa.read_json(self.push_path())["repos"]))

    def test_p5_push_standing_never_adds(self):
        os.makedirs(os.path.join(pa.ROOT, "spaces", "sp2"))
        for kw in ({"space": "sp2"}, {"path": os.path.join(self.tmp, "nowhere")}):
            with self.subTest(**kw):
                before = snapshot(self.push_path())
                code, out, err = self.push_cmd("standing", "on", **kw)
                self.assertEqual(code, 2, out + err)
                self.assertIn("standing never adds one", err)
                self.assertEqual(snapshot(self.push_path()), before)

    def test_p5_worktree_standing_and_holders(self):
        os.unlink(self.wt_path())
        self.assertEqual(self.wt_cmd("holders", "on")[0], 0)
        self.assertEqual(pa.read_json(self.wt_path())["spaces"], [{"space": SPACE, "enabled": True, "holders": True}])
        before = open(self.wt_path()).read()
        self.assertEqual(self.wt_cmd("standing", "on")[0], 0)
        self.assertEqual(open(self.wt_path() + ".bak-pa-worktree-allow").read(), before)
        self.assertEqual(pa.read_json(self.wt_path())["spaces"][0]["standing"], {"since": T0})
        self.assertEqual(self.wt_cmd("holders", "off")[0], 0)
        self.assertNotIn("holders", pa.read_json(self.wt_path())["spaces"][0])
        self.assertEqual(self.wt_cmd("standing", "off")[0], 0)
        self.assertEqual(pa.read_json(self.wt_path())["spaces"], [{"space": SPACE, "enabled": True}])
        self.assertEqual(self.wt_cmd("standing", "on", space="sp2")[0], 0)
        self.assertEqual([e["space"] for e in pa.read_json(self.wt_path())["spaces"]], [SPACE, "sp2"])

    def test_p5_refused_callers(self):
        envs = [dict(person_env(), **{k: "1"}) for k in pa_push.AGENT_VARS]
        envs += [dict(person_env(), CODEX_X="1"), dict(person_env(), CLAUDE_CODE_X="1"), dict(person_env(), claude_code_y="1")]
        trees = [[{"pid": 9, "comm": "claude", "args": "claude"}] + mp.PERSON_SHELL,
                 [{"pid": 9, "comm": "/usr/local/bin/codex", "args": "codex"}] + mp.PERSON_SHELL,
                 [{"pid": 9, "comm": "node", "args": "node /opt/x/bin/claude --resume"}] + mp.PERSON_SHELL,
                 [{"pid": 1, "comm": "/sbin/launchd", "args": "launchd"}], None]
        callers = [(e, PERSON) for e in envs] + [(person_env(), t) for t in trees]
        before = snapshot(self.push_path(), self.wt_path())
        for env, tree in callers:
            for name, argv in (("push", ("standing", "on")), ("push", ("migrate",)), ("wt", ("standing", "on")),
                               ("wt", ("holders", "on")), ("wt", ("migrate",))):
                with self.subTest(env=sorted(set(env) - set(person_env())), tree=tree, command=(name,) + argv):
                    run = self.push_cmd if name == "push" else self.wt_cmd
                    code, out, err = run(*argv, env=env, tree=tree)
                    self.assertEqual(code, 1, out + err)
                    self.assertIn("is the person's command", err)
                    self.assertEqual(snapshot(self.push_path(), self.wt_path()), before)


class P5Migrate(Cmds):
    """R5: migrate turns each old binding on (since now) when its rule passes the checks it had, else off."""

    def legacy_push(self, rule_id=RULE, space=SPACE):
        self.set_push_standing({"rule": rule_id, "textSha": pa_push.text_sha(mp.RULE_TEXT)}, space=space)

    def test_p5_push_migrate_on(self):
        self.rules([mp.person_rule()])
        self.legacy_push()
        code, out, err = self.push_cmd("migrate")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.entry_of_allow()["standing"], {"since": T0})
        self.assertIn("on since {}: rule {} passed the checks it had".format(T0, RULE), out)
        before = snapshot(self.push_path())
        code, out, err = self.push_cmd("migrate", at="2026-12-16T12:00:00Z")
        self.assertEqual(code, 0, err)
        self.assertIn("nothing to migrate", out)
        self.assertEqual(snapshot(self.push_path()), before)

    def test_h15_an_other_card_does_not_keep_migrate_off_a_hold_does(self):  # t-262 R1, R2
        self.rules([mp.person_rule()])
        binding = {"rule": RULE, "textSha": pa_push.text_sha(mp.RULE_TEXT)}
        for cid, fields in (("d-1", {"kind": "queue"}), ("d-2", {"task": "t-A"}), ("d-3", {"kind": "Push"}),
                            ("d-4", {"rule": RULE.upper()})):
            dump(dict({"id": cid, "status": "answered", "answered": pa.now(), "question": "Q?", "options": [],
                       "answer": "Other", "other": True, "note": "wait"}, **fields),
                 os.path.join(self.dir, "decisions", cid + ".json"))
        self.assertIsNone(pa_push.legacy_why(SPACE, binding, ("all", "release")))
        pa_hooks.append_journal(self.dir, {"by": "person", "hold": "on"})
        self.assertEqual(pa_push.legacy_why(SPACE, binding, ("all", "release")),
                         "stopped now: a hold is on (the journal read as pa-places reads it)")

    def test_p5_push_migrate_off(self):
        stop_after = "2026-01-01T00:00:00Z"
        cases = (("off", [mp.person_rule(status="off")], None, "not active"),
                 ("edited", [mp.person_rule(text=mp.RULE_TEXT + " Also on Sundays.")], None, "its text changed"),
                 ("another's", [mp.person_rule(source="orchestrator", history=[{"at": EARLY, "by": "orchestrator",
                                                                                "change": "proposed"}])], None,
                  "it is not the person's"),
                 ("applies to builds", [mp.person_rule(appliesTo="build")], None, "it applies to build"),
                 ("stopped", [mp.person_rule()], {"standing": "stopped", "rule": RULE, "at": stop_after, "why": "a hold"},
                  "stopped at " + stop_after),
                 ("no space folder", [mp.person_rule()], "sp9", "is not a space of this PA home"))
        for name, rules, extra, words in cases:
            with self.subTest(case=name):
                self.again()
                self.rules(rules)
                if isinstance(extra, dict):
                    with open(os.path.join(self.dir, "journal.jsonl"), "a") as f:
                        f.write(json.dumps(extra) + "\n")
                self.legacy_push(space=extra if isinstance(extra, str) else SPACE)
                code, out, err = self.push_cmd("migrate")
                self.assertEqual(code, 0, err)
                self.assertNotIn("standing", self.entry_of_allow())
                self.assertIn(words, out)
                self.assertIn("turn it on with pa-push-allow standing on --space", out)
                self.assertEqual(len(out.strip().splitlines()), 2, out)  # one line per entry, then what was written

    def test_p5_worktree_migrate(self):
        self.rules([mp.person_rule(id=WT_RULE), mp.person_rule(id=HOLDER_RULE)])
        profile = os.path.join(pa.ROOT, "profiles", "test", "profile.json")
        dump(dict(pa.read_json(profile), worktree={"holderRule": HOLDER_RULE}), profile)
        self.wt({"space": SPACE, "enabled": True, "standing": {"rule": WT_RULE, "textSha": pa_push.text_sha(mp.RULE_TEXT)}})
        code, out, err = self.wt_cmd("migrate")
        self.assertEqual(code, 0, err)
        self.assertEqual(pa.read_json(self.wt_path())["spaces"],
                         [{"space": SPACE, "enabled": True, "standing": {"since": T0}, "holders": True}])
        self.assertIn("space sp1: on since {}: rule {} passed the checks it had".format(T0, WT_RULE), out)
        self.assertIn("space sp1: holders on: rule {} was active".format(HOLDER_RULE), out)
        before = snapshot(self.wt_path())
        code, out, err = self.wt_cmd("migrate")
        self.assertEqual(code, 0, err)
        self.assertIn("nothing to migrate", out)
        self.assertEqual(snapshot(self.wt_path()), before)

    def test_p5_worktree_migrate_off_and_no_holders(self):
        self.rules([mp.person_rule(id=WT_RULE, status="off")])
        self.wt({"space": SPACE, "enabled": True, "standing": {"rule": WT_RULE, "textSha": pa_push.text_sha(mp.RULE_TEXT)}})
        code, out, err = self.wt_cmd("migrate")
        self.assertEqual(code, 0, err)
        self.assertEqual(pa.read_json(self.wt_path())["spaces"], [{"space": SPACE, "enabled": True}])
        self.assertIn("turn it on with pa-worktree-allow standing on --space sp1 when you mean it", out)


class P5Views(Cmds):
    """R5: show, show --json and the panel's rows say on only when the permission is in force (the check's own words)."""

    def push_view(self):
        with quiet()[0], quiet()[1]:
            report = pa_push.allow_report(SPACE)
        return report["repos"][0]["permission"], report["permission"]

    def wt_view(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            self.assertEqual(pa_hooks.cmd_worktree_allow(wt_args("show", space=SPACE, json_=True)), 0)
        row = next(e for e in json.loads(out.getvalue())["spaces"] if e["space"] == SPACE)
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            pa_hooks.cmd_worktree_allow(wt_args("show", space=SPACE))
        return row, out.getvalue()

    def test_p5_push_view_follows_the_check(self):
        for name, make in (("entry off", lambda: self.set_push_standing({"since": EARLY}, enabled=False)),
                           ("file off", lambda: dump(dict(pa.read_json(self.push_path()), enabled=False), self.push_path()))):
            with self.subTest(case=name):
                self.again()
                make()
                self.assertFalse(self.push_on())
                entry, space = self.push_view()
                self.assertEqual((entry["state"], space["state"]), ("off", "off"), (entry, space))
                self.assertIn("turned off", entry.get("why", ""))
        self.again()
        self.assertTrue(self.push_on())
        self.assertEqual([p["state"] for p in self.push_view()], ["on", "on"])

    def test_p5_worktree_view_follows_the_check(self):
        for name, enabled, file_on in (("entry off", False, True), ("file off", True, False)):
            with self.subTest(case=name):
                self.wt({"space": SPACE, "enabled": enabled, "standing": {"since": EARLY}, "holders": True}, enabled=file_on)
                self.assertFalse(self.delete_on())
                self.assertFalse(pa_hooks.holders_on(SPACE))
                row, text = self.wt_view()
                self.assertEqual((row["permission"]["state"], row["holders"]), ("off", False), row)
                self.assertNotIn("holders: on", text)
                self.assertNotIn("no card: on since", text)
        self.wt({"space": SPACE, "enabled": True, "standing": {"since": EARLY}, "holders": True})
        row, text = self.wt_view()
        self.assertEqual((row["permission"]["state"], row["holders"]), ("on", True), row)

    def test_p5_space_shows_the_most_limiting_entry(self):
        self.two_entries()
        data = pa.read_json(self.push_path())
        data["repos"][0]["standing"] = {"since": EARLY}
        dump(data, self.push_path())
        self.assertEqual(self.push_view()[1]["state"], "off")


class P5SpaceArg(Cmds):
    """R5: --space is a space id, with at most a machine/ prefix; anything else exits 2 and changes nothing."""

    def test_p5_bad_space_exits_2(self):
        before = snapshot(self.push_path(), self.wt_path())
        for space in ("", "../sp1", "./sp1", "a/b/sp1", "sp1/", " sp1", "sp1\n", "x/../sp1", "~/sp1", "~", "-", "--",
                      "-sp1", "-x/sp1", "/sp1", ".", "..", "sp1 ", "_/sp1", "cloud/-"):
            for name, argv in (("push", ("standing", "on")), ("push", ("standing", "off")), ("wt", ("standing", "on")),
                               ("wt", ("holders", "on")), ("wt", ("standing", "off")), ("wt", ("on",))):
                with self.subTest(space=space, command=(name,) + argv):
                    run = self.push_cmd if name == "push" else self.wt_cmd
                    code, out, err = run(*argv, space=space)
                    self.assertEqual(code, 2, out + err)
                    self.assertEqual(snapshot(self.push_path(), self.wt_path()), before)

    def test_p5_machine_prefix_still_names_the_space(self):
        self.assertEqual(self.wt_cmd("holders", "off", space="cloud/" + SPACE)[0], 0)
        self.assertNotIn("holders", pa.read_json(self.wt_path())["spaces"][0])

    def test_p5_worktree_off_never_adds(self):
        os.makedirs(os.path.join(pa.ROOT, "spaces", "sp2"))
        for old in [n for n in os.listdir(pa.ROOT) if ".bak-" in n]:
            os.unlink(os.path.join(pa.ROOT, old))
        before = snapshot(self.wt_path())
        for action in ("standing", "holders"):
            with self.subTest(action=action):
                code, out, err = self.wt_cmd(action, "off", space="sp2")
                self.assertEqual(code, 0, out + err)
                self.assertIn("already off", out)
                self.assertEqual(snapshot(self.wt_path()), before)
        self.assertEqual([n for n in os.listdir(pa.ROOT) if ".bak-" in n], [])


class P5MigrateHolders(Cmds):
    """R5: migrate sets holders only on an entry that still has its old binding, and only for a holder rule that is
    the person's (the standing half's checks); a migrated file is never granted again."""

    def setUp(self):
        super().setUp()
        profile = os.path.join(pa.ROOT, "profiles", "test", "profile.json")
        dump(dict(pa.read_json(profile), worktree={"holderRule": HOLDER_RULE}), profile)

    def legacy_wt(self):
        self.wt({"space": SPACE, "enabled": True, "standing": {"rule": WT_RULE, "textSha": pa_push.text_sha(mp.RULE_TEXT)}})

    def test_p5_a_holder_rule_not_the_persons_grants_nothing(self):
        agents = mp.person_rule(id=HOLDER_RULE, source="orchestrator",
                                history=[{"at": EARLY, "by": "orchestrator", "change": "proposed"}])
        self.rules([mp.person_rule(id=WT_RULE), agents])
        self.legacy_wt()
        code, out, err = self.wt_cmd("migrate")
        self.assertEqual(code, 0, err)
        self.assertNotIn("holders", pa.read_json(self.wt_path())["spaces"][0])
        self.assertIn("holders off: rule {}: it is not the person's".format(HOLDER_RULE), out)

    def test_p5_no_old_binding_no_holders(self):
        self.rules([mp.person_rule(id=HOLDER_RULE)])
        for entries in ([], [{"space": SPACE, "enabled": True, "standing": {"since": EARLY}}]):
            with self.subTest(entries=entries):
                self.wt(*entries)
                before = snapshot(self.wt_path())
                code, out, err = self.wt_cmd("migrate")
                self.assertEqual(code, 0, err)
                self.assertIn("nothing to migrate", out)
                self.assertEqual(snapshot(self.wt_path()), before)

    def test_p5_a_persons_holder_rule_with_no_old_binding_says_so(self):
        self.rules([mp.person_rule(id=HOLDER_RULE)])
        line = "space {}: holders off: no old binding; turn them on in your terminal when you mean it".format(SPACE)
        for entries in ([], [{"space": SPACE, "enabled": True}], [{"space": SPACE, "enabled": True, "standing": {"since": EARLY}}]):
            with self.subTest(entries=entries):
                self.wt(*entries)
                before = snapshot(self.wt_path())
                code, out, err = self.wt_cmd("migrate")
                self.assertEqual(code, 0, err)
                self.assertIn(line, out)
                self.assertEqual(snapshot(self.wt_path()), before)
        os.unlink(self.wt_path())
        code, out, err = self.wt_cmd("migrate")
        self.assertEqual((code, line in out, os.path.exists(self.wt_path())), (0, True, False), err)

    def test_p5_no_line_when_holders_are_on_or_the_rule_is_not_the_persons(self):
        self.rules([mp.person_rule(id=HOLDER_RULE)])
        self.wt({"space": SPACE, "enabled": True, "holders": True})
        self.assertNotIn("no old binding", self.wt_cmd("migrate")[1])
        self.rules([mp.person_rule(id=HOLDER_RULE, source="orchestrator",
                                   history=[{"at": EARLY, "by": "orchestrator", "change": "proposed"}])])
        self.wt()
        self.assertNotIn("no old binding", self.wt_cmd("migrate")[1])

    def test_p5_holders_turned_off_stay_off(self):
        self.rules([mp.person_rule(id=WT_RULE), mp.person_rule(id=HOLDER_RULE)])
        self.legacy_wt()
        self.assertEqual(self.wt_cmd("migrate")[0], 0)
        self.assertIs(pa.read_json(self.wt_path())["spaces"][0].get("holders"), True)
        self.assertEqual(self.wt_cmd("holders", "off")[0], 0)
        before = snapshot(self.wt_path())
        code, out, err = self.wt_cmd("migrate")
        self.assertEqual(code, 0, err)
        self.assertIn("nothing to migrate", out)
        self.assertEqual(snapshot(self.wt_path()), before)


class P5Argv(Tools):
    """R5: the forms that exit 2 before anything is read or written."""

    def test_p5_exit_2(self):
        before = snapshot(self.push_path(), self.wt_path())
        push, wta = os.path.join(TOOLS, "pa_push.py"), self.link("pa-worktree-allow")
        for script, argv, words in ((push, ["allow", "standing", "on"], "--space"),
                                    (push, ["allow", "set", "--path", self.proj, "--space", SPACE, "--standing", "r-x"],
                                     "use standing on"),
                                    (push, ["allow", "set", "--path", self.proj, "--space", SPACE, "--unbind"],
                                     "use standing off"),
                                    (push, ["allow", "add", "--path", self.proj, "--space", SPACE, "--standing", "r-x"],
                                     "use standing on"),
                                    (push, ["allow", "add", "--path", self.proj, "--space", SPACE, "--standing=r-x"],
                                     "use standing on"),
                                    (wta, ["standing", "on"], "--space"),
                                    (wta, ["standing", "on", "--space", SPACE, "--path", self.proj], "--path"),
                                    (wta, ["set", "--space", SPACE, "--standing", "r-x"], "use standing on"),
                                    (wta, ["unbind", "--space", SPACE], "use standing off")):
            with self.subTest(argv=argv):
                code, out, err = self.run_tool(script, *argv)
                self.assertEqual(code, 2, out + err)
                self.assertIn(words, err)
        self.assertEqual(snapshot(self.push_path(), self.wt_path()), before)


class P6Text(unittest.TestCase):
    """R6: no core file or tool names a rule as what grants the permissions."""

    def test_p6_no_rule_grant_words(self):
        pattern = re.compile(r"standing rule|--standing <rule|r-pa-installs-2|turn the rule")
        found = []
        for top in ("runtime", "mods"):
            for folder, _dirs, files in os.walk(os.path.join(REPO, top)):
                for name in files:
                    if name.endswith((".md", ".py", ".js", ".sh")):
                        path = os.path.join(folder, name)
                        with open(path, encoding="utf-8", errors="replace") as f:
                            for n, line in enumerate(f, 1):
                                if pattern.search(line):
                                    found.append("{}:{}".format(os.path.relpath(path, REPO), n))
        with open(os.path.join(REPO, "README.md"), encoding="utf-8") as f:
            found += ["README.md:{}".format(n) for n, line in enumerate(f, 1) if pattern.search(line)]
        self.assertEqual(found, [])

    def test_p6_the_texts_say_what_the_fence_does_not_stop(self):
        limit = "an agent of the same user that leaves its rules can still turn a permission on"
        for name in ("README.md", os.path.join("runtime", "core", "orchestrator.md")):
            with open(os.path.join(REPO, name), encoding="utf-8") as f:
                text = re.sub(r"\s+", " ", f.read())
            with self.subTest(file=name):
                self.assertIn(limit, text)
                self.assertNotIn("nothing in the space's state folder (rules, settings, the ledger) is read", text)

    def test_p6_rules_json_is_read_only_by_migrate(self):
        for name in ("pa_push.py", "pa_queue.py"):
            with open(os.path.join(TOOLS, name), encoding="utf-8") as f:
                text = f.read()
            with self.subTest(tool=name):
                start = text.find("# ---- migrate:")
                outside = text if start < 0 else text[:start] + text[text.find("\ndef default_url", start):]
                self.assertNotIn("rules.json\")", outside)
                self.assertNotIn("space_rules(", outside)


if __name__ == "__main__":
    unittest.main()

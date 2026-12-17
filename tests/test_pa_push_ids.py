"""t-197 round 2: every id check in pa_push.py takes the whole string. pa.ID is ^[A-Za-z0-9_-]+$ and Python's $ also
matches before one final newline, so with .match an id like "sp1\n", "r-x\n", "t-1\n" or "d-1\n" passed. Each check
must refuse it or fail closed, never act on it (pa.ID itself is unchanged: other tools, a Recorded limit).

Run: python3 -m unittest -v tests/test_pa_push_ids.py
Functions called directly on scratch folders; HERDR_PA_HOME is a temp folder while the tools load.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "runtime", "tools")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="t197-ids-"))
_HOMES = {"HERDR_PA_HOME": os.path.join(TMP, "pa"), "CLAUDE_CONFIG_DIR": os.path.join(TMP, "claude"),
          "HERDR_APP_HOME": os.path.join(TMP, "app")}
_saved_env = {k: os.environ.get(k) for k in _HOMES}
_saved_mods = {k: sys.modules.get(k) for k in ("pa", "pa_hooks", "pa_push")}
os.environ.update(_HOMES)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(TOOLS, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pa = _load("pa")
pa_hooks = _load("pa_hooks")
pa_push = _load("pa_push")
for _k, _v in _saved_mods.items():
    if _v is None:
        sys.modules.pop(_k, None)
    else:
        sys.modules[_k] = _v
for _k, _v in _saved_env.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


NL = ("\n",)  # the one line end $ lets through; the others never matched (guards below)
GUARDS = ("\r\n", "\r", "\n\n", " ", "\x85", "\t")
TIP = "a" * 40
SHA = "b" * 64


def dump(value, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value if isinstance(value, str) else json.dumps(value))


def entry(**over):
    e = {"path": "/repo", "url": "ssh://git.example/repo", "branch": "main", "space": "sp1", "enabled": True}
    e.update(over)
    return e


class Ids(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="root-", dir=TMP)
        self.patch = mock.patch.object(pa, "ROOT", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.dir = os.path.join(self.root, "spaces", "sp1")
        os.makedirs(os.path.join(self.dir, "decisions"))

    def ends(self):
        return NL + GUARDS

    # ---- line 155 and 175: an allowlist entry's space and standing rule ----
    def test_entry_space_with_a_line_end_is_a_problem(self):
        self.assertIsNone(pa_push.entry_problem(entry()), "control")
        for end in self.ends():
            with self.subTest(end=end):
                self.assertIn("space must be a space id", pa_push.entry_problem(entry(space="sp1" + end)) or "")

    def test_entry_standing_rule_with_a_line_end_is_a_problem(self):
        self.assertIsNone(pa_push.entry_problem(entry(standing={"rule": "r-x", "textSha": SHA})), "control")
        for end in self.ends():
            with self.subTest(end=end):
                why = pa_push.entry_problem(entry(standing={"rule": "r-x" + end, "textSha": SHA}))
                self.assertIn("standing must be", why or "")

    # ---- the standing permission's since ----
    def test_a_since_with_a_line_end_is_off(self):
        since = "2026-12-15T10:00:00Z"
        self.assertEqual(pa_push.since_time({"since": since}), (pa.parse_time(since), None), "control")
        for end in self.ends():
            with self.subTest(end=end):
                self.assertIsNone(pa_push.entry_problem(entry(standing={"since": since + end})), "a string: valid shape")
                t, why = pa_push.since_time({"since": since + end})
                self.assertIsNone(t)
                self.assertIn("is not a UTC time", why)

    # ---- line 954 and 956: the queue's merged records ----
    def labels(self, merged):
        s = mock.Mock()
        s.git.return_value = (0, TIP + "\n", "")
        s.is_ancestor.return_value = True
        return pa_push.queue_labels(s, "/repo", "origin/main", TIP, merged)

    def test_a_merged_task_with_a_line_end_labels_nothing(self):
        self.assertEqual(self.labels([{"task": "t-1", "job": "w1", "tip": TIP}])[0], {TIP: ("t-1", "w1")}, "control")
        for end in self.ends():
            with self.subTest(end=end):
                self.assertEqual(self.labels([{"task": "t-1" + end, "job": "w1", "tip": TIP}]), ({}, []))

    def test_a_merged_job_with_a_line_end_is_no_job(self):
        for end in self.ends():
            with self.subTest(end=end):
                self.assertEqual(self.labels([{"task": "t-1", "job": "w1" + end, "tip": TIP}])[0], {TIP: ("t-1", None)})

    # ---- line 1054 and 1069: the push card ----
    def push_card(self, cid="d-1", **over):
        push = {"version": 1, "space": "sp1", "path": "/repo", "url": "ssh://git.example/repo", "branch": "main",
                "task": "t-1", "commit": TIP}
        push.update(over)
        dump({"id": cid, "status": "open", "push": push}, os.path.join(self.dir, "decisions", cid + ".json"))

    def test_a_card_id_with_a_line_end_is_no_card(self):
        self.push_card()
        self.assertEqual(pa_push.load_card(self.dir, "sp1", "d-1")["push"]["task"], "t-1", "control")
        for end in self.ends():
            with self.subTest(end=end):
                self.push_card("d-1" + end)  # a file of that very name exists
                with self.assertRaises(pa_push.Refused) as cm:
                    pa_push.load_card(self.dir, "sp1", "d-1" + end)
                self.assertEqual((cm.exception.check, cm.exception.message[:16]), ("C3", "no decision card"))

    def test_a_push_task_with_a_line_end_is_not_a_push_card(self):
        for end in self.ends():
            with self.subTest(end=end):
                self.push_card(task="t-1" + end)
                with self.assertRaises(pa_push.Refused) as cm:
                    pa_push.load_card(self.dir, "sp1", "d-1")
                self.assertEqual(cm.exception.check, "C3")
                self.assertIn("bad task or path", cm.exception.message)

    # ---- line 1586: a queue card ----
    def test_a_queue_card_id_with_a_line_end_is_not_a_queue_card(self):
        dump({"id": "d-q", "kind": "queue"}, os.path.join(self.dir, "decisions", "d-q.json"))
        self.assertTrue(pa_push.is_queue_card(self.dir, "d-q"), "control")
        for end in self.ends():
            with self.subTest(end=end):
                dump({"id": "d-q", "kind": "queue"}, os.path.join(self.dir, "decisions", "d-q" + end + ".json"))
                self.assertFalse(pa_push.is_queue_card(self.dir, "d-q" + end))

    # ---- the space of a standing permission ----
    def test_a_standing_space_with_a_line_end_refuses_first(self):
        dump({"version": 1, "enabled": True, "repos": [entry(standing={"since": "2026-12-15T10:00:00Z"})]},
             os.path.join(self.root, "push-allow.json"))
        self.assertEqual(pa_push.standing_on("sp1", "/repo")[1], pa.parse_time("2026-12-15T10:00:00Z"), "control")
        for end in self.ends():
            with self.subTest(end=end):
                os.makedirs(os.path.join(self.root, "spaces", "sp1" + end), exist_ok=True)  # a folder of that very name
                with self.assertRaises(pa_push.Refused) as cm:
                    pa_push.standing_on("sp1" + end, "/repo")
                self.assertEqual(cm.exception.check, "standing")
                self.assertIn("is not a space of this PA home", cm.exception.message)

    # ---- line 1350 and 2288: the space of a run ----
    def spaces(self, end):
        d = os.path.join(self.root, "spaces", "sp1" + end)
        dump({}, os.path.join(d, "agent.json"))  # a state folder of that very name exists
        return d

    def test_a_run_space_with_a_line_end_has_no_state(self):
        with mock.patch.object(pa_push, "caller_refusal", lambda *a, **k: None):
            for end in self.ends():
                with self.subTest(end=end):
                    self.spaces(end)
                    code, out = pa_push.run_push("sp1" + end, "d-1", "Push", None, None, {}, [])
                    self.assertEqual(code, 1)
                    self.assertEqual(out["refusal"]["check"], "C1", out)
                    self.assertIn("no Project Agent state for space", out["refusal"]["message"])

    def test_a_standing_run_space_with_a_line_end_has_no_state(self):
        with mock.patch.object(pa_push, "standing_caller_refusal", lambda *a, **k: None):
            for end in self.ends():
                with self.subTest(end=end):
                    self.spaces(end)
                    code, out = pa_push.run_standing("sp1" + end, "/repo", {}, [])
                    self.assertEqual(code, 1)
                    self.assertEqual(out["refusal"]["check"], "C1", out)
                    self.assertIn("no Project Agent state for space", out["refusal"]["message"])


    # ---- commit ids, the standing rule's text SHA, an allowlist URL and the rebase reflog entry ----
    def test_a_commit_id_with_a_line_end_is_not_a_commit_id(self):
        for sha in (TIP, SHA):
            self.assertTrue(pa_push.HEX.match(sha), "control")
            for end in self.ends():
                with self.subTest(sha=len(sha), end=end):
                    self.assertIsNone(pa_push.HEX.match(sha + end))
                    self.assertIsNone(pa_push.HEX.fullmatch(sha + end))

    def test_a_merged_tip_with_a_line_end_labels_nothing(self):
        for end in self.ends():
            with self.subTest(end=end):
                self.assertEqual(self.labels([{"task": "t-1", "job": "w1", "tip": TIP + end}]), ({}, []))

    def test_entry_standing_text_sha_with_a_line_end_is_a_problem(self):
        for end in self.ends():
            with self.subTest(end=end):
                why = pa_push.entry_problem(entry(standing={"rule": "r-x", "textSha": SHA + end}))
                self.assertIn("standing must be", why or "")

    def test_entry_url_with_a_line_end_is_a_problem(self):
        for end in self.ends():
            with self.subTest(end=end):
                self.assertIn("url must be", pa_push.entry_problem(entry(url="ssh://git.example/repo" + end)) or "")

    def test_a_rebase_onto_a_commit_id_with_a_line_end_is_no_base_point(self):
        subject = "rebase (finish): refs/heads/t-1 onto " + TIP
        self.assertEqual(pa_push.REBASED.match(subject).groups(), ("t-1", TIP), "control")
        for end in self.ends():
            with self.subTest(end=end):
                self.assertIsNone(pa_push.REBASED.match(subject + end))

    def test_a_fast_forward_with_a_line_end_is_no_move_onto_main(self):
        for subject in ("merge main: Fast-forward", "pull --rebase origin main: Fast-forward"):
            self.assertTrue(pa_push.MOVED_ONTO.match(subject), "control")
            for end in self.ends():
                with self.subTest(subject=subject, end=end):
                    self.assertIsNone(pa_push.MOVED_ONTO.match(subject + end))
        # The other alternatives are prefixes: text after them, a line end included, still matches.
        for subject in ("branch: Created from main", "reset: moving to main", "branch: Reset to main"):
            with self.subTest(subject=subject):
                self.assertTrue(pa_push.MOVED_ONTO.match(subject + "\n"))


if __name__ == "__main__":
    unittest.main()

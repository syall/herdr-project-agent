"""t-203: the merge queue applies r-flake-not-must-fix from tool records (evidence/t-203/spec.md R2-R8, hostile cases
H1-H18, V2-V5).

Run: python3 -m unittest -v tests/test_pa_queue_flakes.py
Every case runs in scratch repositories under a mkdtemp folder and a fake space (tests/queue_fixtures.py; the
Standing fixture of tests/test_pa_merge_push.py, imported, not changed). suites.jsonl, flakes.txt, rules.json and
test-runs.jsonl are the temp home's own. No real space, push or run.
"""
import datetime
import json
import os
import shlex
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from queue_fixtures import *  # noqa: F401,F403
from queue_fixtures import setUpModule, tearDownModule  # noqa: F401
from test_pa_merge_push import Standing, person_rule, RULE  # noqa: E402

FLAKE = "r-flake-not-must-fix"
MOD = "test_pa_swap"
L1 = "test_pa_swap.L1_TakeBackNeverFromALiveGroup.test_ended_group_is_taken_back"
LINE = "test_pa_swap L1_TakeBackNeverFromALiveGroup.test_ended_group_is_taken_back"
PART = "unit tests: test_pa_swap"


def flake_rule(status="active"):
    return {"id": FLAKE, "title": "A known flake is a Recorded limit, not a Must fix", "text": "x", "appliesTo": "verifier",
            "status": status, "order": 115, "source": "orchestrator", "history": []}


def at(base, seconds):
    """base (pa.now's form, UTC) moved by seconds, in the same form."""
    return datetime.datetime.fromtimestamp(pa.parse_time(base) + seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def argv(test_id=L1):
    return "python3 -m unittest tests." + test_id


class FBase(Standing):
    """Standing (the person's merge rule bound), plus r-flake-not-must-fix active and flakes.txt with L1's line."""

    def setUp(self):
        super().setUp()
        self.rules([person_rule(), flake_rule()])
        self.flakes(LINE)
        self.reset_runs()

    def flakes(self, *lines):
        write(os.path.join(self.dir, "flakes.txt"), "# Known flaky tests\n" + "".join(l + "\n" for l in lines))

    def reset_runs(self):
        path = os.path.join(pa.ROOT, "test-runs.jsonl")
        if os.path.exists(path):
            os.remove(path)

    def tree(self, tid):
        return sh(self.trees[tid], "git", "rev-parse", "HEAD^{tree}")

    def failing(self, tid, parts=None, code=1, end=None, extra=None, command="full"):
        """A suites.jsonl line of a run that failed in PART only, naming L1 (R1's record); its end. extra: more keys
        (round 2, R10: places, machine, module)."""
        found = pa_suite_module.pins(types.SimpleNamespace(**vars(pa_hooks)), self.trees[tid])
        end = end or pa.now()
        if parts is None:
            parts = [{"name": "python 3.7 parse", "ok": True, "seconds": 1},
                     {"name": "unit tests: test_a", "ok": True, "seconds": 3},
                     {"name": PART, "ok": False, "seconds": 122, "failed": [L1], "counts": {"failures": 0, "errors": 1}}]
        pa_hooks.suite_record(self.dir, {"task": tid, "root": self.trees[tid]}, command, code, 600.0, found,
                              dict({"run": "95b59b4d825e", "start": at(end, -600), "end": end, "parts": parts}, **(extra or {})))
        return end

    def rerun(self, tree, after, exit_code=0, words=None, seconds=1.0, run=None, **over):
        """One test-runs.jsonl line as pa-run writes it: `at` is its finish, `seconds` its whole time."""
        row = {"at": at(after, (seconds or 0) + 1), "run": run or os.urandom(6).hex(), "task": "t-A", "worker": "w", "kind": "single",
               "argv": words if words is not None else argv(), "commit": "c" * 40, "tree": tree, "place": "local",
               "exit": exit_code, "seconds": seconds, "output": "x"}
        row.update(over)
        with open(os.path.join(pa.ROOT, "test-runs.jsonl"), "a") as f:
            f.write(json.dumps(row) + "\n")
        return row["run"]

    def three(self, tree, end, **kw):
        return [self.rerun(tree, at(end, 10 * i), **kw) for i in range(3)]

    def show(self):
        code, out, err = self.queue("show", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        return out

    def ctx(self):
        return pa_queue.Ctx(self.dir, self.proj)

    def run_of(self, tid):
        tree = self.tree(tid)
        return [r for r in pa_hooks.suite_runs(self.dir) if r.get("tree") == tree][-1]

    def fp(self, tid, diffs=None):
        ctx = self.ctx()
        try:
            e = self.entry(tid)
            return pa_queue.flake_pass(ctx, self.run_of(tid), diffs or [(e["checked"]["base"], self.tip(tid))])
        finally:
            ctx.close()


# ---- V2: the predicate and the hostile rows (R2-R5, R7) ------------------------------------------------------------

class V2Predicate(FBase):
    def setUp(self):
        super().setUp()
        self.a = self.joined("t-A", "fa.txt")
        self.t = self.tree("t-A")
        self.end = self.failing("t-A")

    def test_v2a_three_reruns_after_the_run_at_its_tree_is_a_flake_pass(self):
        runs = self.three(self.t, self.end)
        f = self.fp("t-A")
        self.assertTrue(f["ok"], f)
        self.assertEqual(f["tests"], [{"id": L1, "line": LINE, "reruns": runs}])
        self.assertIn("flaky: {} re-run 3/3: {}; flakes.txt line '{}'".format(L1, ", ".join(runs), LINE), f["why"])

    def refused(self, words, wait=False):
        f = self.fp("t-A")
        self.assertFalse(f["ok"], f)
        self.assertEqual(bool(f["wait"]), wait, f)
        self.assertIn(words, f["why"])
        return f

    def test_v2b_reruns_that_do_not_count(self):  # H2, H3, H6, H17, H18
        base_tree = sh(self.proj, "git", "rev-parse", self.m0 + "^{tree}")
        cases = [
            ("base tree (78223baaf552)", dict(tree=base_tree)),  # mutation M1
            ("another tree", dict(tree="1" * 40)),
            ("no tree", dict(tree=None)),
            ("short tree", dict(tree=self.t[:12])),
            ("no seconds", dict(seconds=None)),
            ("-k", dict(words=argv() + " -k x")),
            ("-v", dict(words="python3 -m unittest -v tests." + L1)),
            ("two ids", dict(words=argv() + " tests." + L1)),
            ("the module", dict(words="python3 -m unittest tests." + MOD)),
            ("the class", dict(words="python3 -m unittest tests." + L1.rsplit(".", 1)[0])),
            ("-munittest", dict(words="python3 -munittest tests." + L1)),
            ("/usr/bin/python3", dict(words="/usr/bin/python3 -m unittest tests." + L1)),
            ("python3.12", dict(words="python3.12 -m unittest tests." + L1)),
            ("sh -c", dict(words=shlex.join(["sh", "-c", argv() + "; true"]) if hasattr(shlex, "join") else "sh -c x")),
            ("a path", dict(words="python3 -m unittest tests/test_pa_swap.py")),
            ("no tests. prefix", dict(words="python3 -m unittest " + L1)),
            ("cut at 200", dict(words=argv()[:60])),
            ("an argv that is not text", dict(words=["python3", "-m", "unittest", "tests." + L1])),
            ("unbalanced quote", dict(words=argv() + " '")),
        ]
        for name, kw in cases:
            with self.subTest(name):
                self.reset_runs()
                self.three(kw.pop("tree", self.t), self.end, **kw)
                self.refused("re-run 0 of 3", wait=True)
        with self.subTest("before the run ended"):  # mutation M2
            self.reset_runs()
            for i in range(3):
                self.rerun(self.t, at(self.end, -100 - 10 * i))
            self.refused("re-run 0 of 3", wait=True)
        with self.subTest("began during the run, ended after"):
            self.reset_runs()
            for i in range(3):
                self.rerun(self.t, at(self.end, -5), seconds=20.0)
            self.refused("re-run 0 of 3", wait=True)
        with self.subTest("a broken line and no file"):
            self.reset_runs()
            self.refused("re-run 0 of 3", wait=True)
            with open(os.path.join(pa.ROOT, "test-runs.jsonl"), "a") as f:
                f.write("{not json\n")
            self.three(self.t, self.end)
            self.assertTrue(self.fp("t-A")["ok"])

    def test_v2c_counts(self):  # H4, H5
        with self.subTest("2 of 3: a wait"):
            self.rerun(self.t, self.end)
            self.rerun(self.t, at(self.end, 10))
            self.refused("{} re-run 2 of 3 at its tree after the run".format(L1), wait=True)
        for code in (1, 125, None):
            with self.subTest("3 passing and 1 exit {}".format(code)):
                self.reset_runs()
                self.three(self.t, self.end)
                bad = self.rerun(self.t, at(self.end, 40), exit_code=code)
                self.refused("{} re-run failed at its tree ({})".format(L1, bad))

    def parts_case(self, name, parts=None, code=1, words=None):
        with self.subTest(name):
            self.failing("t-A", parts=parts, code=code)
            self.three(self.t, self.end)
            self.refused(words)

    def test_v2d_failures_not_named_or_not_listed(self):  # H9, H10, H12, H13
        p = lambda **kw: dict({"name": PART, "ok": False, "seconds": 9, "failed": [L1], "counts": {"failures": 1, "errors": 0}}, **kw)
        ok = {"name": "unit tests: test_a", "ok": True, "seconds": 1}
        other = "test_pa_swap.L1_TakeBackNeverFromALiveGroup.test_live_group_is_never_taken"
        self.parts_case("a real failure beside the flake", [ok, p(failed=[L1, other], counts={"failures": 2, "errors": 0})],
                        words="not in flakes.txt: " + other)
        self.parts_case("truncated: 2 counted, 1 named", [ok, p(counts={"failures": 2, "errors": 0})],  # mutation M3
                        words="names 1 test but counts 2")
        self.parts_case("unnamed", [ok, p(failed=None)], words=PART + " failed without naming a test")
        self.parts_case("old line", [ok, {"name": PART, "ok": False, "seconds": 9}], words=PART + " failed without naming a test")
        self.parts_case("empty list", [ok, p(failed=[], counts={"failures": 0, "errors": 0})],
                        words=PART + " failed without naming a test")
        self.parts_case("no counts", [ok, p(counts=None)], words=PART + " failed without naming a test")
        self.parts_case("unexpected success", [ok, p(counts={"failures": 1, "errors": 0, "unexpected": 1})],
                        words="unexpected success")
        self.parts_case("hung", [ok, p(hung=True)], words=PART + " hung")
        self.parts_case("setUpClass", [ok, p(failed=["test_pa_swap.L1_TakeBackNeverFromALiveGroup.setUpClass"])],
                        words="is not a test")
        self.parts_case("_FailedTest", [ok, p(failed=["unittest.loader._FailedTest.test_pa_swap"])], words="is not a test")
        self.parts_case("two words", [ok, p(failed=["test_pa_swap.test_x"])], words="is not a test")
        self.parts_case("another module's test of the same name",
                        [ok, p(failed=["test_run_all.L1_TakeBackNeverFromALiveGroup.test_ended_group_is_taken_back"])],
                        words="is not a test")
        self.parts_case("a keeper part", [ok, p(name="keeper harness")], words="keeper harness is not a unit test part")
        self.parts_case("an integration part", [ok, p(name="pa-session integration 1/3 (private hc core)")],
                        words="is not a unit test part")
        self.parts_case("no parts", [], words="no parts")
        for code in (124, 125, 143, 2):
            self.parts_case("exit {}".format(code), code=code, words="exit {} is not the run-all failure exit 1".format(code))
        with self.subTest("a shard part"):
            self.failing("t-A", parts=[ok, p(name=PART + " 2/3")])
            self.assertTrue(self.fp("t-A")["ok"])

    def test_v2e_flakes_txt_read_now(self):  # H7, H8, H11, H12
        self.three(self.t, self.end)
        cases = [("removed", []), ("a bare module", [MOD]), ("a wide name", [MOD + " test"]), ("an empty name", [MOD + " ,"]),
                 ("a name with a space", [MOD + " L1_TakeBackNeverFromALiveGroup test_ended_group_is_taken_back"]),
                 ("a regex", [MOD + " .*"]), ("another module", ["test_run_all test_ended_group_is_taken_back"]),
                 ("commented", ["# " + LINE]), ("a prefix only", [MOD + " test_ended_group"])]
        for name, lines in cases:
            with self.subTest(name):
                self.flakes(*lines)
                self.refused("not in flakes.txt: " + L1)
        for name, line in (("the method", MOD + " test_ended_group_is_taken_back"),
                           ("in a list", MOD + " test_x, test_ended_group_is_taken_back"), ("the class and method", LINE)):
            with self.subTest(name):
                self.flakes("test_pa_guard T025 test_time_bound", line)
                f = self.fp("t-A")
                self.assertTrue(f["ok"], f)
                self.assertEqual(f["tests"][0]["line"], line)
        with self.subTest("no flakes.txt"):
            os.remove(os.path.join(self.dir, "flakes.txt"))
            self.refused("not in flakes.txt: " + L1)

    def test_v2f_a_flake_pass_needs_no_rule(self):  # the flake rule is core text: no rules.json entry is read
        for name, rules in (("off", [person_rule(), flake_rule("off")]), ("Active", [person_rule(), flake_rule("Active")]),
                            ("missing", [person_rule()])):
            with self.subTest(name):
                self.rules(rules)
                self.reset_runs()
                self.three(self.t, self.end)
                f = self.fp("t-A")
                self.assertTrue(f["ok"], f)
                self.assertNotIn("is off", f["why"])


# ---- V2, V3, V4 through the queue's commands (R2, R6, R7, R8) --------------------------------------------------------

class V2Queue(FBase):
    def test_v2g_show_refresh_and_merge_standing_take_the_flake_pass(self):
        self.joined("t-A", "fa.txt")
        end = self.failing("t-A")
        runs = self.three(self.tree("t-A"), end)
        out = self.show()
        self.assertIn("now passed (passed (flaky: {} re-run 3/3: {}".format(L1, ", ".join(runs)), out)
        self.assertIn("suite passed (flaky)", out)
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.entry("t-A")["state"], "passed")
        self.assertEqual(self.entry("t-A")["suite"]["flake"]["tests"][0]["reruns"], runs)
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertEqual(self.stops(), [])
        m = self.qrepo()["merged"][-1]
        self.assertEqual(m["suite"]["flake"], {"tests": [{"id": L1, "line": LINE, "reruns": runs}]})
        self.assertEqual(self.journal("merge")[-1]["flake"], m["suite"]["flake"])

    def test_v2h_the_queue_card_names_it(self):
        self.joined("t-A", "fa.txt")
        end = self.failing("t-A")
        self.three(self.tree("t-A"), end)
        code, out, err = self.queue("card", "--repo", self.proj, "--limits", "Recorded limits: t-A none")
        self.assertEqual(code, 0, out + err)
        card = pa.read_json(os.path.join(self.dir, "decisions", self.cid("d-queue-1") + ".json"))
        self.assertIn("flaky: " + L1, card["context"])

    def test_v2i_a_real_failure_still_fails_and_stops(self):
        self.joined("t-A", "fa.txt")
        end = self.failing("t-A", parts=[{"name": PART, "ok": False, "seconds": 9, "failed": [L1, MOD + ".C.test_real"],
                                          "counts": {"failures": 2, "errors": 0}}])
        self.three(self.tree("t-A"), end)
        out = self.show()
        self.assertIn("the full suite exited 1 on its tree", out)
        self.assertIn("no flake pass: not in flakes.txt: " + MOD + ".C.test_real", out)
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(len(self.stops()), 1, out + err)
        self.assertIn("not passed: the full suite exited 1 on its tree", self.stops()[0]["why"])
        self.assertEqual(self.merged(), [])


class V3Diff(FBase):
    def test_v3_the_flake_in_the_diff_is_refused_and_stops(self):  # H1
        self.joined("t-A", "tests/test_pa_swap.py")
        end = self.failing("t-A")
        self.three(self.tree("t-A"), end)
        f = self.fp("t-A")
        self.assertFalse(f["ok"] or f["wait"], f)
        self.assertIn("flaky only in test_pa_swap, but it is in the diff", f["why"])
        self.assertIn("in the diff", self.show())
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(len(self.stops()), 1, out + err)
        self.assertEqual(self.merged(), [])

    def test_v3b_a_diff_that_cannot_be_read_refuses(self):
        self.joined("t-A", "fa.txt")
        end = self.failing("t-A")
        self.three(self.tree("t-A"), end)
        f = self.fp("t-A", diffs=[("0" * 40, self.tip("t-A"))])
        self.assertFalse(f["ok"] or f["wait"], f)
        self.assertIn("the diff cannot be read", f["why"])


class V4Wait(FBase):
    def test_v4_two_of_three_waits_and_never_voids_or_stops(self):  # H4, R8
        self.joined("t-A", "fa.txt")
        end = self.failing("t-A")
        t = self.tree("t-A")
        self.rerun(t, end)
        self.rerun(t, at(end, 10))
        out = self.show()
        self.assertIn("now checking (waiting for its flake re-runs: {} re-run 2 of 3".format(L1), out)
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.entry("t-A")["state"], "checking")
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertIn("waits at t-A: not passed yet", out)
        self.assertEqual((self.stops(), self.merged()), ([], []))
        self.assertIsNone(self.entry("t-A").get("approval"))
        self.rerun(t, at(end, 20))
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.assertEqual(self.stops(), [])

    def test_v4b_a_card_approval_waits_and_is_not_void(self):
        self.joined("t-A", "fa.txt")
        end = self.failing("t-A")
        t = self.tree("t-A")
        self.rerun(t, end)
        self.rules([flake_rule()])  # the merge rule off: a card merges
        code, out, err = self.queue("card", "--repo", self.proj, "--limits", "Recorded limits: t-A none")
        self.assertEqual(code, 0, out + err)
        self.answer("d-queue-1", "Merge all in order")
        code, out, err = self.merge()
        self.assertIn("stopped at t-A: not passed yet", out + err)
        self.assertNotIn("void", out + err)
        self.assertFalse(self.entry("t-A")["approval"].get("void"))
        self.rerun(t, at(end, 10))
        self.rerun(t, at(end, 20))
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A"], out + err)
        self.assertEqual(self.qrepo()["merged"][-1]["suite"]["flake"]["tests"][0]["id"], L1)


# ---- R2 through earlier_pass: a carried flake pass (H15) -------------------------------------------------------------

class V2Carry(FBase):
    def test_v2j_earlier_pass_takes_a_flake_pass_and_checks_its_diff(self):
        self.joined("t-A", "fa.txt")
        e = self.entry("t-A")
        c = e["checked"]
        end = self.failing("t-A")
        runs = self.three(self.tree("t-A"), end)
        new_tip = self.on_main("b.txt", "moved\n")  # any later tip: earlier_pass reads the checked commit's tree
        ctx = self.ctx()
        try:
            found = pa_queue.earlier_pass(ctx, e, new_tip, pa_hooks.suite_runs(self.dir))
            self.assertIsNotNone(found)
            run, sha, base = found
            self.assertEqual((sha, base), (c["commit"], c["base"]))
            self.assertEqual(run["flake"]["tests"][0]["reruns"], runs)
            self.flakes()
            self.assertIsNone(pa_queue.earlier_pass(ctx, e, new_tip, pa_hooks.suite_runs(self.dir)))
        finally:
            ctx.close()

    def test_v2k_earlier_pass_refuses_the_flake_in_the_earlier_diff(self):
        self.joined("t-A", "tests/test_pa_swap.py")
        e = self.entry("t-A")
        end = self.failing("t-A")
        self.three(self.tree("t-A"), end)
        new_tip = self.on_main("b.txt", "moved\n")
        ctx = self.ctx()
        try:
            self.assertIsNone(pa_queue.earlier_pass(ctx, e, new_tip, pa_hooks.suite_runs(self.dir)))
        finally:
            ctx.close()


# ---- V5: t-202's records ----------------------------------------------------------------------------------------------

class V5T202(FBase):
    def test_v5_t202s_run_and_reruns_read_as_a_flake_pass_the_base_rerun_is_not_counted(self):
        """The shapes and run ids of FINDINGS Q1 (run 95b59b4d825e; re-runs e605cd1595e1, a682d0008132, b14228f00cf7 at
        its tree; 78223baaf552 at the base tree), on this fixture's trees: the real files were not read (D7)."""
        self.joined("t-A", "fa.txt")
        end = self.failing("t-A")
        t = self.tree("t-A")
        base_tree = sh(self.proj, "git", "rev-parse", self.m0 + "^{tree}")
        self.rerun(base_tree, at(end, -3000), run="78223baaf552", commit=self.m0)
        self.rerun(base_tree, at(end, 5), run="78223baaf552", commit=self.m0)
        for i, run in enumerate(("e605cd1595e1", "a682d0008132", "b14228f00cf7")):
            self.rerun(t, at(end, 60 * (i + 1)), run=run, seconds=0.6, place="local")
        f = self.fp("t-A")
        self.assertTrue(f["ok"], f)
        self.assertEqual(f["tests"], [{"id": L1, "line": LINE, "reruns": ["e605cd1595e1", "a682d0008132", "b14228f00cf7"]}])


# ---- R10 (round 2, REVIEW M1, RL1): a run that did not run or finish the whole suite is never the tip's -----------

CLOUD = "cloud-desk"


def cloud_flake(place=CLOUD):
    return {"name": PART, "ok": False, "seconds": 122, "failed": [L1], "counts": {"failures": 0, "errors": 1}, "place": place}


def places(cloud, local):
    out = [{"place": CLOUD, "os": "Linux", "exit": cloud, "seconds": 600}]
    return out + ([{"place": "local", "os": "Darwin", "exit": local, "seconds": 30}] if local != "none" else [])


class V6Places(FBase):
    """M1: flake_pass reads run.places: every place exited 0 or 1, and each that exited 1 names a non-ok part of its own."""

    def setUp(self):
        super().setUp()
        self.joined("t-A", "fa.txt")
        self.t = self.tree("t-A")

    def remote(self, cloud, local, parts=None, **more):
        end = self.failing("t-A", parts=[cloud_flake()] if parts is None else parts,
                           extra=dict({"machine": CLOUD, "os": "Linux", "places": places(cloud, local)}, **more))
        self.three(self.t, end)
        return self.fp("t-A")

    def refused(self, f, words):
        self.assertFalse(f["ok"] or f["wait"], f)
        self.assertIn(words, f["why"])

    def test_v6a_a_place_that_stopped_or_exited_2_without_parts_refuses(self):  # the reviewer's probe, both rows
        for code in (143, 2, 130, 129, 124, 125):
            with self.subTest(local=code):
                self.refused(self.remote(1, code), "local exited {}".format(code))

    def test_v6b_a_place_with_no_exit_refuses(self):
        for code in (None, True, "1"):
            with self.subTest(local=code):
                self.refused(self.remote(1, code), "local exited {!r}".format(code))

    def test_v6c_a_place_that_exited_1_naming_no_failed_part_of_its_own_refuses(self):
        # the cloud copy came back partial (no cloud parts): its exit 1 is not explained by the local flake
        local_flake = cloud_flake("local")
        f = self.remote(1, 1, parts=[local_flake], partial=True)
        self.refused(f, CLOUD + " exited 1 without naming a failed part")
        # an ok part of that place does not explain it either
        f = self.remote(1, 0, parts=[{"name": "unit tests: test_a", "ok": True, "seconds": 3, "place": CLOUD}])
        self.refused(f, CLOUD + " exited 1 without naming a failed part")

    def test_v6d_a_part_of_no_listed_place_refuses(self):
        self.refused(self.remote(1, 0, parts=[cloud_flake("elsewhere")]), "elsewhere is not a place of the run")

    def test_v6e_a_remote_run_with_no_places_refuses(self):
        end = self.failing("t-A", parts=[cloud_flake()], extra={"machine": CLOUD, "os": "Linux"})
        self.three(self.t, end)
        self.refused(self.fp("t-A"), "names a machine but no places")
        end = self.failing("t-A", parts=[cloud_flake()], extra={"machine": CLOUD, "places": ["x"]})
        self.three(self.t, end)
        self.refused(self.fp("t-A"), "its places cannot be read")

    def test_v6f_the_flake_in_one_place_and_the_rest_ok_is_still_a_flake_pass(self):
        self.assertTrue(self.remote(1, 0)["ok"])
        self.assertTrue(self.remote(1, "none")["ok"])  # a step run: one place
        both = [cloud_flake(), cloud_flake("local")]
        self.assertTrue(self.remote(1, 1, parts=both)["ok"])

    def test_v6g_through_the_queue_the_stopped_place_fails_and_stops(self):
        self.remote(1, 143)
        out = self.show()
        self.assertIn("no flake pass: local exited 143", out)
        code, out, err = self.smerge()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.merged(), [])


MODULE_CMD = "sh tests/run-all.sh --module " + MOD


class V6Module(FBase):
    """RL1: a pa-full-suite --module run is never the tip's full suite, pass or flake pass."""

    def setUp(self):
        super().setUp()
        self.joined("t-A", "fa.txt")
        self.t = self.tree("t-A")

    def module_run(self, code=1, parts=None):
        end = self.failing("t-A", code=code, parts=parts, extra={"module": MOD}, command=MODULE_CMD)
        self.three(self.t, end)
        return end

    def test_v6h_suite_runs_carries_module(self):
        self.module_run()
        self.assertEqual(self.run_of("t-A")["module"], MOD)
        self.failing("t-A")
        self.assertIsNone(self.run_of("t-A")["module"])

    def test_v6i_flake_pass_refuses_a_module_run(self):
        self.module_run()
        f = self.fp("t-A")
        self.assertFalse(f["ok"] or f["wait"], f)
        self.assertIn("a --module run is not the full suite", f["why"])

    def test_v6j_a_module_flake_run_is_no_suite_for_the_queue(self):
        self.module_run()
        out = self.show()
        self.assertIn("waiting for its suite", out)
        self.assertNotIn("flaky", out)
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.stops(), self.merged()), ([], []))

    def test_v6k_a_passing_module_run_after_a_failed_full_run_does_not_pass_it(self):
        self.failing("t-A", parts=[{"name": PART, "ok": False, "seconds": 9, "failed": [MOD + ".C.test_real"],
                                    "counts": {"failures": 1, "errors": 0}}])
        self.module_run(code=0, parts=[{"name": PART, "ok": True, "seconds": 9}])
        self.assertIn("the full suite exited 1 on its tree", self.show())
        code, out, err = self.smerge()
        self.assertEqual(self.merged(), [])

    def test_v6l_earlier_pass_skips_module_runs(self):
        e = self.entry("t-A")
        self.module_run(code=0, parts=[{"name": PART, "ok": True, "seconds": 9}])
        new_tip = self.on_main("b.txt", "moved\n")
        ctx = self.ctx()
        try:
            self.assertIsNone(pa_queue.earlier_pass(ctx, e, new_tip, pa_hooks.suite_runs(self.dir)))
            self.module_run()
            self.assertIsNone(pa_queue.earlier_pass(ctx, e, new_tip, pa_hooks.suite_runs(self.dir)))
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()

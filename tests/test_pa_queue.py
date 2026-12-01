"""Unit tests for pa-queue (t-052 J2): the merge queue's plan, add, show, out, restack, verify and refresh, and the
gate's content check with the queue (onto from queue.json; change lines only moved, with a short review).

Run: python3 -m unittest -v tests/test_pa_queue.py (all of it; tests/run-all.sh runs it in shards, tests/unit_shards.py)
Every case runs in scratch repositories under a mkdtemp folder and a fake space (tests/queue_fixtures.py).
"""
import fcntl
import importlib.util
import json
import os
import subprocess
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from queue_fixtures import *  # noqa: F401,F403
from queue_fixtures import setUpModule, tearDownModule  # noqa: F401
from unit_shards import load_tests  # noqa: F401 (tests/run-all.sh runs this module in shards, t-078)


def review_text(tip, reviewer, start=None, end=None, verdict="pass", checked=True):
    start = start or pa.now()
    end = end or pa.now()
    lines = ["# short review", ""]
    if start != "-":
        lines.append("Start: " + start)
    lines.append("End: " + end)
    if reviewer:
        lines.append("Reviewer: " + reviewer)
    lines += ["", "- a.txt: yes, the change still means what was reviewed.", ""]
    if checked:
        lines.append("Checked: " + tip)
    if verdict:
        lines.append("Verdict: " + verdict)
    return "\n".join(lines) + "\n"


class Q1Plan(QBase):
    def test_q1_shared_file_starts_from_the_branch(self):
        self.task("t-A", [("README", "a readme\n")])
        code, out, err = self.queue("plan", "t-A", "--repo", self.proj, "--files", "README")
        self.assertEqual(code, 0, out + err)
        self.assertIn("start from main", out)
        code, out, err = self.queue("plan", "t-B", "--repo", self.proj, "--files", "README", "x.txt")
        self.assertEqual(code, 0, out + err)
        self.assertIn("start from t-A-x", out)
        code, out, err = self.queue("plan", "t-C", "--repo", self.proj, "--files", "b.txt")
        self.assertIn("start from main", out)
        planned = {p["task"]: p for p in self.qrepo()["planned"]}
        self.assertEqual(planned["t-B"]["dependsOn"], {"task": "t-A", "job": None})
        self.assertIsNone(planned["t-C"]["dependsOn"])
        self.assertEqual(len(self.journal("plan")), 3)


class Q2Q3Add(QBase):
    def test_q2_empty_queue_joins_on_main(self):
        self.task("t-A", [("a.txt", (10, "ten"))])
        tip = self.tip("t-A")
        self.add("t-A")
        e = self.entry("t-A")
        self.assertEqual((e["state"], e["onto"], e["tip"], e["rebases"]), ("checking", "main", tip, []))
        self.assertEqual(e["base"], self.ref("main"))
        self.assertEqual(e["checked"]["commit"], tip)
        self.assertEqual(len(self.journal("add")), 1)

    def test_q3_second_task_is_stacked_clean(self):
        self.task("t-A", [("a.txt", (10, "ten"))])
        self.add("t-A")
        self.task("t-B", [("b.txt", "bee\n")])
        old = self.tip("t-B")
        code, out, err = self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual(e["onto"], "t-A-x")
        self.assertEqual(e["state"], "checking")
        self.assertEqual(e["rebases"][0]["result"], "clean")
        self.assertEqual(e["rebases"][0]["from"], old)
        self.assertNotEqual(self.tip("t-B"), old)
        self.assertEqual(self.base_of("t-B", "t-A-x"), self.ref("t-A-x"))
        self.assertEqual(e["base"], self.ref("t-A-x"))
        self.assertEqual(e["checked"]["commit"], old)
        self.assertEqual(len(self.journal("rebase")), 1)
        code, out, _ = self.gate("t-B")  # the gate takes onto from the queue (C14)
        self.assertEqual(code, 0, out)
        self.assertIn("same content as the checked", out)


class Q4Refusals(QBase):
    def setUp(self):
        super().setUp()
        self.task("t-A", [("a.txt", (10, "ten"))])

    def refused(self, tid, word):
        before, refs = snapshot(self.qfile()), self.refs()
        code, out, err = self.queue("add", tid, "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn(word, err)
        self.assertEqual(snapshot(self.qfile()), before)
        self.assertEqual(self.refs(), refs)

    def test_q4a_gate_fails(self):
        os.remove(os.path.join(self.evidence("t-A"), "REVIEW.md"))
        self.refused("t-A", "gate")

    def test_q4b_pin_not_tip(self):
        g = os.path.join(self.evidence("t-A"), "GATE.json")
        data = pa.read_json(g)
        data["commits"][0]["commit"] = "0" * 40
        dump(data, g)
        self.refused("t-A", "pin")

    def test_q4c_dirty(self):
        write(os.path.join(self.trees["t-A"], "b.txt"), "dirty\n")
        self.refused("t-A", "uncommitted")

    def test_q4d_no_checked_line(self):
        write(os.path.join(self.evidence("t-A"), "VERIFY.md"), "text\nVerdict: pass\n")
        self.refused("t-A", "Checked")

    def test_q4d2_no_checked_line_in_flight(self):
        os.remove(os.path.join(self.dir, "content", "since.json"))
        write(os.path.join(self.evidence("t-A"), "VERIFY.md"), "text\nVerdict: pass\n")
        self.assertEqual(self.gate("t-A")[0], 0)
        self.refused("t-A", "no Checked: line")

    def test_q4e_merge_commit(self):
        wt = self.trees["t-A"]
        sh(wt, "git", "checkout", "-q", "-b", "side", "main")
        write(os.path.join(wt, "s.txt"), "s\n")
        sh(wt, "git", "add", "s.txt")
        sh(wt, "git", "commit", "-q", "-m", "side")
        sh(wt, "git", "checkout", "-q", "t-A-x")
        sh(wt, "git", "merge", "-q", "--no-ff", "-m", "merge", "side")
        self.checked("t-A")
        self.gate("t-A")
        self.refused("t-A", "merge commit")

    def test_q4f_depends_on_not_ahead(self):
        self.queue("plan", "t-A", "--repo", self.proj, "--files", "a.txt")
        self.queue("plan", "t-B", "--repo", self.proj, "--files", "a.txt")
        self.task("t-B", [("b.txt", "bee\n")])
        self.refused("t-B", "t-A")

    def test_q4g_already_queued(self):
        self.add("t-A")
        self.refused("t-A", "already")

    def test_q4h_open_worker_when_a_rebase_is_needed(self):
        self.add("t-A")
        self.task("t-B", [("b.txt", "bee\n")])
        self.add_worker("t-B", "t-Bx", "build", finished=False)
        self.refused("t-B", "open worker")

    def test_q4i_risky_setting_when_a_rebase_is_needed(self):
        self.add("t-A")
        self.task("t-B", [("b.txt", "bee\n")])
        sh(self.trees["t-B"], "git", "config", "merge.x.driver", "touch {}".format(os.path.join(self.tmp, "marker")))
        self.refused("t-B", "merge.x.driver")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "marker")))


class Q5Q6Q7Decide(QBase):
    def test_q5_conflict_leaves_the_branch_unchanged(self):
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B"))])
        old = self.tip("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertEqual(code, 1, out + err)
        self.assertIn("needs a rebase worker onto t-A-x", err)
        self.assertEqual(self.tip("t-B"), old)
        gitdir = sh(self.trees["t-B"], "git", "rev-parse", "--absolute-git-dir")
        self.assertFalse(any(os.path.exists(os.path.join(gitdir, n)) for n in ("rebase-merge", "rebase-apply")))
        self.assertEqual([e["task"] for e in self.entries()], ["t-A"])
        self.assertEqual(self.journal("refused")[-1]["task"], "t-B")

    def test_q6a_moved_joins_with_a_short_review_needed(self):
        self.task("t-A", [("a.txt", (30, "thirty"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred"))])
        code, out, err = self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual(e["rebases"][0]["result"], "moved")
        self.assertEqual(e["state"], "checking")
        need = e["needs"]["shortReview"]
        self.assertEqual(need["tip"], self.tip("t-B"))
        self.assertEqual([f["path"] for f in need["files"]], ["a.txt"])
        self.assertTrue(need["file"].startswith("SHORT-REVIEW-t-B"))
        self.assertIn("short review", out)
        self.assertIn(need["file"], out)

    def test_q6b_changed_is_refused_and_kept_rebased(self):
        self.task("t-A", [("a.txt", (100, "hundred"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred")), ("c.txt", "c\n")])
        old = self.tip("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertEqual(code, 1, out + err)
        self.assertIn("needs the R8 check on", err)
        self.assertIn("a.txt", err)
        self.assertNotEqual(self.tip("t-B"), old)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A"])

    def test_q7_near_places(self):
        self.task("t-A", [("a.txt", (90, "ninety"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred"))])
        self.add("t-B")
        f = self.entry("t-B")["needs"]["shortReview"]["files"][0]
        self.assertTrue(f["near"], f)
        self.assertTrue(f["mainHunks"] and f["changeHunks"])

    def test_q7b_far_still_needs_a_review(self):
        self.task("t-A", [("a.txt", (10, "ten"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (150, "one fifty"))])
        self.add("t-B")
        f = self.entry("t-B")["needs"]["shortReview"]["files"][0]
        self.assertEqual(f["near"], [])


class Q6MovedOnly(QBase):
    """pa_hooks.moved_only on blob pairs."""

    def blob(self, text):
        p = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.proj, input=text.encode("utf-8") if isinstance(text, str) else text,
                           stdout=subprocess.PIPE, check=True)
        return p.stdout.decode().strip()

    def rec(self, base, tip, mode="100644", commits=None):
        return {"files": [{"path": "f", "status": "M", "baseMode": "100644", "tipMode": mode, "baseBlob": base, "tipBlob": tip}],
                "commits": commits or []}

    def moved(self, a, b):
        run = pa_hooks.content_git(pa_hooks.git)
        return pa_hooks.moved_only(run, self.proj, a, b)

    def test_q6c_cases(self):
        ten = "".join("l{}\n".format(i) for i in range(10))
        b0, t0 = self.blob(ten), self.blob(ten.replace("l5\n", "five\n"))
        b1, t1 = self.blob("new\n" + ten), self.blob("new\n" + ten.replace("l5\n", "five\n"))
        ok, why, shared = self.moved(self.rec(b0, t0), self.rec(b1, t1))
        self.assertTrue(ok, why)
        self.assertEqual([s["path"] for s in shared], ["f"])
        ws = self.blob("new\n" + ten.replace("l5\n", "five \n"))
        self.assertFalse(self.moved(self.rec(b0, t0), self.rec(b1, ws))[0])
        last = self.blob("new\n" + ten.replace("l9\n", "nine \n"))
        last0 = self.blob(ten.replace("l9\n", "nine\n"))
        self.assertFalse(self.moved(self.rec(b0, last0), self.rec(b1, last))[0], "trailing whitespace on the last line")
        binary = self.blob(b"\0bin\n")
        binary2 = self.blob(b"\0bin2\n")
        self.assertFalse(self.moved(self.rec(binary, t0), self.rec(binary2, t1))[0])
        self.assertFalse(self.moved(self.rec(b0, t0), self.rec(b1, t1, mode="100755"))[0])
        self.assertFalse(self.moved(self.rec(b0, t0), self.rec(b0, t1))[0], "same base, other tip: the branch changed it")
        missing = [{"sha": "1" * 40, "raw": "x", "message": "m"}]
        self.assertFalse(self.moved(self.rec(b0, t0, commits=missing), self.rec(b1, t1, commits=[{"sha": "2" * 40, "raw": "y", "message": "m"}]))[0])


class Q8Q9Review(QBase):
    def setUp(self):
        super().setUp()
        self.task("t-A", [("a.txt", (30, "thirty"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred"))])
        self.add("t-B")
        self.need = self.entry("t-B")["needs"]["shortReview"]
        self.path = os.path.join(self.evidence("t-B"), self.need["file"])

    def reviews(self):
        p = os.path.join(self.dir, "content", "reviews.jsonl")
        return [json.loads(l) for l in read(p).splitlines()] if os.path.exists(p) else []

    def test_q8_valid_review_is_recorded_with_its_times(self):
        self.add_worker("t-B", "t-Bs", "reviewer")
        write(self.path, review_text(self.tip("t-B"), "t-Bs"))
        self.suite("t-B", 0)
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        lines = self.reviews()
        self.assertEqual(len(lines), 1, lines)
        r = lines[0]
        self.assertEqual((r["kind"], r["task"], r["tip"], r["verdict"], r["worker"]), ("short-review", "t-B", self.tip("t-B"), "pass", "t-Bs"))
        for k in ("started", "ended", "seconds", "tree", "fileSha256"):
            self.assertIn(k, r)
        timing = [l for l in self.journal() if l.get("timing")]
        self.assertTrue(timing)
        self.assertIn(timing[-1]["timing"]["bottleneck"], ("suite", "review"))
        code, out, err = self.queue("show", "--repo", self.proj)
        self.assertIn("bottleneck", out)
        self.queue("refresh", "--repo", self.proj)
        self.assertEqual(len(self.reviews()), 1, "recorded once")

    def test_q8_invalid_reviews_are_not_recorded(self):
        tip = self.tip("t-B")
        self.add_worker("t-B", "t-Bs", "reviewer")
        self.add_worker("t-B", "t-Bold", "reviewer", started=SINCE)
        cases = [("no start", review_text(tip, "t-Bs", start="-")),
                 ("not the tip", review_text("f" * 40, "t-Bs")),
                 ("an author", review_text(tip, "t-Bb")),
                 ("started before the rebase", review_text(tip, "t-Bold")),
                 ("no verdict", review_text(tip, "t-Bs", verdict=None)),
                 ("no reviewer", review_text(tip, None))]
        for what, text in cases:
            with self.subTest(what):
                write(self.path, text)
                code, out, err = self.queue("refresh", "--repo", self.proj)
                self.assertEqual(self.reviews(), [], what)
                self.assertEqual(self.entry("t-B")["state"], "checking")

    def test_q9_gate_and_moved(self):  # C15
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("a short review is needed", out)
        self.assertIn("a.txt", out)
        self.add_worker("t-B", "t-Bs", "reviewer")
        write(self.path, review_text(self.tip("t-B"), "t-Bs"))
        self.queue("refresh", "--repo", self.proj)
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 0, out)
        self.assertIn("short review", out)
        good = self.reviews()
        path = os.path.join(self.dir, "content", "reviews.jsonl")
        for what, change in (("must fix", {"verdict": "must fix"}), ("started before HEAD", {"started": SINCE}),
                             ("an author", {"worker": "t-Bb"}), ("another tree", {"tree": "0" * 40})):
            with self.subTest(what):
                write(path, json.dumps(dict(good[0], **change)) + "\n")
                code, out, _ = self.gate("t-B")
                self.assertEqual(code, 1, out)

    def test_q9b_content_change_with_a_review_still_fails(self):
        self.add_worker("t-B", "t-Bs", "reviewer")
        write(self.path, review_text(self.tip("t-B"), "t-Bs"))
        self.queue("refresh", "--repo", self.proj)
        self.change("t-B", "a.txt", (150, "more"))
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)


class ChainBase(QBase):
    """Four entries A, B, C, D, each its own file, each stacked on the one ahead; gates passed at their tips."""

    def build(self, c_edits=None, c_start=None, a_edits=None):
        self.task("t-A", a_edits or [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("fb.txt", "b\n")])
        self.add("t-B")
        self.gate("t-B")
        if c_start:
            self.task("t-C", c_edits, start=c_start)
        else:
            self.task("t-C", c_edits or [("fc.txt", "c\n")])
        self.add("t-C")
        self.gate("t-C")
        self.task("t-D", [("fd.txt", "d\n")])
        self.add("t-D")
        self.gate("t-D")
        self.set_entries(lambda r: [e.update(approval={"card": "d-q", "void": None}) for e in r["entries"]])


class Chain(ChainBase):
    def test_q10_suite_counts_for_its_own_tree(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("fb.txt", "b\n")])
        self.suite("t-B", 0)  # its tree before the stack
        self.add("t-B")
        self.gate("t-B")
        self.suite("t-A", 0)
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.entry("t-A")["state"], "passed")
        self.assertEqual(self.entry("t-B")["state"], "checking")
        code, out, err = self.queue("show", "--repo", self.proj)
        self.assertIn("mergeable: t-A\n", out)

    def test_q11_failure_restacks_the_chain(self):
        self.build()
        a_tip, a_entry = self.tip("t-A"), self.entry("t-A")
        c_checked, d_checked = self.entry("t-C")["checked"], self.entry("t-D")["checked"]
        for t in ("t-A", "t-C", "t-D"):
            self.suite(t, 0)
        self.suite("t-B", 3)
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A", "t-C", "t-D"])
        self.assertEqual(self.tip("t-A"), a_tip)
        self.assertEqual(self.entry("t-A")["approval"], a_entry["approval"])
        left = self.qrepo()["left"]
        self.assertEqual(left[-1]["task"], "t-B")
        self.assertTrue(left[-1]["approval"]["void"])
        self.assertEqual(self.base_of("t-C", "t-A-x"), a_tip)
        self.assertEqual(self.entry("t-C")["onto"], "t-A-x")
        self.assertEqual(self.base_of("t-D", "t-C-x"), self.tip("t-C"), "the chain: D on C's new tip")
        self.assertEqual(self.entry("t-D")["onto"], "t-C-x")
        self.assertEqual(self.entry("t-C")["checked"], c_checked)
        self.assertEqual(self.entry("t-D")["checked"], d_checked)
        for t in ("t-C", "t-D"):
            self.assertEqual(self.entry(t)["state"], "checking")
            self.assertIsNone(self.entry(t)["approval"].get("void"))
        self.assertEqual(self.gate("t-C")[0], 0)  # C14: a cleanly restacked stacked entry passes
        self.assertEqual(self.gate("t-D")[0], 0)
        self.assertFalse(os.path.exists(os.path.join(self.trees["t-D"], "fb.txt")), "B's commits dropped from D")

    def test_q12_dependents_leave_with_it(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.queue("plan", "t-B", "--repo", self.proj, "--files", "fb.txt")
        self.queue("plan", "t-C", "--repo", self.proj, "--files", "fb.txt")
        self.task("t-B", [("fb.txt", "b\n")])
        self.add("t-B")
        self.gate("t-B")
        self.task("t-C", [("fb.txt", "b c\n")], start="t-B-x")
        self.add("t-C")
        self.task("t-D", [("fd.txt", "d\n")])
        self.add("t-D")
        self.gate("t-D")
        self.suite("t-B", 1)
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A", "t-D"])
        self.assertEqual([l["task"] for l in self.qrepo()["left"]], ["t-B", "t-C"])
        self.assertEqual(self.base_of("t-D", "t-A-x"), self.tip("t-A"))

    def test_q13_conflict_in_restack_leaves(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        # C is not planned on B (no dependsOn): `out` would take a dependent with it (J3a A4), and this case is the
        # conflict in the restack of an entry built on B's branch that stays in the queue.
        self.queue("plan", "t-B", "--repo", self.proj, "--files", "a.txt")
        self.task("t-B", [("a.txt", (2, "two B"))])
        self.add("t-B")
        self.gate("t-B")
        self.task("t-C", [("a.txt", (2, "two C"))], start="t-B-x")
        self.add("t-C")
        self.task("t-D", [("fd.txt", "d\n")])
        self.add("t-D")
        self.gate("t-D")
        self.set_entries(lambda r: [e.update(approval={"card": "d-q", "void": None}) for e in r["entries"]])
        c_tip = self.tip("t-C")
        code, out, err = self.queue("out", "t-B", "--repo", self.proj, "--why", "held")
        self.assertEqual(code, 0, out + err)
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A", "t-D"])
        c = self.qrepo()["left"][-1]
        self.assertEqual((c["task"], c["why"]), ("t-C", "conflict"))
        self.assertTrue(c["approval"]["void"])
        self.assertEqual(self.tip("t-C"), c_tip)
        self.assertEqual(self.base_of("t-D", "t-A-x"), self.tip("t-A"))

    def test_q14_out_dry_run_then_restack(self):
        # A and C share a.txt (C's change lines move under A's), B shares nothing: C stays moved, D clean
        self.build(a_edits=[("fa.txt", "a\n"), ("a.txt", (30, "thirty"))], c_edits=[("a.txt", (100, "hundred"))])
        code, out, err = self.queue("out", "t-B", "--repo", self.proj, "--why", "pulled")
        self.assertEqual(code, 0, out + err)
        states = {e["task"]: e["state"] for e in self.entries()}
        self.assertEqual(states, {"t-A": "checking", "t-C": "invalidated", "t-D": "invalidated"})
        watch = (self.qfile(), os.path.join(self.dir, "content"), os.path.join(self.dir, "journal.jsonl"))
        before, refs = snapshot(*watch), self.refs()
        code, out, err = self.queue("restack", "--repo", self.proj, "--dry-run")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(snapshot(*watch), before)
        self.assertEqual(self.refs(), refs)
        lines = [l for l in out.splitlines() if "git rebase --onto" in l]
        self.assertEqual(len(lines), 2, out)
        self.assertIn("t-C-x", lines[0])
        self.assertIn("t-D-x", lines[1])
        self.assertIn("<t-C-x after its restack>", lines[1])
        self.assertIn("shared: a.txt", out)
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.entry("t-C")["rebases"][-1]["result"], "moved")
        self.assertEqual(self.entry("t-D")["rebases"][-1]["result"], "clean")


class Q15Q16Restack(ChainBase):
    def pulled(self):
        self.build()
        self.queue("out", "t-B", "--repo", self.proj, "--why", "pulled")
        return self.tip("t-C"), self.tip("t-D")

    def stops(self, word):
        c, d = self.tip("t-C"), self.tip("t-D")
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn(word, err)
        self.assertEqual((self.tip("t-C"), self.tip("t-D")), (c, d))
        self.assertEqual({e["task"]: e["state"] for e in self.entries()}, {"t-A": "checking", "t-C": "invalidated", "t-D": "invalidated"})

    def test_q15a_dirty(self):
        self.pulled()
        write(os.path.join(self.trees["t-C"], "fc.txt"), "dirty\n")
        self.stops("uncommitted")

    def test_q15b_open_worker(self):
        self.pulled()
        self.add_worker("t-C", "t-Cs", "verifier", finished=False)
        self.stops("open worker")

    def test_q15c_in_progress(self):
        self.pulled()
        gitdir = sh(self.trees["t-C"], "git", "rev-parse", "--absolute-git-dir")
        write(os.path.join(gitdir, "MERGE_HEAD"), self.tip("t-C") + "\n")
        self.stops("in progress")

    def test_q15d_merge_driver(self):
        self.pulled()
        sh(self.trees["t-C"], "git", "config", "merge.x.driver", "true")
        self.stops("merge.x.driver")

    def test_q16_never_main_a_remote_hooks_rerere_or_gpg(self):
        remote = os.path.join(self.tmp, "remote.git")
        sh(self.tmp, "git", "clone", "-q", "--bare", self.proj, remote)
        sh(self.proj, "git", "remote", "add", "origin", remote)
        self.build()
        marker = os.path.join(self.tmp, "marker")
        hooks = sh(self.proj, "git", "rev-parse", "--git-path", "hooks")
        hooks = hooks if os.path.isabs(hooks) else os.path.join(self.proj, hooks)
        for name in ("pre-rebase", "post-rewrite", "post-checkout", "pre-commit"):
            write(os.path.join(hooks, name), "#!/bin/sh\necho {} >> {}\n".format(name, marker))
            os.chmod(os.path.join(hooks, name), 0o755)
        gpg = os.path.join(self.tmp, "gpg.sh")
        write(gpg, "#!/bin/sh\necho gpg >> {}\nexit 1\n".format(marker))
        os.chmod(gpg, 0o755)
        write(os.path.join(TEST_ENV["HOME"], ".gitconfig"),
              "[rerere]\n\tenabled = true\n\tautoupdate = true\n[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = {}\n".format(gpg))
        main, reflog = self.ref("main"), sh(self.proj, "git", "reflog", "show", "main")
        remote_refs = sh(remote, "git", "for-each-ref")
        self.queue("out", "t-B", "--repo", self.proj, "--why", "pulled")
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.base_of("t-C", "t-A-x"), self.tip("t-A"))
        self.assertEqual(self.ref("main"), main)
        self.assertEqual(sh(self.proj, "git", "reflog", "show", "main"), reflog)
        self.assertEqual(sh(remote, "git", "for-each-ref"), remote_refs)
        self.assertFalse(os.path.exists(marker), read(marker) if os.path.exists(marker) else "")
        common = sh(self.proj, "git", "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.assertFalse(os.path.exists(os.path.join(common, "rr-cache")))


class Q17HandMerges(QBase):
    def setUp(self):
        super().setUp()
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("fb.txt", "b\n")])
        self.add("t-B")
        self.gate("t-B")

    def test_q17a_hand_fast_forward_is_read_in_queue_order(self):
        sh(self.proj, "git", "merge", "-q", "--ff-only", "t-A-x")
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual([e["task"] for e in self.entries()], ["t-B"])
        m = self.qrepo()["merged"][-1]
        self.assertEqual((m["task"], m["by"]), ("t-A", "hand"))
        self.assertEqual(self.entry("t-B")["onto"], "main")
        self.assertNotEqual(self.entry("t-B")["state"], "invalidated")
        self.assertEqual(self.journal("hand-merge")[-1]["task"], "t-A")

    def test_q17b_order_broken(self):
        self.set_entries(lambda r: r["entries"].reverse())
        sh(self.proj, "git", "merge", "-q", "--ff-only", "t-A-x")
        before = snapshot(self.qfile())
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn("order", err)
        self.assertEqual(snapshot(self.qfile()), before)

    def test_q17c_main_rewound(self):
        first = self.ref("main")
        self.on_main("README", "moved\n")
        self.queue("refresh", "--repo", self.proj)  # mainAt is the new main now
        sh(self.proj, "git", "reset", "-q", "--hard", first)
        before = snapshot(self.qfile())
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn("by hand", err)
        self.assertEqual(snapshot(self.qfile()), before)


class Q18Q19Callers(QBase):
    def test_q18_worker_shells_are_refused(self):
        self.task("t-A", [("fa.txt", "a\n")])
        inside = os.path.join(self.tmp, "w")
        dump({"task": "t-A", "space": SPACE}, os.path.join(inside, ".claude", "pa-task.json"))
        os.chdir(inside)
        code, out, err = self.queue("add", "t-A", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn("worker", err)
        os.chdir(self.tmp)
        os.environ["HC_TERMINAL_ID"] = "t-Ab"
        try:
            code, out, err = self.queue("add", "t-A", "--repo", self.proj)
        finally:
            os.environ.pop("HC_TERMINAL_ID", None)
        self.assertEqual(code, 1, out + err)
        self.assertIn("worker", err)
        self.assertFalse(os.path.exists(self.qfile()))

    def test_q19a_lock_held(self):
        self.task("t-A", [("fa.txt", "a\n")])
        pa_queue.LOCK_WAIT = 0.3
        with open(os.path.join(self.dir, ".queue.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            code, out, err = self.queue("add", "t-A", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn("another pa-queue", err)
        self.assertFalse(os.path.exists(self.qfile()))

    def test_q19b_concurrent_adds(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.task("t-B", [("fb.txt", "b\n")])
        script = os.path.join(TOOLS, "pa_queue.py")
        procs = [subprocess.Popen([sys.executable, script, "add", t, "--repo", self.proj, "--space", SPACE], cwd=self.tmp,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True) for t in ("t-A", "t-B")]
        results = [p.communicate(timeout=120) + (p.returncode,) for p in procs]
        for out, err, code in results:
            self.assertEqual(code, 0, out + err)
        self.assertEqual(sorted(e["task"] for e in self.entries()), ["t-A", "t-B"])
        self.assertEqual(sorted(l["task"] for l in self.journal("add")), ["t-A", "t-B"])


class Q20Show(QBase):
    def test_q20_show_derives_and_writes_nothing(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.on_main("README", "moved\n")
        before = snapshot(self.qfile(), os.path.join(self.dir, "journal.jsonl"))
        code, out, err = self.queue("show", "--repo", self.proj, "--json")
        self.assertEqual(code, 0, out + err)
        shown = json.loads(out)
        e = shown["entries"][0]
        self.assertEqual((e["state"], e["now"]["state"]), ("checking", "invalidated"))
        self.assertEqual(snapshot(self.qfile(), os.path.join(self.dir, "journal.jsonl")), before)


class Q21GateOnto(QBase):
    def test_q21_branch_out_of_the_queue_is_against_main(self):  # C14
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("fb.txt", "b\n")])
        self.add("t-B")
        self.assertEqual(self.gate("t-B")[0], 0)
        self.queue("out", "t-B", "--repo", self.proj, "--why", "pulled")
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("fa.txt", out)


class Q23Rejoin(QBase):
    """MF-J2-1 (review round 1, probe F): a task refused for a conflict, or a 'changed' rebase add keeps rebased, gets
    the check R8 asks for on the last entry's branch and joins with pa-queue add again (spec-amendment R3 step 3, R8);
    the gate and add agree on what was checked (the record's onto is the entry's branch it sits on)."""

    def recheck(self, tid):
        self.add_worker(tid, tid + "v2", "verifier")
        self.checked(tid)
        code, out, _err = self.gate(tid)
        self.assertEqual(code, 0, out)

    def rebase_worker(self, tid, onto, f, line, text):
        wt = self.trees[tid]
        subprocess.run(["git", "rebase", onto], cwd=wt, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        write(os.path.join(wt, f), line_edit(LINES, line, text))
        sh(wt, "git", "add", f)
        sh(wt, "git", "-c", "core.editor=true", "rebase", "--continue")

    def stored_onto(self, tid):
        tip = self.tip(tid)
        return [r.get("onto") for r in pa_hooks.stored_records(self.dir, tid) if r.get("commit") == tip]

    def test_q23a_conflict_rebase_worker_then_add_joins(self):  # probe F f1
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("fb.txt", "b\n")])
        self.checked_tip = self.tip("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertIn("needs a rebase worker onto t-A-x", err)
        self.rebase_worker("t-B", "t-A-x", "a.txt", 2, "two AB")
        self.assertEqual(self.base_of("t-B", "t-A-x"), self.tip("t-A"))
        self.recheck("t-B")
        self.assertEqual(set(self.stored_onto("t-B")), {"t-A-x"})
        tip = self.tip("t-B")
        code, out, err = self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual([x["task"] for x in self.entries()], ["t-A", "t-B"])
        self.assertEqual(e["state"], "checking")
        self.assertEqual(e["onto"], "t-A-x")
        self.assertEqual(e["tip"], tip)
        self.assertEqual(e["checked"]["base"], self.tip("t-A"))
        self.assertEqual(e["rebases"], [])
        self.assertEqual(self.gate("t-B")[0], 0)
        code, out, err = self.queue("verify", "t-B", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertIn("clean", out)

    def test_q23b_changed_kept_rebased_then_add_joins(self):  # probe F f2
        self.task("t-A", [("a.txt", (100, "hundred"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred")), ("c.txt", "c\n")])
        code, out, err = self.add("t-B", ok=False)
        self.assertIn("needs the R8 check on", err)
        self.recheck("t-B")
        self.assertEqual(set(self.stored_onto("t-B")), {"t-A-x"})
        tip = self.tip("t-B")
        self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual([x["task"] for x in self.entries()], ["t-A", "t-B"])
        self.assertEqual((e["state"], e["onto"], e["tip"]), ("checking", "t-A-x", tip))

    def test_q23c_rejoins_after_another_entry_joined_behind_it(self):
        """The rebase worker put it on t-A-x; t-C joined after: add rebases it onto t-C-x, clean."""
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B"))])
        self.add("t-B", ok=False)
        self.rebase_worker("t-B", "t-A-x", "a.txt", 2, "two AB")
        self.recheck("t-B")
        self.task("t-C", [("fc.txt", "c\n")])
        self.add("t-C")
        self.assertEqual(self.gate("t-B")[0], 0)
        code, out, err = self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual([x["task"] for x in self.entries()], ["t-A", "t-C", "t-B"])
        self.assertEqual((e["state"], e["onto"]), ("checking", "t-C-x"))
        self.assertEqual(e["rebases"][0]["result"], "clean")
        self.assertEqual(self.base_of("t-B", "t-C-x"), self.tip("t-C"))

    def test_q23e_a_gate_run_before_the_r8_check_does_not_pin_main(self):
        """pa-gate runs between the refusal and the R8 check (VERIFY.md still names the old tip, on main): it stores
        the kept-rebased tip's record against main; after the check add still joins (the record on t-A-x counts)."""
        self.task("t-A", [("a.txt", (100, "hundred"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred")), ("c.txt", "c\n")])
        self.add("t-B", ok=False)
        self.assertEqual(self.gate("t-B")[0], 1)
        self.assertIn("main", self.stored_onto("t-B"))
        self.recheck("t-B")
        tip = self.tip("t-B")
        self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual((e["state"], e["onto"], e["tip"]), ("checking", "t-A-x", tip))
        self.assertEqual(e["checked"]["base"], self.tip("t-A"))

    def test_q23f_gate_after_a_restack_uses_the_record_the_check_made(self):
        """As Q23e, then t-A leaves and t-B is restacked onto main, clean: the gate compares the checked commit on the
        record the R8 check made (against t-A-x), not the earlier gate run's record against main."""
        self.task("t-A", [("a.txt", (100, "hundred"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred")), ("c.txt", "c\n")])
        self.add("t-B", ok=False)
        self.gate("t-B")
        self.recheck("t-B")
        checked = self.tip("t-B")
        self.add("t-B")
        code, out, err = self.queue("out", "t-A", "--repo", self.proj, "--why", "pulled")
        self.assertEqual(code, 0, out + err)
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        e = self.entry("t-B")
        self.assertEqual((e["onto"], e["rebases"][-1]["result"]), ("main", "clean"))
        self.assertNotEqual(self.tip("t-B"), checked)
        code, out, _err = self.gate("t-B")
        self.assertEqual(code, 0, out)

    def test_q23d_task_on_main_still_checked_against_main(self):
        """A task not queued that does not sit on an entry's branch: the record stays against main (J1)."""
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("fb.txt", "b\n")])
        self.assertEqual(set(self.stored_onto("t-B")), {"main"})


class Q22Install(unittest.TestCase):
    def test_q22_install_and_parse(self):
        lines = [l for l in read(os.path.join(REPO, "install.sh")).splitlines() if "pa_queue.py" in l]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("for n in pa-queue; do", lines[0])
        line = next(l for l in read(os.path.join(REPO, "tests", "run-all.sh")).splitlines() if "parses as Python 3.7" in l)
        self.assertIn("runtime/tools/pa_queue.py", line)


def load_pa_suite():
    """runtime/tools/pa_suite.py as pa-full-suite loads it (pa_hooks.cmd_full_suite): its own module, given pa."""
    spec = importlib.util.spec_from_file_location("pa_suite", os.path.join(TOOLS, "pa_suite.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.pa = pa
    return module


pa_suite = load_pa_suite()


def t056_suite(test, tid, code, moved=False, untracked=None, module=None):
    """One suites.jsonl line as t-056's pa-full-suite writes it (pa_suite.full_suite): pins taken by pa_suite.pins,
    the extra keys run/start/end/waited/load/parts, `moved: true` when the worktree changed during the run, written by
    pa_hooks.suite_record. untracked overrides the count pins found (the files themselves are not made)."""
    h = types.SimpleNamespace(**vars(pa_hooks))
    found = pa_suite.pins(h, test.trees[tid])
    if untracked is not None:
        found = [dict(p, untracked=untracked) for p in found]
    extra = {"run": "r" * 12, "start": "2026-11-18T10:00:00Z", "end": "2026-11-18T10:00:10Z", "waited": 0.0,
             "load": None, "parts": pa_suite.parse_parts("  unit: ok (10s)\n")}
    if moved:
        extra["moved"] = True
    if module:  # t-203 R10: pa-full-suite --module's line (pa_suite.run_on_mac)
        extra["module"] = module
    pa_hooks.suite_record(test.dir, {"task": tid, "root": test.trees[tid]},
                          "sh tests/run-all.sh --module " + module if module else "full", code, 10.0, found, extra)


class V8SuiteRuns(QBase):
    def test_suite_runs_reads_both_shapes(self):
        """J1's line and t-056's real line (pa_suite.full_suite's keys: start/end, parts {name, ok, seconds},
        untracked, moved) come out in one shape; the t-056 times are its own start and end. A J1 line has no untracked
        count, so it is not reusable (pa_suite.clean's rule; t-052 J3a A6, Q-J3-6)."""
        self.task("t-A", [("fa.txt", "a\n")])
        os.makedirs(os.path.join(self.dir, "content"), exist_ok=True)
        j1 = {"at": "2026-11-18T10:00:10Z", "task": "t-A", "worker": "t1", "repo": "/r", "commit": "c", "tree": "t",
              "uncommitted": 0, "exit": 0, "seconds": 10.0, "command": "x"}
        write(os.path.join(self.dir, "content", "suites.jsonl"), json.dumps(j1) + "\nnot json\n")
        t056_suite(self, "t-A", 0)
        t056_suite(self, "t-A", 0, moved=True)
        t056_suite(self, "t-A", 0, untracked=2)
        lines = [json.loads(l) for l in read(os.path.join(self.dir, "content", "suites.jsonl")).splitlines()[2:]]
        self.assertIn("start", lines[0])
        self.assertNotIn("started", lines[0])
        runs = pa_hooks.suite_runs(self.dir)
        self.assertEqual(len(runs), 4)
        self.assertEqual([r["started"] for r in runs], ["2026-11-18T10:00:00Z"] * 4)
        self.assertEqual([r["ended"] for r in runs], ["2026-11-18T10:00:10Z"] * 4)
        self.assertEqual([r["seconds"] for r in runs], [10.0] * 4)
        self.assertIsNone(runs[0]["parts"])
        self.assertEqual(runs[1]["parts"], [{"name": "unit", "ok": True, "seconds": 10}])
        self.assertEqual([r["moved"] for r in runs], [False, False, True, False])
        self.assertEqual([r["untracked"] for r in runs], [None, 0, 0, 2])
        self.assertEqual([r["reusable"] for r in runs], [False, True, False, False])  # J3a A6: J1's line has no untracked count


class Q24NonReusableSuite(QBase):
    """Short review J2 MF-1: a t-056 run marked moved (or with untracked files) is never a pass for its tree."""

    def setUp(self):
        super().setUp()
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")

    def refresh(self):
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        return self.queue("show", "--repo", self.proj)[1]

    def test_q24a_moved_run_is_not_the_trees_pass(self):
        t056_suite(self, "t-A", 0, moved=True)
        out = self.refresh()
        self.assertEqual(self.entry("t-A")["state"], "checking")
        self.assertNotIn("mergeable: t-A\n", out)
        t056_suite(self, "t-A", 0)
        out = self.refresh()
        self.assertEqual(self.entry("t-A")["state"], "passed")
        self.assertIn("mergeable: t-A\n", out)

    def test_q24b_run_with_untracked_files_is_not_the_trees_pass(self):
        t056_suite(self, "t-A", 0, untracked=2)
        self.refresh()
        self.assertEqual(self.entry("t-A")["state"], "checking")

    def test_q24c_moved_failing_run_does_not_fail_the_entry(self):
        """A moved run did not run on this tree throughout: its exit says nothing about the tree either way."""
        t056_suite(self, "t-A", 3, moved=True)
        self.refresh()
        self.assertEqual(self.entry("t-A")["state"], "checking")

    def test_q24e_module_run_is_not_the_trees_pass(self):
        """t-203 R10 (REVIEW RL1): a pa-full-suite --module run ran one module, not the full suite."""
        t056_suite(self, "t-A", 0, module="test_pa_queue")
        out = self.refresh()
        self.assertEqual(self.entry("t-A")["state"], "checking")
        self.assertNotIn("mergeable: t-A\n", out)

    def test_q24f_module_run_after_a_failed_full_run_does_not_pass_it(self):
        t056_suite(self, "t-A", 1)
        t056_suite(self, "t-A", 0, module="test_pa_queue")
        code, out, err = self.queue("show", "--repo", self.proj)  # show, not refresh: a failed entry leaves the queue
        self.assertEqual(code, 0, out + err)
        self.assertIn("the full suite exited 1 on its tree", out)
        self.assertNotIn("mergeable: t-A\n", out)

    def test_q24d_clean_t056_run_passes(self):
        t056_suite(self, "t-A", 0)
        self.refresh()
        self.assertEqual(self.entry("t-A")["state"], "passed")


# ---- t-052 J3a: the J2 limits assigned to J3 (plan.md 'J3-J5', JJ.2) ----------------------------------------------

class A1OntoAhead(QBase):
    """RL-J2-1: an entry's onto counts for the gate only when it is main or the branch of the entry directly ahead."""

    def test_a1_gate_after_out_is_against_main_until_restack(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("fb.txt", "b\n")])
        self.add("t-B")
        self.gate("t-B")
        self.task("t-C", [("fc.txt", "c\n")])
        self.add("t-C")
        self.assertEqual(self.gate("t-C")[0], 0)
        code, out, err = self.queue("out", "t-B", "--repo", self.proj, "--why", "held")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.entry("t-C")["onto"], "t-B-x")  # restack has not run yet
        code, out, _ = self.gate("t-C")
        self.assertEqual(code, 1, out)
        self.assertIn("fb.txt", out)
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.entry("t-C")["onto"], "t-A-x")
        code, out, _ = self.gate("t-C")
        self.assertEqual(code, 0, out)

    def test_a1b_onto_for_the_first_entry_is_main_only(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        common = self.qrepo()["common"]
        self.assertEqual(pa_hooks.content_onto(self.dir, "t-A", common, "t-A-x"), "main")
        self.set_entries(lambda r: r["entries"][0].update(onto="t-gone-x"))
        self.assertIsNone(pa_hooks.content_onto(self.dir, "t-A", common, "t-A-x"))


class A2DependentUpstream(QBase):
    """RL-J2-3: a task started on its parent's branch, whose parent was restacked before it joined, replays only its
    own commits (the upstream is the parent's recorded old tip, not the merge-base)."""

    def test_a2_dependent_replays_only_its_own_commits(self):
        self.task("t-A", [("a.txt", (30, "x")), ("a.txt", (30, "z"))])
        self.add("t-A")
        old = self.tip("t-A")
        code, out, err = self.queue("plan", "t-B", "--repo", self.proj, "--files", "a.txt", "fb.txt")
        self.assertEqual(code, 0, out + err)
        self.assertIn("start from t-A-x", out)
        self.task("t-B", [("fb.txt", "b\n")], start="t-A-x")
        self.on_main("b.txt", "b two\n")
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertNotEqual(self.ref("t-A-x"), old)
        code, out, err = self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual(e["rebases"][-1]["result"], "clean", out + err)
        line = self.journal("rebase")[-1]
        self.assertEqual((line["task"], line["base"]), ("t-B", old))
        self.assertEqual(sh(self.proj, "git", "rev-list", "--count", "t-A-x..t-B-x"), "1")
        self.assertEqual(self.base_of("t-B", "t-A-x"), self.ref("t-A-x"))


class A3ReviewMatch(QBase):
    """RL-J2-V1, Nit-J2-1: derive takes a short review record only for the entry's task, job, repository, tip and tree."""

    def setUp(self):
        super().setUp()
        self.task("t-A", [("a.txt", (30, "thirty"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (100, "hundred"))])
        self.add("t-B")
        need = self.entry("t-B")["needs"]["shortReview"]
        self.add_worker("t-B", "t-Bs", "reviewer")
        write(os.path.join(self.evidence("t-B"), need["file"]), review_text(self.tip("t-B"), "t-Bs"))
        self.suite("t-B", 0)
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.path = os.path.join(self.dir, "content", "reviews.jsonl")
        self.good = json.loads(read(self.path).splitlines()[0])

    def review_now(self):
        code, out, err = self.queue("show", "--repo", self.proj, "--json")
        self.assertEqual(code, 0, out + err)
        return next(e for e in json.loads(out)["entries"] if e["task"] == "t-B")["now"]["review"]

    def test_a3_the_matching_record_is_taken(self):
        self.assertEqual(self.review_now()["tip"], self.tip("t-B"))

    def test_a3_other_tree_job_or_repository_is_not_taken(self):
        for what, change in (("another tree", {"tree": "0" * 40}), ("another job", {"job": "j9"}),
                             ("another repository", {"common": "/elsewhere/.git"})):
            with self.subTest(what):
                write(self.path, json.dumps(dict(self.good, **change)) + "\n")
                self.assertIsNone(self.review_now(), what)


class A4OutDependents(QBase):
    """D-J2-7 (Q-J3-8): out takes the entries built on the one taken out, as a failure does."""

    def test_a4_out_takes_dependents(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.queue("plan", "t-B", "--repo", self.proj, "--files", "fb.txt")
        self.queue("plan", "t-C", "--repo", self.proj, "--files", "fb.txt")
        self.task("t-B", [("fb.txt", "b\n")])
        self.add("t-B")
        self.gate("t-B")
        self.task("t-C", [("fb.txt", "b c\n")], start="t-B-x")
        self.add("t-C")
        self.task("t-D", [("fd.txt", "d\n")])
        self.add("t-D")
        code, out, err = self.queue("out", "t-B", "--repo", self.proj, "--why", "held")
        self.assertEqual(code, 0, out + err)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A", "t-D"])
        left = self.qrepo()["left"]
        self.assertEqual([l["task"] for l in left], ["t-B", "t-C"])
        self.assertIn("t-B", left[1]["why"])
        self.assertEqual(self.entry("t-D")["state"], "invalidated")
        self.assertEqual(self.entry("t-A")["state"], "checking")


class A5JobWorktree(QBase):
    """Job entries: a job whose worktree is not the ledger's task.worktree joins on its own gate (t-192 R2: VERIFY-<job>.md,
    REVIEW-<job>.md, GATE-<job>.json; before, it was refused at add); an entry_below of a sibling job is not skipped
    (Nit-J2-R2-1)."""

    def job_tree(self):
        self.task("t-J", [("fa.txt", "a\n")])
        wt2 = os.path.join(self.tmp, "wt-t-J-2")
        sh(self.proj, "git", "worktree", "add", "-q", "-b", "t-J-y", wt2, "main")
        write(os.path.join(wt2, "fj.txt"), "j\n")
        sh(wt2, "git", "add", "fj.txt")
        sh(wt2, "git", "commit", "-q", "-m", "job two")
        led = self.ledger()
        t = next(t for t in led["tasks"] if t["id"] == "t-J")
        t["worktrees"] = [{"path": self.trees["t-J"], "job": "j1"}, {"path": wt2, "job": "j2"}]
        self.set_ledger(led)
        return wt2

    def test_t192_vp4_a_job_outside_the_task_worktree_needs_its_own_gate(self):
        # t-192 R2.3 (was t-052 A5's refusal): a job elsewhere joins on its own check files and GATE-<job>.json
        wt2 = self.job_tree()
        before = snapshot(self.qfile())
        code, out, err = self.queue("add", "t-J", "--job", "j2", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn("VERIFY-j2.md (missing)", err)
        self.assertNotIn("the gate reads", err)
        self.assertEqual(snapshot(self.qfile()), before)
        ev = self.evidence("t-J")
        write(os.path.join(ev, "VERIFY-j2.md"), "text\nChecked: {}\nVerdict: pass\n".format(sh(wt2, "git", "rev-parse", "HEAD")))
        write(os.path.join(ev, "REVIEW-j2.md"), "text\n")
        code, out, err = self.queue("add", "t-J", "--job", "j2", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn("GATE-j2.json's pin is not the branch tip", err)
        self.assertIn("run pa-gate t-J --job j2 again", err)
        code, out, err = self.run_main(pa_hooks, ["pa-gate", "t-J", "--job", "j2", "--space", SPACE])
        self.assertEqual(code, 0, out + err)
        gate_j2 = pa.read_json(os.path.join(ev, "GATE-j2.json"))
        # H2.7: a GATE-j2.json pinning another repository's commit is refused
        bad = dict(gate_j2, commits=[dict(c, common=os.path.join(self.tmp, "other.git")) for c in gate_j2["commits"]])
        dump(bad, os.path.join(ev, "GATE-j2.json"))
        code, out, err = self.queue("add", "t-J", "--job", "j2", "--repo", self.proj)
        self.assertEqual(code, 1, out + err)
        self.assertIn("GATE-j2.json's pin is not the branch tip", err)
        dump(gate_j2, os.path.join(ev, "GATE-j2.json"))
        code, out, err = self.queue("add", "t-J", "--job", "j2", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        e = self.entries()[0]
        self.assertEqual((e["task"], e["job"], e["worktree"]), ("t-J", "j2", wt2))
        self.assertEqual(e["checked"]["commit"], sh(wt2, "git", "rev-parse", "HEAD"))

    def test_t192_vp4_a_job_word_that_is_not_recorded_is_refused(self):
        self.job_tree()
        before = snapshot(self.qfile())
        for word in ("../x", "J2", "j9", "a/b"):
            with self.subTest(word=word):
                code, out, err = self.queue("add", "t-J", "--job=" + word, "--repo", self.proj)
                self.assertEqual(code, 1, out + err)
                self.assertIn("is not a recorded job of t-J", err)
                self.assertEqual(snapshot(self.qfile()), before)

    def test_a5_job_that_is_the_task_worktree_joins(self):
        wt2 = self.job_tree()
        led = self.ledger()
        next(t for t in led["tasks"] if t["id"] == "t-J")["worktree"] = wt2
        self.set_ledger(led)
        self.trees["t-J"] = wt2
        self.checked("t-J")
        self.assertEqual(self.gate("t-J")[0], 0)
        code, out, err = self.queue("add", "t-J", "--job", "j2", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.entries()[0]["task"], self.entries()[0]["job"]), ("t-J", "j2"))

    def test_a5b_entry_below_skips_only_the_same_job(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.change("t-A", "fb.txt", "b\n")
        commit = self.tip("t-A")
        below = sh(self.proj, "git", "rev-parse", commit + "^")
        sh(self.proj, "git", "branch", "t-A-j1", below)
        rec = {"main": "main"}
        entries = [{"task": "t-A", "job": "j1", "branch": "t-A-j1"}]
        self.assertEqual(pa_hooks.entry_below(pa_hooks.git, self.proj, rec, entries, "t-A", commit, job="j2"), "t-A-j1")
        self.assertIsNone(pa_hooks.entry_below(pa_hooks.git, self.proj, rec, entries, "t-A", commit, job="j1"))



# ---- t-052 J3c: d-166 doc-only conflicts (decide's `union`, plan JJ.4) ------------------------------------

def union_text(first, second, line=2):
    """LINES with line `line` replaced by two lines: what git merge-file --union gives for a conflict there."""
    lines = LINES.splitlines(True)
    lines[line - 1] = first + "\n" + second + "\n"
    return "".join(lines)


APPROVAL = {"card": "d-q1", "answeredBy": "person", "at": "2000-01-03T00:00:00Z"}


class UBase(QBase):
    """A rebase worker resolves a conflict by hand (the tool never does, AC18.1)."""

    def resolve(self, tid, onto, f, text, extra=None):
        wt = self.trees[tid]
        r = subprocess.run(["git", "rebase", onto], cwd=wt, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(r.returncode, 0, "the rebase was expected to conflict")
        write(os.path.join(wt, f), text)
        sh(wt, "git", "add", f)
        if extra:
            write(os.path.join(wt, extra[0]), extra[1])
            sh(wt, "git", "add", extra[0])
        sh(wt, "git", "-c", "core.editor=true", "rebase", "--continue")
        gitdir = sh(wt, "git", "rev-parse", "--absolute-git-dir")
        self.assertFalse(any(os.path.exists(os.path.join(gitdir, n)) for n in ("rebase-merge", "rebase-apply")))
        return self.tip(tid)

    def verify(self, tid):
        return self.queue("verify", tid, "--repo", self.proj)

    def review(self, tid, verdict="pass", reviewer=None):
        reviewer = reviewer or tid + "s"
        self.add_worker(tid, reviewer, "reviewer")
        need = self.entry(tid)["needs"]["shortReview"] if any(e["task"] == tid for e in self.entries()) else None
        name = need["file"] if need else "SHORT-REVIEW-{}-1.md".format(tid)
        write(os.path.join(self.evidence(tid), name), review_text(self.tip(tid), reviewer, verdict=verdict))
        return name


class U1AddConflict(UBase):
    """B's add conflicts with A on a.txt line 2 (a docstring line, say); a rebase worker keeps both sides."""

    def setUp(self):
        super().setUp()
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("fb.txt", "b\n")])
        self.checked_tip = self.tip("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertIn("needs a rebase worker onto t-A-x", err)

    def test_u1_both_sides_kept_is_union_with_a_doc_only_review(self):
        tip = self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two A"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)
        self.assertIn("SHORT-REVIEW-t-B-1.md", out)
        self.assertIn("docstrings or comments", out)
        self.assertIn("a.txt", out)
        self.assertIn("lines 2-3", out)
        self.assertIn(tip, out)
        self.assertEqual(self.journal("verify")[-1]["result"], "union")

    def test_u1b_union_only_unit(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two A"))
        run = pa_hooks.content_git(pa_hooks.git)
        checked = pa_hooks.content_record(run, self.proj, self.checked_tip, "main", self.ref("main"))
        now = pa_hooks.content_record(run, self.proj, self.tip("t-B"), "t-A-x")
        self.assertFalse(pa_hooks.moved_only(run, self.proj, checked, now)[0])
        ok, why, unions, shared = pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)
        self.assertTrue(ok, why)
        self.assertEqual(shared, [])
        self.assertEqual([(u["path"], u["regions"], u["order"]) for u in unions], [("a.txt", [[2, 3]], "checked first")])
        self.assertFalse(pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, checked)[0], "no differing file: not a union")

    def test_u2a_one_side_only_is_changed(self):
        self.resolve("t-B", "t-A-x", "a.txt", line_edit(LINES, 2, "two A"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 1, out + err)
        self.assertIn(": changed", out)

    def test_u2b_the_other_side_only_is_changed(self):
        self.resolve("t-B", "t-A-x", "a.txt", line_edit(LINES, 2, "two B"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 1, out + err)
        self.assertIn(": changed", out)

    def test_u2c_a_line_edited_in_the_resolution_is_changed(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two A, edited"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 1, out + err)
        self.assertIn(": changed", out)

    def test_u5_union_in_one_file_and_a_real_change_in_another_is_changed(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two A"), extra=("b.txt", "b, changed\n"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 1, out + err)
        self.assertIn(": changed", out)

    def test_u6_sides_swapped_is_union(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two A", "two B"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)

    def test_u6b_add_joins_and_the_gate_needs_the_doc_only_review(self):
        """No approval to keep at add (the task was not in the queue): it joins on t-A-x as union, the gate waits for
        the short review, which counts only once refresh records it (V-U3: union never counts without it)."""
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two A", "two B"))
        self.gate("t-B")
        self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual((e["onto"], e["state"], e["approval"]), ("t-A-x", "checking", None))
        need = e["needs"]["shortReview"]
        self.assertEqual(need["kind"], "doc-only")
        self.assertEqual([u["path"] for u in need["unions"]], ["a.txt"])
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("a short review is needed", out)
        self.review("t-B")
        self.queue("refresh", "--repo", self.proj)
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 0, out)
        self.assertIn("short review", out)


class U3RestackConflict(UBase):
    """t-B is in the queue on t-A-x with an approval; main moves under a.txt line 2; the restack conflicts and t-B
    leaves, keeping its approval as resumable (d-166). A rebase worker keeps both sides."""

    def setUp(self):
        super().setUp()
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("fb.txt", "b\n")])
        self.add("t-B")
        self.set_entries(lambda r: r["entries"][1].update(approval=dict(APPROVAL)))
        self.on_main("a.txt", (2, "two M"))
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertIn("conflict", out)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A"])
        self.left = self.qrepo()["left"][-1]

    def test_u3a_conflict_keeps_the_approval_resumable(self):
        self.assertEqual((self.left["task"], self.left["why"]), ("t-B", "conflict"))
        self.assertEqual(self.left["approval"]["card"], "d-q1")
        self.assertEqual(self.left["approval"]["void"], "conflict")
        self.assertIs(self.left["approval"]["resumable"], True)
        self.assertEqual(self.left["checked"]["commit"], self.checked_commit())

    def checked_commit(self):
        return pa_hooks.checked_commits(read(os.path.join(self.evidence("t-B"), "VERIFY.md")))[-1]

    def test_u3b_reviewed_then_add_restores_the_approval(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two M"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)
        self.review("t-B")
        self.gate("t-B")
        code, out, err = self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual(e["onto"], "t-A-x")
        self.assertEqual(e["approval"]["card"], "d-q1")
        self.assertNotIn("void", e["approval"])
        self.assertNotIn("resumable", e["approval"])
        self.assertEqual(e["approval"]["carried"], "doc-only, short review SHORT-REVIEW-t-B-1.md")
        self.assertIsNone(e.get("heldApproval"))
        self.assertTrue(self.qrepo()["left"][-1].get("resumed"))
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 0, out)
        self.assertIn("short review", out)

    def test_u3c_without_the_review_the_approval_is_held_until_refresh_records_it(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two M"))
        self.gate("t-B")
        self.add("t-B")
        e = self.entry("t-B")
        self.assertIsNone(e["approval"])
        self.assertEqual(e["heldApproval"]["approval"]["card"], "d-q1")
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("a short review is needed", out)
        self.queue("refresh", "--repo", self.proj)
        self.assertIsNone(self.entry("t-B")["approval"], "no review yet: still held")
        self.review("t-B")
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        e = self.entry("t-B")
        self.assertEqual(e["approval"]["card"], "d-q1")
        self.assertEqual(e["approval"]["carried"], "doc-only, short review SHORT-REVIEW-t-B-1.md")
        self.assertIsNone(e.get("heldApproval"))
        self.assertEqual(self.gate("t-B")[0], 0)

    def test_u3d_a_changed_resolution_does_not_restore_it(self):
        self.resolve("t-B", "t-A-x", "a.txt", line_edit(LINES, 2, "two B and M"))
        self.gate("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertEqual(code, 1, out + err)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A"])

    def test_u4_a_must_fix_short_review_voids_the_approval_for_good(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two M"))
        self.gate("t-B")
        self.add("t-B")
        self.review("t-B", verdict="must fix (1)")
        code, out, err = self.queue("refresh", "--repo", self.proj)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A"])
        left = self.qrepo()["left"]
        self.assertEqual(left[-1]["task"], "t-B")
        self.assertIn("short review", left[-1]["why"])
        self.assertEqual(left[-1]["approval"]["card"], "d-q1")
        self.assertTrue(left[-1]["approval"]["void"])
        self.assertNotIn("resumable", left[-1]["approval"])
        self.assertTrue(left[-2].get("resumed"), "the conflict's approval was used once")


class U7UnionSharedFile(UBase):
    """A union file is a shared file too (J3c fix rounds 2 and 3, REVIEW J3c Must fix 1, Q-J2-1): when main has a hunk
    outside the conflict regions, near the change or far from it, the shared-file question is asked (with its file
    item), as for a moved file; only when every main hunk lies in a conflict region is the doc-only question alone."""

    def conflict(self, main_line, change_line):
        self.task("t-A", [("a.txt", (2, "two A"))] + ([("a.txt", (main_line, "main A"))] if main_line else []))
        self.add("t-A")
        self.task("t-B", [("a.txt", line_edit(line_edit(LINES, 2, "two B"), change_line, "change B"))])
        code, out, err = self.add("t-B", ok=False)
        self.assertIn("needs a rebase worker onto t-A-x", err)
        text = union_text("two B", "two A")
        if main_line:
            text = line_edit(text, main_line + 1, "main A")
        text = line_edit(text, change_line + 1, "change B")
        tip = self.resolve("t-B", "t-A-x", "a.txt", text)
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)
        self.assertIn("docstrings or comments", out)
        self.assertIn("lines 2-3", out)
        return tip, out

    def test_u7a_main_hunk_near_the_change_asks_the_shared_file_question(self):
        """probe-h's case: the docstring conflict kept on both sides, main's other hunk 6 lines from the change's."""
        tip, out = self.conflict(9, 15)
        self.assertIn("still do what it did", out)
        self.assertIn("main 9-9 near change 15-15", out)
        self.assertIn("git diff {} {} -- a.txt (the change)".format(self.ref("t-A-x"), tip), out)

    def test_u7b_main_hunk_far_from_the_change_asks_the_shared_file_question(self):
        """Q-J2-1: a short review for every shared file, even with nothing within 30 lines (REVIEW J3c round 2)."""
        tip, out = self.conflict(60, 150)
        self.assertIn("still do what it did", out)
        self.assertNotIn(" near change ", out)
        self.assertIn("none within 30 lines", out)
        self.assertIn("docstrings or comments", out)

    def test_u7c_every_main_hunk_in_the_conflict_regions_asks_the_doc_only_question_alone(self):
        tip, out = self.conflict(0, 150)
        self.assertIn("docstrings or comments", out)
        self.assertNotIn("still do what it did", out)


# ---- t-086: the J3c limits (RL-J3c-1, RL-J3c-3) and test gaps (RL-J3c-V1..V4) --------------------------------

class T86Limits(UBase):
    """RL-J3c-1: a union file is checked commit by commit; RL-J3c-3: conflict markers are found by an exact marker
    size, so a content line that starts with 7 marker characters is not a marker."""

    def records(self, tid, checked_tip, onto):
        run = pa_hooks.content_git(pa_hooks.git)
        checked = pa_hooks.content_record(run, self.proj, checked_tip, "main", self.ref("main"))
        now = pa_hooks.content_record(run, self.proj, self.tip(tid), onto)
        return run, checked, now

    def two_commits(self):
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("a.txt", (150, "change B"))])
        checked_tip = self.tip("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertIn("needs a rebase worker onto t-A-x", err)
        return checked_tip

    def test_t1_union_file_checked_in_every_commit(self):
        """c1' leaves a.txt line 2 as a third text, c2' brings the union back: the tip is the union, the history is
        not (RL-J3c-1)."""
        checked_tip = self.two_commits()
        wt, onto = self.trees["t-B"], self.ref("t-A-x")
        sh(wt, "git", "checkout", "-q", "-B", "t-B-x", onto)
        write(os.path.join(wt, "a.txt"), line_edit(read(os.path.join(wt, "a.txt")), 2, "two C"))
        sh(wt, "git", "commit", "-q", "-am", "t-B a.txt")
        write(os.path.join(wt, "a.txt"), line_edit(union_text("two B", "two A"), 151, "change B"))
        sh(wt, "git", "commit", "-q", "-am", "t-B a.txt")
        run, checked, now = self.records("t-B", checked_tip, "t-A-x")
        ok, why, unions, shared = pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)
        self.assertFalse(ok, "an intermediate commit that is no union must not pass: {}".format(unions))
        self.assertIn("the commits changed", why)
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 1, out + err)
        self.assertIn(": changed", out)

    def test_t1b_honest_two_commit_rebase_stays_a_union(self):
        checked_tip = self.two_commits()
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two A"))
        run, checked, now = self.records("t-B", checked_tip, "t-A-x")
        ok, why, unions, shared = pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)
        self.assertTrue(ok, why)
        self.assertEqual([(u["path"], u["regions"]) for u in unions], [("a.txt", [[2, 3]])])
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)

    def union_regions(self, main_text, change_text, resolved):
        self.task("t-A", [("a.txt", (2, main_text))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, change_text))])
        checked_tip = self.tip("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertIn("needs a rebase worker onto t-A-x", err)
        self.resolve("t-B", "t-A-x", "a.txt", resolved)
        run, checked, now = self.records("t-B", checked_tip, "t-A-x")
        ok, why, unions, shared = pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)
        self.assertTrue(ok, why)
        return [u["regions"] for u in unions]

    def test_t2_a_content_line_like_a_closing_marker_stays_in_the_region(self):
        """RL-J3c-3: main's side holds a line starting with >>>>>>>: the region is all of both sides, lines 2-4."""
        self.assertEqual(self.union_regions(">>>>>>> fake\ntwo A", "two B", union_text("two B", ">>>>>>> fake\ntwo A")),
                         [[[2, 4]]])

    def test_t2b_a_content_line_like_an_opening_marker_above_opens_nothing(self):
        self.on_main("a.txt", (1, "<<<<<<<< example"))
        self.assertEqual(self.union_regions("two A", "two B", line_edit(union_text("two B", "two A"), 1, "<<<<<<<< example")),
                         [[[2, 3]]])

    def test_t2c_a_content_line_like_a_separator_stays_in_the_region(self):
        self.assertEqual(self.union_regions("two A", "=======\ntwo B", union_text("=======\ntwo B", "two A")),
                         [[[2, 4]]])

    def test_v4_a_conflict_only_the_histogram_diff_finds(self):
        """RL-J3c-V4 (D-J3c-2): myers places this conflict elsewhere; the rebase's (histogram) union is found only by
        UNION_ALGORITHMS' histogram entry."""
        self.on_main("c.txt", "one\n{\none\n}\n")
        self.task("t-A", [("c.txt", "one\n}\n{\none\n")])
        self.add("t-A")
        self.task("t-B", [("c.txt", "one\none\n{\none\n}\n")])
        checked_tip = self.tip("t-B")
        code, out, err = self.add("t-B", ok=False)
        self.assertIn("needs a rebase worker onto t-A-x", err)
        self.resolve("t-B", "t-A-x", "c.txt", "one\none\n{\none\n}\n{\none\n")
        run, checked, now = self.records("t-B", checked_tip, "t-A-x")
        ok, why, unions, shared = pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)
        self.assertTrue(ok, why)
        saved = pa_hooks.UNION_ALGORITHMS
        pa_hooks.UNION_ALGORITHMS = ((),)
        try:
            self.assertFalse(pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)[0],
                             "myers alone does not find this union")
        finally:
            pa_hooks.UNION_ALGORITHMS = saved


class T86TipLine(unittest.TestCase):
    def test_v1_tip_line_shifts_by_insertions_and_rewrites(self):
        """RL-J3c-V1 (M6): -U0 hunks new base -> tip: 3 lines inserted after line 1, lines 5-6 rewritten as 3."""
        hunks = [{"old": (1, 0), "new": (2, 3)}, {"old": (5, 2), "new": (8, 3)}]
        got = {n: pa_queue.tip_line(n, hunks) for n in (1, 2, 4, 5, 6, 7, 10)}
        self.assertEqual(got, {1: 1, 2: 5, 4: 7, 5: None, 6: None, 7: 11, 10: 14})
        self.assertEqual(pa_queue.tip_line(3, [{"old": (3, 0), "new": (4, 2)}]), 3, "an insertion after the line")

    def test_v1b_region_of(self):
        regions = [[2, 3], [10, 12]]
        self.assertEqual(pa_queue.region_of(5, 7, [[1, 4], [5, 8]]), 1)
        self.assertEqual(pa_queue.region_of(10, 12, regions), 1)
        self.assertIsNone(pa_queue.region_of(3, 10, regions), "across two regions")
        self.assertIsNone(pa_queue.region_of(None, 3, regions))
        self.assertIsNone(pa_queue.region_of(2, None, regions))


class T86HeldApproval(UBase):
    """RL-J3c-V2, V3: what keeps a held approval held. U3's setUp: t-B left on a restack conflict, its approval
    resumable."""

    def setUp(self):
        super().setUp()
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("fb.txt", "b\n")])
        self.add("t-B")
        self.set_entries(lambda r: r["entries"][1].update(approval=dict(APPROVAL)))
        self.on_main("a.txt", (2, "two M"))
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual([e["task"] for e in self.entries()], ["t-A"])

    def test_v2_must_fix_review_written_before_add_keeps_the_approval_held(self):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two M"))
        self.review("t-B", verdict="must fix (1)")
        self.gate("t-B")
        self.add("t-B")
        e = self.entry("t-B")
        self.assertIsNone(e["approval"])
        self.assertEqual(e["heldApproval"]["approval"]["card"], "d-q1")

    def fake_review(self, about):
        """A passing reviews.jsonl line for t-B's tip that answered another question (or none)."""
        tip = self.tip("t-B")
        self.add_worker("t-B", "t-Bs", "reviewer")
        line = {"kind": "short-review", "at": pa.now(), "task": "t-B", "job": None, "repo": self.proj,
                "common": self.qrepo()["common"], "branch": "t-B-x", "tip": tip,
                "tree": sh(self.proj, "git", "rev-parse", tip + "^{tree}"), "file": "SHORT-REVIEW-t-B-1.md",
                "worker": "t-Bs", "started": pa.now(), "ended": pa.now(), "seconds": 1.0, "verdict": "pass"}
        if about:
            line["about"] = about
        path = os.path.join(self.dir, "content", "reviews.jsonl")
        with open(path, "a") as f:
            f.write(json.dumps(line) + "\n")
        self.assertEqual(pa_hooks.review_runs(self.dir)[-1]["tip"], tip)

    def held_with(self, about):
        self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two M"))
        self.gate("t-B")
        self.add("t-B")
        self.assertIsNotNone(self.entry("t-B")["heldApproval"])
        self.fake_review(about)
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("a short review is needed", out)
        self.queue("refresh", "--repo", self.proj)
        e = self.entry("t-B")
        self.assertIsNone(e["approval"])
        self.assertEqual(e["heldApproval"]["approval"]["card"], "d-q1")

    def test_v3_a_moved_kind_review_does_not_count_for_a_union(self):
        self.held_with("moved")

    def test_v3b_a_review_with_no_about_does_not_count_for_a_union(self):
        self.held_with(None)


# ---- t-116: the union checks' limits from t-086 (REVIEW findings 1-2) ------------------------------------------

class T116Union(UBase):
    """t-086 finding 1: each commit's union regions go to the short reviewer; finding 2: a commit whose clean replay
    gives other -U0 hunks (a diff realignment) is accepted when the three-way merge equals its blob, never otherwise."""

    records = T86Limits.records

    def manual(self, onto, texts):
        """t-B-x rebuilt by hand on onto: one commit per text of a.txt (message 't-B a.txt', as the checked ones)."""
        wt = self.trees["t-B"]
        sh(wt, "git", "checkout", "-q", "-B", "t-B-x", onto)
        shas = []
        for text in texts:
            write(os.path.join(wt, "a.txt"), text)
            sh(wt, "git", "commit", "-q", "-am", "t-B a.txt")
            shas.append(self.tip("t-B"))
        return shas

    def handoff(self, out):
        """The handoff lines of verify's output: from 'a short review is needed' to 'the file has'."""
        lines = out.splitlines()
        first = next(i for i, l in enumerate(lines) if "a short review is needed" in l)
        last = next(i for i in range(first, len(lines)) if lines[i].startswith("  the file has"))
        return lines[first:last + 1]

    def test_t1_a_commits_union_edited_away_later_is_listed(self):
        """c1 changes line 2, c2 edits it again: c1' keeps both sides (lines 2-3 of c1'), c2' edits B's line; the tip's
        union shows c2's text, so c1's regions are listed for the reviewer, by commit (t-086 finding 1)."""
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("a.txt", (2, "two B2"))])
        checked_tip = self.tip("t-B")
        self.assertIn("needs a rebase worker onto t-A-x", self.add("t-B", ok=False)[2])
        c1, c2 = self.manual(self.ref("t-A-x"), [union_text("two B", "two A"), union_text("two B2", "two A")])
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)
        self.assertIn("  a.txt in commit {}: conflict regions at lines 2-3 of {}:a.txt (checked first)".format(c1, c1), out)
        run, checked, now = self.records("t-B", checked_tip, "t-A-x")
        ok, why, unions, shared, commits = pa_hooks.union_check(run, pa_hooks.git, self.proj, checked, now)
        self.assertTrue(ok, why)
        self.assertEqual([(u["path"], u["regions"]) for u in unions], [("a.txt", [[2, 3]])])
        blob = sh(self.proj, "git", "rev-parse", c1 + ":a.txt")
        self.assertEqual(commits, [{"commit": c1, "path": "a.txt", "blob": blob, "regions": [[2, 3]], "order": "checked first"}])
        self.assertEqual(pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now), (ok, why, unions, shared))
        self.gate("t-B")
        self.add("t-B")
        need = self.entry("t-B")["needs"]["shortReview"]
        self.assertEqual(need["kind"], "doc-only")
        self.assertEqual(need["commitUnions"], [{"commit": c1, "path": "a.txt", "regions": [[2, 3]], "order": "checked first"}])

    def test_t1b_a_one_commit_union_keeps_the_handoff(self):
        """The tip's own union is not listed twice: the handoff is the one before t-116, line for line."""
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B"))])
        checked_tip = self.tip("t-B")
        self.assertIn("needs a rebase worker onto t-A-x", self.add("t-B", ok=False)[2])
        tip = self.resolve("t-B", "t-A-x", "a.txt", union_text("two B", "two A"))
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        onto = self.ref("t-A-x")
        self.assertEqual(self.handoff(out), [
            "t-B: a short review is needed (doc-only: a conflict kept on both sides, d-166): a fresh reviewer writes "
            "evidence/t-B/SHORT-REVIEW-t-B-1.md",
            "  a.txt: conflict regions at lines 2-3 of {}:a.txt (checked first); git diff {} {} -- a.txt (what the "
            "resolution added to the checked change)".format(tip, checked_tip, tip),
            "  question: " + pa_queue.DOC_QUESTION + "; then 'Verdict: pass' or 'Verdict: must fix (<n>)'.",
            "  a.txt: git diff {} {} -- a.txt (the base's change); git diff {} {} -- a.txt (the change); none within 30 "
            "lines".format(self.ref("main"), onto, onto, tip),
            "  the file has the lines Start: <UTC time>, End: <UTC time>, Reviewer: <its address>, Checked: {}, and its "
            "Verdict: line".format(tip)])
        self.assertNotIn("in commit", out)

    def same_change(self):
        """main (t-A) changes line 2 and line 50; t-B's c1 changes line 2 (a conflict), its c2 makes main's line-50
        change too and changes line 100. A rebase replays c2 cleanly, without line 50: other -U0 hunks."""
        self.task("t-A", [("a.txt", line_edit(line_edit(LINES, 2, "two A"), 50, "fifty M"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("a.txt", line_edit(line_edit(line_edit(LINES, 2, "two B"), 50, "fifty M"),
                                                                       100, "hundred B"))])
        checked_tip = self.tip("t-B")
        self.assertIn("needs a rebase worker onto t-A-x", self.add("t-B", ok=False)[2])
        return checked_tip

    def test_t2_a_realigned_clean_replay_is_a_union(self):
        checked_tip = self.same_change()
        tip = self.resolve("t-B", "t-A-x", "a.txt", line_edit(union_text("two B", "two A"), 51, "fifty M"))
        self.assertEqual(read(os.path.join(self.trees["t-B"], "a.txt")),
                         line_edit(line_edit(union_text("two B", "two A"), 51, "fifty M"), 101, "hundred B"))
        run, checked, now = self.records("t-B", checked_tip, "t-A-x")
        c2, c2n = checked["commits"][1], now["commits"][1]
        x = pa_hooks.raw_files(run, self.proj, c2["sha"] + "^", c2["sha"])[0]
        y = pa_hooks.raw_files(run, self.proj, c2n["sha"] + "^", c2n["sha"])[0]
        self.assertFalse(pa_hooks.same_lines(run, self.proj, x, y), "the replay's hunks differ")
        ok, why, unions, shared = pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)
        self.assertTrue(ok, why)
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)
        self.assertIn("docstrings or comments", out)
        self.assertEqual(self.journal("verify")[-1]["result"], "union")
        self.assertEqual(tip, self.tip("t-B"))

    def test_t2b_a_clean_replay_that_is_not_the_new_blob_is_refused(self):
        """c2' adds line 120 'X' that c2 never had, c3' takes it out again (c3 changes line 150): the tip is the
        union, but c2' and c3' are not their merges."""
        self.task("t-A", [("a.txt", (2, "two A"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("a.txt", (100, "hundred B")), ("a.txt", (150, "one-fifty B"))])
        checked_tip = self.tip("t-B")
        self.assertIn("needs a rebase worker onto t-A-x", self.add("t-B", ok=False)[2])
        u = union_text("two B", "two A")
        self.manual(self.ref("t-A-x"), [u, line_edit(line_edit(u, 101, "hundred B"), 121, "X"),
                                        line_edit(line_edit(u, 101, "hundred B"), 151, "one-fifty B")])
        run, checked, now = self.records("t-B", checked_tip, "t-A-x")
        ok, why, unions, shared = pa_hooks.union_only(run, pa_hooks.git, self.proj, checked, now)
        self.assertFalse(ok, "a replay with a line of its own must not pass")
        self.assertIn("the commits changed (a.txt)", why)
        code, out, err = self.verify("t-B")
        self.assertEqual(code, 1, out + err)
        self.assertIn(": changed", out)

    def test_t2c_a_replay_with_a_conflict_is_refused(self):
        """c2 changes line 50 to 'fifty B' where main has 'fifty M': its replay conflicts. A c2' that is that merge's
        output with its markers, as a worker might commit it, is no replay; nor one on the same parent or another mode.
        (replay_of's exit-0 test is defence only: its markers name a mktemp file, so no blob can equal them.)"""
        self.task("t-A", [("a.txt", line_edit(line_edit(LINES, 2, "two A"), 50, "fifty M"))])
        self.add("t-A")
        self.task("t-B", [("a.txt", (2, "two B")), ("a.txt", (50, "fifty B"))])
        checked_tip = self.tip("t-B")
        self.assertIn("needs a rebase worker onto t-A-x", self.add("t-B", ok=False)[2])
        c1, = self.manual(self.ref("t-A-x"), [line_edit(union_text("two B", "two A"), 51, "fifty M")])
        run, checked, _now = self.records("t-B", checked_tip, "t-A-x")
        c2 = checked["commits"][1]["sha"]
        x = pa_hooks.raw_files(run, self.proj, c2 + "^", c2)[0]
        folder = os.path.join(self.tmp, "replay")
        os.makedirs(folder)
        for name, rev in (("ours", c2 + ":a.txt"), ("base", c2 + "^:a.txt"), ("theirs", c1 + ":a.txt")):
            write(os.path.join(folder, name), sh(self.proj, "git", "show", rev) + "\n")
        r = subprocess.run(["git", "merge-file", "-q", "ours", "base", "theirs"], cwd=folder)
        self.assertEqual(r.returncode, 1, "the replay conflicts")
        blob = sh(self.proj, "git", "hash-object", "-w", os.path.join(folder, "ours"))
        y = {"path": "a.txt", "status": "M", "baseMode": "100644", "tipMode": "100644",
             "baseBlob": sh(self.proj, "git", "rev-parse", c1 + ":a.txt"), "tipBlob": blob}
        common = pa_hooks.common_dir(run, self.proj)[1]
        self.assertFalse(pa_hooks.replay_of(pa_hooks.git, common, x, y), "a merge with a conflict is no replay")
        self.assertFalse(pa_hooks.replay_of(pa_hooks.git, common, x, dict(y, baseBlob=x["baseBlob"])), "the same parent")
        self.assertFalse(pa_hooks.replay_of(pa_hooks.git, common, x, dict(y, tipMode="120000")), "another mode")


# ---- t-176: a short review of a branch rebased outside the queue counts ------------------------------------

class O176Base(UBase):
    """t-176: helpers for a task t-B checked on main and rebased by hand (outside the queue)."""

    FILE = "SHORT-REVIEW-t-B-1.md"

    def rebase_outside(self, onto="main"):
        sh(self.trees["t-B"], "git", "rebase", "-q", onto)
        self.assertNotEqual(self.tip("t-B"), self.checked_tip)
        return self.tip("t-B")

    def reviews(self):
        p = os.path.join(self.dir, "content", "reviews.jsonl")
        return [json.loads(l) for l in read(p).splitlines()] if os.path.exists(p) else []

    def write_review(self, tip=None, reviewer="t-Bs", role="reviewer", started=None, name=None, ledger=True, **kw):
        if ledger:
            self.add_worker("t-B", reviewer, role, started=started)
        write(os.path.join(self.evidence("t-B"), name or self.FILE), review_text(tip or self.tip("t-B"), reviewer, **kw))

    def committed(self, sha):
        return pa_hooks.iso_at(int(sh(self.proj, "git", "show", "-s", "--format=%ct", sha)))

    def verify(self, tid="t-B"):
        return self.queue("verify", tid, "--repo", self.proj)

    def not_recorded(self, word):
        code, out, err = self.verify()
        self.assertEqual(code, 1, out + err)
        self.assertIn("{} not recorded".format(self.FILE), out)
        self.assertIn(word, out)
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.gate("t-B")[0], 1)
        return out


class O176Outside(O176Base):
    """t-B is checked on main, main moves (a.txt line 30), and t-B is rebased onto main by hand (outside the queue):
    its change lines only moved. pa-queue verify names the short review and, once a fresh reviewer wrote it, records
    it; then pa-gate passes and pa-queue add joins with no recheck."""

    def setUp(self):
        super().setUp()
        self.task("t-B", [("a.txt", (100, "hundred"))])
        self.checked_tip = self.tip("t-B")
        self.on_main("a.txt", (30, "thirty"))

    def test_t1_outside_review_is_recorded_then_gate_and_add(self):
        tip = self.rebase_outside()
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("a short review is needed", out)
        self.write_review()
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn(": moved", out)
        self.assertIn("short review {} recorded (pass)".format(self.FILE), out)
        self.assertIn("pa-gate t-B", out)
        lines = self.reviews()
        self.assertEqual(len(lines), 1, lines)
        r = lines[0]
        self.assertEqual((r["kind"], r["task"], r["job"], r["tip"], r["verdict"], r["worker"], r["about"], r["source"], r["file"]),
                         ("short-review", "t-B", None, tip, "pass", "t-Bs", "moved", "verify", self.FILE))
        self.assertEqual(r["tree"], sh(self.proj, "git", "rev-parse", tip + "^{tree}"))  # H7: the tool records tree(tip)
        self.assertEqual(r["common"], os.path.realpath(os.path.join(self.proj, ".git")))
        for k in ("started", "ended", "seconds", "fileSha256", "branch", "repo"):
            self.assertIn(k, r)
        ev = self.journal("review")
        self.assertEqual(len(ev), 1, ev)
        self.assertEqual((ev[0]["task"], ev[0]["file"], ev[0]["verdict"], ev[0]["worker"], ev[0]["outside"]),
                         ("t-B", self.FILE, "pass", "t-Bs", True))
        for k in ("started", "ended", "seconds"):
            self.assertIn(k, ev[0])
        result = pa_hooks.evaluate_gate(self.dir, self.ledger_task("t-B"), "review")
        self.assertTrue(result["passed"], result)
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 0, out)
        self.assertIn("short review", out)
        self.add("t-B")
        e = self.entry("t-B")
        self.assertEqual((e["onto"], e["tip"], e["rebases"], e["state"]), ("main", tip, [], "checking"))
        self.assertEqual(e["needs"]["shortReview"]["file"], self.FILE)
        code, out, _ = self.queue("show", "--repo", self.proj)
        self.assertIn("carry-over: suite\n", out)
        self.assertNotIn("waiting for its short review", out)
        self.assertEqual(len(self.reviews()), 1)

    def test_t2_waiting_before_the_file(self):
        self.rebase_outside()
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn(": moved", out)
        self.assertIn("waiting for its short review ({})".format(self.FILE), out)
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.journal("review"), [])

    def test_t3_the_build_worker_is_an_author(self):
        self.rebase_outside()
        self.write_review(reviewer="t-Bb", ledger=False)
        self.not_recorded("is an author of the task")

    def test_t3b_a_design_worker_is_an_author(self):
        self.rebase_outside()
        self.write_review(reviewer="t-Bd", role="design")
        self.not_recorded("is an author of the task")

    def test_t4_not_a_worker_of_the_task(self):
        self.rebase_outside()
        for who in ("zz9", "t0"):
            with self.subTest(who):
                self.write_review(reviewer=who, ledger=False)
                self.not_recorded("is not a reviewer of the task started after the rebase")

    def test_t5_ledger_reviewer_started_before_the_commit(self):
        self.rebase_outside()
        self.write_review(reviewer="t-Br", ledger=False)  # the fixture's reviewer, started in 2000
        self.not_recorded("is not a reviewer of the task started after the rebase")

    def test_t6_file_start_before_the_commit(self):
        tip = self.rebase_outside()
        self.write_review(start="2000-01-03T00:00:00Z")
        out = self.not_recorded("its Start: is before HEAD {} was committed".format(tip[:7]))
        self.assertNotIn("Start: and End:", out)

    def test_t7_checked_names_the_old_tip(self):
        self.rebase_outside()
        self.write_review(tip=self.checked_tip)
        self.not_recorded("its Checked: line must name the tip")

    def test_t7b_recorded_then_a_new_tip(self):
        t1 = self.rebase_outside()
        self.write_review()
        self.assertEqual(self.verify()[0], 0)
        self.assertEqual(self.gate("t-B")[0], 0)
        self.on_main("b.txt", "bee\n")
        sh(self.trees["t-B"], "git", "rebase", "-q", "main")
        t2 = self.tip("t-B")
        self.assertNotEqual(t1, t2)
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn(": moved", out)
        self.assertIn("waiting for its short review (SHORT-REVIEW-t-B-2.md)", out)  # a new tip needs a new review
        self.assertEqual([r["tip"] for r in self.reviews()], [t1])
        self.assertEqual(self.gate("t-B")[0], 1)

    def test_t8_must_fix_is_recorded_and_stands(self):
        self.rebase_outside()
        self.write_review(verdict="must fix (2)")
        code, out, err = self.verify()
        self.assertEqual(code, 1, out + err)
        self.assertIn("t-B: short review {} must fix: the branch needs the R8 check (a check worker and "
                      "pa-full-suite)".format(self.FILE), out)
        self.assertEqual([r["verdict"] for r in self.reviews()], ["must fix"])
        self.assertEqual(self.gate("t-B")[0], 1)
        code, out, err = self.add("t-B", ok=False)
        self.assertEqual(code, 1, out + err)
        self.assertIn("gate", err)
        self.write_review(reviewer="t-Bs2")  # a pass written after, at the same tip
        code, out, err = self.verify()
        self.assertEqual(code, 1, out + err)
        self.assertIn("must fix", out)
        self.assertEqual([r["verdict"] for r in self.reviews()], ["must fix"])
        self.assertEqual(self.gate("t-B")[0], 1)

    def test_t9_no_verdict_line(self):
        self.rebase_outside()
        for what, verdict in (("none", None), ("passed", "passed")):
            with self.subTest(what):
                self.write_review(verdict=verdict)
                self.not_recorded("it has no Verdict: line")

    def test_t11_changed_records_nothing(self):
        self.rebase_outside()
        self.change("t-B", "c.txt", "c\n")
        self.write_review()
        code, out, err = self.verify()
        self.assertEqual(code, 1, out + err)
        self.assertIn(": changed", out)
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.journal("review"), [])

    def test_t11b_stale_records_nothing(self):
        self.write_review(tip=self.checked_tip)  # not rebased: it does not sit on main's tip
        code, out, err = self.verify()
        self.assertEqual(code, 1, out + err)
        self.assertIn(": stale", out)
        self.assertEqual(self.reviews(), [])

    def test_t12_recorded_once(self):
        self.rebase_outside()
        self.write_review()
        self.assertEqual(self.verify()[0], 0)
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn("recorded (pass)", out)
        self.assertEqual(len(self.reviews()), 1)
        self.assertEqual(len(self.journal("review")), 1)
        self.gate("t-B")
        self.add("t-B")
        self.suite("t-B", 0)
        code, out, err = self.queue("refresh", "--repo", self.proj, "--no-merge")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(self.reviews()), 1)
        self.assertEqual(self.entry("t-B")["state"], "passed")

    def test_t12b_a_line_of_another_job_does_not_skip(self):
        tip = self.rebase_outside()
        other = {"kind": "short-review", "task": "t-B", "job": "j9", "common": os.path.realpath(os.path.join(self.proj, ".git")),
                 "tip": tip, "tree": "0" * 40, "file": "SHORT-REVIEW-t-B-j9-1.md", "verdict": "must fix", "about": "moved",
                 "source": "verify", "worker": "t-Bs", "started": pa.now()}
        os.makedirs(os.path.join(self.dir, "content"), exist_ok=True)
        with open(os.path.join(self.dir, "content", "reviews.jsonl"), "a") as f:
            f.write(json.dumps(other) + "\n")
        self.write_review()
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertEqual([(r["job"], r["verdict"]) for r in self.reviews()], [("j9", "must fix"), (None, "pass")])

    def test_t13_queue_ahead_verify_against_main_then_add_rebases(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        old = self.rebase_outside()
        self.write_review()
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn("t-B at {} on main: moved".format(old[:7]), out)
        self.assertIn("add will rebase it onto t-A-x (a new short review is asked then)", out)
        self.assertEqual([r["tip"] for r in self.reviews()], [old])
        self.assertEqual(self.gate("t-B")[0], 0)
        code, out, err = self.add("t-B")
        e = self.entry("t-B")
        new = self.tip("t-B")
        self.assertNotEqual(new, old)
        self.assertEqual((e["onto"], e["rebases"][-1]["result"]), ("t-A-x", "moved"))
        need = e["needs"]["shortReview"]
        self.assertEqual(need["tip"], new)
        self.assertNotEqual(need["file"], self.FILE)  # the outside file is not asked again for another tip
        self.assertIn(need["file"], out)
        self.assertEqual(self.gate("t-B")[0], 1)
        code, out, err = self.queue("show", "--repo", self.proj)
        self.assertIn("needed: " + need["file"], out)
        self.queue("refresh", "--repo", self.proj, "--no-merge")
        self.assertEqual([r["tip"] for r in self.reviews()], [old])

    def test_t13b_branch_on_the_last_entry_keeps_todays_decision(self):
        """A branch put on the queue's last entry by hand (the gate compares it against main there): verify decides
        against that entry as before and records nothing (the queue records it after add)."""
        self.task("t-A", [("fa.txt", "a\n")])
        self.add("t-A")
        self.rebase_outside("t-A-x")
        self.write_review()
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn("on t-A-x: moved", out)
        self.assertEqual(self.reviews(), [])

    def test_t14_add_since_is_the_commit_time(self):
        os.environ["GIT_COMMITTER_DATE"] = "2001-01-01T00:00:00Z"  # not now(): the two can never meet by the clock
        try:
            tip = self.rebase_outside()
        finally:
            os.environ.pop("GIT_COMMITTER_DATE", None)
        self.assertEqual(self.committed(tip), "2001-01-01T00:00:00Z")
        self.write_review()
        self.verify()
        self.gate("t-B")
        self.add("t-B")
        self.assertEqual(self.entry("t-B")["needs"]["shortReview"]["since"], self.committed(tip))

    def test_t15_gate_names_the_written_file(self):
        self.rebase_outside()
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("a short review is needed", out)
        self.assertNotIn("is written", out)
        self.write_review()
        before = snapshot(os.path.join(self.dir, "content"))
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 1, out)
        self.assertIn("{} is written: pa-queue verify t-B records it".format(self.FILE), out)
        self.assertEqual({k: v for k, v in snapshot(os.path.join(self.dir, "content")).items() if "reviews" in k},
                         {k: v for k, v in before.items() if "reviews" in k})
        self.assertEqual(self.reviews(), [])

    def test_t16_a_worker_shell_cannot_record(self):
        self.rebase_outside()
        self.write_review()
        inside = os.path.join(self.tmp, "w")
        dump({"task": "t-B", "space": SPACE}, os.path.join(inside, ".claude", "pa-task.json"))
        os.chdir(inside)
        try:
            code, out, err = self.verify()
        finally:
            os.chdir(self.tmp)
        self.assertEqual(code, 1, out + err)
        self.assertIn("worker", err)
        os.environ["HC_TERMINAL_ID"] = "t-Bs"
        try:
            code, out, err = self.verify()
        finally:
            os.environ.pop("HC_TERMINAL_ID", None)
        self.assertEqual(code, 1, out + err)
        self.assertIn("worker", err)
        self.assertEqual(self.reviews(), [])



class O176Union(O176Base):
    """t-B changes a.txt line 2, main changes it too; a rebase worker onto main (outside the queue) keeps both."""

    def setUp(self):
        super().setUp()
        self.task("t-B", [("a.txt", (2, "two B"))])
        self.checked_tip = self.tip("t-B")
        self.on_main("a.txt", (2, "two M"))

    def test_t10_union_outside_records_a_doc_only_review(self):
        tip = self.resolve("t-B", "main", "a.txt", union_text("two B", "two M"))
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn(": union", out)
        self.assertIn("waiting for its short review ({})".format(self.FILE), out)
        self.write_review()
        code, out, err = self.verify()
        self.assertEqual(code, 0, out + err)
        self.assertIn("recorded (pass)", out)
        self.assertEqual([(r["about"], r["tip"], r["source"]) for r in self.reviews()], [("doc-only", tip, "verify")])
        code, out, _ = self.gate("t-B")
        self.assertEqual(code, 0, out)
        self.assertIn("doc-only short review", out)
        self.add("t-B")
        self.assertEqual(self.entry("t-B")["needs"]["shortReview"]["kind"], "doc-only")
        self.assertEqual(len(self.reviews()), 1)


if __name__ == "__main__":
    unittest.main()

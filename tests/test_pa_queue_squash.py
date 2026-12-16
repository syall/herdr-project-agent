"""pa-queue merge squashes an entry into one described commit before the fast-forward, and the gate counts that one
commit as the checked content (spec-rules R15, option A of card d-329).

Run: python3 -m unittest -v tests/test_pa_queue_squash.py
Every case runs in scratch repositories and a fake space (tests/queue_fixtures.py); the only remote is a bare
repository under the temp folder. No real space, queue.json, push card or push.
"""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from queue_fixtures import *  # noqa: F401,F403
from queue_fixtures import setUpModule, tearDownModule  # noqa: F401
from test_pa_queue_merge import MBase, ALL, review_file  # noqa: E402
from test_pa_merge_push import Base, Standing, RULE  # noqa: E402

MESSAGE = "t-A: two files in one change\n\nWhat changed and why. Task t-A. Checks: verify pass, review pass.\n"


class SBase(MBase):
    def two_commits(self, tid="t-A", files=("fa.txt", "fa2.txt"), start="main"):
        """A task with one commit per file, queued and gated; COMMIT.md holds MESSAGE; its tip."""
        self.task(tid, [(f, tid + " " + f + "\n") for f in files], start=start)
        self.commit_message(tid, MESSAGE)
        self.add(tid)
        self.assertEqual(self.gate(tid)[0], 0, tid)
        return self.tip(tid)

    def commit_message(self, tid, text, name="COMMIT.md"):
        write(os.path.join(self.evidence(tid), name), text)

    def own(self, a, b):
        return sh(self.proj, "git", "rev-list", "{}..{}".format(a, b)).split()

    def tree(self, sha):
        return sh(self.proj, "git", "rev-parse", sha + "^{tree}")

    def body(self, sha):
        return sh(self.proj, "git", "log", "-1", "--format=%B", sha).strip()

    def gate_file(self, tid, name="GATE.json"):
        return pa.read_json(os.path.join(self.evidence(tid), name))

    def stored(self, tid):
        data = pa.read_json(os.path.join(self.dir, "content", tid + ".json")) or {}
        return data.get("records") or []


class S1TwoCommits(SBase):
    def test_s1_two_commits_merge_as_one_described_commit(self):
        tip = self.two_commits()
        self.passed("t-A")
        self.approve()
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A"], out + err)
        main = self.ref("main")
        self.assertNotEqual(main, tip)
        self.assertEqual(self.own(self.m0, main), [main])
        self.assertEqual(sh(self.proj, "git", "rev-parse", main + "^"), self.m0)
        self.assertEqual(self.tree(main), self.tree(tip))
        self.assertEqual(self.body(main), MESSAGE.strip())
        self.assertEqual(sh(self.proj, "git", "log", "-1", "--format=%an <%ae>", main), "t <t@example.invalid>")
        self.assertEqual(self.ref("t-A-x"), main)
        m = self.qrepo()["merged"][-1]
        self.assertEqual((m["tip"], m["to"], m["from"], m["commits"]), (main, main, self.m0, 1))
        sq = self.journal("squash")
        self.assertEqual([(l["task"], l["from"], l["to"], l["commits"]) for l in sq], [("t-A", tip, main, 2)])
        pins = [c["commit"] for c in self.gate_file("t-A")["commits"]]
        self.assertEqual(pins, [main])
        self.assertTrue(self.gate_file("t-A")["passed"])
        rec = [r for r in self.stored("t-A") if r.get("source") == "squash"]
        self.assertEqual([(r["commit"], r["squash"], r["base"]) for r in rec], [(tip, main, self.m0)])
        # the gate still passes with HEAD on main (the push tool's own gate run)
        code, out, _err = self.gate("t-A")
        self.assertEqual(code, 0, out)
        self.assertIn("squashes", out)

    def test_s1b_the_push_card_opens_on_the_squash(self):
        self.allow()
        self.two_commits()
        self.passed("t-A")
        self.approve()
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertRegex(out, r"push card \S+ opened")
        self.assertNotIn("push card not opened", out)

    def test_s1c_the_squash_sits_on_the_main_it_merges_onto(self):
        self.on_main("b.txt", "b2\n")  # main moved before the add: the entry is rebased onto it
        tip = self.two_commits()
        self.passed("t-A")
        self.approve()
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        main = self.ref("main")
        self.assertEqual(len(self.own(self.m0, main)), 2)
        self.assertEqual(self.tree(main), self.tree(tip))


class S2OneCommit(SBase):
    def test_s2a_one_commit_with_the_message_merges_as_it_is(self):
        tip = self.joined("t-A", "fa.txt")
        self.passed("t-A")
        self.approve()
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.ref("main"), tip)
        self.assertEqual(self.journal("squash"), [])

    def test_s2b_one_commit_with_another_message_is_rewritten(self):
        self.task("t-A", [("fa.txt", "a\n")])
        self.commit_message("t-A", MESSAGE)
        self.add("t-A")
        self.assertEqual(self.gate("t-A")[0], 0)
        tip = self.tip("t-A")
        self.passed("t-A")
        self.approve()
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        main = self.ref("main")
        self.assertNotEqual(main, tip)
        self.assertEqual(self.own(self.m0, main), [main])
        self.assertEqual(self.tree(main), self.tree(tip))
        self.assertEqual(self.body(main), MESSAGE.strip())


class S3MergeCommit(SBase):
    def test_s3_a_merge_commit_inside_is_never_queued(self):
        wt = self.task("t-A", [("fa.txt", "a\n")], gate=False)
        sh(self.proj, "git", "branch", "side", self.m0)
        side = os.path.join(self.tmp, "wt-side")
        sh(self.proj, "git", "worktree", "add", "-q", side, "side")
        write(os.path.join(side, "fs.txt"), "s\n")
        sh(side, "git", "add", "fs.txt")
        sh(side, "git", "commit", "-q", "-m", "side")
        sh(wt, "git", "merge", "-q", "--no-ff", "--no-edit", "side")
        self.checked("t-A")
        code, out, _err = self.gate("t-A")
        self.assertNotEqual(code, 0, out)
        self.assertIn("merge commit", out)
        code, out, err = self.add("t-A", ok=False)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.ref("main"), self.m0)


class S4Message(SBase):
    def test_s4_a_missing_or_empty_message_merges_nothing(self):
        tip = self.two_commits()
        self.passed("t-A")
        self.approve()
        for text in (None, "", " \n\t\n"):
            with self.subTest(text=text):
                path = os.path.join(self.evidence("t-A"), "COMMIT.md")
                if text is None:
                    os.remove(path)
                else:
                    write(path, text)
                code, out, err = self.merge()
                self.assertEqual(code, 0, out + err)
                self.assertIn("stopped at t-A: no commit message: COMMIT.md is missing or empty", out)
                self.assertEqual(self.ref("main"), self.m0)
                self.assertEqual(self.ref("t-A-x"), tip)
                self.assertFalse(self.approval("t-A").get("void"))
                self.assertEqual(self.journal("squash"), [])
        self.commit_message("t-A", MESSAGE)
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A"], out)
        self.assertEqual(self.body(self.ref("main")), MESSAGE.strip())


class S5Stacked(SBase):
    def test_s5_a_stacked_entry_squashes_after_the_one_below_merged_and_it_was_restacked(self):
        a = self.two_commits()
        self.task("t-B", [("fb.txt", "b\n"), ("fb2.txt", "b2\n")])
        self.commit_message("t-B", MESSAGE.replace("t-A", "t-B"))
        self.add("t-B")
        self.assertEqual(self.gate("t-B")[0], 0)
        self.passed("t-A", "t-B")
        self.approve()
        b = self.tip("t-B")
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A"], out)
        sa = self.ref("main")
        self.assertEqual(self.tree(sa), self.tree(a))
        self.assertIn("stopped at t-B", out)
        self.assertIn("restack", out)
        self.assertEqual(self.ref("t-B-x"), b)  # never squashed while it does not sit on main
        self.assertFalse(self.approval("t-B").get("void"))
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.gate("t-B")[0], 0)
        self.passed("t-B")
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A", "t-B"], out)
        main = self.ref("main")
        self.assertEqual(self.own(sa, main), [main])
        self.assertEqual(self.tree(main), self.tree(b))
        self.assertEqual(self.body(main), MESSAGE.replace("t-A", "t-B").strip())


class S6CommitAfterGate(SBase):
    def test_s6_a_commit_after_the_gate_is_refused_before_any_squash(self):
        self.two_commits()
        self.passed("t-A")
        self.approve()
        late = self.change("t-A", "fa3.txt", "late\n")
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertIn("a commit after the check", out)
        self.assertEqual(self.ref("main"), self.m0)
        self.assertEqual(self.ref("t-A-x"), late)
        self.assertEqual(self.journal("squash"), [])
        self.assertTrue(self.approval("t-A").get("void"))


class S7Tree(SBase):
    """The gate's squash rule: one commit, on the stored record's base, with T's change digest and tree."""

    def setUp(self):
        super().setUp()
        self.t = self.two_commits()
        self.wt = self.trees["t-A"]

    def move_to(self, sha):
        sh(self.wt, "git", "update-ref", "refs/heads/t-A-x", sha)

    def commit_tree(self, tree, parent, message="squash"):
        return sh(self.proj, "git", "commit-tree", tree, "-p", parent, "-m", message)

    def name_squash(self, new, base=None):
        record = pa_hooks.content_record(pa_hooks.git, self.proj, self.t, "main", base or self.m0)
        self.assertNotIn("error", record)
        pa_hooks.store_records(self.dir, "t-A", [dict(record, source="squash", squash=new, by="test")])

    def gate_says(self):
        code, out, _err = self.gate("t-A")
        return code, out

    def test_s7a_no_record_naming_the_squash_fails(self):
        self.move_to(self.commit_tree(self.tree(self.t), self.m0))
        code, out = self.gate_says()
        self.assertNotEqual(code, 0, out)
        self.assertIn("2 commits checked, 1 now", out)

    def test_s7b_the_named_squash_passes(self):
        new = self.commit_tree(self.tree(self.t), self.m0)
        self.name_squash(new)
        self.move_to(new)
        code, out = self.gate_says()
        self.assertEqual(code, 0, out)
        self.assertIn("squashes " + self.t[:7], out)

    def test_s7c_another_tree_fails(self):
        first = sh(self.proj, "git", "rev-parse", self.t + "^")
        new = self.commit_tree(self.tree(first), self.m0)
        self.name_squash(new)
        self.move_to(new)
        code, out = self.gate_says()
        self.assertNotEqual(code, 0, out)

    def test_s7d_two_commits_fail(self):
        one = self.commit_tree(self.tree(self.t), self.m0)
        two = self.commit_tree(self.tree(self.t), one, "empty")
        self.name_squash(two)
        self.move_to(two)
        code, out = self.gate_says()
        self.assertNotEqual(code, 0, out)

    def test_s7e_a_record_on_another_base_fails(self):
        new = self.commit_tree(self.tree(self.t), self.m0)
        self.name_squash(new, base=sh(self.proj, "git", "rev-parse", self.t + "^"))
        self.move_to(new)
        code, out = self.gate_says()
        self.assertNotEqual(code, 0, out)

    def test_s7f_the_queue_refuses_a_squash_whose_tree_reads_otherwise(self):
        self.passed("t-A")
        self.approve()
        known = set(sh(self.proj, "git", "rev-list", "--all").split())
        real = pa_queue.Ctx.tree

        def tree(ctx, sha):
            return real(ctx, sha) if sha in known else "0" * 40
        with mock.patch.object(pa_queue.Ctx, "tree", tree):
            code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertIn("does not have the tree of", out)
        self.assertEqual(self.ref("main"), self.m0)
        self.assertEqual(self.ref("t-A-x"), self.t)
        self.assertEqual(self.journal("squash"), [])


class S8Standing(Standing):
    def test_s8_the_rule_merges_the_squash_and_the_push_tool_pushes_it(self):
        self.task("t-A", [("fa.txt", "a\n"), ("fa2.txt", "a2\n")])
        write(os.path.join(self.evidence("t-A"), "COMMIT.md"), MESSAGE)
        self.add("t-A")
        self.assertEqual(self.gate("t-A")[0], 0)
        tip = self.tip("t-A")
        self.passed("t-A")
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        main = self.ref("main")
        self.assertNotEqual(main, tip)
        self.assertEqual(sh(self.proj, "git", "rev-list", "--count", self.m0 + ".." + main), "1")
        code, out = self.spush()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote(), "refs/heads/main " + main)


class Stop(Exception):
    """A merge run killed at a chosen point of the squash."""


def held(task):
    """pa_queue.ff_merge refusing task's fast-forward once its squash is made: the run stops after the squash."""
    real = pa_queue.ff_merge

    def ff(ctx, rec, e, tip):
        return "held for the test" if e["task"] == task else real(ctx, rec, e, tip)
    return mock.patch.object(pa_queue, "ff_merge", ff)


class S9Carry(SBase):
    """A suite pass carried over a clean disjoint rebase (r-disjoint-carry) holds for the squash of that tip."""

    def setUp(self):
        super().setUp()
        self.a = self.joined("t-A", "fa.txt")
        self.suite("t-A", 0)
        self.task("t-B", [("fb.txt", "b\n"), ("fb2.txt", "b2\n")])
        self.suite("t-B", 0)  # its pass on the checked tree, before the queue rebases it onto t-A
        self.commit_message("t-B", MESSAGE.replace("t-A", "t-B"))
        self.add("t-B")
        self.assertEqual(self.gate("t-B")[0], 0)
        self.assertEqual(self.entry("t-B")["rebases"][-1]["result"], "clean")
        need = self.entry("t-B")["needs"]["independence"]
        self.add_worker("t-B", "t-Bi", "reviewer")
        write(os.path.join(self.evidence("t-B"), need["file"]), review_file(self.tip("t-B"), "t-Bi", "pass", "yes"))
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(self.entry("t-B")["state"], "passed", out + err)
        self.b = self.tip("t-B")
        self.approve()

    def merged_as_one(self):
        main = self.ref("main")
        self.assertEqual(self.own(self.a, main), [main])
        self.assertEqual(self.tree(main), self.tree(self.b))

    def test_s9a_the_carried_pass_merges_the_squash_in_the_same_run(self):
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A", "t-B"], out + err)
        self.merged_as_one()

    def test_s9b_a_squash_that_did_not_merge_keeps_its_carried_pass(self):
        with held("t-B"):
            code, out, err = self.merge()
        self.assertEqual(self.merged(), ["t-A"], out + err)
        self.assertIn("held for the test", out)
        squashed = self.ref("t-B-x")
        self.assertNotEqual(squashed, self.b)
        self.assertEqual(self.tree(squashed), self.tree(self.b))
        code, out, err = self.refresh("--no-merge")
        self.assertEqual(self.entry("t-B")["state"], "passed", out + err)
        code, out, err = self.merge()
        self.assertEqual(self.merged(), ["t-A", "t-B"], out + err)
        self.merged_as_one()


class S10Resume(SBase):
    """A merge run killed inside the squash, before or after the branch moved, is resumed by the next run."""

    def killed(self, moved):
        real = pa_queue.save

        def save(ctx, data, rec):
            e = next((x for x in rec["entries"] if x["task"] == "t-A"), None)
            last = ((e or {}).get("rebases") or [{}])[-1]
            at = ctx.tip(e["branch"]) if e else None
            if last.get("result") == "squash" and moved and at == last.get("to"):
                raise Stop("killed after the ref move, before its save")
            real(ctx, data, rec)
            if last.get("result") == "squash" and not moved and at == last.get("from"):
                raise Stop("killed after the squash was recorded, before the ref move")
        return mock.patch.object(pa_queue, "save", save)

    def resumed(self, moved):
        tip = self.two_commits()
        self.passed("t-A")
        self.approve()
        with self.killed(moved), self.assertRaises(Stop):
            self.merge()
        self.assertEqual(self.ref("main"), self.m0)
        self.assertEqual(self.ref("t-A-x") != tip, moved)
        self.assertEqual(self.entry("t-A")["tip"], tip)
        time.sleep(1.1)  # a second squash of the same commit is another commit (its own timestamp)
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A"], out + err)
        main = self.ref("main")
        self.assertEqual(self.own(self.m0, main), [main])
        self.assertEqual(self.tree(main), self.tree(tip))
        self.assertEqual(self.body(main), MESSAGE.strip())
        self.assertEqual([c["commit"] for c in self.gate_file("t-A")["commits"]], [main])

    def test_s10a_killed_before_the_ref_move(self):
        self.resumed(False)

    def test_s10b_killed_after_the_ref_move(self):
        self.resumed(True)


class S11Restack(SBase):
    """A squash that did not merge, restacked onto a main that moved: its own commits are rebased, then squashed."""

    def test_s11_a_restacked_squash_merges(self):
        tip = self.two_commits()
        self.passed("t-A")
        self.approve()
        with held("t-A"):
            self.merge()
        self.assertNotEqual(self.ref("t-A-x"), tip)
        self.on_main("b.txt", "b2\n")
        moved = self.ref("main")
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.own(moved, self.ref("t-A-x")).__len__(), 2, out + err)
        self.assertEqual(self.entry("t-A")["rebases"][-1]["result"], "clean", out + err)
        self.assertEqual(self.gate("t-A")[0], 0)
        self.passed("t-A")
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A"], out + err)
        main = self.ref("main")
        self.assertEqual(self.own(moved, main), [main])
        self.assertEqual(self.body(main), MESSAGE.strip())


class S12StandingStacked(Standing):
    """Under the standing rule, a stacked entry's independence review of its checked tip holds for its squash."""

    def test_s12_a_squash_that_did_not_merge_keeps_its_stacked_review(self):
        self.joined("t-A", "fa.txt")
        self.task("t-B", [("fb.txt", "b\n"), ("fb2.txt", "b2\n")])
        self.add("t-B")
        self.assertEqual(self.gate("t-B")[0], 0)
        self.passed("t-A", "t-B")
        code, out, err = self.smerge()
        self.assertEqual(self.standing_merged(), ["t-A"], out + err)
        self.independence("t-B")
        b = self.tip("t-B")
        with held("t-B"):
            code, out, err = self.smerge()
        self.assertIn("held for the test", out)
        self.assertNotEqual(self.ref("t-B-x"), b)
        code, out, err = self.smerge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.standing_merged(), ["t-A", "t-B"], out + err)
        self.assertEqual(self.tree(self.ref("main")), self.tree(b))

    def tree(self, sha):
        return sh(self.proj, "git", "rev-parse", sha + "^{tree}")


class S13Card(SBase, Base):
    """The queue card's dry run merges what the run will: an entry above a squash waits for its restack, and an
    entry with no commit message waits."""

    def setUp(self):
        super().setUp()
        self.set_up_push()

    def option(self):
        self.assertEqual(self.make_card()[0], 0)
        return self.check()["options"][0]

    def test_s13a_an_entry_above_a_squash_waits_for_its_restack(self):
        self.two_commits()
        self.joined("t-B", "fb.txt")
        self.passed("t-A", "t-B")
        opt = self.option()
        self.assertEqual(opt["mergeNow"], ["t-A"])
        self.assertEqual(opt["squash"], ["t-A"])
        self.assertEqual(opt["waits"]["task"], "t-B")
        self.assertIn("pa-queue restack", opt["waits"]["why"])
        self.assertIn("squash", opt["waits"]["why"])

    def test_s13b_one_commit_entries_with_their_message_merge_together(self):
        self.joined("t-A", "fa.txt")
        self.joined("t-B", "fb.txt")
        self.passed("t-A", "t-B")
        opt = self.option()
        self.assertEqual(opt["mergeNow"], ["t-A", "t-B"])
        self.assertEqual(opt["squash"], [])
        self.assertIsNone(opt["waits"])

    def test_s13c_an_entry_with_no_commit_message_waits(self):
        self.two_commits()
        os.remove(os.path.join(self.evidence("t-A"), "COMMIT.md"))
        self.passed("t-A")
        opt = self.option()
        self.assertEqual(opt["mergeNow"], [])
        self.assertEqual(opt["waits"]["task"], "t-A")
        self.assertIn("no commit message", opt["waits"]["why"])


class S14Unsquash(SBase):
    """The restack's undo of a squash that did not merge: the entry records the branch back at the tip it checked
    with the ref move, a run killed between the two takes it on the next merge, a conflict names where the branch
    is, and the journal and the reflog say what the undo did."""

    def squashed_not_merged(self):
        tip = self.two_commits()
        self.passed("t-A")
        self.approve()
        with held("t-A"):
            self.merge()
        s = self.ref("t-A-x")
        self.assertNotEqual(s, tip)
        self.assertEqual(self.entry("t-A")["tip"], s)
        return tip, s

    def merges_after_restack(self, tip):
        code, out, err = self.merge()
        self.assertEqual(self.journal("void"), [], out + err)
        self.assertNotIn("approval is void", out + err)
        self.assertEqual(self.merged(), [], out + err)
        moved = self.ref("main")
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.entry("t-A")["rebases"][-1]["result"], "clean", out + err)
        self.assertEqual(self.gate("t-A")[0], 0)
        self.passed("t-A")
        code, out, err = self.merge()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.merged(), ["t-A"], out + err)
        main = self.ref("main")
        self.assertEqual(self.own(moved, main), [main])
        self.assertEqual(self.body(main), MESSAGE.strip())

    def test_s14a_killed_after_the_undo_is_saved(self):
        tip, s = self.squashed_not_merged()
        self.on_main("b.txt", "b2\n")

        def killed(*a, **k):
            raise Stop("killed after the undo, before the rebase record")
        with mock.patch.object(pa_hooks, "content_record", killed), self.assertRaises(Stop):
            self.queue("restack", "--repo", self.proj)
        self.assertEqual(self.ref("t-A-x"), tip)
        self.assertEqual(self.entry("t-A")["tip"], tip)
        self.merges_after_restack(tip)

    def test_s14b_killed_between_the_undo_and_its_save(self):
        tip, s = self.squashed_not_merged()
        self.on_main("b.txt", "b2\n")
        real = pa_queue.save

        def save(ctx, data, rec):
            e = next((x for x in rec["entries"] if x["task"] == "t-A"), None)
            last = ((e or {}).get("rebases") or [{}])[-1]
            if e and last.get("result") == "squash" and ctx.tip(e["branch"]) == last.get("from"):
                raise Stop("killed after the undo's ref move, before its save")
            real(ctx, data, rec)
        with mock.patch.object(pa_queue, "save", save), self.assertRaises(Stop):
            self.queue("restack", "--repo", self.proj)
        self.assertEqual(self.ref("t-A-x"), tip)
        self.assertEqual(self.entry("t-A")["tip"], s)
        self.merges_after_restack(tip)
        self.assertEqual([(j["from"], j["to"]) for j in self.journal("unsquash-taken")], [(s, tip)])

    def test_s14c_a_conflict_after_the_undo_names_where_the_branch_is(self):
        tip, s = self.squashed_not_merged()
        self.on_main("fa.txt", "main fa\n")
        code, out, err = self.queue("restack", "--repo", self.proj)
        self.assertEqual(self.ref("t-A-x"), tip)
        self.assertIn("back at {}".format(tip[:7]), out, out + err)
        self.assertNotIn(s[:7], out)
        left = self.qrepo()["left"][-1]
        self.assertEqual((left["task"], left["why"], left["tip"]), ("t-A", "conflict", tip))

    def test_s14d_the_journal_and_the_reflog_say_what_the_undo_did(self):
        tip, s = self.squashed_not_merged()
        self.on_main("b.txt", "b2\n")
        self.queue("restack", "--repo", self.proj)
        self.assertEqual([(j["from"], j["to"], j["moved"]) for j in self.journal("unsquash")], [(s, tip, True)])
        subjects = sh(self.proj, "git", "reflog", "show", "--format=%gs", "t-A-x").splitlines()
        self.assertIn("pa-queue unsquash", subjects)
        self.assertIn("pa-queue squash", subjects)

    def test_s14e_a_refused_undo_is_journalled_as_not_moved(self):
        tip, s = self.squashed_not_merged()
        self.on_main("b.txt", "b2\n")
        real = pa_queue.squash_ref

        def refuse(ctx, e, new, old, subject="pa-queue squash"):
            return "refused for the test" if new == tip else real(ctx, e, new, old, subject)
        with mock.patch.object(pa_queue, "squash_ref", refuse):
            code, out, err = self.queue("restack", "--repo", self.proj)
        lines = self.journal("unsquash")
        self.assertEqual([(j["from"], j["to"], j["moved"], j["why"]) for j in lines],
                         [(s, tip, False, "refused for the test")], out + err)


class S15CardResume(SBase, Base):
    """The queue card's dry run reads the next run's resume of a squash: for a run killed between a ref move and its
    save, the card states what its own run will do, and the dry run writes nothing."""

    def squashed_on_a_card(self):
        """t-A squashed by a held merge (entry and branch at its squash S), its first approval then void, and a pushing
        queue card listing it: (T, S, the card id)."""
        tip = self.two_commits()
        self.passed("t-A")
        self.approve()
        self.gate_at_tip = read(os.path.join(self.evidence("t-A"), "GATE.json"))
        with held("t-A"):
            self.merge()
        s = self.ref("t-A-x")
        self.assertNotEqual(s, tip)
        self.assertEqual(self.entry("t-A")["tip"], s)

        def void(r):
            r["entries"][0]["approval"]["void"] = "withdrawn for the test"
        self.set_entries(void)
        self.set_up_push()
        code, out, err = self.make_card()
        self.assertEqual(code, 0, out + err)
        return tip, s, "d-queue-2"

    def unchanged(self, entry_tip, branch_tip):
        self.assertEqual(self.entry("t-A")["tip"], entry_tip)
        self.assertEqual(self.ref("t-A-x"), branch_tip)
        self.assertEqual(self.journal("squash-taken") + self.journal("unsquash-taken"), [])

    def test_s15a_the_branch_at_a_squash_the_entry_has_not_taken(self):
        # the state a run killed after the squash's ref move leaves: the entry at T, its branch at the squash S,
        # GATE.json still the one written for T
        tip, s, cid = self.squashed_on_a_card()

        def untaken(r):
            r["entries"][0]["tip"] = tip
        self.set_entries(untaken)
        write(os.path.join(self.evidence("t-A"), "GATE.json"), self.gate_at_tip)
        facts = self.check(cid)
        opt = facts["options"][0]
        self.assertEqual((opt["mergeNow"], opt["squash"], opt["waits"]), (["t-A"], ["t-A"], None), opt)
        self.unchanged(tip, s)
        self.run_card(opt["label"], cid, seen=facts["seen"])
        self.assertEqual(self.merged(), ["t-A"])
        self.assertEqual(self.tree(self.ref("main")), self.tree(tip))

    def test_s15b_killed_after_the_restack_undid_the_squash(self):
        tip, s, cid = self.squashed_on_a_card()
        self.on_main("b.txt", "b2\n")
        real = pa_queue.save

        def save(ctx, data, rec):
            e = next((x for x in rec["entries"] if x["task"] == "t-A"), None)
            last = ((e or {}).get("rebases") or [{}])[-1]
            if e and last.get("result") == "squash" and ctx.tip(e["branch"]) == last.get("from"):
                raise Stop("killed after the undo's ref move, before its save")
            real(ctx, data, rec)
        with mock.patch.object(pa_queue, "save", save), self.assertRaises(Stop):
            self.queue("restack", "--repo", self.proj)
        self.assertEqual(self.ref("t-A-x"), tip)
        facts = self.check(cid)
        opt = facts["options"][0]
        self.assertEqual(opt["mergeNow"], [], opt)
        self.assertEqual(opt["waits"]["task"], "t-A")
        self.assertIn("does not sit on main", opt["waits"]["why"])
        self.assertIn("pa-queue restack", opt["waits"]["why"])
        self.unchanged(s, tip)
        main0 = self.ref("main")
        self.run_card(opt["label"], cid, seen=facts["seen"])
        self.assertEqual(self.merged(), [])
        self.assertEqual(self.ref("main"), main0)
        self.assertEqual(self.entry("t-A")["tip"], tip)
        self.assertIsNone(self.entry("t-A")["approval"].get("void"))


if __name__ == "__main__":
    unittest.main()

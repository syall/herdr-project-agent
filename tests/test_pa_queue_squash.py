"""pa-queue merge squashes an entry into one described commit before the fast-forward, and the gate counts that one
commit as the checked content (spec-rules R15, option A of card d-329).

Run: python3 -m unittest -v tests/test_pa_queue_squash.py
Every case runs in scratch repositories and a fake space (tests/queue_fixtures.py); the only remote is a bare
repository under the temp folder. No real space, queue.json, push card or push.
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from queue_fixtures import *  # noqa: F401,F403
from queue_fixtures import setUpModule, tearDownModule  # noqa: F401
from test_pa_queue_merge import MBase, ALL  # noqa: E402
from test_pa_merge_push import Standing, RULE  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()

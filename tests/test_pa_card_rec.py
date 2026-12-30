"""A Delete/Keep card recommends what a manual check would: a package-less holder's branches stay (read again after
the removal), and a finished task's job scratch with no git repository in it is recommended for Delete while its
files are still listed as lost. Each test names the requirement (R<n>), test (T<n>) or hostile case (H<n>) it proves.

Run: python3 -m unittest -v tests/test_pa_card_rec.py
Uses the fixtures of tests/test_pa_disk_hygiene.py (temp homes, a stub hc, git only under a temp folder, stub status
and remove scripts for holders).
"""
import os
import re
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_worker as tw  # noqa: E402
import test_pa_disk_hygiene as dh  # noqa: E402
from test_pa_worker import setUpModule, tearDownModule  # noqa: E402,F401

pa, pa_hooks, load, dump, write, sh = tw.pa, tw.pa_hooks, tw.load, tw.dump, tw.write, tw.sh
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPENDABLE = "job scratch of a finished task, with no git repository in it"


def first(card):
    """The facts line: the line after the waiting line (pa.PENDING) and its blank line."""
    lines = card["context"].split("\n")
    if lines[:2] != [pa.PENDING, ""]:
        raise AssertionError("the card does not start with the waiting line: {!r}".format(card["context"][:200]))
    return lines[2]


class HolderShapes(dh.ShellBase):
    """Holders whose branch in the main checkout ws/src/Pkg has commits on no remote and not on main by ancestry."""

    def card(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cids = self.shell_cards()
        self.assertEqual(len(cids), 1, out)
        return self.dec(cids[0])

    def on_branch(self, name, texts):
        """Branch <name> from origin/main with one commit per (file, text); its tip."""
        m = self.main
        sh(m, "git", "checkout", "-q", "-b", name, "origin/main")
        sh(m, "git", "config", "user.name", "t")
        for i, (f, text) in enumerate(texts):
            self.commit(m, f, text, "work {} of {}".format(i, name))
        tip = sh(m, "git", "rev-parse", "HEAD")
        sh(m, "git", "checkout", "-q", "--detach", "origin/main")
        return tip

    def on_main(self, texts):
        """Commits (file, text) on main, pushed."""
        m = self.main
        for i, (f, text) in enumerate(texts):
            self.commit(m, f, text, "main {}".format(i))
        sh(m, "git", "push", "-q", "origin", "HEAD:refs/heads/main")
        sh(m, "git", "fetch", "-q", "origin")
        sh(m, "git", "checkout", "-q", "--detach", "origin/main")

    def squashed(self, name="t-7-x"):
        """T1's shape: 3 commits; main holds one squash of them, then a later edit of the same lines."""
        tip = self.on_branch(name, [("f.txt", "1\n"), ("f.txt", "1\n2\n"), ("f.txt", "1\n2\n3\n")])
        self.on_main([("f.txt", "1\n2\n3\n"), ("f.txt", "1\nX\n3\n")])
        return tip


class Holders(HolderShapes):
    def test_t1_squash_merged_then_edited_is_lossless_and_stays(self):
        h = self.shell("t-7-x")
        tip = self.squashed()
        card = self.card()
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.assertEqual(first(card), "Nothing would be lost: the branch t-7-x stays in Pkg with its "
                                      "3 commits.")
        self.assertIn("branch t-7-x: stays with its 3 commits (Pkg)", card["context"])
        self.assertTrue(card["item"]["lossless"])
        self.assertNotIn("nothing is in it but the tool's own files", card["context"])
        self.answer(card["id"], "Delete")
        code, out, err = self.remove(card["id"])
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h))
        self.assertEqual(self.tip("t-7-x"), tip)
        text = self.journal_text()
        self.assertIn("; its branch t-7-x stays at {} (Pkg)".format(tip[:12]), text)
        self.assertNotIn("taken", text)

    def test_t2_rebased_branch_is_lossless(self):
        self.shell("t-7-x")
        self.on_branch("t-7-x", [("a.txt", "a\n"), ("b.txt", "b\n")])
        self.on_main([("a.txt", "a\n"), ("b.txt", "b\n"), ("a.txt", "A\n")])
        card = self.card()
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.assertIn("branch t-7-x: stays with its 2 commits (Pkg)", card["context"])

    def test_t3_superseded_draft_names_its_8_commits_and_never_on_main(self):
        self.shell("t-7-x")
        self.on_branch("t-7-x", [("f.txt", "".join("{}\n".format(j) for j in range(i + 1))) for i in range(8)])
        self.on_main([("f.txt", "".join("line {}\n".format(j) for j in range(40)))])
        card = self.card()
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.assertIn("stays with its 8 commits", card["context"])
        self.assertNotIn("its changes are on", card["context"])

    def test_r1_one_commit_reads_singular(self):
        self.shell("t-7-x", branch="unmerged")
        card = self.card()
        self.assertEqual(first(card), "Nothing would be lost: the branch t-7-x stays in Pkg with its "
                                      "1 commit.")

    def test_r1_count_unread_still_stays(self):
        self.shell("t-7-x", branch="unmerged")
        real = pa_hooks.git

        def fake(path, *args, **kw):
            if args[:2] == ("rev-list", "--count"):
                return 128, "", "fatal: no"
            return real(path, *args, **kw)
        with mock.patch.object(pa_hooks, "git", fake):
            card = self.card()
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.assertIn("branch t-7-x: stays with its commits (Pkg)", card["context"])
        self.assertIn("the branch t-7-x stays in Pkg with its commits.", first(card))

    def test_r5_every_branch_absent_keeps_todays_text(self):
        self.shell("t-7-x")
        card = self.card()
        self.assertEqual(first(card), "Nothing would be lost: nothing is in it but the tool's own "
                                      "files, and no branch t-7-x.")

    def test_r2_t5_rev_parse_fails_on_the_card_is_unknown(self):
        self.shell("t-7-x", branch="unmerged")
        real, seen = pa_hooks.git, []

        def fake(path, *args, **kw):
            if args == ("rev-parse", "--verify", "-q", "refs/heads/t-7-x"):
                seen.append(path)
                if len(seen) > 1:  # shell_why reads it; shell_item's read fails
                    return 128, "", "fatal: bad object"
            return real(path, *args, **kw)
        with mock.patch.object(pa_hooks, "git", fake):
            card = self.card()
        self.assertEqual((card["recommendation"], "Keep" in [o["label"] for o in card["options"]]), (None, True))
        self.assertTrue(first(card).startswith("Cannot tell what would be lost"), first(card))
        self.assertFalse(card["item"]["lossless"])

    def test_r2_steering_file_is_unknown(self):
        self.shell("t-7-x", branch="unmerged")
        write(os.path.join(self.main, ".git", "info", "grafts"), "")
        card = self.card()
        self.assertEqual((card["recommendation"], "Keep" in [o["label"] for o in card["options"]]), (None, True))
        self.assertIn("Cannot tell what would be lost", first(card))

    def test_t5_h1_hostile_holder_names_never_reach_git_as_a_revision(self):
        self.on_branch("t-7-x", [("w.txt", "w\n")])
        names = ["HEAD", "a..b", "t-7-x@{0}", "a b", "a\tb", "a\nb", "x~1", "x^"]
        for i, name in enumerate(names):
            self.shell(name, tid="t-{}".format(20 + i))
        real, seen = pa_hooks.git, []

        def shim(path, *args, **kw):
            seen.append(args)
            return real(path, *args, **kw)
        with mock.patch.object(pa_hooks, "git", shim):
            code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cards = [self.dec(c) for c in self.shell_cards() + self.single("d-wt-batch-")]
        self.assertEqual([c["recommendation"] for c in cards], [None] * len(cards), out)
        for name in names:
            for args in seen:
                hits = [w for w in args if isinstance(w, str) and name in w]
                if hits:
                    self.assertEqual(args[:2], ("check-ref-format", "--branch"), (name, args))
                    self.assertEqual(args[-1], name, (name, args))

    def test_h2_branch_moved_between_card_and_delete_removes_nothing(self):
        h = self.shell("t-7-x")
        self.squashed()
        card = self.card()
        self.answer(card["id"], "Delete")
        sh(self.main, "git", "checkout", "-q", "t-7-x")
        self.commit(self.main, "more.txt", "more\n", "more")
        sh(self.main, "git", "checkout", "-q", "--detach", "origin/main")
        code, out, err = self.remove(card["id"])
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(h))
        self.assertIn("moved since the card", out + err)


REMOVER = r"""#!/bin/sh
rm -rf "$1"
case "$1" in
  *t-7-x) case "$HOW" in
      delete) git -C "$REPO" branch -q -D t-7-x ;;
      move) git -C "$REPO" branch -q -f t-7-x origin/main ;;
    esac ;;
esac
"""


class RemoveScriptTakesTheBranch(HolderShapes):
    """T4: the profile's remove script deletes, moves or leaves unreadable the holder's branch."""

    def setUp(self):
        super().setUp()
        script = os.path.join(self.tmp, "remover.sh")
        write(script, REMOVER)
        os.chmod(script, 0o755)
        self.profile(remove=script)

    def run_how(self, how, unreadable=False, spaced=False):
        if spaced:  # the main checkout read through a path with a space and a quote in it
            link = os.path.join(self.tmp, "my Pkg's")
            os.symlink(self.main, link)
            real_repos = pa_hooks.main_repos
            patch = mock.patch.object(pa_hooks, "main_repos", lambda h, parts: [link] if real_repos(h, parts) else [])
            patch.start()
            self.addCleanup(patch.stop)
        a = self.shell("t-7-x")
        b = self.shell("t-8-x")
        tip = self.squashed()
        self.check()
        cid = "d-wt-batch-1"
        self.answer(cid, self.label(cid, "all"))
        real_remove, real_git, after = pa_hooks.run_holder_remove, pa_hooks.git, []

        def remove(profile, h):
            out = real_remove(profile, h)
            after.append(h)
            return out

        def g(path, *args, **kw):
            if unreadable and after and args == ("rev-parse", "--verify", "-q", "refs/heads/t-7-x"):
                return 128, "", "fatal: cannot lock"
            return real_git(path, *args, **kw)
        env = {"HOW": how, "REPO": self.main}
        with mock.patch.dict(os.environ, env), mock.patch.object(pa_hooks, "run_holder_remove", remove), \
                mock.patch.object(pa_hooks, "git", g):
            code, out, err = self.remove_card(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(a), out + err)
        self.assertFalse(os.path.exists(b), out + err)
        items = {i["task"]: i for i in self.dec(cid)["items"]}
        self.assertTrue(items["t-7"]["removed"] and items["t-8"]["removed"], items)
        text = self.journal_text()
        self.assertNotIn("taken", text + out)
        repo = os.path.join(self.tmp, "my Pkg's") if spaced else os.path.realpath(self.main)
        return tip, repo, text, out + err

    def test_t4_restore_command_is_quoted_and_runs_as_printed(self):
        tip, repo, text, out = self.run_how("delete", spaced=True)
        said = "restore it with git -C '{}'\"'\"'s' branch -- t-7-x {}".format(repo[:-2], tip)
        self.assertIn(said, out)
        cmd = out.split("restore it with ", 1)[1].split("\n")[0].split(";")[0]
        sh(self.tmp, "sh", "-c", cmd)
        self.assertEqual(self.tip("t-7-x"), tip)

    def merged_holder_card(self):
        h = self.shell("t-7-x", branch="merged")
        card = self.card()
        self.answer(card["id"], "Delete")
        return h, card

    def test_r4_merged_branch_moved_forward_still_merged_is_not_lost(self):
        h, card = self.merged_holder_card()
        sh(self.main, "git", "checkout", "-q", "t-7-x")
        self.commit(self.main, "more.txt", "more\n", "more")
        sh(self.main, "git", "push", "-q", "origin", "HEAD:refs/heads/main")
        sh(self.main, "git", "fetch", "-q", "origin")
        sh(self.main, "git", "checkout", "-q", "--detach", "origin/main")
        new = self.tip("t-7-x")
        with mock.patch.dict(os.environ, {"HOW": "none", "REPO": self.main}):
            code, out, err = self.remove(card["id"])
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h))
        self.assertNotIn("restore it", out + err + self.journal_text())
        self.assertIn("its branch t-7-x stays at {}".format(new[:12]), out)

    def test_r4_merged_branch_deleted_by_the_remove_script_is_not_lost(self):
        h, card = self.merged_holder_card()
        with mock.patch.dict(os.environ, {"HOW": "delete", "REPO": self.main}):
            code, out, err = self.remove(card["id"])
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h))
        self.assertNotIn("restore it", out + err + self.journal_text())
        self.assertIn("its commits are merged and pushed", out)

    def test_t4_deleted_branch_is_reported_with_its_restore_command(self):
        tip, repo, text, out = self.run_how("delete")
        said = ("; its branch t-7-x at {} in {} was deleted by the remove script; restore it with git -C {} branch -- "
                "t-7-x {}".format(tip, repo, repo, tip))
        self.assertIn(said, text)
        self.assertIn(said, out)
        sh(self.main, "git", "-C", repo, "branch", "--", "t-7-x", tip)
        self.assertEqual(self.tip("t-7-x"), tip)

    def test_t4_moved_branch(self):
        tip, repo, text, out = self.run_how("move")
        self.assertIn("; its branch t-7-x at {} in {} was moved to ".format(tip, repo), text)
        self.assertIn("restore it with git -C {} branch -f -- t-7-x {}".format(repo, tip), text)
        self.assertIn("restore it with", out)

    def test_t4_unreadable_after_removal(self):
        tip, repo, text, out = self.run_how("none", unreadable=True)
        self.assertIn("; its branch t-7-x at {} in {} cannot be read after removal; restore it with git -C {} branch "
                      "-f -- t-7-x {}".format(tip, repo, repo, tip), text)

    def test_t4_single_card_exits_non_zero(self):
        h = self.shell("t-7-x")
        tip = self.squashed()
        card = self.card()
        self.answer(card["id"], "Delete")
        with mock.patch.dict(os.environ, {"HOW": "delete", "REPO": self.main}):
            code, out, err = self.remove(card["id"])
        self.assertNotEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h))
        self.assertIn("was deleted by the remove script", out + err)
        self.assertTrue(self.dec(card["id"]).get("worktreeRemoved"))
        self.assertIn(tip, out + err)


# ---- job scratch -------------------------------------------------------------------------------------------------

class Scratch(dh.Hygiene):
    def card(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cids = self.single("d-wt-scratch-")
        self.assertEqual(len(cids), 1, out)
        return self.dec(cids[0])

    def item(self):
        return self.card()["item"]

    def test_t6_no_git_scratch_of_a_done_task_is_recommended_for_delete(self):
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a", files=("a.txt", "b.txt"))
        card = self.card()
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.assertRegex(first(card), r"^Deleting would lose every file in it: 2 files, \d+\.\dG "
                                      r"\(a\.txt, b\.txt\), " + re.escape(EXPENDABLE) + r"\.$")
        self.assertFalse(card["item"]["lossless"])
        self.assertEqual(card["item"]["verdict"]["expendable"], EXPENDABLE)
        self.assertEqual(next(o for o in card["options"] if o["label"] == "Delete")["detail"],
                         "The folder goes; with it, everything listed above.")

    def test_t8_parked_task_is_expendable_and_in_progress_has_no_card(self):
        self.add_task("t-5", "parked", None, [])
        self.scratch("t-5-a")
        self.assertEqual(self.item()["verdict"]["expendable"], EXPENDABLE)
        self.add_task("t-6", "in-progress", None, [])
        self.scratch("t-6-a")
        self.check()
        self.assertEqual(len(self.single("d-wt-scratch-")), 1)

    def git_shapes(self):
        """(label, maker(path)) for every H3 spelling: each leaves a git repository at the depth it is given."""
        def folder(name):
            return lambda p: os.makedirs(os.path.join(p, name))

        def gitfile(name):
            return lambda p: write(os.path.join(p, name), "gitdir: /elsewhere\n")

        def link(name):
            return lambda p: os.symlink("/nonexistent/repo", os.path.join(p, name))

        def bare(p):
            q = os.path.join(p, "x.git")
            write(os.path.join(q, "HEAD"), "ref: refs/heads/main\n")
            os.makedirs(os.path.join(q, "objects"))
            os.makedirs(os.path.join(q, "refs"))
        out = []
        for name in (".git", ".GIT", ".Git"):
            out += [("folder " + name, folder(name)), ("file " + name, gitfile(name)), ("link " + name, link(name))]
        return out + [("bare clone", bare)]

    def test_t7_h3_every_git_spelling_at_depth_0_1_3_is_not_expendable(self):
        for n, (label, make) in enumerate(self.git_shapes()):
            for depth in (0, 1, 3):
                with self.subTest(shape=label, depth=depth):
                    tid = "t-{}".format(100 + n * 4 + depth)
                    self.add_task(tid, "done", None, [])
                    path = self.scratch(tid + "-a", files=("a.txt",))
                    where = os.path.join(path, *["d{}".format(i) for i in range(depth)])
                    os.makedirs(where, exist_ok=True)
                    make(where)
                    item = pa_hooks.scratch_item(path, tid, "done", time.monotonic() + 30)
                    self.assertIsNone(item["verdict"].get("expendable"), (label, depth))
                    self.assertFalse(item["verdict"]["lossless"], (label, depth))

    def test_t7_h3_mirror_clone_at_the_root_is_not_expendable(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a", files=("HEAD", "config"))
        os.makedirs(os.path.join(path, "objects"))
        os.makedirs(os.path.join(path, "refs"))
        self.assertIsNone(self.card()["recommendation"])

    def test_t7_h3_a_real_clone_inside_is_keep(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        sh(path, "git", "init", "-q", os.path.join(path, "sub", "deep", "clone"))
        card = self.card()
        self.assertEqual((card["recommendation"], "Keep" in [o["label"] for o in card["options"]]), (None, True))
        self.assertTrue(first(card).startswith("Deleting would lose every file in it"), first(card))

    def test_t7_h3_link_to_an_outside_repo_stays_expendable_and_only_the_link_goes(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        sh(outside, "git", "init", "-q")
        write(os.path.join(outside, "precious.txt"), "keep")
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        os.symlink(outside, os.path.join(path, "repo"))
        card = self.card()
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.answer(card["id"], "Delete")
        code, out, err = self.run_cmd("pa-worktree", "remove", "--card", card["id"], "--space", dh.SPACE)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(os.path.isfile(os.path.join(outside, "precious.txt")))
        self.assertTrue(os.path.isdir(os.path.join(outside, ".git")))

    def test_t9_h5_each_item_has_its_own_walk_budget(self):
        self.add_task("t-5", "done", None, [])
        big, small1, small2 = (self.scratch("t-5-" + c, files=("a.txt", "b.txt")) for c in "abc")
        real = pa_hooks.walk_size

        def slow(paths, deadline, since=None):
            if os.path.realpath(paths[0]) == os.path.realpath(big):
                time.sleep(max(0, deadline - time.monotonic()) + 0.05)
            return real(paths, deadline, since)
        with mock.patch.object(pa_hooks, "WALK_LIMIT", 0.5), mock.patch.object(pa_hooks, "walk_size", slow):
            code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        items = {os.path.realpath(i["path"]): i for i in self.dec("d-wt-batch-1")["items"]}
        self.assertIn("partial", items[os.path.realpath(big)]["verdict"]["lost"][0])
        self.assertIsNone(items[os.path.realpath(big)]["verdict"].get("expendable"))
        for p in (small1, small2):
            v = items[os.path.realpath(p)]["verdict"]
            self.assertNotIn("partial", v["lost"][0], v)
            self.assertIn("2 files", v["lost"][0], v)
            self.assertEqual(v["expendable"], EXPENDABLE)

    def test_h5_unreadable_subfolder_is_not_expendable(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        locked = os.path.join(path, "locked")
        os.makedirs(locked)
        write(os.path.join(locked, "x.txt"), "x")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        self.assertIsNone(self.card()["recommendation"])

    def test_h6_only_an_empty_subfolder_or_only_a_link_is_expendable(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a", files=())
        os.makedirs(os.path.join(path, "sub"))
        v = pa_hooks.scratch_item(path, "t-5", "done", time.monotonic() + 30)["verdict"]
        self.assertEqual(v["expendable"], EXPENDABLE)
        self.assertIn("every file in it: 1 file, ", v["lost"][0])
        os.rmdir(os.path.join(path, "sub"))
        os.symlink(self.tmp, os.path.join(path, "big"))
        v = pa_hooks.scratch_item(path, "t-5", "done", time.monotonic() + 30)["verdict"]
        self.assertEqual(v["expendable"], EXPENDABLE)
        self.assertIn("every file in it: 1 file, ", v["lost"][0])

    def test_r6_a_task_not_done_or_parked_is_never_expendable(self):
        self.add_task("t-5", "in-progress", None, [])
        path = self.scratch("t-5-a")
        for state in ("in-progress", "blocked", None, "review"):
            v = pa_hooks.scratch_item(path, "t-5", state, time.monotonic() + 30)["verdict"]
            self.assertIsNone(v.get("expendable"), state)

    def test_h4_linked_and_misnamed_job_folders_are_never_offered(self):
        self.add_task("t-5", "done", None, [])
        real = os.path.join(self.tmp, "elsewhere")
        write(os.path.join(real, "a.txt"), "x")
        os.symlink(real, os.path.join(self.jobs, dh.SPACE, "t-5-link"))
        self.scratch("zzz", files=("a.txt",))
        self.scratch("t-6-a", files=("a.txt",))  # no task t-6
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.single("d-wt-scratch-") + self.single("d-wt-batch-"), [], out)
        self.assertTrue(os.path.isfile(os.path.join(real, "a.txt")))

    def test_h4_a_tampered_card_path_is_refused(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        card = self.card()
        self.answer(card["id"], "Delete")
        outside = os.path.join(self.tmp, "out", "t-5-a")
        write(os.path.join(outside, "a.txt"), "x")
        for given in (os.path.join(self.jobs, dh.SPACE, "..", "..", "out", "t-5-a"), outside):
            c = self.dec(card["id"])
            c["worktree"] = given
            c["item"]["path"] = given
            dump(c, self.path(card["id"]))
            code, out, err = self.run_cmd("pa-worktree", "remove", "--card", card["id"], "--space", dh.SPACE)
            self.assertNotEqual(code, 0, out + err)
            self.assertTrue(os.path.isfile(os.path.join(outside, "a.txt")), given)
            self.assertTrue(os.path.isdir(path))
            self.answer(card["id"], "Delete")


# ---- batch cards (R10, R11) ----------------------------------------------------------------------------------

class Batch(dh.ShellBase):
    def test_t6_scratch_and_lossless_holders_recommend_delete_all(self):
        self.shell("t-7-x", branch="unmerged")
        self.shell("t-8-x")
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a")
        code, out, err = self.check()
        card = self.dec("d-wt-batch-1")
        self.assertEqual((card["recommendation"], "Delete all 3" in [o["label"] for o in card["options"]]), (None, True))
        lines = card["context"].split("\n")
        self.assertEqual(lines[:3], [pa.PENDING, "", "Only job scratch of finished tasks would be lost."])
        self.assertLess(lines.index("Nothing is lost if you delete these (2):"),
                        lines.index("Deleting these loses only job scratch of finished tasks (1):"))
        self.assertNotIn("Deleting these loses something", card["context"])
        self.assertEqual([o["label"] for o in card["options"]],
                         ["Delete the 2 where nothing is lost", "Delete all 3", "Keep all 3"])

    def test_r10_scratch_only_batch_recommends_delete_all(self):
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a")
        self.scratch("t-5-b")
        self.check()
        card = self.dec("d-wt-batch-1")
        self.assertEqual((card["recommendation"], "Delete all 2" in [o["label"] for o in card["options"]]), (None, True))
        self.assertEqual([o["label"] for o in card["options"]], ["Delete all 2", "Keep all 2"])
        self.assertNotIn("commits", card["options"][0]["detail"])

    def mixed(self):
        """T10: two lossless holders, one expendable scratch, a plain worktree with an uncommitted file."""
        hs = [self.shell("t-7-x", branch="unmerged"), self.shell("t-8-x")]
        tree = self.done("t-4")
        write(os.path.join(tree, "README"), "edited\n")
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        return hs, tree, path, self.dec("d-wt-batch-1")

    def test_t10_mixed_batch_three_groups_and_the_lossless_recommendation(self):
        _hs, _tree, _path, card = self.mixed()
        lines = card["context"].split("\n")
        heads = ["Nothing is lost if you delete these (2):", "Deleting these loses only job scratch of finished tasks (1):",
                 "Deleting these loses something (1):"]
        self.assertEqual([lines.index(h) for h in heads], sorted(lines.index(h) for h in heads))
        self.assertEqual((card["recommendation"], "Delete the 2 where nothing is lost" in [o["label"] for o in card["options"]]), (None, True))
        self.assertEqual(lines[2], "The 2 others would lose what their lines "
                                   "say.")
        self.assertEqual(card["options"][1]["detail"], "Every worktree listed is deleted, including the 2 that lose something: "
                                                       "what their lines say would be lost is gone.")

    def test_t10_r11_lossless_answer_deletes_no_scratch(self):
        hs, tree, path, card = self.mixed()
        self.answer(card["id"], self.label(card["id"], "lossless"))
        code, out, err = self.remove_card(card["id"])
        self.assertEqual(code, 0, out + err)
        self.assertEqual([os.path.exists(h) for h in hs], [False, False])
        self.assertTrue(os.path.isdir(path))
        self.assertTrue(os.path.isdir(tree))

    def test_t10_r11_delete_all_deletes_all(self):
        hs, tree, path, card = self.mixed()
        self.answer(card["id"], self.label(card["id"], "all"))
        code, out, err = self.remove_card(card["id"])
        self.assertEqual(code, 0, out + err)
        self.assertEqual([os.path.exists(p) for p in hs + [tree, path]], [False] * 4)

    def test_t10_r11_keep_all_deletes_none(self):
        hs, tree, path, card = self.mixed()
        self.answer(card["id"], self.label(card["id"], "keep"))
        code, out, err = self.remove_card(card["id"])
        self.assertEqual(code, 0, out + err)
        self.assertEqual([os.path.exists(p) for p in hs + [tree, path]], [True] * 4)


class Words(unittest.TestCase):
    def test_r9_verdict(self):
        v = pa_hooks.verdict
        self.assertFalse(hasattr(pa_hooks, "recommended"))
        self.assertIsNone(v([], [], [])["expendable"])
        self.assertFalse(v(["x"], [], [], expendable="e")["lossless"])
        self.assertEqual(pa_hooks.verdict_line(v(["x"], [], [], expendable="e")), "Deleting would lose x, e.")


class CoreText(unittest.TestCase):
    """T12: worktrees.md says R12's three points."""

    def text(self):
        with open(os.path.join(ROOT, "runtime", "core", "reference", "worktrees.md")) as f:
            return " ".join(f.read().split())

    def test_t12_r12(self):
        t = self.text()
        self.assertNotIn("and a package-less holder, also lose", t)
        self.assertIn("Deleting a package-less holder keeps the branches named after it", t)
        self.assertIn("reads each branch again and reports one the remove script deleted, with the command to restore it", t)
        self.assertIn("A done or parked task's scratch with no git repository in it, whose walk finished, is grouped as "
                      "losing only job scratch of a finished task, while the card still lists its files as lost.", t)
        self.assertNotIn("A batch card recommends", t)
        self.assertIn("goes only while that branch is still at the commit the card shows", t)
        self.assertIn("so Delete the ones where nothing is lost takes it too", t)
        self.assertNotIn("takes it only when that branch loses nothing", t)
        self.assertIn("under Nothing is lost, Deleting these loses only job scratch of finished tasks, or Deleting loses "
                      "something", t)


if __name__ == "__main__":
    unittest.main()

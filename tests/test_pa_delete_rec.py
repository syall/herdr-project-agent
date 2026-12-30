"""t-256: every Delete/Keep card recommends one option by content (what deleting would lose that is not on main),
and its first line says it. Each test names the Done-when case (D<n>) or hostile case (H<n>) of spec.md it proves.

Run: python3 -m unittest -v tests/test_pa_delete_rec.py
Uses the fixtures of tests/test_pa_worker.py, tests/test_pa_worktree_batch.py and tests/test_pa_disk_hygiene.py
(temp homes, a stub hc, git only under a temp folder, stub status and remove scripts for holders).
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_worker as tw  # noqa: E402
import test_pa_worktree_batch as wb  # noqa: E402
import test_pa_disk_hygiene as dh  # noqa: E402
from test_pa_worker import setUpModule, tearDownModule  # noqa: E402,F401

pa, pa_hooks, load, dump, write, sh = tw.pa, tw.pa_hooks, tw.load, tw.dump, tw.write, tw.sh
MERGED_AT = "2026-12-01T00:00:00Z"


def first(card):
    """The facts line: the line after the waiting line (pa.PENDING) and its blank line."""
    lines = card["context"].split("\n")
    if lines[:2] != [pa.PENDING, ""]:
        raise AssertionError("the card does not start with the waiting line: {!r}".format(card["context"][:200]))
    return lines[2]


class Cards:
    def assertRecommends(self, card, word):
        """`word` (what the tool recommended before the Project Agent did) is one of the card's options; the card has
        no recommendation and starts with the waiting line."""
        self.assertIsNone(card["recommendation"], card["context"])
        self.assertNotIn("recommendedBy", card)
        self.assertIn(word, [o["label"] for o in card["options"]])
        self.assertNotIn("Recommended:", card["context"])
        first(card)
        self.assertNotIn("Nothing is lost if you delete it", card["context"])
        self.assertNotIn("Deleting loses something: see below", card["context"])


# ---- plain git worktrees (R2) ---------------------------------------------------------------------------------

class Plain(Cards, wb.Batch):
    """A project repo with a remote holding main; t-003's worktree t-003-x on a branch from main."""

    def setUp(self):
        super().setUp()
        self.remote = os.path.join(self.tmp, "remote.git")
        sh(self.tmp, "git", "init", "-q", "--bare", self.remote)
        sh(self.proj, "git", "remote", "add", "origin", self.remote)
        sh(self.proj, "git", "push", "-q", "origin", "main")
        sh(self.proj, "git", "fetch", "-q", "origin")
        self.wt = self.done("t-003")

    def card(self, cid="d-wt-t-003"):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        card = self.dec(cid)
        self.assertIsNotNone(card, out)
        return card

    def test_d1_merged_and_pushed(self):
        c = self.commit(self.wt, "a.txt", "a\n", "work")
        sh(self.proj, "git", "merge", "-q", "--ff-only", c)
        sh(self.proj, "git", "push", "-q", "origin", "main")
        sh(self.proj, "git", "fetch", "-q", "origin")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("Nothing would be lost: nothing is uncommitted and every commit is on main.", first(card))

    def test_d5_unmerged_branch_stays(self):
        self.commit(self.wt, "a.txt", "a\n", "work")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertEqual(first(card), "Nothing would be lost: nothing is uncommitted and the branch "
                                      "t-003-x stays with its commits.")

    def test_d6_detached_head_with_a_commit_on_no_ref(self):
        sh(self.wt, "git", "checkout", "-q", "--detach")
        self.commit(self.wt, "a.txt", "a\n", "work on no branch")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertEqual(first(card), "Deleting would lose 1 commit on no branch (detached HEAD).")

    def test_r2_2_detached_head_on_a_branch_commit_loses_nothing(self):
        sh(self.wt, "git", "checkout", "-q", "--detach")
        self.assertRecommends(self.card(), "Delete")

    def test_d7_modified_tracked_file(self):
        write(os.path.join(self.wt, "README"), "edited\n")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertEqual(first(card), "Deleting would lose 1 uncommitted or untracked file (README).")

    def test_d8_untracked_file(self):
        write(os.path.join(self.wt, "new.txt"), "x\n")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertEqual(first(card), "Deleting would lose 1 uncommitted or untracked file (new.txt).")

    def test_r9_more_than_three_files_are_counted(self):
        for n in "abcde":
            write(os.path.join(self.wt, n + ".txt"), "x\n")
        self.assertEqual(first(self.card()), "Deleting would lose 5 uncommitted or untracked files "
                                             "(a.txt, b.txt, c.txt, +2 more).")

    def test_h11_untracked_names_with_arrows_quotes_and_spaces(self):
        write(os.path.join(self.wt, "a -> b.txt"), "x\n")
        write(os.path.join(self.wt, 'q"uote s.txt'), "x\n")
        line = first(self.card())
        self.assertIn("2 uncommitted or untracked files (a -> b.txt, q\"uote s.txt)", line)

    def test_h1_a_file_name_with_a_newline_and_an_escape_stays_one_line(self):
        write(os.path.join(self.wt, "x\ny\x1b[31m|.txt"), "x\n")
        card = self.card()
        line = first(card)
        self.assertIn("x\\ny\\x1b[31m|.txt", line)
        self.assertNotIn("\x1b", card["context"])
        self.assertEqual(card["context"].split("\n")[3], 't-003 "Title of t-003" is done.')

    def test_r9_line_is_cut_at_400_with_the_word_first(self):
        for c in "lmn":
            write(os.path.join(self.wt, c * 200 + ".txt"), "x\n")
        line = first(self.card())
        self.assertLessEqual(len(line), 400)
        self.assertTrue(line.endswith("…") and line.startswith("Deleting would lose"), line)

    def test_d14_batch_mixed(self):
        c = self.commit(self.wt, "a.txt", "a\n", "work")
        sh(self.proj, "git", "merge", "-q", "--ff-only", c)
        sh(self.proj, "git", "push", "-q", "origin", "main")
        sh(self.proj, "git", "fetch", "-q", "origin")
        other = self.done("t-004")
        write(os.path.join(other, "README"), "edited\n")
        card = self.card("d-wt-batch-1")
        self.assertEqual((card["recommendation"], "Delete the 1 where nothing is lost" in [o["label"] for o in card["options"]]), (None, True))
        lines = card["context"].split("\n")
        self.assertEqual(lines[2], "The other would lose what its line "
                                   "says.")
        t3 = next(l for l in lines if l.startswith("- t-003 "))
        t4 = next(l for l in lines if l.startswith("- t-004 "))
        self.assertTrue(t3.endswith("; nothing lost"), t3)
        self.assertTrue(t4.endswith("; would lose 1 uncommitted or untracked file (README)"), t4)
        self.assertEqual((self.items()["t-003"]["lossless"], self.items()["t-004"]["lossless"]), (True, False))

    def test_r9_batch_all_lossless(self):
        self.done("t-004")
        card = self.card("d-wt-batch-1")
        self.assertEqual((card["recommendation"], "Delete all 2" in [o["label"] for o in card["options"]]), (None, True))
        self.assertEqual(first(card), "Nothing would be lost.")


    def test_r2_plain_repo_error_on_a_detached_head(self):
        repo = dict(name="x", path="/x", branch=None, base=None, fork=None, commits=[], commitsTotal=0, merged=0, pushed=0,
                    files=[], filesTotal=0, added=0, removed=0, uncommitted=[], uncommittedTotal=0, error="git timed out",
                    head=None, fetched=None)
        desc = {"tasks": [], "repos": [repo], "notDescribed": [], "notDescribedWhy": {}, "note": None, "error": None,
                "kind": "git worktree"}
        facts = {"main": False, "branch": "HEAD", "uncommitted": 0, "unpushed": 2, "head": "a" * 40, "ref": None}
        v = pa_hooks.card_verdict(desc, facts)
        self.assertFalse(v["lossless"], v)
        self.assertEqual(pa_hooks.verdict_line(v), "Cannot tell what would be lost: x: git timed out.")

    def test_r2_plain_detached_description_times_out(self):
        sh(self.wt, "git", "checkout", "-q", "--detach")
        self.commit(self.wt, "a.txt", "a\n", "on no branch")
        facts = pa_hooks.worktree_facts(self.wt)
        row = {"path": self.wt, "tasks": ["t-003"], "titles": {}, "states": {}}
        with mock.patch.object(pa_hooks, "GIT_TIMEOUT", 0.001):
            desc = pa_hooks.describe_safely(row, facts, None)
        v = pa_hooks.card_verdict(desc, facts)
        self.assertFalse(v["lossless"], v)
        self.assertTrue(pa_hooks.verdict_line(v).startswith("Cannot tell what would be lost"), v)

    def test_r2_plain_status_fails(self):
        self.commit(self.wt, "a.txt", "a\n", "work")
        real, wt, seen = pa_hooks.status_files, os.path.realpath(self.wt), []

        def fake(p):  # the facts read it; the description's own read fails
            if os.path.realpath(p) != wt:
                return real(p)
            seen.append(p)
            return real(p) if len(seen) == 1 else None
        with mock.patch.object(pa_hooks, "status_files", fake):
            card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("git status failed", first(card))


# ---- profile worktrees whose removal deletes their branches (R3, R6, R7) -----------------------------------------

STATUS = "#!/bin/sh\ncat \"$(dirname \"$0\")/status.json\"\n"


class Profile(Cards, wb.Batch):
    """A profile kind (test2) whose remove deletes its branches: <tmp>/Ws/worktrees/t-003-pkg with packages
    src/<name>, each its own repository with a bare remote holding main and the branch feat checked out."""

    def setUp(self):
        super().setUp()
        self.kind = os.path.join(self.tmp, "Ws", "worktrees", "t-003-pkg")
        write(os.path.join(self.kind, "marker.txt"), "")
        self.status = os.path.join(self.tmp, "status.sh")
        write(self.status, STATUS)
        os.chmod(self.status, 0o755)
        self.repos = []
        dump({"name": "test2", "claude": ["true"], "codex": ["true"],
              "worktree": {"marker": "marker.txt", "status": self.status, "remove": self.status}},
             os.path.join(pa.ROOT, "profiles", "test2", "profile.json"))
        agent = load(os.path.join(self.dir, "agent.json"))
        agent["profile"] = "test2"
        dump(agent, os.path.join(self.dir, "agent.json"))

    def write_status(self, uncommitted=0, unpushed=1):
        dump({"uncommitted": uncommitted, "unpushed": unpushed, "branch": ", ".join(os.path.basename(r) + ":feat" for r in self.repos),
              "removesBranches": True, "kind": "custom worktree", "repos": self.repos},
             os.path.join(self.tmp, "status.json"))

    def package(self, name, how, main="main"):
        """how: 'squash' (3 commits on feat, main holds them as one squash commit, pushed), 'lost' (1 commit on
        feat only), 'tip' (1 commit on feat only; returns its id)."""
        folder = os.path.join(self.kind, "src", name)
        os.makedirs(folder)
        sh(folder, "git", "init", "-q", "-b", main)
        self.commit(folder, "README", "base\n", "base")
        bare = os.path.join(self.tmp, "remotes", name + ".git")
        os.makedirs(bare)
        sh(bare, "git", "init", "-q", "--bare")
        sh(folder, "git", "remote", "add", "origin", bare)
        sh(folder, "git", "push", "-q", "origin", main)
        sh(folder, "git", "checkout", "-q", "-b", "feat")
        for i in range(3 if how == "squash" else 1):
            self.commit(folder, "f{}.txt".format(i), "work {}\n".format(i), "{} commit {}".format(name, i))
        if how == "squash":
            sh(folder, "git", "checkout", "-q", main)
            sh(folder, "git", "merge", "-q", "--squash", "feat")
            sh(folder, "git", "commit", "-q", "-m", "squash of feat")
            sh(folder, "git", "push", "-q", "origin", main)
            sh(folder, "git", "checkout", "-q", "feat")
        sh(folder, "git", "fetch", "-q", "origin")
        self.repos.append(folder)
        self.write_status()
        return sh(folder, "git", "rev-parse", "HEAD")

    def card(self, **task):
        self.add_task("t-003", "done", self.kind, [], **task)
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        card = self.dec("d-wt-t-003")
        self.assertIsNotNone(card, out)
        return card

    def test_d2_squash_merged_is_nothing_lost(self):
        self.package("A", "squash")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertRegex(first(card), r"^Nothing would be lost: its changes are already on "
                                      r"(main|origin/main) \(a squash or rebase merge\)\.$")
        repo = card["changes"]["repos"][0]
        self.assertEqual([c["merged"] for c in repo["commits"]], [False, False, False])  # by ids it reads unmerged

    def test_d4_a_commit_not_on_main(self):
        self.package("A", "lost")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertEqual(first(card), "Deleting would lose 1 commit on branch feat in A whose changes "
                                      "are not on main.")

    def test_r3_two_repositories_one_squashed_one_lost(self):
        self.package("A", "squash")
        self.package("B", "lost")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("1 commit on branch feat in B whose changes are not on main", first(card))
        self.assertNotIn(" in A ", first(card))

    def test_d11_no_main_branch(self):
        self.package("A", "lost", main="dev")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertTrue(first(card).startswith("Cannot tell what would be lost: "), first(card))

    def test_d11_h4_shallow_file(self):
        self.package("A", "squash")
        base = sh(self.repos[0], "git", "rev-list", "--max-parents=0", "HEAD")
        write(os.path.join(self.repos[0], ".git", "shallow"), base + "\n")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("Cannot tell what would be lost: ", first(card))
        self.assertIn("a shallow file", first(card))

    def test_h4_grafts_file(self):
        self.package("A", "squash")
        write(os.path.join(self.repos[0], ".git", "info", "grafts"), "")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("a grafts file", first(card))

    def test_d12_reviewed_tip_of_a_merged_change_request(self):
        tip = self.package("A", "tip")
        card = self.card(changeRequest={"id": "CR-1", "reviewedTip": tip, "merged": MERGED_AT})
        self.assertRecommends(card, "Delete")
        self.assertEqual(first(card), "Nothing would be lost: it is the last revision of a merged "
                                      "change request.")

    def test_h9_reviewed_tip_not_counted_unless_full_and_merged_at_a_utc_time(self):
        tip = self.package("A", "tip")
        for req in ({"reviewedTip": tip, "merged": "yesterday"}, {"reviewedTip": tip[:12], "merged": MERGED_AT},
                    {"reviewedTip": "z" * 40, "merged": MERGED_AT}, {"reviewedTip": tip, "merged": None}):
            self.ledger({"version": 1, "tasks": []})
            for f in self.files():
                os.unlink(self.path(f[:-5]))
            card = self.card(changeRequest=req)
            self.assertRecommends(card, "Keep")

    def test_h8_merge_tree_too_old_or_timed_out(self):
        self.package("A", "squash")
        real = pa_hooks.git
        for code in (129, 124):
            def fake(path, *args, **kw):
                if "merge-tree" in args:
                    return code, "", "usage: git merge-tree"
                return real(path, *args, **kw)
            for f in self.files():
                os.unlink(self.path(f[:-5]))
            self.ledger({"version": 1, "tasks": []})
            with mock.patch.object(pa_hooks, "git", fake):
                card = self.card()
            self.assertRecommends(card, "Keep")
            self.assertIn("Cannot tell what would be lost", first(card))

    def test_r8_status_count_that_cannot_be_read_opens_no_delete(self):
        self.package("A", "squash")
        dump({"uncommitted": "many", "unpushed": 0, "branch": "A:feat", "removesBranches": True, "repos": self.repos},
             os.path.join(self.tmp, "status.json"))
        self.add_task("t-003", "done", self.kind, [])
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        card = self.dec("d-wt-t-003")
        self.assertTrue(card is None or not first(card).startswith("Nothing would be lost"), card)

    def test_r2_profile_status_fails_on_a_squashed_repo(self):
        self.package("A", "squash")
        real, repos = pa_hooks.status_files, {os.path.realpath(r) for r in self.repos}
        with mock.patch.object(pa_hooks, "status_files", lambda p: None if os.path.realpath(p) in repos else real(p)):
            card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("git status failed", first(card))

    def test_r2_profile_repo_description_raises(self):
        self.package("A", "squash")
        with mock.patch.object(pa_hooks, "describe_repo", side_effect=RuntimeError("boom")):
            card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("boom", first(card))


# ---- content_on_main itself (R6, H2-H8) -------------------------------------------------------------------------

class Content(unittest.TestCase):
    """content_on_main on small repositories under a temp folder."""

    def setUp(self):
        self.tmp = os.path.join(tw.TMP, "content-" + self.id().rsplit(".", 1)[-1])
        os.makedirs(self.tmp)
        self.repo = os.path.join(self.tmp, "r")
        os.makedirs(self.repo)
        sh(self.repo, "git", "init", "-q", "-b", "main")
        self.commit("README", "base\nline\n", "base")

    def commit(self, name, text, message):
        write(os.path.join(self.repo, name), text)
        sh(self.repo, "git", "add", name)
        sh(self.repo, "git", "commit", "-q", "-m", message)
        return sh(self.repo, "git", "rev-parse", "HEAD")

    def branch(self, name="feat", n=3):
        sh(self.repo, "git", "checkout", "-q", "-b", name)
        for i in range(n):
            self.commit("f{}.txt".format(i), "work {}\n".format(i), "c{}".format(i))
        tip = sh(self.repo, "git", "rev-parse", "HEAD")
        sh(self.repo, "git", "checkout", "-q", "-")
        return tip

    def squash(self, name="feat"):
        sh(self.repo, "git", "merge", "-q", "--squash", name)
        sh(self.repo, "git", "commit", "-q", "-m", "squash")

    def on(self, rev="refs/heads/feat", profile=None):
        return pa_hooks.content_on_main(self.repo, rev, profile, own=rev if rev.startswith("refs/heads/") else "HEAD")

    def test_r6_squash_is_on_main(self):
        self.branch()
        self.squash()
        self.assertEqual(self.on(), (True, "refs/heads/main"))

    def test_r6_squash_then_another_edit_elsewhere_is_on_main(self):
        self.branch()
        self.squash()
        self.commit("other.txt", "x\n", "later")
        self.assertEqual(self.on()[0], True)

    def test_r6_not_merged(self):
        self.branch()
        self.assertEqual(self.on(), (False, None))

    def test_h6_squash_later_reverted(self):
        self.branch()
        self.squash()
        sh(self.repo, "git", "revert", "--no-edit", "HEAD")
        self.assertEqual(self.on(), (False, None))

    def test_h7_squash_then_the_same_lines_edited(self):
        self.branch()
        self.squash()
        self.commit("f0.txt", "changed again\n", "edit")
        self.assertEqual(self.on(), (False, None))

    def test_r6_remote_main_counts(self):
        self.branch()
        sh(self.repo, "git", "checkout", "-q", "-b", "side")
        self.squash()
        squashed = sh(self.repo, "git", "rev-parse", "HEAD")
        sh(self.repo, "git", "update-ref", "refs/remotes/origin/main", squashed)
        sh(self.repo, "git", "checkout", "-q", "main")
        self.assertEqual(self.on(), (True, "refs/remotes/origin/main"))

    def test_h5_a_tag_named_main_does_not_count(self):
        sh(self.repo, "git", "branch", "-m", "main", "dev")
        self.branch()
        sh(self.repo, "git", "checkout", "-q", "dev")
        self.squash()
        sh(self.repo, "git", "tag", "main")
        self.assertEqual(self.on(), (None, "no main branch found"))

    def calls(self, *on_args, **on_kw):
        seen, real = [], pa_hooks.git

        def spy(path, *args, **kw):
            seen.append(args)
            return real(path, *args, **kw)
        with mock.patch.object(pa_hooks, "git", spy):
            out = self.on(*on_args, **on_kw)
        return out, seen

    def test_h2_option_like_branch_names_never_reach_git_as_words(self):
        tip = self.branch()
        self.squash()
        for name in ("-x", "--force", "HEAD", "refs/heads/main"):
            sh(self.repo, "git", "update-ref", "refs/heads/" + name, tip)
            out, seen = self.calls("refs/heads/" + name)
            self.assertEqual(out, (True, "refs/heads/main"), name)
            words = [w for args in seen for w in args]
            if name != "refs/heads/main":
                self.assertNotIn(name, words, seen)
            merge = [a for a in seen if "merge-tree" in a]
            self.assertTrue(merge and all(a[-1] == tip for a in merge), merge)

    def test_h3_hostile_main_branch_names_skipped(self):
        sh(self.repo, "git", "branch", "-m", "main", "dev")
        self.branch()
        bad = ["--output=/tmp/x", "-c", "", "../x", "a b", "origin/", 7, None, "x\ny", "@{-1}", "HEAD"]
        out, seen = self.calls(profile={"mainBranches": bad})
        self.assertEqual(out, (None, "no main branch found"))
        words = [w for args in seen for w in args[len(pa_hooks.CONTENT_GIT):]]
        for b in bad:
            if isinstance(b, str) and b:
                self.assertFalse(any(w == b or (b != "HEAD" and w.endswith("/" + b)) for w in words), (b, seen))

    def test_r6_profile_main_branch_counts(self):
        sh(self.repo, "git", "branch", "-m", "main", "stable")
        self.branch()
        self.squash()
        self.assertEqual(self.on(profile={"mainBranches": ["stable"]}), (True, "refs/heads/stable"))
        self.assertEqual(self.on(profile={"mainBranches": ["origin/stable"]}), (True, "refs/heads/stable"))

    def test_h4_replace_ref_is_ignored(self):
        tip = self.branch()
        main = sh(self.repo, "git", "rev-parse", "main")
        sh(self.repo, "git", "replace", tip, main)
        self.assertEqual(self.on(), (False, None))

    def test_h4_grafts_and_shallow_cannot_tell(self):
        self.branch()
        self.squash()
        write(os.path.join(self.repo, ".git", "info", "grafts"), "")
        known, why = self.on()
        self.assertIsNone(known)
        self.assertIn("a grafts file", why)
        os.unlink(os.path.join(self.repo, ".git", "info", "grafts"))
        write(os.path.join(self.repo, ".git", "shallow"), sh(self.repo, "git", "rev-list", "--max-parents=0", "HEAD") + "\n")
        known, why = self.on()
        self.assertIsNone(known)
        self.assertIn("a shallow file", why)

    def test_h8_merge_tree_without_write_tree_cannot_tell(self):
        self.branch()
        self.squash()
        real = pa_hooks.git
        for code in (129, 124, 128):
            def fake(path, *args, **kw):
                return (code, "", "no") if "merge-tree" in args else real(path, *args, **kw)
            with mock.patch.object(pa_hooks, "git", fake):
                known, _why = self.on()
            self.assertIsNone(known, code)

    def test_r6_no_ref_index_or_file_changes(self):
        self.branch()
        self.squash()
        write(os.path.join(self.repo, "untracked.txt"), "x\n")
        index = os.path.join(self.repo, ".git", "index")

        def state():
            with open(index, "rb") as f:
                data = f.read()
            return (sh(self.repo, "git", "for-each-ref"), data, sh(self.repo, "git", "status", "--porcelain"),
                    sorted(os.listdir(self.repo)), sh(self.repo, "git", "rev-parse", "HEAD"))
        before = state()
        self.assertEqual(self.on()[0], True)
        self.assertEqual(state(), before)
        self.commit("f0.txt", "conflict\n", "edit")
        before = state()
        self.assertEqual(self.on()[0], False)  # a conflict too writes nothing
        self.assertEqual(state(), before)

    def test_r2_own_branch_is_not_a_main_ref(self):
        sh(self.repo, "git", "branch", "-m", "develop")
        tip = self.branch("main", n=1)
        for rev in ("refs/heads/main", tip):
            self.assertEqual(pa_hooks.content_on_main(self.repo, rev, {"mainBranches": ["develop"]}, own="refs/heads/main"),
                             (False, None), rev)

    def test_r2_own_branch_named_main_against_the_remote_main_it_tracks(self):
        bare = os.path.join(self.tmp, "o.git")
        sh(self.tmp, "git", "init", "-q", "--bare", bare)
        sh(self.repo, "git", "remote", "add", "origin", bare)
        sh(self.repo, "git", "push", "-q", "-u", "origin", "main")
        self.commit("w.txt", "w\n", "unpushed")
        self.assertEqual(pa_hooks.content_on_main(self.repo, "HEAD", None, own="refs/heads/main"), (False, None))
        sh(self.repo, "git", "update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(pa_hooks.content_on_main(self.repo, "HEAD", None, own="refs/heads/main"), (None, "no main branch found"))

    def test_r2_another_branch_still_counts_main(self):
        self.branch()
        self.squash()
        self.assertEqual(pa_hooks.content_on_main(self.repo, "refs/heads/feat", None, own="refs/heads/feat"),
                         (True, "refs/heads/main"))


# ---- holders (R4) and job scratch (R5) ---------------------------------------------------------------------------

class Holder(Cards, dh.ShellBase):
    def card(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cids = self.shell_cards()
        self.assertEqual(len(cids), 1, out)
        return self.dec(cids[0])

    def test_d3_squash_merged_holder_is_nothing_lost(self):
        self.shell("t-7-x", branch="squash")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertRegex(first(card), r"^Nothing would be lost: its changes are already on "
                                      r"(origin/main|main) \(a squash or rebase merge\)\.$")
        self.assertTrue(card["item"]["lossless"])
        self.assertEqual(card["snapshot"]["branches"], {os.path.realpath(self.main): self.tip("t-7-x")})

    def test_d4_holder_branch_not_on_main(self):
        self.shell("t-7-x", branch="unmerged")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("Nothing would be lost: the branch t-7-x stays in Pkg with its 1 commit.", first(card))

    def test_r4_merged_holder_records_its_branch_sha(self):
        self.shell("t-7-x", branch="merged")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("every commit is on main", first(card))
        self.assertEqual(card["snapshot"]["branches"], {os.path.realpath(self.main): self.tip("t-7-x")})

    def test_r4_holder_with_no_branch(self):
        self.shell("t-7-x")
        self.assertRecommends(self.card(), "Delete")

    def test_d13_branch_pushed_to_a_remote_branch(self):
        self.shell("t-7-x", branch="unmerged")
        sh(self.main, "git", "push", "-q", "origin", "refs/heads/t-7-x:refs/heads/t-7-x")
        sh(self.main, "git", "fetch", "-q", "origin")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertEqual(first(card), "Nothing would be lost: its branch t-7-x is on a remote.")

    def test_d11_shallow_main_checkout(self):
        self.shell("t-7-x", branch="squash")
        base = sh(self.main, "git", "rev-list", "--max-parents=0", "HEAD")
        write(os.path.join(self.main, ".git", "shallow"), base + "\n")
        card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("Cannot tell what would be lost: ", first(card))

    def reviewed(self, tid="t-7"):
        tip = self.tip("t-7-x")
        led = self.ledger()
        next(t for t in led["tasks"] if t["id"] == tid)["changeRequest"] = {"id": "CR-1", "reviewedTip": tip, "merged": MERGED_AT}
        self.ledger(led)

    def test_d12_reviewed_tip(self):
        self.shell("t-7-x", branch="unmerged")
        self.reviewed()
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("it is the last revision of a merged change request", first(card))

    def test_r7_the_ancestry_rule_does_not_change_the_recommendation(self):
        self.shell("t-7-x", branch="unmerged")
        self.reviewed()
        dump({"rules": [{"id": "r-holder", "status": "active", "text": "only when every branch has all its commits in the main branch"}]},
             os.path.join(self.dir, "rules.json"))
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("it is the last revision of a merged change request", first(card))

    def test_d3_c2_lossless_answer_takes_a_content_cleared_holder_and_not_a_moved_one(self):
        h = self.shell("t-7-x", branch="squash")
        self.add_task("t-8", "done", None, [])
        scratch = self.scratch("t-8-build")
        self.check()
        card = self.dec("d-wt-batch-1")
        self.assertEqual((card["recommendation"], "Delete all 2" in [o["label"] for o in card["options"]]), (None, True))
        item = next(i for i in card["items"] if i["kind"] == "holder")
        self.assertTrue(item["lossless"])
        self.assertTrue(pa_hooks.worktree_line(item).endswith("; nothing lost"), item)
        self.answer("d-wt-batch-1", self.label("d-wt-batch-1", "lossless"))
        code, out, err = self.remove_card("d-wt-batch-1")
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h), out + err)
        self.assertTrue(os.path.isdir(scratch))

    def test_c2_a_branch_that_moved_after_the_card_stays(self):
        h = self.shell("t-7-x", branch="squash")
        card = self.card()
        self.assertRecommends(card, "Delete")
        sh(self.main, "git", "checkout", "-q", "t-7-x")
        self.commit(self.main, "more.txt", "more\n", "more work")
        sh(self.main, "git", "checkout", "-q", "--detach", "origin/main")
        self.answer(card["id"], "Delete")
        code, out, err = self.remove(card["id"])
        self.assertNotEqual(code, 0, out + err)
        self.assertIn("moved since the card", out + err)
        self.assertTrue(os.path.isdir(h))


class Scratch(Cards, dh.Hygiene):
    def card(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cids = self.single("d-wt-scratch-")
        self.assertEqual(len(cids), 1, out)
        return self.dec(cids[0])

    def test_d9_empty_scratch_no_card(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a", files=())
        self.check()
        self.assertEqual(self.single("d-wt-scratch-"), [])
        self.assertFalse(os.path.exists(path))

    def test_d10_two_files(self):
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a", files=("a.txt", "b.txt"))
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertRegex(first(card), r"^Deleting would lose every file in it: 2 files, \d+\.\dG "
                                      r"\(a\.txt, b\.txt\), job scratch of a finished task, with no git repository in it\.$")

    def test_h10_only_a_link_or_only_an_empty_folder(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a", files=())
        os.symlink(self.tmp, os.path.join(path, "big"))
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("every file in it: 1 file, ", first(card))
        os.unlink(os.path.join(path, "big"))
        os.makedirs(os.path.join(path, "sub"))
        for f in self.files():
            os.unlink(self.path(f[:-5]))
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("every file in it: 1 file, ", first(card))

    def test_h1_scratch_names_with_escapes(self):
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a", files=("x\ny|\x1b[2J.txt",))
        card = self.card()
        self.assertIn("x\\ny|\\x1b[2J.txt", first(card))
        self.assertNotIn("\x1b", card["context"])

    def test_d15_batch_all_lose(self):
        self.done("t-4")
        write(os.path.join(self.trees["t-4"], "README"), "edited\n")
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a", files=("a.txt", "b.txt"))
        code, out, err = self.check()
        card = self.dec("d-wt-batch-1")
        self.assertEqual((card["recommendation"], "Keep all 2" in [o["label"] for o in card["options"]]), (None, True))
        self.assertEqual(first(card), "Each would lose what its line says.")
        line = next(l for l in card["context"].split("\n") if l.startswith("- t-5 "))
        self.assertRegex(line, r"; would lose every file in it: 2 files, \d+\.\dG \(a\.txt, b\.txt\)$")


class Verdict(unittest.TestCase):
    """verdict_line and verdict_tail on their own (R9, R10)."""

    def test_r10_one_verdict_one_word(self):
        cases = [({"lossless": True, "lost": [], "unknown": [], "why": ["a", "b"]}, "Nothing would be lost: a; b."),
                 ({"lossless": False, "lost": ["x"], "unknown": [], "why": []}, "Deleting would lose x."),
                 ({"lossless": False, "lost": ["x"], "unknown": ["u"], "why": []},
                  "Cannot tell what would be lost: u. Deleting would also lose x.")]
        for v, line in cases:
            self.assertEqual(pa_hooks.verdict_line(v), line)
        self.assertEqual(pa_hooks.verdict_tail(cases[0][0]), "; nothing lost")
        self.assertEqual(pa_hooks.verdict_tail(cases[1][0]), "; would lose x")
        self.assertEqual(pa_hooks.verdict_tail(cases[2][0]), "; cannot tell: u; would lose x")

    def test_h1_line_is_cleaned(self):
        v = {"lossless": False, "lost": ["a\nb\x1b"], "unknown": [], "why": []}
        self.assertEqual(pa_hooks.verdict_line(v), "Deleting would lose a\\nb\\x1b.")


# ---- the judged branch is never its own main; a failed description is never lossless --------------------------

class OwnBranch(Cards, wb.Batch):
    """A profile worktree whose branch is named like a main branch (main, master) and holds a commit on no remote:
    content_on_main must not compare it with itself."""

    def profile_kind(self, branch, main):
        kind = os.path.join(self.tmp, "Ws", "worktrees", "t-003-pkg")
        write(os.path.join(kind, "marker.txt"), "")
        status = os.path.join(self.tmp, "status.sh")
        write(status, STATUS)
        os.chmod(status, 0o755)
        dump({"name": "test2", "claude": ["true"], "codex": ["true"], "mainBranches": [main],
              "worktree": {"marker": "marker.txt", "status": status, "remove": status}},
             os.path.join(pa.ROOT, "profiles", "test2", "profile.json"))
        agent = load(os.path.join(self.dir, "agent.json"))
        agent["profile"] = "test2"
        dump(agent, os.path.join(self.dir, "agent.json"))
        folder = os.path.join(kind, "src", "A")
        os.makedirs(folder)
        sh(folder, "git", "init", "-q", "-b", main)
        self.commit(folder, "README", "base\n", "base")
        bare = os.path.join(self.tmp, "remotes", "A.git")
        os.makedirs(bare)
        sh(bare, "git", "init", "-q", "--bare")
        sh(folder, "git", "remote", "add", "origin", bare)
        sh(folder, "git", "push", "-q", "origin", main)
        sh(folder, "git", "checkout", "-q", "-b", branch)
        self.commit(folder, "work.txt", "only here\n", "unpushed work")
        sh(folder, "git", "fetch", "-q", "origin")
        dump({"uncommitted": 0, "unpushed": 1, "branch": "A:" + branch, "removesBranches": True, "kind": "custom worktree",
              "repos": [folder]}, os.path.join(self.tmp, "status.json"))
        self.add_task("t-003", "done", kind, [])
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        card = self.dec("d-wt-t-003")
        self.assertIsNotNone(card, out)
        return card

    def test_r2_profile_branch_named_main_with_the_real_main_elsewhere(self):
        card = self.profile_kind("main", "develop")
        self.assertRecommends(card, "Keep")
        self.assertIn(" in A", first(card))

    def test_r2_profile_branch_named_master(self):
        card = self.profile_kind("master", "main")
        self.assertRecommends(card, "Keep")
        self.assertEqual(first(card), "Deleting would lose 1 commit on branch master in A whose changes "
                                      "are not on main.")


class OwnBranchHolder(Cards, dh.ShellBase):
    def card(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cids = self.shell_cards()
        self.assertEqual(len(cids), 1, out)
        return self.dec(cids[0])

    def test_r2_holder_branch_named_master(self):
        self.shell("master", tid="t-7", branch="unmerged")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("the branch master stays in Pkg with its 1 commit", first(card))

    def test_r2_holder_branch_named_main(self):
        self.shell("main", tid="t-7")
        m = self.main
        sh(m, "git", "checkout", "-q", "main")
        sh(m, "git", "config", "user.name", "t")
        self.commit(m, "w.txt", "w\n", "on no remote")
        sh(m, "git", "checkout", "-q", "--detach", "origin/main")
        card = self.card()
        self.assertRecommends(card, "Delete")
        self.assertIn("the branch main stays in Pkg with its 1 commit", first(card))

    def timing_out(self, after):
        """pa_hooks.git whose reads of refs/heads/t-7-x time out after the first `after` of them."""
        real, seen = pa_hooks.git, []

        def fake(path, *args, **kw):
            if args == ("rev-parse", "--verify", "-q", "refs/heads/t-7-x"):
                seen.append(path)
                if len(seen) > after:
                    return 124, "", "git rev-parse timed out after 10 s"
            return real(path, *args, **kw)
        return mock.patch.object(pa_hooks, "git", fake)

    def test_r2_holder_branch_read_times_out(self):
        self.shell("t-7-x", branch="unmerged")
        with self.timing_out(0):
            code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.shell_cards(), [], out)
        self.assertIn("stays: cannot read its branch t-7-x", out)

    def test_r2_holder_branch_read_times_out_on_the_card(self):
        self.shell("t-7-x", branch="unmerged")
        with self.timing_out(1):
            card = self.card()
        self.assertRecommends(card, "Keep")
        self.assertIn("Cannot tell what would be lost", first(card))


# ---- the judged branch's own ref must be known: no read can make it its own main ---------------------------------

class OwnRefUnknown(Cards, unittest.TestCase):
    """A repository on a branch named like a main (main, master, trunk, a mainBranches name), the real main
    elsewhere, one commit on no remote. When its full ref cannot be read, it is cannot tell: Keep."""

    def repo(self, branch, main):
        tmp = os.path.join(tw.TMP, "ownref-" + self.id().rsplit(".", 1)[-1] + "-" + branch)
        repo, bare = os.path.join(tmp, "A"), os.path.join(tmp, "A.git")
        os.makedirs(repo)
        sh(tmp, "git", "init", "-q", "--bare", bare)
        sh(repo, "git", "init", "-q", "-b", main)
        write(os.path.join(repo, "README"), "base\n")
        sh(repo, "git", "add", ".")
        sh(repo, "git", "commit", "-qm", "base")
        sh(repo, "git", "remote", "add", "origin", bare)
        sh(repo, "git", "pu" + "sh", "-q", "origin", main)
        sh(repo, "git", "checkout", "-q", "-b", branch)
        write(os.path.join(repo, "work.txt"), "only here\n")
        sh(repo, "git", "add", ".")
        sh(repo, "git", "commit", "-qm", "unpushed work")
        sh(repo, "git", "fetch", "-q", "origin")
        return repo

    def judged(self, repo, profile, answer):
        real = pa_hooks.git

        def fake(path, *args, **kw):
            if args == ("symbolic-ref", "-q", "HEAD"):
                return answer
            return real(path, *args, **kw)
        with mock.patch.object(pa_hooks, "git", fake):
            r = pa_hooks.describe_repo(repo, profile, "A", None, True)
        desc = {"tasks": [], "repos": [r], "notDescribed": [], "notDescribedWhy": {}, "note": None, "error": None,
                "kind": "custom worktree"}
        facts = {"uncommitted": 0, "unpushed": 1, "branch": "A:" + r["branch"], "removesBranches": True}
        return r, pa_hooks.verdict_line(pa_hooks.card_verdict(desc, facts))

    CASES = (("main", "develop", ["develop"]), ("master", "develop", ["develop"]), ("trunk", "develop", ["develop"]),
             ("develop", "main", ["develop"]))
    ANSWERS = ((124, "", "git symbolic-ref timed out after 10 s"), (1, "", ""), (128, "", "fatal: bad"),
               (0, "refs/tags/main", ""), (0, "", ""))

    def test_r3_own_ref_read_fails_is_keep(self):
        for branch, main, mains in self.CASES:
            repo = self.repo(branch, main)
            r, line = self.judged(repo, {"mainBranches": mains}, (0, "refs/heads/" + branch, ""))
            self.assertTrue(line.startswith("Deleting would lose 1 commit"), (branch, line))
            for answer in self.ANSWERS:
                r, line = self.judged(repo, {"mainBranches": mains}, answer)
                self.assertIsNone((r.get("onMain") or {}).get("ref"), (branch, answer, r))
                self.assertTrue(r["error"], (branch, answer, r))
                self.assertEqual(pa_hooks.repo_loss(r)[0], "unknown", (branch, answer, r))
                self.assertTrue(line.startswith("Cannot tell what would be lost"), (branch, answer, line))
                self.assertNotIn("Nothing would be lost", line, (branch, answer))

    def test_r3_content_on_main_needs_the_judged_ref(self):
        repo = self.repo("main", "develop")
        with self.assertRaises(TypeError):
            pa_hooks.content_on_main(repo, "HEAD", {"mainBranches": ["develop"]})
        for own in (None, "", "main", "heads/main", "refs/tags/main", "refs/remotes/origin/main"):
            known, why = pa_hooks.content_on_main(repo, "refs/heads/main", {"mainBranches": ["develop"]}, own=own)
            self.assertIsNone(known, (own, why))
        self.assertEqual(pa_hooks.content_on_main(repo, "refs/heads/main", {"mainBranches": ["develop"]},
                                                  own="refs/heads/main"), (False, None))

    def test_r3_an_error_is_never_kept_by_on_main(self):
        r = {"commitsTotal": 1, "commits": [{"sha": "a", "subject": "s", "merged": None, "pushed": False}],
             "error": "cannot read the full name of the branch main", "onMain": {"ref": "refs/heads/main"}, "head": "x"}
        self.assertEqual(pa_hooks.repo_loss(r)[0], "unknown")


class BatchWords(unittest.TestCase):
    def test_r2_one_lossy_item_reads_the_other(self):
        items = [{"lossless": True, "verdict": pa_hooks.verdict([], [], ["a"]), "task": "t-1", "line": "- a"},
                 {"lossless": False, "verdict": pa_hooks.verdict(["x"], [], []), "task": "t-2", "line": "- b"}]
        with mock.patch.object(pa_hooks, "worktree_line", lambda i, t: i["line"]):
            _shown, context = pa_hooks.worktrees_card_text(items, 2)
        self.assertIn("The other would lose what its line says.", context.split("\n")[2])


if __name__ == "__main__":
    unittest.main()

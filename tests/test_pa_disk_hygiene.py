"""t-250 disk hygiene: job scratch on the Delete/Keep card (R5), the disk warning and report (R6), package-less holders
("shells", R7), a reviewed and merged change request's tip counted as merged (U1-U3) and the no-code gate (R9).
Each test names the requirement or hostile case (spec.md H<n>) it proves.

Run: python3 -m unittest -v tests/test_pa_disk_hygiene.py
Uses the fixtures of tests/test_pa_worker.py and tests/test_pa_worktree_batch.py (temp homes, a stub hc, git only
under a temp folder, stub status and remove scripts for holders).
"""
import io
import json
import os
import shutil
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import card_find  # noqa: E402
import test_pa_worker as tw  # noqa: E402
import test_pa_worktree_batch as wb  # noqa: E402
from test_pa_worker import setUpModule, tearDownModule  # noqa: E402,F401

pa, pa_hooks, load, dump, write, sh = tw.pa, tw.pa_hooks, tw.load, tw.dump, tw.write, tw.sh
PANEL = wb.PANEL
G = 1024 ** 3
SPACE = "sp1"


class Hygiene(wb.HolderBase):
    """A holder profile (test2), a job folder root under the temp folder, the project folder named in agent.json."""

    def setUp(self):
        super().setUp()
        self.jobs = os.path.join(self.tmp, "jobs")
        os.makedirs(os.path.join(self.jobs, SPACE))
        patch = mock.patch.object(pa, "JOBS", self.jobs)
        patch.start()
        self.addCleanup(patch.stop)
        agent = load(os.path.join(self.dir, "agent.json"))
        agent["project"] = self.ws
        dump(agent, os.path.join(self.dir, "agent.json"))

    def scratch(self, name, files=("a.txt",)):
        path = os.path.join(self.jobs, SPACE, name)
        os.makedirs(path, exist_ok=True)
        for f in files:
            write(os.path.join(path, f), "x" * 100)
        return path

    def single(self, prefix):
        """The open-folder cards in decisions/ of the kind a tool once named <prefix><n> (d-wt-scratch-, ...), by kind."""
        kind = dict(card_find.KINDS)[prefix]
        live = {f[:-5] for f in self.files()}
        return [cid for cid, c in card_find.cards(self.dir) if cid in live and c.get("kind") == kind]

    def journal_text(self):
        return "\n".join(str(l.get("why")) for l in self.journal())


# ---- R5 job scratch ---------------------------------------------------------------------------------------------

class ScratchCheck(Hygiene):
    def test_r5_2_non_empty_scratch_opens_a_card(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-build")
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cids = self.single("d-wt-scratch-")
        self.assertEqual(len(cids), 1, out)
        card = self.dec(cids[0])
        self.assertEqual(card["kind"], "scratch")
        self.assertEqual(os.path.realpath(card["worktree"]), os.path.realpath(path))
        self.assertIn("job scratch {} (no git)".format(os.path.realpath(path)), card["context"])
        self.assertIn("would lose every file in it: 1 file", card["context"])
        self.assertIn(os.path.realpath(path), card["context"])
        self.assertIn("done", card["context"])
        self.assertTrue(card["context"].startswith(pa.PENDING + "\n\nDeleting would lose every file in it: "))
        self.assertTrue(os.path.isdir(path))

    def test_r5_2_scratch_joins_a_worktree_on_one_batch_card(self):
        self.done("t-4")
        self.add_task("t-5", "parked", None, [])
        self.scratch("t-5-build")
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        items = self.dec("d-wt-batch-1")["items"]
        kinds = sorted(str(i.get("kind")) for i in items)
        self.assertEqual(kinds, ["None", "scratch"], out)
        item = next(i for i in items if i.get("kind") == "scratch")
        self.assertFalse(item["lossless"])
        ctx = self.dec("d-wt-batch-1")["context"]
        self.assertGreater(ctx.index("- t-5 job scratch"), ctx.index("Deleting these loses only job scratch of finished tasks"))

    def test_h1_another_tasks_prefix(self):
        self.add_task("t-25", "done", None, [])
        self.add_task("t-250", "in-progress", None, [])
        self.scratch("t-250-x")
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.single("d-wt-scratch-") + self.single("d-wt-batch-"), [], out)

    def test_h2_job_folder_that_is_a_symlink(self):
        self.add_task("t-5", "done", None, [])
        target = os.path.join(self.tmp, "fakehome")
        write(os.path.join(target, "keep.txt"), "mine")
        os.symlink(target, os.path.join(self.jobs, SPACE, "t-5-x"))
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.single("d-wt-scratch-"), [], out)
        self.assertTrue(os.path.exists(os.path.join(target, "keep.txt")))

    def test_h5_names_that_are_not_job_folders(self):
        self.add_task("t-5", "done", None, [])
        for name in ("-t-5-x", "t-5-", "t-5", "t-5-Big", "t-5-_x", "t-5-a b"):
            self.scratch(name)
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.single("d-wt-scratch-") + self.single("d-wt-batch-"), [], out)
        self.assertIsNone(pa_hooks.scratch_task("t-5-", ["t-5"]))
        self.assertIsNone(pa_hooks.scratch_task("", ["t-5"]))
        self.assertEqual(pa_hooks.scratch_task("t-5-build-2", ["t-5", "t-50"]), "t-5")

    def test_h8_empty_folder_removed_non_empty_left(self):
        self.add_task("t-5", "done", None, [])
        empty = self.scratch("t-5-a", files=())
        full = self.scratch("t-5-b")
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(empty), out)
        self.assertTrue(os.path.isdir(full))
        self.assertIn("removed 1 empty job folder", out)

    def test_h8_without_open_cards_nothing_is_removed(self):
        self.add_task("t-5", "done", None, [])
        empty = self.scratch("t-5-a", files=())
        self.check(open_cards=False)
        self.assertTrue(os.path.isdir(empty))

    def test_h6_terminal_inside_an_empty_folder(self):
        self.add_task("t-5", "done", None, [])
        empty = self.scratch("t-5-a", files=())
        self.term("t9", "x", cwd=empty)
        self.check()
        self.assertTrue(os.path.isdir(empty))

    def test_task_in_progress_not_offered(self):
        self.add_task("t-5", "in-progress", None, [])
        self.scratch("t-5-a")
        self.check()
        self.assertEqual(self.single("d-wt-scratch-"), [])

    def test_r5_5_keep_is_never_asked_again(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        self.check()
        cid = self.single("d-wt-scratch-")[0]
        self.answer(cid, "Keep")
        code, out, err = self.check()
        self.assertEqual(self.single("d-wt-scratch-"), [cid], out)
        self.assertTrue(os.path.isdir(path))


class ScratchRemove(Hygiene):
    def opened(self, tid="t-5", name="t-5-a", answer="Delete"):
        self.add_task(tid, "done", None, [])
        path = self.scratch(name)
        self.check()
        cid = self.single("d-wt-scratch-")[0]
        self.answer(cid, answer)
        return cid, path

    def remove(self, cid):
        return self.run_cmd("pa-worktree", "remove", "--card", cid, "--space", SPACE)

    def test_r5_3_delete_removes_it_and_journals(self):
        cid, path = self.opened()
        code, out, err = self.remove(cid)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.lexists(path))
        self.assertIn(os.path.realpath(path), self.journal_text())
        self.assertTrue(self.dec(cid).get("worktreeRemoved"))

    def test_h3_symlink_inside_points_out(self):
        cid, path = self.opened()
        outside = os.path.join(self.tmp, "outside")
        write(os.path.join(outside, "precious.txt"), "keep")
        os.symlink(outside, os.path.join(path, "link"))
        code, out, err = self.remove(cid)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(os.path.isfile(os.path.join(outside, "precious.txt")))

    def test_h2_folder_replaced_by_a_symlink_after_the_card(self):
        cid, path = self.opened()
        target = os.path.join(self.tmp, "fakehome")
        write(os.path.join(target, "keep.txt"), "mine")
        shutil.rmtree(path)
        os.symlink(target, path)
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isfile(os.path.join(target, "keep.txt")))

    def test_h4_path_escapes_the_space_folder(self):
        cid, path = self.opened()
        other = self.scratch("x")  # stays
        os.makedirs(os.path.join(self.jobs, "sp2", "t-5-a"))
        write(os.path.join(self.jobs, "sp2", "t-5-a", "f"), "theirs")
        for bad in (os.path.join(path, "..", "..", "sp2", "t-5-a"), os.path.join(path, "..")):
            card = self.dec(cid)
            card["worktree"] = bad
            dump(card, self.path(cid))
            code, out, err = self.remove(cid)
            self.assertNotEqual(code, 0, bad + out + err)
        self.assertTrue(os.path.isfile(os.path.join(self.jobs, "sp2", "t-5-a", "f")))
        self.assertTrue(os.path.isdir(other))
        self.assertTrue(os.path.isdir(path))

    def test_h4_symlinked_parent(self):
        cid, path = self.opened()
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(os.path.join(elsewhere, "t-5-a"))
        write(os.path.join(elsewhere, "t-5-a", "f"), "theirs")
        os.symlink(elsewhere, os.path.join(path, "sub"))
        card = self.dec(cid)
        card["worktree"] = os.path.join(path, "sub", "t-5-a")
        dump(card, self.path(cid))
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isfile(os.path.join(elsewhere, "t-5-a", "f")))

    def test_h4_space_folder_a_symlink_is_not_offered(self):
        self.add_task("t-5", "done", None, [])
        elsewhere = os.path.join(self.tmp, "elsewhere")
        write(os.path.join(elsewhere, "t-5-a", "f"), "theirs")
        os.rmdir(os.path.join(self.jobs, SPACE))
        os.symlink(elsewhere, os.path.join(self.jobs, SPACE))
        code, out, err = self.check()
        self.assertEqual(self.single("d-wt-scratch-"), [], out + err)

    def test_h4_space_folder_swapped_for_a_symlink_after_the_card(self):
        cid, path = self.opened()
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.rename(os.path.join(self.jobs, SPACE), elsewhere)
        os.symlink(elsewhere, os.path.join(self.jobs, SPACE))
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isfile(os.path.join(elsewhere, "t-5-a", "a.txt")))

    def test_h7_task_reopened_after_the_card(self):
        cid, path = self.opened()
        self.set_state("t-5", "in-progress")
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(path))

    def test_h6_terminal_inside_at_delete(self):
        cid, path = self.opened()
        self.term("t9", "x", cwd=path)
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(path))

    def test_keep_answer_removes_nothing(self):
        cid, path = self.opened(answer="Keep")
        self.remove(cid)
        self.assertTrue(os.path.isdir(path))

    def test_batch_delete_all_removes_scratch_and_worktree(self):
        tree = self.done("t-4")
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        self.check()
        self.answer("d-wt-batch-1", self.label("d-wt-batch-1", "all"))
        code, out, err = self.remove_card("d-wt-batch-1")
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(path))
        self.assertFalse(os.path.exists(tree))

    def test_batch_lossless_leaves_scratch(self):
        self.done("t-4")
        self.done("t-6")
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        self.check()
        self.answer("d-wt-batch-1", self.label("d-wt-batch-1", "lossless"))
        self.remove_card("d-wt-batch-1")
        self.assertTrue(os.path.isdir(path))

    def test_r5_4_standing_never_deletes_scratch(self):
        self.add_task("t-5", "done", None, [])
        path = self.scratch("t-5-a")
        self.bind(holders=True)
        code, out, err = self.standing()
        self.assertEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(path))


# ---- R7 shells ---------------------------------------------------------------------------------------------------

class ShellBase(Hygiene):
    """A workspace ws with its main checkout ws/src/Pkg (a clone of the remote) and shells ws/worktrees/<name> whose
    package the task recorded (removed)."""

    def setUp(self):
        super().setUp()
        self.main = os.path.join(self.ws, "src", "Pkg")
        sh(self.tmp, "git", "clone", "-q", self.remote, self.main)
        self.trees = {}

    def shell(self, name, tid=None, state="done", branch=None, extra=(), record=True):
        """ws/worktrees/<name>: marker, empty src/, the profile's own build/; branch: None (absent), 'merged',
        'unmerged' (one commit only here) or 'squash' (merged by a squash commit on main, pushed)."""
        h = os.path.join(self.ws, "worktrees", name)
        write(os.path.join(h, "marker.txt"), "")
        os.makedirs(os.path.join(h, "src"), exist_ok=True)
        os.makedirs(os.path.join(h, "build"), exist_ok=True)
        for e in extra:
            write(os.path.join(h, e), "x")
        if branch:
            self.branch_in_main(name, branch)
        if record:
            tid = tid or name.split("-x")[0]
            self.add_task(tid, state, None, [], worktrees=[{"path": os.path.join(h, "src", "Pkg"), "job": "pkg",
                                                           "removed": "2026-12-01T00:00:00Z"}])
        return h

    def branch_in_main(self, name, kind):
        m = self.main
        sh(m, "git", "checkout", "-q", "-b", name, "origin/main")
        sh(m, "git", "config", "user.name", "t")
        self.commit(m, name + ".txt", name + "\n", "work of " + name)
        tip = sh(m, "git", "rev-parse", "HEAD")
        sh(m, "git", "checkout", "-q", "--detach", "origin/main")
        if kind == "merged":
            sh(m, "git", "push", "-q", "origin", "{}:refs/heads/main".format(tip))
        elif kind == "squash":
            self.commit(m, name + ".txt", name + "\n", "squash of " + name)
            sh(m, "git", "push", "-q", "origin", "HEAD:refs/heads/main")
        sh(m, "git", "fetch", "-q", "origin")
        sh(m, "git", "checkout", "-q", "--detach", "origin/main")
        return tip

    def tip(self, name):
        return sh(self.main, "git", "rev-parse", "refs/heads/" + name)

    def shell_cards(self):
        return self.single("d-wt-shell-")

    def remove(self, cid):
        return self.run_cmd("pa-worktree", "remove", "--card", cid, "--space", SPACE)


class ShellFind(ShellBase):
    def test_r7_3_clean_shell_on_a_card_holders_off(self):
        h = self.shell("t-7-x")
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        cids = self.shell_cards()
        self.assertEqual(len(cids), 1, out)
        card = self.dec(cids[0])
        self.assertEqual(card["kind"], "holder")
        self.assertEqual(os.path.realpath(card["worktree"]), os.path.realpath(h))
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.assertIn("branch t-7-x: absent", card["context"])
        self.assertIn("test workspace worktree", card["context"])

    def test_r7_3_size_and_extra_names_and_branch_state(self):
        self.shell("t-7-x", branch="merged")
        self.check()
        card = self.dec(self.shell_cards()[0])
        self.assertIn("merged and pushed", card["context"])

    def test_h16_src_holding_a_file_is_not_a_shell(self):
        h = self.shell("t-7-x")
        write(os.path.join(h, "src", "notes.txt"), "x")
        self.check()
        self.assertEqual(self.shell_cards(), [])

    def test_h17_unrecorded_shell_not_found(self):
        self.shell("t-7-x", record=False)
        self.add_task("t-7", "done", None, [])
        self.check()
        self.assertEqual(self.shell_cards(), [])

    def test_h18_another_space_of_the_project_records_a_live_path(self):
        h = self.shell("t-7-x")
        other = os.path.join(pa.ROOT, "spaces", "sp2")
        dump({"space": "sp2", "terminal": "t5", "profile": "test2", "name": "S2", "project": self.ws}, os.path.join(other, "agent.json"))
        dump({"version": 1, "tasks": [{"id": "t-1", "state": "in-progress", "worktree": os.path.join(h, "notes")}]},
             os.path.join(other, "ledger.json"))
        code, out, err = self.check()
        self.assertEqual(self.shell_cards(), [], out)

    def test_task_in_progress_not_offered(self):
        self.shell("t-7-x", state="in-progress")
        self.check()
        self.assertEqual(self.shell_cards(), [])

    def test_h20_symlink_at_the_top_level_stays(self):
        h = self.shell("t-7-x")
        os.symlink(self.tmp, os.path.join(h, "build2"))
        code, out, err = self.check()
        self.assertEqual(self.shell_cards(), [], out)
        self.assertIn("build2", out)

    def test_h31_unmerged_branch_plus_an_extra_name_printed_not_carded(self):
        self.shell("t-7-x", branch="unmerged", extra=("notes.md",))
        code, out, err = self.check()
        self.assertEqual(self.shell_cards() + self.single("d-wt-batch-"), [], out)
        self.assertIn("notes.md is in it", out)

    def test_h21_name_starting_with_dash(self):
        h = os.path.join(self.ws, "worktrees", "-t-7")
        write(os.path.join(h, "marker.txt"), "")
        os.makedirs(os.path.join(h, "src"))
        self.add_task("t-7", "done", None, [], worktrees=[{"path": os.path.join(h, "src", "Pkg"), "job": "p",
                                                           "removed": "2026-12-01T00:00:00Z"}])
        code, out, err = self.check()
        self.assertEqual(self.shell_cards(), [], out)
        self.assertIn("starts with '-'", out)

    def test_h22_branch_checked_out_in_another_worktree(self):
        self.shell("t-7-x", branch="merged")
        sh(self.main, "git", "worktree", "add", "-q", os.path.join(self.tmp, "co"), "t-7-x")
        code, out, err = self.check()
        self.assertEqual(self.shell_cards(), [], out)
        self.assertIn("checked out", out)

    def test_h26_squash_merged_branch_on_the_card_with_a_plain_reason(self):
        self.shell("t-7-x", branch="squash")
        code, out, err = self.check()
        card = self.dec(self.shell_cards()[0])
        self.assertIn("(a squash or rebase merge)", card["context"].split("\n")[2])
        self.assertNotIn("looks unmerged", card["context"])
        self.assertEqual((card["recommendation"], "Delete" in [o["label"] for o in card["options"]]), (None, True))
        self.assertEqual(card["snapshot"]["branches"], {os.path.realpath(self.main): self.tip("t-7-x")})

    def test_r7_5_shell_that_gets_a_package_leaves_the_card(self):
        h = self.shell("t-7-x")
        self.check()
        cid = self.shell_cards()[0]
        os.makedirs(os.path.join(h, "src", "Pkg"))
        self.check()
        self.assertEqual(self.dec(cid)["status"], "withdrawn")

    def test_r7_5_keep_never_asked_again(self):
        self.shell("t-7-x")
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Keep")
        self.check()
        self.assertEqual(self.shell_cards(), [cid])

    def test_h32_local_branch_named_origin_main(self):
        self.branch_in_main("t-9", "unmerged")
        sh(self.main, "git", "branch", "origin/main", "t-9")
        profile = pa.load_profile("test2")
        self.assertFalse(pa_hooks.merged_and_pushed(self.main, profile, "refs/heads/t-9"))


class ShellRemove(ShellBase):
    def test_r7_4b_standing_removes_a_clean_shell_while_holders_are_on(self):
        self.bind(holders=True)
        h = self.shell("t-7-x")
        code, out, err = self.standing()
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h), out)
        self.assertEqual(self.removals(), [os.path.realpath(h) + "\n"], "the remove script once, no --force")
        self.assertIn(os.path.realpath(h), self.journal_text())

    def test_h23_holders_off_standing_leaves_it_and_the_card_still_checks(self):
        h = self.shell("t-7-x")
        self.standing()
        self.assertTrue(os.path.isdir(h))
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Delete")
        write(os.path.join(h, "late.txt"), "x")
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(h))
        self.assertIn("late.txt", out + err)

    def test_card_delete_removes_a_clean_shell(self):
        h = self.shell("t-7-x")
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Delete")
        code, out, err = self.remove(cid)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h))

    def test_h26_standing_never_removes_an_unmerged_shell(self):
        self.bind(holders=True)
        h = self.shell("t-7-x", branch="squash")
        self.standing()
        self.assertTrue(os.path.isdir(h))

    def test_h27_delete_with_the_branch_unchanged(self):
        h = self.shell("t-7-x", branch="squash")
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Delete")
        code, out, err = self.remove(cid)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h))
        self.assertIn("; its branch t-7-x stays at ", self.journal_text())

    def test_h28_branch_moved_since_the_card(self):
        h = self.shell("t-7-x", branch="squash")
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Delete")
        sh(self.main, "git", "branch", "-f", "t-7-x", "origin/main~1")
        sh(self.main, "git", "checkout", "-q", "t-7-x")
        self.commit(self.main, "more.txt", "more\n", "more")
        sh(self.main, "git", "checkout", "-q", "--detach", "origin/main")
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(h))
        self.assertIn("moved", out + err)

    def test_h29_terminal_entered_after_the_card(self):
        h = self.shell("t-7-x", branch="squash")
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Delete")
        self.term("t9", "x", cwd=h)
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(h))

    def test_h30_lossless_answer_takes_unmerged_shells_whose_branch_stays(self):
        clean = self.shell("t-7-x")
        unmerged = self.shell("t-8-x", branch="unmerged")
        tree = self.done("t-4")
        write(os.path.join(tree, "README"), "edited\n")
        self.check()
        self.answer("d-wt-batch-1", self.label("d-wt-batch-1", "lossless"))
        self.remove_card("d-wt-batch-1")
        self.assertFalse(os.path.exists(clean))
        self.assertFalse(os.path.exists(unmerged))
        self.assertTrue(os.path.isdir(tree))
        self.assertTrue(self.tip("t-8-x"))

    def test_h24_remove_script_exits_0_but_the_folder_remains(self):
        noop = os.path.join(self.tmp, "noop.sh")
        write(noop, "#!/bin/sh\nexit 0\n")
        os.chmod(noop, 0o755)
        self.profile(remove=noop)
        h = self.shell("t-7-x")
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Delete")
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(h))
        self.assertIn("still there", out + err)

    def test_h19_an_own_name_passes_an_unknown_one_stays(self):
        self.profile(own=["build", "env", ".cache-own"])
        a = self.shell("t-7-x", extra=(".cache-own",))
        b = self.shell("t-8-x", extra=(".unknown",))
        self.check()
        paths = [os.path.realpath(self.dec(c)["worktree"]) for c in self.shell_cards()]
        self.assertEqual(paths, [os.path.realpath(a)])
        self.assertTrue(os.path.isdir(b))


class HolderJournal(ShellBase):
    def test_h25_card_removal_journals_stays(self):
        _h, (pkg,) = self.holder("t-3-x")
        self.add_task("t-3", "done", pkg, [])
        self.check()
        cid = card_find.worktree(self.dir, "t-3")
        self.answer(cid, "Delete")
        code, out, err = self.run_cmd("pa-worktree", "remove", "t-3", "--space", SPACE)
        self.assertEqual(code, 0, out + err)
        self.assertIn("stays: holders are off", self.journal()[-1]["why"])


# ---- U1-U3 a reviewed and merged change request -----------------------------------------------------------------

class Reviewed(ShellBase):
    def record(self, tid, sha, merged="2026-12-10T00:00:00Z", cr="CR-1"):
        led = self.ledger()
        t = next(t for t in led["tasks"] if t["id"] == tid)
        t["changeRequest"] = dict({"id": cr, "reviewedTip": sha}, **({"merged": merged} if merged else {}))
        self.ledger(led)

    def test_u2_squash_merged_with_a_record_is_merged(self):
        self.bind(holders=True)
        h = self.shell("t-7-x", branch="squash")
        self.record("t-7", self.tip("t-7-x"))
        code, out, err = self.standing()
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(h), out)

    def test_u2_one_commit_after_review_is_not_merged(self):
        self.bind(holders=True)
        h = self.shell("t-7-x", branch="squash")
        self.record("t-7", self.tip("t-7-x"))
        sh(self.main, "git", "checkout", "-q", "t-7-x")
        self.commit(self.main, "after.txt", "after\n", "after review")
        sh(self.main, "git", "checkout", "-q", "--detach", "origin/main")
        self.standing()
        self.assertTrue(os.path.isdir(h))

    def test_u2_missing_record_or_not_merged(self):
        self.bind(holders=True)
        h = self.shell("t-7-x", branch="squash")
        self.record("t-7", self.tip("t-7-x"), merged=None)
        self.standing()
        self.assertTrue(os.path.isdir(h))
        self.record("t-7", "0" * 40)
        self.standing()
        self.assertTrue(os.path.isdir(h))

    def test_u2_another_tasks_record_does_not_count(self):
        self.bind(holders=True)
        h = self.shell("t-7-x", branch="squash")
        self.add_task("t-9", "done", None, [], changeRequest={"id": "CR-9", "reviewedTip": self.tip("t-7-x"),
                                                             "merged": "2026-12-10T00:00:00Z"})
        self.standing()
        self.assertTrue(os.path.isdir(h))

    def test_u2_an_active_rule_that_asks_for_every_commit_wins(self):
        self.bind(holders=True)
        h = self.shell("t-7-x", branch="squash")
        self.record("t-7", self.tip("t-7-x"))
        dump({"version": 1, "rules": [{"id": "r-holder", "status": "active", "text": "remove it only when every branch has "
              "all its commits in the main branch", "source": "person", "history": [{"at": wb.SINCE, "by": "person"}]}]},
             os.path.join(self.dir, "rules.json"))
        code, out, err = self.standing()
        self.assertTrue(os.path.isdir(h))
        self.assertIn("rule r-holder", out)

    def test_u2_branch_after_a_plain_worktree(self):
        profile = pa.load_profile("test2")
        tip = self.branch_in_main("t-9", "squash")
        self.add_task("t-9", "done", None, [], changeRequest={"id": "CR", "reviewedTip": tip, "merged": "2026-12-10T00:00:00Z"})
        self.assertTrue(pa_hooks.merged_and_pushed(self.main, profile, "refs/heads/t-9",
                                                   pa_hooks.reviewed_tips(self.dir, ["t-9"])))
        self.assertFalse(pa_hooks.merged_and_pushed(self.main, profile, "refs/heads/t-9"))

    def squashed_package(self, tid, record=True):
        """A holder whose one package's HEAD was squash-merged into main, the status script counting it unpushed."""
        status = os.path.join(self.tmp, "hstatus-unpushed.sh")
        write(status, wb.HSTATUS.replace('"unpushed": 0, "branch": %s', '"unpushed": %s, "branch": %s').replace(
            '"${HSTATUS_UNCOMMITTED:-0}" "$branch"', '"${HSTATUS_UNCOMMITTED:-0}" "${HSTATUS_UNPUSHED:-0}" "$branch"'))
        os.chmod(status, 0o755)
        self.profile(status=status)
        h, (pkg,) = self.holder(tid + "-x", merged=False)
        self.commit(pkg, "w.txt", "w\n", "work")
        tip = sh(pkg, "git", "rev-parse", "HEAD")
        self.commit(self.proj, "w.txt", "w\n", "squash of the work")
        sh(self.proj, "git", "push", "-q", "origin", "main")
        extra = {"changeRequest": {"id": "CR-2", "reviewedTip": tip, "merged": "2026-12-10T00:00:00Z"}} if record else {}
        self.add_task(tid, "done", pkg, [], **extra)
        self.bind(holders=True)
        self.check()
        cid = card_find.worktree(self.dir, tid)
        self.answer(cid, "Delete")
        with mock.patch.dict(os.environ, {"HSTATUS_UNPUSHED": "1"}):
            code, out, err = self.run_cmd("pa-worktree", "remove", tid, "--space", SPACE)
        return h, pkg, code, out + err

    def test_l1_unpushed_count_at_a_reviewed_tip_removes_the_holder(self):
        h, pkg, code, out = self.squashed_package("t-12")
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(h), out)

    def test_l1_unpushed_count_without_a_record_keeps_the_holder(self):
        h, pkg, code, out = self.squashed_package("t-13", record=False)
        self.assertTrue(os.path.isdir(h), out)
        self.assertIn("1 unpushed", out)

    def test_u2_another_tasks_tip_does_not_count_for_a_holder(self):
        status = os.path.join(self.tmp, "hstatus-unpushed.sh")
        write(status, wb.HSTATUS.replace('"unpushed": 0, "branch": %s', '"unpushed": %s, "branch": %s').replace(
            '"${HSTATUS_UNCOMMITTED:-0}" "$branch"', '"${HSTATUS_UNCOMMITTED:-0}" "${HSTATUS_UNPUSHED:-0}" "$branch"'))
        os.chmod(status, 0o755)
        self.profile(status=status)
        h, (pkg,) = self.holder("t-12-x", merged=False)
        self.commit(pkg, "w.txt", "w\n", "work")
        tip = sh(pkg, "git", "rev-parse", "HEAD")
        self.commit(self.proj, "w.txt", "w\n", "squash of the work")
        sh(self.proj, "git", "push", "-q", "origin", "main")
        self.add_task("t-12", "done", pkg, [])
        self.add_task("t-99", "done", None, [], changeRequest={"id": "CR-9", "reviewedTip": tip,
                                                              "merged": "2026-12-10T00:00:00Z"})
        self.bind(holders=True)
        self.check()
        cid = card_find.worktree(self.dir, "t-12")
        self.answer(cid, "Delete")
        with mock.patch.dict(os.environ, {"HSTATUS_UNPUSHED": "1"}):
            code, out, err = self.run_cmd("pa-worktree", "remove", "t-12", "--space", SPACE)
        self.assertTrue(os.path.isdir(h), out + err)
        self.assertIn("1 unpushed", out + err)

    def test_u1_reviewed_records_the_tip_and_merged(self):
        self.shell("t-7-x", branch="squash")
        tip = self.tip("t-7-x")
        code, out, err = self.run_cmd("pa-worktree", "reviewed", "t-7", "--sha", tip, "--cr", "CR-1", "--space", SPACE)
        self.assertEqual(code, 0, out + err)
        cr = next(t for t in self.ledger()["tasks"] if t["id"] == "t-7")["changeRequest"]
        self.assertEqual((cr["id"], cr["reviewedTip"]), ("CR-1", tip))
        self.assertNotIn("merged", cr)
        code, out, err = self.run_cmd("pa-worktree", "reviewed", "t-7", "--sha", tip, "--cr", "CR-1", "--merged",
                                      "2026-12-10T01:02:03Z", "--space", SPACE)
        self.assertEqual(code, 0, out + err)
        cr = next(t for t in self.ledger()["tasks"] if t["id"] == "t-7")["changeRequest"]
        self.assertEqual(cr["merged"], "2026-12-10T01:02:03Z")

    def test_u1_refusals(self):
        self.shell("t-7-x", branch="squash")
        tip = self.tip("t-7-x")
        before = self.ledger()
        for argv in (["t-7", "--sha", tip[:12], "--cr", "C"], ["t-7", "--sha", "1" * 40, "--cr", "C"],
                     ["t-99", "--sha", tip, "--cr", "C"], ["t-7", "--sha", tip, "--cr", "C", "--merged", "yesterday"],
                     ["t-7", "--sha", "-" + tip[1:], "--cr", "C"]):
            code, out, err = self.run_cmd("pa-worktree", "reviewed", *argv, "--space", SPACE)
            self.assertEqual(code, 2, argv)
        self.assertEqual(self.ledger(), before)

    def test_u3_unmerged_lists_blocking_branches(self):
        self.shell("t-7-x", branch="squash")
        self.shell("t-8-x")
        code, out, err = self.run_cmd("pa-worktree", "unmerged", "--space", SPACE)
        self.assertEqual(code, 0, out + err)
        self.assertIn("t-7", out)
        self.assertIn(self.tip("t-7-x"), out)
        self.assertIn("pa-worktree reviewed t-7 --sha " + self.tip("t-7-x"), out)
        self.assertFalse([l for l in out.splitlines() if l.startswith("t-8")], out)
        self.assertNotIn(os.path.join(self.ws, "worktrees", "t-8-x"), out)


class HolderLinks(ShellBase):
    """R7.1: a recorded holder location, or the worktrees folder above it, that is a symlink is no holder; its
    target, which no task recorded, stays."""

    def linked(self):
        target = self.shell("mine", record=False)
        link = os.path.join(self.ws, "worktrees", "t-7-x")
        os.symlink(target, link)
        self.add_task("t-7", "done", None, [], worktrees=[{"path": os.path.join(link, "src", "Pkg"), "job": "pkg",
                                                          "removed": "2026-12-01T00:00:00Z"}])
        return target

    def test_h_symlinked_holder_standing_leaves_its_target(self):
        target = self.linked()
        self.bind(holders=True)
        code, out, err = self.standing()
        self.assertTrue(os.path.isdir(target), out + err)
        self.assertEqual(self.removals(), [], out + err)

    def test_h_symlinked_holder_is_not_carded(self):
        self.linked()
        code, out, err = self.check()
        self.assertEqual(self.shell_cards(), [], out + err)
        self.assertNotIn(os.path.join(self.ws, "worktrees", "mine"), json.dumps([self.dec(f[:-5]) for f in self.files()]))

    def test_h_symlinked_worktrees_folder(self):
        other = os.path.join(self.tmp, "other")
        h = os.path.join(other, "worktrees", "t-7-x")
        write(os.path.join(h, "marker.txt"), "")
        os.makedirs(os.path.join(h, "src"))
        ws2 = os.path.join(self.tmp, "ws2")
        os.makedirs(ws2)
        os.symlink(os.path.join(other, "worktrees"), os.path.join(ws2, "worktrees"))
        self.add_task("t-7", "done", None, [], worktrees=[{"path": os.path.join(ws2, "worktrees", "t-7-x", "src", "Pkg"),
                                                          "job": "pkg", "removed": "2026-12-01T00:00:00Z"}])
        self.bind(holders=True)
        code, out, err = self.standing()
        self.assertTrue(os.path.isdir(h), out + err)
        self.assertEqual(self.removals(), [], out + err)

    def test_h_holder_swapped_for_a_symlink_after_the_card(self):
        h = self.shell("t-7-x")
        self.check()
        cid = self.shell_cards()[0]
        self.answer(cid, "Delete")
        target = os.path.join(self.ws, "worktrees", "mine")
        os.rename(h, target)
        os.symlink(target, h)
        code, out, err = self.remove(cid)
        self.assertNotEqual(code, 0, out + err)
        self.assertTrue(os.path.isdir(target))

    def test_h_live_package_through_a_symlinked_holder_leaves_the_holder(self):
        h, (pkg,) = self.holder("mine")
        link = os.path.join(self.ws, "worktrees", "t-7-x")
        os.symlink(h, link)
        self.add_task("t-7", "done", os.path.join(link, "src", "Pkg"), [])
        self.bind(holders=True)
        code, out, err = self.standing()
        self.assertTrue(os.path.isfile(os.path.join(h, "marker.txt")), out + err)
        self.assertEqual(self.removals(), [], out + err)

    def test_h_holder_lookup_refuses_a_linked_holder_or_worktrees_folder(self):
        profile = pa.load_profile("test2")
        target = self.linked()
        parts = pa_hooks.holder_glob(profile)
        self.assertEqual(pa_hooks.holder_parent(os.path.join(target, "src", "Pkg"), parts, profile), os.path.realpath(target))
        self.assertIsNone(pa_hooks.holder_parent(os.path.join(self.ws, "worktrees", "t-7-x", "src", "Pkg"), parts, profile))
        self.assertIsNone(pa_hooks.holder_parent(os.path.join(self.ws, "worktrees", "t-7-x", "src", "..", "..", "mine",
                                                              "src", "Pkg"), parts, profile))
        self.assertIsNone(pa_hooks.holder_parent("worktrees/mine/src/Pkg", parts, profile))
        self.assertIsNone(pa_hooks.holder_of(os.path.join(self.ws, "worktrees", "t-7-x", "src", "Pkg"), profile))


# ---- R9 no-code gate ----------------------------------------------------------------------------------------------

class NoCode(tw.Base):
    def ready(self, tid="t-3", verdict="Verdict: pass", workers=None, **extra):
        workers = workers if workers is not None else [{"address": "t20", "role": "check"}]
        self.add_task(tid, "review", None, workers, **extra)
        for name, text in (("intent.md", "i\n"), ("FINDINGS.md", "f\n"), ("VERIFY.md", "v\n\nChecked: x\n" + verdict + "\n\n")):
            self.evidence(tid, name, text)

    def gate(self, tid="t-3"):
        return self.run_cmd("pa-gate", tid, "--no-code", "--space", SPACE)

    def test_r9_1_passes(self):
        self.ready()
        code, out, err = self.gate()
        self.assertEqual(code, 0, out + err)
        self.assertIn("PASSED", out)
        g = load(os.path.join(self.dir, "evidence", "t-3", "GATE.json"))
        self.assertEqual((g["phase"], g["passed"]), ("no-code", True))

    def test_h33_must_fix(self):
        self.ready(verdict="Verdict: must fix (1)")
        self.assertEqual(self.gate()[0], 1)

    def test_h34_checker_is_an_author(self):
        self.ready(workers=[{"address": "t20", "role": "check"}, {"address": "t20", "role": "build"}])
        self.assertEqual(self.gate()[0], 1)
        self.ready("t-4", workers=[{"address": "t21", "role": "design"}])
        self.assertEqual(self.gate("t-4")[0], 1)

    def test_h35_a_removed_worktree(self):
        self.ready(worktrees=[{"path": "/x/y", "job": "main", "removed": "2026-12-01T00:00:00Z"}])
        self.assertEqual(self.gate()[0], 1)

    def test_h36_empty_findings(self):
        self.ready()
        self.evidence("t-3", "FINDINGS.md", "  \n")
        self.assertEqual(self.gate()[0], 1)

    def test_verifier_counts(self):
        self.ready(workers=[{"address": "t20", "role": "verifier"}, {"address": "t21", "role": "build"}])
        self.assertEqual(self.gate()[0], 0)


# ---- R6 disk warning and report ----------------------------------------------------------------------------------

class Disk(tw.Base):
    def setUp(self):
        super().setUp()
        self.use = {"used": 50 * G, "size": 100 * G}
        p = mock.patch.object(pa_hooks, "fs_use", lambda path: (self.use["used"], self.use["size"],
                                                               100.0 * self.use["used"] / self.use["size"]))
        p.start()
        self.addCleanup(p.stop)
        self.jobs = os.path.join(self.tmp, "jobs")
        p2 = mock.patch.object(pa, "JOBS", self.jobs)
        p2.start()
        self.addCleanup(p2.stop)
        self.state = os.path.join(pa.ROOT, "disk.json")

    def warn(self):
        return pa_hooks.disk_warning()

    def test_r6_1_one_filesystem_watched_once(self):
        self.assertEqual(len(pa_hooks.watched()), 1)

    def test_h12_exactly_80_no_warning(self):
        self.use.update(used=80 * G)
        self.assertEqual(self.warn(), [])
        self.use.update(used=int(80.1 * G))
        lines = self.warn()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^disk \S+: 80\.1% used \(80\.1G of 100\.0G\); pa-doctor --disk lists what is where$")

    def test_h9_missing_malformed_non_object(self):
        for text in (None, "{not json", "[]", '{"version": 1, "fs": []}'):
            with self.subTest(text=text):
                if os.path.exists(self.state):
                    os.unlink(self.state)
                if text is not None:
                    write(self.state, text)
                self.use.update(used=60 * G)
                self.assertEqual(self.warn(), [])
                self.assertIsInstance(load(self.state)["fs"], dict)

    def test_h10_low_point_then_growth_then_reset(self):
        self.use.update(used=50 * G)
        self.warn()
        self.use.update(used=45 * G)
        self.assertEqual(self.warn(), [])
        # The low point's time has whole seconds, so the fixture's files may be older than it: the grown file's
        # time is set from the recorded one, not from the clock.
        since = min(pa_hooks.stamp_time(e["at"])[0].timestamp() for e in load(self.state)["fs"].values())
        grown = os.path.join(self.dir, "evidence", "t-1", "big.bin")
        write(grown, "x" * 4096)
        os.utime(grown, (since + 1, since + 1))
        self.use.update(used=55 * G)
        lines = self.warn()
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], r"^disk \S+: grew 10\.0G since \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ; most in space S ")
        self.use.update(used=56 * G)
        self.assertEqual(self.warn(), [])

    def test_h11_9_9_is_no_growth_warning(self):
        self.warn()
        self.use.update(used=int(59.9 * G))
        self.assertEqual(self.warn(), [])

    def test_r6_4_names_the_space_with_new_files(self):
        self.warn()
        state = load(self.state)
        for e in state["fs"].values():
            e["at"] = "2020-01-01T00:00:00Z"
        dump(state, self.state)
        write(os.path.join(self.dir, "evidence", "t-1", "big.bin"), "x" * 4096)
        self.use.update(used=70 * G)
        line = self.warn()[0]
        self.assertIn("most in space S", line)

    def test_r6_4_no_space_has_bytes(self):
        self.warn()
        state = load(self.state)
        for e in state["fs"].values():
            e["at"] = "2999-01-01T00:00:00Z"
        dump(state, self.state)
        self.use.update(used=70 * G)
        self.assertIn("no space's folders", self.warn()[0])

    def test_h13_walk_survives_a_loop_and_an_unreadable_folder(self):
        root = os.path.join(self.tmp, "walk")
        write(os.path.join(root, "a", "f"), "x" * 10)
        os.symlink(root, os.path.join(root, "a", "loop"))
        locked = os.path.join(root, "locked")
        write(os.path.join(locked, "g"), "y")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        size, skipped, partial = pa_hooks.walk_size([root], time.monotonic() + 60)
        self.assertGreater(size, 0)
        self.assertEqual(skipped, 1)
        self.assertFalse(partial)
        size, skipped, partial = pa_hooks.walk_size([root], time.monotonic() - 1)
        self.assertTrue(partial)

    def report(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            code = pa_hooks.disk_report()
        return code, out.getvalue()

    def test_h14_report_writes_nothing(self):
        self.warn()
        before = (os.stat(self.state).st_mtime_ns, os.stat(self.dir).st_mtime_ns, open(self.state).read())
        time.sleep(0.01)
        code, out = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(before, (os.stat(self.state).st_mtime_ns, os.stat(self.dir).st_mtime_ns, open(self.state).read()))
        self.assertIn("sp1", out)
        self.assertIn("evidence", out)

    def test_h15_temp_items_by_task_id(self):
        tmpdir = os.path.join(self.tmp, "sys-tmp")
        write(os.path.join(tmpdir, "t-12-foo", "f"), "x" * 8192)
        write(os.path.join(tmpdir, "cdk.out1", "f"), "x" * 8192)
        write(os.path.join(tmpdir, "small"), "x")
        with mock.patch.object(pa_hooks, "temp_folders", lambda: [tmpdir]), mock.patch.object(pa_hooks, "TEMP_MIN", 8192):
            code, out = self.report()
        self.assertIn("t-12", out)
        self.assertIn("no task id", out)
        self.assertIn("cdk.out1", out)
        self.assertNotIn("small", out)

    def test_r6_5_doctor_prints_the_warning(self):
        self.use.update(used=90 * G)
        out = io.StringIO()
        saved = sys.argv
        sys.argv = ["pa-doctor", "--space", SPACE]
        try:
            with mock.patch.object(pa, "_HOOKS", [pa_hooks]), mock.patch("sys.stdout", out):
                try:
                    pa.main()
                except SystemExit:
                    pass
        finally:
            sys.argv = saved
        self.assertIn("% used", out.getvalue())

    def test_r6_5_worktree_check_prints_the_warning(self):
        self.use.update(used=90 * G)
        code, out, err = self.run_cmd("pa-worktree", "check", "--space", SPACE)
        self.assertIn("90.0% used", out)


class DiskDf(tw.Base):
    """R6.1-R6.2: a filesystem is named by the mount point df gives for the watched path, with df's used and size
    (on a Mac the home folder's own APFS volume, not the container statvfs reads). df is a stub on PATH."""

    def stub(self, line, code=0):
        bin_ = os.path.join(self.tmp, "bin")
        write(os.path.join(bin_, "df"), "#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
              "echo '{}'\nexit {}\n".format(line, code))
        os.chmod(os.path.join(bin_, "df"), 0o755)
        p = mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ.get("PATH", "")})
        p.start()
        self.addCleanup(p.stop)

    def test_r6_1_home_volume_by_its_own_mount_and_df_numbers(self):
        self.stub("/dev/disk3s1   482797652 143478104 278387244    35%    /data/home-volume")
        self.assertEqual(list(pa_hooks.watched()), ["/data/home-volume"])
        self.assertEqual(pa_hooks.fs_use(self.tmp), (143478104 * 1024, 482797652 * 1024,
                                                     100.0 * 143478104 / (143478104 + 278387244)))

    def test_r6_2_the_percent_is_dfs_used_of_used_and_available(self):
        self.stub("/dev/disk3s1 1000000000 600000000 100000000 86% /data/home-volume")
        line = pa_hooks.disk_warning()[0]
        self.assertTrue(line.startswith("disk /data/home-volume: 85.7% used (572.2G of 953.7G)"), line)

    def test_r6_1_a_mount_point_with_spaces(self):
        self.stub("/dev/disk4s1 1000000000 900000000 100000000 90% /media/My Disk")
        self.assertEqual(list(pa_hooks.watched()), ["/media/My Disk"])
        self.assertTrue(pa_hooks.disk_warning()[0].startswith("disk /media/My Disk: 90.0% used ("))

    def test_r6_2_df_failing_gives_no_line(self):
        self.stub("garbage", code=1)
        self.assertEqual(pa_hooks.watched(), {})
        self.assertEqual(pa_hooks.disk_warning(), [])
        with self.assertRaises(OSError):
            pa_hooks.fs_use(self.tmp)


if __name__ == "__main__":
    unittest.main()

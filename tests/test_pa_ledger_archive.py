"""Unit tests for pa-ledger archive and the readers of ledger-archive.json.

Run: python3 -m unittest -v tests/test_pa_ledger_archive.py
Uses test_pa_worker's temp homes and stub hc (its module setup runs here too): only temp spaces are read or written.
Done tasks whose work is over move from ledger.json to ledger-archive.json; readers that need a done task read both
(the live copy wins on id); readers of live work read ledger.json only.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import unittest

import test_pa_worker as w
from test_pa_worker import Base, dump, load, raw, write, pa, pa_hooks

setUpModule = w.setUpModule
tearDownModule = w.tearDownModule


def _load(name):
    """A tool module loaded against test_pa_worker's pa (and pa_hooks)."""
    saved = {k: sys.modules.get(k) for k in ("pa", "pa_hooks")}
    sys.modules["pa"], sys.modules["pa_hooks"] = pa, pa_hooks
    try:
        spec = importlib.util.spec_from_file_location(name, os.path.join(w.TOOLS, name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


pa_costs = _load("pa_costs")
pa_launch = _load("pa_launch")

U1, U2 = "2026-12-01T10:00:00Z", "2026-12-02T10:00:00Z"
STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


def done(tid, **extra):
    """A done task whose work is over: every worker finished, no worktree, updated U1."""
    return dict({"id": tid, "title": "Title of {}".format(tid), "state": "done", "worktree": None,
                 "workers": [{"address": "t5", "role": "build", "name": "{}-w".format(tid), "finished": True}],
                 "created": U1, "updated": U1}, **extra)


class LedgerBase(Base):
    def setUp(self):
        super().setUp()
        self.saved_env = {k: os.environ.pop(k, None) for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX", "HC_TERMINAL_ID")}
        self.cwd = os.getcwd()
        os.chdir(w.TMP)  # no task record above the test's folder

    def tearDown(self):
        os.chdir(self.cwd)
        for k, v in self.saved_env.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        super().tearDown()

    @property
    def apath(self):
        return os.path.join(self.dir, "ledger-archive.json")

    def tasks(self, *tasks):
        self.ledger({"version": 1, "passCount": 3, "tasks": list(tasks)})

    def archive(self, *tasks, text=None):
        if text is not None:
            write(self.apath, text)
        else:
            dump({"version": 1, "tasks": list(tasks)}, self.apath)

    def archived(self):
        return load(self.apath)["tasks"] if os.path.exists(self.apath) else []

    def live_ids(self):
        return [t.get("id") for t in self.ledger()["tasks"]]

    def run_pa(self, kind, *argv):
        out, err, code = io.StringIO(), io.StringIO(), 0
        saved = sys.argv
        sys.argv = [kind] + list(argv)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    pa.main()
                except pa.Problem as e:
                    print("{}: {}".format(kind, e), file=sys.stderr)
                    code = 2
                except SystemExit as e:
                    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 2)
        finally:
            sys.argv = saved
        return code, out.getvalue(), err.getvalue()

    def run_archive(self, *argv):
        return self.run_pa("pa-ledger", "archive", "--space", "sp1", *argv)

    def snapshot(self):
        return {name: raw(os.path.join(self.dir, name)) for name in ("ledger.json", "ledger-archive.json", "journal.jsonl")}


class Moves(LedgerBase):
    def test_a_done_task_whose_work_is_over_moves(self):
        self.tasks(done("t-1"), {"id": "t-2", "title": "Two", "state": "queued", "workers": []})
        before = pa.now()
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertIn("t-1", out)
        self.assertNotIn("t-2", out)
        self.assertEqual(self.live_ids(), ["t-2"])
        doc = load(self.apath)
        self.assertEqual(doc["version"], 1)
        self.assertEqual([t["id"] for t in doc["tasks"]], ["t-1"])
        moved = doc["tasks"][0]
        self.assertRegex(moved["archived"], STAMP)
        self.assertGreaterEqual(moved["archived"], before)
        self.assertEqual({k: v for k, v in moved.items() if k != "archived"}, done("t-1"))
        self.assertEqual(self.ledger()["passCount"], 3)  # the rest of the ledger is kept
        line = self.journal()[-1]
        self.assertEqual((line["trigger"], line["tasks"]), ("archive", ["t-1"]))
        self.assertRegex(line["at"], STAMP)

    def test_removed_worktrees_and_no_workers_move(self):
        self.tasks(done("t-1", worktrees=[{"path": "/w/a", "job": "main", "removed": U1},
                                          {"path": "/w/b", "job": "fix", "removed": U2}]),
                   done("t-3", workers=[]))
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), [])
        self.assertEqual([t["id"] for t in self.archived()], ["t-1", "t-3"])

    def test_appends_to_an_existing_archive(self):
        self.archive(dict(done("t-0"), archived=U1))
        self.tasks(done("t-1"))
        self.assertEqual(self.run_archive()[0], 0)
        self.assertEqual([t["id"] for t in self.archived()], ["t-0", "t-1"])
        self.assertEqual(self.archived()[0]["archived"], U1)

    def test_nothing_to_move_writes_nothing(self):
        self.tasks({"id": "t-1", "state": "queued", "workers": []})
        before = self.snapshot()
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.snapshot(), before)


class StaysLive(LedgerBase):
    def setUp(self):
        super().setUp()
        dump({"id": "d-1", "task": "t-card", "question": "Q?", "options": [{"label": "A"}], "status": "open"},
             os.path.join(self.dir, "decisions", "d-1.json"))
        dump({"id": "d-2", "task": "t-ok", "question": "Q?", "options": [{"label": "A"}], "status": "answered"},
             os.path.join(self.dir, "decisions", "d-2.json"))
        dump({"version": 1, "repos": {"/r": {"planned": [{"task": "t-planned"}], "entries": [{"task": "t-entry"}],
                                             "left": [{"task": "t-ok"}], "merged": [{"task": "t-ok"}]}}},
             os.path.join(self.dir, "queue.json"))

    def test_each_condition_keeps_it(self):
        cases = {
            "t-review": done("t-review", state="review"),
            "t-unfinished": done("t-unfinished", workers=[{"address": "t5", "finished": True}, {"address": "t6"}]),
            "t-badworker": done("t-badworker", workers=["t5"]),
            "t-tree": done("t-tree", worktree="/w/tree"),
            "t-entry-tree": done("t-entry-tree", worktrees=[{"path": "/w/a", "job": "main"}]),
            "t-one-left": done("t-one-left", worktrees=[{"path": "/w/a", "job": "main", "removed": U1}, {"path": "/w/b", "job": "fix"}]),
            "t-keep": done("t-keep", worktrees=[{"path": "/w/k", "job": "main", "keep": True}]),
            "t-extra": done("t-extra", extraWorktrees=["/w/x"]),
            "t-planned": done("t-planned"),
            "t-entry": done("t-entry"),
            "t-card": done("t-card"),
        }
        self.tasks(*cases.values(), done("t-ok"))
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), list(cases))
        self.assertEqual([t["id"] for t in self.archived()], ["t-ok"])

    def test_broken_queue_file_refused(self):
        write(os.path.join(self.dir, "queue.json"), "{not json")
        self.tasks(done("t-ok"))
        before = self.snapshot()
        code, out, err = self.run_archive()
        self.assertEqual(code, 2)
        self.assertIn("queue.json", err)
        self.assertEqual(self.snapshot(), before)


class BadIds(LedgerBase):
    BAD = ["../t-1", "-t", "", 5, None, "t 1", "t/1"]

    def test_never_moved(self):
        self.tasks(*[done(i) for i in self.BAD])
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), self.BAD)
        self.assertEqual(self.archived(), [])

    def test_never_read_from_the_archive(self):
        self.archive(*[done(i) for i in self.BAD], done("t-ok"))
        self.tasks()
        self.assertEqual([t["id"] for t in pa.all_tasks(self.dir)], ["t-ok"])

    def test_doctor_reports_them(self):
        self.archive(done("../t-1"), done("-t"))
        self.tasks(done("t/1"))
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1")
        self.assertEqual(code, 1, out + err)
        for bad in ("'../t-1'", "'-t'", "'t/1'"):
            self.assertTrue(any(bad in l and "PROBLEM" in l for l in out.splitlines()), (bad, out))


class BothFiles(LedgerBase):
    """A task in both files: after a crash between the two writes, or a ledger.last-good.json restore."""

    def test_readers_take_the_live_copy(self):
        self.archive(dict(done("t-1", title="archived copy", updated=U2), archived=U2), done("t-9"))
        self.tasks(done("t-1", title="live copy"), {"id": "t-2", "state": "queued"})
        got = pa.all_tasks(self.dir)
        self.assertEqual([t["id"] for t in got], ["t-1", "t-2", "t-9"])
        self.assertEqual(got[0]["title"], "live copy")

    def test_later_archive_copy_kept(self):
        self.archive(dict(done("t-1", title="archived copy", updated=U2), archived=U2))
        self.tasks(done("t-1", title="live copy", updated=U1))
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), [])
        self.assertEqual([(t["id"], t["title"], t["archived"]) for t in self.archived()], [("t-1", "archived copy", U2)])
        self.assertEqual(self.journal()[-1]["tasks"], ["t-1"])

    def test_later_live_copy_kept(self):
        self.archive(dict(done("t-1", title="archived copy", updated=U1), archived=U1))
        self.tasks(done("t-1", title="live copy", updated=U2))
        self.assertEqual(self.run_archive()[0], 0)
        self.assertEqual(self.live_ids(), [])
        got = self.archived()
        self.assertEqual([(t["id"], t["title"]) for t in got], [("t-1", "live copy")])
        self.assertNotEqual(got[0]["archived"], U1)

    def test_tie_or_unparsable_takes_live(self):
        for live_updated, archived_updated in ((U1, U1), ("yesterday", U2), (U2, "soon"), (None, U2), (7, U2)):
            with self.subTest(live=live_updated, archived=archived_updated):
                self.archive(dict(done("t-1", title="archived copy", updated=archived_updated), archived=U1))
                self.tasks(done("t-1", title="live copy", updated=live_updated))
                self.assertEqual(self.run_archive()[0], 0)
                self.assertEqual(self.live_ids(), [])
                self.assertEqual([t["title"] for t in self.archived()], ["live copy"])

    def test_later_live_copy_that_cannot_move_stays_live(self):
        dump({"id": "d-1", "task": "t-1", "question": "Q?", "options": [{"label": "A"}], "status": "open"},
             os.path.join(self.dir, "decisions", "d-1.json"))
        self.archive(dict(done("t-1", title="archived copy", updated=U1), archived=U1))
        self.tasks(done("t-1", title="live copy", updated=U2))
        self.assertEqual(self.run_archive()[0], 0)
        self.assertEqual(self.live_ids(), ["t-1"])
        self.assertEqual(self.archived(), [])

    def test_reopened_task_live_wins_and_archive_copy_goes(self):
        self.archive(dict(done("t-1", title="archived copy", updated=U2), archived=U2))
        self.tasks(dict(done("t-1", title="reopened"), state="queued", updated=U1))
        self.assertEqual(pa.all_tasks(self.dir)[0]["state"], "queued")
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), ["t-1"])
        self.assertEqual(self.ledger()["tasks"][0]["title"], "reopened")
        self.assertEqual(self.archived(), [])


class BrokenArchive(LedgerBase):
    def broken(self):
        target = os.path.join(self.tmp, "elsewhere.json")
        dump({"version": 1, "tasks": [done("t-9")]}, target)
        return {"empty": "", "not json": "{nope", "a list": "[]", "tasks not a list": '{"version": 1, "tasks": 3}',
                "symlink": target}

    def put(self, name, value):
        if os.path.lexists(self.apath):
            os.unlink(self.apath)
        if name == "symlink":
            os.symlink(value, self.apath)
        else:
            self.archive(text=value)

    def test_missing_is_no_archive(self):
        self.assertEqual(pa.read_ledger_archive(self.dir), ([], None))
        self.tasks({"id": "t-1", "state": "queued"})
        self.assertEqual([t["id"] for t in pa.all_tasks(self.dir)], ["t-1"])

    def test_readers_see_no_archive_and_the_tool_refuses(self):
        for name, value in self.broken().items():
            with self.subTest(name):
                self.put(name, value)
                self.tasks(done("t-1"))
                tasks, problem = pa.read_ledger_archive(self.dir)
                self.assertEqual(tasks, [])
                self.assertTrue(problem)
                self.assertEqual([t["id"] for t in pa.all_tasks(self.dir)], ["t-1"])
                before = self.snapshot()
                code, out, err = self.run_archive()
                self.assertEqual(code, 2, out + err)
                self.assertIn("ledger-archive.json", err)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(os.path.islink(self.apath), name == "symlink")
                code, out, err = self.run_pa("pa-doctor", "--space", "sp1")
                self.assertTrue(any(l.strip().startswith("PROBLEM ledger-archive.json") for l in out.splitlines()), out)

    def test_duplicate_ids_first_read_and_reported(self):
        self.archive(done("t-1", title="first"), done("t-1", title="second"))
        self.tasks(done("t-2"))
        self.assertEqual([t["title"] for t in pa.all_tasks(self.dir)], ["Title of t-2", "first"])
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1")
        self.assertTrue(any("PROBLEM ledger-archive.json" in l and "share an id" in l for l in out.splitlines()), out)
        self.assertEqual(self.run_archive()[0], 0)
        self.assertEqual([t["title"] for t in self.archived()], ["first", "second", "Title of t-2"])  # nothing dropped

    def test_doctor_notes_a_task_in_both_files(self):
        self.archive(done("t-1"))
        self.tasks(done("t-1"))
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1")
        self.assertIn("t-1", next(l for l in out.splitlines() if "in both ledger.json and ledger-archive.json" in l))
        self.assertFalse(any("PROBLEM" in l and "t-1" in l for l in out.splitlines()), out)

    def test_doctor_reports_an_archived_task_not_done(self):
        self.archive(dict(done("t-1"), state="queued"))
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1")
        self.assertTrue(any("PROBLEM ledger-archive.json" in l and "t-1" in l for l in out.splitlines()), out)


class DryRunAndWorkers(LedgerBase):
    def test_dry_run_writes_nothing(self):
        self.tasks(done("t-1"))
        before = self.snapshot()
        code, out, err = self.run_archive("--dry-run")
        self.assertEqual(code, 0, out + err)
        self.assertIn("t-1", out)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.lexists(self.apath))

    def test_a_ledger_worker_terminal_is_refused(self):
        self.tasks(done("t-1"), {"id": "t-2", "state": "in-progress", "workers": [{"address": "t77", "role": "build"}]})
        os.environ["HC_TERMINAL_ID"] = "t77"
        before = self.snapshot()
        code, out, err = self.run_archive()
        self.assertEqual(code, 2, out + err)
        self.assertIn("workers do not run pa-ledger", err)
        self.assertEqual(self.snapshot(), before)

    def test_a_worktree_with_a_task_record_is_refused(self):
        tree = os.path.join(self.tmp, "wt")
        dump({"task": "t-2", "space": "sp1"}, os.path.join(tree, ".claude", "pa-task.json"))
        os.makedirs(os.path.join(tree, "src"))
        os.chdir(os.path.join(tree, "src"))
        self.tasks(done("t-1"))
        before = self.snapshot()
        code, out, err = self.run_archive()
        self.assertEqual(code, 2, out + err)
        self.assertIn("workers do not run pa-ledger", err)
        self.assertEqual(self.snapshot(), before)


class TaskMovesBack(LedgerBase):  # pa-task on an archived id
    def setUp(self):
        super().setUp()
        self.archive(dict(done("t-1"), archived=U2), dict(done("t-8"), archived=U2))
        self.tasks({"id": "t-2", "state": "queued", "workers": []})

    def back_line(self):
        return [l for l in self.journal() if l.get("trigger") == "archive" and l.get("tasks") == ["t-1"]]

    def test_reopen(self):
        code, out, err = self.run_pa("pa-task", "reopen", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, out + err)
        task = next(t for t in self.ledger()["tasks"] if t["id"] == "t-1")
        self.assertEqual(task["state"], "queued")
        self.assertNotIn("archived", task)
        self.assertEqual([t["id"] for t in self.archived()], ["t-8"])
        self.assertEqual(len(self.back_line()), 1)

    def test_done_moves_it_back_even_when_nothing_else_changes(self):
        code, out, err = self.run_pa("pa-task", "done", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, out + err)
        self.assertIn("already done", out)
        self.assertEqual(self.live_ids(), ["t-2", "t-1"])
        self.assertEqual([t["id"] for t in self.archived()], ["t-8"])

    def test_delete_goes_to_trash(self):
        code, out, err = self.run_pa("pa-task", "delete", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), ["t-2"])
        self.assertEqual([t["id"] for t in self.archived()], ["t-8"])
        trash = os.listdir(os.path.join(self.dir, "trash"))
        self.assertEqual(len(trash), 1)
        self.assertTrue(trash[0].startswith("t-1@"))
        self.assertNotIn("archived", load(os.path.join(self.dir, "trash", trash[0], "task.json")))

    def test_list_moves_nothing(self):
        before = self.snapshot()
        self.assertEqual(self.run_pa("pa-task", "list", "--space", "sp1")[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_unknown_id_still_refused(self):
        code, out, err = self.run_pa("pa-task", "reopen", "t-404", "--space", "sp1")
        self.assertEqual(code, 2)
        self.assertIn("no task t-404", err)


class Readers(LedgerBase):
    def test_all_tasks_takes_given_live_tasks(self):
        self.archive(done("t-9"), done("t-1"))
        self.tasks(done("t-5"))
        self.assertEqual([t["id"] for t in pa.all_tasks(self.dir, [{"id": "t-1", "state": "queued"}])], ["t-1", "t-9"])

    def test_costs_task_for_names_an_archived_task(self):
        self.archive(done("fix-a"))
        self.tasks()
        self.assertEqual(pa_costs.task_for(self.dir, "fix-a-build"), "fix-a")

    def test_costs_space_facts_see_archived_tasks(self):
        self.archive(done("t-9"))
        self.tasks(done("t-1"))
        ledger, _journal = pa_costs.space_facts({"directory": self.dir})
        self.assertEqual([t["id"] for t in ledger["tasks"]], ["t-1", "t-9"])

    def test_gate_finds_an_archived_task(self):
        self.archive(done("t-9"))
        self.tasks()
        out, err = io.StringIO(), io.StringIO()
        args = argparse.Namespace(task="t-9", space="sp1", phase="plan", job=None)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                pa_hooks.cmd_gate(args)
            except SystemExit:
                pass
        self.assertIn("pa-gate t-9", out.getvalue())

    def test_launcher_runs_it_from_pa(self):
        self.assertEqual(pa_launch.COMMANDS.get("pa-ledger"), "pa")


class RoundTwo(LedgerBase):  # REVIEW-archive F1, F3, F4; VERIFY-archive limit 2
    def evidence(self, tid):
        write(os.path.join(self.dir, "evidence", tid, "VERIFY.md"), "ok\n")

    def test_list_shows_an_archived_task_and_its_evidence_is_not_orphaned(self):  # F1
        self.archive(dict(done("t-9"), archived=U2))
        self.tasks({"id": "t-2", "title": "Two", "state": "queued", "workers": []})
        self.evidence("t-9")
        self.evidence("t-gone")
        code, out, err = self.run_pa("pa-task", "list", "--space", "sp1")
        self.assertEqual(code, 0, out + err)
        rows = out.splitlines()
        self.assertTrue(any(r.startswith("t-9\tdone\t") for r in rows), out)
        self.assertFalse(any(r.startswith("(no task)") and "evidence/t-9 " in r for r in rows), out)
        self.assertTrue(any(r.startswith("(no task)") and "evidence/t-gone " in r for r in rows), out)

    def test_list_live_copy_wins(self):  # F1
        self.archive(dict(done("t-2"), title="Old copy", archived=U2))
        self.tasks({"id": "t-2", "title": "Two", "state": "queued", "workers": []})
        out = self.run_pa("pa-task", "list", "--space", "sp1")[1]
        self.assertEqual([r.split("\t")[:2] for r in out.splitlines() if r.startswith("t-2")], [["t-2", "queued"]])

    def test_recorded_paths_read_the_archive(self):  # F1 class: a removed worktree of an archived task stays recorded
        self.archive(dict(done("t-9"), worktrees=[{"path": "/wt/t-9", "removed": U1}]))
        self.tasks()
        paths, unreadable = pa_hooks.recorded_paths(self.dir, {})
        self.assertIn(os.path.realpath("/wt/t-9"), paths)
        self.assertEqual(unreadable, [])

    def test_recorded_paths_broken_archive_is_unreadable(self):  # F1 class: fails closed, as a broken ledger does
        self.archive(text="{nope")
        self.tasks()
        _paths, unreadable = pa_hooks.recorded_paths(self.dir, {})
        self.assertEqual([(u[0], u[2]) for u in unreadable], [("sp1", pa.LEDGER_ARCHIVE)])

    def test_old_branches_read_the_archive(self):  # F1 class: removed worktrees of archived tasks are looked at
        self.archive(dict(done("t-9"), worktrees=[{"path": "/wt/t-9", "removed": U1}]))
        self.tasks()
        seen = []
        saved = pa_hooks.card_listing
        pa_hooks.card_listing = lambda d: seen.append(d) or {}
        try:
            pa_hooks.old_branches(self.dir, {}, {}, {})
        finally:
            pa_hooks.card_listing = saved
        self.assertEqual(seen, [self.dir])

    def restore_world(self):
        trash = os.path.join(self.dir, "trash", "t-1@2026-12-01T100000Z")
        dump(done("t-1", state="queued"), os.path.join(trash, "task.json"))
        os.makedirs(os.path.join(trash, "decisions"))
        self.archive(dict(done("t-1"), archived=U2), dict(done("t-8"), archived=U2))
        self.tasks({"id": "t-2", "state": "queued", "workers": []})

    def test_restore_drops_the_archive_copy(self):  # F3
        self.restore_world()
        code, out, err = self.run_pa("pa-task", "restore", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), ["t-2", "t-1"])
        self.assertEqual([t["id"] for t in self.archived()], ["t-8"])
        lines = [l for l in self.journal() if l.get("trigger") == "archive" and l.get("dropped") == ["t-1"]]
        self.assertEqual(len(lines), 1, self.journal())

    def test_restore_without_an_archive_copy_writes_no_archive(self):  # F3 guard
        self.restore_world()
        self.archive(dict(done("t-8"), archived=U2))
        before = raw(self.apath)
        self.assertEqual(self.run_pa("pa-task", "restore", "t-1", "--space", "sp1")[0], 0)
        self.assertEqual(raw(self.apath), before)
        self.assertFalse([l for l in self.journal() if l.get("dropped")])

    def test_archive_line_carries_pass_and_ledger_updated_is_set(self):  # F4
        self.tasks(done("t-1"))
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        line = [l for l in self.journal() if l.get("by") == "pa-ledger"][-1]
        self.assertEqual(line["pass"], 3)
        self.assertEqual(self.ledger()["updated"], line["at"])

    def test_a_removed_entry_for_the_worktree_path_counts_as_removed(self):  # VERIFY limit 2
        self.tasks(done("t-1", worktree="/wt/t-1", worktrees=[{"path": "/wt/t-1", "removed": U1}]),
                   done("t-3", worktree="/wt/t-3", worktrees=[{"path": "/wt/t-3"}]),
                   done("t-4", worktree="/wt/t-4"))
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), ["t-3", "t-4"])
        self.assertEqual(self.archived()[0]["worktree"], "/wt/t-1")  # nulls nothing itself


class RoundThree(LedgerBase):  # REVIEW-archive round 2 N1; VERIFY-archive round 2 limit
    def test_keep_stays_live_even_when_its_entry_is_marked_removed(self):  # N1: keep is read before removed entries go
        self.tasks(done("t-1", worktree="/wt/t-1", keepWorktree=True, worktrees=[{"path": "/wt/t-1", "removed": U1}]),
                   done("t-2", worktree="/wt/t-2", worktrees=[{"path": "/wt/t-2", "keep": True, "removed": U1}]),
                   done("t-3", worktree="/wt/t-3", worktrees=[{"path": "/wt/t-3", "removed": U1}]))
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), ["t-1", "t-2"])
        self.assertEqual([t["id"] for t in self.archived()], ["t-3"])

    def test_restore_leaves_a_broken_or_symlinked_archive_alone(self):  # limit: archive_doc gives None, restore skips it
        target = os.path.join(self.tmp, "elsewhere.json")
        for name in ("not json", "symlink"):
            with self.subTest(name):
                RoundTwo.restore_world(self)
                os.unlink(self.apath)
                dump({"version": 1, "tasks": [dict(done("t-1"), archived=U2)]}, target)
                if name == "symlink":
                    os.symlink(target, self.apath)
                else:
                    write(self.apath, '{"tasks": [{"id": "t-1"}')
                before, target_before = raw(self.apath), raw(target)
                code, out, err = self.run_pa("pa-task", "restore", "t-1", "--space", "sp1")
                self.assertEqual(code, 0, out + err)
                self.assertIn("t-1", self.live_ids())
                self.assertEqual(os.path.islink(self.apath), name == "symlink")
                self.assertEqual((raw(self.apath), raw(target)), (before, target_before))
                self.assertFalse([l for l in self.journal() if l.get("dropped")])
                os.unlink(self.apath)

    def test_a_removed_entry_matches_other_spellings_of_the_worktree_path(self):  # limit 2: ~, trailing /, symlink
        real = os.path.join(self.tmp, "wt-real")
        os.makedirs(real)
        link = os.path.join(self.tmp, "wt-link")
        os.symlink(real, link)
        home = os.path.expanduser("~/pa-t211-none/wt")
        self.tasks(done("t-1", worktree="~/pa-t211-none/wt", worktrees=[{"path": home, "removed": U1}]),
                   done("t-2", worktree=home, worktrees=[{"path": "~/pa-t211-none/wt", "removed": U1}]),
                   done("t-3", worktree="/wt/t-3/", worktrees=[{"path": "/wt/t-3", "removed": U1}]),
                   done("t-4", worktree="/wt/t-4", worktrees=[{"path": "/wt/t-4/", "removed": U1}]),
                   done("t-5", worktree=link, worktrees=[{"path": real, "removed": U1}]),
                   done("t-6", worktree=real, worktrees=[{"path": link + "/", "removed": U1}]),
                   done("t-7", worktree="/wt/t-7", worktrees=[{"path": "/wt/t-7x", "removed": U1}]))
        code, out, err = self.run_archive()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.live_ids(), ["t-7"])


if __name__ == "__main__":
    unittest.main()

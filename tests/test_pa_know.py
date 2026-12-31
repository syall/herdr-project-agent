"""pa-know: question records, the evidence index, the one search, pa-gate --question and the question entry's ride
through the worker tools.

Run: python3 -m unittest -v tests/test_pa_know.py
Temp homes only (test_pa_worker's): a space sp1 (and sp2 where a test needs two), hc stubbed; no real state is read.
"""
import base64
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_pa_worker as tw  # noqa: E402
from test_pa_worker import dump, load, raw, write, pa, pa_hooks  # noqa: E402

setUpModule = tw.setUpModule
tearDownModule = tw.tearDownModule


def _load(name):
    saved = {k: sys.modules.get(k) for k in ("pa", "pa_hooks")}
    sys.modules["pa"], sys.modules["pa_hooks"] = pa, pa_hooks
    try:
        spec = importlib.util.spec_from_file_location(name, os.path.join(tw.TOOLS, name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


pa_know = _load("pa_know")
pa_know.DENY_PATHS = pa_hooks.DENY_PATHS
pa_places = _load("pa_places")
TOOLS = os.path.realpath(tw.TOOLS)
KNOW_FILE = os.path.join("knowledge", "q-1.json")


def snapshot(folder):
    """{relative path: bytes or 'link'} of everything under folder (a missing folder: {})."""
    out = {}
    for d, dirs, files in os.walk(folder):
        for n in dirs + files:
            p = os.path.join(d, n)
            out[os.path.relpath(p, folder)] = "link" if os.path.islink(p) else (raw(p) if os.path.isfile(p) else "dir")
    return out


class KnowBase(tw.Base):
    def setUp(self):
        super().setUp()
        self.term("t0", "PA", labels={"herdr.pa": "sp1"})
        env = mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t0"})
        env.start()
        self.addCleanup(env.stop)
        mods = mock.patch.dict(sys.modules, {"pa_know": pa_know})
        mods.start()
        self.addCleanup(mods.stop)
        self.add_task("t-1", "in-progress")
        self.evidence("t-1", "FINDINGS.md", "# Findings of t-1\n\nCR approvals need two reviewers.\n")
        self.know_dir = os.path.join(self.dir, "knowledge")
        cwd = os.getcwd()
        os.chdir(tw.TMP)  # no task record above the test's folder (the repo may be a worker's worktree)
        self.addCleanup(os.chdir, cwd)

    def know(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        fake_in = io.TextIOWrapper(io.BytesIO(stdin if isinstance(stdin, bytes) else (stdin or "").encode()))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(sys, "stdin", fake_in):
            code = pa_know.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv, stdin=None):
        code, out, err = self.know(*argv, stdin=stdin)
        self.assertEqual(code, 0, "pa-know {} failed: {}{}".format(" ".join(argv), out, err))
        return out

    def record(self, qid="q-1"):
        return load(os.path.join(self.know_dir, qid + ".json"))

    def asked(self, words="What did I ask about CR approvals?", *extra):
        return self.ok("ask", "--words", words, "--via", "chat", *extra).strip()

    def source_file(self, name="notes.md", text="a source\n"):
        path = os.path.join(self.tmp, name)
        write(path, text)
        return os.path.realpath(path)

    def search(self, *words, space=None):
        argv = ["search", "--json"] + (["--space", space] if space else []) + ["--"] + list(words)
        return json.loads(self.ok(*argv))

    def gate(self, task, q):
        mods = mock.patch.dict(sys.modules, {"pa": pa})
        with mods:
            return self.run_cmd("pa-gate", task, "--question", q, "--space", "sp1")


# ---- Done when 1: records -----------------------------------------------------------------------------------------

class Records(KnowBase):
    def test_ask_then_answer_writes_the_fields(self):
        src = self.source_file()
        self.assertEqual(self.asked("What did I ask about CR approvals?", "--task", "t-1"), "q-1")
        self.ok("answer", "q-1", "--answer", "Two reviewers approve a CR.", "--evidence", "evidence/t-1/FINDINGS.md",
                "--source", "file:" + src + "@abc1234", "--source", "cr:CR-12@https://example.com/cr/12",
                "--source", "page:https://example.com/doc", "--told", "chat")
        r = self.record()
        self.assertEqual(sorted(r), sorted(["id", "words", "via", "thread", "asked", "state", "tasks", "cards", "current",
                                            "versions"]))
        self.assertEqual((r["id"], r["via"], r["thread"], r["state"], r["tasks"], r["cards"], r["current"]),
                         ("q-1", "chat", None, "answered", ["t-1"], [], 1))
        self.assertRegex(r["asked"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        v = r["versions"][0]
        self.assertEqual(sorted(v), sorted(["n", "answer", "checked", "evidence", "sources", "told", "outOfDate",
                                            "changed", "why"]))
        self.assertEqual((v["n"], v["answer"], v["outOfDate"], v["changed"], v["why"], v["told"]["via"]),
                         (1, "Two reviewers approve a CR.", None, None, None, "chat"))
        self.assertEqual(v["evidence"][0]["path"], "evidence/t-1/FINDINGS.md")
        self.assertEqual(len(v["evidence"][0]["sha256"]), 64)
        self.assertEqual([s["kind"] for s in v["sources"]], ["file", "cr", "page"])
        self.assertEqual((v["sources"][0]["path"], v["sources"][0]["commit"]), (src, "abc1234"))
        self.assertNotIn("a source", json.dumps(r))  # no source content is stored
        self.assertEqual(self.asked("Second question"), "q-2")

    def test_ask_with_the_answer_in_one_write(self):
        self.ok("ask", "--words", "Is it on?", "--via", "slack", "--thread", "1734900000.123456", "--answer-file", "-",
                stdin="Yes, since Monday.\n")
        r = self.record()
        self.assertEqual((r["thread"], r["state"], r["current"], r["versions"][0]["answer"]),
                         ("1734900000.123456", "answered", 1, "Yes, since Monday.\n"))

    def test_told_link_investigating(self):
        self.asked()
        self.know("told", "q-1", "--via", "chat")  # no answer yet: refused
        self.assertIsNone(self.record().get("current"))
        self.ok("investigating", "q-1")
        self.assertEqual(self.record()["state"], "investigating")
        self.ok("answer", "q-1", "--answer", "Done.")
        self.ok("told", "q-1", "--via", "slack")
        self.assertEqual(self.record()["versions"][0]["told"]["via"], "slack")
        write(os.path.join(self.dir, "decisions", "d-x.json"), json.dumps({"id": "d-x", "status": "answered"}))
        self.ok("link", "q-1", "--card", "d-x")
        self.ok("link", "q-1", "--task", "t-1")
        self.ok("link", "q-1", "--task", "t-1")
        self.assertEqual((self.record()["cards"], self.record()["tasks"]), (["d-x"], ["t-1"]))

    def test_concurrent_asks_get_two_ids(self):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); sys.dont_write_bytecode = True; import pa, pa_know; "
                  "pa.space_for_command = lambda e: (sys.argv[2], {}); sys.exit(pa_know.main(['ask', '--words', sys.argv[3], "
                  "'--via', 'chat']))")
        env = dict(os.environ, HERDR_PA_HOME=pa.ROOT)
        procs = [subprocess.Popen([sys.executable, "-c", script, TOOLS, self.dir, "question {}".format(i)], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True) for i in range(8)]
        outs = [p.communicate(timeout=60) for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * 8, outs)
        ids = sorted(o.strip() for o, _ in outs)
        self.assertEqual(sorted(ids), sorted("q-{}".format(i) for i in range(1, 9)))
        words = sorted(self.record(q)["words"] for q in ids)
        self.assertEqual(words, sorted("question {}".format(i) for i in range(8)))


# ---- Done when 2, 3, 4: found again, re-check, out of date --------------------------------------------------------

class FoundAgain(KnowBase):
    def test_a_fresh_process_finds_it_by_search_and_recent(self):
        self.asked("What did I ask about CR approvals?", "--task", "t-1")
        self.ok("answer", "q-1", "--answer", "Two reviewers approve.", "--evidence", "evidence/t-1/FINDINGS.md", "--told", "chat")
        env = dict(os.environ, HERDR_PA_HOME=pa.ROOT)
        for argv, wanted in ((["search", "--space", "sp1", "--", "approvals"], ["q-1", "What did I ask about CR approvals?",
                                                                                 "Two reviewers approve.", "evidence/t-1/FINDINGS.md", "t-1"]),
                             (["recent", "--space", "sp1"], ["q-1", "What did I ask about CR approvals?", "Two reviewers approve."])):
            r = subprocess.run([sys.executable, os.path.join(TOOLS, "pa_know.py")] + argv, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            for w in wanted:
                self.assertIn(w, r.stdout, argv)
            self.assertRegex(r.stdout, r"\d{4}-\d\d-\d\d \d\d:\d\dZ")

    def test_recheck_makes_version_2(self):
        self.asked()
        self.ok("answer", "q-1", "--answer", "First answer.", "--evidence", "evidence/t-1/FINDINGS.md", "--told", "chat")
        self.ok("outdated", "q-1", "--words", "that changed last week")
        v1 = self.record()["versions"][0]
        self.assertEqual(self.know("answer", "q-1", "--answer", "Second.")[0], 1)  # a later version needs --changed, --why
        time.sleep(1.1)
        self.ok("answer", "q-1", "--answer", "Second answer.", "--changed", "the count went up", "--why", "person said so",
                "--evidence", "evidence/t-1/FINDINGS.md", "--told", "chat")
        r = self.record()
        self.assertEqual((r["current"], len(r["versions"])), (2, 2))
        self.assertEqual(r["versions"][0], v1)
        self.assertEqual(r["versions"][0]["outOfDate"]["words"], "that changed last week")
        self.assertEqual((r["versions"][1]["changed"], r["versions"][1]["why"]), ("the count went up", "person said so"))
        hit = self.search("approvals")["groups"]["questions"]["hits"][0]
        self.assertEqual((hit["text"], hit["checked"], hit["versions"], hit["flags"]),
                         ("Second answer.", r["versions"][1]["checked"], 2, []))
        shown = self.ok("show", "q-1")
        self.assertIn("version 1", shown)
        self.assertIn("version 2 (current)", shown)
        self.assertIn("First answer.", shown)
        self.assertIn("changed: the count went up", shown)

    def test_out_of_date_shown(self):
        src = self.source_file()
        self.asked()
        self.ok("answer", "q-1", "--answer", "Yes.", "--source", "file:" + src, "--source", "cr:CR-9")
        flags = lambda: self.search("approvals")["groups"]["questions"]["hits"][0]["flags"]
        self.assertEqual([f for f in flags() if f.startswith(("out", "may"))], [])
        self.assertTrue(any(f.startswith("rests on CR-9, checked ") for f in flags()))
        self.ok("outdated", "q-1", "--words", "the rule changed")
        self.assertRegex(flags()[0], r"^out of date \(the rule changed, \d{4}-\d\d-\d\d \d\d:\d\dZ\)$")
        write(src, "changed\n")
        self.assertIn("may be out of date ({} changed)".format(src), flags())
        os.unlink(src)
        self.assertIn("may be out of date ({} gone)".format(src), flags())


# ---- Done when 5, 6: closing by the answer ------------------------------------------------------------------------

ANSWER = """# Answer to q-1

## Answer

Two reviewers approve a CR in this team.

## Sources

- file {src} @ 0123abcd
- file {src}
- cr CR-77 https://example.com/cr/77
- page https://example.com/policy

## Work that follows

None.
"""


class Closing(KnowBase):
    def entry(self, **extra):
        self.add_task("q-1", "investigating", type="question", title="Question: CR approvals", tier="low", phase="intent", **extra)

    def answered(self, told=True, evidence=True):
        src = self.source_file()
        self.asked()
        if evidence:
            self.evidence("q-1", "ANSWER.md", ANSWER.format(src=src))
            self.ok("answer", "q-1", "--file", "evidence/q-1/ANSWER.md", *(["--told", "chat"] if told else []))
        else:
            self.ok("answer", "q-1", "--answer", "x", *(["--told", "chat"] if told else []))
        return src

    def test_answer_file_is_parsed(self):
        src = self.answered()
        v = self.record()["versions"][0]
        self.assertEqual(v["answer"], "Two reviewers approve a CR in this team.")
        self.assertEqual([s.get("path") or s.get("id") or s.get("url") for s in v["sources"]],
                         [src, src, "CR-77", "https://example.com/policy"])
        self.assertEqual((v["sources"][0]["commit"], v["sources"][2]["url"]), ("0123abcd", "https://example.com/cr/77"))
        self.assertEqual(v["evidence"][0]["path"], "evidence/q-1/ANSWER.md")

    def test_a_broken_answer_file_writes_nothing(self):
        self.asked()
        before = snapshot(self.know_dir)
        for text, named in (("## Answer\n\nok\n\n## Sources\n\n- file relative/x.md\n", "absolute"),
                            ("## Answer\n\nok\n\n## Sources\n\nsee the wiki\n", "see the wiki"),
                            ("## Answer\n\n\n## Sources\n", "Answer"), ("no sections\n", "Answer"),
                            ("## Answer\n\nok\n\n## Sources\n\n- cr CR-1 https://a.example extra\n", "cr CR-1")):
            with self.subTest(text=text):
                self.evidence("q-1", "ANSWER.md", text)
                code, _, err = self.know("answer", "q-1", "--file", "evidence/q-1/ANSWER.md")
                self.assertEqual(code, 1)
                self.assertIn(named, err)
                self.assertEqual(snapshot(self.know_dir), before)

    def test_question_entry_closes_by_itself(self):
        self.entry()
        self.answered()
        code, out, err = self.gate("q-1", "q-1")
        self.assertEqual(code, 0, out + err)
        self.assertIn("PASSED", out)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evidence", "q-1", "GATE.json")))  # reads only

    def recheck(self):
        self.ok("investigating", "q-1")
        self.evidence("q-1", "ANSWER.md", "## Answer\n\nThree now.\n")
        self.ok("answer", "q-1", "--file", "evidence/q-1/ANSWER.md", "--told", "chat", "--changed", "three", "--why", "asked again")
        r = self.record()
        self.assertEqual([v["answer"] for v in r["versions"]], ["Two reviewers approve a CR in this team.", "Three now."])
        self.assertEqual(r["state"], "answered")

    def test_recheck_of_a_done_entry(self):
        self.entry()
        self.answered()
        led = self.ledger()
        led["tasks"][-1]["state"] = "done"
        self.ledger(led)
        led["tasks"][-1]["state"] = "investigating"
        self.ledger(led)
        self.recheck()
        code, out, err = self.gate("q-1", "q-1")
        self.assertEqual(code, 0, out + err)

    def test_recheck_of_an_archived_entry(self):
        self.entry()
        self.answered()
        led = self.ledger()
        entry = dict(led["tasks"].pop(), state="done", updated="2026-12-01T00:00:00Z")
        self.ledger(led)
        dump({"version": 1, "tasks": [entry]}, os.path.join(self.dir, "ledger-archive.json"))
        self.recheck()  # the record is the question's truth: it takes the new version while the entry is archived
        led["tasks"].append(dict(entry, state="investigating"))  # added back to the ledger, as knowledge.md says
        self.ledger(led)
        code, out, err = self.gate("q-1", "q-1")
        self.assertEqual(code, 0, out + err)
        self.assertIn("q-1", [t["id"] for t in pa.all_tasks(self.dir)])

    def test_without_told_it_fails_naming_it(self):
        self.entry()
        self.answered(told=False)
        code, out, _ = self.gate("q-1", "q-1")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  its answer was told to the person", out)

    def test_without_evidence_it_fails_naming_it(self):
        self.entry()
        self.answered(evidence=False)
        code, out, _ = self.gate("q-1", "q-1")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  an evidence file of the answer exists", out)

    def test_with_a_worktree_it_fails_naming_it(self):
        self.entry(worktrees=[{"path": "/x/y", "job": "main", "removed": "2026-12-01T00:00:00Z"}])
        self.answered()
        code, out, _ = self.gate("q-1", "q-1")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  no worktree recorded", out)

    def test_evidence_deleted_after_answering_fails(self):
        self.entry()
        self.answered()
        os.unlink(os.path.join(self.dir, "evidence", "q-1", "ANSWER.md"))
        code, out, _ = self.gate("q-1", "q-1")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  an evidence file of the answer exists", out)

    def test_bad_question_ids_fail(self):
        self.entry()
        self.answered()
        for word in ("t-129", "q-07", "q-1 ", "../q-1", "q-2"):
            with self.subTest(word=word):
                code, out, _ = self.gate("q-1", word)
                self.assertEqual(code, 1)
                self.assertIn("FAIL  question", out)

    def test_the_t129_kind(self):
        self.add_task("t-9", "investigating", type="question", workers=[{"address": "t20", "role": "build"}])
        self.evidence("t-9", "intent.md", "# Intent\n\nWhat does CR-334 change?\n")
        self.evidence("t-9", "CR-334-answer.md", "# What CR-334 changes\n\nIt moves the cache.\n")
        self.assertEqual(self.run_cmd("pa-gate", "t-9", "--no-code", "--space", "sp1")[0], 1)  # as before
        os.unlink(os.path.join(self.dir, "evidence", "t-9", "GATE.json"))
        qid = self.asked("What does CR-334 change?", "--task", "t-9")
        self.ok("answer", qid, "--answer", "It moves the cache.", "--evidence", "evidence/t-9/CR-334-answer.md", "--told", "chat")
        code, out, err = self.gate("t-9", qid)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.run_cmd("pa-gate", "t-9", "--no-code", "--space", "sp1")[0], 1)  # --no-code unchanged

    def test_a_task_not_listed_fails(self):
        self.add_task("t-9", "investigating")
        self.answered()
        code, out, _ = self.gate("t-9", "q-1")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  the question lists the task", out)

    def test_question_with_other_gate_modes_is_refused(self):
        self.entry()
        code, _, err = self.run_cmd("pa-gate", "q-1", "--question", "q-1", "--no-code", "--space", "sp1")
        self.assertEqual(code, 2)
        self.assertIn("--question takes no", err)


# ---- concern 1: the question entry through places, worker close and the ledger archive ----------------------------

class QuestionEntry(KnowBase):
    def setUp(self):
        super().setUp()
        cwd = os.getcwd()
        os.chdir(tw.TMP)  # no task record above the test's folder
        self.addCleanup(os.chdir, cwd)

    def places(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        saved = sys.argv
        sys.argv = ["pa-places"] + list(argv) + ["--space", "sp1"]
        env = mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""})
        try:
            with env, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = pa_places.main()
        finally:
            sys.argv = saved
        return code, out.getvalue(), err.getvalue()

    def test_places_take_a_question_job(self):
        self.add_task("q-1", "investigating", type="question", title="Question: x", tier="low", phase="intent")
        code, out, err = self.places("add", "q-1", "--job", "investigate", "--kind", "no-test", "--role", "investigate")
        self.assertEqual(code, 0, out + err)
        code, out, err = self.places("next")
        self.assertEqual(code, 0, out + err)
        self.assertIn("q-1/investigate", out)

    def test_worker_close_and_archive(self):
        self.add_task("q-1", "investigating", type="question", title="Question: x",
                      workers=[{"address": "t31", "role": "investigate", "name": "q-1-investigate"}])
        self.term("t31", "q-1-investigate")
        self.evidence("q-1", "ANSWER.md", "## Answer\n\nYes.\n")
        pa_hooks.by_an_agent = lambda: True
        code, out, err = self.worker("close", "t31", "--evidence", "ANSWER.md")
        self.assertEqual(code, 0, out + err)
        self.assertIn("task q-1", out)
        led = self.ledger()
        led["tasks"][-1].update(state="done", updated="2026-12-01T00:00:00Z")
        self.ledger(led)
        out, err = io.StringIO(), io.StringIO()
        saved, sys.argv = sys.argv, ["pa-ledger", "archive", "--space", "sp1"]
        try:
            with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    pa.main()
                except SystemExit:
                    pass
        finally:
            sys.argv = saved
        self.assertIn("q-1", [t["id"] for t in load(os.path.join(self.dir, "ledger-archive.json"))["tasks"]], out.getvalue() + err.getvalue())


# ---- Done when 11: the tool itself refuses a worker's write, however the line spells it --------------------------

WRITES = (["ask", "--words", "x", "--via", "chat"], ["answer", "q-1", "--answer", "y", "--changed", "c", "--why", "w"],
          ["told", "q-1", "--via", "chat"], ["link", "q-1", "--task", "t-1"], ["investigating", "q-1"],
          ["outdated", "q-1", "--words", "y"])
W = "ask --words x --via chat"
SPELLINGS = ("pa-know " + W, "`echo pa-know` " + W, "$(echo pa-know) " + W, "pa-know$(true) " + W, "pa-know`true` " + W,
             '"$B"/pa-kno? ' + W, '"$B"/pa-kno[w] ' + W, "p''a-know " + W, "X=pa-know; $X " + W,
             "X='pa-know " + W + "'; sh -c \"$X\"", "echo 'pa-know " + W + "' | sh", "env A=1 nice pa-know " + W,
             'PYTHONPATH="$T" "$PY" -mpa_know ' + W, '"$PY" "$T"/pa_know.py ' + W,
             '"$PY" -c \'import sys; sys.path.insert(0, sys.argv[1]); import pa_know; sys.exit(pa_know.main(sys.argv[2:]))\' '
             '"$T" ' + W)


class WorkerWrites(KnowBase):
    def setUp(self):
        super().setUp()
        self.asked()
        self.ok("answer", "q-1", "--answer", "First.")
        self.add_task("t-2", "in-progress", workers=[{"address": "t31", "role": "build", "name": "t-2-build"}])
        self.term("t31", "t-2-build")
        self.term("t32", "a terminal of the space, no worker in the ledger")
        self.tree = os.path.join(self.tmp, "worktree")
        write(os.path.join(self.tree, ".claude", "pa-task.json"), json.dumps({"task": "t-2", "space": "sp1"}))

    def as_terminal(self, address):
        env = mock.patch.dict(os.environ, {"HC_TERMINAL_ID": address})
        env.start()
        self.addCleanup(env.stop)

    def refused_all(self):
        before = snapshot(self.know_dir)
        for argv in WRITES:
            with self.subTest(argv=argv):
                code, out, err = self.know(*argv)
                self.assertEqual(code, 1, out + err)
                self.assertIn("workers do not run pa-know", err)
                self.assertEqual(snapshot(self.know_dir), before)

    def test_a_ledger_worker_writes_nothing(self):
        self.as_terminal("t31")
        self.refused_all()

    def test_a_terminal_in_a_worktree_writes_nothing(self):
        self.as_terminal("t32")
        os.chdir(os.path.join(self.tree, ".claude"))
        self.refused_all()

    def test_a_workers_child_terminal_writes_nothing(self):
        self.term("t33", "started by the worker with hc run", parent="t31")
        self.as_terminal("t33")
        self.refused_all()

    def test_a_labelled_terminal_without_a_parent_writes_nothing(self):
        self.term("t34", "hc run --no-parent --label herdr.space=sp1", parent=None, labels={"herdr.space": "sp1"})
        self.as_terminal("t34")
        self.refused_all()

    def test_a_terminal_of_the_space_writes_nothing(self):
        self.as_terminal("t32")
        self.refused_all()

    def test_no_project_agent_terminal_writes_nothing(self):
        agent = load(os.path.join(self.dir, "agent.json"))
        agent.pop("terminal")
        dump(agent, os.path.join(self.dir, "agent.json"))
        self.refused_all()

    def test_the_project_agent_still_writes(self):
        for argv in WRITES:
            with self.subTest(argv=argv):
                self.ok(*argv)

    def test_reads_stay_open_to_a_worker(self):
        self.as_terminal("t31")
        os.chdir(self.tree)
        for argv in (["show", "q-1"], ["recent"], ["search", "--", "x"], ["index"]):
            with self.subTest(argv=argv):
                self.ok(*argv)


class WorkerSpellings(KnowBase):
    """Each spelling runs the real tool in a shell, with an hc that only answers `get`: as a worker nothing is written;
    as the Project Agent the same line writes a record, so the line did reach the tool."""

    def setUp(self):
        super().setUp()
        self.add_task("t-2", "in-progress", workers=[{"address": "t31", "role": "build", "name": "t-2-build"}])
        self.bin = os.path.join(self.tmp, "bin")
        write(os.path.join(self.bin, "hc"), "#!/bin/sh\n[ \"$1\" = get ] || exit 1\n"
              "printf '{\"address\":\"%s\",\"labels\":{\"herdr.space\":\"sp1\"}}\\n' \"$2\"\n")
        write(os.path.join(self.bin, "pa-know"), "#!/bin/sh\nexec \"$PY\" \"$T\"/pa_know.py \"$@\"\n")
        for name in ("hc", "pa-know"):
            os.chmod(os.path.join(self.bin, name), 0o755)
        self.tree = os.path.join(self.tmp, "worktree")
        write(os.path.join(self.tree, ".claude", "pa-task.json"), json.dumps({"task": "t-2", "space": "sp1"}))

    def run_line(self, line, terminal, cwd):
        env = {k: v for k, v in os.environ.items() if not k.startswith("HC_")}
        env.update(HERDR_PA_HOME=pa.ROOT, HC_TERMINAL_ID=terminal, B=self.bin, T=TOOLS, PY=sys.executable,
                   PATH=self.bin + os.pathsep + os.environ.get("PATH", ""), PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run(["/bin/sh", "-c", line], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=60)

    def test_no_spelling_writes_for_a_worker(self):
        for line in SPELLINGS:
            for terminal, cwd in (("t31", tw.TMP), ("t32", self.tree), ("t33", tw.TMP)):
                with self.subTest(line=line, terminal=terminal):
                    before = snapshot(self.know_dir)
                    r = self.run_line(line, terminal, cwd)
                    self.assertNotEqual(r.returncode, 0, r.stdout)
                    self.assertIn("workers do not run pa-know", r.stderr)
                    self.assertEqual(snapshot(self.know_dir), before)

    def test_each_spelling_reaches_the_tool_for_the_project_agent(self):
        for n, line in enumerate(SPELLINGS, 1):
            with self.subTest(line=line):
                r = self.run_line(line, "t0", tw.TMP)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, "q-{}".format(n)), r.stderr)


# ---- Done when 7: one search over two spaces and machines ---------------------------------------------------------

class Search(KnowBase):
    def setUp(self):
        super().setUp()
        self.dir2 = os.path.join(pa.ROOT, "spaces", "sp2")
        dump({"space": "sp2", "profile": "test", "name": "Other"}, os.path.join(self.dir2, "agent.json"))
        dump({"version": 1, "tasks": [{"id": "t-50", "title": "CR approvals in the other space", "goal": "g",
                                       "state": "done", "updated": "2026-12-01T00:00:00Z"}]},
             os.path.join(self.dir2, "ledger.json"))
        dump({"id": "d-1", "status": "answered", "question": "Approve the CR approvals change?", "context": "c",
              "answer": "Approve", "note": "fine", "answered": "2026-12-02T00:00:00Z", "task": "t-50"},
             os.path.join(self.dir2, "decisions", "d-1.json"))
        dump({"id": "d-2", "status": "open", "question": "CR approvals open card", "answer": None},
             os.path.join(self.dir2, "decisions", "d-2.json"))
        write(os.path.join(self.dir2, "evidence", "t-50", "notes.md"), "# Notes\n\nline one\nthe zebrafish line\n")
        write(os.path.join(self.dir2, "evidence", "t-50", "run-1.out"), "only here: quokka\n")
        self.asked("What about CR approvals?")
        self.ok("answer", "q-1", "--answer", "Two.")

    def test_two_spaces_grouped_by_kind(self):
        g = self.search("CR", "approvals")["groups"]
        self.assertEqual([h["id"] for h in g["questions"]["hits"]], ["q-1"])
        self.assertEqual([(h["id"], h["space"]["name"]) for h in g["cards"]["hits"]], [("d-1", "Other")])
        self.assertEqual([h["id"] for h in g["tasks"]["hits"]], ["t-50"])
        self.assertIn("t-1/FINDINGS.md", [h["id"] for h in g["files"]["hits"]])
        spaces = {h["space"]["id"] for kind in g.values() for h in kind["hits"]}
        self.assertEqual(spaces, {"sp1", "sp2"})

    def test_a_word_only_in_a_body(self):
        g = self.search("zebrafish")["groups"]
        self.assertEqual([(h["id"], h["line"]) for h in g["files"]["hits"]], [("t-50/notes.md", "the zebrafish line")])
        self.assertEqual(self.search("quokka")["groups"]["files"]["hits"], [])  # run outputs are not read
        self.assertEqual(self.search("run-1.out")["groups"]["files"]["hits"][0]["text"], "test run output")

    def test_limit_and_more(self):
        for i in range(3):
            self.asked("CR approvals {}".format(i))
        g = json.loads(self.ok("search", "--json", "--limit", "2", "--", "approvals"))["groups"]["questions"]
        self.assertEqual((len(g["hits"]), g["more"]), (2, 1))  # q-4, open and just asked, is left out

    def test_trailing_s_and_plain_text(self):
        self.assertEqual(self.search("approval")["groups"]["questions"]["hits"][0]["id"], "q-1")
        self.assertEqual(self.search("APPROVALS")["groups"]["questions"]["hits"][0]["id"], "q-1")
        for word in (".*", "[a]", "\\d", "--all", "\"x\"", "ünï"):
            with self.subTest(word=word):
                self.assertEqual(sum(len(k["hits"]) for k in self.search(word)["groups"].values()), 0)

    def test_machines_merged_and_named(self):
        remote_doc = {"words": ["approvals"], "machines": [{"name": None, "searched": True}],
                      "groups": {"questions": {"hits": [{"kind": "question", "id": "q-5", "title": "remote one",
                                                         "date": "2027-01-01T00:00:00Z", "space": {"id": "spr", "name": "R"},
                                                         "machine": None, "links": {}}], "more": 0},
                                 "cards": {"hits": [], "more": 0}, "tasks": {"hits": [], "more": 0},
                                 "files": {"hits": [], "more": 0}}}
        calls = []

        def fake(argv, **kw):
            calls.append(argv)
            if argv[:3] == ["hc", "machine", "ls"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"machines": [
                    {"name": "m2", "state": "connected"}, {"name": "m3", "state": "disconnected"},
                    {"name": "m4", "state": "connected"}, {"name": "m5", "state": "connected"}]}), "")
            on = argv[argv.index("--on") + 1]
            if on == "m2":
                return subprocess.CompletedProcess(argv, 0, json.dumps(remote_doc), "")
            if on == "m4":
                return subprocess.CompletedProcess(argv, 127, "", "sh: pa-know: not found")
            return subprocess.CompletedProcess(argv, 124, "", "[hc] timed out")
        with mock.patch.object(pa_know.subprocess, "run", fake):
            doc = json.loads(self.ok("search", "--json", "--machines", "--", "approvals; rm -rf x"[:9]))
        hits = doc["groups"]["questions"]["hits"]
        self.assertEqual([(h["id"], h["machine"]) for h in hits], [("q-1", None), ("q-5", "m2")])  # this machine's first
        why = {m["name"]: (m["searched"], m.get("why")) for m in doc["machines"]}
        self.assertEqual(why["m2"], (True, None))
        self.assertEqual(why["m3"][0], False)
        self.assertIn("offline", why["m3"][1])
        self.assertIn("pa-sync --on m4", why["m4"][1])
        self.assertEqual(why["m5"], (False, "did not answer within 40 s (timed out)"))
        remote_call = next(c for c in calls if "--on" in c and c[c.index("--on") + 1] == "m2")
        self.assertEqual(remote_call[remote_call.index("--timeout") + 1], "40")
        q64 = remote_call[remote_call.index("--q64") + 1]
        self.assertEqual(json.loads(base64.urlsafe_b64decode(q64 + "=" * (-len(q64) % 4))), ["approvals"])
        self.assertEqual(remote_call[remote_call.index("--") + 1:remote_call.index("--") + 3], ["sh", "-c"])
        self.assertEqual(remote_call[remote_call.index("-c") + 1], pa_know.REMOTE)
        self.assertNotIn("approvals", " ".join(remote_call))  # the words travel only as base64url

    def test_a_symlinked_knowledge_folder_skips_that_space_only(self):
        real = os.path.join(self.tmp, "elsewhere")
        os.makedirs(real)
        os.symlink(real, os.path.join(self.dir2, "knowledge"))
        doc = self.search("CR", "approvals")
        self.assertEqual([h["id"] for h in doc["groups"]["questions"]["hits"]], ["q-1"])
        self.assertEqual([s["id"] for s in doc["spaces"]], ["sp2"])
        self.assertIn("symlink", doc["spaces"][0]["why"])
        self.assertEqual(os.listdir(real), [])
        self.assertIn("not searched: space sp2", self.ok("search", "--", "approvals"))

    def test_machines_are_searched_together_within_the_bound(self):
        started, timeouts = [], []

        def fake(argv, **kw):
            timeouts.append(kw.get("timeout"))
            if argv[:3] == ["hc", "machine", "ls"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"machines": [
                    {"name": m, "state": "connected"} for m in ("m2", "m3", "m4")]}), "")
            started.append(time.monotonic())
            time.sleep(min(kw["timeout"], 5))
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        t0 = time.monotonic()
        with mock.patch.object(pa_know.subprocess, "run", fake), mock.patch.object(pa_know, "SEARCH_BUDGET", 1.5):
            doc = json.loads(self.ok("search", "--json", "--machines", "--", "approvals"))
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(len(started), 3)
        self.assertLess(max(started) - min(started), 0.5)  # together, not one after another
        self.assertTrue(all(t is not None and t <= 1.5 for t in timeouts), timeouts)
        self.assertEqual([h["id"] for h in doc["groups"]["questions"]["hits"]], ["q-1"])  # the local hits are kept
        self.assertEqual({m["name"]: m.get("why") for m in doc["machines"] if m["name"]},
                         {m: "did not answer within 1.5 s (timed out)" for m in ("m2", "m3", "m4")})
        self.assertLess(pa_know.SEARCH_BUDGET, 60)  # the panel's run has 60 s

    def test_a_timed_out_machine_names_hc_exec_s_limit(self):
        def fake(argv, **kw):
            if argv[:3] == ["hc", "machine", "ls"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"machines": [{"name": "m2", "state": "connected"}]}), "")
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        with mock.patch.object(pa_know.subprocess, "run", fake):
            doc = json.loads(self.ok("search", "--json", "--machines", "--", "approvals"))
        self.assertEqual({m["name"]: m.get("why") for m in doc["machines"] if m["name"]},
                         {"m2": "did not answer within 40 s (timed out)"})

    def test_q64(self):
        q = base64.urlsafe_b64encode(json.dumps(["zebrafish"]).encode()).decode().rstrip("=")
        doc = json.loads(self.ok("search", "--json", "--q64", q))
        self.assertEqual(doc["groups"]["files"]["hits"][0]["id"], "t-50/notes.md")


# ---- Done when 8: the evidence index ------------------------------------------------------------------------------

class Index(KnowBase):  # evidence.jsonl, kept when this SQLite has no FTS5
    def setUp(self):
        super().setUp()
        fts = mock.patch.object(pa_know, "_FTS", False)
        fts.start()
        self.addCleanup(fts.stop)

    def lines(self):
        with open(os.path.join(self.know_dir, "evidence.jsonl")) as f:
            return {(l["task"], l["file"]): l for l in map(json.loads, f)}

    def break_index(self, text):
        write(os.path.join(self.know_dir, "evidence.jsonl"), text)


class IndexDb(Index):  # the same lines, from search.db
    def setUp(self):
        KnowBase.setUp(self)

    def lines(self):
        conn = sqlite3.connect(os.path.join(self.know_dir, "search.db"))
        try:
            rows = conn.execute("SELECT task, file, size, mtime_ns, what FROM files").fetchall()
        finally:
            conn.close()
        return {(t, f): {"space": os.path.basename(self.dir), "task": t, "file": f, "size": s,
                         "mtime": pa.iso_time(m // 10 ** 9), "what": w} for t, f, s, m, w in rows}

    def break_index(self, text):
        write(os.path.join(self.know_dir, "search.db"), text)

    def test_lines_and_what(self):
        ev = lambda name, text: self.evidence("t-2", name, text)
        for name in ("intent.md", "spec.md", "plan.md", "DECISIONS.md", "VERIFY.md", "REVIEW.md", "ANSWER.md", "build.log"):
            ev(name, "x\n")
        ev("handoff-build.md", "# Handoff\n")
        ev("run-abc.out", "output\n")
        ev("other.md", "\n\nplain first line\n# Heading later\n")
        ev("plain.txt", "\n first line of text \n")
        ev("long.md", "# " + "w" * 300 + "\n")
        with open(os.path.join(self.dir, "evidence", "t-2", "bin.dat"), "wb") as f:
            f.write(b"\0\1\2" * 10)
        with open(os.path.join(self.dir, "evidence", "t-2", "big.md"), "wb") as f:
            f.write(b"# big\n" + b"x" * (1 << 20))
        ev("sub/inner.md", "# Inner\n")
        ev(".hidden.md", "# Hidden\n")
        os.symlink(os.path.expanduser("~"), os.path.join(self.dir, "evidence", "t-2", "home-link"))
        os.symlink(os.path.join(self.dir, "ledger.json"), os.path.join(self.dir, "evidence", "t-2", "file-link.md"))
        os.mkfifo(os.path.join(self.dir, "evidence", "t-2", "fifo"))
        self.ok("index")
        lines = self.lines()
        what = {f: l["what"] for (t, f), l in lines.items() if t == "t-2"}
        self.assertEqual(what["intent.md"], "intent")
        self.assertEqual(what["build.log"], "build log")
        self.assertEqual(what["handoff-build.md"], "handoff for build")
        self.assertEqual(what["run-abc.out"], "test run output")
        self.assertEqual(what["other.md"], "Heading later")
        self.assertEqual(what["plain.txt"], "first line of text")
        self.assertEqual(what["long.md"], "w" * 120)
        self.assertEqual(what["bin.dat"], "dat file, 30 B")
        self.assertEqual(what["big.md"], "md file, 1.0 MB")
        self.assertEqual(what["sub/inner.md"], "Inner")
        self.assertEqual(what[".hidden.md"], "Hidden")
        for gone in ("home-link", "file-link.md", "fifo"):
            self.assertNotIn(gone, what)
        self.assertEqual(lines[("t-1", "FINDINGS.md")]["what"], "findings")
        line = lines[("t-2", "intent.md")]
        self.assertEqual(sorted(line), ["file", "mtime", "size", "space", "task", "what"])
        self.assertEqual((line["space"], line["size"]), ("sp1", 2))

    def test_unchanged_lines_are_reused(self):
        path = self.evidence("t-2", "note.md", "# One\n")
        other = self.evidence("t-2", "other.md", "# Two\n")
        self.ok("index")
        st = os.stat(path)
        write(path, "# Uno\n")  # same size
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        write(other, "# Dos\n")
        os.utime(other, (st.st_mtime + 5, st.st_mtime + 5))
        self.ok("index")
        lines = self.lines()
        self.assertEqual(lines[("t-2", "note.md")]["what"], "One")  # not re-read
        self.assertEqual(lines[("t-2", "other.md")]["what"], "Dos")  # re-read

    def test_a_broken_index_is_rebuilt(self):
        self.ok("index")
        for text in ("{not json\n", '{"task": "t-1"}\n', "[1]\n"):
            with self.subTest(text=text):
                self.break_index(text)
                self.ok("index")
                self.assertIn(("t-1", "FINDINGS.md"), self.lines())

    def test_secret_names_are_not_listed(self):
        self.evidence("t-2", ".env", "X=1\n")
        self.evidence("t-2", "credentials", "x\n")
        self.evidence("t-3", ".ENV", "X=1\n")
        self.evidence("t-3", "Credentials", "[default]\n")
        self.evidence("t-3", ".SSH/id_ed25519", "k\n")
        self.evidence("t-3", "SLACK-LIVE/tokens.json", "k\n")
        self.evidence("t-3", "kept.md", "x\n")
        self.ok("index")
        self.assertEqual([f for (t, f) in self.lines() if t == "t-2"], [])
        self.assertEqual([f for (t, f) in self.lines() if t == "t-3"], ["kept.md"])


# ---- Done when 10: hostile inputs ---------------------------------------------------------------------------------

class Hostile(KnowBase):
    def setUp(self):
        super().setUp()
        self.asked()
        self.ok("answer", "q-1", "--answer", "First.")
        write(os.path.join(self.dir, "decisions", "d-1.json"), json.dumps({"id": "d-1", "status": "answered"}))
        self.src = self.source_file()
        self.other = os.path.join(pa.ROOT, "spaces", "sp2")
        dump({"space": "sp2", "profile": "test"}, os.path.join(self.other, "agent.json"))
        dump({"version": 1, "tasks": [{"id": "t-77", "title": "x"}]}, os.path.join(self.other, "ledger.json"))
        write(os.path.join(self.other, "evidence", "t-77", "x.md"), "x\n")
        write(os.path.join(self.dir, "evidence", "t-1", "real.md"), "x\n")
        os.makedirs(os.path.join(self.dir, "evidence", "t-1", "folder"))
        os.symlink(os.path.join(self.dir, "evidence", "t-1", "real.md"), os.path.join(self.dir, "evidence", "t-1", "link.md"))
        os.symlink(os.path.join(self.dir, "evidence", "t-1"), os.path.join(self.dir, "evidence", "t-link"))
        os.mkfifo(os.path.join(self.dir, "evidence", "t-1", "fifo"))
        write(os.path.join(self.dir, "evidence", "t-1", ".env"), "X=1\n")
        write(os.path.join(self.tmp, "repo", ".env"), "X=1\n")
        os.symlink(os.path.join(self.tmp, "repo", ".env"), os.path.join(self.tmp, "repo", "settings.md"))
        write(os.path.join(self.tmp, ".ssh", "id_ed25519"), "k\n")
        write(os.path.join(self.tmp, ".cloud", "credentials"), "k\n")
        os.makedirs(os.path.join(self.tmp, "dir"))
        with open(os.path.join(self.tmp, "big.bin"), "wb") as f:
            f.truncate(50 * (1 << 20) + 1)

    def refused(self, *argv, stdin=None):
        before = snapshot(self.know_dir)
        code, out, err = self.know(*argv, stdin=stdin)
        self.assertEqual(code, 1, "accepted: pa-know {} -> {}{}".format(argv, out, err))
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertEqual(snapshot(self.know_dir), before, argv)
        return err

    def test_question_ids(self):
        for word in ("q-0", "q-07", "Q-7", "q-1 ", "q-1/../x", "../q-1", "q-12345678", "", "-q", "--help", "t-129", "q-9"):
            for argv in (["show", word], ["answer", word, "--answer", "x", "--changed", "c", "--why", "w"],
                         ["told", word, "--via", "chat"], ["investigating", word], ["outdated", word, "--words", "x"],
                         ["link", word, "--task", "t-1"]):
                with self.subTest(argv=argv):
                    self.refused(*argv)

    def test_a_symlinked_or_broken_record(self):
        os.symlink(os.path.join(self.know_dir, "q-1.json"), os.path.join(self.know_dir, "q-2.json"))
        write(os.path.join(self.know_dir, "q-3.json"), "{broken")
        for q in ("q-2", "q-3"):
            for argv in (["show", q], ["investigating", q], ["answer", q, "--answer", "x"]):
                with self.subTest(argv=argv):
                    self.refused(*argv)
        self.assertEqual(raw(os.path.join(self.know_dir, "q-3.json")), b"{broken")
        self.assertEqual(self.asked("next"), "q-4")  # a broken record keeps its number

    def test_task_and_card_ids(self):
        for argv in (["--task", "t-404"], ["--task", "t-1;rm"], ["--task", "--x"], ["--task", ""], ["--task", "t-77"],
                     ["--card", "c999"], ["--card", "d-404"], ["--card", "--x"], ["--card", ""], ["--card", "../d-1"]):
            with self.subTest(argv=argv):
                self.refused("ask", "--words", "x", "--via", "chat", *argv)
                self.refused("link", "q-1", *argv)

    def test_evidence_paths(self):
        ev = os.path.join(self.dir, "evidence")
        for word in ("evidence/t-1/../../ledger.json", os.path.join(self.dir, "ledger.json"), "/etc/hosts",
                     os.path.join(self.other, "evidence", "t-77", "x.md"), "evidence/t-1/link.md", "evidence/t-link/real.md",
                     "evidence/t-1/folder", "evidence/t-1/missing.md", "evidence/t-1/fifo", "evidence/t-1/.env",
                     os.path.join(pa.ROOT, "slack-live", "x"), "evidence/slack-live/x.md", "", "evidence", "evidence/t-1",
                     os.path.join(ev, "t-1", ".", "..", "..", "ledger.json")):
            with self.subTest(word=word):
                self.refused("answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w", "--evidence", word)
                self.refused("answer", "q-1", "--file", word, "--changed", "c", "--why", "w")

    def test_sources(self):
        repo_link = os.path.join(self.tmp, "repo", "settings.md")
        for word in ("file:relative/x.md", "file:~/x", "file:" + os.path.join(self.tmp, "dir"), "file:/dev/zero",
                     "file:" + os.path.join(self.tmp, "big.bin"), "file:" + os.path.join(self.tmp, "repo", ".env"),
                     "file:" + os.path.join(self.tmp, ".ssh", "id_ed25519"), "file:" + os.path.join(self.tmp, ".cloud", "credentials"),
                     "file:" + repo_link, "file:" + self.src + "@xyz", "file:" + self.src + "@abc12",
                     "file:" + self.src + "@" + "a" * 65, "page:javascript:alert(1)", "page:file:///etc/passwd",
                     "page:data:text/plain,x", "page:https://", "page:ftp://x.example", "cr:", "file:", "page:",
                     "cr:CR 1", "cr:-x", "x:y", "", "file:" + self.src + "\x07", "page:https://a.example/" + "a" * 2000,
                     "cr:CR-1@javascript:x", "file:" + os.path.join(self.tmp, "missing.md")):
            with self.subTest(word=word):
                self.refused("answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w", "--source", word)

    def test_secret_paths_in_another_case(self):
        upper = os.path.join(self.tmp, "upper")
        for rel in (".SSH/id_ed25519", ".Ssh/config", "repo/.ENV", "repo/.Env.local", ".cloud/Credentials", "x/.NETRC"):
            write(os.path.join(upper, rel), "k\n")
            with self.subTest(rel=rel):
                self.refused("answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w",
                             "--source", "file:" + os.path.join(upper, rel))
        os.symlink(os.path.join(upper, ".SSH", "id_ed25519"), os.path.join(upper, "plain.md"))
        self.refused("answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w", "--source", "file:" + os.path.join(upper, "plain.md"))
        for name in (".ENV", "Credentials", ".SSH/key", ".NPMRC", "SLACK-LIVE/tokens"):
            write(os.path.join(self.dir, "evidence", "t-1", name), "## Answer\n\nk\n")
            for argv in (["answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w", "--evidence", "evidence/t-1/" + name],
                         ["answer", "q-1", "--file", "evidence/t-1/" + name, "--changed", "c", "--why", "w"]):
                with self.subTest(argv=argv):
                    self.refused(*argv)

    def test_a_file_name_holding_an_at_sign(self):
        path = self.source_file("notes@v2.md")
        self.ok("answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w", "--source", "file:" + path)
        self.ok("answer", "q-1", "--answer", "y", "--changed", "c", "--why", "w", "--source", "file:" + path + "@abc1234")
        got = [(v["sources"][0]["path"], v["sources"][0]["commit"]) for v in self.record()["versions"][1:]]
        self.assertEqual(got, [(path, None), (path, "abc1234")])

    def test_texts(self):
        cases = [("--words", ""), ("--words", "   \n"), ("--words", "a\0b"), ("--words", "w" * 4001),
                 ("--words", "my key -----BEGIN OPENSSH PRIVATE KEY----- x"), ("--words", "token xoxb-1234567890-abcdef"),
                 ("--words", "gh token ghp_" + "a" * 36), ("--words", "AKIA" + "ABCDEFGHIJKLMNOP"),
                 ("--words", "bad \udcff utf-8")]
        for opt, text in cases:
            with self.subTest(text=text[:30]):
                err = self.refused("ask", opt, text, "--via", "chat")
                for secret in ("xoxb-1234567890", "ghp_aaaa", "AKIAABCD"):
                    self.assertNotIn(secret, err)
        for argv in (["answer", "q-1", "--answer", "a" * 20001, "--changed", "c", "--why", "w"],
                     ["answer", "q-1", "--answer", "x", "--changed", "c" * 2001, "--why", "w"],
                     ["answer", "q-1", "--answer", "x", "--changed", "c", "--why", ""],
                     ["answer", "q-1", "--answer", "x", "--changed", "c"],
                     ["outdated", "q-1", "--words", ""], ["outdated", "q-1", "--words", "x" * 2001],
                     ["ask", "--words", "x", "--via", "email"], ["ask", "--words", "x", "--via", "chat", "--thread", "1;rm"],
                     ["ask", "--words", "x", "--via", "chat", "--answer", "x", "--answer-file", "-"],
                     ["ask", "--words", "x", "--via", "chat", "--answer-file", "/etc/hosts"]):
            with self.subTest(argv=argv[:4]):
                self.refused(*argv)
        self.refused("ask", "--words", "x", "--via", "chat", "--answer-file", "-", stdin=b"\xff\xfe")
        self.refused("ask", "--words", "x", "--via", "chat", "--answer-file", "-", stdin=b"key xoxp-12345678901-x")

    def test_search_words_and_numbers(self):
        for argv in (["search"], ["search", "--", ""], ["search", "--", "  "], ["search", "--", "a" * 501],
                     ["search", "--", "a\0b"], ["search", "--q64", "!!"], ["search", "--q64", "e30"],
                     ["search", "--q64", base64.urlsafe_b64encode(b'["a", 1]').decode()],
                     ["search", "--limit", "0", "--", "x"], ["search", "--limit", "201", "--", "x"],
                     ["search", "--limit", "x", "--", "x"], ["recent", "--days", "0"], ["recent", "--days", "3651"],
                     ["recent", "--limit", "-1"], ["search", "--space", "../sp1", "--", "x"],
                     ["search", "--space", "nope", "--", "x"], ["show", "q-1", "--space", ""],
                     ["search", "--machines", "--q64", "WyJ4Il0", ]):
            with self.subTest(argv=argv):
                self.refused(*argv)
        os.symlink(self.dir, os.path.join(pa.ROOT, "spaces", "sp-link"))
        self.refused("search", "--space", "sp-link", "--", "x")

    def test_accepted(self):
        for words in (["--all"], [".*"], ["[a]"], ["\\d"], ["\"quoted\""], ["ünïcode"]):
            with self.subTest(words=words):
                self.assertEqual(self.know("search", "--", *words)[0], 0)
        self.ok("ask", "--words", "ünïcode question with \"quotes\"", "--via", "slack", "--thread", "1734900000.1")
        self.ok("answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w", "--source", "file:" + self.src + "@ABCDEF0",
                "--source", "cr:CR-1", "--source", "page:http://a.example/x?y=1", "--evidence",
                os.path.join(self.dir, "evidence", "t-1", "real.md"), "--evidence", "evidence/t-1/FINDINGS.md")
        self.ok("link", "q-1", "--card", "d-1")
        self.ok("recent", "--days", "3650", "--limit", "200")

    def test_writes_stay_in_knowledge(self):
        before = {n: raw(os.path.join(self.dir, n)) for n in ("ledger.json", "journal.jsonl")}
        self.ok("answer", "q-1", "--answer", "x", "--changed", "c", "--why", "w", "--told", "chat")
        self.ok("search", "--", "x")
        self.assertEqual({n: raw(os.path.join(self.dir, n)) for n in before}, before)
        self.assertEqual(sorted(n for n in os.listdir(self.know_dir) if n not in ("search.db-wal", "search.db-shm")),
                         [".lock", "q-1.json", "search.db"])  # macOS's SQLite keeps the WAL files

    def test_a_symlinked_knowledge_folder(self):
        os.rename(self.know_dir, self.know_dir + "-real")
        os.symlink(self.know_dir + "-real", self.know_dir)
        self.refused("ask", "--words", "x", "--via", "chat")
        self.refused("show", "q-1")


# ---- the Knowledge page's cards (recent --json), the person's delete, search unchanged ---------------------------

SEARCH_BEFORE = os.path.join(HERE, "samples", "know-search-before.json")
RECENT_BEFORE = os.path.join(HERE, "samples", "know-recent-before.txt")


def fixed_records(folder):
    """Two records with fixed times, holding a word ("okapi") nothing else in the space holds."""
    long_answer = "Okapi answer. " + "x" * 400 + "\nsecond line"
    dump({"id": "q-1", "words": "Okapi question one?", "via": "chat", "thread": None, "asked": "2026-12-20T10:00:00Z",
          "state": "answered", "tasks": ["t-1"], "cards": [], "current": 2,
          "versions": [{"n": 1, "answer": "Okapi old.", "checked": "2026-12-20T10:05:00Z", "evidence": [], "sources": [],
                        "told": None, "outOfDate": None, "changed": None, "why": None},
                       {"n": 2, "answer": long_answer, "checked": "2026-12-21T09:00:00Z",
                        "evidence": [{"path": "evidence/t-1/FINDINGS.md", "sha256": "0" * 64}],
                        "sources": [{"kind": "cr", "id": "CR-1", "url": "https://example.com/cr/1"},
                                    {"kind": "page", "url": "https://example.com/p"}],
                        "told": {"at": "2026-12-21T09:00:00Z", "via": "chat"}, "outOfDate": None, "changed": "c",
                        "why": "w"}]}, os.path.join(folder, "q-1.json"))
    dump({"id": "q-2", "words": "Okapi two, \u00fcn\u00efcode", "via": "slack", "thread": "1734900000.1",
          "asked": "2026-12-22T08:00:00Z", "state": "open", "tasks": [], "cards": [], "current": None, "versions": []},
         os.path.join(folder, "q-2.json"))
    return long_answer


class Unchanged(KnowBase):  # search --json and recent's text output are as before the cards
    def test_search_json_byte_identical(self):
        fixed_records(self.know_dir)
        with open(SEARCH_BEFORE, encoding="utf-8") as f:
            self.assertEqual(self.ok("search", "--json", "--space", "sp1", "--", "okapi"), f.read())

    def test_recent_text_byte_identical(self):
        fixed_records(self.know_dir)
        with open(RECENT_BEFORE, encoding="utf-8") as f:
            self.assertEqual(self.ok("recent", "--space", "sp1", "--days", "3650"), f.read())


class RecentCards(KnowBase):
    def setUp(self):
        super().setUp()
        self.long = fixed_records(self.know_dir)

    def recent(self, *extra):
        return json.loads(self.ok("recent", "--json", "--space", "sp1", "--days", "3650", *extra))

    def test_entries_are_search_hits_with_the_whole_answer(self):
        doc = self.recent("--limit", "10")
        self.assertEqual(sorted(doc), ["questions", "total"])
        self.assertEqual((doc["total"], [q["id"] for q in doc["questions"]]), (2, ["q-2", "q-1"]))
        hits = {h["id"]: h for h in self.search("okapi", space="sp1")["groups"]["questions"]["hits"]}
        for entry in doc["questions"]:
            hit = hits[entry["id"]]
            with self.subTest(q=entry["id"]):
                self.assertEqual(sorted(entry), sorted(list(hit) + ["via"]))
                for k in hit:
                    if k != "text":
                        self.assertEqual(entry[k], hit[k], k)
        q1 = next(q for q in doc["questions"] if q["id"] == "q-1")
        self.assertEqual((q1["text"], q1["via"], q1["versions"], q1["state"]), (self.long, "chat", 2, "answered"))
        self.assertEqual(hits["q-1"]["text"], self.long[:300])
        self.assertEqual(q1["links"]["changeRequests"], [{"id": "CR-1", "url": "https://example.com/cr/1"}])
        self.assertIn("may be out of date (evidence/t-1/FINDINGS.md changed)", q1["flags"])
        q2 = doc["questions"][0]
        self.assertEqual((q2["text"], q2["via"], q2["versions"], q2["checked"]), ("", "slack", 0, None))

    def test_total_counts_before_the_limit(self):
        doc = self.recent("--limit", "1")
        self.assertEqual(([q["id"] for q in doc["questions"]], doc["total"]), (["q-2"], 2))

    def test_a_broken_record_is_skipped(self):
        write(os.path.join(self.know_dir, "q-3.json"), "{broken")
        os.symlink(os.path.join(self.know_dir, "q-1.json"), os.path.join(self.know_dir, "q-4.json"))
        doc = self.recent()
        self.assertEqual(([q["id"] for q in doc["questions"]], doc["total"]), (["q-2", "q-1"], 2))

    def test_hostile_numbers_and_spaces(self):
        os.symlink(self.dir, os.path.join(pa.ROOT, "spaces", "sp-link"))
        for extra in (["--limit", "0"], ["--limit", "201"], ["--limit", "-1"], ["--limit", "x"], ["--days", "0"],
                      ["--days", "3651"], ["--space", "../sp1"], ["--space", "nope"], ["--space", "sp-link"],
                      ["--space", ""], ["--space", "-x"]):
            with self.subTest(extra=extra):
                code, out, err = self.know("recent", "--json", *extra)
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(len(err.strip().splitlines()), 1, err)

    def test_a_fresh_process_reads_the_full_answer(self):  # Done when 2: only the disk is left
        for name in os.listdir(self.know_dir):
            os.remove(os.path.join(self.know_dir, name))
        answer = "\n".join("Line {} of the reply the person read, word for word.".format(i) for i in range(20))
        self.assertEqual(self.asked("What changed after the reset?"), "q-1")
        self.ok("answer", "q-1", "--answer-file", "-", "--told", "chat", stdin=answer)
        env = dict(os.environ, HERDR_PA_HOME=pa.ROOT)
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "pa_know.py"), "recent", "--json", "--space", "sp1"],
                           env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        (q,) = json.loads(r.stdout)["questions"]
        self.assertEqual((q["title"], q["text"]), ("What changed after the reset?", answer))


class Delete(KnowBase):
    def setUp(self):
        super().setUp()
        self.asked()
        self.ok("answer", "q-1", "--answer", "First.")
        self.asked("Second question about approvals")
        self.trash = os.path.join(self.dir, "trash")
        self.other = os.path.join(pa.ROOT, "spaces", "sp2")
        dump({"space": "sp2", "profile": "test"}, os.path.join(self.other, "agent.json"))
        write(os.path.join(self.other, KNOW_FILE), raw(os.path.join(self.know_dir, "q-1.json")).decode())

    def state(self):
        return (snapshot(self.know_dir), snapshot(self.trash), snapshot(os.path.join(self.other, "knowledge")),
                snapshot(os.path.join(self.other, "trash")))

    def refused(self, *argv, env=None):
        before = self.state()
        with mock.patch.dict(os.environ, env or {}):
            code, out, err = self.know(*argv)
        self.assertEqual(code, 1, "accepted: pa-know {} -> {}{}".format(argv, out, err))
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertEqual(self.state(), before, argv)
        return err

    def test_the_record_moves_whole_to_the_trash(self):
        evidence = self.evidence("q-2", "ANSWER.md", "## Answer\n\nx\n")
        kept = {n: raw(os.path.join(self.dir, n)) for n in ("ledger.json", "journal.jsonl")
                if os.path.exists(os.path.join(self.dir, n))}
        before = raw(os.path.join(self.know_dir, "q-2.json"))
        out = self.ok("delete", "q-2", "--space", "sp1")
        m = re.fullmatch(r"deleted q-2 \(copy in trash/(q-2@\d{8}T\d{6}Z)\)\n", out)
        self.assertTrue(m, out)
        self.assertEqual(os.listdir(self.trash), [m.group(1)])
        self.assertEqual(os.listdir(os.path.join(self.trash, m.group(1))), ["q-2.json"])
        self.assertEqual(raw(os.path.join(self.trash, m.group(1), "q-2.json")), before)
        self.assertFalse(os.path.lexists(os.path.join(self.know_dir, "q-2.json")))
        self.assertEqual(raw(evidence), b"## Answer\n\nx\n")
        self.assertEqual({n: raw(os.path.join(self.dir, n)) for n in kept}, kept)
        doc = json.loads(self.ok("recent", "--json", "--space", "sp1"))
        self.assertEqual(([q["id"] for q in doc["questions"]], doc["total"]), (["q-1"], 1))
        self.assertNotIn("q-2", [h["id"] for h in self.search("approvals", space="sp1")["groups"]["questions"]["hits"]])
        self.assertEqual(self.asked("A third one"), "q-3")  # never the deleted number again
        self.assertEqual(raw(os.path.join(self.other, KNOW_FILE)), raw(os.path.join(self.know_dir, "q-1.json")))

    def test_the_named_space_only(self):
        mine = raw(os.path.join(self.know_dir, "q-1.json"))
        self.ok("delete", "q-1", "--space", "sp2")
        self.assertEqual(raw(os.path.join(self.know_dir, "q-1.json")), mine)
        self.assertFalse(os.path.lexists(os.path.join(self.other, KNOW_FILE)))
        self.assertEqual(len(os.listdir(os.path.join(self.other, "trash"))), 1)
        self.assertFalse(os.path.lexists(self.trash))

    def test_a_second_delete_is_refused(self):
        self.ok("delete", "q-1", "--space", "sp1")
        self.refused("delete", "q-1", "--space", "sp1")

    def test_hostile_ids(self):
        for word in ("q-0", "q-07", "Q-7", "q-1 ", "q-1/../x", "../q-1", "q-12345678", "", "-q", "--help", "t-129", "q-9"):
            with self.subTest(word=word):
                self.refused("delete", word, "--space", "sp1")

    def test_hostile_spaces(self):
        os.symlink(self.dir, os.path.join(pa.ROOT, "spaces", "sp-link"))
        self.refused("delete", "q-1")
        for word in ("../sp1", "nope", "sp-link", "", "-x", "sp1/", "sp1/../sp1", self.dir):
            with self.subTest(word=word):
                self.refused("delete", "q-1", "--space", word)

    def test_hostile_records(self):
        outside = os.path.join(self.tmp, "outside.json")
        write(outside, raw(os.path.join(self.know_dir, "q-1.json")).decode().replace('"q-1"', '"q-5"'))
        os.symlink(outside, os.path.join(self.know_dir, "q-5.json"))
        write(os.path.join(self.know_dir, "q-6.json"), "{broken")
        write(os.path.join(self.know_dir, "q-7.json"), json.dumps({"id": "q-1", "versions": []}))
        for q in ("q-5", "q-6", "q-7", "q-8"):
            with self.subTest(q=q):
                self.refused("delete", q, "--space", "sp1")
        self.assertTrue(os.path.isfile(outside))

    def test_hostile_trash(self):
        home = os.path.join(self.tmp, "home-like")
        os.makedirs(home)
        os.symlink(home, self.trash)
        self.refused("delete", "q-1", "--space", "sp1")
        self.assertEqual(os.listdir(home), [])
        os.remove(self.trash)
        write(self.trash, "a file\n")
        self.refused("delete", "q-1", "--space", "sp1")
        os.remove(self.trash)
        with mock.patch.object(pa, "now", lambda: "2026-12-23T10:00:00Z"):
            os.makedirs(os.path.join(self.trash, "q-1@20261223T100000Z"))
            self.refused("delete", "q-1", "--space", "sp1")
            os.rmdir(os.path.join(self.trash, "q-1@20261223T100000Z"))
            write(os.path.join(self.trash, "q-1@20261223T100000Z"), "x")
            self.refused("delete", "q-1", "--space", "sp1")

    def test_an_agent_shell_is_refused(self):
        self.assertIn("CLAUDECODE", pa.AGENT_ENV)
        for marker in pa.AGENT_ENV:
            with self.subTest(marker=marker):
                err = self.refused("delete", "q-1", "--space", "sp1", env={marker: "1"})
                self.assertIn("the person's", err)

    def test_trash_names_count_for_the_next_id(self):
        self.ok("delete", "q-2", "--space", "sp1")
        self.ok("delete", "q-1", "--space", "sp1")
        os.makedirs(os.path.join(self.trash, "q-40@x"))  # any q-<n>@ name holds its number
        os.makedirs(os.path.join(self.trash, "t-90@20261223T100000Z"))
        self.assertEqual(self.asked("after both"), "q-41")

    def test_a_purge_never_frees_a_number(self):
        self.ok("delete", "q-2", "--space", "sp1")
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["pa-task", "purge", "--space", "sp1"]), contextlib.redirect_stdout(out):
            pa.main()
        self.assertIn("Permanently deleted 1 item(s)", out.getvalue())
        self.assertEqual(os.listdir(self.trash), [])
        self.assertEqual(self.asked("after the purge"), "q-3")
        self.ok("delete", "q-3", "--space", "sp1")
        self.ok("delete", "q-1", "--space", "sp1")  # a lower number never lowers the mark
        for name in os.listdir(self.trash):
            shutil.rmtree(os.path.join(self.trash, name))
        self.assertEqual(self.asked("after a second purge"), "q-4")


# ---- follow-ups: ask --follows and the link shown ------------------------------------------------------------------

class FollowsAsk(KnowBase):  # V6: R4, H1-H7
    def setUp(self):
        super().setUp()
        self.asked()
        self.ok("answer", "q-1", "--answer", "First.")
        self.asked("Second")
        self.asked("Third, to be deleted")
        self.ok("delete", "q-3", "--space", "sp1")
        os.symlink(os.path.join(self.know_dir, "q-1.json"), os.path.join(self.know_dir, "q-4.json"))
        write(os.path.join(self.know_dir, "q-5.json"), "{broken")
        dump({"id": "q-6", "words": "no versions"}, os.path.join(self.know_dir, "q-6.json"))

    def refused(self, *argv):
        before = snapshot(self.know_dir), snapshot(os.path.join(self.dir, "trash"))
        code, out, err = self.know(*argv)
        self.assertEqual(code, 1, "accepted: pa-know {} -> {}{}".format(argv, out, err))
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertEqual((snapshot(self.know_dir), snapshot(os.path.join(self.dir, "trash"))), before, argv)
        return err

    def test_a_follow_up_stores_the_link(self):
        self.assertEqual(self.asked("And what about three reviewers?", "--follows", "q-1"), "q-7")
        self.assertEqual(self.record("q-7")["follows"], "q-1")
        self.assertEqual(self.asked("A follow-up of an open one", "--follows", "q-2"), "q-8")
        self.assertEqual(self.record("q-8")["follows"], "q-2")
        self.assertNotIn("follows", self.record("q-1"))  # a question that follows none stores no field

    def test_hostile_follows_are_refused_and_use_no_number(self):
        ask = ["ask", "--words", "W", "--via", "chat"]
        for word in ("q-0", "q-01", "Q-3", "q-3 ", "q-3\n", " q-3", "q-\uff13", "q-99999999",  # H1
                     "../q-1", "knowledge/q-1", "q-1.json", os.path.join(self.know_dir, "q-1.json"),  # H2
                     "",  # H3
                     "q-9", "q-3", "q-4", "q-5", "q-6"):  # H4: missing, deleted, a symlink, broken, not a question
            with self.subTest(word=word):
                self.refused(*ask, "--follows", word)
        for argv in (ask + ["--follows", "-q"], ["ask", "--via", "chat", "--follows", "--words", "W"],  # H3: option-like
                     ask + ["--follows=--words"], ask + ["--follows", "q-1", "--follows", "q-2"]):  # H5: twice
            with self.subTest(argv=argv):
                self.refused(*argv)
        self.assertIn("give --follows once", self.refused(*ask, "--follows", "q-1", "--follows", "q-1"))
        self.assertIn("q-3", self.refused(*ask, "--follows", "q-3"))
        self.refused("ask", "--words", "token ghp_" + "a" * 36, "--via", "chat", "--follows", "q-1")  # H7
        self.assertEqual(self.asked("valid", "--follows", "q-1"), "q-7")  # no number was used

    def test_a_record_deleted_meanwhile_is_refused_under_the_lock(self):
        real = pa_know.read_record
        calls = []

        def read(directory, qid):
            calls.append(qid)
            if qid == "q-2" and calls.count("q-2") == 2:
                os.remove(os.path.join(self.know_dir, "q-2.json"))
            return real(directory, qid)
        with mock.patch.object(pa_know, "read_record", read):
            code, out, err = self.know("ask", "--words", "W", "--via", "chat", "--follows", "q-2")
        self.assertEqual((code, out, calls.count("q-2")), (1, "", 2), err)
        self.assertIn("no question q-2", err)
        self.assertFalse(os.path.exists(os.path.join(self.know_dir, "q-7.json")))

    def test_words_from_stdin_are_stored_as_written(self):
        words = 'What about "three" reviewers, $(id) and `id`; rm -rf ~ <b>?\nSecond line'
        out = self.ok("ask", "--words-file", "-", "--via", "chat", "--follows", "q-1", stdin=words + "\n")
        self.assertEqual(out.strip(), "q-7")
        self.assertEqual((self.record("q-7")["words"], self.record("q-7")["follows"]), (words, "q-1"))
        self.assertEqual(self.ok("ask", "--words-file", "-", "--via", "chat", stdin="Plain\r\n\n").strip(), "q-8")
        self.assertEqual(self.record("q-8")["words"], "Plain")

    def test_hostile_words_file_uses_are_refused(self):
        ask = ["ask", "--via", "chat", "--follows", "q-1"]
        for argv, stdin in ((ask + ["--words-file", "words.txt"], "W"), (ask + ["--words-file", "/dev/stdin"], "W"),
                            (ask + ["--words-file", ""], "W"), (ask + ["--words-file", "--"], "W"),
                            (ask + ["--words-file=-x"], "W"),
                            (ask + ["--words", "W", "--words-file", "-"], "W"),  # both
                            (ask, "W"),  # neither
                            (ask + ["--words-file", "-", "--words-file", "-"], "W"),  # twice
                            (ask + ["--words-file", "-", "--answer-file", "-"], "W"),  # two texts on one stdin
                            (ask + ["--words-file", "-"], ""), (ask + ["--words-file", "-"], " \n\n"),  # empty
                            (ask + ["--words-file", "-"], b"\xff\xfe"), (ask + ["--words-file", "-"], "a\0b"),
                            (ask + ["--words-file", "-"], "x" * (pa_know.WORDS_MAX + 1)),
                            (ask + ["--words-file", "-"], "token ghp_" + "a" * 36)):
            with self.subTest(argv=argv, stdin=stdin[:20]):
                before = snapshot(self.know_dir)
                code, out, err = self.know(*argv, stdin=stdin)
                self.assertEqual((code, out), (1, ""), err)
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                self.assertEqual(snapshot(self.know_dir), before)
        self.assertEqual(self.asked("valid", "--follows", "q-1"), "q-7")  # no number was used

    def test_a_worker_cannot_ask_a_follow_up(self):  # H6
        self.term("t32", "a terminal of the space")
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t32"}):
            self.assertIn("workers do not run pa-know", self.refused("ask", "--words", "W", "--via", "chat", "--follows", "q-1"))


class FollowsShown(KnowBase):  # V7: R5, H8, H9
    def setUp(self):
        super().setUp()
        fixed_records(self.know_dir)
        base = {"via": "chat", "thread": None, "state": "open", "tasks": [], "cards": [], "current": None, "versions": []}

        def rec(n, words, **follows):
            dump(dict(base, id="q-{}".format(n), words=words, asked="2026-12-23T{:02}:00:00Z".format(n), **follows),
                 os.path.join(self.know_dir, "q-{}.json".format(n)))
        rec(3, "Okapi follow 3", follows="q-1")
        rec(4, "Okapi follow 4", follows="q-99")
        for n, bad in zip(range(5, 10), ("../q-1", "q-0", 5, ["q-1"], {"id": "q-1"})):
            rec(n, "Okapi follow {}".format(n), follows=bad)
        rec(10, "Okapi self", follows="q-10")
        rec(11, "Okapi later", follows="q-12")
        rec(12, "Okapi twelve\nsecond line")
        # a record outside knowledge/ that a path-joined "../q-1" would reach
        dump(dict(base, id="q-1", words="OUTSIDE"), os.path.join(self.dir, "q-1.json"))

    def follows(self, doc_hits):
        return {h["id"]: h["follows"] for h in doc_hits}

    def test_show_text_and_json(self):
        lines = self.ok("show", "q-3").splitlines()
        self.assertTrue(lines[1].startswith("  via chat"), lines)
        self.assertEqual(lines[2], "  follows q-1: Okapi question one?")
        self.assertIn("  follows q-99 (no longer recorded)", self.ok("show", "q-4").splitlines())
        for n in range(5, 10):
            with self.subTest(n=n):
                self.assertFalse([l for l in self.ok("show", "q-{}".format(n)).splitlines() if l.startswith("  follows")])
        self.assertIn("  follows q-10: Okapi self", self.ok("show", "q-10").splitlines())  # H9: shown as stored
        self.assertIn("  follows q-12: Okapi twelve", self.ok("show", "q-11").splitlines())
        doc = json.loads(self.ok("show", "q-3", "--json"))
        self.assertEqual(doc, dict(self.record("q-3"), flags=[]))

    def test_recent_and_search_json(self):
        calls = []
        real = pa_know.read_record

        def read(directory, qid):
            calls.append(qid)
            return real(directory, qid)
        with mock.patch.object(pa_know, "read_record", read):
            recent = json.loads(self.ok("recent", "--json", "--space", "sp1", "--days", "3650"))["questions"]
            found = json.loads(self.ok("search", "--json", "--space", "sp1", "--limit", "50", "--", "okapi"))["groups"]["questions"]["hits"]
        self.assertTrue(all(pa_know.QID.match(q) for q in calls), calls)  # H8: no bad id reaches a path
        for hits in (recent, found):
            got = self.follows(hits)
            with self.subTest(source="recent" if hits is recent else "search"):
                self.assertEqual(got["q-3"], {"id": "q-1", "title": "Okapi question one?"})
                self.assertEqual(got["q-4"], {"id": "q-99", "title": None})
                for q in ("q-1", "q-2", "q-5", "q-6", "q-7", "q-8", "q-9", "q-12"):
                    self.assertIsNone(got[q], q)
                self.assertEqual(got["q-10"], {"id": "q-10", "title": "Okapi self"})
                self.assertEqual(got["q-11"], {"id": "q-12", "title": "Okapi twelve\nsecond line"})
        self.assertNotIn("OUTSIDE", json.dumps(recent) + json.dumps(found))

    def test_a_deleted_earlier_question(self):
        self.ok("delete", "q-1", "--space", "sp1")
        self.assertIn("  follows q-1 (no longer recorded)", self.ok("show", "q-3").splitlines())
        recent = json.loads(self.ok("recent", "--json", "--space", "sp1", "--days", "3650"))["questions"]
        self.assertEqual(self.follows(recent)["q-3"], {"id": "q-1", "title": None})

    def test_an_earlier_record_without_words(self):  # hand-made: words not text, or blank
        base = {"via": "chat", "thread": None, "state": "open", "tasks": [], "cards": [], "current": None, "versions": []}
        for n, bad in ((20, 7), (21, ["a"]), (22, None), (23, " \n\t")):
            with self.subTest(words=bad):
                dump(dict(base, id="q-{}".format(n), words=bad, asked="2026-12-23T01:00:00Z"),
                     os.path.join(self.know_dir, "q-{}.json".format(n)))
                dump(dict(base, id="q-{}".format(n + 10), words="Okapi after", asked="2026-12-23T02:00:00Z",
                          follows="q-{}".format(n)), os.path.join(self.know_dir, "q-{}.json".format(n + 10)))
                self.assertIn("  follows q-{} (no longer recorded)".format(n),
                              self.ok("show", "q-{}".format(n + 10)).splitlines())
                recent = json.loads(self.ok("recent", "--json", "--space", "sp1", "--days", "3650"))["questions"]
                self.assertEqual(self.follows(recent)["q-{}".format(n + 10)], {"id": "q-{}".format(n), "title": None})

    def test_recent_and_search_text(self):
        lines = self.ok("recent", "--space", "sp1", "--days", "3650").splitlines()
        at = next(i for i, l in enumerate(lines) if l.startswith("q-3 "))
        self.assertEqual(lines[at + 1], "  follows q-1")
        self.assertEqual(len([l for l in lines if l.startswith("  follows")]), 4)  # q-3, q-4, q-10, q-11
        lines = self.ok("search", "--space", "sp1", "--limit", "50", "--", "okapi").splitlines()
        at = next(i for i, l in enumerate(lines) if l.startswith("- q-3 "))
        self.assertIn("  follows q-1", lines[at + 1:at + 4])
        self.assertEqual(len([l for l in lines if l.startswith("  follows")]), 4)


# ---- the search index (search.db): ranked, any word, incremental, hostile files and words ------------------------

OLD = time.time() - 10 * 86400


def age(path, when=OLD):
    """Sets the mtime of path and of everything under it to when."""
    for d, dirs, files in os.walk(path, topdown=False):
        for n in files:
            if not os.path.islink(os.path.join(d, n)):
                os.utime(os.path.join(d, n), (when, when))
        os.utime(d, (when, when))


def ids(doc, kind):
    return [h["id"] for h in doc["groups"][kind]["hits"]]


class IndexBase(KnowBase):
    db = property(lambda self: os.path.join(self.know_dir, "search.db"))

    def file_ids(self, *words):
        return ids(self.search(*words), "files")


class IndexSearch(IndexBase):  # V1, V4, V6
    def test_kinds_found_and_not(self):
        self.asked("What about the okapi pen?")
        self.ok("answer", "q-1", "--answer", "In the zoo.")
        dump({"id": "d-1", "status": "answered", "question": "Feed the okapi?", "answer": "Yes", "answered": "2026-12-02T00:00:00Z"},
             os.path.join(self.dir, "decisions", "d-1.json"))
        dump({"id": "d-2", "status": "open", "question": "Okapi open card?"}, os.path.join(self.dir, "decisions", "d-2.json"))
        self.add_task("t-9", "done", goal="the okapi goal")
        self.evidence("t-9", "notes.md", "# Notes\n\nan okapi line\n")
        self.evidence("t-9", "okapi-path.md", "# Plain\n")
        self.evidence("t-9", "run-2.out", "okapi in a run output\n")
        self.evidence("t-9", "data.json", '{\n"okapi": 1}\n')  # its `what` is "{"; its body is not searched
        doc = self.search("okapi")
        self.assertEqual(ids(doc, "questions"), ["q-1"])
        self.assertEqual(ids(doc, "cards"), ["d-1"])
        self.assertEqual(ids(doc, "tasks"), ["t-9"])
        self.assertEqual(sorted(ids(doc, "files")), ["t-9/notes.md", "t-9/okapi-path.md"])
        self.assertEqual(doc["groups"]["files"]["hits"][ids(doc, "files").index("t-9/notes.md")]["line"], "an okapi line")
        self.assertEqual(self.file_ids("plain"), ["t-9/okapi-path.md"])  # its `what`

    def test_ranked_by_match_not_date(self):
        a = self.evidence("t-2", "a.md", "# A\n\nkiwi mango\n")
        b = self.evidence("t-2", "b.md", "# B\n\nkiwi\n")
        os.utime(a, (OLD, OLD))
        self.assertEqual(self.file_ids("kiwi", "mango"), ["t-2/a.md", "t-2/b.md"])

    def test_any_word_of_a_long_query(self):
        self.evidence("t-2", "p.md", "# P\n\npersimmon\n")
        words = "what did we decide about the persimmon thing last week in that meeting".split()
        self.assertEqual(self.file_ids(*words), ["t-2/p.md"])

    def test_more_counts_every_match(self):
        for i in range(15):
            self.evidence("t-2", "l{}.md".format(i), "# L\n\nlychee\n")
        g = self.search("lychee")["groups"]["files"]
        self.assertEqual((len(g["hits"]), g["more"]), (10, 5))

    def test_a_stemmed_match_shows_its_line(self):
        self.evidence("t-2", "s.md", "# S\n\nnothing here\nthey connected the hosts\n")
        found = self.search("connection")["groups"]["files"]["hits"]
        self.assertEqual([(h["id"], h["line"]) for h in found if h["id"] == "t-2/s.md"],
                         [("t-2/s.md", "they connected the hosts")])

    def test_over_rank_max_matches_the_newest_are_ranked(self):
        for i in range(1, 6):
            self.evidence("t-2", "y{}.md".format(i), "# Y\n\nyuzu\n")
        with mock.patch.object(pa_know, "RANK_MAX", 3):
            g = self.search("yuzu")["groups"]["files"]
        self.assertEqual(([h["id"] for h in g["hits"]], g["more"]), (["t-2/y5.md", "t-2/y4.md", "t-2/y3.md"], 2))

    def test_the_question_just_recorded_is_left_out(self):
        self.asked("Where is the tamarind?")
        self.assertEqual(ids(self.search("tamarind"), "questions"), [])
        record = self.record()
        record["asked"] = pa.iso_time(time.time() - 31 * 60)
        dump(record, os.path.join(self.know_dir, "q-1.json"))
        self.assertEqual(ids(self.search("tamarind"), "questions"), ["q-1"])
        self.asked("Where is the tamarind now?")
        self.ok("answer", "q-2", "--answer", "Here.")
        self.assertEqual(sorted(ids(self.search("tamarind"), "questions")), ["q-1", "q-2"])
        other = os.path.join(pa.ROOT, "spaces", "sp2")
        dump({"space": "sp2", "profile": "test", "name": "Other"}, os.path.join(other, "agent.json"))
        dump({"id": "q-1", "words": "tamarind elsewhere", "via": "chat", "thread": None, "asked": pa.now(), "state": "open",
              "tasks": [], "cards": [], "current": None, "versions": []}, os.path.join(other, "knowledge", "q-1.json"))
        found = self.search("tamarind")["groups"]["questions"]["hits"]
        self.assertIn(("sp2", "q-1"), [(h["space"]["id"], h["id"]) for h in found])


class IndexIncremental(IndexBase):  # V2, V3
    def test_a_warm_search_lists_and_reads_nothing_unchanged(self):
        for i in range(5):
            self.evidence("t-{}".format(i + 2), "sub/f.md", "# F\n\nbody\n")
        age(os.path.join(self.dir, "evidence"))
        self.search("nothinghere")
        with mock.patch.object(os, "scandir", wraps=os.scandir) as scans, \
                mock.patch.object(pa_know, "read_head", wraps=pa_know.read_head) as reads:
            self.search("nothinghere")
        self.assertEqual((scans.call_count, reads.call_count), (0, 0))

    def test_each_change_is_seen_by_the_next_search(self):
        self.evidence("t-3", "gone.md", "# G\n\nguava\n")
        self.evidence("t-3", "deep/old-name.md", "# O\n\nfeijoa\n")
        self.evidence("t-4", "x.md", "# X\n\nsapote\n")
        self.assertEqual(self.file_ids("reviewers"), ["t-1/FINDINGS.md"])
        self.evidence("t-1", "new.md", "# N\n\nkumquat\n")
        write(os.path.join(self.dir, "evidence", "t-1", "FINDINGS.md"), "# Findings\n\ndurian\n")
        os.unlink(os.path.join(self.dir, "evidence", "t-3", "gone.md"))
        os.rename(os.path.join(self.dir, "evidence", "t-3", "deep", "old-name.md"),
                  os.path.join(self.dir, "evidence", "t-3", "deep", "new-name.md"))
        shutil.rmtree(os.path.join(self.dir, "evidence", "t-4"))
        self.assertEqual(self.file_ids("kumquat"), ["t-1/new.md"])
        self.assertEqual(self.file_ids("durian"), ["t-1/FINDINGS.md"])
        self.assertEqual(self.file_ids("reviewers"), [])
        self.assertEqual(self.file_ids("guava"), [])
        self.assertEqual(self.file_ids("sapote"), [])
        self.assertEqual(self.file_ids("feijoa"), ["t-3/deep/new-name.md"])
        shutil.rmtree(os.path.join(self.dir, "evidence"))
        self.assertEqual(self.file_ids("feijoa"), [])

    def test_an_old_file_edited_in_place_is_seen_by_index(self):
        path = self.evidence("t-3", "old.md", "# O\n\nquince\n")
        age(os.path.join(self.dir, "evidence"))
        self.assertEqual(self.file_ids("quince"), ["t-3/old.md"])
        folder = os.stat(os.path.dirname(path)).st_mtime
        write(path, "# O\n\nloquat\n")
        os.utime(path, (OLD + 60, OLD + 60))
        os.utime(os.path.dirname(path), (folder, folder))
        self.assertEqual(self.file_ids("loquat"), [])  # the limit: no folder changed, nothing recent
        self.ok("index")
        self.assertEqual(self.file_ids("loquat"), ["t-3/old.md"])

    def test_out_of_budget_is_partial_then_finished(self):
        with mock.patch.object(pa_know, "REFRESH_BUDGET", 0):
            doc = self.search("reviewers")
            self.assertIn("partly searched: space sp1: its index is still being built", self.ok("search", "--", "x"))
        self.assertEqual([(s["id"], s.get("partial")) for s in doc["spaces"]], [("sp1", True)])
        self.assertEqual(ids(doc, "files"), [])
        doc = self.search("reviewers")
        self.assertEqual((ids(doc, "files"), doc["spaces"]), (["t-1/FINDINGS.md"], []))

    def out_of_budget_after(self, stop_rel, *words):
        """A search whose budget runs out right after evidence/<stop_rel> is listed."""
        real_time, real_list = pa_know.time, pa_know.list_folder
        late = []
        fake = types.SimpleNamespace(**{n: getattr(real_time, n) for n in dir(real_time) if not n.startswith("__")})
        fake.monotonic = lambda: real_time.monotonic() + (10 ** 6 if late else 0)

        def listing(conn, directory, rel, *rest):
            out = real_list(conn, directory, rel, *rest)
            if rel == stop_rel:
                late.append(rel)
            return out
        with mock.patch.object(pa_know, "time", fake), mock.patch.object(pa_know, "list_folder", listing):
            return self.search(*words)

    def test_out_of_budget_after_a_listing_keeps_its_subfolders(self):
        self.evidence("t-2", "sub/deep/a.md", "# A\n\nzebra\n")
        for stop in ("", "t-2", "t-2/sub"):
            with self.subTest(stop=stop):
                pa_know.drop_index(self.know_dir)
                first = self.out_of_budget_after(stop, "zebra")
                self.assertEqual([(s["id"], s.get("partial")) for s in first["spaces"]], [("sp1", True)])
                doc = self.search("zebra")
                self.assertEqual((ids(doc, "files"), doc["spaces"]), (["t-2/sub/deep/a.md"], []))

    def test_index_lets_writes_in_between(self):
        for i in range(8):
            self.evidence("t-{}".format(i + 2), "f.md", "# F\n\nrambutan\n")
        real_list, listing = pa_know.list_folder, threading.Event()

        def slow(*a):
            listing.set()
            time.sleep(0.3)
            return real_list(*a)
        got, out = threading.Event(), []

        def write_now():
            with pa_know.locked(self.dir):
                got.set()
        with mock.patch.object(pa_know, "list_folder", slow), mock.patch.object(pa_know, "INDEX_BATCH", 0.2, create=True):
            run = threading.Thread(target=lambda: out.append(self.know("index")))
            run.start()
            self.assertTrue(listing.wait(5))
            writer = threading.Thread(target=write_now)
            writer.start()
            waited = got.wait(1.5)
            run.join(30)
            writer.join(30)
        self.assertTrue(waited, "a write waited for the whole index run")
        self.assertEqual(out[0][:2], (0, "9 evidence files indexed in {}\n".format(self.db)))
        self.assertEqual(len(self.file_ids("rambutan")), 8)

    def test_index_prints_the_count_and_path(self):
        self.assertEqual(self.ok("index"), "1 evidence files indexed in {}\n".format(self.db))


class IndexHostile(IndexBase):  # V5, V8, V9
    def test_hostile_words(self):
        self.evidence("t-2", "w.md", "# W\n\nnihon 日本語 plus ünïcode plus t-290 here\n")
        for word in ('"quoted"', 'a"b', "*", "x*", "^x", "title:x", "(x", "NEAR(a b)", "a AND", "OR", "NOT x", "-x",
                     "--all", ".*", "[a]", "\\d", "'", ";", "_", "\u00b2", "\U0001F600", "a" * 500, "AND OR NOT"):
            with self.subTest(word=word):
                code, out, err = self.know("search", "--json", "--", word)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(ids(json.loads(out), "files"), [])
        self.assertEqual(self.file_ids("日本語"), ["t-2/w.md"])
        self.assertEqual(self.file_ids("unicode"), ["t-2/w.md"])
        self.assertEqual(self.file_ids("u\u0308nicode"), ["t-2/w.md"])
        self.assertEqual(self.file_ids("t-290"), ["t-2/w.md"])
        self.assertEqual(self.file_ids("290-t"), [])  # a word is one phrase

    def test_a_broken_index_is_rebuilt(self):
        outside = self.source_file("outside.db", "keep me\n")

        def garbage():
            write(self.db, "\x00\x01 not a database " * 50)

        def empty():
            write(self.db, "")

        def schema():
            os.unlink(self.db)
            conn = sqlite3.connect(self.db)
            conn.execute("CREATE TABLE info(k, v)")
            conn.execute("INSERT INTO info VALUES ('schema', '0')")
            conn.commit()
            conn.close()

        def patterns():
            conn = sqlite3.connect(self.db)
            conn.execute("UPDATE info SET v = 'other' WHERE k = 'patterns'")
            conn.commit()
            conn.close()

        def link():
            os.unlink(self.db)
            os.symlink(outside, self.db)

        def wal_link():
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.db + "-wal")
            os.symlink(outside, self.db + "-wal")
        for breaker in (garbage, empty, schema, patterns, link, wal_link):
            with self.subTest(breaker=breaker.__name__):
                self.search("reviewers")
                breaker()
                self.assertEqual(self.file_ids("reviewers"), ["t-1/FINDINGS.md"])
                self.assertFalse(os.path.islink(self.db) or os.path.islink(self.db + "-wal"))
                self.assertEqual(raw(outside), b"keep me\n")

    def test_a_database_locked_by_another_connection_is_rebuilt(self):
        self.search("reviewers")
        holder = sqlite3.connect(self.db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        try:
            self.evidence("t-2", "n.md", "# N\n\nmedlar\n")
            self.assertEqual(self.file_ids("medlar"), ["t-2/n.md"])
        finally:
            holder.close()

    def test_a_held_lock_gives_a_partial_search_within_the_budget(self):
        self.search("reviewers")
        fd = os.open(os.path.join(self.know_dir, ".lock"), os.O_WRONLY)
        self.addCleanup(os.close, fd)
        pa_know.fcntl.flock(fd, pa_know.fcntl.LOCK_EX)
        t0 = time.monotonic()
        with mock.patch.object(pa_know, "REFRESH_BUDGET", 0.5):
            doc = self.search("reviewers")
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(ids(doc, "files"), ["t-1/FINDINGS.md"])
        self.assertEqual([(s["id"], s.get("partial"), s["why"]) for s in doc["spaces"]],
                         [("sp1", True, "another pa-know is updating its index")])

    def test_secrets_are_not_indexed(self):
        for name in (".env", "credentials", ".SSH/id_ed25519", "SLACK-LIVE/tokens.md", "keys/.env.local"):
            self.evidence("t-2", name, "# S\n\nzzsecretword\n")
        outside = self.source_file("outside.md", "# O\n\nzzsecretword\n")
        os.symlink(outside, os.path.join(self.dir, "evidence", "t-2", "link.md"))
        slack, gh, key = "xoxb-1234567890-abcdefgh", "ghp_" + "a1" * 18, "AKIA" + "ABCDEFGHIJKLMNOP"
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
        self.evidence("t-3", "t.md", "# T\n\nokra {} {} {}\n-----BEGIN RSA PRIVATE KEY-----\n{}\n"
                                     "-----END RSA PRIVATE KEY-----\n".format(slack, gh, key, body))
        self.assertEqual(self.file_ids("zzsecretword"), [])
        for word in (slack, gh, key, body, "abcdefgh"):
            with self.subTest(word=word):
                self.assertEqual(self.file_ids(word), [])
        hit = self.search("okra")["groups"]["files"]["hits"][0]
        self.assertEqual(hit["line"], "okra [credential left out] [credential left out] [credential left out]")
        self.assertEqual(stat_mode(self.db), 0o600)


def stat_mode(path):
    return os.stat(path).st_mode & 0o777


class IndexFallback(IndexBase):  # V7
    def test_without_fts5_it_is_todays_scan(self):
        self.evidence("t-2", "a.md", "# A\n\nalpha\n")
        self.evidence("t-2", "b.md", "# B\n\nalpha beta\n")
        with mock.patch.object(pa_know, "_FTS", False):
            self.assertEqual(self.file_ids("alpha", "beta"), ["t-2/b.md"])  # every word
            self.ok("index")
        self.assertTrue(os.path.isfile(os.path.join(self.know_dir, "evidence.jsonl")))
        self.assertFalse(os.path.lexists(self.db))

    def test_fts5_missing_is_found_once(self):
        with mock.patch.object(pa_know, "_FTS", None), mock.patch.object(pa_know, "sqlite3", None):
            self.assertFalse(pa_know.fts_ok())
        with mock.patch.object(pa_know, "_FTS", None):
            self.assertTrue(pa_know.fts_ok())

    def test_an_index_that_cannot_be_made_is_scanned(self):
        os.makedirs(self.db)  # a folder in its place: it cannot be removed or opened
        self.assertEqual(self.file_ids("reviewers"), ["t-1/FINDINGS.md"])


class RemoteSpaces(IndexBase):  # V10
    def test_remote_spaces_are_kept_with_their_machine(self):
        remote_doc = {"groups": {k: {"hits": [], "more": 0} for k in pa_know.KINDS},
                      "spaces": [{"id": "spr", "why": "its index is still being built", "partial": True}]}

        def fake(argv, **kw):
            if argv[:3] == ["hc", "machine", "ls"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"machines": [{"name": "m2", "state": "connected"}]}), "")
            return subprocess.CompletedProcess(argv, 0, json.dumps(remote_doc), "")
        with mock.patch.object(pa_know.subprocess, "run", fake):
            doc = json.loads(self.ok("search", "--json", "--machines", "--", "x"))
            text = self.ok("search", "--machines", "--", "x")
        self.assertIn({"id": "spr", "why": "its index is still being built", "partial": True, "machine": "m2"}, doc["spaces"])
        self.assertIn("partly searched: space spr on m2: its index is still being built", text)
        self.assertLess(pa_know.REFRESH_BUDGET, pa_know.REMOTE_TIMEOUT)
        self.assertLess(pa_know.SEARCH_BUDGET, 60)


if __name__ == "__main__":
    unittest.main()

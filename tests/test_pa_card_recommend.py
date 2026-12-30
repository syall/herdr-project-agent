"""Delete/Keep cards carry the tool's facts only; the Project Agent adds its own recommendation with
pa-decide <card> --recommend LABEL --because-file -. Each test names the case of spec.md it proves: hostile inputs
H1-H11 (each refused with every card file byte-identical), accepted A1-A4, and the tool's cards T1-T5.

Run: python3 -m unittest -v tests/test_pa_card_recommend.py
Uses the fixtures of tests/test_pa_worker.py, tests/test_pa_worktree_batch.py and tests/test_pa_disk_hygiene.py.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pa_worker as tw  # noqa: E402
import test_pa_disk_hygiene as dh  # noqa: E402
from test_pa_worker import Base, setUpModule, tearDownModule  # noqa: E402,F401

pa, pa_hooks, load, dump, raw, write = tw.pa, tw.pa_hooks, tw.load, tw.dump, tw.raw, tw.write
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACTS = "Nothing would be lost: nothing is uncommitted.\nt-1 \"T\" is done.\n\n- Folder: /x"
TEXT = b"Checked t-1's journal and every open task.\nNothing else uses the branch.\n"


class Stdin:
    def __init__(self, data):
        self.buffer = io.BytesIO(data)


class Decide:
    """pa-decide run in-process from a folder outside any task's worktree."""

    def setUp(self):
        super().setUp()
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)

    def run_decide(self, argv, stdin=TEXT):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["pa-decide"] + list(argv) + ["--space", "sp1"]), \
                mock.patch.object(sys, "stdin", Stdin(stdin)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                pa.main()
            except pa.Problem as e:
                return 2, out.getvalue(), str(e)
            except SystemExit as e:
                return e.code, out.getvalue(), err.getvalue()
        return 0, out.getvalue(), err.getvalue()

    def snapshot(self):
        files = {}
        for sub in ("decisions", pa.ARCHIVE):
            folder = os.path.join(self.dir, sub)
            for n in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                p = os.path.join(folder, n)
                files[os.path.join(sub, n)] = os.readlink(p) if os.path.islink(p) else raw(p)
        j = os.path.join(self.dir, "journal.jsonl")
        files["journal"] = raw(j) if os.path.exists(j) else None
        return files

    def refused(self, argv, want, stdin=TEXT):
        before = self.snapshot()
        code, _out, err = self.run_decide(argv, stdin)
        self.assertNotEqual(code, 0, (argv, err))
        self.assertIn(want, err, (argv, stdin[:40]))
        self.assertEqual(self.snapshot(), before, argv)
        return err


class Hostile(Decide, Base):
    def path(self, cid, folder="decisions"):
        return os.path.join(self.dir, folder, cid + ".json")

    def put(self, cid, folder="decisions", **fields):
        card = dict({"id": cid, "kind": "worktree", "task": "t-1", "question": "Delete the finished worktree?",
                     "context": pa.PENDING + "\n\n" + FACTS,
                     "options": [{"label": "Delete", "detail": "The folder goes."}, {"label": "Keep", "detail": "k"}],
                     "recommendation": None, "status": "open", "answer": None, "note": None,
                     "snapshot": {"uncommitted": 0}, "created": "2026-12-30T10:00:00Z", "answered": None}, **fields)
        os.makedirs(os.path.join(self.dir, folder), exist_ok=True)
        dump(card, self.path(cid, folder))
        return card

    def test_h1_card_words_that_are_not_a_card(self):
        self.put("c12")
        for word in ("../c12", "c12.json", "decisions/c12", os.path.join(self.dir, "decisions", "c12"), "",
                     "c1\x002", "c12\n"):
            self.refused([word, "--recommend", "Keep", "--because-file", "-"], "is not a card id or number")
        self.refused(["-c12", "--recommend", "Keep", "--because-file", "-"], "required: card")

    def test_h2_symbolic_links(self):
        self.put("c13")
        os.symlink(self.path("c13"), self.path("c12"))
        self.refused(["c12", "--recommend", "Keep", "--because-file", "-"], "symbolic link")
        real = os.path.join(self.dir, "decisions-real")
        os.rename(os.path.join(self.dir, "decisions"), real)
        os.symlink(real, os.path.join(self.dir, "decisions"))
        self.refused(["c13", "--recommend", "Keep", "--because-file", "-"], "symbolic link")

    def test_h3_archived_or_missing(self):
        self.put("c12", folder=pa.ARCHIVE)
        self.refused(["c12", "--recommend", "Keep", "--because-file", "-"], "only in decisions-archive")
        self.assertFalse(os.path.exists(self.path("c12")))
        self.refused(["c999", "--recommend", "Keep", "--because-file", "-"], "no card is numbered c999")

    def test_h4_closed_cards(self):
        self.put("c1", status="answered", answer="Keep")
        self.put("c2", status="withdrawn")
        self.put("c3", status="answered", answer="Other", other=True, note="keep it for now")
        for cid in ("c1", "c2", "c3"):
            self.refused([cid, "--recommend", "Keep", "--because-file", "-"], "is not open")

    def test_h5_other_kinds(self):
        kinds = {"c1": "unrecorded-worktrees", "c2": "leftovers", "c3": "push", "c4": "queue", "c5": "rule",
                 "c6": "Worktree", "c7": "worktree "}
        for cid, kind in kinds.items():
            self.put(cid, kind=kind)
        self.put("c8")
        no_kind = load(self.path("c8"))
        del no_kind["kind"]
        dump(no_kind, self.path("c8"))
        for cid in list(kinds) + ["c8"]:
            self.refused([cid, "--recommend", "Keep", "--because-file", "-"], "not a Delete/Keep card")

    def test_h6_already_recommended_or_edited(self):
        self.put("c1", recommendation="Keep", recommendedBy="project-agent",
                 context="I recommend Keep.\nbecause\n\n" + FACTS)
        self.put("c2", recommendation="Delete", context="Recommended: Delete. " + FACTS)
        self.refused(["c1", "--recommend", "Delete", "--because-file", "-"], "already recommends")
        self.refused(["c2", "--recommend", "Keep", "--because-file", "-"], "already recommends")
        for n, context in enumerate((pa.PENDING + " edited\n\n" + FACTS, " " + pa.PENDING + "\n\n" + FACTS,
                                     "Recommended: Keep. " + FACTS, FACTS, ""), 3):
            self.put("c{}".format(n), context=context)
            self.refused(["c{}".format(n), "--recommend", "Keep", "--because-file", "-"], "waiting line")

    def test_h7_labels(self):
        self.put("c1")
        self.put("c2", kind="worktrees", options=[{"label": "Delete all 3", "scope": "all"},
                                                  {"label": "Keep all 3", "scope": "keep"}])
        self.put("c3", options=[{"label": "Remove"}, {"label": "Stay"}])
        for label in ("delete", "DELETE", " Delete", "Delete ", "Other", "", "Remove"):
            self.refused(["c1", "--recommend", label, "--because-file", "-"], "is not one of")
        self.refused(["c2", "--recommend", "Delete all", "--because-file", "-"], "is not one of")
        self.refused(["c1", "--recommend", "--because-file", "-"], "expected one argument")

    def test_h8_bad_text(self):
        self.put("c1")
        argv = ["c1", "--recommend", "Keep", "--because-file", "-"]
        self.refused(argv, "empty", b"")
        self.refused(argv, "empty", b"  \n \n\n")
        self.refused(argv, "not UTF-8", b"ok \xff\xfe")
        self.refused(argv, "over 1200", b"x" * 1201)
        for ch in ("\r", "\t", "\x1b", "\u2028", "\u202e", "\x00"):
            self.refused(argv, "control character", "a {} b\nc".format(ch).encode())

    def test_h8_bad_options(self):
        self.put("c1")
        self.refused(["c1", "--recommend", "Keep", "--because-file", "x.txt"], "--because-file -")
        self.refused(["c1", "--recommend", "Keep", "--because-file", "/dev/stdin"], "--because-file -")
        self.refused(["c1", "--recommend", "Keep", "--because-file", "-", "--because-file", "-"], "once")
        self.refused(["c1", "--recommend", "Keep"], "--because-file -")
        self.refused(["c1", "--because-file", "-"], "goes with --recommend")

    def test_h9_combinations(self):
        self.put("c1")
        for extra in (["--answer", "Keep"], ["--quote", "x"], ["--withdraw"], ["--why", "x"], ["--ran"],
                      ["--context-file", "-"]):
            self.refused(["c1", "--recommend", "Keep", "--because-file", "-"] + extra, "takes no")

    def test_h10_a_worker_is_refused(self):
        self.put("c1")
        self.add_task("t-1", workers=[{"address": "t7", "job": "build"}])
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t7"}):
            self.refused(["c1", "--recommend", "Keep", "--because-file", "-"], "workers do not run pa-decide")
        wt = os.path.join(self.tmp, "wt")
        dump({"task": "t-1"}, os.path.join(wt, ".claude", "pa-task.json"))
        os.chdir(wt)
        self.refused(["c1", "--recommend", "Keep", "--because-file", "-"], "workers do not run pa-decide")

    def test_h11_answered_meanwhile_keeps_the_answer(self):
        self.put("c1")
        real, reads = pa.card_text, []

        def read_then_answer(path):
            text = real(path)
            reads.append(path)
            if len(reads) == 1:
                card = json.loads(text)
                card.update(status="answered", answer="Delete", note=None, answeredBy="person, in the panel")
                dump(card, path)
            return text if len(reads) == 1 else real(path)

        with mock.patch.object(pa, "card_text", read_then_answer):
            code, _out, err = self.run_decide(["c1", "--recommend", "Keep", "--because-file", "-"])
        self.assertEqual(code, 2)
        self.assertIn("changed while it was read", err)
        c = load(self.path("c1"))
        self.assertEqual((c["status"], c["answer"], c["recommendation"]), ("answered", "Delete", None))
        self.assertNotIn("recommendedBy", c)

    def test_a4_1200_characters_with_newlines(self):
        self.put("c1")
        text = ("ü" * 99 + "\n") * 12
        self.assertEqual(len(text), 1200)
        code, out, err = self.run_decide(["c1", "--recommend", "Delete", "--because-file", "-"], text.encode() + b"\n")
        self.assertEqual(code, 0, err)
        c = load(self.path("c1"))
        self.assertEqual(c["context"], "I recommend Delete.\n" + text[:-1] + "\n\n" + FACTS)
        self.assertEqual(out, "c1 recommends Delete.\n")


    # ---- the card's whole context stays within the tool's cap ----
    def test_h12_reasons_that_pass_the_cap(self):
        cap = pa_hooks.CONTEXT_MAX
        self.put("c1", context=pa.PENDING + "\n\n" + "x" * (cap - len(pa.PENDING) - 2))
        self.assertEqual(len(load(self.path("c1"))["context"]), cap)
        self.refused(["c1", "--recommend", "Keep", "--because-file", "-"], "over {}".format(cap))
        self.put("c2", context=pa.PENDING + "\n\n" + "y" * (cap - 300))
        err = self.refused(["c2", "--recommend", "Keep", "--because-file", "-"], "over {}".format(cap), b"r" * 1200)
        self.assertIn("at most 280 characters", err)

    def test_a5_reasons_fill_the_cap_exactly(self):
        cap = pa_hooks.CONTEXT_MAX
        facts = "\n" + "x" * 1000
        self.put("c1", context=pa.PENDING + "\n" + facts)
        text = "r" * (cap - len("I recommend Keep.\n\n") - len(facts))
        code, _out, err = self.run_decide(["c1", "--recommend", "Keep", "--because-file", "-"], text.encode())
        self.assertEqual(code, 0, err)
        self.assertEqual(len(load(self.path("c1"))["context"]), cap)

    def test_a5_a_batch_card_has_the_batch_cap(self):
        facts = "\n" + "x" * (pa_hooks.CONTEXT_MAX + 500)
        self.put("c1", kind="worktrees", context=pa.PENDING + "\n" + facts,
                 options=[{"label": "Delete all 3", "scope": "all"}, {"label": "Keep all 3", "scope": "keep"}])
        code, _out, err = self.run_decide(["c1", "--recommend", "Keep all 3", "--because-file", "-"])
        self.assertEqual(code, 0, err)

    # ---- a card named as the tool named Delete/Keep cards before they had a kind ----
    def test_a6_legacy_named_card_without_kind(self):
        for cid in ("d-wt-t-1", "d-wt-t-1-review", "d-wt-scratch-3", "d-wt-shell-4"):
            card = self.put(cid)
            del card["kind"]
            dump(card, self.path(cid))
            code, _out, err = self.run_decide([cid, "--recommend", "Keep", "--because-file", "-"])
            self.assertEqual(code, 0, (cid, err))
        card = self.put("d-wt-batch-2", options=[{"label": "Delete all 3"}, {"label": "Keep all 3"}])
        del card["kind"]
        dump(card, self.path("d-wt-batch-2"))
        code, _out, err = self.run_decide(["d-wt-batch-2", "--recommend", "Keep all 3", "--because-file", "-"])
        self.assertEqual(code, 0, err)
        card = self.put("d-wt-unrecorded-2")
        del card["kind"]
        dump(card, self.path("d-wt-unrecorded-2"))
        self.refused(["d-wt-unrecorded-2", "--recommend", "Keep", "--because-file", "-"], "not a Delete/Keep card")

    def test_context_file_refuses_a_legacy_delete_keep_card(self):
        card = self.put("d-wt-t-1", recommendation="Delete", context="Recommended: Delete. " + FACTS)
        del card["kind"]
        dump(card, self.path("d-wt-t-1"))
        self.refused(["d-wt-t-1", "--context-file", "-"], "tool's card")

class ToolCards(Decide, dh.ShellBase):
    """Cards from pa-worktree check: the four kinds, as the person and the Project Agent see them."""

    def opened(self, kind):
        """[(id, card)] of the open cards of `kind` in decisions/."""
        return [(cid, c) for cid, c in pa.open_card_files(self.dir) if c.get("kind") == kind]

    def one(self, kind):
        found = self.opened(kind)
        self.assertEqual(len(found), 1, found)
        return found[0]

    def assertFactsOnly(self, card, facts_head):
        lines = card["context"].split("\n")
        self.assertEqual(lines[:2], [pa.PENDING, ""])
        self.assertTrue(lines[2].startswith(facts_head), lines[2])
        self.assertNotIn("Recommended:", card["context"])
        self.assertIsNone(card["recommendation"])
        self.assertNotIn("recommendedBy", card)

    def check_ok(self, *extra, open_cards=True):
        code, out, err = self.check(*extra, open_cards=open_cards)
        self.assertEqual(code, 0, out + err)
        return out

    # ---- T1: each kind opens with no recommendation ----
    def test_t1_worktree_cards_lossless_and_lossy(self):
        self.done("t-4")
        self.check_ok()
        cid, card = self.one("worktree")
        self.assertFactsOnly(card, "Nothing would be lost: ")
        self.answer(cid, "Keep")
        tree = self.done("t-6")
        write(os.path.join(tree, "README"), "edited\n")
        self.check_ok()
        _cid, card = self.one("worktree")
        self.assertFactsOnly(card, "Deleting would lose 1 uncommitted or untracked file (README).")

    def test_t1_worktree_card_cannot_tell(self):
        tree = self.done("t-4")
        with mock.patch.object(pa_hooks, "describe_worktree", side_effect=RuntimeError("git timed out")):
            self.check_ok()
        _cid, card = self.one("worktree")
        self.assertFactsOnly(card, "Cannot tell what would be lost: ")
        self.assertTrue(os.path.isdir(tree))

    def test_t1_scratch_and_holder_and_batch(self):
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a")
        self.check_ok()
        _cid, card = self.one("scratch")
        self.assertFactsOnly(card, "Deleting would lose every file in it: ")
        for sub in ("decisions",):
            for n in os.listdir(os.path.join(self.dir, sub)):
                os.remove(os.path.join(self.dir, sub, n))
        shutil.rmtree(os.path.join(self.jobs, dh.SPACE, "t-5-a"))
        self.shell("t-7-x")
        self.check_ok()
        _cid, card = self.one("holder")
        self.assertFactsOnly(card, "Nothing would be lost")
        self.done("t-4")
        self.add_task("t-8", "done", None, [])
        self.scratch("t-8-a")
        self.check_ok()
        _cid, card = self.one("worktrees")
        self.assertFactsOnly(card, "Only job scratch of finished tasks would be lost.")

    # ---- T5: the Delete detail follows the facts ----
    def test_t5_delete_detail(self):
        self.done("t-4")
        self.check_ok()
        cid, card = self.one("worktree")
        self.assertEqual(card["options"][0], {"label": "Delete", "detail": "The folder goes."})
        self.answer(cid, "Keep")
        tree = self.done("t-6")
        write(os.path.join(tree, "README"), "edited\n")
        self.check_ok()
        _cid, card = self.one("worktree")
        self.assertEqual(card["options"][0]["detail"],
                         "The folder goes; with it, everything listed above that is not saved elsewhere.")

    # ---- A1, A3: the Project Agent's recommendation ----
    def test_a1_recommend_keep_on_a_worktree_card(self):
        self.done("t-4")
        out = self.check_ok()
        cid, before = self.one("worktree")
        name = pa.card_name(self.dir, cid)
        self.assertIn("opened card {} (no recommendation yet: pa-decide {} --recommend <option> --because-file -)".format(
            name, name), out)
        code, said, err = self.run_decide([name, "--recommend", "Keep", "--because-file", "-"], b"Line one.\nLine two.\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(said, "{} recommends Keep.\n".format(name))
        after = load(os.path.join(self.dir, "decisions", cid + ".json"))
        facts = before["context"].split("\n", 1)[1]
        self.assertEqual(after["context"], "I recommend Keep.\nLine one.\nLine two.\n" + facts)
        self.assertTrue(after["context"].startswith("I recommend Keep.\nLine one.\nLine two.\n\nNothing would be lost"))
        self.assertEqual((after["recommendation"], after["recommendedBy"]), ("Keep", "project-agent"))
        rest = {k: v for k, v in after.items() if k not in ("context", "recommendation", "recommendedBy")}
        self.assertEqual(rest, {k: v for k, v in before.items() if k not in ("context", "recommendation")})
        self.refused([name, "--recommend", "Delete", "--because-file", "-"], "already recommends")

    def test_a2_batch_exact_label(self):
        self.done("t-4")
        self.done("t-6")
        tree = self.done("t-8")
        write(os.path.join(tree, "README"), "edited\n")
        self.check_ok()
        cid, _card = self.one("worktrees")
        name = pa.card_name(self.dir, cid)
        code, _out, err = self.run_decide([name, "--recommend", "Delete the 2 where nothing is lost", "--because-file", "-"])
        self.assertEqual(code, 0, err)
        card = load(os.path.join(self.dir, "decisions", cid + ".json"))
        self.assertEqual(card["recommendation"], "Delete the 2 where nothing is lost")
        self.assertTrue(card["context"].startswith("I recommend Delete the 2 where nothing is lost.\n" + TEXT.decode()))

    def test_a3_scratch_and_holder(self):
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a")
        self.check_ok()
        cid, _card = self.one("scratch")
        code, _out, err = self.run_decide([pa.card_name(self.dir, cid), "--recommend", "Delete", "--because-file", "-"])
        self.assertEqual(code, 0, err)
        self.assertEqual(load(os.path.join(self.dir, "decisions", cid + ".json"))["recommendation"], "Delete")
        self.answer(cid, "Keep")
        self.shell("t-7-x")
        self.check_ok()
        cid, _card = self.one("holder")
        code, _out, err = self.run_decide([pa.card_name(self.dir, cid), "--recommend", "Keep", "--because-file", "-"])
        self.assertEqual(code, 0, err)
        self.assertEqual(load(os.path.join(self.dir, "decisions", cid + ".json"))["recommendedBy"], "project-agent")

    # ---- T2: asked again, a card has no recommendation ----
    def test_t2_asked_again_after_the_pa_recommended(self):
        self.done("t-4")
        self.check_ok()
        cid, _card = self.one("worktree")
        code, _out, err = self.run_decide([pa.card_name(self.dir, cid), "--recommend", "Delete", "--because-file", "-"])
        self.assertEqual(code, 0, err)
        self.set_state("t-4", "in-progress")
        self.check_ok()
        self.assertEqual(load(os.path.join(self.dir, "decisions", cid + ".json"))["status"], "withdrawn")
        self.set_state("t-4", "done")
        self.check_ok()
        again, card = self.one("worktree")
        self.assertEqual(again, cid)
        self.assertFactsOnly(card, "Nothing would be lost: ")

    # ---- T3: the waiting cards are listed ----
    def test_t3_waiting_cards_listed(self):
        self.done("t-4")
        self.check_ok()
        cid, _card = self.one("worktree")
        name = pa.card_name(self.dir, cid)
        line = ("card {} waits for your recommendation: pa-decide {} --recommend <option> --because-file - "
                "(worktrees.md, Your recommendation)".format(name, name))
        self.assertIn(line, self.check_ok(open_cards=False))
        self.assertIn(line, self.check_ok())
        code, _out, err = self.run_decide([name, "--recommend", "Keep", "--because-file", "-"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("waits for your recommendation", self.check_ok())
        self.assertNotIn("waits for your recommendation", self.check_ok(open_cards=False))

    # ---- T4: an old tool recommendation is asked again ----
    def test_t4_old_tool_recommendation(self):
        self.done("t-4")
        self.check_ok()
        cid, card = self.one("worktree")
        path = os.path.join(self.dir, "decisions", cid + ".json")
        card.update(recommendation="Delete", context="Recommended: Delete. " + card["context"].split("\n", 2)[2])
        dump(card, path)
        old = raw(path)
        out = self.check_ok(open_cards=False)
        self.assertIn("card {} is open, but its recommendation was the tool's; asked again for the Project Agent's; "
                      "--open-cards withdraws it and asks again".format(pa.card_name(self.dir, cid)), out)
        self.assertEqual(raw(path), old)
        out = self.check_ok()
        self.assertIn("withdrew card {}: its recommendation was the tool's".format(pa.card_name(self.dir, cid)), out)
        again, card = self.one("worktree")
        self.assertEqual(again, cid)
        self.assertFactsOnly(card, "Nothing would be lost: ")
        self.assertIn("its recommendation was the tool's", "\n".join(str(l.get("why")) for l in self.journal()))

    def test_t4_old_batch_card_and_an_answered_one(self):
        self.done("t-4")
        self.done("t-6")
        self.check_ok()
        bid, card = self.one("worktrees")
        card.update(recommendation="Delete all 2")
        dump(card, os.path.join(self.dir, "decisions", bid + ".json"))
        self.check_ok()
        self.assertEqual(load(os.path.join(self.dir, "decisions", bid + ".json"))["status"], "withdrawn")
        nid, card = self.one("worktrees")
        self.assertNotEqual(nid, bid)
        self.assertFactsOnly(card, "Nothing would be lost.")
        card.update(recommendation="Keep all 2", status="answered", answer="Keep all 2", answeredBy="person, in the panel")
        path = os.path.join(self.dir, "decisions", nid + ".json")
        dump(card, path)
        old = raw(path)
        self.check_ok()
        self.assertEqual(raw(path), old)


    # ---- R5 for every spelling of a Delete/Keep card ----
    def asked_again_after(self, kind, rename=None):
        cid, card = self.one(kind)
        path = os.path.join(self.dir, "decisions", cid + ".json")
        old = dict(card, recommendation=card["options"][0]["label"])
        if rename:
            os.remove(path)
            cid, path = rename, os.path.join(self.dir, "decisions", rename + ".json")
            old["id"] = rename
            del old["kind"]
        dump(old, path)
        out = self.check_ok()
        self.assertEqual(load(path)["status"], "withdrawn", out)
        nid, card = self.one(kind)
        self.assertIsNone(card["recommendation"])
        self.assertNotIn("recommendedBy", card)
        name = pa.card_name(self.dir, nid)
        self.assertIn("card {} waits for your recommendation".format(name), out)
        return cid, nid

    def old_scratch_then_holder(self, scratch_id=None, holder_id=None):
        self.add_task("t-5", "done", None, [])
        self.scratch("t-5-a")
        self.check_ok()
        self.asked_again_after("scratch", scratch_id)
        for n in os.listdir(os.path.join(self.dir, "decisions")):
            os.remove(os.path.join(self.dir, "decisions", n))
        shutil.rmtree(os.path.join(self.jobs, dh.SPACE, "t-5-a"))
        self.shell("t-7-x")
        self.check_ok()
        self.asked_again_after("holder", holder_id)

    def test_t4_old_scratch_and_holder_cards(self):
        self.old_scratch_then_holder()

    def test_t4_legacy_scratch_and_holder_cards_without_kind(self):
        self.old_scratch_then_holder("d-wt-scratch-1", "d-wt-shell-1")

    def test_t4_legacy_worktree_card_without_kind(self):
        self.done("t-4")
        self.check_ok()
        cid, nid = self.asked_again_after("worktree", "d-wt-t-4")
        self.assertTrue(pa_hooks.is_new_id(nid), nid)
        self.check_ok()
        self.assertEqual(self.one("worktree")[0], nid)
        self.assertEqual(load(os.path.join(self.dir, "decisions", cid + ".json"))["status"], "withdrawn")

    def test_t4_legacy_batch_card_without_kind(self):
        self.done("t-4")
        self.done("t-6")
        self.check_ok()
        cid, nid = self.asked_again_after("worktrees", "d-wt-batch-1")
        self.assertNotEqual(nid, cid)

    def test_t3_a_card_with_no_waiting_line_is_not_listed(self):
        self.done("t-4")
        self.check_ok()
        cid, card = self.one("worktree")
        path = os.path.join(self.dir, "decisions", cid + ".json")
        dump(dict(card, context=card["context"].split("\n", 2)[2]), path)
        self.assertNotIn("waits for your recommendation", self.check_ok())


class CoreText(unittest.TestCase):
    """R6, R7: the Project Agent's checks in worktrees.md, the Workers bullet and the usage line."""

    def read(self, *parts):
        with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
            return f.read()

    def test_r6_your_recommendation(self):
        raw = self.read("runtime", "core", "reference", "worktrees.md")
        self.assertIn("\n## Your recommendation\n", raw)
        section = " ".join(raw.split("## Your recommendation", 1)[1].split())
        for words in ("1. the card's facts and its evidence file", "2. the task: its state, its last journal lines",
                      "3. every other task not done", "4. open cards that name the task",
                      "5. workers: any live or kept worker", "6. what is not in git", "7. the person's words",
                      "Recommend Keep when anything still needs it, or when a check could not be made (say which).",
                      "Delete only if you name what would be lost and why it is not needed",
                      "`pa-decide c<n> --recommend \"<option label, exactly>\" --because-file -`",
                      "`pa-doctor --card c<n>`", "(`t-290, the Slack retry fix, builds on this branch`)",
                      "Your recommendation never answers the card"):
            self.assertIn(words, section)
        flat = " ".join(raw.split())
        self.assertNotIn("Every Delete/Keep card recommends one option by content", flat)
        self.assertIn("The tool writes every Delete/Keep card with facts only and no recommendation", flat)

    def test_r7_orchestrator_and_usage(self):
        orch = " ".join(self.read("runtime", "core", "orchestrator.md").split())
        self.assertIn("The tool gives facts only: read `reference/worktrees.md` before you act on a worktree card or its "
                      "answer, and recommend on each card it opened or lists as waiting in the same pass (Your "
                      "recommendation).", orch)
        self.assertIn("your own recommendation, or silence never closes a card", orch)
        self.assertIn("--recommend LABEL --because-file -", pa.__doc__)


if __name__ == "__main__":
    unittest.main()

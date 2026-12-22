"""Cards named only by their c-number for the person: new cards are c<n> (pa-card-new, decisions/c<n>.json), the
panel's notice names the number, every command taking a card id takes c<n>, an older d- card still resolves, and no
person-facing text in the tools or the panel prints a card's file id.

Run from tests/: python3 -m unittest -v test_pa_card_labels
Uses test_pa_worker's temp homes (its module setup runs here too): no real space is read or written.
"""
import glob
import json
import os
import re
import unittest

import test_pa_worker as w
from test_pa_card_numbers import CardsBase, pa_phone
from test_pa_worker import dump, raw, pa

setUpModule = w.setUpModule
tearDownModule = w.tearDownModule

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


class NewIds(CardsBase):
    def new(self, *argv):
        return self.run_pa("pa-card-new", "--space", "sp1", *argv)

    def test_r6_new_cards_are_numbered_c_files(self):
        code, out, err = self.new()
        self.assertEqual((code, out), (0, "c1\n"), err)
        code, out, err = self.new()
        self.assertEqual((code, out), (0, "c2\n"), err)
        self.assertEqual(self.doc()["numbers"], {"c1": 1, "c2": 2})
        self.hand("c2", 1)
        self.assertEqual(pa.card_name(self.dir, "c2"), "c2", "the file named by its id is the card of that number")

    def test_r6_the_new_number_is_never_an_existing_cards(self):
        self.hand("d-1", 1)
        self.hand("c2", 2)  # a c-file cards.json does not record yet
        dump({"id": "c3", "status": "answered", "question": "Q", "options": []},
             os.path.join(self.dir, "decisions-archive", "c3.json"))
        code, out, err = self.new()
        self.assertEqual(code, 0, err)
        cid = out.strip()
        self.assertNotIn(cid, ("c1", "c2", "c3"))
        self.assertEqual(self.doc()["numbers"][cid], int(cid[1:]))
        self.assertFalse(os.path.lexists(self.dec(cid)), "it names a file not yet written")
        self.assertEqual(len(set(self.doc()["numbers"].values())), len(self.doc()["numbers"]), "no number twice")

    def test_r6_a_broken_cards_json_gives_no_id(self):
        for text in ("[]", "{", json.dumps({"version": 2, "numbers": {}})):
            with self.subTest(text):
                w.write(self.cards_path, text)
                code, out, err = self.new()
                self.assertEqual((code, out), (2, ""))
                self.assertIn("cards.json", err)
                self.assertEqual(raw(self.cards_path), text.encode())
                self.assertEqual(os.listdir(os.path.join(self.dir, "decisions")), [])

    def test_r6_bad_arguments_refused(self):
        for argv in (["--space"], ["-x"], ["--space", "-x"], ["--space", ""], ["c1"], ["--space", "sp1", "x"]):
            with self.subTest(argv):
                code, out, _err = self.run_pa("pa-card-new", *argv)
                self.assertEqual((code, out), (2, ""))
        self.assertFalse(os.path.lexists(self.cards_path))

    def test_r6_a_worker_gets_no_card_id(self):
        tree = os.path.join(self.tmp, "tree")
        dump({"task": "t-1"}, os.path.join(tree, ".claude", "pa-task.json"))
        os.makedirs(os.path.join(tree, "src"))
        os.chdir(os.path.join(tree, "src"))
        code, out, err = self.new()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("worker", err)
        os.chdir(w.TMP)
        self.ledger({"version": 1, "tasks": [{"id": "t-1", "state": "in-progress", "workers": [{"address": "w7"}]}]})
        os.environ["HC_TERMINAL_ID"] = "w7"
        try:
            code, out, err = self.new()
        finally:
            os.environ.pop("HC_TERMINAL_ID", None)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("worker", err)
        self.assertFalse(os.path.lexists(self.cards_path))


class Notice(unittest.TestCase):
    def test_r2_the_notice_names_the_number_first(self):
        self.assertEqual(pa.panel_notice("c7", {"answer": "Approve"}), "card c7 answered: Approve")
        other = pa.panel_notice("c7", {"answer": "Other", "note": "later"})
        self.assertTrue(other.startswith("card c7 answered Other"), other)


class Commands(CardsBase):
    """R3: pa-decide, pa-doctor --card and pa-task unarchive take c<n>; an older d- card resolves by id and number."""

    def setUp(self):
        super().setUp()
        self.hand("d-347", 1)
        pa_phone.open_cards(self.dir)  # d-347 is c1
        code, out, err = self.run_pa("pa-card-new", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.new = out.strip()
        self.hand(self.new, 2)

    def status(self, cid):
        return json.loads(raw(self.dec(cid)))["status"]

    def test_r3_doctor_by_number_and_by_id(self):
        for word, label in (("c1", "c1"), ("d-347", "c1"), (self.new, self.new)):
            with self.subTest(word):
                code, out, err = self.run_pa("pa-doctor", "--space", "sp1", "--card", word)
                self.assertEqual(code, 0, err)
                self.assertTrue(out.startswith(label + ": reads plainly"), out)
                self.assertNotIn("d-347", out)

    def test_r3_decide_a_new_card_and_an_old_one(self):
        code, out, err = self.run_pa("pa-decide", self.new, "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.status(self.new), "withdrawn")
        self.assertIn(self.new + " withdrawn", out)
        code, out, err = self.run_pa("pa-decide", "c1", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.status("d-347"), "withdrawn")
        self.assertIn("c1 withdrawn", out)
        self.assertNotIn("d-347", out)

    def test_r3_decide_an_old_card_by_its_id(self):
        code, out, err = self.run_pa("pa-decide", "d-347", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.status("d-347"), "withdrawn")
        self.assertNotIn("d-347", out)

    def test_r3_unarchive_by_number(self):
        os.makedirs(os.path.join(self.dir, "decisions-archive"), exist_ok=True)
        for cid in ("d-347", self.new):
            os.rename(self.dec(cid), os.path.join(self.dir, "decisions-archive", cid + ".json"))
        for word, cid, label in (("c1", "d-347", "c1"), (self.new, self.new, self.new)):
            with self.subTest(word):
                code, out, err = self.run_pa("pa-task", "unarchive", word, "--space", "sp1")
                self.assertEqual(code, 0, err)
                self.assertTrue(os.path.isfile(self.dec(cid)))
                self.assertEqual(out.strip(), "Moved {} back to decisions/.".format(label))

    def test_r3_hostile_card_words_refused_nothing_written(self):
        names = ("decisions", "decisions-archive")
        os.makedirs(os.path.join(self.dir, "decisions-archive"), exist_ok=True)
        before = ({n: sorted(os.listdir(os.path.join(self.dir, n))) for n in names}, raw(self.cards_path),
                  raw(self.dec("d-347")), raw(self.dec(self.new)))
        for word in ("-c1", "c0", "c01", "c1000000000", "../c1", "c1.json", "", " c1", "c1 ", "decisions/c1",
                     self.dec("d-347"), "c-1", "c99"):
            with self.subTest(word=word):
                code, _o, _e = self.run_pa("pa-decide", word, "--withdraw", "--why", "x", "--space", "sp1")
                self.assertEqual(code, 2, word)
                code, _o, _e = self.run_pa("pa-doctor", "--space", "sp1", "--card", word)
                self.assertNotEqual(code, 0, word)
        after = ({n: sorted(os.listdir(os.path.join(self.dir, n))) for n in names}, raw(self.cards_path),
                 raw(self.dec("d-347")), raw(self.dec(self.new)))
        self.assertEqual(after, before)


# Text that echoes the word the person or agent typed, text the journal keeps (its "why" holds ids), answered_step
# (its callers pass the card's name) and card_head's fallback for another machine's card published with no number.
ALLOWED = ("no card {}", "No card {}", "No open card {}", "no decision card {}", '"why":', "mark_removed_everywhere(",
           "Card {} was answered in conversation", "run pa-worker close --card {}",
           '"Card {}".format(c["id"]) if', 'else "Card {}".format(c["id"])')
PY = re.compile(r'''["'][^"'\n]*\b(?:[Cc]ard|decision)s? \{\d?\}[^"'\n]*["'][^\n]*\.format\((?:[^()]*?, )?'''
                r'''(?:(?:cid|card_id|args\.card)\b|(?:card|entry|c|row|box|e)\[["'](?:id|card)["']\])''')
JS = re.compile(r'''(?:[Cc]ard|decision|Needs your decision:) \$\{(?:entry|c|card|e)\.id\}|decision \$\{''')


class NoRawIds(unittest.TestCase):
    def test_r1_no_person_facing_text_prints_a_card_id(self):
        paths = sorted(glob.glob(os.path.join(REPO, "runtime", "tools", "*.py"))) \
            + sorted(glob.glob(os.path.join(REPO, "mods", "project-agent", "*.js")))
        self.assertGreater(len(paths), 5)
        found = []
        for path in paths:
            rx = JS if path.endswith(".js") else PY
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    if rx.search(line) and not any(a in line for a in ALLOWED):
                        found.append("{}:{}: {}".format(os.path.relpath(path, REPO), n, line.strip()))
        self.assertEqual(found, [])

    def test_r1_the_scan_catches_a_raw_id(self):
        self.assertTrue(PY.search('''    print("card {} answered".format(cid))'''))
        self.assertTrue(PY.search('''    return "Card {} is open".format(card["id"])'''))
        self.assertTrue(JS.search("notice(`card ${entry.id} answered`)"))
        self.assertFalse(PY.search('''    print("card {} answered".format(pa.card_name(d, cid)))'''))


class CoreText(unittest.TestCase):
    def text(self, *parts):
        with open(os.path.join(REPO, "runtime", "core", *parts), encoding="utf-8") as f:
            return " ".join(f.read().split())

    def test_r4_core_names_cards_by_number_only(self):
        orchestrator = self.text("orchestrator.md")
        self.assertIn("pa-card-new", orchestrator)
        self.assertIn("Name it only by its number (`c93`), never its file id", orchestrator)
        self.assertIn('"card c7 answered: Approve"', orchestrator)
        writing = self.text("reference", "writing.md")
        self.assertIn("pa-card-new", writing)
        self.assertIn("decisions/c<n>.json", writing)
        self.assertIn("never show its file id", writing)


class NoFolder(unittest.TestCase):
    """A space with no folder here (pa_phone.space_folder gives None): each card is named by its id, never a crash."""

    def test_r1_no_directory_names_by_id(self):
        self.assertEqual(pa.card_name(None, "d-1"), "d-1")
        self.assertEqual(pa.card_names(None, ["d-1", "c3", None]), ["d-1", "c3", None])


class OwnFile(CardsBase):
    """A c<n> word names the card cards.json numbers n; the file c<n>.json only when cards.json gives it no number."""

    def test_r3_a_c_file_numbered_otherwise_is_not_named_by_its_file_name(self):
        self.hand("d-1", 1)
        self.hand("c5", 2)
        w.write(self.cards_path, json.dumps({"version": 1, "last": 7, "numbers": {"d-1": 1, "c5": 7}, "order": []}))
        self.assertEqual(pa.card_by_word(self.dir, "c7"), "c5")
        with self.assertRaises(pa.Problem):
            pa.card_by_word(self.dir, "c5")
        self.assertEqual(pa.card_ids(self.dir, "c5"), [])
        before = raw(self.dec("c5"))
        code, _o, _e = self.run_pa("pa-decide", "c5", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 2)
        self.assertEqual(raw(self.dec("c5")), before)

    def test_r6_a_lost_cards_json_gives_each_c_file_its_own_number(self):
        self.hand("d-001", 1)  # the oldest card: seeded first
        self.hand("c2", 2)
        self.hand("c4", 3)
        os.makedirs(os.path.join(self.dir, "decisions-archive"), exist_ok=True)
        dump({"id": "c6", "status": "answered", "question": "Q", "options": []},
             os.path.join(self.dir, "decisions-archive", "c6.json"))
        self.assertFalse(os.path.lexists(self.cards_path))
        self.assertEqual(pa.card_name(self.dir, "d-001"), "c7")
        numbers = self.doc()["numbers"]
        self.assertEqual((numbers["c2"], numbers["c4"], numbers["d-001"]), (2, 4, 7))
        self.assertEqual(pa.card_by_word(self.dir, "c2"), "c2")
        self.assertEqual(pa.card_by_word(self.dir, "c4"), "c4")
        self.assertEqual(pa.card_by_word(self.dir, "c6"), "c6")

    def test_r6_a_c_file_numbered_later_takes_its_own_number(self):
        self.hand("d-1", 1)
        pa.card_name(self.dir, "d-1")
        self.hand("c9", 2)
        self.assertEqual(pa.card_name(self.dir, "c9"), "c9")
        self.assertEqual(self.doc()["numbers"]["c9"], 9)


class Doctor(CardsBase):
    def test_r3_doctor_on_an_unknown_number_says_no_card(self):
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1", "--card", "c9")
        self.assertEqual((code, out), (1, "no card c9\n"), err)
        self.assertNotIn("nothing was written", out + err)


class WorktreeCards(CardsBase):
    """A one-worktree Delete/Keep card is told by its kind: a card the Project Agent wrote with task and worktree
    fields is not one."""

    def test_r6_a_hand_written_card_with_a_worktree_field_is_not_a_worktree_card(self):
        self.hand("c3", 1, task="t-1", worktree="/some/tree")
        self.assertEqual(w.pa_hooks.task_cards(self.dir, "t-1"), {})

    def test_r6_a_worktree_card_has_its_kind(self):
        self.hand("c4", 2, task="t-1", worktree="/some/tree", kind="worktree")
        self.hand("d-wt-t-1", 3, task="t-1", worktree="/old/tree")  # an old name: found by its name and fields
        self.assertEqual(sorted(w.pa_hooks.task_cards(self.dir, "t-1")), ["c4", "d-wt-t-1"])


class HelpText(unittest.TestCase):
    def test_r3_help_names_cards_by_number(self):
        for name in ("pa_hooks.py", "pa_push.py"):
            with open(os.path.join(REPO, "runtime", "tools", name), encoding="utf-8") as f:
                text = f.read()
            with self.subTest(name):
                self.assertEqual(re.findall(r"<d-wt-batch-n>|d-queue-N", text), [])



if __name__ == "__main__":
    unittest.main()

"""Short card numbers (c1, c2, ...) and the Project Agent's card order: pa.py's cards.json (card_numbers, card_index,
card_word, card_order, put_card), pa-doctor, pa-decide and pa-card-order, and pa_phone's open cards.

Run from tests/: python3 -m unittest -v test_pa_card_numbers
Uses test_pa_worker's temp homes (its module setup runs here too): no real space is read or written.
"""
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import unittest

import test_pa_worker as w
from test_pa_archive import ArchiveBase
from test_pa_worker import dump, raw, pa, pa_hooks

setUpModule = w.setUpModule
tearDownModule = w.tearDownModule

_saved = {k: sys.modules.get(k) for k in ("pa", "pa_hooks", "pa_push")}
sys.modules["pa"], sys.modules["pa_hooks"] = pa, pa_hooks


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(w.TOOLS, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pa_push = _load("pa_push")
pa_phone = _load("pa_phone")
for _k, _v in _saved.items():
    if _v is None:
        sys.modules.pop(_k, None)
    else:
        sys.modules[_k] = _v

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
CASES = json.loads(raw(os.path.join(HERE, "samples", "card-order-cases.json")))


def created(n):
    return "2026-12-19T10:00:{:02d}Z".format(n)


class CardsBase(ArchiveBase):
    reads_names = False  # these tests check the names themselves

    def setUp(self):
        super().setUp()
        self.cwd = os.getcwd()
        os.chdir(w.TMP)  # no task record above the test's folder
        os.makedirs(os.path.join(self.dir, "decisions"), exist_ok=True)

    def tearDown(self):
        os.chdir(self.cwd)
        super().tearDown()

    @property
    def cards_path(self):
        return os.path.join(self.dir, "cards.json")

    def doc(self):
        return json.loads(raw(self.cards_path))

    def hand(self, cid, n=0, status="open", **extra):
        """A card the Project Agent wrote with its file tool (no number)."""
        card = dict({"id": cid, "question": "Q {}?".format(cid), "options": [{"label": "A"}, {"label": "B"}],
                     "status": status, "created": created(n)}, **extra)
        dump(card, self.dec(cid))
        return card

    def number_of(self, cid):
        return pa.card_index(self.dir)["numbers"].get(cid)


# ---- R1: one number per card, per space, never reused -----------------------------------------------------------

class Numbers(CardsBase):
    def test_r1_first_assignment_seeds_decisions_oldest_first(self):
        self.hand("d-b", 5)
        self.hand("d-a", 1)
        self.hand("d-undated", 0, created=None)
        self.hand("d-bad", 0, created="yesterday")
        self.hand("d-closed", 3, status="answered")
        self.put("d-arch", where="decisions-archive")
        dump({"id": "d-trash"}, os.path.join(self.dir, "trash", "t-1", "decisions", "d-trash.json"))
        got = pa.card_numbers(self.dir, ["d-new"])
        self.assertEqual(got, {"d-new": 6})
        doc = self.doc()
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["numbers"], {"d-a": 1, "d-closed": 2, "d-b": 3, "d-bad": 4, "d-undated": 5, "d-new": 6})
        self.assertEqual(doc["last"], 6)

    def test_r1_existing_numbers_kept_and_next_above_highest(self):
        dump({"version": 1, "last": 3, "numbers": {"d-1": 1, "d-9": 9}, "order": []}, self.cards_path)
        self.hand("d-2", 1)
        self.assertEqual(pa.card_numbers(self.dir, ["d-1", "d-2"]), {"d-1": 1, "d-2": 10})
        self.assertEqual(self.doc()["last"], 10)
        self.assertEqual(pa.card_numbers(self.dir, ["d-2"]), {"d-2": 10}, "never renumbered")

    def test_r1_bad_entries_ignored_kept_and_never_given_again(self):
        bad = {"d-t": True, "d-f": 1.0, "d-s": "5", "d-0": 0, "d-n": -1, "d-big": 1000000000, "../x": 7, "-x": 8}
        dump({"version": 1, "last": 2, "numbers": dict(bad), "order": []}, self.cards_path)
        index = pa.card_index(self.dir)
        self.assertEqual(index["numbers"], {}, "readers drop every bad entry")
        got = pa.card_numbers(self.dir, ["d-new"])
        self.assertEqual(got, {"d-new": 9}, "above every int in range (7 and 8 are held, if by bad ids)")
        doc = self.doc()
        for k, v in bad.items():
            self.assertIn(k, doc["numbers"])
            self.assertEqual(json.dumps(doc["numbers"][k]), json.dumps(v), "kept as is: {}".format(k))

    def test_r1_ids_that_are_not_card_ids_get_no_number(self):
        got = pa.card_numbers(self.dir, ["../x", "-x", "", "d-ok"])
        self.assertEqual(got, {"d-ok": 1})
        self.assertEqual(set(self.doc()["numbers"]), {"d-ok"})

    def test_r1_broken_cards_json_refused_and_unchanged(self):
        hosts = os.path.join(self.tmp, "hosts")
        with open(hosts, "w") as f:
            f.write("127.0.0.1 localhost\n")
        good = os.path.join(self.tmp, "good.json")
        dump({"version": 1, "last": 1, "numbers": {"d-1": 1}}, good)
        for name, make in (
                ("link to a good file", lambda p: os.symlink(good, p)),
                ("link to hosts", lambda p: os.symlink(hosts, p)),
                ("a directory", lambda p: os.mkdir(p)),
                ("not JSON", lambda p: w.write(p, "{ not json")),
                ("a list", lambda p: w.write(p, "[]")),
                ("version 2", lambda p: dump({"version": 2, "numbers": {}}, p)),
                ("numbers a list", lambda p: dump({"version": 1, "numbers": []}, p)),
                ("2 MiB", lambda p: w.write(p, json.dumps({"version": 1, "numbers": {}, "pad": "x" * (2 << 20)})))):
            with self.subTest(name):
                if os.path.isdir(self.cards_path) and not os.path.islink(self.cards_path):
                    os.rmdir(self.cards_path)
                elif os.path.lexists(self.cards_path):
                    os.unlink(self.cards_path)
                make(self.cards_path)
                before = self.snapshot()
                with self.assertRaises(pa.Problem) as e:
                    pa.card_numbers(self.dir, ["d-new"])
                self.assertIn("cards.json", str(e.exception))
                self.assertEqual(pa.card_index(self.dir), {"numbers": {}, "order": []}, "readers: no numbers, no order")
                pa.put_card(self.dir, "d-new", {"id": "d-new", "status": "open", "question": "Q", "options": []})
                self.assertTrue(os.path.isfile(self.dec("d-new")), "put_card still writes the card")
                self.assertEqual(self.snapshot(), before, "never written, never re-seeded")
                os.unlink(self.dec("d-new"))
                code, out, _err = self.run_pa("pa-doctor", "--space", "sp1")
                self.assertEqual(code, 1)
                self.assertIn("PROBLEM cards.json", out)
        self.assertEqual(raw(hosts), b"127.0.0.1 localhost\n")

    def snapshot(self):
        p = self.cards_path
        if os.path.islink(p):
            return ("link", os.readlink(p))
        if os.path.isdir(p):
            return ("dir", sorted(os.listdir(p)))
        return ("file", raw(p))

    def test_r1_two_processes_at_once_get_two_numbers(self):
        script = textwrap.dedent("""
            import importlib.util, os, sys, time
            spec = importlib.util.spec_from_file_location("pa", sys.argv[1])
            pa = importlib.util.module_from_spec(spec); spec.loader.exec_module(pa)
            while time.time() < float(sys.argv[4]):
                time.sleep(0.001)
            for i in range(20):
                cid = "{}-{}".format(sys.argv[3], i)
                pa.put_card(sys.argv[2], cid, {"id": cid, "status": "open", "question": "Q", "options": []})
        """)
        start = str(__import__("time").time() + 1.0)
        env = dict(os.environ, HERDR_PA_HOME=pa.ROOT)
        procs = [subprocess.Popen([sys.executable, "-c", script, os.path.join(w.TOOLS, "pa.py"), self.dir, tag, start],
                                  env=env) for tag in ("d-a", "d-b")]
        for p in procs:
            self.assertEqual(p.wait(timeout=60), 0)
        numbers = self.doc()["numbers"]
        self.assertEqual(len(numbers), 40)
        self.assertEqual(sorted(numbers.values()), list(range(1, 41)), "every number once")
        self.assertEqual(self.doc()["last"], 40)


class NeverRenumbered(CardsBase):
    def test_r1_archive_trash_restore_rewrite_keep_the_number(self):
        self.ledger({"version": 1, "tasks": [{"id": "t-1", "state": "done", "title": "x"}]})
        pa.put_card(self.dir, "d-1", {"id": "d-1", "task": "t-1", "status": "answered", "answer": "A", "question": "Q",
                                      "options": [{"label": "A"}], "created": created(1), "answered": "2026-01-01T10:00:00Z"})
        pa.put_card(self.dir, "d-2", {"id": "d-2", "task": "t-1", "status": "open", "question": "Q", "options": [],
                                      "created": created(2)})
        self.assertEqual((self.number_of("d-1"), self.number_of("d-2")), (1, 2))
        code, _o, err = self.archive()
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.exists(self.arc("d-1")))
        self.assertEqual(self.number_of("d-1"), 1)
        card = json.loads(raw(self.arc("d-1")))
        pa.write_card(self.dir, self.arc("d-1"), card)  # a tool rewrites an archived card: it comes back
        self.assertTrue(os.path.exists(self.dec("d-1")))
        self.assertEqual(self.number_of("d-1"), 1)
        pa.put_card(self.dir, "d-2", dict(json.loads(raw(self.dec("d-2"))), question="Q again"))
        self.assertEqual(self.number_of("d-2"), 2)
        code, _o, err = self.run_pa("pa-task", "delete", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.exists(self.dec("d-2")))
        self.assertEqual(self.number_of("d-2"), 2, "trashed: kept")
        code, _o, err = self.run_pa("pa-task", "restore", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.exists(self.dec("d-2")))
        self.assertEqual(self.number_of("d-2"), 2, "restored: same number")
        code, _o, err = self.run_pa("pa-task", "delete", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, err)
        code, _o, err = self.run_pa("pa-task", "purge", "t-1", "--space", "sp1")
        self.assertEqual(code, 0, err)
        pa.put_card(self.dir, "d-3", {"id": "d-3", "status": "open", "question": "Q", "options": []})
        self.assertEqual(self.number_of("d-3"), 3, "after a purge: the next number, never a purged one")

    def test_r2_put_card_numbers_before_writing_and_card_text_has_no_number(self):
        seen = {}
        real = pa.write_json

        def spy(path, value):
            if path.endswith(os.sep + "d-1.json"):
                seen["numbered"] = "d-1" in (pa.card_index(self.dir)["numbers"])
            real(path, value)
        pa.write_json = spy
        try:
            pa.put_card(self.dir, "d-1", {"id": "d-1", "status": "open", "question": "Q", "options": []})
        finally:
            pa.write_json = real
        self.assertTrue(seen["numbered"], "the number is assigned before the card file is written")
        self.assertNotIn("number", json.loads(raw(self.dec("d-1"))))


# ---- R2: pa-doctor and the readers' safety net ------------------------------------------------------------------

class Doctor(CardsBase):
    def test_r2_doctor_card_prints_its_number(self):
        self.hand("d-1", 1)
        self.hand("d-347", 2)
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1", "--card", "d-347")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("c2: reads plainly"), out)
        self.assertNotIn("d-347", out)
        code, out, _ = self.run_pa("pa-doctor", "--space", "sp1", "--card", "c2")
        self.assertTrue(out.startswith("c2:"), "the same number again, by its number")

    def test_r2_doctor_card_hint_for_an_id_of_the_number_form(self):
        self.hand("d-x", 1)
        w.write(self.cards_path, json.dumps({"version": 1, "last": 12, "numbers": {"d-x": 12}, "order": []}))
        self.hand("c12", 2)  # its own number is held by d-x: it gets the next one
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1", "--card", "d-x")
        self.assertTrue(out.startswith("c12:"), out)
        self.assertNotIn("reads as a card number", out)
        self.assertEqual(pa.card_name(self.dir, "c12"), "c13")
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1", "--card", "c13")
        self.assertEqual(code, 0, err)
        self.assertIn("c13:", out)
        self.assertIn("reads as a card number (c12), but its number is c13", out)

    def test_r2_doctor_card_with_a_broken_cards_json_still_reads_the_card(self):
        self.hand("d-1", 1)
        w.write(self.cards_path, "nope")
        code, out, err = self.run_pa("pa-doctor", "--space", "sp1", "--card", "d-1")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("d-1: reads plainly"), out)
        self.assertIn("cards.json", out)
        self.assertEqual(raw(self.cards_path), b"nope")

    def test_r2_doctor_numbers_every_card_with_none(self):
        dump({"version": 1, "last": 4, "numbers": {"d-1": 4}}, self.cards_path)
        self.hand("d-1", 1)
        self.hand("d-3", 3)
        self.hand("d-2", 2)
        self.run_pa("pa-doctor", "--space", "sp1")
        self.assertEqual(self.doc()["numbers"], {"d-1": 4, "d-2": 5, "d-3": 6})

    def test_r2_open_cards_safety_net_numbers_and_never_raises(self):
        self.hand("d-1", 1)
        self.hand("d-2", 2)
        got = pa_phone.open_cards(self.dir)
        self.assertEqual([(e["id"], e.get("number")) for e in got], [("d-1", 1), ("d-2", 2)])
        self.hand("d-3", 3)
        w.write(self.cards_path, "{ broken")
        got = pa_phone.open_cards(self.dir)
        self.assertEqual([(e["id"], e.get("number")) for e in got], [("d-1", None), ("d-2", None), ("d-3", None)])
        self.assertEqual(raw(self.cards_path), b"{ broken")
        os.unlink(self.cards_path)
        real = pa.card_numbers

        def boom(*_a, **_k):
            raise OSError("lock failed")
        pa.card_numbers = boom
        try:
            got = pa_phone.open_cards(self.dir)
        finally:
            pa.card_numbers = real
        self.assertEqual([e["id"] for e in got], ["d-1", "d-2", "d-3"])

    def test_r2_open_cards_writes_nothing_when_every_card_has_a_number(self):
        self.hand("d-1", 1)
        pa_phone.open_cards(self.dir)
        before = os.stat(self.cards_path).st_mtime_ns, raw(self.cards_path)
        pa_phone.open_cards(self.dir)
        self.assertEqual((os.stat(self.cards_path).st_mtime_ns, raw(self.cards_path)), before)

    def test_r2_open_cards_with_no_open_card_does_not_seed(self):
        self.hand("d-1", 1, status="answered")
        self.assertEqual(pa_phone.open_cards(self.dir), [])
        self.assertFalse(os.path.lexists(self.cards_path))


# ---- R3: pa-phone shows c<n> --------------------------------------------------------------------------------------

class Phone(CardsBase):
    def test_r3_phone_list_and_body_start_with_the_number(self):
        self.hand("d-347", 1, task="t-255")
        entry = pa_phone.open_cards(self.dir)[0]
        app = pa_phone.App(None, now=lambda: pa.parse_stamp(created(1)) + 60)
        body = app.card_body(entry)
        self.assertTrue(body[0].startswith("c1 "), body[0])
        self.assertEqual(pa_phone.card_item(entry)[:3], "c1 ")
        entry = dict(entry, number=None)
        self.assertTrue(app.card_body(entry)[0].startswith("Card d-347"))
        self.assertTrue(pa_phone.card_item(entry).startswith("d-347 "))


# ---- R4: card words -----------------------------------------------------------------------------------------------

class Words(unittest.TestCase):
    def test_r4_number_forms(self):
        for word, n in (("c12", 12), ("C12", 12), ("12", 12), ("c1", 1), ("999999999", 999999999)):
            self.assertEqual(pa.card_word(word), n, word)
        for word in ("c0", "0", "c012", "012", "cc12", "c12c", "c12.0", "c1e3", "c\uff11\uff12", "\uff11\uff12",
                     "c9999999999", "-c12", "--12", "c-12", "c+12", "../d-1", "/tmp/d-1", "d-1.json",
                     "decisions/d-1", "d-347", "", " 12", "12 ", "12\n"):
            self.assertEqual(pa.card_word(word), word, repr(word))
            self.assertNotIsInstance(pa.card_word(word), int)


# ---- R5: pa-decide takes a number --------------------------------------------------------------------------------

class Decide(CardsBase):
    def test_r5_decide_by_number(self):
        self.hand("d-1", 1)
        self.hand("d-347", 2)
        pa_phone.open_cards(self.dir)
        code, out, err = self.run_pa("pa-decide", "c2", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(raw(self.dec("d-347")))["status"], "withdrawn")
        self.assertIn("c2 withdrawn", out)
        self.assertNotIn("d-347", out)
        code, out, err = self.run_pa("pa-decide", "1", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(raw(self.dec("d-1")))["status"], "withdrawn")

    def test_r5_unknown_number_refused_nothing_written(self):
        self.hand("d-1", 1)
        pa_phone.open_cards(self.dir)
        before = (raw(self.dec("d-1")), raw(self.cards_path), raw(os.path.join(self.dir, "journal.jsonl")))
        code, _out, err = self.run_pa("pa-decide", "c999", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 2)
        self.assertIn("c999", err)
        self.assertEqual((raw(self.dec("d-1")), raw(self.cards_path), raw(os.path.join(self.dir, "journal.jsonl"))), before)

    def test_r5_a_card_file_named_like_a_number_is_not_its_number(self):
        self.hand("d-1", 1)
        self.hand("c2", 2)
        dump({"version": 1, "last": 2, "numbers": {"d-1": 2, "c2": 1}}, self.cards_path)
        code, _o, err = self.run_pa("pa-decide", "c2", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(raw(self.dec("d-1")))["status"], "withdrawn")
        self.assertEqual(json.loads(raw(self.dec("c2")))["status"], "open")

    def test_r5_a_number_held_by_two_cards_refused(self):
        self.hand("d-1", 1)
        self.hand("d-2", 2)
        dump({"version": 1, "last": 5, "numbers": {"d-1": 5, "d-2": 5}}, self.cards_path)
        code, _o, err = self.run_pa("pa-decide", "c5", "--withdraw", "--why", "x", "--space", "sp1")
        self.assertEqual(code, 2)
        self.assertIn("d-1", err)
        self.assertIn("d-2", err)


# ---- R6: pa-card-order --------------------------------------------------------------------------------------------

class CardOrder(CardsBase):
    def setUp(self):
        super().setUp()
        self.hand("d-1", 1)
        self.hand("d-2", 2)
        self.hand("d-3", 3)
        self.hand("d-closed", 4, status="answered")
        pa_phone.open_cards(self.dir)  # d-1 c1, d-2 c2, d-3 c3

    def order(self, *words):
        return self.run_pa("pa-card-order", "--space", "sp1", *words)

    def test_r6_sets_the_order(self):
        code, out, err = self.order("c3", "d-1")
        self.assertEqual(code, 0, err)
        doc = self.doc()
        self.assertEqual(doc["order"], ["d-3", "d-1"])
        self.assertTrue(pa.STAMP.match(doc["orderAt"]), doc["orderAt"])
        self.assertEqual([e["id"] for e in pa_phone.open_cards(self.dir)], ["d-3", "d-1", "d-2"])
        code, out, err = self.order()
        self.assertEqual(code, 0, err)
        lines = out.strip().split("\n")
        self.assertEqual([l.split()[:3] for l in lines], [["c3", "d-3", "placed"], ["c1", "d-1", "placed"],
                                                          ["c2", "d-2", "not"]])
        self.assertIn("Q d-3?", lines[0])

    def test_r6_order_number_words_and_space_from_option(self):
        code, _o, err = self.order("2", "C1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.doc()["order"], ["d-2", "d-1"])

    def test_r6_refusals_leave_cards_json_unchanged(self):
        os.symlink(self.dec("d-1"), self.dec("d-link"))
        outside = os.path.join(self.tmp, "d-out.json")
        dump({"id": "d-out", "status": "open", "question": "Q", "options": []}, outside)
        for words in (["c9"], ["d-closed"], ["d-missing"], ["d-link"], ["/abs/path"], [outside], ["../d-1"],
                      ["-x"], ["--"], [""], ["c1", "d-1"], ["d-2", "d-2"], ["d-1", "--", "d-2"], ["d-1.json"],
                      ["decisions/d-1"], ["--space=sp1"], ["c0"]):
            with self.subTest(words):
                before = raw(self.cards_path)
                code, _o, err = self.order(*words)
                self.assertEqual(code, 2, (words, err))
                self.assertEqual(raw(self.cards_path), before)
                self.assertTrue(err.strip(), words)

    def test_r6_refused_with_no_cards_json_stays_absent(self):
        os.unlink(self.cards_path)
        code, _o, _e = self.order("c1")
        self.assertEqual(code, 2)
        self.assertFalse(os.path.lexists(self.cards_path))
        code, _o, _e = self.order("d-closed")
        self.assertEqual(code, 2)
        self.assertFalse(os.path.lexists(self.cards_path))

    def test_r6_broken_cards_json_refused(self):
        w.write(self.cards_path, "[]")
        code, _o, err = self.order("d-1")
        self.assertEqual(code, 2)
        self.assertIn("cards.json", err)
        self.assertEqual(raw(self.cards_path), b"[]")

    def test_r6_a_worker_never_sets_the_order(self):
        before = raw(self.cards_path)
        tree = os.path.join(self.tmp, "tree")
        dump({"task": "t-1"}, os.path.join(tree, ".claude", "pa-task.json"))
        os.makedirs(os.path.join(tree, "src"))
        os.chdir(os.path.join(tree, "src"))
        code, _o, err = self.order("d-1")
        self.assertEqual(code, 2)
        self.assertIn("worker", err)
        os.chdir(w.TMP)
        self.ledger({"version": 1, "tasks": [{"id": "t-1", "state": "in-progress", "workers": [{"address": "w7"}]}]})
        os.environ["HC_TERMINAL_ID"] = "w7"
        try:
            code, _o, err = self.order("d-1")
        finally:
            os.environ.pop("HC_TERMINAL_ID", None)
        self.assertEqual(code, 2)
        self.assertIn("worker", err)
        self.assertEqual(raw(self.cards_path), before)

    def test_r6_launcher_lists_the_command(self):
        launch = _load("pa_launch")
        self.assertEqual(launch.COMMANDS.get("pa-card-order"), "pa")


# ---- R7: one order for open cards (the shared fixture) -----------------------------------------------------------

class Order(unittest.TestCase):
    def test_r7_shared_cases(self):
        for case in CASES["cases"]:
            with self.subTest(case["name"]):
                index = pa.card_index_of(case["doc"])
                self.assertEqual(index["numbers"], case["numbers"])
                entries = [{"id": c["id"], "card": {k: v for k, v in c.items() if k != "id"}} for c in case["cards"]]
                self.assertEqual([e["id"] for e in pa.card_order(entries, index)], case["order"])


# ---- R8: the Project Agent's text ---------------------------------------------------------------------------------

class CoreText(unittest.TestCase):
    def test_r8_docs_name_the_tool_and_the_number(self):
        for rel in ("runtime/core/orchestrator.md", "runtime/core/reference/writing.md"):
            text = raw(os.path.join(REPO, rel)).decode("utf-8")
            with self.subTest(rel):
                self.assertIn("pa-card-order", text)
                self.assertIn("pa-doctor --card", text)
                self.assertRegex(text, r"\bc93\b")
                self.assertIn("workers never run", text.lower().replace("\n", " "))


if __name__ == "__main__":
    unittest.main()

"""No card stops a standing permission (spec R1, R2, R5; hostile cases H1, H8-H14): whatever a card in decisions/ or
decisions-archive/ carries (an Other answer, a note, words carried on a withdrawn or asked-again card), of any kind,
readable or not, pa_push.standing_stops reads only the hold and the stop lines, for both permissions and any area.

Run: python3 -m unittest -v tests/test_pa_standing_scope.py
pa_push.standing_stops on a scratch state folder only (decisions/, decisions-archive/, journal.jsonl, queue.json);
the callers are tested in tests/test_pa_standing_limits.py (merge, push) and tests/test_pa_worktree_batch.py
(worktree removal). HERDR_PA_HOME is a temp folder while the tools load.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "runtime", "tools")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="t197-scope-"))
_HOMES = {"HERDR_PA_HOME": os.path.join(TMP, "pa"), "CLAUDE_CONFIG_DIR": os.path.join(TMP, "claude"),
          "HERDR_APP_HOME": os.path.join(TMP, "app")}
_saved_env = {k: os.environ.get(k) for k in _HOMES}
_saved_mods = {k: sys.modules.get(k) for k in ("pa", "pa_hooks", "pa_push")}
os.environ.update(_HOMES)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(TOOLS, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pa = _load("pa")
pa_hooks = _load("pa_hooks")
pa_push = _load("pa_push")
for _k, _v in _saved_mods.items():
    if _v is None:
        sys.modules.pop(_k, None)
    else:
        sys.modules[_k] = _v
for _k, _v in _saved_env.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


WT = "r-standing-worktree-delete"
MP = "r-standing-approval-to-merge-and-push-in-t"
SINCE = "2026-11-21T00:00:00Z"
QUEUED = "2026-11-21T00:10:00Z"
ANS = "2026-11-21T01:02:03Z"
AFTER = "2026-11-21T02:00:00Z"
BEFORE_SINCE = "2026-11-20T23:00:00Z"
BOTH = ((WT, "worktree"), (MP, "merge-push"))  # the old rule ids name the case's area only: no rule is read


def since():
    """The entry's since (epoch) the cases check against."""
    return pa.parse_time(SINCE)


def dump(value, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value if isinstance(value, str) else json.dumps(value))


class Scope(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="space-", dir=TMP)
        os.makedirs(os.path.join(self.dir, "decisions"))
        os.makedirs(os.path.join(self.dir, pa.ARCHIVE))

    def reset(self):
        for sub in ("decisions", pa.ARCHIVE):
            shutil.rmtree(os.path.join(self.dir, sub))
            os.makedirs(os.path.join(self.dir, sub))
        for name in ("queue.json", "journal.jsonl"):
            p = os.path.join(self.dir, name)
            if os.path.lexists(p):
                os.unlink(p)

    def card(self, cid="d-1", how="other", archive=False, **fields):
        """A card answered Other (how=other) or with a panel note (how=note) at ANS, plus fields (None drops a key)."""
        c = {"id": cid, "status": "answered", "answered": ANS, "question": "Q?", "options": []}
        if how == "other":
            c.update(answer="Other", other=True, note="wait")
        else:
            c.update(answer="Yes", note="but slowly", answeredBy="person, in the panel")
        c.update(fields)
        c = {k: v for k, v in c.items() if v is not None}
        dump(c, os.path.join(self.dir, pa.ARCHIVE if archive else "decisions", cid + ".json"))
        return c

    def queue(self, entries=(), merged=(), raw=None):
        path = os.path.join(self.dir, "queue.json")
        if raw is not None:
            dump(raw, path)
            return path
        dump({"version": 1, "repos": {"/r": {"common": "/r/.git", "entries": list(entries), "merged": list(merged)}}}, path)
        return path

    def stop(self, rid, area):
        return pa_push.standing_stops(self.dir, since(), area)

    def assertCounts(self, rid, area, msg=None):
        self.assertIsNotNone(self.stop(rid, area), msg or (rid, area))

    def assertNot(self, rid, area, msg=None):
        self.assertIsNone(self.stop(rid, area), msg or (rid, area))

    def both(self, counts, msg=None):
        for rid, area in BOTH:
            (self.assertCounts if counts else self.assertNot)(rid, area, msg)



AREAS = ("merge-push", "worktree")
ODD_AREAS = ("Worktree", None, "merge_push", "", "worktree ", "all", "x")
HOWS = ("other", "note", "slack", "conversation")


def shapes():
    """(label, fields) of every card shape the tools have read: each area, kind spellings, unreadable kinds, rule
    cards, plain cards, cards withdrawn or asked again with earlier words."""
    out = [("push", {"kind": "push", "push": {"task": "t-1"}}), ("queue", {"kind": "queue", "queue": {}}),
           ("worktrees", {"kind": "worktrees", "items": []}), ("unrecorded", {"kind": "unrecorded-worktrees", "items": []}),
           ("leftovers", {"kind": "leftovers", "items": []}), ("single worktree", {"worktree": "/w/t-1/proj", "task": "t-1"}),
           ("push no kind", {"push": {"task": "t-1"}}), ("queue no kind", {"queue": {}}), ("items no kind", {"items": []}),
           ("plain", {"task": "t-29"}), ("plain no task", {}), ("rule card", {"rule": "r-pa-installs-2"}),
           ("rule card of a task", {"rule": "r-sweep-place", "task": "t-29"})]
    plain = list(out)
    for kind in ("Push", "PUSH", " push", "push\n", "queue ", "worktree", "unrecorded", None, ["push"], 1, 5, {}, ""):
        out.append(("kind {!r}".format(kind), {"kind": kind}))
    for push in ("x", [], True):
        out.append(("push {!r}".format(push), {"push": push}))
    for tree in ("", "  ", [], 123):
        out.append(("worktree {!r}".format(tree), {"worktree": tree}))
    for rule in ("R-X", " r-x", "r-x/../r-y", "", "--standing", "x", ["r-x"], "r-x\n", "r-\uff58", 1, None):
        out.append(("rule {!r}".format(rule), {"rule": rule}))
    for task in ("t-29\n", "", " t-29", "T-29", "t-29/../t-30", "/abs/t-29", "-t", ["t-29"], 29):
        out.append(("task {!r}".format(task), {"task": task}))
    for label, fields in plain:
        out.append((label + ", withdrawn after Other", dict(fields, status="withdrawn", answer=None, other=None, note=None,
                                                            previousAnswer="Other", previousAnswered=ANS)))
        out.append((label + ", asked again with a note", dict(fields, status="open", answer=None, other=None, note=None,
                                                              answered=None, previousNote="keep it",
                                                              previousAnswered=ANS)))
    return out


def words(how):
    """An answer in the person's own words: Other, Other in conversation, or a note written in the panel or Slack."""
    if how == "other":
        return {"answer": "Other", "other": True, "note": "wait"}
    if how == "conversation":
        return {"answer": "Other", "other": True, "note": "wait", "answeredBy": "person, in conversation"}
    by = "person, in the panel" if how == "note" else "person, in Slack"
    return {"answer": "Yes", "note": "but slowly", "answeredBy": by}


class NoCardStops(Scope):
    def none_for_every_area(self, msg):
        for area in AREAS + ODD_AREAS:
            self.assertIsNone(pa_push.standing_stops(self.dir, since(), area), (msg, area))

    def write_card(self, fields, how, archive, cid="d-1"):
        for sub in ("decisions", pa.ARCHIVE):
            shutil.rmtree(os.path.join(self.dir, sub))
            os.makedirs(os.path.join(self.dir, sub))
        c = {"id": cid, "status": "answered", "answered": ANS, "question": "Q?", "options": []}
        c.update(words(how))
        c.update(fields)
        keep = {k for k in ("kind", "rule") if k in fields}  # present, even when null
        c = {k: v for k, v in c.items() if v is not None or k in keep}
        dump(c, os.path.join(self.dir, pa.ARCHIVE if archive else "decisions", cid + ".json"))

    def test_r1_no_card_of_any_shape_stops_either_permission(self):
        self.queue(entries=[{"task": "t-29", "added": QUEUED}, {"task": "t-1", "added": QUEUED}],
                   merged=[{"task": "t-29", "at": QUEUED}])
        for label, fields in shapes():
            for how in HOWS:
                for archive in (False, True):
                    with self.subTest(card=label, how=how, archive=archive):
                        self.write_card(fields, how, archive)
                        self.none_for_every_area(label)

    def test_h1_the_reported_case_a_plain_card_of_a_merged_task(self):
        self.queue(merged=[{"task": "t-253", "at": "2026-11-21T00:30:00Z"}])
        for how in HOWS:
            with self.subTest(how=how):
                self.write_card({"task": "t-253", "answered": "2026-11-21T00:40:00Z"}, how, False, cid="d-349")
                self.none_for_every_area(how)

    def test_h10_answer_times_are_not_read(self):
        for at in (None, "", "soon", "2026-11-21T01:02:03+00:00", "2099-01-01T00:00:00Z", SINCE, BEFORE_SINCE):
            with self.subTest(answered=at):
                self.reset()
                self.queue(entries=[{"task": "t-29", "added": QUEUED}])
                for cid, fields in (("d-1", {"kind": "queue"}), ("d-2", {"kind": "worktrees"}), ("d-3", {"task": "t-29"}),
                                    ("d-4", {"kind": "Push"})):
                    self.card(cid=cid, answered=at, **fields)
                self.none_for_every_area(at)

    def test_h12_files_that_are_not_cards(self):
        os.makedirs(os.path.join(self.dir, "decisions", "d-1.json"))
        dump("[1, 2]", os.path.join(self.dir, "decisions", "d-2.json"))
        dump("not json", os.path.join(self.dir, "decisions", "d-3.json"))
        other = os.path.join(TMP, "other-space-card.json")
        dump({"id": "d-9", "kind": "queue", "status": "answered", "answer": "Other", "other": True, "answered": ANS}, other)
        os.symlink(other, os.path.join(self.dir, "decisions", "d-9.json"))
        os.symlink(os.path.join(TMP, "no-such-card.json"), os.path.join(self.dir, "decisions", "d-10.json"))
        self.none_for_every_area("not cards")

    def test_an_unreadable_queue_is_not_read(self):
        for raw in ("{not json", "[]", json.dumps({"repos": "x"})):
            with self.subTest(raw=raw):
                self.reset()
                self.queue(raw=raw)
                self.card(task="t-77")
                self.none_for_every_area(raw)

    def test_r5_the_card_stop_code_is_gone(self):
        for name in ("previous_words", "counts", "card_area", "pipeline", "KIND_AREAS", "RULE_CARD_ID"):
            self.assertFalse(hasattr(pa_push, name), name)
        self.assertEqual(pa_push.AREAS, AREAS)


# ---- R2: the hold and the stop lines, unchanged ---------------------------------------------------------------

class Argument(Scope):
    def test_h21_a_missing_area_is_a_type_error(self):
        with self.assertRaises(TypeError):
            pa_push.standing_stops(self.dir, since())

    def journal(self, *lines):
        dump("".join((l if isinstance(l, str) else json.dumps(l)) + "\n" for l in lines),
             os.path.join(self.dir, "journal.jsonl"))

    def test_v5_hold_and_stop_line_unchanged_in_both_areas(self):
        self.journal({"by": "person", "hold": "on"})
        for area in AREAS + ODD_AREAS:
            stop = self.stop(None, area)
            self.assertIsNotNone(stop)
            self.assertTrue(stop[1])
            self.assertIn("a hold is on", stop[0])
        self.journal({"at": AFTER, "by": "agent", "trigger": "standing", "standing": "stopped", "permission": "worktree",
                      "why": "x"})
        stop = self.stop(WT, "worktree")
        self.assertFalse(stop[1])
        self.assertIn("stopped at " + AFTER, stop[0])
        self.assertNot(MP, "merge-push")  # the other permission's stop line
        self.card(kind="queue")
        self.assertNot(MP, "merge-push")  # a card adds no stop
        self.reset()
        self.journal({"at": AFTER, "by": "agent", "trigger": "standing", "standing": "stopped", "rule": WT, "why": "x"})
        self.both(True)  # a stop line of the old form (a rule, no permission) counts for both

    def test_h11_a_stop_line_with_no_permission_counts_for_any_area(self):
        self.journal({"at": AFTER, "by": "agent", "trigger": "standing", "standing": "stopped", "why": "x"})
        for area in AREAS + ODD_AREAS:
            self.assertIsNotNone(self.stop(None, area), area)

    def test_h13_a_torn_hold_or_a_broken_line_after_it_still_stops(self):
        for lines in (('{"by": "person", "hold": "o',), ({"by": "person", "hold": "off"}, "not json")):
            with self.subTest(lines=lines):
                self.journal(*lines)
                for area in AREAS:
                    stop = self.stop(None, area)
                    self.assertTrue(stop and stop[1], area)
                    self.assertIn("a hold is unknown", stop[0])

    def test_h14_a_stop_line_written_for_a_card_still_stands(self):
        self.journal({"at": AFTER, "by": "agent", "trigger": "standing", "standing": "stopped", "permission": "merge-push",
                      "why": "card d-349 (task t-253, merged at 2026-12-19T17:14:25Z) was answered Other at "
                             "2026-12-19T17:22:25Z"})
        stop = self.stop(MP, "merge-push")
        self.assertFalse(stop[1])
        self.assertIn("card d-349", stop[0])
        self.assertIn("Turn on in the panel", stop[0])
        self.assertNot(WT, "worktree")


if __name__ == "__main__":
    unittest.main()

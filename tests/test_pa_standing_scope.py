"""t-197: a standing permission's stop counts only the cards of its own area (spec R1-R7, V2-V5, hostile cases H1-H22;
the person's answers on d-304: Q1 A plain cards never count for the worktree rule, Q2 A plain cards count for the
merge-and-push rule only while their task is in the merge pipeline).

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


# ---- R2 / R3: a card's area from its own fields -------------------------------------------------------------------

class Areas(Scope):
    def test_the_three_areas_of_today(self):
        for fields, wt, mp in (({"kind": "push", "push": {"task": "t-1"}}, False, True),
                               ({"kind": "queue", "queue": {}}, False, True),
                               ({"kind": "worktrees", "items": []}, True, False),
                               ({"kind": "unrecorded-worktrees", "items": []}, True, False),
                               ({"worktree": "/w/t-1/proj", "task": "t-1"}, True, False),
                               ({"push": {"task": "t-1"}}, False, True)):
            with self.subTest(fields=fields):
                self.reset()
                self.card(**fields)
                (self.assertCounts if wt else self.assertNot)(WT, "worktree")
                (self.assertCounts if mp else self.assertNot)(MP, "merge-push")

    def test_h1_a_kind_in_another_spelling_counts_for_both(self):
        for kind in ("Push", "PUSH", " push", "push\n", "queue "):
            with self.subTest(kind=kind):
                self.reset()
                self.card(kind=kind)
                self.both(True, kind)
                self.assertIn("its kind could not be read", self.stop(WT, "worktree")[0])

    def test_h2_a_kind_that_is_not_a_word_counts_for_both(self):
        for kind in (None, ["push"], 1, {}, ""):
            with self.subTest(kind=kind):
                self.reset()
                c = self.card()
                c["kind"] = kind  # present, even when null
                dump(c, os.path.join(self.dir, "decisions", "d-1.json"))
                self.both(True, kind)

    def test_h3_a_near_kind_counts_for_both(self):
        for kind in ("worktree", "unrecorded"):
            with self.subTest(kind=kind):
                self.reset()
                self.card(kind=kind)
                self.both(True, kind)

    def test_h4_a_leftovers_card_counts_for_neither(self):
        self.card(kind="leftovers", items=[])
        self.both(False)

    def test_h5_a_push_that_is_not_a_record_counts_for_both(self):
        for push in ("x", [], True):
            with self.subTest(push=push):
                self.reset()
                self.card(push=push)
                self.both(True, push)

    def test_h6_a_worktree_that_is_not_a_path_counts_for_both(self):
        for tree in ("", "  ", [], 123):
            with self.subTest(tree=tree):
                self.reset()
                self.card(worktree=tree)
                self.both(True, tree)

    def test_queue_or_items_with_no_kind_counts_for_both(self):
        for fields in ({"queue": {}}, {"items": []}):
            with self.subTest(fields=fields):
                self.reset()
                self.card(**fields)
                self.both(True, fields)

    def test_h7_a_worktree_cards_letter_never_reads_as_a_rule(self):
        self.card(cid="d-wt-t-3", worktree="/w/t-3/proj", task="t-3", rule=MP)
        self.assertCounts(WT, "worktree")
        self.assertNot(MP, "merge-push")

    def test_h8_a_rule_proposal_card_counts_for_neither(self):
        for r in (MP, WT, "r-automated-review-before-publish", "r-pa-installs-2"):
            for how in ("other", "note"):
                with self.subTest(rule=r, how=how):
                    self.reset()
                    for null in (True, False):
                        self.reset()
                        c = self.card(how=how, rule=r,
                                      options=[{"label": "Approve", "detail": "on"}, {"label": "Decline", "detail": "off"}])
                        if null:
                            self.null_task(c)
                        self.both(False, (r, null))

    def test_h8_an_approve_decline_proposal_answered_in_conversation_counts_for_neither(self):
        c = self.card(rule="r-automated-review-before-publish", note="This should be part of the core rules.",
                      options=[{"label": "Approve", "detail": "a"}, {"label": "Decline", "detail": "b"}],
                      recommendation="Approve", answeredBy="person, in conversation", evidence=[])
        self.null_task(c)
        self.queue(entries=[{"task": "t-29", "added": QUEUED}])
        self.both(False)

    def null_task(self, c):
        """Write the card again with "task": null, as real cards with no task carry it (card() drops None keys)."""
        c["task"] = None
        dump(c, os.path.join(self.dir, "decisions", c["id"] + ".json"))

    def test_h9_a_rule_field_that_is_not_an_id_counts_for_both(self):
        for r in (" r-x", "r-x/../r-y", "../r-x", "", "-r", "--standing", "x", ["r-x"], "R-Standing-Worktree-Delete",
                  "r-", "r--x", "r-x-", "r-X", "r-x_y", "r-x.y", "r-\uff58", "r-x y", "r-" + "x" * 100 + "/", 1, None, {}):
            with self.subTest(rule=r):
                self.reset()
                c = self.card()
                c["rule"] = r  # present, even when null
                dump(c, os.path.join(self.dir, "decisions", "d-1.json"))
                self.both(True, r)
                self.assertIn("its kind could not be read: rule", self.stop(WT, "worktree")[0])

    def test_a_rule_card_of_a_task_is_read_by_its_task(self):
        self.card(cid="d-r1", rule="r-sweep-place", task="t-29")
        self.both(False, "not in the merge queue")
        self.queue(entries=[{"task": "t-29", "added": QUEUED}])
        self.assertCounts(MP, "merge-push")
        self.assertIn("task t-29, in the merge queue since", self.stop(MP, "merge-push")[0])
        self.assertNot(WT, "worktree")
        self.queue(entries=[{"task": "t-29", "added": AFTER}])
        self.both(False, "queued after the answer")

    def test_a_rule_card_with_a_task_that_is_not_an_id_counts_for_both(self):
        for task in ("t-29\n", "", " t-29", ["t-29"], 29):
            with self.subTest(task=task):
                self.reset()
                self.card(rule="r-x", task=task)
                self.both(True, task)

    def test_a_rule_card_with_another_cards_field_keeps_that_fields_area(self):
        for fields, wt, mp in (({"kind": "queue"}, False, True), ({"push": {"task": "t-1"}}, False, True),
                               ({"queue": {}}, True, True), ({"items": []}, True, True),
                               ({"worktree": "/w/t-1/proj", "task": "t-1"}, True, False), ({"kind": "Push"}, True, True),
                               ({"push": "x"}, True, True), ({"worktree": ""}, True, True)):
            with self.subTest(fields=fields):
                self.reset()
                self.card(rule="r-x", **fields)
                (self.assertCounts if wt else self.assertNot)(WT, "worktree")
                (self.assertCounts if mp else self.assertNot)(MP, "merge-push")

    def test_h9_a_rule_with_a_line_end_counts_for_both(self):  # t-197 round 2: Python's $ matches before a final \n
        for r in ("r-x\n", WT + "\n", MP + "\n", "R-Other\n", "r-x\r\n", "r-x\r", "r-x\n\n", "\nr-x", "\n",
                  "r-x\u2028", "r-x\x85", "r-x\x0b", "r-x\x0c", "r-x\t"):
            with self.subTest(rule=r):
                self.reset()
                self.card(rule=r)
                self.both(True, r)

    def test_h10_any_rules_card_counts_for_neither(self):
        self.card(rule="r-other")
        self.both(False)


# ---- R4: plain cards (Q1 A, Q2 A) -------------------------------------------------------------------------------

class Plain(Scope):
    def test_v3_the_reported_case_a_plain_card_with_no_queue_entry(self):
        self.card(cid="d-059", task="t-016")
        self.both(False)
        self.queue(entries=[{"task": "t-099", "added": QUEUED}])
        self.both(False)

    def test_v3_a_plain_card_with_no_task(self):
        self.card(cid="d-x")
        self.both(False)
        self.card(cid="d-y", how="note", task=None)
        self.both(False)

    def test_v4_a_queue_entry_added_before_the_answer_counts(self):
        self.queue(entries=[{"task": "t-29", "added": QUEUED}])
        self.card(cid="d-200", how="note", task="t-29")
        stop = self.stop(MP, "merge-push")
        self.assertIsNotNone(stop)
        self.assertIn("card d-200 (task t-29, in the merge queue since 2026-11-21T00:10:00Z) has a note written in the panel ("
                      + ANS + ")", stop[0])
        self.assertNot(WT, "worktree")  # Q1 A

    def test_v4_h16_an_entry_added_after_the_answer_does_not_count(self):
        self.queue(entries=[{"task": "t-29", "added": AFTER}])
        self.card(task="t-29")
        self.both(False)

    def test_v4_the_same_second_counts(self):
        self.queue(entries=[{"task": "t-29", "added": ANS}])
        self.card(task="t-29")
        self.assertCounts(MP, "merge-push")

    def test_v4_merged_before_the_answer_and_after_since_counts(self):
        self.queue(merged=[{"task": "t-29", "at": QUEUED}])
        self.card(task="t-29")
        stop = self.stop(MP, "merge-push")
        self.assertIsNotNone(stop)
        self.assertIn("merged at " + QUEUED, stop[0])
        self.assertNot(WT, "worktree")

    def test_v4_merged_after_the_answer_does_not_count(self):
        self.queue(merged=[{"task": "t-29", "at": AFTER}])
        self.card(task="t-29")
        self.both(False)

    def test_v4_merged_before_since_does_not_count(self):
        self.queue(merged=[{"task": "t-29", "at": BEFORE_SINCE}])
        self.card(task="t-29")
        self.both(False)

    def test_v4_an_entry_in_any_repository_and_a_list_of_repositories(self):
        self.queue(raw={"version": 1, "repos": {"/a": {"entries": []}, "/b": {"entries": [{"task": "t-29", "added": QUEUED}]}}})
        self.card(task="t-29")
        self.assertCounts(MP, "merge-push")
        self.queue(raw={"version": 1, "repos": [{"entries": [{"task": "t-29", "added": QUEUED}]}]})
        self.assertCounts(MP, "merge-push")

    def test_h11_task_spellings(self):
        self.queue(entries=[{"task": "t-29", "added": QUEUED}])
        self.card(task=" t-29")
        self.both(True, "' t-29' is not an id: unknown")
        self.reset()
        self.queue(entries=[{"task": "t-29", "added": QUEUED}])
        self.card(task="T-29")
        self.both(False, "'T-29' is an id, not equal")

    def test_h12_a_task_that_is_not_an_id_counts_for_both(self):
        for task in ("t-29/../t-30", "/abs/t-29", ["t-29"], 1):
            with self.subTest(task=task):
                self.reset()
                self.queue(entries=[{"task": "t-29", "added": QUEUED}])
                self.card(task=task)
                self.both(True, task)
        self.reset()
        self.card(task="-t")
        self.both(False, "'-t' is an id that matches no entry")

    def test_h12_a_task_with_a_line_end_counts_for_both(self):  # t-197 round 2: "t-29\n" passed pa.ID.match
        for task in ("t-29\n", "t-29\r\n", "t-29\r", "t-29\n\n", "\nt-29", "\n", "", "t-29\u2028", "t-29\x85",
                     "t-29\x0b", "t-29\t"):
            with self.subTest(task=task):
                self.reset()
                self.queue(entries=[{"task": "t-29", "added": QUEUED}])
                self.card(task=task)
                self.both(True, task)

    def test_h13_a_symlinked_queue_is_read_as_today(self):
        real = os.path.join(TMP, "elsewhere-queue.json")
        dump({"version": 1, "repos": {"/r": {"entries": [{"task": "t-29", "added": QUEUED}]}}}, real)
        os.symlink(real, os.path.join(self.dir, "queue.json"))
        self.card(task="t-29")
        self.assertCounts(MP, "merge-push")
        self.assertNot(WT, "worktree")

    def test_h14_an_unreadable_queue_counts_every_plain_card_for_merge_push(self):
        for raw in ("{not json", "[]", json.dumps({"repos": "x"}), json.dumps({"repos": {"/r": {"entries": ["t-29"]}}}),
                    json.dumps({"repos": {"/r": "x"}}), json.dumps({"repos": {"/r": {"entries": "x"}}}),
                    json.dumps({"repos": {"/r": {"merged": [1]}}})):
            with self.subTest(raw=raw):
                self.reset()
                self.queue(raw=raw)
                self.card(task="t-77")
                stop = self.stop(MP, "merge-push")
                self.assertIsNotNone(stop, raw)
                self.assertIn("could not be read", stop[0])
                self.assertNot(WT, "worktree")
        self.reset()
        os.symlink(os.path.join(TMP, "no-such-queue.json"), os.path.join(self.dir, "queue.json"))  # dangling: unreadable
        self.card(task="t-77")
        self.assertCounts(MP, "merge-push")

    def test_h15_an_unreadable_queue_time_counts(self):
        for added in (None, "yesterday", "2026-11-20T10:00:00+00:00"):
            with self.subTest(added=added):
                self.reset()
                e = {"task": "t-29"}
                if added is not None:
                    e["added"] = added
                self.queue(entries=[e])
                self.card(task="t-29")
                self.assertCounts(MP, "merge-push", added)
                self.assertNot(WT, "worktree")
        for at in (None, "soon"):
            with self.subTest(at=at):
                self.reset()
                m = {"task": "t-29"}
                if at is not None:
                    m["at"] = at
                self.queue(merged=[m])
                self.card(task="t-29")
                self.assertCounts(MP, "merge-push", at)

    def test_an_unreadable_answer_time_counts_with_an_entry(self):
        self.queue(entries=[{"task": "t-29", "added": QUEUED}])
        self.card(task="t-29", answered="soon")
        self.assertCounts(MP, "merge-push")


# ---- R5: asked-again cards, R3 for the answer's place -------------------------------------------------------------

class AskedAgain(Scope):
    def test_h17_other_in_conversation_on_a_queue_card(self):
        self.card(cid="d-queue-31", kind="queue", answeredBy="person, in conversation")
        stop = self.stop(MP, "merge-push")
        self.assertIsNotNone(stop)
        self.assertIn("card d-queue-31 (a merge and push card) was answered Other at " + ANS, stop[0])
        self.assertNot(WT, "worktree")

    def test_h18_an_orchestrators_note_on_a_push_card(self):
        self.card(kind="push", push={}, how="note", answeredBy="orchestrator: withdrawn")
        self.both(False)
        self.reset()
        self.card(kind="push", push={}, status="withdrawn", answer=None, note="Withdrawn", previousNote="hold it",
                  previousAnswered=ANS, answeredBy="orchestrator: withdrawn")
        self.assertCounts(MP, "merge-push")
        self.assertNot(WT, "worktree")
        self.reset()
        self.card(kind="push", push={}, status="withdrawn", answer=None, other=None, note=None, previousAnswer="Other",
                  previousAnswered=ANS)
        self.assertCounts(MP, "merge-push")

    def test_h19_a_queue_card_withdrawn_after_other(self):
        self.card(kind="queue", status="withdrawn", answer=None, other=None, note=None, previousAnswer="other",
                  previousAnswered=ANS)
        stop = self.stop(MP, "merge-push")
        self.assertIsNotNone(stop)
        self.assertNot(WT, "worktree")
        self.reset()
        self.card(kind="queue", status="open", answer=None, other=None, note=None, answered=None, previousAnswer=" OTHER ",
                  previousAnswered=ANS)
        self.assertCounts(MP, "merge-push")

    def test_a_worktree_card_asked_again_with_its_note(self):  # t-168 round 3, unchanged for its own area
        self.card(cid="d-wt-batch-1", kind="worktrees", items=[], status="open", answer=None, other=None, note=None,
                  answered=None, previousNote="keep t-003", previousAnswered=ANS)
        self.assertCounts(WT, "worktree")
        self.assertNot(MP, "merge-push")

    def test_asked_again_before_since_does_not_count(self):
        self.card(kind="queue", status="withdrawn", answer=None, other=None, note=None, previousAnswer="Other",
                  previousAnswered=BEFORE_SINCE, answered=AFTER)
        self.assertNot(MP, "merge-push")

    def test_a_withdrawn_card_with_another_previous_answer_does_not_count(self):
        self.card(kind="queue", status="withdrawn", answer=None, other=None, note=None, previousAnswer="Merge all",
                  previousAnswered=ANS)
        self.assertNot(MP, "merge-push")

    def test_a_plain_card_asked_again_follows_r4(self):
        self.card(task="t-29", status="withdrawn", answer=None, other=None, note=None, previousNote="wait",
                  previousAnswered=ANS)
        self.both(False)
        self.queue(entries=[{"task": "t-29", "added": QUEUED}])
        self.assertCounts(MP, "merge-push")
        self.assertNot(WT, "worktree")


# ---- R1, R6: the area argument; unchanged stops ---------------------------------------------------------------

class Argument(Scope):
    def test_h21_a_missing_area_is_a_type_error(self):
        with self.assertRaises(TypeError):
            pa_push.standing_stops(self.dir, since())

    def test_h21_any_other_area_counts_every_card(self):
        for area in ("Worktree", None, "merge_push", "", "worktree ", "all"):
            with self.subTest(area=area):
                self.reset()
                self.card(kind="leftovers")
                self.assertCounts(WT, area)
                self.reset()
                self.card(task="t-016")
                self.assertCounts(MP, area)

    def test_h22_one_rule_for_both_actions(self):
        self.card(cid="d-wt-t-3", worktree="/w/t-3/proj", task="t-3")
        self.assertIsNotNone(pa_push.standing_stops(self.dir, since(), "worktree"))
        self.assertIsNone(pa_push.standing_stops(self.dir, since(), "merge-push"))
        self.reset()
        self.card(cid="d-queue-1", kind="queue")
        self.assertIsNone(pa_push.standing_stops(self.dir, since(), "worktree"))
        self.assertIsNotNone(pa_push.standing_stops(self.dir, since(), "merge-push"))

    def test_h20_files_that_are_not_cards(self):
        os.makedirs(os.path.join(self.dir, "decisions", "d-1.json"))
        dump("[1, 2]", os.path.join(self.dir, "decisions", "d-2.json"))
        dump("not json", os.path.join(self.dir, "decisions", "d-3.json"))
        self.both(False)
        other = os.path.join(TMP, "other-space-card.json")
        dump({"id": "d-9", "kind": "queue", "status": "answered", "answer": "Other", "other": True, "answered": ANS}, other)
        os.symlink(other, os.path.join(self.dir, "decisions", "d-9.json"))
        self.assertCounts(MP, "merge-push")
        self.assertNot(WT, "worktree")

    def test_an_archived_card_counts_as_today(self):
        self.card(kind="queue", archive=True)
        self.assertCounts(MP, "merge-push")

    def test_before_since_does_not_count(self):
        self.card(kind="queue", answered=BEFORE_SINCE)
        self.assertNot(MP, "merge-push")

    def test_v5_hold_and_stop_line_unchanged_in_both_areas(self):
        dump(json.dumps({"by": "person", "hold": "on"}) + "\n", os.path.join(self.dir, "journal.jsonl"))
        for rid, area in BOTH + ((WT, "Worktree"),):
            stop = self.stop(rid, area)
            self.assertIsNotNone(stop)
            self.assertTrue(stop[1])
            self.assertIn("a hold is on", stop[0])
        dump(json.dumps({"at": AFTER, "by": "agent", "trigger": "standing", "standing": "stopped", "permission": "worktree",
                         "why": "x"}) + "\n", os.path.join(self.dir, "journal.jsonl"))
        stop = self.stop(WT, "worktree")
        self.assertFalse(stop[1])
        self.assertIn("stopped at " + AFTER, stop[0])
        self.assertNot(MP, "merge-push")  # the other permission's stop line
        self.card(kind="queue")
        stop = self.stop(MP, "merge-push")
        self.assertTrue(stop[1])
        self.reset()
        dump(json.dumps({"at": AFTER, "by": "agent", "trigger": "standing", "standing": "stopped", "rule": WT, "why": "x"})
             + "\n", os.path.join(self.dir, "journal.jsonl"))
        self.both(True)  # a stop line of the old form (a rule, no permission) counts for both


# ---- R7: the words of a stop ---------------------------------------------------------------------------------------

class Words(Scope):
    def test_r7_each_area_named(self):
        for fields, area, rid, words in (({"kind": "push", "push": {}}, "merge-push", MP, "(a merge and push card)"),
                                         ({"kind": "queue"}, "merge-push", MP, "(a merge and push card)"),
                                         ({"worktree": "/w"}, "worktree", WT, "(a worktree card)"),
                                         ({"kind": "worktrees"}, "worktree", WT, "(a worktree card)"),
                                         ({"rule": "R-Bad"}, "worktree", WT, "(its kind could not be read: rule 'R-Bad')"),
                                         ({"kind": "Push"}, "worktree", WT, "(its kind could not be read: 'Push')")):
            with self.subTest(fields=fields):
                self.reset()
                self.card(cid="d-x", **fields)
                stop = self.stop(rid, area)
                self.assertTrue(stop[0].startswith("card d-x " + words + " was answered Other at " + ANS), stop[0])

    def test_r7_ids_are_cleaned_and_cut(self):
        cid = "d-\x1b[31m" + "x" * 200
        self.card(cid=cid, kind="queue")
        why = self.stop(MP, "merge-push")[0]
        self.assertNotIn("\x1b", why)
        self.assertLessEqual(len(why.split(" (")[0]), len("card ") + 80)
        self.assertLessEqual(len(why), 300)

    def test_r7_an_unreadable_kind_is_shown_cut_and_clean(self):
        self.card(kind="Push\n" + "y" * 300)
        why = self.stop(WT, "worktree")[0]
        self.assertNotIn("\n", why)
        self.assertLessEqual(len(why), 300)

    def test_r7_a_long_task_is_cut(self):
        task = "t-" + "9" * 200
        self.queue(entries=[{"task": task, "added": QUEUED}])
        self.card(task=task)
        why = self.stop(MP, "merge-push")[0]
        self.assertLessEqual(len(why), 300)
        self.assertNotIn(task, why)


if __name__ == "__main__":
    unittest.main()

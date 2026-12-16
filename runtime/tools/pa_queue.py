#!/usr/bin/env python3
"""The merge queue of a space (t-052 J2). Python standard library only (3.7+).

  pa-queue plan <task> [--job J] --repo <main checkout> --files F...   record the plan's files; say where to start
  pa-queue add <task> [--job J] --repo R        join the queue at the end, already stacked on the last entry
  pa-queue show [--repo R] [--json]             the queue with every state read from git now (writes nothing)
  pa-queue out <task> [--job J] --repo R --why T  take an entry out (with its dependents); those behind it are invalidated
  pa-queue restack --repo R [--dry-run]         rebase the invalidated entries as a chain, in merge order
  pa-queue verify <task> [--job J] --repo R     decide whether the branch is clean against the content checked
                                                (clean, moved or union: a short review; changed; stale); for a
                                                branch not in the queue (rebased outside it, t-176), against the
                                                branch the gate compares on, and record its short review once valid
  pa-queue refresh --repo R [--no-merge]        record short reviews and answered queue cards, set passed or failed,
                                                restack after a failure, then merge what is approved and passed
  pa-queue card --repo R --limits T             one queue card for the ready entries at the front (at most 4)
  pa-queue merge --repo R [--standing RULE]     fast-forward local main, entry by entry, through R9's tests; with
                                                --standing (t-140 R11), the passed entries the person's standing rule
                                                covers, with no queue card (pa-push-main pushes them after)
  pa-queue brief <task> [--job J] --repo R      the carry-over handoff for one worker per entry (reads only)

queue.json, in the space's state folder, is written by this tool only, under <state>/.queue.lock; each state change
appends one journal line ("trigger": "queue"). Workers' shells are refused. Clean is decided here and nowhere else:
from git, never from a worker's report. The tool rebases only branches of queue entries, in their own clean worktrees
with no open worker, with the old tip journalled first; on a conflict it aborts. It never pushes, fetches or touches
a remote. The one command that moves main is `merge` (J3b): it squashes an approved, passed entry's branch into one
commit on main with the checked tree and the task's COMMIT.md message (the gate then runs again), then `git merge
--ff-only` of that tip in the main checkout (hooks off, no GIT_*), under the queue lock and the push lock, each of
R9's tests read from git and the files at that moment; after a merge it opens (or replaces) the push card through
pa-push-main's plan.

d-166 (t-052 J3c): a rebase conflict a rebase worker resolved by keeping both sides unchanged is `union` (the tool
proves it with git merge-file --union on the blobs) and needs a doc-only short review (only docstrings or comments?),
not a new check; an entry that leaves on a restack conflict keeps its approval as resumable, and add restores it once
that review passes.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import sys
import time
import uuid

sys.dont_write_bytecode = True  # keep tools/ free of caches
import pa  # noqa: E402
import pa_hooks  # noqa: E402
import pa_push  # noqa: E402

pa_push.use_queue(sys.modules[__name__])  # t-140: the push tool's queue card check and run use this module, as loaded

QUEUE_FILE = "queue.json"
LOCK_FILE = ".queue.lock"
LOCK_WAIT = 30  # seconds a write command waits for another one
NEAR = 30  # lines: main's changes this close to the change's own are named for the short reviewer
REBASE_TIMEOUT = 300
REVIEWS_FILE = "reviews.jsonl"
# Local or worktree settings that can run a program or resolve a conflict during a rebase (besides pa_push.RISKY).
REBASE_RISKY = re.compile(r"^(merge\..*|rerere\..*|rebase\..*|sequence\..*|commit\.gpgsign|core\.attributesfile|diff\..*)$", re.I)
IN_PROGRESS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
REBASE_OPTS = ["-c", "rerere.enabled=false", "-c", "rerere.autoUpdate=false", "-c", "commit.gpgSign=false",
               "-c", "core.editor=true", "-c", "sequence.editor=true"]
REBASE_ARGS = ["rebase", "--no-autostash", "--no-autosquash", "--no-update-refs", "--no-verify"]
START_LINE = re.compile(r"^Start: (\S+)[ \t]*$", re.M)
END_LINE = re.compile(r"^End: (\S+)[ \t]*$", re.M)
REVIEWER_LINE = re.compile(r"^Reviewer: (\S+)", re.M)
VERDICT_LINE = re.compile(r"^Verdict: (pass|must fix(?: \(\d+\))?)[ \t]*$", re.M)
INDEPENDENT_LINE = re.compile(r"^Independent: (yes|no)\b", re.M | re.I)
# t-170: one file that answers two independence questions (the carry review's and the stacked one) labels them
INDEPENDENT_ANY = re.compile(r"^Independent(?: \((moved|stacked|both)\))?: (yes|no)\b", re.M | re.I)
CARD_MAX = 4  # entries on one queue card (R10, Q7)
ALL = "Merge all in order"
NOT_NOW = "Not now"
MERGE_TIMEOUT = 120
IND_QUESTION = ("do the change and what moved under it since its passing suite behave independently: does either one change, "
                "call, define or shadow anything the other uses (names, imports, constants, files it reads, tests)? Write "
                "'Independent: yes' or 'Independent: no' with one line of reason")
STACKED_QUESTION = ("do the change and the entry it was stacked on (merged before it) behave independently: does either "
                    "one change, call, define or shadow anything the other uses (names, imports, constants, files it reads, "
                    "tests)? Write 'Independent: yes' or 'Independent: no' with one line of reason")
DOC_QUESTION = ("is every conflict region only docstrings or comments, both sides kept word for word? 'yes' or 'no' per "
                "region with one line of reason")
QUESTION = ("for each place where the base's change lies within about 30 lines of the change, or where one calls, defines "
            "or shadows something the other uses (names, imports, constants, a test class or method), does the change "
            "still do what it did when it was reviewed? 'yes' or 'no' per place with one line of reason")


class Refused(Exception):
    def __init__(self, message, lines=()):
        super().__init__(message)
        self.lines = list(lines)  # t-146 RL-146-1: what was done and saved before the refusal, printed with it


short = pa_push.short


def now():
    return pa.now()


def new_instance():
    """D-J3b-10 (AC9.2, R9 (1)): the id of one entry instance, set when it joins and never again. 'added' is
    second-resolution and a fast machine can leave and rejoin within one second, so a card binds this id, not the time."""
    return uuid.uuid4().hex


def instance_of(e):
    """The entry's instance id; an entry queued before ids existed gets one now (the caller saves the queue)."""
    if not (isinstance(e.get("instance"), str) and e["instance"]):
        e["instance"] = new_instance()
    return e["instance"]


# ---- the queue file, the lock, the journal ------------------------------------------------------

def queue_path(directory):
    return os.path.join(directory, QUEUE_FILE)


def load_queue(directory):
    path = queue_path(directory)
    if not os.path.exists(path):
        return {"version": 1, "repos": {}}
    data = pa.read_json_safe(path)
    if not isinstance(data, dict) or not isinstance(data.get("repos"), dict):
        raise Refused("{} is not a valid queue file; nothing was changed (the person decides what to do with it)".format(path))
    return data


@contextlib.contextmanager
def queue_lock(directory):
    """<state>/.queue.lock: one write command at a time in a space."""
    with open(os.path.join(directory, LOCK_FILE), "a") as f:
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    raise Refused("another pa-queue is running in this space; try again in a minute")
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def refuse_worker(directory):
    """Workers never run a write command: a task record above this folder, or this terminal is a ledger worker."""
    record = pa_hooks.find_task(os.getcwd())
    if record:
        raise Refused("workers do not run pa-queue (this folder is the worktree of task {}); say in your report what "
                      "is ready".format(record.get("task")))
    me = pa.local_id(os.environ.get("HC_TERMINAL_ID") or "")
    if me:
        for t in pa_hooks.read_ledger(directory).get("tasks", []):
            for w in t.get("workers") or []:
                if isinstance(w, dict) and w.get("address") == me:
                    raise Refused("workers do not run pa-queue ({} is a worker of {} in the ledger)".format(me, t.get("id")))


class Ctx:
    """One command's context: the space, the main checkout, a git session (empty hooks folder, no GIT_*), and the
    journal lines to write once queue.json is saved."""

    def __init__(self, directory, repo):
        self.directory = directory
        self.repo = os.path.realpath(repo) if repo else None
        self.s = pa_push.Session()
        self.run = pa_hooks.content_git(self.s.gate_git, self.s.cache)  # the command's one cache (t-094 R7)
        self.ledger = pa_hooks.read_ledger(directory)
        self.events = []
        self.notes = []
        agent = pa.read_json_safe(os.path.join(directory, "agent.json")) or {}
        try:
            self.profile = pa.load_profile(agent.get("profile")) if agent.get("profile") else None
        except (pa.Problem, OSError, ValueError):
            self.profile = None

    def close(self):
        self.s.close()

    # git, read only, through the content path's runner (no replace refs, no commit-graph, no grafts)
    def out(self, *args):
        code, out, _err = self.run(self.repo, *args)
        return out if not code else None

    def tip(self, branch):
        if not isinstance(branch, str) or not branch:
            return None
        out = self.out("rev-parse", "--verify", "-q", "refs/heads/" + branch + "^{commit}")
        return out if out and pa_push.HEX.match(out) else None

    def merge_base(self, a, b):
        return self.out("merge-base", a, b) if a and b else None

    def is_ancestor(self, a, b):
        return bool(a and b) and self.run(self.repo, "merge-base", "--is-ancestor", a, b)[0] == 0

    def tree(self, sha):
        return self.out("rev-parse", "--verify", "-q", sha + "^{tree}") if sha else None

    def task(self, tid):
        return next((t for t in self.ledger.get("tasks", []) if t.get("id") == tid), None)

    def event(self, event, entry=None, **kw):
        line = {"by": "agent" if pa_hooks.by_an_agent() else "person", "trigger": "queue", "event": event, "repo": self.repo}
        if entry is not None:
            line.update(task=entry.get("task"), job=entry.get("job"))
        line.update(kw)
        self.events.append(line)

    def journal_now(self, event, entry=None, **kw):
        self.event(event, entry, **kw)
        pa_hooks.append_journal(self.directory, self.events.pop())

    def flush(self):
        for line in self.events:
            pa_hooks.append_journal(self.directory, line)
        self.events = []


def repo_rec(ctx, data):
    """The queue of the main checkout ctx.repo, made when missing (not saved until the command saves)."""
    code, top, _ = ctx.run(ctx.repo, "rev-parse", "--show-toplevel")
    if code or os.path.realpath(top) != ctx.repo:
        raise Refused("{} is not the top folder of a git repository".format(ctx.repo))
    code, common, _ = ctx.run(ctx.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    common = os.path.realpath(common) if not code and common else None
    if common != os.path.realpath(os.path.join(ctx.repo, ".git")):
        raise Refused("{} is not a main checkout (it is a linked worktree); pass the repository's main checkout".format(ctx.repo))
    rec = data["repos"].get(ctx.repo)
    if not isinstance(rec, dict):
        main = pa_hooks.content_main(ctx.run, ctx.repo, ctx.profile)
        if not main:
            raise Refused("{} has no main branch (main, master, trunk or the profile's)".format(ctx.repo))
        rec = {"common": common, "main": main, "mainAt": None, "planned": [], "entries": [], "left": [], "merged": []}
        data["repos"][ctx.repo] = rec
    for k in ("planned", "entries", "left", "merged"):
        if not isinstance(rec.get(k), list):
            rec[k] = []
    if rec.get("common") != common:
        raise Refused("queue.json names another repository for {}".format(ctx.repo))
    return rec


def save(ctx, data, rec):
    rec["mainAt"] = ctx.tip(rec["main"]) or rec.get("mainAt")
    pa.write_json(queue_path(ctx.directory), data)
    ctx.flush()


def same(e, task, job):
    return e.get("task") == task and (e.get("job") or None) == (job or None)


# ---- tasks and worktrees -------------------------------------------------------------------------

def task_tree(task, job):
    trees = pa.task_worktrees(task)
    t = next((t for t in trees if t["job"] == job), None) if job else next((t for t in trees if t["main"]), None)
    return t["path"] if t else None


def pin_in(ctx, rec, tree):
    for pin in pa_hooks.gate_commits(tree, ctx.s.gate_git):
        if pin.get("common") == rec["common"]:
            return pin
    return None


def open_workers(task):
    return [w.get("address") for w in task.get("workers") or []
            if isinstance(w, dict) and not w.get("finished") and not w.get("closed")]


def git_dir(ctx, tree):
    code, out, _ = ctx.s.gate_git(tree, "rev-parse", "--absolute-git-dir")
    return out if not code and out else None


def in_progress(ctx, tree):
    folder = git_dir(ctx, tree)
    if not folder:
        return "its git folder cannot be read"
    found = [n for n in IN_PROGRESS if os.path.exists(os.path.join(folder, n))]
    return ", ".join(found) if found else None


def checked_out(ctx, branch):
    """Worktrees of the repository with branch checked out, from git worktree list."""
    code, out, _ = ctx.s.gate_git(ctx.repo, "worktree", "list", "--porcelain", "-z")
    if code:
        return None
    found, path = [], None
    for field in out.split("\0"):
        if field.startswith("worktree "):
            path = os.path.realpath(field[len("worktree "):])
        elif field == "branch refs/heads/" + branch and path:
            found.append(path)
    return found


def may_rebase(ctx, entry, task):
    """Why the tool may not rebase this entry's branch now (R18), or None."""
    tree = entry.get("worktree")
    if not task:
        return "it is not in the ledger"
    if not tree or not os.path.isdir(tree):
        return "its worktree {} is missing".format(tree)
    where = checked_out(ctx, entry["branch"])
    if where is None:
        return "git worktree list failed"
    if where != [tree] or tree == ctx.repo:
        return "its branch {} is checked out in {}, not only in its own worktree {}".format(entry["branch"], ", ".join(where) or "no worktree", tree)
    if tree not in [t["path"] for t in pa.task_worktrees(task)]:
        return "the ledger does not record {} as its worktree".format(tree)
    code, head, _ = ctx.s.gate_git(tree, "symbolic-ref", "--short", "-q", "HEAD")
    if code or head != entry["branch"]:
        return "its worktree is not on {}".format(entry["branch"])
    busy = open_workers(task)
    if busy:
        return "an open worker ({}) is on the task; restack after it is closed".format(", ".join(str(b) for b in busy))
    changed = pa_push.tracked_changes(ctx.s, tree)
    if changed is None:
        return "its worktree's status cannot be read"
    if changed:
        return "its worktree has uncommitted tracked changes ({})".format(pa_hooks.clean(changed[0])[:80])
    doing = in_progress(ctx, tree)
    if doing:
        return "an operation is in progress in its worktree ({})".format(doing)
    why = pa_push.task_settings_refusal(ctx.s, tree)
    if why:
        return why
    code, wt_config, _ = ctx.s.git(tree, ["config", "--local", "--bool", "--get", "extensions.worktreeConfig"])
    for scope in ("local", "worktree") if wt_config.strip() == "true" else ("local",):
        code, out, err = ctx.s.git(tree, ["config", "--" + scope, "--list", "--name-only"])
        if code:
            return "its {} git settings cannot be read ({})".format(scope, err.strip()[-200:])
        for key in out.split():
            if REBASE_RISKY.match(key):
                return ("its git setting {} ({}) can run a program or resolve a conflict during a rebase; remove it "
                        "and restack again").format(key, scope)
    tip = ctx.tip(entry["branch"])
    if not ctx.is_ancestor(entry.get("base"), tip):
        return "its recorded base {} is not below its branch (moved by hand?)".format(short(entry.get("base")))
    return None


# ---- what the checks saw, and the decision ---------------------------------------------------------

def stored_base(ctx, task_id, common, sha):
    """The stored record of the checked sha the gate compares on (pa_hooks.first_checked): the gate and add agree."""
    return pa_hooks.first_checked([r for r in pa_hooks.stored_records(ctx.directory, task_id)
                                   if r.get("common") == common and r.get("commit") == sha and not r.get("error")
                                   and isinstance(r.get("base"), str) and r["base"] and r["base"] != sha])


def entry_files(ctx, tid, job):
    """(verify, review, gate) file names the gate reads for task tid's job (t-192 R2: a job's own VERIFY-<job>.md,
    REVIEW-<job>.md, GATE-<job>.json; the main job's VERIFY.md, REVIEW.md, GATE.json), or None when job is not a
    usable recorded job of the task (then nothing is read: fails closed)."""
    task = ctx.task(tid)
    if job is None or job == "main":
        return pa_hooks.check_files(None)
    try:
        return pa_hooks.check_files(pa_hooks.files_job(task, job)) if task else None
    except pa.Problem:
        return None


def checked_at_add(ctx, rec, task, branch, job=None):
    """The record of VERIFY.md's last Checked: commit, against its first stored base (or its merge base with onto); onto
    as the gate takes it for that commit (pa_hooks.content_onto, else main): the gate and add agree (MF-J2-1).
    job (t-192 R2): the job's own check files (entry_files)."""
    evidence = os.path.join(ctx.directory, "evidence", task["id"])
    cfiles = entry_files(ctx, task["id"], job)
    if not cfiles:
        raise Refused("{!r} is not a recorded job of {}".format(pa_hooks.clean(job), task["id"]))
    verify = pa_hooks.checked_commits(pa.read_text(os.path.join(evidence, cfiles[0])))
    review = pa_hooks.checked_commits(pa.read_text(os.path.join(evidence, cfiles[1])))
    is_c = lambda x: pa_hooks.is_commit(ctx.run, ctx.repo, x)
    x = next((c for c in reversed(verify) if is_c(c)), None)
    rv = next((c for c in reversed(review) if is_c(c)), None)
    if not x:
        raise Refused("{} has no Checked: line naming a commit here; the queue takes only checks recorded as "
                      "content (R5 AC5.2): a fresh verifier writes it".format(cfiles[0]))
    onto = pa_hooks.content_onto(ctx.directory, task["id"], rec["common"], branch, ctx.run, ctx.repo, x, job) or rec["main"]
    saved = stored_base(ctx, task["id"], rec["common"], x)
    if saved:
        r = pa_hooks.content_record(ctx.run, ctx.repo, x, onto, saved["base"])
        if not r.get("error") and (r["change"], r["sequence"]) != (saved.get("change"), saved.get("sequence")):
            raise Refused("the stored record of the checked {} differs from what git says now".format(short(x)))
    else:
        r = pa_hooks.content_record(ctx.run, ctx.repo, x, onto)
    if r.get("error"):
        raise Refused("the checked {}: {}".format(short(x), r["error"]))
    if r["base"] == x:
        raise Refused("the checked {} is already on {}: nothing to queue".format(short(x), onto))
    return {"commit": x, "base": r["base"], "change": r["change"], "sequence": r["sequence"], "verify": x, "review": rv}


def full_checked(ctx, checked, onto):
    """checked's whole record, computed now against its own base; must give the stored digests."""
    r = pa_hooks.content_record(ctx.run, ctx.repo, checked["commit"], onto or "main", checked["base"])
    if r.get("error"):
        return r
    if (r["change"], r["sequence"]) != (checked.get("change"), checked.get("sequence")):
        return {"error": "the record of the checked {} computed now differs from the one queue.json holds".format(short(checked["commit"]))}
    return r


def file_paths(record):
    return {f.get("path") for f in record.get("files") or [] if isinstance(f, dict)}


def differing(a, b):
    x = {f.get("path"): f for f in a.get("files") or [] if isinstance(f, dict)}
    y = {f.get("path"): f for f in b.get("files") or [] if isinstance(f, dict)}
    return sorted(p for p in set(x) | set(y) if x.get(p) != y.get(p) and isinstance(p, str))


def decide(ctx, checked, tip, onto, onto_tip, task_id=None):
    """R6, the shared-file rule and d-166: {result: clean|moved|union|changed|stale, files, why, record, shared,
    unions, commitUnions, checked, squash}. commitUnions (t-116): each commit's own union regions (pa_hooks.union_check).
    task_id: when tip is the queue's squash of a commit T (pa_hooks.squash_source, from the task's stored records),
    T's content is the one compared, and squash names T."""
    out = {"result": "changed", "files": [], "why": "", "record": None, "shared": [], "unions": [], "commitUnions": [],
           "checked": checked.get("commit"), "squash": None}
    if not tip or not onto_tip or ctx.merge_base(tip, onto_tip) != onto_tip:
        return dict(out, result="stale", why="it does not sit on the tip of {}".format(onto))
    now_rec = pa_hooks.content_record(ctx.run, ctx.repo, tip, onto)
    if now_rec.get("error"):
        return dict(out, why=now_rec["error"])
    out["record"] = now_rec
    seen = full_checked(ctx, checked, onto)
    if seen.get("error"):
        return dict(out, why=seen["error"])
    if task_id and (seen["change"], seen["sequence"]) != (now_rec["change"], now_rec["sequence"]):
        stored = [r for r in pa_hooks.stored_records(ctx.directory, task_id) if not r.get("error")]
        source = pa_hooks.squash_source(ctx.run, ctx.repo, now_rec, stored)
        if source:
            out["squash"], now_rec = source["commit"], source
    if (seen["change"], seen["sequence"]) == (now_rec["change"], now_rec["sequence"]):
        return dict(out, result="clean")
    moved, why, shared = pa_hooks.moved_only(ctx.run, ctx.repo, seen, now_rec)
    files = differing(seen, now_rec)
    if moved:
        return dict(out, result="moved", files=[s["path"] for s in shared], shared=shared)
    union, uwhy, unions, ushared, cunions = pa_hooks.union_check(ctx.run, ctx.s.gate_git, ctx.repo, seen, now_rec)
    if union:  # d-166 (t-052 J3c): never clean alone, a doc-only short review decides
        return dict(out, result="union", files=sorted([u["path"] for u in unions] + [s["path"] for s in ushared]),
                    shared=ushared, unions=unions, commitUnions=cunions)
    return dict(out, files=files, why=pa_hooks.compare_records(seen, now_rec) or why)


def ranges(hunks, side):
    out = []
    for h in hunks:
        start, count = h[side]
        out.append([start, start + max(count, 1) - 1])
    return out


def tip_line(line, hunks):
    """Line `line` of the new base as it lies in the tip, by the -U0 hunks new base -> tip; None when the change
    rewrote it."""
    shift = 0
    for h in hunks:
        (start, count), (_s, added) = h["old"], h["new"]
        if count == 0:
            shift += added if start < line else 0
        elif start + count - 1 < line:
            shift += added - count
        elif start <= line:
            return None
    return line + shift


def region_of(first, last, regions):
    """The index of the conflict region holding tip lines first..last whole, else None."""
    if first is None or last is None:
        return None
    return next((i for i, (a, b) in enumerate(regions) if a <= first and last <= b), None)


def shared_file(ctx, s, regions=None):
    """The shared-file item of one file (t-052 J2): main's hunks, the change's, and the pairs within NEAR lines. For a
    union file (J3c fix round 2) a pair whose two hunks both lie in one conflict region is left out: the doc-only
    question covers it; every other pair stays. `outside` (J3c fix round 3, Q-J2-1): main has a hunk that does not lie
    whole in a conflict region (one the mapping cannot place counts), near the change or not."""
    main_h = pa_hooks.diff_hunks(ctx.run, ctx.repo, s["oldBase"], s["newBase"])
    change_h = pa_hooks.diff_hunks(ctx.run, ctx.repo, s["newBase"], s["tip"])
    main, change = ranges(main_h, "new"), ranges(change_h, "old")
    near, outside = [], False
    for mh, m in zip(main_h, main):
        start, count = mh["new"]
        mr = region_of(tip_line(start, change_h), tip_line(start + count - 1, change_h), regions or []) if count else None
        outside = outside or mr is None
        for ch, c in zip(change_h, change):
            if max(0, max(m[0], c[0]) - min(m[1], c[1])) > NEAR:
                continue
            first, added = ch["new"]
            if mr is not None and added and region_of(first, first + added - 1, regions) == mr:
                continue
            near.append([m, c])
    item = {"path": s["path"], "mainHunks": main, "changeHunks": change, "near": near}
    if regions is not None:
        item.update(union=True, outside=outside)
    return item


def needs_for(ctx, entry, tip, decision, old_base, new_base, since=None):
    files = [shared_file(ctx, s) for s in decision["shared"]]
    # a union file is a shared file too (REVIEW J3c Must fix 1, Q-J2-1): main's hunks outside its regions are asked about
    files += [shared_file(ctx, u, u["regions"]) for u in decision.get("unions") or []]
    files.sort(key=lambda f: f["path"])
    n = max(1, len(entry.get("rebases") or []))
    named = lambda k: "SHORT-REVIEW-{}{}-{}.md".format(entry["task"], "-" + entry["job"] if entry.get("job") else "", k)
    # t-176: a file pa-queue verify recorded for another tip (a branch rebased outside the queue) is not asked again
    used = {r.get("file") for r in pa_hooks.review_runs(ctx.directory) if r.get("source") == "verify" and r.get("tip") != tip
            and r.get("task") == entry["task"] and (r.get("job") or None) == (entry.get("job") or None)}
    while named(n) in used:
        n += 1
    name = named(n)
    need = {"tip": tip, "tree": ctx.tree(tip), "file": name, "since": since or now(), "oldBase": old_base, "newBase": new_base,
            "files": files, "kind": "moved"}
    if decision.get("unions"):  # d-166 (t-052 J3c): the reviewer judges the conflict regions, lines of the tip's file
        need.update(kind="doc-only", checked=decision.get("checked"),
                    unions=[{"path": u["path"], "regions": u["regions"], "order": u["order"]} for u in decision["unions"]])
        if decision.get("commitUnions"):  # t-116 (t-086 finding 1): a commit's union the tip no longer shows
            need["commitUnions"] = [{"commit": c["commit"], "path": c["path"], "regions": c["regions"], "order": c["order"]}
                                    for c in decision["commitUnions"]]
    return need


def handoff_lines(entry, need):
    doc = need.get("kind") == "doc-only"
    lines = ["{}: a short review is needed ({}): a fresh reviewer writes evidence/{}/{}".format(
        entry["task"], "doc-only: a conflict kept on both sides, d-166" if doc else "the shared-file rule", entry["task"], need["file"])]
    for u in need.get("unions") or []:
        lines.append("  {}: conflict regions at lines {} of {}:{} ({}); git diff {} {} -- {} (what the resolution added to "
                     "the checked change)".format(u["path"], ", ".join("{}-{}".format(a, b) for a, b in u["regions"]),
                                                  need["tip"], u["path"], u["order"], need.get("checked"), need["tip"], u["path"]))
    for c in need.get("commitUnions") or []:
        lines.append("  {} in commit {}: conflict regions at lines {} of {}:{} ({})".format(
            c["path"], c["commit"], ", ".join("{}-{}".format(a, b) for a, b in c["regions"]), c["commit"], c["path"], c["order"]))
    if doc:
        lines.append("  question: " + DOC_QUESTION + "; then 'Verdict: pass' or 'Verdict: must fix (<n>)'.")
    for f in need["files"]:
        near = "; ".join("main {}-{} near change {}-{}".format(m[0], m[1], c[0], c[1]) for m, c in f["near"]) or "none within {} lines".format(NEAR)
        lines.append("  {}: git diff {} {} -- {} (the base's change); git diff {} {} -- {} (the change); {}".format(
            f["path"], need["oldBase"], need["newBase"], f["path"], need["newBase"], need["tip"], f["path"], near))
    # the shared-file question (Q-J2-1): every moved file; a union file when main changed it outside the conflict
    # regions (near the change or far from it) or a near pair is listed; not when the conflict is main's only change
    if not doc or any(not f.get("union") or f["near"] or f.get("outside", True) for f in need["files"]):
        lines.append("  question: " + QUESTION + "; then 'Verdict: pass' or 'Verdict: must fix (<n>)'.")
    lines.append("  the file has the lines Start: <UTC time>, End: <UTC time>, Reviewer: <its address>, "
                 "Checked: {}, and its Verdict: line".format(need["tip"]))
    return lines


# ---- the tool rebase (R18) ------------------------------------------------------------------------

def tool_rebase(ctx, entry, new_tip, onto, data=None, rec=None):
    """Rebase entry's branch onto new_tip from its recorded base: 'done', 'conflict' (aborted: back at the old tip) or
    'stuck' (it could not be undone). The old tip is journalled, and recorded in queue.json when the entry is in it,
    before git runs. A squash that did not merge (unsquashed) is undone first: the branch goes back to the commit it
    replaced, with the same tree, the entry takes that commit as its tip (saved with the move; resume_squash takes it
    when a run stopped in between), and those commits are rebased (the merge squashes them again)."""
    tree, tip, base = entry["worktree"], ctx.tip(entry["branch"]), entry["base"]
    old = unsquashed(ctx, entry, tip)[0]
    if old != tip:
        err = squash_ref(ctx, entry, old, tip, "pa-queue unsquash")
        ctx.journal_now("unsquash", entry, **{"from": tip, "to": old, "moved": err is None, "why": err})
        if err is None:
            entry["tip"] = old
            if data is not None:
                save(ctx, data, rec)
        tip = ctx.tip(entry["branch"])
    r = pa_hooks.content_record(ctx.run, ctx.repo, tip, entry.get("onto") or onto, base)
    if not r.get("error") and r["base"] != tip:
        pa_hooks.store_records(ctx.directory, entry["task"], [dict(r, source="queue", by="pa-queue")])
    entry.setdefault("rebases", []).append({"at": now(), "from": tip, "to": None, "onto": onto, "ontoTip": new_tip,
                                            "result": None, "files": []})
    if data is not None:
        save(ctx, data, rec)
    ctx.journal_now("rebase", entry, **{"from": tip, "onto": onto, "ontoTip": new_tip, "base": base, "worktree": tree})
    code, _out, _err = ctx.s.git(tree, REBASE_OPTS + REBASE_ARGS + ["--onto", new_tip, base, entry["branch"]], REBASE_TIMEOUT)
    if not code:
        return "done"
    ctx.s.git(tree, REBASE_OPTS + ["rebase", "--abort"], 60)
    if ctx.tip(entry["branch"]) != tip or in_progress(ctx, tree):
        return "stuck"
    return "conflict"


# ---- states ------------------------------------------------------------------------------------

def content_only(checks):
    """True when the only failing checks are the content check: what add's own decision may still accept (d-166)."""
    fails = [c for c in checks if isinstance(c, dict) and not c.get("ok")]
    return bool(fails) and all(c.get("check") == pa_hooks.CONTENT_CHECK for c in fails)


def gate_now(ctx, task, detail=False, job=None):
    """The gate now (passed, pending, why[, content only]); job (t-192 R2): a recorded job's own gate. A job that is not
    a usable recorded job fails it (never the task's files)."""
    try:
        result = pa_hooks.evaluate_gate(ctx.directory, task, "review", runner=ctx.s.gate_git, cache=ctx.s.cache, job=job)
    except pa.Problem as e:
        result = {"passed": False, "checks": [{"check": "job", "ok": False, "why": str(e)}]}
    fails = [c for c in result["checks"] if not c["ok"]]
    pending = bool(fails) and all(c["check"] == pa_hooks.CONTENT_CHECK and "a short review is needed" in str(c.get("why")) for c in fails)
    why = "; ".join("{} ({})".format(c["check"], c.get("why")) for c in fails)
    if detail:
        return result["passed"], pending, why, content_only(result["checks"])
    return result["passed"], pending, why


def gate_pin(ctx, rec, tid, tip, content_failed=False, job=None):
    """GATE.json passed at tip; content_failed: or failed only on the content check there (add, a union, d-166).
    job (t-192 R2): the job's GATE-<job>.json (entry_files); False for a job that is not a usable recorded one."""
    cfiles = entry_files(ctx, tid, job)
    if not cfiles:
        return False
    return pins(pa.read_json_safe(os.path.join(ctx.directory, "evidence", tid, cfiles[2])), rec, tip, content_failed)


def pins(g, rec, tip, content_failed=False):
    """The gate verdict g (as GATE.json holds it) passed at tip; content_failed: or failed only on the content check."""
    ok = isinstance(g, dict) and (g.get("passed") is True or (content_failed and content_only(g.get("checks") or [])))
    return ok and g.get("phase") == "review" and \
        any(isinstance(c, dict) and c.get("common") == rec["common"] and c.get("commit") == tip for c in g.get("commits") or [])


def latest(items, test):
    found = [x for x in items if test(x)]
    return found[-1] if found else None


def span(run):
    return {k: run.get(k) for k in ("started", "ended", "seconds")} if run else None


# ---- t-203: r-flake-not-must-fix from tool records (spec R2-R8) ---------------------------------------------------

FLAKES_FILE = "flakes.txt"
TEST_RUNS = "test-runs.jsonl"  # pa_suite.test_runs_path: HERDR_PA_HOME's, written by pa-run
FLAKE_RERUNS = 3
UNIT_PART = re.compile(r"^unit tests: (test_[A-Za-z0-9_]+)(?: \d+/\d+)?$")
DOTTED = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
TREE = re.compile(r"^[0-9a-f]{40}$")


def flake_lines(directory):
    """flakes.txt read now: [(line, module, [names])]; blank and # lines skipped; names are the comma-separated
    dotted names after the first word (any other word: no name)."""
    try:
        with open(os.path.join(directory, FLAKES_FILE), encoding="utf-8") as f:
            text = f.read()
    except (OSError, ValueError):
        return []
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        module, _sep, rest = line.partition(" ")
        names = [n.strip() for n in rest.split(",")]
        out.append((line, module, [n for n in names if n and DOTTED.match(n)]))
    return out


def test_runs():
    """HERDR_PA_HOME's test-runs.jsonl read now (broken lines skipped)."""
    return pa_hooks.read_lines(os.path.join(pa.ROOT, TEST_RUNS))


def flake_reruns(run, test_id, rows):
    """R5: ([passing run ids], [failing run ids]): rows at run's tree, begun (at - seconds) at or after run's end,
    whose argv is exactly `python3 -m unittest tests.<test_id>`."""
    end = pa.parse_time(run.get("ended")) if isinstance(run.get("ended"), str) else None
    want = ["python3", "-m", "unittest", "tests." + test_id]
    good, bad = [], []
    for r in rows:
        if not isinstance(r, dict) or r.get("tree") != run.get("tree") or not isinstance(r.get("argv"), str):
            continue
        finished, seconds = pa.parse_time(r["at"]) if isinstance(r.get("at"), str) else None, r.get("seconds")
        if end is None or finished is None or not isinstance(seconds, (int, float)) or isinstance(seconds, bool) \
                or finished - seconds < end:
            continue
        try:
            words = shlex.split(r["argv"])
        except ValueError:
            continue
        if words != want:
            continue
        (good if r.get("exit") == 0 and not isinstance(r.get("exit"), bool) else bad).append(r.get("run"))
    return good, bad


def places_why(run, parts):
    """R10 (REVIEW M1): why the run's places do not let its parts stand for the whole suite, or None. A run with no
    machine ran here alone (its exit is run-all's). Else every place exited 0 or 1, each that exited 1 names a non-ok
    part of its own (a place that stopped, timed out or came back partial recorded no part of it), and every part is
    of a listed place."""
    places = run.get("places")
    if places is None:
        return "the run names a machine but no places" if run.get("machine") else None
    if not isinstance(places, list) or not places or not all(isinstance(p, dict) for p in places):
        return "its places cannot be read"
    names = [p.get("place") for p in places]
    for p in parts:
        if isinstance(p, dict) and p.get("place") not in names:
            return "{} is not a place of the run".format(p.get("place"))
    for p in places:
        code = p.get("exit")
        if isinstance(code, bool) or code not in (0, 1):
            return "{} exited {!r}".format(p.get("place"), code)
        if code == 1 and not any(isinstance(x, dict) and x.get("place") == p.get("place")
                                 and (x.get("ok") is not True or x.get("hung")) for x in parts):
            return "{} exited 1 without naming a failed part".format(p.get("place"))
    return None


def full_run(r):
    """R10 (REVIEW RL1): a suite run of the full suite: not a pa-full-suite --module run."""
    return not r.get("module")


def flake_pass(ctx, run, diffs):
    """R2: whether a failed suite run counts as passed as a known flake, from tool records read now:
    {ok, wait, why, tests: [{id, line, reruns}]}. diffs: the (a, b) commit pairs whose changed files must not
    hold a failing test's file (R6). wait: only re-runs are missing (R8: never a stop)."""
    def no(why, wait=False):
        return {"ok": False, "wait": wait, "why": why, "tests": []}
    if run.get("exit") != 1 or isinstance(run.get("exit"), bool):
        return no("exit {} is not the run-all failure exit 1".format(run.get("exit")))
    if not TREE.match(str(run.get("tree") or "")):
        return no("the run names no tree")
    if run.get("module"):  # R10: pa-full-suite --module ran one module, not the full suite
        return no("a --module run is not the full suite")
    parts = run.get("parts")
    if not isinstance(parts, list) or not parts:
        return no("the run recorded no parts")
    why = places_why(run, parts)
    if why:
        return no(why)
    ids, modules = [], set()
    for p in parts:
        if not isinstance(p, dict):
            return no("the run's parts cannot be read")
        if p.get("ok") is True and not p.get("hung"):
            continue
        name = str(p.get("name"))
        if p.get("hung"):
            return no("{} hung".format(name))
        m = UNIT_PART.match(name)
        if not m:
            return no("{} is not a unit test part".format(name))
        failed, counts = p.get("failed"), p.get("counts")
        if not isinstance(failed, list) or not failed or not isinstance(counts, dict) or \
                not all(isinstance(counts.get(k), int) for k in ("failures", "errors")):
            return no("{} failed without naming a test".format(name))
        if counts.get("unexpected"):
            return no("{} had an unexpected success".format(name))
        if len(failed) != counts["failures"] + counts["errors"]:
            return no("{} names {} test{} but counts {}".format(name, len(failed), "" if len(failed) == 1 else "s",
                                                               counts["failures"] + counts["errors"]))
        for t in failed:
            words = str(t).split(".")
            if not isinstance(t, str) or not DOTTED.match(t) or len(words) < 3 or words[0] != m.group(1) or \
                    not words[-1].startswith("test"):
                return no("{} is not a test of {}".format(t, m.group(1)))
            if t not in ids:
                ids.append(t)
        modules.add(m.group(1))
    if not ids:
        return no("no part failed")
    lines, tests = flake_lines(ctx.directory), []
    for t in ids:
        line = next((l for l, module, names in lines if module == t.split(".")[0] and any(t.endswith("." + n) for n in names)), None)
        if line is None:
            return no("not in flakes.txt: " + t)
        tests.append({"id": t, "line": line, "reruns": []})
    for a, b in diffs:
        files = changed_files(ctx, a, b) if a and b else None
        if files is None:
            return no("the diff cannot be read ({}..{})".format(short(a), short(b)))
        inside = sorted(m for m in modules if "tests/{}.py".format(m) in files)
        if inside:
            return no("flaky only in {}, but it is in the diff".format(", ".join(inside)))
    rows, waits = test_runs(), []
    for t in tests:
        good, bad = flake_reruns(run, t["id"], rows)
        if bad:
            return no("{} re-run failed at its tree ({})".format(t["id"], ", ".join(str(x) for x in bad)))
        if len(good) < FLAKE_RERUNS:
            waits.append("{} re-run {} of {} at its tree after the run".format(t["id"], len(good), FLAKE_RERUNS))
        t["reruns"] = good
    if waits:
        return no("; ".join(waits), wait=True)
    why = "passed (flaky: {})".format("; ".join("{} re-run {}/{}: {}; flakes.txt line '{}'".format(
        t["id"], len(t["reruns"]), len(t["reruns"]), ", ".join(t["reruns"]), t["line"]) for t in tests))
    return {"ok": True, "wait": False, "why": why, "tests": tests}


def with_flake(ctx, run, diffs):
    """run, or for a failed run a copy with its flake_pass under `flake`."""
    if not run or run.get("exit") == 0:
        return run
    return dict(run, flake=flake_pass(ctx, run, diffs))


def suite_passed(run):
    """A suite run that passed: exit 0, or a flake pass (R2)."""
    return bool(run) and (run.get("exit") == 0 or bool((run.get("flake") or {}).get("ok")))


def flake_wait(run):
    return bool(run) and run.get("exit") != 0 and bool((run.get("flake") or {}).get("wait"))


def flake_record(run):
    """R7: the merged record's and the journal's `flake` ({tests}), or None. The run itself is the record's suite
    (tree, started, ended): pa_hooks.suite_runs carries no run id (D8)."""
    f = (run or {}).get("flake") or {}
    return {"tests": f.get("tests")} if f.get("ok") else None


def failed_why(s):
    """derive's why for a failed run (R8: today's words first)."""
    f = s.get("flake") or {}
    return "the full suite exited {} on its tree ({}, {}){}".format(s.get("exit"), s.get("worker"), s.get("ended"),
                                                                   "; no flake pass: " + f["why"] if f.get("why") else "")


def derive(ctx, rec):
    """[(entry, now)] with every state read from git and the files now (R1 AC1.2): nothing is written."""
    suites, reviews = pa_hooks.suite_runs(ctx.directory), pa_hooks.review_runs(ctx.directory)
    out, ahead, prev = [], None, rec["main"]
    for e in rec["entries"]:
        n = {"tip": ctx.tip(e.get("branch")), "ontoTip": ctx.tip(e.get("onto")), "content": None, "files": [], "suite": None,
             "review": None, "gate": None, "why": "", "state": "checking", "timing": None, "carry": None}
        if not n["tip"] or not n["ontoTip"]:
            n.update(state="invalidated", why="its branch or its onto branch is missing")
        elif ahead == "invalidated":
            n.update(state="invalidated", why="the entry ahead is invalidated")
        elif e.get("onto") != prev:
            n.update(state="invalidated", why="its onto {} is no longer the entry ahead ({})".format(e.get("onto"), prev))
        elif ctx.merge_base(n["tip"], n["ontoTip"]) != n["ontoTip"]:
            n.update(state="invalidated", why="it does not sit on the tip of {}".format(e.get("onto")))
        else:
            d = decide(ctx, e["checked"], n["tip"], e["onto"], n["ontoTip"], e["task"])
            n.update(content=d["result"], files=d["files"])
            if d["result"] not in ("clean", "moved", "union"):
                n.update(state="changed", why="content changed: {}".format(d["why"] or ", ".join(d["files"])))
            else:
                tree = ctx.tree(n["tip"])
                s = latest(suites, lambda r: r.get("tree") == tree and tree and r.get("uncommitted") == 0 and r.get("reusable")
                           and full_run(r))
                s = n["suite"] = with_flake(ctx, s, [((e.get("checked") or {}).get("base"), n["tip"])])  # t-203 R2, R6
                r, at = None, unsquashed(ctx, e, n["tip"])[0]  # the reviews of the tip a squash replaced hold
                if d["result"] in ("moved", "union"):
                    # RL-J2-V1, Nit-J2-1 (t-052 J3a): the keys short_review_passed checks, so show matches the gate;
                    # a union counts only a doc-only review (t-052 J3c)
                    r = latest(reviews, lambda x: x.get("task") == e["task"] and (x.get("job") or None) == (e.get("job") or None)
                               and x.get("common") == rec["common"] and x.get("tip") in (n["tip"], at) and tree
                               and x.get("tree") == tree and (d["result"] != "union" or x.get("about") == "doc-only"))
                    n["review"] = r
                task = ctx.task(e["task"])
                if not s and d["result"] == "clean" and task is not None:
                    # r-disjoint-carry (d-202): the earlier pass counts once its independence review says yes
                    n["carry"] = carry(ctx, rec, e, n["tip"], tree, task, d, suites, reviews)
                    if n["carry"]["ok"]:
                        s = n["suite"] = carried_run(n["carry"])
                if task is None:
                    n.update(state="failed", why="the task is not in the ledger")
                elif not suite_passed(s):
                    # The gate is read once its suite passed on this tree (it then decides passed or failed); before,
                    # the entry waits for its suite either way, or failed on it.
                    n["gate"] = {"passed": None, "pending": None, "pin": gate_pin(ctx, rec, e["task"], n["tip"], job=e.get("job")), "why": ""}
                    if flake_wait(s):  # t-203 R8: only re-runs are missing: a wait, never a failure
                        n["why"] = "waiting for its flake re-runs: " + s["flake"]["why"]
                    elif s:
                        n.update(state="failed", why=failed_why(s))
                    elif r and r.get("verdict") != "pass":
                        n.update(state="failed", why="short review: {}".format(r.get("verdict")))
                    elif (n["carry"] or {}).get("eligible") and ((e.get("needs") or {}).get("independence") or {}).get("tip") in (n["tip"], at):
                        n["why"] = "waiting for its independence review (r-disjoint-carry), or its suite"
                    else:
                        n["why"] = "waiting for its suite"
                else:
                    ok, pending, why = gate_now(ctx, task, job=e.get("job"))
                    n["gate"] = {"passed": ok, "pending": pending, "pin": gate_pin(ctx, rec, e["task"], n["tip"], job=e.get("job")), "why": why}
                    if r and r.get("verdict") != "pass":
                        n.update(state="failed", why="short review: {}".format(r.get("verdict")))
                    elif not ok and not pending:
                        n.update(state="failed", why="the gate fails at its tip: " + why)
                    elif s and ok and n["gate"]["pin"] and (d["result"] == "clean" or (r and r.get("verdict") == "pass")):
                        n.update(state="passed", why=(s.get("flake") or {}).get("why") or "")  # t-203 R7: said
                    else:
                        waits = [w for w, c in (("its suite", not s), ("pa-gate at its tip", not n["gate"]["pin"]),
                                                ("its short review", d["result"] in ("moved", "union") and not r)) if c]
                        n["why"] = "waiting for " + ", ".join(waits) if waits else ""
                if s and r:
                    a, b = s.get("seconds") or 0, r.get("seconds") or 0
                    n["timing"] = {"suite": span(s), "review": span(r), "bottleneck": "suite" if a >= b else "review",
                                   "by": round(abs(a - b), 1)}
        out.append((e, n))
        ahead, prev = n["state"], e.get("branch")
    return out


def carried_run(c):
    """The earlier suite run, marked as carried to the tip (r-disjoint-carry)."""
    return dict(c["suite"], carried={"from": c["from"], "review": (c.get("review") or {}).get("file")})


def set_state(ctx, entry, state, why=""):
    if entry.get("state") != state:
        ctx.event("state", entry, **{"from": entry.get("state"), "to": state, "why": why})
        entry["state"] = state


def leave(ctx, rec, entry, why):
    """entry leaves the queue; its approval is void. Only a restack conflict keeps it resumable (d-166, t-052 J3c):
    with the checked digests, so add can restore it once for a conflict kept on both sides. An approval still held
    for its doc-only review is void for good."""
    rec["entries"].remove(entry)
    approval, held = entry.get("approval"), entry.get("heldApproval")
    resumable = why == "conflict" and isinstance(approval, dict)
    if isinstance(approval, dict):
        approval = dict(approval, void=why, **({"resumable": True} if resumable else {}))
    elif isinstance(held, dict) and isinstance(held.get("approval"), dict):
        approval = dict(held["approval"], void=why)
    left = {"task": entry["task"], "job": entry.get("job"), "branch": entry["branch"], "state": entry.get("state"),
            "why": why, "at": now(), "tip": ctx.tip(entry["branch"]), "approval": approval}
    if resumable:
        left["checked"] = {k: (entry.get("checked") or {}).get(k) for k in ("commit", "change", "sequence")}
    rec["left"].append(left)
    ctx.event("left", entry, why=why, tip=ctx.tip(entry["branch"]))


def sync_main(ctx, rec):
    """Main moved by another route: entries main now holds are merged by hand, in queue order (RL-R2-2); a rewound
    main, or main holding an entry but not one ahead of it, is refused before anything is written."""
    main_tip = ctx.tip(rec["main"])
    if not main_tip:
        raise Refused("the main branch {} does not exist".format(rec["main"]))
    at = rec.get("mainAt")
    if at and at != main_tip and not ctx.is_ancestor(at, main_tip):
        raise Refused("local {} was moved by hand to {}, which is not ahead of {} where pa-queue last saw it (rewound or "
                      "rewritten); nothing was written: the person decides".format(rec["main"], short(main_tip), short(at)))
    held = [ctx.is_ancestor(ctx.tip(e.get("branch")) or e.get("tip"), main_tip) for e in rec["entries"]]
    n = 0
    while n < len(held) and held[n]:
        n += 1
    if any(held[n:]):
        late = rec["entries"][held.index(True, n)]
        raise Refused("local {} holds {} but not {} ahead of it: the queue's order was broken by hand; nothing was "
                      "written".format(rec["main"], late["task"], rec["entries"][n]["task"]))
    gone = set()
    for e in rec["entries"][:n]:
        rec["merged"].append({"task": e["task"], "job": e.get("job"), "tip": ctx.tip(e["branch"]), "from": at, "to": main_tip,
                              "at": now(), "by": "hand"})
        ctx.event("hand-merge", e, tip=ctx.tip(e["branch"]), main=main_tip)
        gone.add(e["branch"])
    rec["entries"] = rec["entries"][n:]
    for e in rec["entries"]:
        if e.get("onto") in gone:
            e["onto"] = rec["main"]


# ---- restack ------------------------------------------------------------------------------------

def changed_files(ctx, a, b):
    """The paths that differ between a and b, or None when git cannot say (t-109 N-4: r-disjoint-carry fails closed)."""
    try:
        return {f["path"] for f in pa_hooks.raw_files(ctx.run, ctx.repo, a, b)}
    except pa_hooks.ContentError:
        return None


def touched(ctx, a, b):
    found = changed_files(ctx, a, b)
    return set() if found is None else found


def restack(ctx, data, rec, dry=False):
    """The chain, in merge order (R13, as the person confirmed it): from the first entry not on the tip of the entry
    ahead, each entry is rebased onto the entry ahead as it is after that one's own restack (main for the first).
    Returns (lines, why it stopped or None)."""
    lines, stop = [], None
    prev, prev_tip = rec["main"], ctx.tip(rec["main"])
    anchor, between, started = prev_tip, set(), False
    for e in list(rec["entries"]):
        tip = ctx.tip(e["branch"])
        if not started and e.get("onto") == prev and tip and ctx.merge_base(tip, prev_tip) == prev_tip:
            prev, prev_tip, anchor = e["branch"], tip, tip
            continue
        started = True
        if dry:
            mine = touched(ctx, e["base"], tip) if tip else set()
            under = touched(ctx, e["checked"]["base"], anchor) | between
            shared = sorted(mine & under)
            guess = "shared: {}; clean only if the change lines are only moved (then a short review), else a recheck".format(
                ", ".join(shared)) if shared else "clean"
            lines.append("{}: git rebase --onto {} {} {}  ({})".format(e["task"], prev_tip, e["base"], e["branch"], guess))
            between |= mine
            prev, prev_tip = e["branch"], "<{} after its restack>".format(e["branch"])
            continue
        task = ctx.task(e["task"])
        why = may_rebase(ctx, e, task)
        if why:
            stop = "{}: {}; it and every entry behind it stay invalidated".format(e["task"], why)
            for later in rec["entries"][rec["entries"].index(e):]:
                set_state(ctx, later, "invalidated", "restack stopped at {}".format(e["task"]))
            break
        result = tool_rebase(ctx, e, prev_tip, prev, data, rec)
        last = e["rebases"][-1]
        old = last["from"]  # where the rebase started: the tip, or the commit an undone squash put the branch back at
        if result == "stuck":
            last.update(result="conflict", to=ctx.tip(e["branch"]))
            leave(ctx, rec, e, "the rebase could not be undone: {} needs a person".format(e["worktree"]))
            stop = "{}: the rebase onto {} could not be undone; {} needs a person".format(e["task"], prev, e["worktree"])
            break
        if result == "conflict":
            last.update(result="conflict", to=old)
            leave(ctx, rec, e, "conflict")
            lines.append("{}: conflict rebasing onto {}; it left the queue (back at {}): a rebase worker, then the "
                         "check Rounds asks for, then pa-queue add".format(e["task"], prev, short(old)))
            continue
        new = ctx.tip(e["branch"])
        d = decide(ctx, e["checked"], new, prev, prev_tip)
        last.update(to=new, result=d["result"], files=d["files"])
        if d["result"] in ("clean", "moved", "union"):
            e.update(onto=prev, base=prev_tip, tip=new, suite=None, review=None)
            # t-163 R7, R15 (d-291 Q3): stacked on the entry it now sits on; rebased straight onto main, no longer stacked
            ahead = next((x for x in rec["entries"] if x.get("branch") == prev), None) if prev != rec["main"] else None
            e.update(stacked=ahead is not None, stackedOn=below_of(ahead) if ahead else None)
            set_state(ctx, e, "checking", "restacked onto {} ({})".format(prev, d["result"]))
            if d["result"] in ("moved", "union"):
                e["needs"] = {"shortReview": needs_for(ctx, e, new, d, e["checked"]["base"], prev_tip)}
                lines += handoff_lines(e, e["needs"]["shortReview"])
            else:
                ind = independence_need(ctx, rec, e, new, task, d)
                e["needs"] = {"independence": ind} if ind else None
                if ind:
                    lines += independence_lines(e, ind)
            lines.append("{}: rebased onto {} at {}: {} (run pa-gate {} again; its suite runs on the new tree)".format(
                e["task"], prev, short(prev_tip), d["result"], e["task"]))
            prev, prev_tip = e["branch"], new
        else:
            leave(ctx, rec, e, "content changed: " + (", ".join(d["files"]) or d["why"]))
            lines.append("{}: its content changed in the rebase ({}); it left the queue for the R8 check".format(
                e["task"], ", ".join(d["files"]) or d["why"]))
    return lines, stop


# ---- short reviews --------------------------------------------------------------------------------

def record_reviews(ctx, rec):
    """refresh (a): a short review file the tool named, valid, becomes one line of content/reviews.jsonl."""
    have = pa_hooks.review_runs(ctx.directory)
    for e, need in [(e, (e.get("needs") or {}).get(k)) for e in rec["entries"] for k in ("shortReview", "independence", "stacked")]:
        tip = ctx.tip(e["branch"])
        ind = bool(need) and need.get("kind") == "independent"  # r-disjoint-carry's review is recorded apart (d-202)
        # t-140 R12 (fix round 3): the rule's stacked review is recorded apart from the carry review, with its pair
        mark = (bool(need.get("standing")), need.get("oldBase"), need.get("newBase")) if ind and need.get("standing") else (False,)
        if not need or need.get("tip") != tip or any(r.get("task") == e["task"] and r.get("tip") == tip and
                                                     (r.get("about") == "independent") == ind and review_mark(r) == mark
                                                     for r in have):
            continue
        path = os.path.join(ctx.directory, "evidence", e["task"], need["file"])
        if not os.path.isfile(path):
            if need.get("joint"):
                continue  # its partner's need, on the same file, says it waits
            ctx.notes.append("{}: waiting for its short review ({})".format(e["task"], need["file"]))
            continue
        if ind and not independent_answer(pa.read_text(path), need) and stale_joint(e, need, have, tip):
            # t-170 R4: the one file answered its partner's question only; the stacked review is asked apart
            need.update(file=apart_name(e), joint=None)
            ctx.notes.append("{}: {} has no answer for the stacked review; it is asked apart in {} (pa-queue brief "
                             "{})".format(e["task"], path.rsplit(os.sep, 1)[-1], need["file"], e["task"]))
            continue
        line, problems = review_line(ctx, rec, e, need, tip, path)
        if problems:
            ctx.notes.append("{}: {} not recorded: {}".format(e["task"], need["file"], "; ".join(problems)))
            continue
        write_review(ctx, e, need, line)
        have.append(line)


def review_line(ctx, rec, subject, need, tip, path, outside=False):
    """(line, []) when the short review file at path is valid for need at tip, else (None, problems): the checks
    record_reviews makes (Start/End, Checked, Verdict, Independent for an independence need, a fresh ledger reviewer
    who is not an author). outside (t-176, a branch not in the queue, need.since = HEAD's commit time): its Start:
    must not be before HEAD was committed either, as short_review_passed reads it. One function for both paths (R3)."""
    text = pa.read_text(path)
    ind = need.get("kind") == "independent"
    mark = (bool(need.get("standing")), need.get("oldBase"), need.get("newBase")) if ind and need.get("standing") else (False,)
    problems = []
    start, end = START_LINE.search(text), END_LINE.search(text)
    t0 = pa.parse_time(start.group(1)) if start else None
    t1 = pa.parse_time(end.group(1)) if end else None
    if t0 is None or t1 is None or t1 < t0:
        problems.append("it needs Start: and End: lines with UTC times (End not before Start)")
    elif outside:
        committed = pa.parse_time(str(need.get("since")))
        if committed is None or t0 < committed:
            problems.append("its Start: is before HEAD {} was committed".format(short(tip)))
    if tip not in pa_hooks.checked_commits(text):
        problems.append("its Checked: line must name the tip {}".format(tip))
    verdict = VERDICT_LINE.findall(text)
    if not verdict:
        problems.append("it has no Verdict: line")
    independent = independent_answer(text, need) if ind else None
    if ind and not independent:
        problems.append("it has no {} line".format(
            "Independent (stacked): or Independent (both):" if need.get("joint") == "independence"
            else "Independent: yes or Independent: no"))
    who = REVIEWER_LINE.search(text)
    address = pa.local_id(who.group(1)) if who else None
    task = ctx.task(subject["task"]) or {}
    workers = [w for w in task.get("workers") or [] if isinstance(w, dict)]
    authors = {w.get("address") for w in workers if str(w.get("role") or "").lower() in ("build", "design")}
    since = pa.parse_time(str(need.get("since")))
    fresh = [w for w in workers if w.get("address") == address and str(w.get("role") or "").lower() == "reviewer"
             and pa.parse_time(str(w.get("started"))) is not None and since is not None and pa.parse_time(str(w["started"])) >= since]
    if not address:
        problems.append("it has no Reviewer: line")
    elif address in authors:
        problems.append("its reviewer {} is an author of the task".format(address))
    elif not fresh:
        problems.append("its reviewer {} is not a reviewer of the task started after the rebase".format(address))
    if problems:
        return None, problems
    with open(path, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    line = {"kind": "short-review", "at": now(), "task": subject["task"], "job": subject.get("job"), "repo": ctx.repo,
            "common": rec["common"], "branch": subject["branch"], "tip": tip, "tree": ctx.tree(tip), "file": need["file"],
            "fileSha256": sha, "worker": address, "started": start.group(1), "ended": end.group(1), "seconds": round(t1 - t0, 1),
            "verdict": "pass" if verdict[-1] == "pass" else "must fix", "about": need.get("kind") or "moved",
            "source": "verify" if outside else "queue"}
    if ind:
        line["independent"] = independent.lower() == "yes"
    if mark[0]:
        line.update(standing=True, oldBase=need.get("oldBase"), newBase=need.get("newBase"))
    return line, []


def write_review(ctx, subject, need, line, **extra):
    """Append one reviews.jsonl line and its journal event (under the queue lock: only pa-queue writes the file)."""
    os.makedirs(pa_hooks.content_dir(ctx.directory), exist_ok=True)
    with open(os.path.join(pa_hooks.content_dir(ctx.directory), REVIEWS_FILE), "a") as f:
        f.write(json.dumps(line) + "\n")
    ctx.event("review", subject, file=need["file"], verdict=line["verdict"], started=line["started"], ended=line["ended"],
              seconds=line["seconds"], worker=line["worker"], **extra)


def outside_review(ctx, rec, subject, need, tip):
    """t-176: the short review of a branch not in the queue (rebased outside it), recorded by pa-queue verify once its
    file is valid (R1, R3). (status, text, line): recorded, waiting, problems or the line already recorded for the
    same task, job, common, tip and question (R6)."""
    about = need.get("kind") or "moved"
    have = latest(pa_hooks.review_runs(ctx.directory), lambda r: r.get("task") == subject["task"]
                  and (r.get("job") or None) == (subject.get("job") or None) and r.get("common") == rec["common"]
                  and r.get("tip") == tip and (r.get("about") or "moved") == about)
    if have:
        return "had", None, have
    path = os.path.join(ctx.directory, "evidence", subject["task"], need["file"])
    if not os.path.isfile(path):
        return "waiting", "{}: waiting for its short review ({})".format(subject["task"], need["file"]), None
    line, problems = review_line(ctx, rec, subject, need, tip, path, outside=True)
    if problems:
        return "problems", "{}: {} not recorded: {}".format(subject["task"], need["file"], "; ".join(problems)), None
    write_review(ctx, subject, need, line, outside=True)
    return "recorded", None, line


def review_mark(r):
    """What a reviews.jsonl line answered: (False,) for every review but the rule's stacked one, which carries
    (True, oldBase, newBase): the change of the entry it was stacked on (t-140 R12)."""
    return (True, r.get("oldBase"), r.get("newBase")) if r.get("standing") else (False,)


def independent_answer(text, need):
    """The 'yes'/'no' a review file gives the independence question of need, or None (t-170). One file may answer
    two: the carry review's (r-disjoint-carry, 'Independent (moved):') and the stacked one ('Independent
    (stacked):'), or both at once ('Independent (both):'). A plain 'Independent:' line answers the carry question, and
    the stacked one only when the file has no carry question too: a carry file never passes the stacked check."""
    found = {}
    for label, answer in INDEPENDENT_ANY.findall(text):
        found[label.lower()] = answer
    if need.get("standing"):
        keys = ("stacked", "both") if need.get("joint") == "independence" else ("stacked", "both", "")
    else:
        keys = ("moved", "both", "")
    return next((found[k] for k in keys if k in found), None)


def apart_name(e):
    """The stacked review's own file (t-140 R12), for the entry's last rebase."""
    n = max(1, len(e.get("rebases") or []))
    return "SHORT-REVIEW-{}{}-stacked-{}.md".format(e["task"], "-" + e["job"] if e.get("job") else "", n)


def stale_joint(e, need, have, tip):
    """A stacked need that shares its partner's file (t-170) while a review of the partner was recorded from that
    file at this tip without the stacked answer: the file can no longer answer it, so it is asked apart (R4)."""
    return bool(isinstance(need, dict) and need.get("standing") and need.get("joint")) and any(
        r.get("task") == e["task"] and (r.get("job") or None) == (e.get("job") or None) and r.get("tip") == tip
        and r.get("file") == need.get("file") and not r.get("standing") for r in have)


# ---- printing -----------------------------------------------------------------------------------

def run_text(r):
    if not r:
        return "none"
    word = "passed" if r.get("exit", 0) == 0 and r.get("verdict", "pass") == "pass" else \
        "passed (flaky)" if suite_passed(r) else "failed"
    return "{} ({} to {}, {} s)".format(word, r.get("started"), r.get("ended"), r.get("seconds"))


def valid_approval(e):
    a = e.get("approval")
    return isinstance(a, dict) and not a.get("void")


def card_approval(e):
    """A valid approval that a queue card recorded: it names the content approved (both digests). Only such an
    approval can merge, or start refresh's merge; one naming no content approves nothing and is never voided."""
    a = e.get("approval")
    return valid_approval(e) and all(isinstance(a.get(k), str) and a[k] for k in ("change", "sequence"))


def carry_over(e, n):
    """What the entry's carry-over check still needs (J3b brief and show): none, suite, short review, both, or the
    independence review of r-disjoint-carry; '-' for an entry that is not checking or passed."""
    if n["state"] not in ("checking", "passed"):
        return "-"
    ind = ((e.get("needs") or {}).get("independence") or {}).get("tip") == n["tip"]
    if not n["suite"] and (n.get("carry") or {}).get("eligible") and ind:
        return "independence review"
    suite = not suite_passed(n["suite"])
    review = n["content"] in ("moved", "union") and not (n["review"] and n["review"].get("verdict") == "pass")
    return "suite + short review" if suite and review else "suite" if suite else "short review" if review else "none"


def approval_text(a):
    return "{} ({}){}{}".format(a.get("card"), a.get("option") or "?", ", void: " + str(a["void"]) if a.get("void") else "",
                               ", carried: " + str(a["carried"]) if a.get("carried") else "")


def show_lines(ctx, rec, pairs):
    lines = ["Queue of {} (main {} at {}):".format(rec_repo_name(ctx), rec["main"], short(ctx.tip(rec["main"])))]
    if not pairs:
        lines.append("  empty")
    mergeable, front = [], True
    for i, (e, n) in enumerate(pairs, 1):
        lines.append("{}. {}{} {} on {} (base {}, tip {}): stored {}, now {}{}".format(
            i, e["task"], " " + e["job"] if e.get("job") else "", e["branch"], e.get("onto"), short(e.get("base")), short(n["tip"]),
            e.get("state"), n["state"], " ({})".format(n["why"]) if n["why"] else ""))
        need = (e.get("needs") or {}).get("shortReview")
        lines.append("   content {}; suite {}; short review {}".format(
            n["content"] or "-", run_text(n["suite"]),
            run_text(n["review"]) if n["review"] else ("needed: " + need["file"] if n["content"] in ("moved", "union") and need else "not needed")))
        if n["timing"]:
            lines.append("   bottleneck: {} by {} s".format(n["timing"]["bottleneck"], n["timing"]["by"]))
        lines.append("   carry-over: {}".format(carry_over(e, n)))
        front = front and n["state"] == "passed"
        if e.get("approval"):
            lines.append("   approval: {}{}".format(approval_text(e["approval"]), "; approved and mergeable"
                                                   if front and valid_approval(e) else ""))
        elif e.get("heldApproval"):
            lines.append("   approval held until its doc-only short review passes: {}".format(json.dumps(e["heldApproval"])))
        if front:
            mergeable.append(e["task"])
    lines.append("mergeable: {}".format(", ".join(mergeable) or "none"))
    cards = queue_cards(ctx.directory, rec["common"], "open")
    lines.append("open queue cards: {}".format("; ".join("{} ({})".format(i, ", ".join(x.get("task") for x in c["queue"].get(
        "entries") or [] if isinstance(x, dict))) for i, c in cards) or "none"))
    for l in rec["left"][-5:]:
        lines.append("left: {} ({}, {})".format(l["task"], l.get("why"), l.get("at")))
    for m in rec["merged"][-5:]:
        lines.append("merged: {} at {} ({})".format(m["task"], short(m.get("tip")), m.get("by") or "queue"))
    return lines + ctx.notes


def rec_repo_name(ctx):
    return ctx.repo


# ---- commands -----------------------------------------------------------------------------------

def space(args):
    directory, _agent = pa.space_for_command(args.space)
    return directory


@contextlib.contextmanager
def writing(args):
    directory = space(args)
    refuse_worker(directory)
    with queue_lock(directory):
        ctx = Ctx(directory, args.repo)
        try:
            data = load_queue(directory)
            yield ctx, data, repo_rec(ctx, data)
        finally:
            ctx.close()


def cmd_plan(args):
    with writing(args) as (ctx, data, rec):
        files = sorted(set(args.files))
        dep, branch = None, None
        for e in reversed(rec["entries"]):
            if not same(e, args.task, args.job) and set(e.get("files") or []) & set(files):
                dep, branch = {"task": e["task"], "job": e.get("job")}, e["branch"]
                break
        if dep is None:
            for p in reversed(rec["planned"]):
                if not same(p, args.task, args.job) and set(p.get("files") or []) & set(files):
                    dep = {"task": p["task"], "job": p.get("job")}
                    t = ctx.task(p["task"])
                    tree = task_tree(t, p.get("job")) if t else None
                    if tree:
                        code, b, _ = ctx.s.gate_git(tree, "symbolic-ref", "--short", "-q", "HEAD")
                        branch = b if not code and b else None
                    break
        rec["planned"] = [p for p in rec["planned"] if not same(p, args.task, args.job)]
        rec["planned"].append({"task": args.task, "job": args.job, "files": files, "dependsOn": dep, "at": now()})
        start = branch or ("{}'s branch".format(dep["task"]) if dep else rec["main"])
        ctx.event("plan", {"task": args.task, "job": args.job}, files=files, dependsOn=dep, start=start)
        save(ctx, data, rec)
    print("{}: start from {}{}".format(args.task, start, " (it shares {} with {})".format(
        ", ".join(sorted(set(files))), dep["task"]) if dep else ""))
    return 0


def cmd_add(args):
    with writing(args) as (ctx, data, rec):
        lines = add(ctx, data, rec, args.task, args.job)
    print("\n".join(lines))
    return 0


def add(ctx, data, rec, tid, job):
    sync_main(ctx, rec)
    task = ctx.task(tid)
    if not task:
        raise Refused("no task {} in the ledger".format(tid))
    if any(same(e, tid, job) for e in rec["entries"]):
        raise Refused("{} is already in the queue".format(tid))
    if job and job != "main":
        # t-192 R2: the gate reads each job's own worktree and check files (pa-gate --job); a job that is not exactly
        # one recorded, non-removed job of the task is refused before anything is read (the old refusal, t-052 J3a A5,
        # of a job outside task.worktree is gone)
        try:
            pa_hooks.gate_job(task, job)
        except pa.Problem as e:
            raise Refused(str(e))
    tree = task_tree(task, job)
    pin = pin_in(ctx, rec, tree) if tree else None
    if not pin or not pin.get("commit") or not pin.get("branch"):
        raise Refused("{} has no worktree on a branch of {}".format(tid, ctx.repo))
    tip, branch = pin["commit"], pin["branch"]
    main_tip = ctx.tip(rec["main"])
    if ctx.is_ancestor(tip, main_tip):
        raise Refused("{} at {} is already in {}: nothing to queue".format(tid, short(tip), rec["main"]))
    ok, _pending, why, only_content = gate_now(ctx, task, detail=True, job=job)
    # d-166 (t-052 J3c): a branch a rebase worker put on the last entry, keeping a conflict's both sides, fails the
    # gate's content check until it is queued (the gate compares it against main): add's own decision below must then
    # say union, with no tool rebase in between; any other failure refuses here.
    if not ok and not only_content:
        raise Refused("the gate does not pass now: {}".format(why))
    if not gate_pin(ctx, rec, tid, tip, content_failed=not ok, job=job):
        cfiles = entry_files(ctx, tid, job) or pa_hooks.check_files(job)
        raise Refused("{}'s pin is not the branch tip {} (run pa-gate {}{} again)".format(
            cfiles[2], short(tip), tid, " --job " + job if cfiles[2] != "GATE.json" else ""))
    if pin.get("uncommitted"):
        raise Refused("its worktree has uncommitted tracked changes ({}); commit or drop them first".format(pin["uncommitted"]))
    planned = next((p for p in rec["planned"] if same(p, tid, job)), None)
    dep = planned.get("dependsOn") if planned else None
    if dep and not any(same(e, dep.get("task"), dep.get("job")) for e in rec["entries"]) and \
            not any(same(m, dep.get("task"), dep.get("job")) for m in rec["merged"]):
        raise Refused("it depends on {} (they share planned files), which is not ahead of it in the queue".format(dep.get("task")))
    onto = rec["entries"][-1]["branch"] if rec["entries"] else rec["main"]
    onto_tip = ctx.tip(onto)
    checked = checked_at_add(ctx, rec, task, branch, job)
    entry = {"task": tid, "job": job, "instance": new_instance(), "branch": branch, "worktree": tree, "onto": onto, "dependsOn": dep, "state": "checking",
             "added": now(), "base": upstream(ctx, rec, tip, onto_tip), "tip": tip, "checked": checked,
             "files": sorted(set((planned or {}).get("files") or []) | touched(ctx, checked["base"], checked["commit"])),
             "needs": None, "suite": None, "review": None, "rebases": [], "approval": None}
    if onto != rec["main"]:
        entry["stacked"] = True  # t-140 R12: the person's rule asks a stacked entry for its independence review
    entry["stackedOn"] = below_of(rec["entries"][-1]) if onto != rec["main"] else None  # t-163 R7, R15
    lines = []
    if not ok and entry["base"] != onto_tip:
        raise Refused("the gate does not pass now: {} (a branch whose conflict was kept on both sides joins only from "
                      "the tip of {}: rebase it there first)".format(why, onto))
    if entry["base"] != onto_tip:
        why = may_rebase(ctx, entry, task)
        if why:
            raise Refused("it needs a rebase onto {} and the tool may not rebase it: {}".format(onto, why))
        result = tool_rebase(ctx, entry, onto_tip, onto)
        if result != "done":
            ctx.journal_now("refused", entry, why="conflict rebasing onto {}".format(onto))
            raise Refused("conflict rebasing onto {}{}: it needs a rebase worker onto {}, then the check Rounds asks for, "
                          "then pa-queue add again".format(onto, "" if result == "conflict" else " (it could not be undone: "
                                                           "{} needs a person)".format(tree), onto))
        new = ctx.tip(branch)
        d = decide(ctx, checked, new, onto, onto_tip)
        entry["rebases"][-1].update(to=new, result=d["result"], files=d["files"])
        if d["result"] not in ("clean", "moved", "union"):
            why = ", ".join(d["files"]) or d["why"]
            ctx.journal_now("refused", entry, why="content changed in the rebase: " + why)
            raise Refused("the rebase onto {} changed its content ({}): it needs the R8 check on {}; the branch is kept "
                          "rebased at {}".format(onto, d["why"] or why, why, short(new)))
        entry.update(base=onto_tip, tip=new)
        if d["result"] in ("moved", "union"):
            entry["needs"] = {"shortReview": needs_for(ctx, entry, new, d, checked["base"], onto_tip)}
            lines += handoff_lines(entry, entry["needs"]["shortReview"])
        else:
            ind = independence_need(ctx, rec, entry, new, task, d)
            if ind:
                entry["needs"] = {"independence": ind}
                lines += independence_lines(entry, ind)
        lines.append("{}: rebased onto {} at {}: {} (run pa-gate {} again)".format(tid, onto, short(onto_tip), d["result"], tid))
    else:
        d = decide(ctx, checked, tip, onto, onto_tip)
        if d["result"] not in ("clean", "moved", "union"):
            raise Refused("its content is not the content checked ({})".format(d["why"] or ", ".join(d["files"])))
        if not ok and d["result"] != "union":
            raise Refused("the gate does not pass now: {}".format(why))
        if d["result"] in ("moved", "union"):
            # the rebase worker's resolution, not the tool's: a review started after its commit counts, as the gate's
            # (t-176 R9: a moved branch too; a review recorded outside the queue, by pa-queue verify, counts here)
            since = committed_at(ctx, tip)
            entry["needs"] = {"shortReview": needs_for(ctx, entry, tip, d, checked["base"], onto_tip, since)}
            lines += handoff_lines(entry, entry["needs"]["shortReview"])
    lines += resume_approval(ctx, rec, entry, d)
    rec["entries"].append(entry)
    rec["planned"] = [p for p in rec["planned"] if not same(p, tid, job)]
    ctx.event("add", entry, onto=onto, tip=entry["tip"], position=len(rec["entries"]),
              rebase=entry["rebases"][-1]["result"] if entry["rebases"] else None)
    lines += pair_stacked(ctx, rec)  # t-170 R3: its stacked review is asked with its other checks
    if entry.get("heldApproval"):  # a review written before add counts at once (refresh records it otherwise)
        record_reviews(ctx, rec)
        lines += restore_approvals(ctx, rec)
    save(ctx, data, rec)
    lines.append("{} joined the queue at position {}, on {} (state checking)".format(tid, len(rec["entries"]), onto))
    return lines


def committed_at(ctx, sha):
    ts = pa_hooks.committer_time(ctx.run, ctx.repo, sha)
    return pa_hooks.iso_at(ts) if ts is not None else None


def resume_approval(ctx, rec, entry, d):
    """d-166 (t-052 J3c): the task's last left[] record, a restack conflict whose approval is resumable, for the same
    task, job and checked digests and not used yet: on a union the approval is held for the doc-only short review
    (restore_approvals) and the record is used; on anything else it is not carried, for good."""
    last = latest(rec["left"], lambda l: same(l, entry["task"], entry.get("job")))
    approval = (last or {}).get("approval")
    if not isinstance(approval, dict) or not approval.get("resumable") or last.get("resumed"):
        return []
    checked = {k: entry["checked"].get(k) for k in ("commit", "change", "sequence")}
    if d["result"] != "union" or last.get("checked") != checked:
        last["resumed"] = {"at": now(), "carried": False, "why": "not a conflict kept on both sides ({})".format(d["result"])
                           if d["result"] != "union" else "the checked content differs"}
        return ["{}: its approval ({}) is not carried: only a conflict kept on both sides keeps it (d-166)".format(
            entry["task"], approval.get("card") or "the queue card")]
    kept = {k: v for k, v in approval.items() if k not in ("void", "resumable")}
    entry["heldApproval"] = {"approval": kept, "left": last.get("at"), "file": entry["needs"]["shortReview"]["file"]}
    last["resumed"] = {"at": now(), "carried": True}
    ctx.event("approval-held", entry, card=approval.get("card"), file=entry["heldApproval"]["file"])
    return ["{}: its approval ({}) is held until the doc-only short review {} passes".format(
        entry["task"], approval.get("card") or "the queue card", entry["heldApproval"]["file"])]


def restore_approvals(ctx, rec):
    """An approval held for a doc-only short review comes back once that review, recorded for the entry's tip and
    tree, passed (d-166): carried names the review. A failed review makes the entry fail (derive), which voids it."""
    lines, reviews = [], pa_hooks.review_runs(ctx.directory)
    for e in rec["entries"]:
        held = e.get("heldApproval")
        if not isinstance(held, dict):
            continue
        tip = ctx.tip(e["branch"])
        tree = ctx.tree(tip)
        r = latest(reviews, lambda x: x.get("task") == e["task"] and (x.get("job") or None) == (e.get("job") or None)
                   and x.get("common") == rec["common"] and x.get("tip") == tip and tree and x.get("tree") == tree
                   and x.get("about") == "doc-only")
        if not r or r.get("verdict") != "pass":
            continue
        e["approval"] = dict(held["approval"], carried="doc-only, short review {}".format(r.get("file")))
        e["heldApproval"] = None
        ctx.event("approval-restored", e, card=held["approval"].get("card"), file=r.get("file"), tip=tip)
        lines.append("{}: its approval ({}) is restored: {}".format(e["task"], held["approval"].get("card") or "the queue card",
                                                                   e["approval"]["carried"]))
    return lines


def upstream(ctx, rec, tip, onto_tip):
    """Where the branch's own commits begin, for the tool rebase (RL-J2-3, t-052 J3a A2): the newest old tip an entry
    had before a restack (rebases[].from) that the branch holds and the onto tip no longer does: a task started on an
    entry's branch that was restacked before it joined. Else the merge base, as in J2. The rebase then replays only
    the task's own commits; a wrong choice replays too much (a conflict) or drops one (changed): both fail safe."""
    base = ctx.merge_base(tip, onto_tip)
    best = None
    for e in rec["entries"]:
        for r in e.get("rebases") or []:
            old = r.get("from")
            if not old or old in (base, tip) or not ctx.is_ancestor(old, tip) or ctx.is_ancestor(old, onto_tip):
                continue
            if base and not ctx.is_ancestor(base, old):
                continue
            if best is None or ctx.is_ancestor(best, old):
                best = old
    return best or base


# ---- r-disjoint-carry (d-202): a clean disjoint rebase keeps the suite pass ---------------------------------

def earlier_pass(ctx, e, tip, suites, rebases=None):
    """(run, sha, base): the newest passing reusable suite run on the tree of an earlier tip of the entry with the
    checked content: the checked commit (on the checked base), or a tip an earlier clean rebase made (on that rebase's
    onto tip), of rebases (default: the entry's rebase records). The latest reusable run on a tree decides for it (a
    later failure there is no pass). None if none."""
    c = e.get("checked") or {}
    if rebases is None:
        rebases = [r for r in e.get("rebases") or [] if isinstance(r, dict)]
    tips = [(c.get("commit"), c.get("base"))] + [(r.get("to"), r.get("ontoTip")) for r in rebases[:-1]
                                                 if r.get("result") == "clean"]
    for sha, base in reversed(tips):
        if not sha or sha == tip or not base:
            continue
        tree = ctx.tree(sha)
        run = latest(suites, lambda r: tree and r.get("tree") == tree and r.get("reusable") and r.get("uncommitted") == 0
                     and full_run(r))
        run = with_flake(ctx, run, [(base, sha), (c.get("base"), tip)])  # t-203 R2, R6: the earlier diff and this one
        if suite_passed(run):
            return run, sha, base
    return None


def carry(ctx, rec, e, tip, tree, task, d, suites, reviews):
    """Whether the entry's earlier suite pass counts for its tip (rule r-disjoint-carry, approved d-202): its last
    rebase was clean (every +/- line identical: the same change and sequence digests) and made this tip; the task is
    not high tier; an earlier passing suite of the same content exists; no file the change touches differs between
    its checked base (and that suite's base) and its base now; and a short review recorded for this tip and tree says
    'Independent: yes' with Verdict pass. A squash that kept the tip's content is read through (unsquashed): its
    rebase, suite and review are those of the tip it replaced. {ok, eligible (all but the review hold), why, suite,
    from, fromBase, review}."""
    def no(why):
        return {"ok": False, "eligible": False, "why": why, "suite": None, "review": None}
    if str((task or {}).get("tier") or "normal").lower() == "high":
        return no("a high-tier change always gets the suite")
    if d.get("result") != "clean":
        return no("its rebase was not clean")
    was, rebases = unsquashed(ctx, e, tip)
    if not rebases or rebases[-1].get("to") != was or rebases[-1].get("result") != "clean":
        return no("no clean rebase made its tip")
    found = earlier_pass(ctx, e, was, suites, rebases)
    if not found:
        return no("no earlier passing suite of the same content")
    run, at, at_base = found
    c, new_base = e.get("checked") or {}, e.get("base")
    files = changed_files(ctx, c.get("base"), c.get("commit")) if c.get("base") and c.get("commit") else None
    under = [changed_files(ctx, c.get("base"), new_base), changed_files(ctx, at_base, new_base)] if files and new_base else [None]
    if not files or not new_base or not ctx.tree(new_base) or not ctx.tree(at_base) or any(u is None for u in under):
        return no("the files of the change, or of what moved under it, cannot be read")
    shared = sorted(files & (under[0] | under[1]))
    if shared:
        return no("a file of the change changed under it since its check: " + ", ".join(shared[:5]))
    r = latest(reviews, lambda x: x.get("task") == e["task"] and (x.get("job") or None) == (e.get("job") or None)
               and x.get("common") == rec["common"] and x.get("tip") in (tip, was) and tree and x.get("tree") == tree
               and x.get("about") == "independent" and not x.get("standing"))
    out = {"ok": False, "eligible": True, "suite": run, "from": at, "fromBase": at_base, "review": r}
    if not r:
        return dict(out, why="waiting for its independence review (r-disjoint-carry)")
    if r.get("verdict") != "pass" or r.get("independent") is not True:
        return dict(out, eligible=False, why="its independence review did not say 'Independent: yes' with Verdict pass")
    return dict(out, ok=True, why="")


def independence_need(ctx, rec, e, tip, task, d):
    """After a tool rebase that was clean: the independence review's need when every other condition of
    r-disjoint-carry holds (else None: the suite runs as before)."""
    c = carry(ctx, rec, e, tip, ctx.tree(tip), task, d, pa_hooks.suite_runs(ctx.directory), [])
    if not c.get("eligible"):
        return None
    n = max(1, len(e.get("rebases") or []))
    return {"tip": tip, "tree": ctx.tree(tip), "file": "SHORT-REVIEW-{}{}-{}.md".format(e["task"], "-" + e["job"] if e.get("job") else "", n),
            "since": now(), "kind": "independent", "suiteTip": c["from"], "suiteTree": c["suite"].get("tree"),
            "oldBase": c["fromBase"], "newBase": e.get("base")}


def independence_lines(entry, need):
    t = entry["task"]
    return ["{}: a short review of independence is needed (r-disjoint-carry: its suite passed on tree {} before this clean "
            "rebase; no second suite run when the review says 'Independent: yes'): a fresh reviewer writes evidence/{}/{}".format(
                t, short(need.get("suiteTree")), t, need["file"]),
            "  the change: git diff {} {}; what moved under it since that suite: git diff {} {}".format(
                need.get("newBase"), need["tip"], need.get("oldBase"), need.get("newBase")),
            "  question: " + IND_QUESTION + "; then 'Verdict: pass' or 'Verdict: must fix (<n>)'.",
            "  the file has the lines Start: <UTC time>, End: <UTC time>, Reviewer: <its address>, Independent: yes|no, "
            "Checked: {}, and its Verdict: line".format(need["tip"])]


def with_dependents(rec, entry):
    """entry and every entry whose dependsOn (pa-queue plan) leads to it: they leave together (Q-B, Q-J3-8)."""
    out, changed = [entry], True
    while changed:
        changed = False
        for other in rec["entries"]:
            dep = other.get("dependsOn") or {}
            if other not in out and any(same(x, dep.get("task"), dep.get("job")) for x in out):
                out.append(other)
                changed = True
    return out


def cmd_show(args):
    directory = space(args)
    data = load_queue(directory)
    repos = [os.path.realpath(args.repo)] if args.repo else sorted(data["repos"])
    shown, text = [], []
    for repo in repos:
        rec = data["repos"].get(repo)
        ctx = Ctx(directory, repo)
        try:
            if not isinstance(rec, dict):
                text.append("Queue of {}: empty".format(repo))
                shown.append({"repo": repo, "entries": [], "left": [], "merged": []})
                continue
            pairs = derive(ctx, rec)
            text += show_lines(ctx, rec, pairs)
            shown.append({"repo": repo, "main": rec["main"], "mainAt": rec.get("mainAt"),
                          "entries": [dict(e, now=n) for e, n in pairs], "left": rec["left"], "merged": rec["merged"]})
        finally:
            ctx.close()
    if args.json:
        print(json.dumps(shown[0] if args.repo else shown, indent=2, default=str))
    else:
        print("\n".join(text) if text else "No queue in this space.")
    return 0


def cmd_out(args):
    with writing(args) as (ctx, data, rec):
        entry = next((e for e in rec["entries"] if same(e, args.task, args.job)), None)
        if not entry:
            raise Refused("{} is not in the queue".format(args.task))
        i = rec["entries"].index(entry)
        out = with_dependents(rec, entry)  # t-052 J3a A4 (D-J2-7, Q-J3-8): as a failure does
        for o in out:
            leave(ctx, rec, o, "taken out: " + args.why if o is entry else "built on {}, which was taken out".format(args.task))
            rec["planned"] = [p for p in rec["planned"] if not same(p, o["task"], o.get("job"))]
        behind = rec["entries"][i:]
        for e in behind:
            set_state(ctx, e, "invalidated", "{} was taken out".format(args.task))
        save(ctx, data, rec)
    print("{} left the queue{}; {} behind it invalidated: run pa-queue restack".format(
        args.task, "" if len(out) == 1 else " with " + ", ".join(o["task"] for o in out[1:]), len(behind)))
    return 0


def cmd_restack(args):
    if args.dry_run:
        directory = space(args)
        ctx = Ctx(directory, args.repo)
        try:
            data = load_queue(directory)
            rec = data["repos"].get(ctx.repo)
            lines = restack(ctx, data, rec, dry=True)[0] if isinstance(rec, dict) else []
        finally:
            ctx.close()
        print("\n".join(lines) if lines else "nothing to restack")
        return 0
    with writing(args) as (ctx, data, rec):
        sync_main(ctx, rec)
        lines, stop = restack(ctx, data, rec)
        lines += pair_stacked(ctx, rec)  # t-170 R3
        save(ctx, data, rec)
    print("\n".join(lines) if lines else "nothing to restack")
    if stop:
        print("pa-queue: restack stopped: " + stop, file=sys.stderr)
        return 1
    return 0


def cmd_verify(args):
    status, need = None, None
    with writing(args) as (ctx, data, rec):
        entry = next((e for e in rec["entries"] if same(e, args.task, args.job)), None)
        if entry:
            tip, onto = ctx.tip(entry["branch"]), entry["onto"]
            d = decide(ctx, entry["checked"], tip, onto, ctx.tip(onto), entry["task"])
            if tip != entry.get("tip"):
                entry["rebases"].append({"at": now(), "from": entry.get("tip"), "to": tip, "onto": onto, "ontoTip": ctx.tip(onto),
                                         "result": d["result"], "files": d["files"]})
                if d["result"] in ("clean", "moved", "union"):
                    entry.update(tip=tip, base=ctx.tip(onto))
                    entry["needs"] = {"shortReview": needs_for(ctx, entry, tip, d, entry["checked"]["base"], ctx.tip(onto))} \
                        if d["result"] in ("moved", "union") else None
            need = (entry.get("needs") or {}).get("shortReview")
            subject = entry
        else:
            task = ctx.task(args.task)
            if not task:
                raise Refused("no task {} in the ledger".format(args.task))
            tree = task_tree(task, args.job)
            pin = pin_in(ctx, rec, tree) if tree else None
            if not pin or not pin.get("commit"):
                raise Refused("{} has no worktree on a branch of {}".format(args.task, ctx.repo))
            last = rec["entries"][-1]["branch"] if rec["entries"] else rec["main"]
            tip = pin["commit"]
            checked = checked_at_add(ctx, rec, task, pin.get("branch"), args.job)
            subject = {"task": args.task, "job": args.job, "branch": pin.get("branch"), "rebases": []}
            # t-176 R2: decided against the branch the gate compares on (checked_at_add's onto), so a short review
            # recorded here is the one the gate reads. A branch put on the queue's last entry by hand is decided
            # against that entry as before: the gate compares it against main, so nothing recorded here could count;
            # the queue records its review after add (DECISIONS D1).
            onto = pa_hooks.content_onto(ctx.directory, task["id"], rec["common"], pin.get("branch"), ctx.run, ctx.repo,
                                         checked["commit"], args.job) or rec["main"]
            gate_onto = not (last != onto and ctx.tip(last) and ctx.merge_base(tip, ctx.tip(last)) == ctx.tip(last))
            onto = onto if gate_onto else last
            d = decide(ctx, checked, tip, onto, ctx.tip(onto))
            if d["result"] in ("moved", "union"):
                need = needs_for(ctx, subject, tip, d, checked["base"], ctx.tip(onto),
                                 since=committed_at(ctx, tip) if gate_onto else None)
                if gate_onto:
                    status = outside_review(ctx, rec, subject, need, tip) + (last != onto,)
        ctx.event("verify", subject, tip=tip, onto=onto, result=d["result"], files=d["files"])
        save(ctx, data, rec)
    print("{} at {} on {}: {}{}".format(args.task, short(tip), onto, d["result"],
                                       " ({})".format(d["why"] or ", ".join(d["files"])) if d["result"] not in ("clean",) else ""))
    if d["result"] in ("moved", "union") and need:
        print("\n".join(handoff_lines(subject, need)))
    if status:
        return outside_lines(args.task, need, last, *status)
    return 0 if d["result"] in ("clean", "moved", "union") else 1


def outside_lines(tid, need, last, state, text, line, rebase):
    """What verify says of an outside short review (t-176 R4, R5): 0 when recorded with a pass or still waiting."""
    if rebase:
        print("{}: add will rebase it onto {} (a new short review is asked then)".format(tid, last))
    if text:
        print(text)
        return 0 if state == "waiting" else 1
    if line.get("verdict") != "pass":
        print("{}: short review {} must fix: the branch needs the R8 check (a check worker and pa-full-suite)".format(
            tid, line.get("file") or need["file"]))
        return 1
    print("{}: short review {} recorded (pass); run pa-gate {}, then pa-queue add".format(tid, line.get("file") or need["file"], tid))
    return 0


def cmd_refresh(args):
    with writing(args) as (ctx, data, rec):
        sync_main(ctx, rec)
        void_standing(ctx, rec)  # t-140 R11 (5): refresh never merges on the rule
        record_reviews(ctx, rec)
        restored = restore_approvals(ctx, rec)
        restored += apply_cards(ctx, rec)  # approvals are recorded even with --no-merge; merging is what it skips
        pairs = derive(ctx, rec)
        first = None
        for e, n in pairs:
            if first is None and n["state"] in ("failed", "changed"):
                first = (e, n)
                continue
            if first is None:
                set_state(ctx, e, n["state"], n["why"])
                e["suite"] = dict(span(n["suite"]), tree=n["suite"].get("tree"), exit=n["suite"].get("exit"), worker=n["suite"].get("worker"),
                                  **({"carried": n["suite"]["carried"]} if n["suite"].get("carried") else {}),
                                  **({"flake": flake_record(n["suite"])} if flake_record(n["suite"]) else {})) if n["suite"] else None
                e["review"] = dict(span(n["review"]), tip=n["review"].get("tip"), verdict=n["review"].get("verdict"),
                                   worker=n["review"].get("worker"), file=n["review"].get("file")) if n["review"] else None
                if n["timing"] and e.get("timed") != n["tip"]:
                    e["timed"] = n["tip"]
                    ctx.event("timing", e, timing=n["timing"], tip=n["tip"])
        lines = restored
        if first:
            e, n = first
            set_state(ctx, e, "failed", n["why"])
            out = with_dependents(rec, e)
            i = rec["entries"].index(e)
            for o in out:
                leave(ctx, rec, o, n["why"] if o is e else "built on {}, which failed".format(e["task"]))
            for later in rec["entries"][i:]:
                set_state(ctx, later, "invalidated", "{} failed".format(e["task"]))
            lines.append("{} failed ({}) and left the queue{}".format(e["task"], n["why"], "" if len(out) == 1 else
                                                                      " with " + ", ".join(o["task"] for o in out[1:])))
        more, stop = restack(ctx, data, rec)
        lines += more + pair_stacked(ctx, rec)  # t-170 R3
        save(ctx, data, rec)
        if not args.no_merge and any(card_approval(e) for e in rec["entries"]):
            # Wanted 1 (Q-J3-3): an approved entry merges the moment it passed and every entry ahead merged
            try:
                lines += merge_run(ctx, data, rec)
            except Refused as r:  # t-109 RL-1: a busy push lock; refresh's own work is saved and still printed
                lines += r.lines + ["merge skipped: {}".format(r)]  # t-146 RL-146-1: a card answered since refresh began
        lines += ["{}. {}: {}".format(i, e["task"], e.get("state")) for i, e in enumerate(rec["entries"], 1)] + ctx.notes
        lines.append("pa-queue show --repo {} reads every state now".format(ctx.repo))
    print("\n".join(lines))
    if stop:
        print("pa-queue: restack stopped: " + stop, file=sys.stderr)
        return 1
    return 0


# ---- the queue card (R10) ------------------------------------------------------------------------

def card_number(name):
    m = re.match(r"^d-queue-(\d+)\.json$", name)
    return int(m.group(1)) if m else None


def queue_cards(directory, common, status=None):
    """[(id, card)] of the queue cards in decisions/ for the repository whose common dir is common, in number order."""
    folder = os.path.join(directory, "decisions")
    out = []
    for name in sorted(os.listdir(folder), key=lambda x: (card_number(x) or 0, x)) if os.path.isdir(folder) else []:
        if card_number(name) is None:
            continue
        card = pa.read_json_safe(os.path.join(folder, name))
        if not isinstance(card, dict) or card.get("kind") != "queue":
            continue
        q = card.get("queue")
        if not isinstance(q, dict) or q.get("common") != common or (status and card.get("status") != status):
            continue
        out.append((name[:-5], card))
    return out


def next_card_id(directory):
    n = 1
    while any(os.path.lexists(os.path.join(directory, sub, "d-queue-{}.json".format(n))) for sub in ("decisions", pa.ARCHIVE)):
        n += 1
    return "d-queue-{}".format(n)


def names(text, tid):
    return re.search(r"(?<![A-Za-z0-9_-])" + re.escape(tid) + r"(?![A-Za-z0-9_-])", text or "") is not None


def label(e):
    return e["task"] + (" " + e["job"] if e.get("job") else "")


def ready_for_card(ctx, rec, e, n):
    """AC10.1 (with spec-amendment's note): on its onto tip, its content the checked one (clean, moved or union), the
    gate passing now and GATE.json pinning its tip; `passed` is not needed (the person answers while suites run)."""
    if n["state"] not in ("checking", "passed") or n["content"] not in ("clean", "moved", "union"):
        return False
    task = ctx.task(e["task"])
    return bool(task) and gate_now(ctx, task, job=e.get("job"))[0] and gate_pin(ctx, rec, e["task"], n["tip"], job=e.get("job"))


def cmd_card(args):
    most = CARD_MAX if args.max is None else args.max
    if not 1 <= most <= CARD_MAX:
        raise Refused("--max must be 1 to {} (the entries one queue card lists): got {}".format(CARD_MAX, most))
    with writing(args) as (ctx, data, rec):
        sync_main(ctx, rec)
        void_standing(ctx, rec)
        pairs = derive(ctx, rec)
        # t-109 N-3: an open card holds the entry instance it lists (only that one can it approve, D-J3b-10)
        listed = {(x.get("task"), x.get("job") or None, x.get("instance")) for _i, c in queue_cards(ctx.directory, rec["common"], "open")
                  for x in c["queue"].get("entries") or [] if isinstance(x, dict) and isinstance(x.get("instance"), str) and x["instance"]}
        chosen = []
        for e, n in pairs:
            # t-109 N-2: only a card's approval (with its digests) can merge, so only it holds the entry off a card
            held = card_approval(e) or e.get("heldApproval") or (e["task"], e.get("job") or None, e.get("instance")) in listed
            if held and not chosen:
                continue  # ahead: approved, or on an open card (Q-J3-2)
            if held or len(chosen) == most or not ready_for_card(ctx, rec, e, n):
                break
            chosen.append((e, n))
        if not chosen:
            raise Refused("no entry is ready for a queue card: the front of the queue is approved, on an open card, or not "
                          "ready (pa-queue show says why)")
        missing = [e["task"] for e, _n in chosen if not names(args.limits, e["task"])]
        if missing:
            raise Refused("--limits must name each listed task, with its Recorded limits or 'none' (AC10.3): {} {} not named".format(
                ", ".join(missing), "is" if len(missing) == 1 else "are"))
        cid = next_card_id(ctx.directory)
        main_tip = ctx.tip(rec["main"])
        entries = []
        context = ["Main {} of {} is at {}. In merge order, each stacked on the one ahead; an entry merges only after every "
                   "entry ahead of it merged:".format(rec["main"], ctx.repo, short(main_tip))]
        reviews = []  # t-192 round 3 (RL1): the card's evidence, each entry's own review file
        for i, (e, n) in enumerate(chosen, 1):
            c = e["checked"]
            entries.append({"task": e["task"], "job": e.get("job"), "branch": e["branch"], "tip": n["tip"], "onto": e["onto"],
                            "base": e["base"], "change": c["change"], "sequence": c["sequence"], "commit": c["commit"],
                            "verify": c.get("verify"), "review": c.get("review"), "state": n["state"], "added": e.get("added"),
                            "instance": instance_of(e)})
            cfiles = entry_files(ctx, e["task"], e.get("job")) or pa_hooks.check_files(None)
            if cfiles[1] not in reviews:
                reviews.append(cfiles[1])
            context.append("{}. {} {} on {}: tip {}, content {} (as checked at {}: {} {}, {} {}), state {}{}; "
                           "evidence/{}/".format(i, label(e), e["branch"], e["onto"], short(n["tip"]), n["content"], short(c["commit"]),
                                                 cfiles[0], short(c.get("verify")), cfiles[1], short(c.get("review")), n["state"],
                                                 " ({})".format(n["why"]) if n["why"] else "", e["task"]))
        pushing = pa_push.queue_card_push(ctx.directory, ctx.repo)  # t-140 R1: None where pushing is not set up
        context.append("At merge time pa-queue merge reads again, for each: the content is the one checked, every rebase "
                       "since was clean (or moved or union with its short review), the gate passes at its tip, and its own "
                       "suite passed on its tree. " + (pushing["contextLine"] if pushing else "Nothing is pushed: the push card follows."))
        context.append(args.limits.strip())
        text = "\n".join(context)
        if len(text) > pa_hooks.CONTEXT_MAX:  # t-109 MF-1, AC10.3: a Recorded limit is never cut from the card
            raise Refused("the card's facts and --limits come to {} characters, over the card's {}: list fewer entries "
                          "(--max N, now {}) or shorten the limits: name each limit by its id in one line and point at a "
                          "file for the detail; no limit is cut".format(len(text), pa_hooks.CONTEXT_MAX, len(chosen)))
        tasks = [label(e) for e, _n in chosen]
        main = rec["main"]
        if pushing:
            detail = lambda names: ("Merges {} into local {} in order, then pushes {} to {} as a fast-forward of exactly those "
                                    "commits. No force.").format(", ".join(names), main, main, pushing["url"])
            options = [{"label": ALL + pushing["suffix"], "detail": detail(tasks), "count": len(tasks)}]
            options += [{"label": "Merge up to " + tasks[k - 1] + pushing["suffix"], "detail": detail(tasks[:k]), "count": k}
                        for k in range(len(tasks) - 1, 0, -1)]
            options.append({"label": NOT_NOW, "detail": "Nothing merges or is pushed.", "count": 0})
            question = "Merge {} queued change{} into {} of {}, in order, and push {}?".format(
                len(tasks), "" if len(tasks) == 1 else "s", main, os.path.basename(ctx.repo), main)
        else:
            options = [{"label": ALL, "detail": ", ".join(tasks), "count": len(tasks)}]
            options += [{"label": "Merge up to " + tasks[k - 1], "detail": ", ".join(tasks[:k]), "count": k} for k in range(len(tasks) - 1, 0, -1)]
            options.append({"label": NOT_NOW, "detail": "Nothing merges.", "count": 0})
            question = "Merge {} queued change{} into {} of {}, in order?".format(len(tasks), "" if len(tasks) == 1 else "s",
                                                                              main, os.path.basename(ctx.repo))
        card = {"id": cid, "task": chosen[0][0]["task"], "kind": "queue", "question": question,
                "context": text, "options": options,
                "evidence": reviews, "recommendation": options[0]["label"], "status": "open", "answer": None, "note": None,
                "created": now(), "answered": None,
                "queue": {"version": 1, "repo": ctx.repo, "common": rec["common"], "mainBefore": main_tip, "entries": entries}}
        if pushing:
            card["queue"].update(pushing["fields"])
        pa.put_card(ctx.directory, cid, card)
        ctx.event("card", chosen[0][0], card=cid, entries=[{"task": e["task"], "job": e.get("job")} for e, _n in chosen])
        save(ctx, data, rec)
    print("{} opened: {} ({})".format(cid, card["question"], ", ".join(tasks)))
    return 0


def approval_for(cid, card, e):
    """The approval a queue card's answer records for entry e (apply_cards; the push tool's dry run, t-140 R2)."""
    c = e.get("checked") or {}
    return {"card": cid, "answeredAt": card.get("answered"), "answeredBy": card.get("answeredBy") or "person, in the panel",
            "option": card.get("answer"), "commit": c.get("commit"), "change": c.get("change"), "sequence": c.get("sequence"),
            "added": e.get("added"), "instance": e.get("instance"), "void": None}


def listed_entry(rec, x):
    """The queue entry a card's listed entry x still names (task, job, instance id, when it joined, the checked digests),
    or (None, why not)."""
    e = next((e for e in rec["entries"] if same(e, x.get("task"), x.get("job"))), None)
    c = (e or {}).get("checked") or {}
    same_instance = e is not None and isinstance(x.get("instance"), str) and bool(x["instance"]) and x["instance"] == e.get("instance")
    if e is None or not same_instance or (x.get("added"), x.get("commit"), x.get("change"), x.get("sequence")) != (
            e.get("added"), c.get("commit"), c.get("change"), c.get("sequence")):
        return None, "{}: {}".format(x.get("task"), "no longer queued" if e is None else
                                     "not the entry the card asked about (it left and joined again, or its check changed)")
    return e, None


def apply_cards(ctx, rec):
    """R9 (1), AC9.2, AC10.5: every answered queue card of this repository not applied yet records its approvals, once.
    Merge all in order / Merge up to X approve that prefix of the card's entries, each only while it is the same entry
    the card asked about (task, job, its instance id, when it joined, the checked digests); the first that is not ends
    the prefix. The instance id (D-J3b-10) is what tells a task that left and joined again from the one listed, even
    within the same second; a card or an entry without one approves nothing.
    Not now approves nothing; Other is left alone (no tool acts on the person's own words)."""
    lines, applied = [], rec.setdefault("applied", [])
    for cid, card in queue_cards(ctx.directory, rec["common"]):
        q = card["queue"]
        if cid in applied or q.get("applied") or card.get("status") != "answered" or pa.is_other(card):
            continue
        option = next((o for o in card.get("options") or [] if isinstance(o, dict) and o.get("label") == card.get("answer")), None)
        listed = [x for x in q.get("entries") or [] if isinstance(x, dict)]
        k = option.get("count") if option and isinstance(option.get("count"), int) and option.get("label") != NOT_NOW else 0
        approved, skipped = [], []
        for x in listed[:max(0, min(k, len(listed)))]:
            e, why = listed_entry(rec, x)
            if e is None:
                skipped.append(why)
                break
            e["approval"] = approval_for(cid, card, e)
            approved.append({"task": e["task"], "job": e.get("job")})
            ctx.event("approve", e, card=cid, option=card.get("answer"))
        q["applied"] = {"at": now(), "approved": approved, "skipped": skipped}
        applied.append(cid)
        pa.put_card(ctx.directory, cid, card)
        lines.append("{} ({}): approved {}{}".format(cid, card.get("answer"), ", ".join(a["task"] for a in approved) or "nothing",
                                                     "; not approved: " + "; ".join(skipped) if skipped else ""))
    return lines


# ---- the merge (R9, R11, R20) ---------------------------------------------------------------------

def after(record_at, approval):
    a, r = pa.parse_time(str(approval.get("answeredAt") or "")), pa.parse_time(str(record_at or ""))
    return a is None or r is None or r >= a


def main_checkout(ctx, rec, expected):
    """R9 (6): the main checkout is on main with no tracked change, local main is where the run expects, and no local
    setting can run a program (pa_push.main_settings_refusal, C7b's keys)."""
    code, head, _ = ctx.s.git(ctx.repo, ["symbolic-ref", "-q", "HEAD"])
    head = head.strip() if not code else ""
    if head != "refs/heads/" + rec["main"]:
        return "the main checkout {} is not on {} (it is on {})".format(ctx.repo, rec["main"], head[len("refs/heads/"):] or "a detached HEAD")
    changed = pa_push.tracked_changes(ctx.s, ctx.repo)
    if changed is None or changed:
        return "the main checkout {} has uncommitted tracked changes ({})".format(
            ctx.repo, "cannot be read" if changed is None else pa_hooks.clean(changed[0])[:80])
    if ctx.tip(rec["main"]) != expected:
        return "local {} moved during the run (at {}, expected {})".format(rec["main"], short(ctx.tip(rec["main"])), short(expected))
    why = pa_push.main_settings_refusal(ctx.s, ctx.repo)
    return "the main checkout: " + why if why else None


def merge_check(ctx, rec, e, main_tip, suites, reviews, onto=None, expected=None, gate_due=False):
    """R9 (1)-(6) for the entry at the front, read from git and the files now: (why it may not merge or None, whether
    the approval is void for it, the suite run that passed). onto and expected (t-140 R2, the push tool's dry run of a
    queue card): the entry is read as if the entries ahead of it had merged: main_tip is the tip of the entry ahead,
    onto its branch (the one the entry sits on now), and expected where local main really is (R9 (6)). gate_due (the
    dry run of a squash the run takes first, which writes GATE.json at its tip): the gate read now stands for
    GATE.json."""
    onto = onto or rec["main"]
    a = e.get("approval")
    if not isinstance(a, dict):
        return "not approved: no answered queue card approves it", False, None
    if a.get("void"):
        return "its approval is void ({}): open a new card".format(a["void"]), False, None
    if not card_approval(e):
        return "not approved: its approval names no content (only a queue card's answer approves)", False, None
    c = e.get("checked") or {}
    # (1) the approval is for the record the queue holds
    if (a.get("change"), a.get("sequence")) != (c.get("change"), c.get("sequence")):
        return "content changed: the approval was for other content than the record the queue holds", True, None
    # (3) no commit after the check, and every rebase since the approval clean (or moved/union, with its review)
    tip = ctx.tip(e["branch"])
    if not tip or tip != e.get("tip"):
        return "a commit after the check: {} is at {}, the queue recorded {}".format(e["branch"], short(tip), short(e.get("tip"))), True, None
    bad = [r for r in e.get("rebases") or [] if isinstance(r, dict) and after(r.get("at"), a)
           and r.get("result") not in ("clean", "moved", "union", "squash")]
    if bad:
        return "a rebase that was not clean ({}, at {})".format(bad[-1].get("result"), bad[-1].get("at")), True, None
    # (3) its onto is main (the entries ahead merged) and it sits on the commit main is at
    if e.get("onto") != onto:
        return "not on {} yet: it is stacked on {}, which merges first".format(rec["main"], e.get("onto")), False, None
    if ctx.merge_base(tip, main_tip) != main_tip:
        return "it does not sit on {} at {}: pa-queue restack".format(rec["main"], short(main_tip)), False, None
    # (1)-(2) its content now is the one checked, and the checks saw it
    d = decide(ctx, c, tip, onto, main_tip, e["task"])
    if d["result"] not in ("clean", "moved", "union"):
        return "content changed: " + (d["why"] or ", ".join(d["files"])), True, None
    task = ctx.task(e["task"])
    if not task:
        return "the task is not in the ledger", False, None
    try:
        gate = pa_hooks.evaluate_gate(ctx.directory, task, "review", runner=ctx.s.gate_git, cache=ctx.s.cache, job=e.get("job"))
    except pa.Problem as err:  # t-192 R2: its job is no longer a usable recorded job
        return "the gate fails now: " + str(err), False, None
    content = [x for x in gate.get("content") or [] if isinstance(x, dict) and x.get("common") == rec["common"]]
    seen = content[0] if len(content) == 1 else {}
    if seen.get("checked") != c.get("commit") or seen.get("error"):
        return "the checks did not see this content: the gate compares {} (the queue holds the checked {})".format(
            short(seen.get("checked")), short(c.get("commit"))), True, None
    if not seen.get("same") and not seen.get("shortReview"):
        if d["result"] in ("moved", "union"):
            return "its short review has not passed yet", False, None
        return "the checks did not see this content: the gate says it differs from the checked {}".format(short(c.get("commit"))), True, None
    # (4) the worktree at the tip and clean, the gate passing on every pin now (RL-J3c-2), GATE.json pinning the tip
    pin = pin_in(ctx, rec, e.get("worktree")) if e.get("worktree") else None
    if not pin or pin.get("commit") != tip:
        return "its worktree is not at its tip {}".format(short(tip)), False, None
    if pin.get("uncommitted"):
        return "its worktree has uncommitted tracked changes ({})".format(pin["uncommitted"]), False, None
    if not gate["passed"]:
        return "the gate fails now: " + "; ".join("{} ({})".format(x["check"], x.get("why")) for x in gate["checks"] if not x["ok"]), False, None
    if not (pins(gate, rec, tip) if gate_due else gate_pin(ctx, rec, e["task"], tip, job=e.get("job"))):
        cfiles = entry_files(ctx, e["task"], e.get("job")) or pa_hooks.check_files(e.get("job"))
        return "{} does not pin its tip {}: pa-gate {}{} again".format(cfiles[2], short(tip), e["task"], " --job " + e["job"]
                                                                       if cfiles[2] != "GATE.json" else ""), False, None
    # (5) passed: its own suite on its tip tree, or the carried pass of r-disjoint-carry (d-202)
    tree = ctx.tree(tip)
    s = latest(suites, lambda r: tree and r.get("tree") == tree and r.get("uncommitted") == 0 and r.get("reusable")
               and full_run(r))
    s = with_flake(ctx, s, [(c.get("base"), tip)])  # t-203 R2, R6
    if flake_wait(s):  # R8: a wait (never "not passed: the full suite exited", so it neither voids nor stops)
        return "not passed yet: the full suite failed only in listed flakes; waiting for re-runs: " + s["flake"]["why"], False, None
    if s and not suite_passed(s):
        return "not passed: the full suite exited {} on its tree{}".format(
            s.get("exit"), "; no flake pass: " + s["flake"]["why"] if (s.get("flake") or {}).get("why") else ""), False, None
    if not s:
        k = carry(ctx, rec, e, tip, tree, task, d, suites, reviews) if d["result"] == "clean" else {"ok": False, "why": ""}
        if not k["ok"]:
            return "not passed: no passing suite on its tree {} yet{}".format(short(tree), " ({})".format(k["why"]) if k.get("why") else ""), False, None
        s = carried_run(k)
    # (6) the main checkout
    why = main_checkout(ctx, rec, main_tip if expected is None else expected)
    if why:
        return why, False, None
    return None, False, s


def ff_merge(ctx, rec, e, tip):
    """R11: git merge --ff-only of tip in the main checkout, through the push tool's runner (an empty hooks folder,
    fsmonitor off, no GIT_*); local main must then be tip. None, or why it did not."""
    code, out, err = ctx.s.git(ctx.repo, ["merge", "--ff-only", "--no-edit", "--no-autostash", tip], MERGE_TIMEOUT)
    if code or ctx.tip(rec["main"]) != tip:
        return "git merge --ff-only {} did not fast-forward {} ({})".format(short(tip), rec["main"], pa_hooks.clean(err or out).strip()[-200:] or "exit {}".format(code))
    return None


def commit_file(ctx, e):
    """The task's message source for its merge commit: COMMIT.md (COMMIT-<job>.md for a job) in its evidence."""
    cfiles = entry_files(ctx, e["task"], e.get("job"))
    gate = cfiles[2] if cfiles else "GATE.json"
    return "COMMIT" + gate[len("GATE"):-len(".json")] + ".md"


def squash_plan(ctx, e, main_tip):
    """What squash does to e on main_tip, read now: (why it refuses or None, the message, e's own commits, whether the
    branch is rewritten). One commit on main_tip whose message is the task's already is kept as it is."""
    tip, name = e["tip"], commit_file(ctx, e)
    try:
        with open(os.path.join(ctx.directory, "evidence", e["task"], name), encoding="utf-8") as f:
            message = f.read().strip()
    except (OSError, ValueError):
        message = ""
    if not message:
        return "no commit message: {} is missing or empty in the evidence of {}".format(name, e["task"]), "", [], False
    own = (ctx.out("rev-list", "--reverse", main_tip + ".." + tip) or "").split()
    if not own:
        return "{} has no commit of its own on {}".format(e["branch"], short(main_tip)), message, [], False
    keep = len(own) == 1 and ctx.out("rev-parse", tip + "^") == main_tip and \
        (ctx.out("log", "-1", "--format=%B", tip) or "").strip() == message
    return None, message, own, not keep


def squash(ctx, data, rec, e, main_tip):
    """Before the fast-forward of e (R9 held at its tip T, on main_tip): its branch becomes one commit on main_tip with
    T's tree and the task's commit message (squash_plan). T's content record is stored (source squash, naming the new
    commit) and the squash recorded like a rebase (in place of an earlier squash of T that never moved the branch)
    before the branch moves (update-ref from T only); then the entry takes the new tip and the gate runs again. (why
    it did not, whether e's tip changed)."""
    why, message, own, rewrite = squash_plan(ctx, e, main_tip)
    if why or not rewrite:
        return why, False
    tip = e["tip"]
    tree = ctx.tree(tip)
    who = (ctx.out("log", "-1", "--format=%an%x00%ae", own[0]) or "").split("\x00")
    if not tree or len(who) != 2 or not all(who):
        return "the tree or author of {} cannot be read".format(short(tip)), False
    code, new, err = ctx.s.git(ctx.repo, ["-c", "user.name=" + who[0], "-c", "user.email=" + who[1],
                                          "commit-tree", tree, "-p", main_tip, "-m", message])
    new = new.strip()
    if code or not pa_push.HEX.match(new):
        return "git commit-tree did not make the squash of {} ({})".format(short(tip), pa_hooks.clean(err).strip()[-200:]), False
    if ctx.tree(new) != tree:
        return "the squash {} does not have the tree of {}".format(short(new), short(tip)), False
    record = pa_hooks.content_record(ctx.run, ctx.repo, tip, rec["main"], main_tip)
    if record.get("error"):
        return "the content of {}: {}".format(short(tip), record["error"]), False
    pa_hooks.store_records(ctx.directory, e["task"], [dict(record, source=pa_hooks.SQUASH_SOURCE, squash=new, by="pa-queue")])
    step = {"at": now(), "from": tip, "to": new, "onto": rec["main"], "ontoTip": main_tip, "result": "squash", "files": []}
    rebases = e.setdefault("rebases", [])
    if rebases and isinstance(rebases[-1], dict) and rebases[-1].get("result") == "squash" and rebases[-1].get("from") == tip:
        rebases[-1] = step
    else:
        rebases.append(step)
    save(ctx, data, rec)
    ctx.journal_now("squash", e, **{"from": tip, "to": new, "commits": len(own), "message": commit_file(ctx, e)})
    err = squash_ref(ctx, e, new, tip)
    if err is not None:
        return "{} was not moved to its squash {} ({})".format(e["branch"], short(new), err), False
    return take_squash(ctx, data, rec, e, new, main_tip)


def squash_ref(ctx, e, new, tip, subject="pa-queue squash"):
    """The one ref move besides rebase and the fast-forward: e's branch from tip to new, refused by git unless the
    branch is at tip; tip and new have the same tree (a squash, or the undoing of one); subject is the reflog's line.
    None when it moved, else why not."""
    code, _out, err = ctx.s.git(e["worktree"], ["update-ref", "-m", subject, "refs/heads/" + e["branch"], new, tip])
    if code or ctx.tip(e["branch"]) != new:
        return pa_hooks.clean(err).strip()[-200:] or "the branch is not at it"
    return None


def take_squash(ctx, data, rec, e, new, main_tip):
    """The entry's tip and base become its squash new on main_tip, saved; the gate runs again. (why, True)."""
    e["tip"], e["base"] = new, main_tip
    save(ctx, data, rec)
    try:
        pa_hooks.write_gate(ctx.directory, ctx.task(e["task"]), "review", job=e.get("job"), runner=ctx.s.gate_git,
                            cache=ctx.s.cache)
    except pa.Problem as err:
        return "the gate after the squash: " + str(err), True
    return None, True


def squash_resume(ctx, e):
    """What the next run takes for e before its checks, read now; writes nothing. A run that stopped after the squash
    moved the branch but before the entry took it: the branch is at the commit the last squash record made, from the
    entry's tip, with its tree, on its ontoTip: ("squash-taken", that commit, the ontoTip). A run that stopped after
    the restack undid that squash but before the entry took the undo: the entry is at the squash, the branch at the
    commit it replaced, with its tree: ("unsquash-taken", that commit, None). Else None."""
    last = (e.get("rebases") or [None])[-1]
    tip = ctx.tip(e.get("branch"))
    if not isinstance(last, dict) or last.get("result") != "squash" or not tip or tip == e.get("tip"):
        return None
    if (last.get("from"), last.get("to")) == (tip, e.get("tip")) and ctx.tree(tip) == ctx.tree(last["to"]):
        return "unsquash-taken", tip, None
    if (last.get("from"), last.get("to")) == (e.get("tip"), tip) and ctx.tree(tip) == ctx.tree(last["from"]) \
            and last.get("ontoTip") and ctx.out("rev-parse", tip + "^") == last["ontoTip"]:
        return "squash-taken", tip, last["ontoTip"]
    return None


def resume_squash(ctx, data, rec, e):
    """The entry takes what squash_resume finds, saved: the undo's commit as its tip, or the squash (take_squash)."""
    found = squash_resume(ctx, e)
    if not found:
        return
    event, tip, onto_tip = found
    ctx.journal_now(event, e, **{"from": e["tip"], "to": tip})
    if onto_tip is None:
        e["tip"] = tip
        save(ctx, data, rec)
        return
    take_squash(ctx, data, rec, e, tip, onto_tip)


def unsquashed(ctx, e, tip):
    """(T, the rebase records before the squash) when e's last rebase record is the queue's squash of T into tip with
    T's tree, else (tip, every rebase record). The squash keeps T's content on the same base, so the rebases, suite
    passes and reviews recorded for T stand for tip."""
    rebases = [r for r in e.get("rebases") or [] if isinstance(r, dict)]
    last = rebases[-1] if rebases else {}
    old = last.get("from")
    if last.get("result") == "squash" and tip and last.get("to") == tip and old and ctx.tree(old) == ctx.tree(tip):
        return old, rebases[:-1]
    return tip, rebases


def squash_and_check(ctx, data, rec, e, main_tip, suites, reviews, expected):
    """squash, then R9 again at the squashed tip: (why, void, suite) as merge_check gives them; (None, ...) to merge."""
    why, moved = squash(ctx, data, rec, e, main_tip)
    if why:
        return why, False, None
    if not moved:
        return None, False, None
    return merge_check(ctx, rec, e, main_tip, suites, reviews, expected=expected)


def push_card(ctx, rec, task_id, job=None):
    """R20 (Q-J3-4): the push card for the last merged task, through pa-push-main's plan (J5: it replaces an open card
    of this repository whose commits it lists), in the caller's hold of the push lock; or why there is none."""
    data, problem, _sha, _mtime = pa_push.load_allow()
    agent = pa.read_json_safe(os.path.join(ctx.directory, "agent.json")) or {}
    space = pa.local_id(agent.get("space") or os.path.basename(ctx.directory))
    entries = [x for x in (data or {}).get("repos") or [] if isinstance(x, dict) and os.path.realpath(str(x.get("path"))) == ctx.repo
               and x.get("space") == space and x.get("enabled") is True]
    if problem or not data or data.get("enabled") is not True or not entries:
        return ["pushing is the person's step: no enabled push allowlist entry for {} in this space (with one, "
                "pa-push-main plan {} --repo {} opens the push card)".format(ctx.repo, task_id, ctx.repo)]
    try:
        card, replaced = pa_push.plan_card(ctx.directory, space, task_id, ctx.repo, job=job or "main")
    except pa_push.Refused as r:
        return ["push card not opened: {} (the merges stand; pushing is the person's step)".format(r.message)]
    return ["push card {} opened: {}{}".format(card["id"], card["question"], " It replaces {}, now withdrawn.".format(replaced) if replaced else "")]


def merge_run(ctx, data, rec):
    """R9, R11, R20 (plan JJ.5): apply the answered cards, then front to back while the entry holds R9 now, one
    fast-forward each, under the push lock from the first merge to the push card's write. The first entry that fails
    stops the run (AC9.1); a failure of (1)-(3) voids its approval. It never pushes, fetches, rebases or resets."""
    lines = apply_cards(ctx, rec)
    save(ctx, data, rec)  # the approvals stand even when the push lock is busy
    if not rec["entries"] or not any(card_approval(e) for e in rec["entries"]):
        return lines + ["nothing approved to merge"]
    with contextlib.ExitStack() as stack:
        try:  # V-M5: held from the first merge to the push card's write; a push run holds it while it pushes
            stack.enter_context(pa_push.push_lock(ctx.directory))
        except pa_push.Refused as r:
            raise Refused("{}: nothing was merged (the approvals are recorded); merge again after it".format(r.message), lines)
        more, merged = merge_front(ctx, data, rec)
        lines += more
        if merged:
            lines += push_card(ctx, rec, merged[-1]["task"], merged[-1].get("job"))
    save(ctx, data, rec)
    return lines


def merge_front(ctx, data, rec, only=None):
    """Front to back while the entry holds R9 now, one fast-forward each; the caller holds the queue lock and the push
    lock. The first entry that fails stops it; a failure of (1)-(3) voids its approval. only (t-140 R3, a queue card
    that pushes): [(task, job)]: the front entry must be one of them, else nothing more merges. (lines, merged
    entries, in order)."""
    lines, merged = [], []
    suites, reviews = pa_hooks.suite_runs(ctx.directory), pa_hooks.review_runs(ctx.directory)
    expected = ctx.tip(rec["main"])  # t-109 N-1, R9 (6): where local main is at the start, then the tip merged last
    while rec["entries"]:
        e = rec["entries"][0]
        if only is not None and (e["task"], e.get("job") or None) not in only:
            if merged or valid_approval(e):
                lines.append("stopped at {}: not an entry of this answer".format(label(e)))
            break
        resume_squash(ctx, data, rec, e)
        main_tip = ctx.tip(rec["main"])
        if main_tip != expected:
            why, void = "local {} moved during the run (at {}, expected {})".format(rec["main"], short(main_tip), short(expected)), False
        else:
            why, void, suite = merge_check(ctx, rec, e, main_tip, suites, reviews, expected=expected)
            if not why:
                why, void, again = squash_and_check(ctx, data, rec, e, main_tip, suites, reviews, expected)
                suite = again or suite
        approved = card_approval(e)
        if not why:
            why = ff_merge(ctx, rec, e, e["tip"])
        if why:
            stop_at(ctx, e, why, void, main_tip, lines)
            if approved and stop_cause(why, void):
                # t-163 R3: a cause the rule names, seen at a card's merge step, stops the rule too (d-291 Q1)
                rid = rule_in_force(ctx)
                if rid:
                    pa_push.write_stop(ctx.directory, rid, "{}: {}".format(e["task"], why), task=e["task"])
                    lines.append("the standing rule {} stopped: {}: {}".format(rid, label(e), why))
            break
        merged_record(ctx, data, rec, e, main_tip, suite, lines)
        merged.append(e)
        expected = e["tip"]
    return lines, merged


def stop_at(ctx, e, why, void, main_tip, lines):
    if void and valid_approval(e):
        e["approval"]["void"] = why
        ctx.event("void", e, why=why, card=e["approval"].get("card"))
    ctx.event("merge-stopped", e, why=why, main=main_tip)
    lines.append("stopped at {}: {}{}".format(label(e), why, "; its approval is void: open a new card for it" if void else ""))


def merged_record(ctx, data, rec, e, main_tip, suite, lines, **extra):
    """After the fast-forward of e: its merged[] record (extra: the rule and its text's SHA, t-140 R11), the entries
    behind it onto main, the journal line, queue.json saved."""
    tip = e["tip"]
    count = ctx.out("rev-list", "--count", main_tip + ".." + tip)
    record = {"task": e["task"], "job": e.get("job"), "tip": tip, "from": main_tip, "to": tip, "at": now(), "by": "queue",
              "card": e["approval"].get("card"), "commits": int(count) if count and count.isdigit() else None,
              "suite": dict({k: suite.get(k) for k in ("tree", "worker", "started", "ended")},
                            **({"carried": suite["carried"]} if suite.get("carried") else {}),
                            **({"flake": flake_record(suite)} if flake_record(suite) else {}))}  # t-203 R7
    if "stackedOn" in e:  # t-163 R7: the stack walk goes on below a merged entry that was stacked
        record["stackedOn"] = e["stackedOn"]
    record.update(extra)
    rec["merged"].append(record)
    rec["entries"].remove(e)
    for other in rec["entries"]:
        if other.get("onto") == e["branch"]:
            other["onto"] = rec["main"]
    kw = {"from": main_tip, "card": record["card"], "commits": record["commits"]}
    if record["suite"].get("flake"):
        kw["flake"] = record["suite"]["flake"]
    if extra.get("standing"):
        kw.update(rule=extra["standing"], textSha=extra.get("textSha"))
    ctx.event("merge", e, tip=tip, **kw)
    save(ctx, data, rec)
    lines.append("merged {} into {}: {} -> {} ({} commit{}){}".format(
        label(e), rec["main"], short(main_tip), short(tip), record["commits"], "" if record["commits"] == 1 else "s",
        " on rule {}".format(extra["standing"]) if extra.get("standing") else ""))
    return record


# ---- t-140 Part B: the person's rule as their standing approval to merge (R11, R12) ----------------------

STANDING_VOID = "a standing approval is used only in the hold of the merge that recorded it"


def void_standing(ctx, rec):
    """R11 (5): a standing approval still on an entry (a run that died) is void now; never used again."""
    for e in rec["entries"]:
        a = e.get("approval")
        if isinstance(a, dict) and a.get("standing") and not a.get("void"):
            a["void"] = STANDING_VOID
            ctx.event("void", e, why=STANDING_VOID, rule=a.get("standing"))


def below_of(x):
    """The {task, job} an entry is stacked on (t-163 R7), as stackedOn records it."""
    return {"task": x["task"], "job": x.get("job")}


def stacked(e, rec):
    """The entry sits on another entry's branch, or on the change of an entry that merged below it (R12): the rule asks
    for its independence. t-163 R15 (d-291 Q3): an entry restacked straight onto main is not stacked (stackedOn None).
    An entry queued before stackedOn existed is read as before (it joined, or was restacked, onto another entry)."""
    if e.get("onto") and e.get("onto") != rec["main"]:
        return True
    if "stackedOn" in e:
        return bool(e["stackedOn"])
    if e.get("stacked"):
        return True
    return any(isinstance(r, dict) and r.get("onto") and r.get("onto") != rec["main"] for r in e.get("rebases") or [])


def independence_passed(ctx, rec, e, tip, reviews, below):
    """The rule's stacked review of e at tip (R12): a line recorded for needs.stacked, for this tip and tree, that
    compared it with below (stacked_on's pair). A carry review (r-disjoint-carry) answers another question and pair:
    it never counts here (fix round 3, REVIEW-r2-1 MF-1)."""
    tree, at = ctx.tree(tip), unsquashed(ctx, e, tip)[0]  # a review of the tip a squash replaced holds
    r = latest(reviews, lambda x: x.get("task") == e["task"] and (x.get("job") or None) == (e.get("job") or None)
               and x.get("common") == rec["common"] and x.get("tip") in (tip, at) and tree and x.get("tree") == tree
               and x.get("about") == "independent" and below is not None and review_mark(x) == (True,) + tuple(below))
    return r, tree


def stack_pair(rec, e):
    """t-163 R7 (d-291 Q2): the whole stack below e, as (where its lowest entry started, e's base), so `git diff old
    new` is every change e is stacked on. The walk follows stackedOn: the entry below is the queue entry, or else the
    merged record, of that task and job whose tip is the base of the one above it; it goes on from that entry's base
    (a queue entry) or from (a merged record, which moved main: from != tip), while that one was stacked too. None
    when a link cannot be followed (an entry queued before stackedOn existed, a record that ends elsewhere) or the
    diff would be empty: the rule then waits, it never asks an empty or a partial review."""
    if not e.get("stackedOn"):
        return None
    base = e.get("base")
    low, below, at, seen = None, e["stackedOn"], base, 0
    while below and at and seen <= len(rec.get("entries") or []) + len(rec.get("merged") or []):
        seen += 1
        key = (below.get("task"), below.get("job") or None) if isinstance(below, dict) else (None, None)
        x = next((x for x in rec.get("entries") or [] if x is not e and (x.get("task"), x.get("job") or None) == key
                  and x.get("tip") == at), None)
        if x is not None:
            if "stackedOn" not in x:
                return None  # queued before stackedOn existed: whether it is stacked cannot be told (t-163 round 2)
            low, at, below = x.get("base"), x.get("base"), x.get("stackedOn")
            continue
        m = next((m for m in reversed(rec.get("merged") or []) if isinstance(m, dict) and (m.get("task"), m.get("job") or None) == key
                  and m.get("tip") == at and m.get("from") and m["from"] != m["tip"]), None)
        if m is None:
            return None
        low, at, below = m["from"], m["from"], m.get("stackedOn")
    if below or not low or low == base:
        return None
    return low, base


def stacked_on(rec, e):
    """What a stacked entry at the front is stacked on (R12): stack_pair's (t-163 R7). None when it cannot be told."""
    return stack_pair(rec, e)


def standing_need(ctx, rec, e, tip, below):
    """The independence review the rule asks of a stacked entry, for its tip (R12), recorded as a need (as
    r-disjoint-carry's, but as needs.stacked, beside a carry need it never replaces): record_reviews takes it, pa-queue
    brief hands it to a reviewer. below: stacked_on's pair, the change of the entry it was stacked on."""
    return {"tip": tip, "tree": ctx.tree(tip), "since": now(), "kind": "independent", "standing": True,
            "file": apart_name(e), "oldBase": below[0], "newBase": below[1]}


def space_id_of(directory):
    return pa.local_id((pa.read_json_safe(os.path.join(directory, "agent.json")) or {}).get("space") or os.path.basename(directory))


def rule_in_force(ctx):
    """The id of a standing rule bound for this repository and space that the push tool accepts now, else None
    (t-170: only then is the stacked review asked early; merge --standing checks the rule again under the lock)."""
    data, problem, _sha, _mtime = pa_push.load_allow()
    if not isinstance(data, dict) or problem:
        return None
    space_id, real = space_id_of(ctx.directory), os.path.realpath(ctx.repo)
    for entry in data.get("repos") or []:
        rid = (entry.get("standing") or {}).get("rule") if isinstance(entry, dict) else None
        if rid and entry.get("space") == space_id and os.path.realpath(str(entry.get("path"))) == real:
            try:
                pa_push.standing_rule(ctx.directory, space_id, ctx.repo, rid)
                return rid
            except pa_push.Refused:
                continue
    return None


def stacked_below(rec, e):
    """The pair whose diff is the change e is stacked on (t-170), at the front or behind entries not merged yet: the
    one stack_pair gives (t-163 R7), the pair it gives at the front once those merge as they stand (fast-forwards
    from their bases). merge --standing compares the pair again at the front."""
    return stack_pair(rec, e)


def pair_stacked(ctx, rec):
    """R3 (t-170): with a standing rule in force, a stacked entry's independence review is asked with its other
    checks, not only when merge --standing reaches it: needs.stacked for its recorded tip and pair. When a partner
    review (the shared-file one, else the carry one) is open for the same tip and its file is not written yet, the
    stacked need shares that file and its since (one brief, one file; joint names the partner). Returns lines."""
    lines = []
    rid = None
    for e in rec["entries"]:
        tip = e.get("tip")
        if not stacked(e, rec) or not tip or ctx.tip(e.get("branch")) != tip or e.get("state") not in ("checking", "passed"):
            continue
        below = stacked_below(rec, e)
        if not below:
            continue
        needs = e.get("needs") or {}
        need = needs.get("stacked")
        if isinstance(need, dict) and need.get("standing") and need.get("tip") in (tip, unsquashed(ctx, e, tip)[0]) and \
                (need.get("oldBase"), need.get("newBase")) == tuple(below):
            continue
        rid = rid or rule_in_force(ctx)
        if not rid:
            return lines
        need = standing_need(ctx, rec, e, tip, below)
        have = pa_hooks.review_runs(ctx.directory)
        for key in ("shortReview", "independence"):
            p = needs.get(key)
            if not isinstance(p, dict) or p.get("tip") != tip or not p.get("file"):
                continue
            written = os.path.exists(os.path.join(ctx.directory, "evidence", e["task"], p["file"]))
            if not written and not any(r.get("task") == e["task"] and r.get("tip") == tip and r.get("file") == p["file"] for r in have):
                need.update(file=p["file"], since=p.get("since") or need["since"], joint=key)
            break
        e["needs"] = dict(needs, stacked=need)
        ctx.event("standing-need", e, file=need["file"], tip=tip, rule=rid, early=True, joint=need.get("joint"))
        lines.append("{}: its stacked independence review is asked now{} (pa-queue brief {})".format(
            e["task"], " in the same file as its {} ({})".format(
                "short review" if need.get("joint") == "shortReview" else "independence review", need["file"])
            if need.get("joint") else " ({})".format(need["file"]), e["task"]))
    return lines


def standing_lines(e, need):
    t = e["task"]
    # t-170 RL-1: a need still joint with the carry review's file (its suite then ran at the tree, so the carry block
    # is not printed) is recorded only from 'Independent (stacked):' or '(both):' (record_reviews); ask that form
    label = "Independent (stacked)" if need.get("joint") == "independence" else "Independent"
    question = STACKED_QUESTION.replace("'Independent: yes' or 'Independent: no'",
                                        "'{0}: yes' or '{0}: no'".format(label))
    return ["{}: a short review of independence is needed (the person's standing rule: stacked entries must first be "
            "found independent): a fresh reviewer writes evidence/{}/{}".format(t, t, need["file"]),
            "  the change: git diff {} {}; what it is stacked on: git diff {} {}".format(
                need.get("newBase"), need["tip"], need.get("oldBase"), need.get("newBase")),
            "  question: " + question + "; then 'Verdict: pass' or 'Verdict: must fix (<n>)'.",
            "  the file has the lines Start: <UTC time>, End: <UTC time>, Reviewer: <its address>, {}: yes|no, "
            "Checked: {}, and its Verdict: line".format(label, need["tip"])]


def joint_lines(partner, e, need):
    """t-170 R1: the partner review's brief lines (the shared-file or the carry review) with the stacked question
    added, for one file that answers every question: its last line (what the file has) is replaced by one that names
    each Independent answer and one Verdict for all of them."""
    two = need.get("joint") == "independence"
    asked = STACKED_QUESTION.split("? Write")[0] + "?"
    answer = ("'Independent (moved): yes|no' for what moved under it and 'Independent (stacked): yes|no' for what it "
              "is stacked on, each with one line of reason, or one 'Independent (both): yes|no' that answers both"
              if two else "'Independent: yes|no' with one line of reason")
    return partner[:-1] + [
        "  the same file also answers the stacked review (the person's standing rule: stacked entries must first be "
        "found independent): the change: git diff {} {}; what it is stacked on: git diff {} {}".format(
            need.get("newBase"), need["tip"], need.get("oldBase"), need.get("newBase")),
        "  question: " + asked + " Write " + answer + ".",
        "  the file has the lines Start: <UTC time>, End: <UTC time>, Reviewer: <its address>, {}, Checked: {}, and one "
        "Verdict: line for every question ('Verdict: pass' only when every answer passes)".format(
            "Independent (moved): yes|no and Independent (stacked): yes|no, or Independent (both): yes|no" if two
            else "Independent: yes|no", need["tip"])]


def open_card_of(directory, tid):
    folder = os.path.join(directory, "decisions")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        card = pa.read_json_safe(os.path.join(folder, name)) if name.endswith(".json") else None
        if isinstance(card, dict) and card.get("status") == "open" and card.get("task") == tid:
            return name[:-5]
    return None


# A finding line labelled Recorded limit, in every form this space's checkers write (REVIEW r4 F1): an optional
# heading or list marker, bold or italics, finding ids ("F1", "RL-J2-1 / RL-J2-2", "VERIFY r3 F1", "RL3 (round 1 RL2)",
# "R3-1:", "N-1 Nit /") and a short kind ("F6 — Refuses ordinary work."), then the label: "- F1 **Recorded limit**: x",
# "- **Recorded limit L1** (accepted): x", "### L2 Recorded limit: x", "1. **Recorded limit (accepted): x**",
# "**F1 Recorded limit**: x", "Judged **Recorded limit**, accepted". Prose that only names the label is not a finding:
# the label must come first, after a list marker, emphasis or an id; a kind needs emphasis or an id; a heading with
# no id before the label is a title.
LIMIT_ID = (r"(?:[A-Z]{2,}|[A-Z]+(?=-)|[A-Za-z]*\d\w*|round)(?:-\w+)*[.:)]?"
            r"(?:\s*\([^()]{1,40}\))?")
LIMIT_LINE = re.compile(r"^\s*(?P<head>#{1,6}\s+)?(?P<list>(?:[-*+]|\d+[.)])\s+)?(?P<b1>\*\*|__|\*(?!\s)|_(?!\s))?"
                        r"(?P<id>" + LIMIT_ID + r"(?:(?:\s*[/,]\s*|\s+)" + LIMIT_ID + r"){0,9}(?:\s+Nit\s*/)?\s*)?"
                        r"(?:[-\u2013\u2014:(]\s*)?(?P<kind>[^.*_\u2014]{1,60}?(?:\.|\s[-\u2013\u2014])\s+)?"
                        r"(?:Judged\s+)?(?P<b2>\*\*|__)?(?i:recorded limits?)(?![A-Za-z])")


def limit_line(line):
    """Whether line is a Recorded limit finding line (LIMIT_LINE, with a marker; a heading needs an id)."""
    m = LIMIT_LINE.match(line)
    if not m or not (m.group("list") or m.group("b1") or m.group("b2") or m.group("id")):
        return False
    if m.group("kind") and not (m.group("b1") or m.group("id")):
        return False
    return not (m.group("head") and not m.group("id") and not m.group("list"))


def recorded_limits(directory, tid, names=None):
    """The Recorded limit finding lines (pa_hooks.FINDING in a round in the form, else LIMIT_LINE) of the last round of
    the task's REVIEW.md and VERIFY.md (Q3: the one-line report lists them; an earlier round's were fixed since; the PA
    adds findings accepted on a stall card); names (t-192 R2): a job's (verify, review, ...) file names (entry_files)."""
    out = []
    for name in ((names[1], names[0]) if names else ("REVIEW.md", "VERIFY.md")):
        whole = pa.read_text(os.path.join(directory, "evidence", tid, name)) or ""
        heading, part = pa_hooks.last_round(whole)
        lines = part.splitlines()
        # A round is in the form when it has FINDING lines, or has the form heading in a file in the form.
        if pa_hooks.findings(lines) or (heading and pa_hooks.ROUND_FORM.match(heading) and pa_hooks.findings(whole.splitlines())):
            rows = [m.string[2:] for m in pa_hooks.findings(lines) if m.group(1) == "Recorded limit"]
        else:
            rows = [line for line in lines if limit_line(pa_hooks.clean(line))]
        for line in rows:
            shown = pa_hooks.clean(line).strip(" -*#_:")
            if shown.lower() not in ("recorded limit", "recorded limits") and shown not in out:
                out.append(pa_hooks.cut(shown, 200))
    return out[:5]


def standing_wait(ctx, rec, e, task):
    """Why the rule may not merge e now, beyond R9 (R12), as a wait (no stop), or None."""
    if not task:
        return None
    if str(task.get("tier") or "normal").lower() == "high":
        return "high tier: it still gets a queue card (d-265 Q2)"
    if task.get("paused"):
        return "its task is paused by the person"
    if task.get("state") == "parked":
        return "its task is parked"
    cid = open_card_of(ctx.directory, e["task"])
    if cid:
        return "its task has an open card {}".format(cid)
    return None


def declined_by(ctx, rec, e):
    """t-163 R1 (d-291 Q4): why a queue card the person answered holds e back from the rule, or None. A card of this
    repository (decisions/ or the archive), answered and not Other (that is a stop already), that lists this entry's
    instance (task, job, instance id) and did not approve it: Not now, or past the prefix it approved (Merge up to X,
    or the prefix apply_cards recorded). A later card that approves the instance gives a card approval (merged as the
    card's, before this is read); a new instance is not held by an old card."""
    inst = e.get("instance")
    if not inst:
        return None
    key = (e["task"], e.get("job") or None)
    for cid, card in queue_cards(ctx.directory, rec["common"]) + archived_queue_cards(ctx.directory, rec["common"]):
        if card.get("status") != "answered" or pa.is_other(card):
            continue
        q = card["queue"]
        listed = [x for x in q.get("entries") or [] if isinstance(x, dict)]
        if not any((x.get("task"), x.get("job") or None) == key and x.get("instance") == inst for x in listed):
            continue
        applied = q.get("applied") if isinstance(q.get("applied"), dict) else None
        if applied is not None:
            ok = {(a.get("task"), a.get("job") or None) for a in applied.get("approved") or [] if isinstance(a, dict)}
        else:
            option = next((o for o in card.get("options") or [] if isinstance(o, dict) and o.get("label") == card.get("answer")), None)
            k = option.get("count") if option and isinstance(option.get("count"), int) and option.get("label") != NOT_NOW else 0
            ok = {(x.get("task"), x.get("job") or None) for x in listed[:max(0, k)]}
        if key not in ok:
            return "the person answered {} '{}' for it; open a new queue card".format(cid, card.get("answer"))
    return None


def archived_queue_cards(directory, common):
    """[(id, card)] of the queue cards of this repository in decisions-archive/ (t-163 R1)."""
    folder = os.path.join(directory, pa.ARCHIVE)
    out = []
    for name in sorted(os.listdir(folder), key=lambda x: (card_number(x) or 0, x)) if os.path.isdir(folder) else []:
        card = pa.read_json_safe(os.path.join(folder, name)) if card_number(name) is not None else None
        q = card.get("queue") if isinstance(card, dict) and card.get("kind") == "queue" else None
        if isinstance(q, dict) and q.get("common") == common:
            out.append((name[:-5], card))
    return out


def stop_cause(why, void):
    """A merge_check refusal that stops the rule (R13): one that voids the approval, a failing gate, a failed suite."""
    return void or why.startswith("the gate fails now") or why.startswith("not passed: the full suite exited")


def merge_standing(ctx, data, rec, rule, binding, space_id):
    """R11: under both locks, from the front: an entry with a card approval merges as today (its push card follows);
    else an entry eligible under R12 gets a standing approval and merges; the first that is not ends the run. A cause
    the rule names writes the stop line (pa_push.write_stop). One order for each entry on the rule (fix round 3): the
    rule's waits (R12), then merge_check (a stop cause stops, else a wait), then, for a stacked entry, the stacked
    review of its checked tip against what it was stacked on, then the merge. (lines, stopped)."""
    lines, merged, stopped = [], [], None
    suites, reviews = pa_hooks.suite_runs(ctx.directory), pa_hooks.review_runs(ctx.directory)
    rid, sha = rule["id"], binding["standing"]["textSha"]
    while rec["entries"]:
        e = rec["entries"][0]
        resume_squash(ctx, data, rec, e)
        main_tip = ctx.tip(rec["main"])
        if card_approval(e):
            why, void, suite = merge_check(ctx, rec, e, main_tip, suites, reviews)
            if not why:
                why, void, again = squash_and_check(ctx, data, rec, e, main_tip, suites, reviews, main_tip)
                suite = again or suite
            why = why or ff_merge(ctx, rec, e, e["tip"])
            if why:
                stop_at(ctx, e, why, void, main_tip, lines)
                if stop_cause(why, void):  # fix round 4: an R13 cause on a card entry stops the rule too; a wait waits
                    stopped = "{}: {}".format(e["task"], why)
                break
            merged_record(ctx, data, rec, e, main_tip, suite, lines)
            merged.append((e, False))
            continue
        a = e.get("approval")
        if isinstance(a, dict) and a.get("card") and a.get("void"):  # t-163 R3: the rule never replaces it
            wait = "its approval by {} is void ({}); open a new queue card".format(a["card"], a["void"])
        else:
            wait = declined_by(ctx, rec, e) or standing_wait(ctx, rec, e, ctx.task(e["task"]))
        if wait:
            lines.append("waits at {}: {}".format(label(e), wait))
            break
        c = e.get("checked") or {}
        e["approval"] = {"standing": rid, "textSha": sha, "answeredAt": now(), "answeredBy": "the person's standing rule " + rid,
                         "option": None, "card": None, "commit": c.get("commit"), "change": c.get("change"),
                         "sequence": c.get("sequence"), "added": e.get("added"), "instance": e.get("instance"), "void": None}
        why, void, suite = merge_check(ctx, rec, e, main_tip, suites, reviews)
        if why and stop_cause(why, void):
            stop_at(ctx, e, why, True, main_tip, lines)
            stopped = "{}: {}".format(e["task"], why)
            break
        if not why and stacked(e, rec):
            tip = e["tip"]  # the checked tip: merge_check found the branch at it
            below = stacked_on(rec, e)
            r = independence_passed(ctx, rec, e, tip, reviews, below)[0] if below else None
            if r and (r.get("verdict") != "pass" or r.get("independent") is not True):
                stopped = "{}: its independence review did not find it independent".format(e["task"])
                stop_at(ctx, e, "its independence review did not find it independent", True, main_tip, lines)
                break
            if not below:
                why = "stacked: what it was stacked on cannot be told from the merged entries (no merged entry " \
                      "ends at its base {}); open a queue card".format(short(e.get("base")))
            elif not r:
                need = (e.get("needs") or {}).get("stacked")
                if not (isinstance(need, dict) and need.get("tip") == tip and need.get("standing")
                        and (need.get("oldBase"), need.get("newBase")) == below) or stale_joint(e, need, reviews, tip):
                    e["approval"] = None  # never saved with the need
                    need = standing_need(ctx, rec, e, tip, below)
                    e["needs"] = dict(e.get("needs") or {}, stacked=need)
                    ctx.event("standing-need", e, file=need["file"], tip=tip, rule=rid)
                    save(ctx, data, rec)
                # t-170: asked early (pair_stacked) or now, the wait names the question and the file each time
                lines += standing_lines(e, need)
                why = "stacked: waiting for its independence review {}".format(need["file"])
        if not why:
            why, void, again = squash_and_check(ctx, data, rec, e, main_tip, suites, reviews, main_tip)
            suite = again or suite
            if why and stop_cause(why, void):
                stop_at(ctx, e, why, True, main_tip, lines)
                stopped = "{}: {}".format(e["task"], why)
                break
        why = why or ff_merge(ctx, rec, e, e["tip"])
        if why:
            e["approval"] = None  # a wait: the standing approval is not kept (R11 (5))
            lines.append("waits at {}: {}".format(label(e), why))
            break
        merged_record(ctx, data, rec, e, main_tip, suite, lines, standing=rid, textSha=sha)
        merged.append((e, True))
        cfiles = entry_files(ctx, e["task"], e.get("job"))
        limits = recorded_limits(ctx.directory, e["task"], cfiles) if cfiles else []
        found = ("; last check's Recorded limits: " + " | ".join(limits)) if limits else \
            "; no Recorded limits in the last check"
        lines.append("report: merged {} into {} on rule {}{}".format(label(e), rec["main"], rid, found))
    if any(not on_rule for _e, on_rule in merged):
        lines += push_card(ctx, rec, merged[-1][0]["task"], merged[-1][0].get("job"))  # the push card is for the last merge of the run
    elif merged and not stopped:
        lines.append("next: pa-push-main run --standing {} --repo {} --space {} (pushes the rule's merges; then "
                     "pa-install-all as r-pa-installs-2 says)".format(rid, ctx.repo, space_id))
    return lines, stopped


def cmd_merge_standing(args):
    with writing(args) as (ctx, data, rec):
        sync_main(ctx, rec)
        void_standing(ctx, rec)
        applied = apply_cards(ctx, rec)  # t-163 R2: a card answered since the last refresh merges as the card's
        save(ctx, data, rec)
        directory = ctx.directory
        space_id = space_id_of(directory)
        try:
            with pa_push.push_lock(directory):
                try:
                    rule, binding = pa_push.standing_rule(directory, space_id, ctx.repo, args.standing)
                except pa_push.Refused as r:
                    raise Refused("the standing rule is not in force: {}; open a queue card".format(r.message))
                stop = pa_push.standing_stops(directory, rule, "merge-push")
                if stop:
                    if stop[1]:  # a new cause: its stop line; one already written stands until the person resumes
                        pa_push.write_stop(directory, rule["id"], stop[0], task=None)
                    raise Refused("the standing rule {} stops here: {}; fall back to cards".format(rule["id"], stop[0]))
                lines, stopped = merge_standing(ctx, data, rec, rule, binding, space_id)
                lines = applied + lines
                if stopped:
                    pa_push.write_stop(directory, rule["id"], stopped, task=stopped.split(":")[0])
                save(ctx, data, rec)
        except pa_push.Refused as r:
            raise Refused("{}: nothing was merged; merge again after it".format(r.message))
    print("\n".join(lines))
    if stopped:
        print("pa-queue: the standing rule {} stopped: {}; fall back to cards".format(args.standing, stopped), file=sys.stderr)
        return 1
    return 0


def cmd_merge(args):
    if getattr(args, "standing", None):
        return cmd_merge_standing(args)
    with writing(args) as (ctx, data, rec):
        sync_main(ctx, rec)
        void_standing(ctx, rec)
        lines = merge_run(ctx, data, rec)
    print("\n".join(lines))
    return 0


# ---- brief (one worker per entry, Wanted 2) ----------------------------------------------------------

def cmd_brief(args):
    """The carry-over handoff for one entry (reads only): its worktree, what to run, the short review (when moved or
    union) or the independence review (r-disjoint-carry), the role and how to report."""
    directory = space(args)
    data = load_queue(directory)
    ctx = Ctx(directory, args.repo)
    try:
        rec = data["repos"].get(ctx.repo)
        pairs = derive(ctx, rec) if isinstance(rec, dict) else []
        found = next(((i, e, n) for i, (e, n) in enumerate(pairs, 1) if same(e, args.task, args.job)), None)
        if not found:
            raise Refused("{} is not in the queue of {}".format(args.task, ctx.repo))
        i, e, n = found
        agent = pa.read_json_safe(os.path.join(directory, "agent.json")) or {}
        what = carry_over(e, n)
        lines = ["{} (position {} of {}, on {} at {}, tip {}, state {}{})".format(
                     label(e), i, len(pairs), e.get("onto"), short(n["ontoTip"]), short(n["tip"]), n["state"],
                     ": " + n["why"] if n["why"] else ""),
                 "worktree: {}".format(e.get("worktree")),
                 "role: reviewer (a fresh worker that is not an author; its review is recorded only from a ledger reviewer)",
                 "carry-over: {}".format(what)]
        have = pa_hooks.review_runs(directory)
        ind = (e.get("needs") or {}).get("stacked") or {}
        if not (ind.get("standing") and ind.get("tip") == n["tip"] and isinstance(rec, dict) and not independence_passed(
                ctx, rec, e, n["tip"], have, (ind.get("oldBase"), ind.get("newBase")))[0]):
            ind = None
        elif stale_joint(e, ind, have, n["tip"]):
            ind = dict(ind, file=apart_name(e), joint=None)  # as refresh will record it (t-170 R4)
        partner = []
        suite = n["suite"]
        if suite_passed(suite) and suite.get("carried"):
            lines.append("nothing to run: its earlier suite pass on tree {} is carried (r-disjoint-carry, independence "
                         "review {})".format(short(suite.get("tree")), suite["carried"].get("review")))
        elif suite_passed(suite):
            lines.append("nothing to run: its suite passed on this tree ({}, {}, {}){}".format(
                short(suite.get("tree")), suite.get("worker"), suite.get("ended"),
                " ({})".format(suite["flake"]["why"]) if (suite.get("flake") or {}).get("ok") else ""))
        elif what == "independence review":
            need = e["needs"]["independence"]
            lines.append("no suite to run: its earlier pass on tree {} carries (r-disjoint-carry) once the independence review "
                         "says 'Independent: yes'".format(short(need.get("suiteTree"))))
            partner = independence_lines(e, need)
            if ind and ind.get("joint") == "independence" and ind.get("file") == need["file"]:
                partner, ind = joint_lines(partner, e, ind), None
            lines += partner
        elif what != "-":
            lines.append("run pa-full-suite in {} (its tip tree {}; it records the run for that tree)".format(e.get("worktree"), short(ctx.tree(n["tip"]))))
        need = (e.get("needs") or {}).get("shortReview")
        if n["content"] in ("moved", "union") and need and not (n["review"] and n["review"].get("verdict") == "pass"):
            partner = handoff_lines(e, need)
            if ind and ind.get("joint") == "shortReview" and ind.get("file") == need["file"]:
                partner, ind = joint_lines(partner, e, ind), None  # t-170 R1: one block, one file
            lines += partner
        if ind:
            lines += standing_lines(e, ind)  # t-140 R12: the person's rule asks it of a stacked entry
            what = "independence review (the standing rule)"
        if what not in ("none", "-"):
            lines.append("report with hc send {} when done: what ran, its result, and the review file's path".format(
                agent.get("terminal") or "<the orchestrator>"))
    finally:
        ctx.close()
    print("\n".join(lines))
    return 0


COMMANDS = {"plan": cmd_plan, "add": cmd_add, "show": cmd_show, "out": cmd_out, "restack": cmd_restack,
            "verify": cmd_verify, "refresh": cmd_refresh, "card": cmd_card, "merge": cmd_merge, "brief": cmd_brief}


def parser():
    p = argparse.ArgumentParser(prog="pa-queue", description="The merge queue of a space (t-052).")
    sub = p.add_subparsers(dest="command")
    for name in ("plan", "add", "out", "verify", "brief"):
        s = sub.add_parser(name)
        s.add_argument("task")
        s.add_argument("--job")
        s.add_argument("--repo", required=True, help="the repository's main checkout")
        s.add_argument("--space")
        if name == "plan":
            s.add_argument("--files", nargs="+", required=True, help="the files the approved plan lists")
        if name == "out":
            s.add_argument("--why", required=True)
    s = sub.add_parser("show")
    s.add_argument("--repo")
    s.add_argument("--json", action="store_true")
    s.add_argument("--space")
    for name in ("restack", "refresh", "card", "merge"):
        s = sub.add_parser(name)
        s.add_argument("--repo", required=True)
        s.add_argument("--space")
        if name == "restack":
            s.add_argument("--dry-run", action="store_true", help="print the commands and the predictions; write nothing")
        if name == "refresh":
            s.add_argument("--no-merge", action="store_true", help="record and restack only; merge nothing (Q-J3-3)")
        if name == "card":
            s.add_argument("--limits", required=True, help="the Recorded limits of each listed task ('none' for none)")
            s.add_argument("--max", type=int, help="list at most N entries of the ready front (1 to {}, default {}; "
                                                   "t-109 RL-2)".format(CARD_MAX, CARD_MAX))
        if name == "merge":
            s.add_argument("--standing", help="the id of the person's standing rule to merge and push (t-140 R11): merge "
                                              "the passed entries it covers, with no queue card")
    return p


def main():
    args = parser().parse_args(sys.argv[1:])
    if not args.command:
        parser().print_usage(sys.stderr)
        return 2
    if getattr(args, "task", None):
        pa.ident(args.task, "task id")
    try:
        return COMMANDS[args.command](args)
    except Refused as r:
        if r.lines:
            print("\n".join(r.lines))
        print("pa-queue: refused: {}".format(r), file=sys.stderr)
        return 1
    except pa_hooks.ContentError as e:
        print("pa-queue: refused: {}".format(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except pa.Problem as e:
        print("pa-queue: {}".format(e), file=sys.stderr)
        sys.exit(2)

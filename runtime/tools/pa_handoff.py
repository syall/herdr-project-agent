#!/usr/bin/env python3
"""pa-handoff: write a worker's handoff from the ledger, git, the active rules and the known-flake list (t-169).
Python standard library only (3.7+).

  pa-handoff check|recheck|fix|verify|review|queue <task> [--job J] [--base B] [--round N] [--diff] [--last]
             [--logic] [--no-mutations] [--mutation TEXT ...] [--public] [--items TEXT | --items-file PATH] [--repo R]
             [--space S] [--force]
  pa-handoff rules <task> --role design|build|verifier|reviewer|check [--space S]

It writes <space>/evidence/<task>/handoff-<kind>[-<job>][-r<round>].md and prints its path; the Project Agent adds
only its judgement lines (--items). What it reads:
  - the ledger task: title, tier, evidence folder, the job's worktree (its `worktrees` entry, `main` the task's
    `worktree`); the round is the highest build round of its workers (a fix: one more), unless --round;
  - git in that worktree: the branch, HEAD, the base (--base; else the merge-base with main; a recheck, a --diff
    verify or review and a fix: the last `Checked:` commit in REVIEW.md, else VERIFY.md) and the test commits in
    base..HEAD (a commit whose files are all under tests/; its subject is not read);
  - rules.json: an active r-few-mutations is not read (a note asks to retire it): no mutations unless --mutation
    names one; --mutation (check, recheck and verify, up to 3) lists the ones the spec or plan names (t-198);
    nothing is copied from an earlier handoff;
  - <space>/flakes.txt: the known flakes, one per line (blank lines and lines starting with # skipped);
  - agent.json: the Project Agent's address (`terminal`) and profile (the --public line);
  - check, recheck, verify and review also carry the brief, before the rules block: `git diff --stat` and `git diff`
    base..HEAD in fences (no hunks over DIFF_MAX characters), plan.md's first verification section, and for a recheck
    or a --diff check the previous findings (VERIFY and REVIEW files, each after its last '## Round <n> <kind>' heading,
    else whole, at most FINDINGS_MAX characters each); a fix carries the same findings and the checked round's
    probe files (probe-r<round>-<name>.sh or .py, regular files in the evidence folder).
queue wraps `pa-queue brief <task> --repo <main checkout>` from the task's queue.json entry (its repository and job;
--job and --repo choose among several); it reads no git and needs no ledger worktree. A task not in queue.json
falls back to --repo, else the ledger worktree's main checkout (pa-queue brief then says why it refuses).
It never starts a worker and never writes the ledger or any file but the handoff; an existing handoff is kept
unless --force. check is the low tier's (a normal or high tier task gets verify and review); recheck is any tier's.
A round 1 check lists every finding; a later one (recheck, --diff or round > 1) lists only a Must fix; a --last check
(the check after the loop's last fix) counts only a safety or security break as a Must fix, the rest Recorded limits.
Every handoff ends with the space's rules for its job (t-190 R3), before its last line: each active rule that
applies, highest order first, with its id and title, and the full text of those aimed at the job's role.
`pa-handoff rules` prints that block alone, for the handoffs the Project Agent writes itself; it writes no file.
"""
import argparse
import contextlib
import io
import os
import re
import sys
import unicodedata

sys.dont_write_bytecode = True  # keep tools/ free of caches
import pa  # noqa: E402
import pa_hooks  # noqa: E402

KINDS = ("check", "recheck", "fix", "verify", "review", "queue")
ROLES = ("design", "build", "verifier", "reviewer", "check", "investigate")  # pa-handoff rules --role (t-190 R3)
KIND_ROLE = {"check": "check", "recheck": "check", "queue": "check", "fix": "build", "verify": "verifier",
             "review": "reviewer"}
ROLE_TARGETS = {"design": ("design",), "build": ("build", "plan", "test"), "verifier": ("verifier", "test"),
                "reviewer": ("reviewer", "review"), "check": ("check", "verifier", "reviewer", "test", "review"),
                "investigate": ("investigate",)}
BLOCK_MAX = 6000  # characters of the rules block
BRIEF_KINDS = ("check", "recheck", "verify", "review")  # handoffs that carry the diff and the plan's verification points
DIFF_MAX = 100000  # characters of diff text copied into a handoff; over it, the stat only
FINDINGS_MAX = 20000  # characters copied from each previous check file
fenced_rows, last_round = pa_hooks.fenced_rows, pa_hooks.last_round  # shared with pa_queue
PROBE_NAME = r"probe-r{}-[A-Za-z0-9][A-Za-z0-9._-]*\.(sh|py)"  # a check's saved probe, by the check's round
FILE_OPTIONS = ("job", "base", "round", "diff", "last", "logic", "no_mutations", "mutation", "public", "items", "items_file",
                "repo", "force")
MUTATION_KINDS = ("check", "recheck", "verify")  # t-198 R4: the kinds with a mutation step
MUTATION_MAX, MUTATION_CHARS = 3, 240
MINUS_SIGNS = "\u2212\u207b\u208b\u02d7\u2796"  # minus signs (Sm, Sk, So) that read as a dash; Pd is the rest
NO_MUTATIONS = "No mutations: this handoff names none (the default)."
DEFAULT_MUTATIONS = NO_MUTATIONS + (" A test gap you find is a Recorded limit, never a Must fix, unless the spec or "
                                    "plan names it.")
FEW_NOTE = ("r-few-mutations is active but no longer read: a check names no mutations unless --mutation names one "
            "(the default); retire the rule in rules.json")
TIERS = ("low", "normal", "high")
FLAKES_FILE = "flakes.txt"
QUEUE_FILE = "queue.json"  # pa-queue's file (read only here)
MAIN = "main"
RUNS = "pa-run, --local only where a test needs this Mac; say where each ran"
CHECKS_SUFFIX = ("Scripts in a file under $T, run with sh \"$T\"/x.sh. No rm of a path built by command substitution. "
                 "Leave no background process. Save each probe you run in the evidence folder as "
                 "`probe-r{}-<name>.sh` (or `.py`); each finding names its `file:line`, the probe file and the failing "
                 "command with the tail of its output.")
HOME_RULES = ("no tool against the real ~/.config/herdr-pa or a real space{}; open no file under ~/.claude, ~/.codex "
              "or ~/.config/herdr-app; start no Claude session; do not reload Herdr; no push, merge or install; ")
FIX_ALL = "Else Recorded limit or Nit: the fix that follows fixes every finding."
LATER = ("A later check lists only a Must fix (a named finding not closed, or a new one {}), no Nit and no Recorded "
         "limit (a flake, a test gap, or one this handoff names).")
THREAT = "or safety or security within the `Done when` threat model"
LAST = "This is the last check: list every other finding, a named one not closed too, as a Recorded limit."
BREAKS_BUILD = "a requirement, the plan, a verification point, " + THREAT
MUST_COUNT = r"must fix\s*\((\d+)\)"  # a verdict's count, read in any case
ENDING = "'Checked: <full HEAD id>' and 'Verdict: pass' or 'Verdict: must fix (<n>)'"
REVIEWER = "'Reviewer:' your own address (echo $HC_TERMINAL_ID)"
SIMPLE = "flag needless complexity and comments that restate the code, narrate a fix or carry task context (worker.md reviewer role)"


class Refused(Exception):
    pass


# ---- readers -----------------------------------------------------------------------------------------------------

def parse_flakes(text):
    return [l.strip() for l in (text or "").splitlines() if l.strip() and not l.strip().startswith("#")]


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, ValueError):
        return None


def active_rule(doc, rid):
    rules = doc.get("rules") if isinstance(doc, dict) else None
    for r in rules if isinstance(rules, list) else []:
        if isinstance(r, dict) and r.get("id") == rid and r.get("status") == "active":
            return r
    return None


def named_mutations(args):
    """t-198 R4, §5: the --mutation values, stripped and checked, before any git or file read (a refusal writes
    nothing). The messages name a value by its place, never echo it (a lone surrogate would not print)."""
    values = args.mutation or []
    if not values:
        return []
    if args.command not in MUTATION_KINDS:
        raise Refused("--mutation is for check, recheck and verify")
    if args.no_mutations:
        raise Refused("--mutation and --no-mutations together")
    if len(values) > MUTATION_MAX:
        raise Refused("--mutation: at most {} per check (got {})".format(MUTATION_MAX, len(values)))
    out, seen = [], set()
    for n, raw in enumerate(values, 1):
        v = raw.strip()
        where = "--mutation {}".format(n)
        if not v:
            raise Refused("{}: empty".format(where))
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            raise Refused("{}: not valid text".format(where))
        if len(("x" + v + "x").splitlines()) > 1:
            raise Refused("{}: one line only (no line break)".format(where))
        if any(unicodedata.category(c) == "Cc" for c in v):
            raise Refused("{}: a control character".format(where))
        if any(unicodedata.category(c) == "Cf" for c in v):  # round 2: bidi, zero-width, BOM, soft hyphen
            raise Refused("{}: an invisible format character".format(where))
        if v.startswith("-"):
            raise Refused("{}: starts with '-'".format(where))
        if unicodedata.category(v[0]) == "Pd" or v[0] in MINUS_SIGNS:  # round 2: a dash that looks like '-'
            raise Refused("{}: starts with a dash".format(where))
        if len(v) > MUTATION_CHARS:
            raise Refused("{}: too long (over {} characters; put detail in --items)".format(where, MUTATION_CHARS))
        key = v.casefold()
        if key in seen:
            raise Refused("{}: named twice".format(where))
        seen.add(key)
        out.append(v)
    return out


def git(path, *args):
    code, out, err = pa_hooks.git(path, *args)
    if code:
        raise Refused("git {} in {}: {}".format(" ".join(args), path, err or "exit {}".format(code)))
    return out


def short(path, rev):
    return git(path, "rev-parse", "--short=7", rev + "^{commit}")


def checked_commit(evidence, files=None):
    """The last 'Checked: <id>' in REVIEW.md, else VERIFY.md, and the last Verdict line of that file. files (t-192 R2):
    a job's (verify, review) names, VERIFY-<job>.md and REVIEW-<job>.md, read in their place."""
    for name in ((files[1], files[0]) if files else ("REVIEW.md", "VERIFY.md")):
        text = read_text(os.path.join(evidence, name)) or ""
        ids = re.findall(r"^Checked:\s*([0-9a-f]{7,40})\s*$", text, re.M)
        if ids:
            verdicts = re.findall(r"^Verdict:\s*(.+?)\s*$", text, re.M)
            return ids[-1], name, verdicts[-1] if verdicts else ""
    return None, None, ""


def passed(verdict):
    """The last verdict was a pass (its findings are what a fix round closes)."""
    return (verdict or "").strip().lower().startswith("pass")


def round_verdict(f):
    """The checked commit's verdict over both check files: each one whose last 'Checked:' is that commit counts, so a
    must fix in VERIFY.md is not hidden by a pass in REVIEW.md. Several must fix verdicts add their counts."""
    musts = []
    for name in (f.vname, f.rname):
        text = read_text(os.path.join(f.ev, name)) or ""
        ids, verdicts = (re.findall(r"^{}:\s*(.+?)\s*$".format(k), text, re.M) for k in ("Checked", "Verdict"))
        same = ids and f.checked and (ids[-1].startswith(f.checked) or f.checked.startswith(ids[-1]))
        if same and verdicts and not passed(verdicts[-1]):
            musts.append(verdicts[-1])
    if not musts:
        return f.verdict
    counts = [re.match(MUST_COUNT, v, re.I) for v in musts]
    return "must fix ({})".format(sum(int(m.group(1)) for m in counts)) if all(counts) else musts[0]


def must_count(verdict):
    m = re.match(MUST_COUNT, verdict or "", re.I)
    return "{} Must fix".format(m.group(1)) if m else "Must fix findings"


def queue_brief(directory, repo, task, job):
    """The text `pa-queue brief` prints for this entry (read only)."""
    import pa_queue
    args = argparse.Namespace(task=task, job=job, repo=repo, space=os.path.basename(directory))
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            pa_queue.cmd_brief(args)
    except pa_queue.Refused as r:
        raise Refused("pa-queue brief: {}".format(r))
    return out.getvalue().rstrip("\n")


def queue_entry(directory, task, job, repo):
    """(repository key, entry) of the task's queue.json entry, or (None, None) when it has none. job None: the main
    entry, else the task's only entry; repo narrows to one repository."""
    path = os.path.join(directory, QUEUE_FILE)
    data = pa.read_json_safe(path) if os.path.exists(path) else {"repos": {}}
    if not isinstance(data, dict) or not isinstance(data.get("repos"), dict):
        raise Refused("{} is not a valid queue file".format(path))
    want = os.path.realpath(repo) if repo else None
    found = [(key, e) for key, rec in sorted(data["repos"].items()) if isinstance(rec, dict)
             and (want is None or os.path.realpath(key) == want)
             for e in rec.get("entries") or [] if isinstance(e, dict) and e.get("task") == task]
    if job:
        match = [x for x in found if (x[1].get("job") or MAIN) == job]
    else:
        match = [x for x in found if not x[1].get("job")] or found
    if len(match) > 1:
        raise Refused("{} has {} queue entries ({}); pass --job or --repo".format(
            task, len(match), ", ".join("{} {}".format(k, e.get("job") or MAIN) for k, e in match)))
    return match[0] if match else (None, None)


def test_commits(path, base):
    """The commits in base..HEAD whose files are all under tests/ (oldest first); the subject is not read."""
    out = git(path, "-c", "core.quotePath=false", "log", "--reverse", "--abbrev=7", "--no-renames", "--name-only",
              "--format=%x00%h", "{}..HEAD".format(base))
    tests = []
    for chunk in out.split("\0")[1:]:
        lines = [l for l in chunk.splitlines() if l.strip()]
        if len(lines) > 1 and all(l.startswith("tests/") for l in lines[1:]):
            tests.append(lines[0].strip())
    return tests


def main_checkout(worktree):
    common = git(worktree, "rev-parse", "--git-common-dir")
    if not os.path.isabs(common):
        common = os.path.join(worktree, common)
    return os.path.realpath(os.path.dirname(os.path.realpath(common)))


def rule_targets(rule):
    """appliesTo case-folded and stripped; 'all' when it is not text or empty (H6: fail toward showing)."""
    target = rule.get("appliesTo")
    target = target.strip().casefold() if isinstance(target, str) else ""
    return target or "all"


def rules_block(directory, task, role):
    """(lines, note) of the rules block for a job of `role` on ledger task `task` (a dict): the active rules whose
    appliesTo is all, one of the role's targets, the task's type or '<tier> tier', highest order first. note: why
    rules.json gives none (for stderr), else None."""
    rules, why = pa.read_rules(directory)
    path = os.path.join(directory, "rules.json")
    if why:
        return (["Space rules for this job: rules.json not readable ({}); ask the Project Agent before you "
                 "start.".format(why)], "rules.json not readable ({})".format(why))
    kind = str(task.get("type") or "").strip().casefold()
    tier = "{} tier".format(str(task.get("tier") or "").strip().casefold())
    own = ROLE_TARGETS[role]
    shown = [r for r in rules if rule_targets(r) in ("all", tier) + own or (kind and rule_targets(r) == kind)]
    if not shown:
        return ["Space rules for this job: none active ({}).".format(path)], None
    times = [h["at"] for r in shown for h in (r.get("history") if isinstance(r.get("history"), list) else [])
             if isinstance(h, dict) and isinstance(h.get("at"), str) and pa.parse_time(h["at"]) is not None]
    stamp = max(times, key=pa.parse_time) if times else "unknown"
    head = "Space rules for this job ({}, active, highest order first; last change {}):".format(path, stamp)
    tail = ("Read each one's text in rules.json before you start and follow it; where this handoff disagrees with an "
            "active rule, follow the rule and say so in your report.")
    lines, size = [head], len(head) + len(tail) + 2
    for n, r in enumerate(shown):
        line = "- " + pa.rule_named(r)
        if rule_targets(r) in own:
            text = pa.rule_text(r)
            line += (". " + text) if text else ""
        more = "- and {} more in rules.json".format(len(shown) - n)
        if size + len(line) + 1 + len(more) + 1 > BLOCK_MAX:
            lines.append(more)
            break
        lines.append(line)
        size += len(line) + 1
    return lines + [tail], None


# ---- the facts of one handoff --------------------------------------------------------------------------------------

class Facts(object):
    pass


def gather(args, directory, agent):
    f = Facts()
    f.kind, f.job, f.directory = args.command, args.job or MAIN, directory
    ledger = pa_hooks.read_ledger(directory)
    task = next((t for t in ledger.get("tasks") or [] if isinstance(t, dict) and t.get("id") == args.task), None)
    if not task:
        raise Refused("{} is not in the ledger".format(args.task))
    f.task, f.title, f.tier = args.task, task.get("title") or "", task.get("tier")
    f.entry = task
    if f.tier not in TIERS:
        raise Refused("{} has no tier in the ledger (low, normal or high)".format(args.task))
    if f.kind == "check" and f.tier != "low":
        raise Refused("{} is {} tier: check is the low tier's; use verify and review (recheck is any tier's)".format(
            args.task, f.tier))
    f.queue_repo = f.queue_job = None
    if f.kind == "queue":
        key, qe = queue_entry(directory, args.task, args.job, args.repo)
        if qe is not None:
            f.queue_repo, f.queue_job = key, qe.get("job") or None
            f.job = f.queue_job or MAIN
    f.label = args.task if f.job == MAIN else "{} {}".format(args.task, f.job)
    # t-192 R2: a recorded job other than the main one has its own check files (VERIFY-<job>.md, REVIEW-<job>.md)
    try:
        f.fjob = pa_hooks.files_job(task, f.job) if f.job != MAIN and f.kind != "queue" else None
    except pa.Problem as e:
        raise Refused(str(e))
    f.vname, f.rname, _g = pa_hooks.check_files(f.fjob)
    entry = next((w for w in task.get("worktrees") or [] if isinstance(w, dict) and w.get("job") == f.job), None)
    f.wt = (entry or {}).get("path") or (task.get("worktree") if f.job == MAIN else None)
    if not f.wt and not f.queue_repo:
        raise Refused("{} has no worktree for job {} in the ledger".format(args.task, f.job))
    f.ev = os.path.join(directory, task.get("evidence") or os.path.join("evidence", args.task))
    f.pa = agent.get("terminal")
    if not f.pa:
        raise Refused("agent.json has no terminal (the Project Agent's address)")
    f.profile = agent.get("profile") or "profile"
    rounds = [w.get("round") for w in task.get("workers") or [] if isinstance(w, dict) and w.get("role") == "build"
              and isinstance(w.get("round"), int)]
    built = max(rounds) if rounds else 1
    f.round = args.round or (built + 1 if f.kind == "fix" else built)
    f.diff = f.kind == "recheck" or bool(args.diff)
    f.prior = f.diff and f.kind in BRIEF_KINDS
    f.items = items_text(args)
    f.flakes = parse_flakes(read_text(os.path.join(directory, FLAKES_FILE)))
    f.notes = []
    if f.kind == "queue":
        return f  # pa-queue brief reads the repository itself: no git here
    f.wt = holder_package(f, agent)
    # git
    f.branch = git(f.wt, "rev-parse", "--abbrev-ref", "HEAD")
    f.head = short(f.wt, "HEAD")
    f.checked, f.checked_in, f.verdict = checked_commit(f.ev, (f.vname, f.rname) if f.fjob else None)
    if args.base:
        f.base, f.base_label = short(f.wt, args.base), "base {}".format(short(f.wt, args.base))
    elif f.diff or f.kind == "fix":
        if not f.checked:
            raise Refused("no 'Checked:' commit in {}/{} or {}; pass --base".format(f.ev, f.rname, f.vname))
        f.base, f.base_label = short(f.wt, f.checked), None
    else:
        f.base = short(f.wt, git(f.wt, "merge-base", "HEAD", MAIN))
        f.base_label = "base {} {}".format(MAIN, f.base)
    if f.checked and f.kind in ("recheck", "fix"):
        f.checked = short(f.wt, f.checked)
    elif f.kind == "fix":
        f.checked = f.base
    f.tests = []
    if f.base and f.kind != "fix":
        f.tests = test_commits(f.wt, f.base)
    # rules and flakes
    rules = pa.read_json_safe(os.path.join(directory, "rules.json")) or {}
    f.few = active_rule(rules, "r-few-mutations") is not None  # t-198 (d-306 Q1 b): ignored, with a note
    f.runs = RUNS
    return f


def holder_package(f, agent):
    """t-192 R3.2: the worktree to hand off. A recorded holder root (the profile's worktree.marker in it, not a git top
    level) stands for the one git repository below it that matches the profile's worktree.repos, with a note; none or
    several are refused. Any other recorded path is itself."""
    try:
        profile = pa.load_profile(agent.get("profile")) if agent.get("profile") else None
    except (pa.Problem, OSError, ValueError):
        profile = None
    parts = pa_hooks.holder_glob(profile)
    if not parts or not os.path.isfile(os.path.join(f.wt, profile["worktree"]["marker"])):
        return f.wt
    root = os.path.realpath(f.wt)
    code, top, _err = pa_hooks.git(root, "rev-parse", "--show-toplevel")
    if not code and top and os.path.realpath(top) == root:
        return f.wt
    import glob
    found = []
    for cand in sorted(glob.glob(os.path.join(glob.escape(root), *parts))):
        real = os.path.realpath(cand)
        if os.path.isdir(cand) and pa_hooks.inside(real, root) and real != root:
            code, top, _err = pa_hooks.git(real, "rev-parse", "--show-toplevel")
            if not code and top and os.path.realpath(top) == real:
                found.append(real)
    if len(found) != 1:
        raise Refused("{} is a holder, not a git repository, and holds {} git repositories matching {}{}: record the "
                      "package path".format(f.wt, len(found) or "no", "/".join(parts), " ({})".format(", ".join(found)) if found else ""))
    f.notes.append("{} is a holder; its package {} is used (record the package path)".format(f.wt, found[0]))
    return found[0]


def items_text(args):
    if args.items_file:
        text = read_text(args.items_file)
        if text is None:
            raise Refused("cannot read {}".format(args.items_file))
        return text.strip()
    return (args.items or "").strip()


# ---- the brief: diff, verification points, previous findings ------------------------------------------------------

def fenced(text):
    """text in a code fence longer than any backtick run inside it, so no line of it can close the fence."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [fence] + text.split("\n") + [fence]


def git_bytes_text(path, *args):
    """git's stdout decoded as UTF-8 with undecodable bytes replaced; Refused on a non-zero exit."""
    code, out, err = pa_hooks.git(path, *args, input=b"")
    if code:
        raise Refused("git {} in {}: {}".format(" ".join(args), path, err or "exit {}".format(code)))
    return out.decode("utf-8", "replace").rstrip("\n")


def diff_lines(f):
    span = "{}..{}".format(f.base, f.head)
    plain = ("--no-color", "--no-ext-diff", "--no-textconv")
    stat = git_bytes_text(f.wt, "diff", "--stat=200", *plain, span)
    if not stat.strip():
        note = "No changes between {} and {}.".format(f.base, f.head)
        return ["## Diff stat", note, "", "## Diff", note, ""]
    lines = ["## Diff stat"] + fenced(stat) + ["", "## Diff"]
    diff = git_bytes_text(f.wt, "diff", *plain, span)
    if len(diff) > DIFF_MAX:
        lines.append("Over {} characters: no hunks here; read the diff with `git diff {}`.".format(DIFF_MAX, span))
    else:
        lines += fenced(diff)
    return lines + [""]


def verification_section(text):
    """The body of the first heading whose title contains 'verification' (any case), up to the next heading of the
    same or a higher level; None when there is no such heading. Lines in fenced code blocks are not headings."""
    lines = text.split("\n")
    code = fenced_rows(lines)
    for i, line in enumerate(lines):
        m = None if i in code else re.match(r"^(#{1,6})\s+(.*)$", line)
        if m and "verification" in m.group(2).casefold():
            level, body = len(m.group(1)), []
            for j in range(i + 1, len(lines)):
                h = None if j in code else re.match(r"^(#{1,6})\s", lines[j])
                if h and len(h.group(1)) <= level:
                    break
                body.append(lines[j])
            return line, "\n".join(body).strip("\n")
    return None


def plan_lines(f):
    path = os.path.join(f.ev, "plan.md")
    lines = ["## Verification points"]
    if os.path.islink(path) and not pa_hooks.inside(path, f.ev):
        return lines + ["{} links outside the evidence folder: not read; read plan.md yourself.".format(path), ""]
    text = read_text(path) if os.path.isfile(path) else None
    found = verification_section(text) if text else None
    if not found:
        return lines + ["plan.md has no verification section; read plan.md.", ""]
    heading, body = found
    return lines + ["From {}, '{}':".format(path, heading)] + fenced(body) + [""]


def findings_lines(f, title):
    """The previous check's findings: from the file the base came from and its sibling, each the part after its last
    Round heading (else the whole file), each capped at FINDINGS_MAX characters."""
    names = (f.checked_in, f.rname if f.checked_in == f.vname else f.vname) if f.checked_in else (f.rname, f.vname)
    lines = [title]
    for name in names:
        path = os.path.join(f.ev, name)
        if os.path.islink(path) and not pa_hooks.inside(path, f.ev):
            lines += ["{} links outside the evidence folder: not read.".format(path), ""]
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        heading, part = last_round(text)
        part = part.strip("\n")
        if len(part) > FINDINGS_MAX:
            part = part[:FINDINGS_MAX] + "\n(cut; read {})".format(path)
        where = "after '{}'".format(heading) if heading else "the whole file"
        lines += ["From {}, {}:".format(path, where)] + fenced(part) + [""]
    if len(lines) == 1:
        lines += ["None: no {} or {} in {}.".format(names[0], names[1], f.ev), ""]
    return lines


def probe_files(directory, round_):
    """The names of the regular files (not symlinks) in directory that are round_'s saved probes, sorted."""
    pattern = re.compile(PROBE_NAME.format(round_))
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted(n for n in names if pattern.fullmatch(n) and not os.path.islink(os.path.join(directory, n))
                  and os.path.isfile(os.path.join(directory, n)))


def fix_lines(f):
    """The fix handoff's findings: the previous check's, as a recheck gets them, and that round's probe files."""
    checked = max(f.round - 1, 1)
    lines = [""] + findings_lines(f, "## Findings to fix")
    probes = probe_files(f.ev, checked)
    if probes:
        lines += ["Probe files of round {} (run each again before you report):".format(checked)]
        lines += ["- " + os.path.join(f.ev, n) for n in probes]
    else:
        lines += ["Probe files of round {}: none in {}.".format(checked, f.ev)]
    return lines + [""]


def brief_lines(f):
    lines = [""] + diff_lines(f) + plan_lines(f)
    if f.prior:
        lines += findings_lines(f, "## Previous findings")
    return lines


def brief_reads(f):
    """The reading line of a handoff that carries the brief."""
    held = "the diff, the plan's verification points and the previous findings" if f.prior else \
        "the diff and the plan's verification points"
    first = "intent.md" if f.tier == "low" else "spec.md"  # low tier has no spec.md
    return ("This file holds {}. Open {}, plan.md or a source file (evidence in {}) only where you need "
            "more.".format(held, first, f.ev))


# ---- text ---------------------------------------------------------------------------------------------------------

def with_items(line, items):
    return "{} {}".format(line, items) if items else line


def flakes_sentence(f):
    if not f.flakes:
        return ""
    return " Known flakes: {}. If only those fail, rerun each failing one alone and say so.".format("; ".join(f.flakes))


def where_line(f):
    extra = []
    if f.tests:
        extra.append("tests {}".format(", ".join(f.tests)))
    if f.base_label and not f.diff:
        extra.append(f.base_label)
    return "Worktree {}, branch {}, HEAD {}{}.".format(f.wt, f.branch, f.head, " ({})".format("; ".join(extra)) if extra else "")


def failing_first(f):
    what = "the tests of {}".format(", ".join(f.tests)) if f.tests else "the new tests"
    overlay = "" if f.kind == "recheck" else " with the tests overlay"
    return "Failing-first: {} fail at {}{} and pass at HEAD ({})".format(what, f.base, overlay, f.runs)


def mutations_line(f, out):
    """t-198: the mutation step's text. None by default; --mutation lists the named ones (up to 3); an active
    r-few-mutations is not read, only noted."""
    if f.few and FEW_NOTE not in f.notes:
        f.notes.append(FEW_NOTE)
    if f.no_mutations:
        return "No mutations (a docs-only or test-only change)."
    if f.named:
        named = "; ".join("({}) {}".format("abc"[i], v) for i, v in enumerate(f.named))  # round 2: no ".." (N1)
        return ("Only the mutations the spec or plan names, each running only the tests that cover it, never the suite "
                "-> {}: {}{} A named one that survives fails its verification point (Must fix). Run no others.".format(
                    out, named, "" if named.endswith(".") else "."))
    return NO_MUTATIONS if later(f) else DEFAULT_MUTATIONS  # a later check lists no test gap


def report_sentence(f, done):
    return ("Report with `hc send {}` when done or stuck, in one line: \"{}\" when done, the blocker when "
            "stuck.".format(f.pa, done))


def check_report(f, name):
    return report_sentence(f, "{} {} r{}: Verdict <pass|must fix (n)>; Must fix <m>, limits <l>, nits <k>; {}".format(
        f.task, KIND_ROLE[f.kind], f.round, os.path.join(f.ev, name)))


def rules_line(f, builder=False, reviewer=False, report=None):
    if builder:
        public = "public repo, nothing {}-specific; ".format(f.profile) if f.public else ""
        done = "{} {} r{}: done, commits <ids>; {}".format(f.task, f.job, f.round, os.path.join(f.ev, "FINDINGS.md"))
        return ("Rules: " + public + HOME_RULES.format("") + "git commands as plain separate commands. Multi-line "
                "scripts in a file under $T, run with sh \"$T\"/x.sh. No rm of a path built by command substitution. "
                "Leave no background process; commit your work; worktree clean at the end. " +
                report_sentence(f, done))
    public = "public repo; " if f.public else ""
    clean = "(worktree clean at the end)" if reviewer else "(mutations reverted, worktree clean at the end)"
    return ("Rules: " + public + HOME_RULES.format(" other than pa-full-suite's own run") +
            "edit and commit nothing {}; git commands as plain separate commands. ".format(clean) +
            CHECKS_SUFFIX.format(f.round) +
            " " + report)


def r(f):
    return "-r{}".format(f.round) if f.round > 1 else ""


def later(f):
    """A check after the job's first: it stays on the fix and lists only a Must fix."""
    return f.kind == "recheck" or f.diff or f.round > 1


def bar_line(f, breaks):
    """The must-fix bar, and what the check lists: every finding on a first check, only a Must fix on a later one
    (in the lines the fix changed on a diff check, in the whole change on a full one)."""
    if f.last:  # the check after the loop's last fix: only safety or security stays a Must fix
        return "Must-fix bar: breaks {}. {}".format(THREAT[len("or "):], LAST)
    if not later(f):
        return "Must-fix bar: breaks {}. {}".format(breaks, FIX_ALL)
    where = "in the lines the fix changed" if f.kind == "recheck" or f.diff else "in the change"
    return "Must-fix bar: breaks {}. {}".format(breaks, LATER.format(where))


def write_line(f, kind, names, who=""):
    """The one form a check writes (pa_hooks.ROUND_FORM, pa_hooks.FINDING): its section heading and finding lines."""
    shared = f.job != MAIN and not getattr(f, "fjob", None)  # a job on the task's worktree writes main's files
    return ("Append a section headed exactly '## Round {} {}{}' to {}{}; end each file with {}. No other heading starts "
            "a round (subsections use '###'); each finding is one line '- F<n> [Must fix|Recorded limit|Nit] <text>'."
            .format(f.round, kind, " " + f.job if shared else "", " and ".join(names), who, ENDING))


def text_check(f):
    rr = r(f)
    return [
        "# {} check (check role, {} tier, round {}, check: full)".format(f.label, f.tier, f.round), "",
        "Fresh context; you are not an author of {0}. Task {0}: {1}. {2}".format(f.label, f.title, brief_reads(f)),
        "{} Full check: the whole diff {}..{}.".format(where_line(f), f.base, f.head),
        "You report; you never fix. The verifier's and reviewer's job in one:",
        "1. pa-full-suite once at HEAD (never under a timeout), output to full-suite-check{}.out.{}".format(rr, flakes_sentence(f)),
        "2. {} -> check-failing-first{}.out.".format(failing_first(f), rr),
        "3. " + mutations_line(f, "check-mut{}.log".format(rr)),
        with_items("4. Review against each intent item{}.".format("" if later(f) else "; " + SIMPLE), f.items),
        bar_line(f, "an intent item, a verification point, " + THREAT),
        write_line(f, "check", (f.vname, f.rname), " ({} has {})".format(f.rname, REVIEWER)),
        "Evidence folder: {}.".format(f.ev), rules_line(f, report=check_report(f, f.rname))]


def text_recheck(f):
    rr, prev = r(f), max(f.round - 1, 1)
    verdict = round_verdict(f)
    if passed(verdict):
        found, closed = "passed with findings to fix", "fixed them"
    else:
        found, closed = "found " + must_count(verdict), "fixed it"
    return [
        "# {} recheck (check role, {} tier, round {}, check: diff)".format(f.label, f.tier, f.round), "",
        "Fresh context; you are not an author of {0}. Task {0}: {1}. The round {2} check at {3} {4}; round {5} {6}: "
        "read FINDINGS.md, DECISIONS.md, build.log 'Round {5}'. {7}".format(
            f.label, f.title, prev, f.base, found, f.round, closed, brief_reads(f)),
        "{} Diff check: {}..{}.".format(where_line(f), f.base, f.head),
        "You report; you never fix.",
        "1. pa-full-suite once at HEAD (never under a timeout), output to full-suite-check{}.out.{}".format(rr, flakes_sentence(f)),
        "2. {} -> check-failing-first{}.out.".format(failing_first(f), rr),
        "3. " + mutations_line(f, "check-mut{}.log".format(rr)),
        with_items("4. Review: say whether each finding of round {} is closed.".format(prev), f.items),
        bar_line(f, BREAKS_BUILD),
        write_line(f, "check", (f.vname, f.rname), " ({}'s has {})".format(f.rname, REVIEWER)),
        "Evidence folder: {}.".format(f.ev), rules_line(f, report=check_report(f, f.rname))]


def text_fix(f):
    hooks = pa_hooks.find_task(f.wt) or {}
    installed = " Hooks installed." if hooks.get("task") == f.task else ""
    suite = ("pa-full-suite once at the end of the Test phase, before the commit." if f.tier == "high"
             else "No pa-full-suite.")
    src = f.checked_in or f.rname
    other = f.vname if src == f.rname else f.rname
    verdict = round_verdict(f)
    if f.checked_in and passed(verdict):
        found = "passed with findings to fix: read {}/{} (and {})".format(f.ev, src, other)
    else:
        found = "found {}: read {}/{} (and {})".format(
            must_count(verdict) if f.checked_in else "Must fix findings", f.ev, src, other)
    only = "Fix every finding listed below: Must fix, Recorded limits and Nits."
    return [
        "# {} fix (build role, {} tier, round {})".format(f.label, f.tier, f.round), "",
        "Task {}: {}. The check at {} {}. Also read plan.md, FINDINGS.md, DECISIONS.md.".format(
            f.label, f.title, f.checked, found),
        "Worktree {}, branch {}, HEAD {}.{}".format(f.wt, f.branch, f.head, installed),
        with_items(only, f.items),
        "1. A test first that fails at {}: commit it while failing. 2. The fix. 3. Affected tests ({}). {} 4. "
        "Self-check (worker.md build role) before the report. 5. Append a 'Round {}' section to FINDINGS.md, "
        "DECISIONS.md and build.log with real output. Commit; report commit ids and files touched.".format(
            f.head, f.runs, suite, f.round),
        "Evidence folder: {}.".format(f.ev), rules_line(f, builder=True)]


def text_verify(f):
    sfx = ("-" + f.job if f.job != MAIN else "") + r(f)
    write = write_line(f, "verify", (f.vname,))
    scope = "Diff: {}..{}.".format(f.base, f.head) if f.diff else "Full: the whole diff {}..{}.".format(f.base, f.head)
    return [
        "# {} verifier (verifier role, {} tier, round {}, check: {})".format(f.label, f.tier, f.round, "diff" if f.diff else "full"), "",
        "Fresh context; you are not an author of {0}. Task {0}: {1}. {2}".format(f.label, f.title, brief_reads(f)),
        "{} {}".format(where_line(f), scope),
        "You report; you never fix.",
        "1. pa-full-suite once at HEAD (never under a timeout), output to full-suite-verify{}.out.{}".format(sfx, flakes_sentence(f)),
        "2. {} -> verify{}-failing-first.out.".format(failing_first(f), sfx),
        "3. " + mutations_line(f, "verify{}-mut.log".format(sfx)),
        with_items("4. Each verification point in plan.md: met or not, with the proof.", f.items),
        bar_line(f, BREAKS_BUILD), write,
        "Evidence folder: {}.".format(f.ev), rules_line(f, report=check_report(f, f.vname))]


def text_review(f):
    write = write_line(f, "review", (f.rname,), " with {}".format(REVIEWER))
    scope = ("Review the diff {}..{} against the plan.".format(f.base, f.head) if f.diff
             else "Review the whole diff {}..{} against the plan.".format(f.base, f.head))
    f.tests = []  # a reviewer runs no failing-first: the header names the base only
    return [
        "# {} reviewer (reviewer role, {} tier, round {}, check: {})".format(f.label, f.tier, f.round, "diff" if f.diff else "full"), "",
        "Fresh context; you are not an author of {0}. Task {0}: {1}. {2}".format(f.label, f.title, brief_reads(f)),
        with_items("{} {}".format(where_line(f), scope), f.items),
        "Run no suite (the verifier runs it); single tests only if you need them." +
        ("" if later(f) else " Also {}.".format(SIMPLE)),
        bar_line(f, BREAKS_BUILD), write,
        "Evidence folder: {}.".format(f.ev), rules_line(f, reviewer=True, report=check_report(f, f.rname))]


def text_queue(f, repo):
    if f.queue_repo:
        brief = queue_brief(f.directory, f.queue_repo, f.task, f.queue_job)
    else:
        brief = queue_brief(f.directory, repo or main_checkout(f.wt), f.task, None if f.job == MAIN else f.job)
    lines = [brief, ""]
    if f.items:
        lines += [f.items, ""]
    lines.append((flakes_sentence(f).strip() + " " if f.flakes else "") +
                 "The Reviewer: line must be your own terminal address exactly as `echo $HC_TERMINAL_ID` prints it, "
                 "nothing else. Rules: edit and commit nothing; no push, merge or install; open no file under ~/.claude, "
                 "~/.codex or ~/.config/herdr-app; start no Claude session; git commands as plain separate commands. "
                 "Leave no background process.")
    return lines


def file_name(f):
    base = "check" if f.kind == "recheck" else f.kind
    job = "-" + f.job if f.job != MAIN else ""
    rr = "" if f.kind == "queue" or f.round <= (2 if f.kind == "fix" else 1) else "-r{}".format(f.round)
    return "handoff-{}{}{}.md".format(base, job, rr)


# ---- command ------------------------------------------------------------------------------------------------------

def cmd_write(args, named):
    directory, agent = pa.space_for_command(args.space)
    f = gather(args, directory, agent)
    f.public, f.logic, f.no_mutations, f.named, f.last = args.public, args.logic, args.no_mutations, named, args.last
    builders = {"check": text_check, "recheck": text_recheck, "fix": text_fix, "verify": text_verify,
                "review": text_review}
    lines = text_queue(f, args.repo) if f.kind == "queue" else builders[f.kind](f)
    block, note = rules_block(directory, f.entry, KIND_ROLE[f.kind])
    brief = brief_lines(f) if f.kind in BRIEF_KINDS else fix_lines(f) if f.kind == "fix" else []
    lines[-1:] = brief + block + lines[-1:]  # before the last line (the Rules: and report line)
    if note:
        f.notes.append(note)
    path = os.path.join(f.ev, file_name(f))
    if os.path.exists(path) and not args.force:
        raise Refused("{} is there; pass --force to write it again".format(path))
    os.makedirs(f.ev, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    for note in f.notes:
        print("pa-handoff: note: {}".format(note), file=sys.stderr)
    print(path)
    return 0


def cmd_rules(args):
    """pa-handoff rules <task> --role <role>: the rules block on stdout, a note on stderr; writes nothing."""
    directory, _agent = pa.space_for_command(args.space)
    ledger = pa_hooks.read_ledger(directory)
    task = next((t for t in ledger.get("tasks") or [] if isinstance(t, dict) and t.get("id") == args.task), None)
    if not task:
        raise Refused("{} is not in the ledger".format(args.task))
    lines, note = rules_block(directory, task, args.role)
    if note:
        print("pa-handoff: note: {}".format(note), file=sys.stderr)
    print("\n".join(lines))
    return 0


def parser():
    p = argparse.ArgumentParser(prog="pa-handoff", description="Write a worker's handoff (t-169).",
                                allow_abbrev=False)  # t-198 R9: no option is read from a prefix
    p.add_argument("command", choices=KINDS + ("rules",))
    p.add_argument("--role", help="rules: the job's role ({})".format(", ".join(ROLES)))
    p.add_argument("task")
    p.add_argument("--job", help="the job (its worktrees entry); default main")
    p.add_argument("--base", help="the base commit (a fix: the checked commit)")
    p.add_argument("--round", type=int, help="default: the task's highest build round (a fix: one more)")
    p.add_argument("--diff", action="store_true", help="verify or review: a diff check from the checked commit")
    p.add_argument("--last", action="store_true", help="a check after the loop's last fix: only safety is a Must fix")
    p.add_argument("--logic", action="store_true",
                   help="accepted for older commands; changes nothing (name a mutation with --mutation)")
    p.add_argument("--no-mutations", action="store_true", help="no mutations (a docs-only or test-only change)")
    p.add_argument("--mutation", action="append", metavar="TEXT",
                   help="check, recheck, verify: a mutation the spec or plan names (up to {})".format(MUTATION_MAX))
    p.add_argument("--public", action="store_true", help="the repository is public (the Rules line says so)")
    items = p.add_mutually_exclusive_group()
    items.add_argument("--items", help="the Project Agent's judgement lines")
    items.add_argument("--items-file", help="a file with them")
    p.add_argument("--repo", help="queue: the repository's main checkout (default: the worktree's)")
    p.add_argument("--space")
    p.add_argument("--force", action="store_true", help="write over an existing handoff")
    return p


def main(argv=None):
    args = parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        pa.ident(args.task, "task id")
        named = named_mutations(args)
        if args.command == "rules":
            given = [o for o in FILE_OPTIONS if getattr(args, o) not in (None, False)]
            if given:
                raise pa.Problem("rules takes only <task>, --role and --space (not --{})".format(given[0].replace("_", "-")))
            if args.role not in ROLES:
                raise pa.Problem("--role must be one of {} (got {!r})".format(", ".join(ROLES), args.role))
            return cmd_rules(args)
        if args.role is not None:
            raise pa.Problem("--role is for pa-handoff rules")
        if args.last and args.command not in BRIEF_KINDS:
            raise pa.Problem("--last is for check, recheck, verify and review")
        if args.job:
            pa.ident(args.job, "job")
        return cmd_write(args, named)
    except Refused as r:
        print("pa-handoff: refused: {}".format(r), file=sys.stderr)
        return 1
    except pa.Problem as e:
        print("pa-handoff: {}".format(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

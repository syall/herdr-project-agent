#!/usr/bin/env python3
"""The change requests (CRs) and pull requests (PRs) of a space's tasks (t-213). Python standard library only (3.7+).

  pa-reviews refresh <state folder>   read every review the space's tasks name and write <state>/reviews.json
  pa-reviews refresh <state folder> --key <key>   read only that review (a row key the tasks name; else exit 1, nothing
                                      written) and replace only its row; the other rows stay, the file-level
                                      fields (written, machine, error, warning, more) are this run's

The reviews are the ones the tasks of ledger.json and ledger-archive.json name in `changeRequest` (`url`, `id`) or
`links[].url`, at most MAX_REVIEWS (tasks newest `updated` first). A GitHub PR link is recognised here; a CR link only
by the space's profile (profile.json, the profile agent.json names):

  "reviewLinks":  {"id": "<regex a CR id matches>", "url": "^https://<host>/<regex a CR url matches, group 1 its id>",
                   "link": "<optional: the CR's url, {0} for its id>"}
  "reviewReader": {"argv": ["<program on PATH, /absolute or ~/path>", "<arg>", ...],
                   "signIn": {"match": "<regex on its error text>", "line": "<the row's line, {machine} for the host>"},
                   "notFound": "<regex on its error text>",
                   "throttled": "<optional: regex on its error text when the service refused the rate>",
                   "paceSeconds": <optional: a number 0..10, the least gap between two CR reads; else 0>}

A CR is read by running reviewReader.argv with the CR's id as one more argument. On success it exits 0 and prints one
JSON object: {"state": "draft|open|merged|closed|unknown", "title", "approvals": {"given", "needed"},
"unresolved", "checks": {"state": "passing|failing|pending|none", "failed": [names]}, "updated": "<UTC>"}; any field but
state may be null or absent. Else it exits non-zero with its reason on stderr.

CR reads run one after another, each start at least paceSeconds after the previous CR read (each try) ended. A read
that exits non-zero with a stderr that matches throttled and not signIn is read again after BACKOFF[i] seconds, each
wait only when the run's deadline leaves it plus CALL_TIMEOUT; still throttled after every wait, it and every later CR
of the run get CR_STOPPED; a wait the deadline does not leave keeps the throttle's own line and every later CR of the
run is not read ("not refreshed this run"). PRs are still read either way. A CR last read draft whose read now matches notFound is a discarded draft:
state closed, no error. Without reviewLinks (id and url) no CR
is listed; the url regex must start with a literal ^https://<host>/ (HOST_ANCHOR, host of dot-separated labels
that start and end with a letter or digit), else no CR is listed either; without
a usable reviewReader the CRs are listed and not read. A CR url is https on that host with a path of printable ASCII
without ? # % @ \\ or a . or .. segment, and every CR key matches CR_KEY and the id regex (the panel's reviews.js
parseReview reads links the same way; tests/samples/review-refs.json is their shared table). A row's url is the link for
its key when that parses back to the key, else the url a task names; a CR named only by id has no url without one.

Every value read from reviews.json, ledger.json, ledger-archive.json and reviews.lock is type-checked before it is used
as a key, compared or kept: a wrong type is skipped or reads as absent, never a crash.

A PR is read with one `gh api graphql` of PR_QUERY (a query; nothing here writes to a review). Ids reach an argv only
after the parse below. The environment passes through unchanged. A review read merged or closed is not read again.

reviews.json (version 1) is written by temp file and os.replace, under reviews.lock (one run per space; a lock older
than LOCK_STALE seconds or whose pid is gone is taken over; two runs taking over the same stale lock at once may
both run, and the later write wins). Exit 0 written, 1 not written, 64 usage.
"""
import datetime
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True

VERSION = 1
MAX_REVIEWS = 50
CALL_TIMEOUT = 30
RUN_TIMEOUT = 180
BACKOFF = (5, 15)  # seconds before each retry of a throttled CR read
PACE_MAX = 10
CR_STOPPED = "CR rate limit; the next refresh tries again"
LOCK_STALE = 300
OUT_MAX = 1 << 20  # a reader's stdout past this is stopped and reads as an answer not understood
ERR_MAX = 1 << 16  # its stderr past this is read and dropped
LINE_MAX = 160
TITLE_MAX = 200
STATES = ("draft", "open", "merged", "closed", "unknown")
FINAL = ("merged", "closed")
CHECK_STATES = ("passing", "failing", "pending", "none")
DECISIONS = ("APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED")
KEEP = ("title", "state", "approvals", "decision", "unresolved", "checks", "updated", "fetched")
LOCK_FILE = "reviews.lock"
OUT_FILE = "reviews.json"
USAGE = "usage: pa-reviews refresh <absolute state folder of a space> [--key <review key>]"
KEY_MAX = 200

PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100})/pull/([1-9][0-9]{0,8})/?")
CR_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
HOST_ANCHOR = re.compile(r"\^https://((?:[A-Za-z0-9-]|\\\.)+)(?:/|\\/)")  # the panel's HOST_ANCHOR
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*")
NO_LINKS = (None, None, None, None)
SAFE_URL = re.compile(r"https://[A-Za-z0-9.-]+(?:/[!-~]*)?")
UTC_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z")
RATE = re.compile(r"rate limit|HTTP 429|X-RateLimit-Remaining: 0", re.I)
GH_SIGN_IN = re.compile(r"gh auth login|not logged in|authentication required|HTTP 401", re.I)
GH_NOT_FOUND = re.compile(r"Could not resolve to|NOT_FOUND|HTTP 404", re.I)

PR_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      title state isDraft merged updatedAt reviewDecision
      latestReviews(first: 100) { nodes { state } }
      reviewThreads(first: 100) { nodes { isResolved } }
      commits(last: 1) { nodes { commit { statusCheckRollup { state
        contexts(first: 100) { nodes { __typename
          ... on CheckRun { name status conclusion }
          ... on StatusContext { context state } } } } } } }
    }
  }
}"""
FAILED_RUN = ("FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR")
FAILED_STATUS = ("FAILURE", "ERROR")


class Usage(Exception):
    pass


class Refused(Exception):
    pass


def clock():
    return time.time()


def sleep(seconds):
    time.sleep(seconds)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pa_home():
    return os.environ.get("HERDR_PA_HOME") or os.path.join(os.path.expanduser("~"), ".config", "herdr-pa")


def clean(text, limit=LINE_MAX):
    """The first non-empty line of text, control characters removed, at most limit characters."""
    if not isinstance(text, str):
        return ""
    for line in text.splitlines():
        line = "".join(c for c in line if c.isprintable()).strip()
        line = re.sub(r"\s+", " ", line)
        if line:
            return line[:limit]
    return ""


def read_json(path):
    """The JSON value of a regular file (not a symlink), or None when it is missing or broken."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        with os.fdopen(fd) as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError):
        return None


# ---- R1: which reviews ---------------------------------------------------------------------------

def review_links(profile):
    """The profile's CR patterns as (id regex, url regex, link template, host); NO_LINKS unless id and url compile and
    url starts with a literal ^https://<host>/."""
    spec = profile.get("reviewLinks") if isinstance(profile, dict) else None
    if not isinstance(spec, dict) or not isinstance(spec.get("id"), str) or not isinstance(spec.get("url"), str):
        return NO_LINKS
    anchor = HOST_ANCHOR.match(spec["url"])
    host = anchor.group(1).replace("\\.", ".") if anchor else None
    if not host or not HOST.fullmatch(host):
        return NO_LINKS
    try:
        id_rx, url_rx = re.compile(spec["id"]), re.compile(spec["url"])
    except re.error:
        return NO_LINKS
    link = spec.get("link")
    link = link if isinstance(link, str) and link.startswith("https://") and "{0}" in link else None
    return (id_rx, url_rx, link, host)


def safe_url(value):
    """https, a plain host (no user, no port), a path of printable ASCII without ? # % @ \\ and no . or .. segment."""
    return (SAFE_URL.fullmatch(value) is not None and not re.search(r"[?#%@\\]", value)
            and not any(p in (".", "..") for p in value[8:].split("/")))


def parse(value, links):
    """(key, kind, url) for a PR url, a CR url or a CR id; None for anything else. A CR's url is the profile's link
    for its key when that parses back to the key (else the url as written, rstrip /; None for a bare id)."""
    if not isinstance(value, str) or not value:
        return None
    m = PR_URL.fullmatch(value)
    if m:
        owner, repo, number = m.groups()
        if repo in (".", ".."):
            return None
        return ("%s/%s#%s" % (owner.lower(), repo.lower(), number), "pr",
                "https://github.com/%s/%s/pull/%s" % (owner, repo, number))
    id_rx, url_rx, link, host = links
    if id_rx is None:
        return None

    def is_id(k):
        return isinstance(k, str) and CR_KEY.fullmatch(k) is not None and id_rx.search(k) is not None

    def cr_key(u):
        if not safe_url(u) or not u.startswith("https://%s/" % host):
            return None
        m = url_rx.search(u)
        key = m.group(1) if m and m.re.groups >= 1 else None
        return key if is_id(key) else None
    if safe_url(value):
        key = cr_key(value)
        if key is None:
            return None
        url = value.rstrip("/")
    elif is_id(value):
        key, url = value, None
    else:
        return None
    if link and cr_key(link.replace("{0}", key)) == key:
        url = link.replace("{0}", key)
    return (key, "cr", url)


def task_refs(t):
    cr = t.get("changeRequest")
    if isinstance(cr, dict):
        for k in ("url", "id"):
            if isinstance(cr.get(k), str):
                yield cr[k]
    links = t.get("links")
    if isinstance(links, list):
        for link in links:
            if isinstance(link, dict) and isinstance(link.get("url"), str):
                yield link["url"]


def collect(tasks, links):
    """The reviews tasks name, tasks newest `updated` first: ([{key, kind, url, tasks}], how many more)."""
    if not isinstance(tasks, list):
        return [], 0
    tasks = [t for t in tasks if isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"]]
    tasks.sort(key=lambda t: t.get("updated") if isinstance(t.get("updated"), str) else "", reverse=True)
    rows = {}
    for t in tasks:
        for ref in task_refs(t):
            got = parse(ref, links)
            if not got:
                continue
            key, kind, url = got
            row = rows.setdefault(key, {"key": key, "kind": kind, "url": url, "tasks": []})
            row["url"] = row["url"] or url
            if t["id"] not in row["tasks"]:
                row["tasks"].append(t["id"])
    return capped(list(rows.values()))


def capped(rows):
    """(the first MAX_REVIEWS rows, how many more): one cap for both paths of refresh."""
    return rows[:MAX_REVIEWS], max(0, len(rows) - MAX_REVIEWS)


# ---- R2: the command -----------------------------------------------------------------------------

def state_folder(argv):
    """(the state folder, the --key word or None)."""
    if len(argv) not in (2, 4) or argv[0] != "refresh":
        raise Usage(USAGE)
    key = None
    if len(argv) == 4:
        key = argv[3]
        if argv[2] != "--key" or not isinstance(key, str) or not 0 < len(key) <= KEY_MAX or not key.isprintable() \
                or key.startswith("-"):
            raise Usage(USAGE)
    path = argv[1]
    if not isinstance(path, str) or not path or path.startswith("-") or not os.path.isabs(path):
        raise Usage(USAGE)
    if not path.isprintable() or ".." in path.split(os.sep):
        raise Usage(USAGE)
    real = os.path.realpath(path)
    spaces = os.path.realpath(os.path.join(pa_home(), "spaces"))
    if os.path.dirname(real) != spaces or not os.path.isdir(real):
        raise Usage("pa-reviews: not a space's state folder: " + clean(path))
    if not os.path.isfile(os.path.join(real, "agent.json")):
        raise Usage("pa-reviews: no agent.json in " + clean(path))
    return real, key


def pid_alive(pid):
    """True for a live process; False for a value that is not a pid."""
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid < 1 << 31:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def lock_start(start):
    """A lock's start time, or None when it is not a finite number of the past."""
    if not isinstance(start, (int, float)) or isinstance(start, bool):
        return None
    try:
        start = float(start)
    except OverflowError:
        return None
    return start if math.isfinite(start) and start <= time.time() else None


def take_lock(folder):
    """True when this run holds the lock; False when another live run does."""
    path = os.path.join(folder, LOCK_FILE)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            held = read_json(path)
            try:
                age = time.time() - os.lstat(path).st_mtime
            except OSError:
                continue
            pid = held.get("pid") if isinstance(held, dict) else None
            start = lock_start(held.get("start")) if isinstance(held, dict) else None
            if start is not None:
                age = time.time() - start
            live = pid_alive(pid)
            if age <= LOCK_STALE and (live or not isinstance(held, dict)):
                return False
            try:
                os.unlink(path)
            except OSError:
                pass
            continue
        with os.fdopen(fd, "w") as f:
            json.dump({"pid": os.getpid(), "start": time.time()}, f)
        return True
    return False


def drop_lock(folder):
    path = os.path.join(folder, LOCK_FILE)
    held = read_json(path)
    if isinstance(held, dict) and held.get("pid") == os.getpid():
        try:
            os.unlink(path)
        except OSError:
            pass


def space_profile(folder):
    agent = read_json(os.path.join(folder, "agent.json"))
    name = agent.get("profile") if isinstance(agent, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return {}
    try:
        with open(os.path.join(pa_home(), "profiles", name, "profile.json")) as f:
            p = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    return p if isinstance(p, dict) else {}


def reader_of(profile):
    """The profile's CR reader: {argv, signIn (regex, line) or None, notFound and throttled regex or None, pace (seconds
    0..PACE_MAX, 0 when absent or not such a number)}, or None."""
    spec = profile.get("reviewReader")
    if not isinstance(spec, dict):
        return None
    argv = spec.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        return None
    if "/" in argv[0] and not argv[0].startswith(("/", "~/")):
        return None  # a relative path would resolve against the caller's folder

    def rx(v):
        try:
            return re.compile(v) if isinstance(v, str) and v else None
        except re.error:
            return None
    sign = spec.get("signIn") if isinstance(spec.get("signIn"), dict) else {}
    line = sign.get("line") if isinstance(sign.get("line"), str) else None
    sign_rx = rx(sign.get("match"))
    pace = spec.get("paceSeconds")
    usable = isinstance(pace, (int, float)) and not isinstance(pace, bool) and math.isfinite(pace) and 0 <= pace <= PACE_MAX
    return {"argv": argv, "signIn": (sign_rx, line) if sign_rx and line else None, "notFound": rx(spec.get("notFound")),
            "throttled": rx(spec.get("throttled")), "pace": pace if usable else 0}


class Run:
    def __init__(self, machine):
        self.machine = machine
        self.deadline = clock() + RUN_TIMEOUT
        self.gh_stopped = None
        self.cr_stopped = None
        self.last_cr_end = None
        self.limit = CALL_TIMEOUT

    def timeout_line(self):
        return "timed out after %d s" % max(1, round(self.limit))

    def call(self, argv):
        """(code, stdout, stderr) of argv, or ("missing" | "timeout" | "too long", "", ""). stdout is read up to
        OUT_MAX (past it the call is stopped: "too long"), stderr up to ERR_MAX (the rest is read and dropped)."""
        prog = argv[0]
        if prog.startswith("~"):
            prog = os.path.expanduser(prog)
        found = prog if os.sep in prog else shutil.which(prog)
        if not found or not os.access(found, os.X_OK) or os.path.isdir(found):
            return "missing", "", ""
        self.limit = limit = min(CALL_TIMEOUT, max(0.1, self.deadline - clock()))
        end = clock() + limit
        try:
            p = subprocess.Popen([found] + argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, start_new_session=True)
        except OSError:
            return "missing", "", ""
        out, err, over = bytearray(), bytearray(), threading.Event()

        def drain(stream, buf, cap, stop):
            while True:
                try:
                    chunk = os.read(stream.fileno(), 65536)
                except OSError:
                    return
                if not chunk:
                    return
                if len(buf) + len(chunk) > cap and stop:
                    over.set()
                    return
                buf += chunk[:max(0, cap - len(buf))]
        readers = [threading.Thread(target=drain, args=(p.stdout, out, OUT_MAX, True), daemon=True),
                   threading.Thread(target=drain, args=(p.stderr, err, ERR_MAX, False), daemon=True)]
        for r in readers:
            r.start()
        readers[0].join(max(0, end - clock()))
        if not over.is_set():
            readers[1].join(max(0, end - clock()))
        done = not over.is_set() and not any(r.is_alive() for r in readers)
        if done:
            try:
                p.wait(max(0.01, end - clock()))
            except subprocess.TimeoutExpired:
                done = False
        if not done:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
            for r in readers:
                r.join(1)
        for stream, r in zip((p.stdout, p.stderr), readers):
            if not r.is_alive():  # a reader still blocked on its fd keeps it (an escaped grandchild holds the pipe)
                stream.close()
        if not done:
            return ("too long" if over.is_set() else "timeout"), "", ""
        return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def missing_line(argv, machine):
    return "%s is not installed on %s" % (clean(os.path.basename(argv[0]), 60), machine)


def json_object(text):
    try:
        v = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return v if isinstance(v, dict) else None


def count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def fields_of(answer):
    """The row fields of a CR reader's answer, or None when its state is not one of STATES."""
    state = answer.get("state")
    if state not in STATES:
        return None
    title = answer.get("title")
    ap = answer.get("approvals")
    approvals = None
    if isinstance(ap, dict) and count(ap.get("given")) is not None and (ap.get("needed") is None or count(ap.get("needed")) is not None):
        approvals = {"given": ap["given"], "needed": ap.get("needed")}
    ch = answer.get("checks")
    checks = None
    if isinstance(ch, dict) and ch.get("state") in CHECK_STATES:
        failed = ch.get("failed") if isinstance(ch.get("failed"), list) else []
        checks = {"state": ch["state"], "failed": [clean(f, 80) for f in failed if isinstance(f, str) and clean(f, 80)][:20]}
    updated = answer.get("updated")
    return {"state": state, "title": clean(title, TITLE_MAX) or None if isinstance(title, str) else None,
            "approvals": approvals, "decision": None, "unresolved": count(answer.get("unresolved")),
            "checks": checks, "updated": updated if isinstance(updated, str) and UTC_TIME.fullmatch(updated) else None}


def read_cr(run, reader, key):
    """(fields, None, True, None) or (None, error line, keep approvals, None | "throttled" | "notFound")."""
    if reader is None:
        return None, "no CR reader in this space's profile", True, None
    code, out, err = run.call(reader["argv"] + [key])
    if code == "missing":
        return None, missing_line(reader["argv"], run.machine), True, None
    if code == "timeout":
        return None, run.timeout_line(), True, None
    if code == "too long":
        return None, "CR answer not understood", False, None
    if code != 0:
        if reader["signIn"] and reader["signIn"][0].search(err):
            return None, clean(reader["signIn"][1].replace("{machine}", run.machine)), True, None
        failed = clean(err) or clean(out) or "%s failed (exit %s)" % (clean(os.path.basename(reader["argv"][0]), 60), code)
        if reader["throttled"] and reader["throttled"].search(err):
            return None, failed, True, "throttled"
        if reader["notFound"] and reader["notFound"].search(err):
            return None, "%s not found or not visible to you" % key, True, "notFound"
        return None, failed, True, None
    answer = json_object(out)
    fields = fields_of(answer) if answer is not None else None
    if fields is None:
        return None, "CR answer not understood", False, None
    return fields, None, True, None


def read_cr_paced(run, reader, key):
    """read_cr after the pace since the previous CR read ended, again after each BACKOFF wait while it is throttled and
    the deadline leaves the wait plus CALL_TIMEOUT; still throttled after every wait, it stops the CR reads of the run;
    a wait the deadline does not leave returns the throttle's line and leaves the later CR reads not refreshed."""
    pace = reader["pace"] if reader else 0
    for wait in BACKOFF + (None,):
        if pace and run.last_cr_end is not None:
            gap = run.last_cr_end + pace - clock()
            if gap > 0:
                if clock() + gap >= run.deadline:
                    return None, "not refreshed this run", True, None
                sleep(gap)
        result = read_cr(run, reader, key)
        run.last_cr_end = clock()
        if result[3] != "throttled":
            return result
        if wait is None:
            break
        if run.deadline - clock() <= wait + CALL_TIMEOUT:
            run.cr_stopped = "not refreshed this run"
            return result
        sleep(wait)
    run.cr_stopped = CR_STOPPED
    return None, CR_STOPPED, True, "throttled"


def pr_checks(pr):
    nodes = ((pr.get("commits") or {}).get("nodes") or [])
    rollup = None
    if nodes and isinstance(nodes[-1], dict):
        rollup = (nodes[-1].get("commit") or {}).get("statusCheckRollup")
    if not isinstance(rollup, dict):
        return {"state": "none", "failed": []}
    state = {"SUCCESS": "passing", "FAILURE": "failing", "ERROR": "failing", "PENDING": "pending",
             "EXPECTED": "pending"}.get(rollup.get("state"), "none")
    failed = []
    for c in ((rollup.get("contexts") or {}).get("nodes") or []):
        if not isinstance(c, dict):
            continue
        if c.get("__typename") == "CheckRun" and c.get("conclusion") in FAILED_RUN:
            failed.append(clean(c.get("name"), 80))
        elif c.get("__typename") == "StatusContext" and c.get("state") in FAILED_STATUS:
            failed.append(clean(c.get("context"), 80))
    return {"state": state, "failed": [f for f in failed if f][:20]}


def pr_fields(pr):
    state = pr.get("state")
    if state not in ("OPEN", "CLOSED", "MERGED") or not isinstance(pr.get("title"), str):
        raise ValueError
    if pr.get("merged") is True or state == "MERGED":
        state = "merged"
    elif state == "CLOSED":
        state = "closed"
    else:
        state = "draft" if pr.get("isDraft") is True else "open"
    reviews = (pr.get("latestReviews") or {}).get("nodes") or []
    threads = (pr.get("reviewThreads") or {}).get("nodes") or []
    updated = pr.get("updatedAt")
    return {"state": state, "title": clean(pr["title"], TITLE_MAX) or None,
            "approvals": {"given": sum(1 for r in reviews if isinstance(r, dict) and r.get("state") == "APPROVED"),
                          "needed": None},
            "decision": pr.get("reviewDecision") if pr.get("reviewDecision") in DECISIONS else None,
            "unresolved": sum(1 for t in threads if isinstance(t, dict) and t.get("isResolved") is False),
            "checks": pr_checks(pr),
            "updated": updated if isinstance(updated, str) and UTC_TIME.fullmatch(updated) else None}


def read_pr(run, key, url):
    if run.gh_stopped:
        return None, run.gh_stopped, True
    owner, repo, number = PR_URL.fullmatch(url).groups()
    code, out, err = run.call(["gh", "api", "graphql", "-f", "query=" + PR_QUERY, "-f", "owner=" + owner,
                               "-f", "name=" + repo, "-F", "number=" + number])
    if code == "missing":
        return None, missing_line(["gh"], run.machine), True
    if code == "timeout":
        return None, run.timeout_line(), True
    if code == "too long":
        return None, "GitHub answer not understood", True
    if code != 0:
        if RATE.search(err):
            run.gh_stopped = "GitHub rate limit; the next refresh tries again"
            return None, run.gh_stopped, True
        if GH_SIGN_IN.search(err):
            return None, "GitHub sign-in needed on %s: run gh auth login" % run.machine, True
        if GH_NOT_FOUND.search(err):
            return None, "%s not found or not visible to you" % key, True
        return None, clean(err) or clean(out) or "gh failed (exit %s)" % code, True
    answer = json_object(out)
    try:
        repo_v = answer["data"]["repository"]
        if repo_v is None or (isinstance(repo_v, dict) and repo_v.get("pullRequest", False) is None):
            return None, "%s not found or not visible to you" % key, True
        return pr_fields(repo_v["pullRequest"]), None, True
    except (TypeError, KeyError, ValueError, AttributeError):
        return None, "GitHub answer not understood", True


def kept(old):
    """The KEEP fields of a previous row, each checked as a fresh answer's is (a wrong type reads as absent)."""
    row = fields_of(dict(old, state=old.get("state") if old.get("state") in STATES else "unknown"))
    row["decision"] = old.get("decision") if old.get("decision") in DECISIONS else None
    fetched = old.get("fetched")
    row["fetched"] = fetched if isinstance(fetched, str) and UTC_TIME.fullmatch(fetched) else None
    return row


def kept_item(old, links):
    """A previous row kept as it stands (ledger.json not readable): its key, kind and url parsed again, its tasks
    non-empty str ids and its fields checked by kept(); None when the key, kind and url do not parse back."""
    key, kind = old.get("key"), old.get("kind")
    got = parse(old.get("url"), links)
    if kind == "cr" and (not got or got[:2] != (key, kind)):
        got = parse(key, links)
    if not got or got[:2] != (key, kind):
        return None
    tasks = old.get("tasks") if isinstance(old.get("tasks"), list) else []
    row = {"key": key, "kind": kind, "url": got[2], "tasks": [t for t in tasks if isinstance(t, str) and t]}
    row.update(kept(old))
    row["error"] = clean(old.get("error")) or None
    return row


def build_items(found, previous, run, reader):
    items = []
    for f in found:
        old = previous.get(f["key"])
        old = old if isinstance(old, dict) and old.get("kind") == f["kind"] else {}
        row = {"key": f["key"], "kind": f["kind"], "url": f["url"], "tasks": f["tasks"]}
        row.update(kept(old))
        row["error"] = clean(old.get("error")) or None
        if row["state"] in FINAL and row["fetched"] and not row["error"]:
            items.append(row)
            continue
        if clock() >= run.deadline:
            row["error"] = "not refreshed this run"
            items.append(row)
            continue
        why = None
        if f["kind"] != "cr":
            fields, error, keep_approvals = read_pr(run, f["key"], f["url"])
        elif run.cr_stopped:
            fields, error, keep_approvals = None, run.cr_stopped, True
        else:
            fields, error, keep_approvals, why = read_cr_paced(run, reader, f["key"])
        if why == "notFound" and row["state"] == "draft":
            row.update(state="closed", fetched=now(), error=None)
        elif fields is not None:
            row.update(fields)
            row["fetched"] = now()
            row["error"] = None
        else:
            row["error"] = error
            if not keep_approvals:
                row["approvals"] = None
        items.append(row)
    return items


def write_doc(folder, doc):
    fd, tmp = tempfile.mkstemp(prefix="." + OUT_FILE + ".", dir=folder)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f, indent=1)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, os.path.join(folder, OUT_FILE))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def refresh(folder, key=None):
    """Write reviews.json: every review, or with key only that one's row (Refused when it is not a review of the
    tasks or ledger.json is not readable; the file's other rows stay as they are)."""
    machine = clean(socket.gethostname(), 80) or "this machine"
    prev_doc = read_json(os.path.join(folder, OUT_FILE))
    prev_items = prev_doc.get("items") if isinstance(prev_doc, dict) and isinstance(prev_doc.get("items"), list) else []
    # One row per key, the last one, for both paths (the ledger-unreadable path keeps what the normal path would).
    previous = {i["key"]: i for i in prev_items if isinstance(i, dict) and isinstance(i.get("key"), str)}
    doc = {"version": VERSION, "written": None, "machine": machine, "error": None, "warning": None, "more": 0, "items": []}
    ledger = read_json(os.path.join(folder, "ledger.json"))
    if not isinstance(ledger, dict) or not isinstance(ledger.get("tasks"), list):
        if key is not None:
            raise Refused("ledger.json is not readable")
        doc["error"] = "ledger.json is not readable"
        links = review_links(space_profile(folder))
        rows = [kept_item(i, links) for i in previous.values()]
        doc["items"], doc["more"] = capped([r for r in rows if r])
    else:
        tasks = list(ledger["tasks"])
        archive_path = os.path.join(folder, "ledger-archive.json")
        if os.path.lexists(archive_path):
            archive = read_json(archive_path)
            if isinstance(archive, dict) and isinstance(archive.get("tasks"), list):
                live = {t["id"] for t in tasks if isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"]}
                tasks += [t for t in archive["tasks"]
                          if isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"] and t["id"] not in live]
            else:
                doc["warning"] = "ledger-archive.json is not readable; its tasks were not read"
        profile = space_profile(folder)
        found, doc["more"] = collect(tasks, review_links(profile))
        if key is not None:
            found = [f for f in found if f["key"] == key]
            if not found:
                raise Refused("%s is not a review of this space's tasks" % clean(key, 80))
        doc["items"] = build_items(found, previous, Run(machine), reader_of(profile))
    if key is not None and isinstance(prev_doc, dict) and prev_doc.get("version") == VERSION and \
            isinstance(prev_doc.get("items"), list):
        mine = [n for n, i in enumerate(prev_items) if isinstance(i, dict) and i.get("key") == key]
        items = [i for n, i in enumerate(prev_items) if n not in mine]
        items.insert(mine[0] if mine else len(items), doc["items"][0])
        doc["items"] = items
    doc["written"] = now()
    write_doc(folder, doc)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        folder, key = state_folder(argv)
    except Usage as e:
        print(str(e), file=sys.stderr)
        return 64
    try:
        held = take_lock(folder)
    except OSError as e:
        print("pa-reviews: cannot take %s: %s" % (LOCK_FILE, clean(str(e))), file=sys.stderr)
        return 1
    if not held:
        print("pa-reviews: already running for this space")
        return 0
    try:
        refresh(folder, key)
    except Refused as e:
        print("pa-reviews: %s" % e, file=sys.stderr)
        return 1
    except OSError as e:
        print("pa-reviews: cannot write %s: %s" % (OUT_FILE, clean(str(e))), file=sys.stderr)
        return 1
    finally:
        drop_lock(folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())

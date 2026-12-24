#!/usr/bin/env python3
"""pa-know: each space's knowledge base: the person's questions and the Project Agent's answers, searched with the
answered cards, the tasks and the evidence files of every space. Python standard library only (3.7+).

  pa-know ask (--words TEXT | --words-file -) --via chat|slack [--thread TS] [--task T]... [--card C]... [--follows Q]
                [--answer TEXT | --answer-file -]
  pa-know answer <q> (--answer TEXT | --answer-file - | --file EVIDENCE) [--evidence PATH]... [--source SRC]...
                     [--told chat|slack] [--changed TEXT --why TEXT]
  pa-know told <q> --via chat|slack | link <q> (--task T | --card C) | investigating <q> | outdated <q> --words TEXT
  pa-know show <q> [--space ID] [--json] | recent [--space ID] [--days N] [--limit N] [--json]
  pa-know index [--space ID] | search [--space ID] [--machines] [--limit N] [--json] -- <words>...
  pa-know delete <q> --space ID   (the person's command: the record moves to trash/q-<n>@<UTC stamp>/)

Files, in the space's state folder: knowledge/q-<n>.json (one question with every version of its answer),
knowledge/evidence.jsonl (generated from evidence/, safe to delete), knowledge/.lock and knowledge/.highest (the
highest number deleted, so no number is given twice). This tool is the only writer of knowledge/ and writes nothing
else, but for delete's move of a record into trash/. Every write is whole (temporary file, then rename) under the
lock. Write subcommands act on the caller's space and refuse a worker (a task worktree as the folder, or a ledger worker's
terminal); --space is for reads. Every input is checked before anything is written; a
refused input says why in one line and exits 1. A record file that is a symlink or not valid JSON is never written.
Sources (file:, cr:, page:) are recorded, file: ones with their real path and sha256; no content is stored.
Times are UTC.
"""
import argparse
import base64
import binascii
import concurrent.futures
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.parse

sys.dont_write_bytecode = True  # keep tools/ free of caches
import pa  # noqa: E402

KNOW = "knowledge"
INDEX = "evidence.jsonl"
LOCK = ".lock"
HIGHEST = ".highest"
QID = re.compile(r"q-[1-9][0-9]{0,6}\Z", re.ASCII)
QFILE = re.compile(r"q-([1-9][0-9]{0,6})\.json\Z", re.ASCII)
TRASH = "trash"
TRASHED = re.compile(r"q-([1-9][0-9]{0,6})@", re.ASCII)
VIA = ("chat", "slack")
THREAD = re.compile(r"[0-9]{1,12}(\.[0-9]{1,9})?\Z", re.ASCII)
WORDS_MAX, ANSWER_MAX, TEXT_MAX = 4000, 20000, 2000
SOURCE_MAX, SOURCE_BYTES = 2000, 50 << 20
SEARCH_MAX = 500
BODY_MAX = 1 << 20  # text files under this are described by their heading and searched in their body (.md, .txt)
SNIFF = 4096  # a NUL in this many first bytes: not text
WHAT_MAX, LINE_MAX, ANSWER_SHOWN = 120, 160, 300
COMMIT = re.compile(r"[0-9a-fA-F]{7,64}\Z")
CR_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Credentials of well-known public formats a text must not hold (the reason names the kind, never the text).
TOKENS = ((re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "a private key"),
          (re.compile(r"(?<![A-Za-z0-9])xox[abprs]-[A-Za-z0-9-]{8,}"), "a Slack token"),
          (re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}"), "a GitHub token"),
          (re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![0-9A-Z])"), "a cloud access key id"))
KNOWN = {"intent.md": "intent", "spec.md": "spec", "plan.md": "plan", "FINDINGS.md": "findings",
         "DECISIONS.md": "decisions", "VERIFY.md": "verification", "REVIEW.md": "review", "ANSWER.md": "answer",
         "build.log": "build log"}
KINDS = ("questions", "cards", "tasks", "files")
REMOTE = '"$HOME/.local/bin/pa-know" "$@"'  # the whole shell text run on another machine: the words are only its arguments
REMOTE_TIMEOUT = 30
SEARCH_BUDGET = 45  # seconds for a search with --machines, start to answer: under the panel's 60 s


DENY_PATHS = None  # the guard's secret path patterns (pa_hooks.DENY_PATHS), read on first use


class Refused(Exception):
    pass


# ---- checks of what is given ---------------------------------------------------------------------------------------

def text_ok(value, what, cap):
    """value when it is a text a record may hold, else Refused."""
    if value is None:
        raise Refused("{} is missing".format(what))
    if "\0" in value:
        raise Refused("{} holds a NUL character".format(what))
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Refused("{} is not UTF-8".format(what))
    if not value.strip():
        raise Refused("{} is empty".format(what))
    if len(value) > cap:
        raise Refused("{} is longer than {} characters".format(what, cap))
    for pattern, kind in TOKENS:
        if pattern.search(value):
            raise Refused("{} holds what looks like {}: leave credentials out".format(what, kind))
    return value


def stdin_text(what):
    data = sys.stdin.buffer.read(ANSWER_MAX * 4 + 1)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("{} (stdin) is not UTF-8".format(what))


def qid_ok(word):
    if not isinstance(word, str) or not QID.match(word):
        raise Refused("{!r} is not a question id (q-<n>)".format(word))
    return word


def space_ok(word):
    """The state folder of the space named by --space: the id rule, a folder that is not a symlink."""
    if not isinstance(word, str) or not pa.ID.match(word) or word.startswith("-"):
        raise Refused("{!r} is not a space id".format(word))
    directory = os.path.join(pa.ROOT, "spaces", word)
    if os.path.islink(directory) or not os.path.isdir(directory):
        raise Refused("no space {} here".format(word))
    return directory


def number_ok(value, what, low, high):
    if not re.fullmatch(r"[0-9]{1,5}", value or "", re.ASCII) or not low <= int(value) <= high:
        raise Refused("{} must be a whole number from {} to {}".format(what, low, high))
    return int(value)


def profile_of(directory):
    agent = pa.read_json_safe(os.path.join(directory, "agent.json"))
    try:
        return pa.load_profile((agent or {}).get("profile")) if isinstance(agent, dict) else {}
    except (pa.Problem, OSError, ValueError):
        return {}


def deny_paths():
    global DENY_PATHS
    if DENY_PATHS is None:
        import pa_hooks
        DENY_PATHS = pa_hooks.DENY_PATHS
    return DENY_PATHS


def secret_patterns(directory):
    profile = profile_of(directory)
    return [p for p, _ in deny_paths()] + [p for p in (profile or {}).get("secretPaths") or [] if isinstance(p, str)]


def secret(path, patterns):
    """True when path names a secret (the guard's patterns, the profile's secretPaths) or the Slack listener's folder."""
    if "slack-live" in path.lower().split("/"):
        return True
    for p in patterns:
        try:
            if re.search(p, path, re.I):
                return True
        except re.error:
            continue
    return False


def evidence_ok(directory, word, patterns=None):
    """(path relative to the state folder, absolute path) of an evidence file given relative to the state folder or
    absolute: a regular file under evidence/<task>/, reached through no symlink, naming no secret."""
    if not isinstance(word, str) or not word.strip():
        raise Refused("an evidence path is empty")
    if CONTROL.search(word):
        raise Refused("the evidence path {!r} holds a control character".format(word))
    root = os.path.join(directory, "evidence")
    norm = os.path.normpath(word if os.path.isabs(word) else os.path.join(directory, word))
    rel = os.path.relpath(norm, root) if norm.startswith(root + os.sep) else None
    if not rel or rel.startswith("..") or len(rel.split(os.sep)) < 2:
        raise Refused("{} is not a file under this space's evidence/<task>/".format(word))
    if os.path.islink(root) or os.path.realpath(norm) != os.path.join(os.path.realpath(root), rel):
        raise Refused("{} passes through a symlink".format(word))
    if secret(norm, secret_patterns(directory) if patterns is None else patterns):
        raise Refused("{} names a secret or the Slack listener's folder".format(word))
    try:
        mode = os.lstat(norm).st_mode
    except OSError:
        raise Refused("{} does not exist".format(word))
    if not stat.S_ISREG(mode):
        raise Refused("{} is not a regular file".format(word))
    return os.path.relpath(norm, directory), norm


def sha256_of(path, limit=SOURCE_BYTES):
    """The sha256 of a regular file at path, opened without blocking; None when it is not one or is over limit."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
        return h.hexdigest()


def url_ok(value, what):
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"\s", value):
        raise Refused("{} is not an http:// or https:// address with a host".format(what))
    return value


def source_ok(word, patterns):
    """A --source spec as recorded: file:<absolute path>[@<commit>], cr:<id>[@<url>] or page:<http(s) URL>."""
    if not isinstance(word, str) or not word:
        raise Refused("a source is empty")
    if CONTROL.search(word):
        raise Refused("a source holds a control character")
    if len(word) > SOURCE_MAX:
        raise Refused("a source is longer than {} characters".format(SOURCE_MAX))
    kind, sep, rest = word.partition(":")
    if not sep or kind not in ("file", "cr", "page"):
        raise Refused("{!r} is not a source (file:<path>[@<commit>], cr:<id>[@<url>] or page:<url>)".format(word[:80]))
    if not rest.strip():
        raise Refused("the source {}: names nothing".format(kind))
    if kind == "page":
        return {"kind": "page", "url": url_ok(rest, "the page source")}
    if kind == "cr":
        cr, _, url = rest.partition("@")
        if not CR_ID.match(cr):
            raise Refused("{!r} is not a change request id".format(cr[:80]))
        return {"kind": "cr", "id": cr, "url": url_ok(url, "the change request's link") if url else None}
    path, commit = rest, None
    head, at, tail = rest.rpartition("@")
    if at and "/" not in tail and not os.path.lexists(rest):
        path, commit = head, tail
        if not COMMIT.match(commit):
            raise Refused("the commit {!r} is not 7 to 64 hex digits".format(commit[:80]))
    if not path.startswith("/"):
        raise Refused("the file source {!r} is not an absolute path".format(path[:200]))
    norm = os.path.normpath(path)
    real = os.path.realpath(norm)
    if secret(norm, patterns) or secret(real, patterns):
        raise Refused("the file source {} names a secret or the Slack listener's folder".format(path[:200]))
    try:
        st = os.stat(real)
    except OSError:
        raise Refused("the file source {} does not exist".format(path[:200]))
    if not stat.S_ISREG(st.st_mode):
        raise Refused("the file source {} is not a regular file".format(path[:200]))
    if st.st_size > SOURCE_BYTES:
        raise Refused("the file source {} is over 50 MiB".format(path[:200]))
    digest = sha256_of(real)
    if digest is None:
        raise Refused("the file source {} cannot be read as a regular file".format(path[:200]))
    return {"kind": "file", "path": real, "commit": commit, "sha256": digest}


def task_ok(directory, word):
    if not isinstance(word, str) or not pa.task_id_ok(word):
        raise Refused("{!r} is not a task id".format(word))
    if not any(t.get("id") == word for t in pa.all_tasks(directory)):
        raise Refused("no task {} in this space".format(word))
    return word


def card_ok(directory, word):
    if not isinstance(word, str) or not word or word.startswith("-"):
        raise Refused("{!r} is not a card".format(word))
    try:
        card = pa.card_by_word(directory, word)
    except pa.Problem as e:
        raise Refused(str(e))
    path = pa.card_file(directory, card) if pa.CARD_ID.match(card) else None
    if not path or os.path.islink(path) or not os.path.isfile(path):
        raise Refused("no card {} in this space".format(word))
    return card


# ---- answer files --------------------------------------------------------------------------------------------------

def parse_answer(text):
    """(answer, [source specs]) of an ANSWER.md: its ## Answer section and its ## Sources lines; Refused naming the
    line it cannot read."""
    sections, name = {}, None
    for line in text.splitlines():
        m = re.match(r"##\s+(.+?)\s*\Z", line)
        if m:
            name = m.group(1).strip().lower()
            sections.setdefault(name, [])
        elif name is not None:
            sections[name].append(line)
    answer = "\n".join(sections.get("answer") or []).strip()
    if not answer:
        raise Refused("ANSWER.md has no ## Answer section, or it is empty")
    specs = []
    for line in sections.get("sources") or []:
        if not line.strip():
            continue
        m = re.match(r"- (file|cr|page) (.+?)\s*\Z", line)
        if not m:
            raise Refused("ANSWER.md: a Sources line it cannot read: {!r}".format(line[:200]))
        kind, rest = m.groups()
        if kind == "file":
            fm = re.match(r"(.+?) @ (\S+)\Z", rest)
            specs.append("file:{}@{}".format(*fm.groups()) if fm else "file:" + rest)
        elif kind == "cr":
            parts = rest.split()
            if len(parts) > 2:
                raise Refused("ANSWER.md: a Sources line it cannot read: {!r}".format(line[:200]))
            specs.append("cr:" + "@".join(parts))
        else:
            specs.append("page:" + rest)
    return answer, specs


# ---- records -------------------------------------------------------------------------------------------------------

def know_folder(directory):
    folder = os.path.join(directory, KNOW)
    if os.path.islink(folder):
        raise Refused("{} is a symlink".format(folder))
    return folder


@contextlib.contextmanager
def locked(directory):
    folder = know_folder(directory)
    os.makedirs(folder, exist_ok=True)
    fd = os.open(os.path.join(folder, LOCK), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield folder
    finally:
        os.close(fd)


def read_record(directory, qid):
    """The record q-<n> of the space; Refused when there is none, it is a symlink or it is broken."""
    path = os.path.join(know_folder(directory), qid + ".json")
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        raise Refused("no question {} in this space".format(qid))
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        raise Refused("{} is not a regular file; it is left as it is".format(path))
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            record = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise Refused("{} is broken ({}); it is left as it is".format(path, str(e)[:120]))
    if not isinstance(record, dict) or record.get("id") != qid or not isinstance(record.get("versions"), list):
        raise Refused("{} is broken (not a question record); it is left as it is".format(path))
    return record


def current(record):
    versions = [v for v in record.get("versions") or [] if isinstance(v, dict)]
    return next((v for v in versions if v.get("n") == record.get("current")), versions[-1] if versions else None)


def write_record(folder, record):
    pa.write_json(os.path.join(folder, record["id"] + ".json"), record)


def highest_deleted(folder):
    """The number in knowledge/.highest; 0 when it is missing or not a number."""
    try:
        fd = os.open(os.path.join(folder, HIGHEST), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            text = f.read(32).decode("ascii").strip()
    except (OSError, ValueError):
        return 0
    return int(text) if text.isdigit() and len(text) <= 7 else 0


def next_id(folder):
    """The next q-<n>, past every record, every one in the trash and the highest deleted (it outlives a purge): a
    number is never used twice."""
    numbers = [int(m.group(1)) for m in map(QFILE.match, os.listdir(folder)) if m]
    trash = os.path.join(os.path.dirname(folder), TRASH)
    if os.path.isdir(trash) and not os.path.islink(trash):
        numbers += [int(m.group(1)) for m in map(TRASHED.match, os.listdir(trash)) if m]
    n = max(numbers + [highest_deleted(folder)]) + 1
    if n > 9999999:
        raise Refused("this space has no question number left")
    return "q-{}".format(n)


def evidence_entries(directory, words, patterns):
    out = []
    for w in words:
        rel, path = evidence_ok(directory, w, patterns)
        digest = sha256_of(path)
        if digest is None:
            raise Refused("{} cannot be read as a regular file".format(w))
        if rel not in [e["path"] for e in out]:
            out.append({"path": rel, "sha256": digest})
    return out


def answer_parts(directory, args, patterns):
    """(answer, evidence entries, sources) of an answer given with --answer, --answer-file - or --file."""
    given = [x for x in (args.answer is not None, args.answer_file is not None, getattr(args, "file", None) is not None) if x]
    if len(given) != 1:
        raise Refused("give the answer once: --answer, --answer-file - or --file")
    specs, evidence = list(args.source or []), list(args.evidence or [])
    if args.answer_file is not None:
        if args.answer_file != "-":
            raise Refused("--answer-file takes only - (stdin)")
        answer = stdin_text("the answer")
    elif args.answer is not None:
        answer = args.answer
    else:
        rel, path = evidence_ok(directory, args.file, patterns)
        try:
            with open(path, "rb") as f:
                body = f.read(BODY_MAX + 1).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            raise Refused("{} is not a UTF-8 text file".format(args.file))
        answer, more = parse_answer(body)
        specs, evidence = more + specs, [rel] + evidence
    answer = text_ok(answer, "the answer", ANSWER_MAX)
    return answer, evidence_entries(directory, evidence, patterns), [source_ok(s, patterns) for s in specs]


def version(n, answer, evidence, sources, told=None, changed=None, why=None):
    stamp = pa.now()
    return {"n": n, "answer": answer, "checked": stamp, "evidence": evidence, "sources": sources,
            "told": {"at": stamp, "via": told} if told else None, "outOfDate": None, "changed": changed, "why": why}


def own_space():
    try:
        return pa.space_for_command(None)[0]
    except pa.Problem as e:
        raise Refused(str(e))


def writer_space():
    """The caller's space for a write. Only the space's Project Agent terminal writes: an allow check, because a
    worker's own `hc run` terminals (with or without a parent) are in no ledger task, so a deny check misses them."""
    what = "pa-know ask, answer, told, link, investigating or outdated"
    directory = own_space()
    ledger = pa.read_json_safe(os.path.join(directory, "ledger.json"))
    pa.refuse_ledger_worker(ledger if isinstance(ledger, dict) else {}, what)
    agent = pa.read_json_safe(os.path.join(directory, "agent.json"))
    pa_terminal = pa.local_id(str(agent.get("terminal") or "")) if isinstance(agent, dict) else ""
    me = pa.local_id(os.environ.get("HC_TERMINAL_ID") or "")
    if not pa_terminal or me != pa_terminal:
        raise Refused("workers do not run {} (only the space's Project Agent terminal {} writes; this is {})".format(
            what, pa_terminal or "(none recorded)", me or "no terminal"))
    return directory


def read_space(args):
    return space_ok(args.space) if args.space is not None else own_space()


def cmd_ask(args):
    directory = writer_space()
    patterns = secret_patterns(directory)
    if (args.words is None) == (args.words_file is None):
        raise Refused("give the words once: --words or --words-file -")
    if args.words_file is not None:
        if args.words_file != ["-"]:
            raise Refused("--words-file takes only - (stdin)")
        if args.answer_file is not None:
            raise Refused("--words-file - and --answer-file - cannot both read stdin")
        # a heredoc or echo adds the line break at the end; it is not the person's
        words = text_ok(stdin_text("the words").rstrip("\r\n"), "the words", WORDS_MAX)
    else:
        words = text_ok(args.words, "--words", WORDS_MAX)
    if args.thread is not None and not THREAD.match(args.thread):
        raise Refused("{!r} is not a Slack thread time stamp".format(args.thread))
    tasks = [task_ok(directory, t) for t in args.task or []]
    cards = [card_ok(directory, c) for c in args.card or []]
    if args.follows is not None and len(args.follows) != 1:
        raise Refused("give --follows once")
    follows = qid_ok(args.follows[0]) if args.follows else None
    if follows:
        read_record(directory, follows)
    first = None
    if args.answer is not None or args.answer_file is not None:
        args.source, args.evidence = [], []
        first = answer_parts(directory, args, patterns)
    with locked(directory) as folder:
        if follows:
            read_record(directory, follows)  # deleted meanwhile: refused
        qid = next_id(folder)
        record = {"id": qid, "words": words, "via": args.via, "thread": args.thread, "asked": pa.now(),
                  "state": "answered" if first else "open", "tasks": list(dict.fromkeys(tasks)),
                  "cards": list(dict.fromkeys(cards)), "current": 1 if first else None,
                  "versions": [version(1, *first)] if first else []}
        if follows:
            record["follows"] = follows
        write_record(folder, record)
    print(qid)
    return 0


def cmd_answer(args):
    directory = writer_space()
    patterns = secret_patterns(directory)
    qid = qid_ok(args.q)
    before = read_record(directory, qid)
    answer, evidence, sources = answer_parts(directory, args, patterns)
    changed = text_ok(args.changed, "--changed", TEXT_MAX) if args.changed is not None else None
    why = text_ok(args.why, "--why", TEXT_MAX) if args.why is not None else None

    def check(record):
        if record.get("versions") and (changed is None or why is None):
            raise Refused("{} has an answer: a new version needs --changed and --why".format(qid))
        if not record.get("versions") and (changed is not None or why is not None):
            raise Refused("--changed and --why are for a later version; {} has no answer yet".format(qid))
    check(before)
    with locked(directory) as folder:
        record = read_record(directory, qid)
        check(record)
        n = max([v.get("n") for v in record["versions"] if isinstance(v, dict) and type(v.get("n")) is int], default=0) + 1
        record["versions"].append(version(n, answer, evidence, sources, args.told, changed, why))
        record["current"], record["state"] = n, "answered"
        write_record(folder, record)
    print("{} version {}".format(qid, n))
    return 0


def change(args, what):
    """A read-modify-write of one record under the lock: what(record) changes it (or raises Refused)."""
    directory = writer_space()
    qid = qid_ok(args.q)
    what(read_record(directory, qid), directory)
    with locked(directory) as folder:
        record = read_record(directory, qid)
        what(record, directory)
        write_record(folder, record)
    return qid


def needs_answer(record):
    version_ = current(record)
    if version_ is None:
        raise Refused("{} has no answer yet".format(record["id"]))
    return version_


def cmd_told(args):
    def what(record, _directory):
        needs_answer(record)["told"] = {"at": pa.now(), "via": args.via}
    print("{} told ({})".format(change(args, what), args.via))
    return 0


def cmd_link(args):
    if (args.task is None) == (args.card is None):
        raise Refused("give one of --task or --card")

    def what(record, directory):
        if args.task is not None:
            key, value = "tasks", task_ok(directory, args.task)
        else:
            key, value = "cards", card_ok(directory, args.card)
        if not isinstance(record.get(key), list):
            record[key] = []
        if value not in record[key]:
            record[key].append(value)
    print("{} linked".format(change(args, what)))
    return 0


def cmd_investigating(args):
    def what(record, _directory):
        record["state"] = "investigating"
    print("{} investigating".format(change(args, what)))
    return 0


def cmd_outdated(args):
    words = text_ok(args.words, "--words", TEXT_MAX)

    def what(record, _directory):
        needs_answer(record)["outOfDate"] = {"at": pa.now(), "words": words}
    print("{} marked out of date".format(change(args, what)))
    return 0


def cmd_delete(args):
    """The person's delete: the record, unchanged, moves to trash/q-<n>@<UTC stamp>/ of the named space. Refused in an
    agent's shell, so neither the Project Agent nor a worker deletes the person's questions."""
    if pa.in_agent():
        raise Refused("pa-know delete is the person's command (the Knowledge page's Delete); an agent never runs it")
    qid = qid_ok(args.q)
    directory = space_ok(args.space)
    read_record(directory, qid)
    trash = os.path.join(directory, TRASH)
    with locked(directory) as folder:
        read_record(directory, qid)
        if os.path.islink(trash) or (os.path.lexists(trash) and not os.path.isdir(trash)):
            raise Refused("{} is not a folder; nothing is moved".format(trash))
        name = "{}@{}".format(qid, re.sub(r"[-:]", "", pa.now()))
        target = os.path.join(trash, name)
        if os.path.lexists(target):
            raise Refused("{} already exists; nothing is moved".format(target))
        number = int(qid[2:])
        if number > highest_deleted(folder):
            pa.write_text(os.path.join(folder, HIGHEST), "{}\n".format(number))
        os.makedirs(target)
        os.rename(os.path.join(folder, qid + ".json"), os.path.join(target, qid + ".json"))
    print("deleted {} (copy in {}/{})".format(qid, TRASH, name))
    return 0


# ---- reading records -----------------------------------------------------------------------------------------------

def shown_time(stamp):
    """2026-12-22 19:55Z of a stored UTC time."""
    s = stamp if isinstance(stamp, str) else ""
    return "{} {}Z".format(s[:10], s[11:16]) if re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", s) else (s or "?")


def flags(directory, record):
    """The flags of a record's current version, computed now."""
    version_ = current(record)
    if version_ is None:
        return []
    out = []
    mark = version_.get("outOfDate")
    if isinstance(mark, dict):
        out.append("out of date ({}, {})".format(str(mark.get("words"))[:200], shown_time(mark.get("at"))))
    hashed = [(e.get("path"), os.path.join(directory, str(e.get("path"))), e.get("sha256"))
              for e in version_.get("evidence") or [] if isinstance(e, dict)]
    hashed += [(s.get("path"), str(s.get("path")), s.get("sha256")) for s in version_.get("sources") or []
               if isinstance(s, dict) and s.get("kind") == "file"]
    for name, path, digest in hashed:
        now = sha256_of(path) if os.path.lexists(path) else None
        if now != digest:
            out.append("may be out of date ({} {})".format(name, "gone" if now is None and not os.path.isfile(path) else "changed"))
    for s in version_.get("sources") or []:
        if isinstance(s, dict) and s.get("kind") in ("cr", "page"):
            out.append("rests on {}, checked {}".format(s.get("id") or s.get("url"), shown_time(version_.get("checked"))))
    return out


def records(directory):
    """Every readable record of the space (a symlink, another file or a broken record is skipped)."""
    folder = os.path.join(directory, KNOW)
    if os.path.islink(folder) or not os.path.isdir(folder):
        return []
    out = []
    for name in sorted(os.listdir(folder)):
        m = QFILE.match(name)
        if m:
            try:
                out.append(read_record(directory, name[:-5]))
            except Refused:
                continue
    return out


def first_line(text):
    return next((line.strip() for line in str(text or "").splitlines() if line.strip()), "")


def follows_of(directory, record):
    """None, or {"id", "title"} of the question the record follows (title None when that record is gone or broken).
    A stored value that is not a question id counts as none, so nothing else is ever joined to a path."""
    qid = record.get("follows")
    if not isinstance(qid, str) or not QID.match(qid):
        return None
    try:
        words = read_record(directory, qid).get("words")
        return {"id": qid, "title": words if isinstance(words, str) and words.strip() else None}
    except Refused:
        return {"id": qid, "title": None}


def cmd_show(args):
    directory = read_space(args)
    record = read_record(directory, qid_ok(args.q))
    marks = flags(directory, record)
    if args.json:
        print(json.dumps(dict(record, flags=marks), indent=2))
        return 0
    print("{} ({}, {}): {}".format(record["id"], record.get("state"), shown_time(record.get("asked")), record.get("words")))
    print("  via {}{}; tasks {}; cards {}".format(record.get("via"), " thread " + record["thread"] if record.get("thread") else "",
                                                  ", ".join(record.get("tasks") or []) or "none",
                                                  ", ".join(record.get("cards") or []) or "none"))
    earlier = follows_of(directory, record)
    if earlier:
        print("  follows {}{}".format(earlier["id"], " (no longer recorded)" if earlier["title"] is None
                                      else ": " + first_line(earlier["title"])[:LINE_MAX]))
    for v in record["versions"]:
        if not isinstance(v, dict):
            continue
        told = v.get("told") if isinstance(v.get("told"), dict) else None
        print("version {}{}, checked {}{}".format(v.get("n"), " (current)" if v.get("n") == record.get("current") else "",
                                                 shown_time(v.get("checked")),
                                                 ", told {} {}".format(told.get("via"), shown_time(told.get("at"))) if told else ", not told"))
        if v.get("changed"):
            print("  changed: {}\n  why: {}".format(v.get("changed"), v.get("why")))
        if isinstance(v.get("outOfDate"), dict):
            print("  out of date: {} ({})".format(v["outOfDate"].get("words"), shown_time(v["outOfDate"].get("at"))))
        for line in str(v.get("answer") or "").splitlines():
            print("  | " + line)
        for e in v.get("evidence") or []:
            print("  evidence {}".format(e.get("path") if isinstance(e, dict) else e))
        for s in v.get("sources") or []:
            print("  source {}".format(source_text(s)))
    for f in marks:
        print("flag: " + f)
    return 0


def source_text(s):
    if not isinstance(s, dict):
        return str(s)
    if s.get("kind") == "file":
        return "file {}{}".format(s.get("path"), " @ " + s["commit"] if s.get("commit") else "")
    if s.get("kind") == "cr":
        return "cr {}{}".format(s.get("id"), " " + s["url"] if s.get("url") else "")
    return "page {}".format(s.get("url"))


def cmd_recent(args):
    directory = read_space(args)
    days = number_ok(args.days, "--days", 1, 3650) if args.days is not None else 14
    limit = number_ok(args.limit, "--limit", 1, 200) if args.limit is not None else 30
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    window = sorted((r for r in records(directory) if str(r.get("asked") or "") >= since),
                    key=lambda r: str(r.get("asked") or ""), reverse=True)
    rows = window[:limit]
    if args.json:
        space = space_of(directory)
        cards = [dict(question_hit(directory, space, r, None), via=r.get("via")) for r in rows]
        print(json.dumps({"questions": cards, "total": len(window)}, indent=2))
        return 0
    out = [{"id": r["id"], "asked": r.get("asked"), "words": r.get("words"), "state": r.get("state"),
            "answer": first_line((current(r) or {}).get("answer")), "flags": flags(directory, r),
            "follows": follows_of(directory, r)} for r in rows]
    if not out:
        print("no questions in the last {} days".format(days))
    for r in out:
        print("{} {} [{}] {}".format(r["id"], shown_time(r["asked"]), r["state"], r["words"]))
        if r["follows"]:
            print("  follows " + r["follows"]["id"])
        if r["answer"]:
            print("  answer: " + r["answer"][:LINE_MAX])
        for f in r["flags"]:
            print("  flag: " + f)
    return 0


# ---- the evidence index --------------------------------------------------------------------------------------------

def size_text(n):
    for unit, size in (("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            return "{:.1f} {}".format(n / size, unit)
    return "{} B".format(n)


def read_head(path, limit):
    """The bytes of a regular file (at most limit), opened without following a symlink or blocking; None if not one."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        return f.read(limit)


def describe(path, name, size):
    """The one-line `what` of an evidence file."""
    if name in KNOWN:
        return KNOWN[name]
    m = re.match(r"handoff-(.+)\.md\Z", name)
    if m:
        return "handoff for " + m.group(1)
    if re.match(r"run-.+\.out\Z", name):
        return "test run output"
    if size < BODY_MAX:
        data = read_head(path, BODY_MAX)
        if data is not None and b"\0" not in data[:SNIFF]:
            lines = [l.strip() for l in data.decode("utf-8", "replace").splitlines() if l.strip()]
            heading = next((l.lstrip("#").strip() for l in lines if l.startswith("#") and l.lstrip("#").strip()), None)
            line = heading or (lines[0] if lines else "")
            if line:
                return line[:WHAT_MAX]
    ext = os.path.splitext(name)[1].lstrip(".")
    return "{} file, {}".format(ext or "no extension", size_text(size))


def walk(directory, patterns):
    """(task, file under evidence/<task>/, path, stat) of every regular evidence file: no symlink followed or listed, no
    secret path; a top-level name that is no task id (it starts with ".") is no task folder."""
    root = os.path.join(directory, "evidence")
    if os.path.islink(root) or not os.path.isdir(root):
        return
    try:
        tasks = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return
    for entry in tasks:
        if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
            continue
        stack = [(entry.path, "")]
        while stack:
            folder, prefix = stack.pop()
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name)
            except OSError:
                continue
            for e in entries:
                if secret(e.path, patterns):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append((e.path, prefix + e.name + "/"))
                    elif e.is_file(follow_symlinks=False):
                        yield entry.name, prefix + e.name, e.path, e.stat(follow_symlinks=False)
                except OSError:
                    continue


def read_index(path):
    """{(task, file): line} of the index; {} when it is missing, a symlink or not whole (it is then rebuilt)."""
    data = read_head(path, 1 << 30) if os.path.lexists(path) else None
    out = {}
    try:
        for raw in (data or b"").decode("utf-8").splitlines():
            line = json.loads(raw)
            if not isinstance(line, dict) or not all(isinstance(line.get(k), str) for k in ("task", "file", "mtime", "what")) \
                    or type(line.get("size")) is not int:
                return {}
            out[(line["task"], line["file"])] = line
    except (UnicodeDecodeError, ValueError):
        return {}
    return out


def refresh(directory, space, index_path=None):
    """The space's index, brought up to date with evidence/ and written whole: [line]. A line whose file's size and
    mtime are unchanged keeps its `what`."""
    patterns = secret_patterns(directory)

    def build(path):
        old, lines = read_index(path), []
        for task, file, full, st in walk(directory, patterns):
            mtime = pa.iso_time(int(st.st_mtime))
            kept = old.get((task, file))
            if kept and kept["size"] == st.st_size and kept["mtime"] == mtime:
                what = kept["what"]
            else:
                what = describe(full, os.path.basename(file), st.st_size)
            lines.append({"space": space, "task": task, "file": file, "size": st.st_size, "mtime": mtime, "what": what})
        pa.write_text(path, "".join(json.dumps(l, ensure_ascii=False) + "\n" for l in lines))
        return lines
    if index_path:
        return build(index_path)
    with locked(directory) as folder:
        return build(os.path.join(folder, INDEX))


def cmd_index(args):
    directory = read_space(args)
    lines = refresh(directory, os.path.basename(directory))
    print("{} evidence files indexed in {}".format(len(lines), os.path.join(directory, KNOW, INDEX)))
    return 0


# ---- search --------------------------------------------------------------------------------------------------------

def needles(words):
    """The lowercase text each word must be found as: a word of 4 or more letters ending in s also without it."""
    out = []
    for w in words:
        w = w.lower()
        out.append(w[:-1] if len(w) >= 4 and w.endswith("s") else w)
    return out


def matches(hay, wanted):
    hay = hay.lower()
    return all(n in hay for n in wanted)


def space_name(directory):
    agent = pa.read_json_safe(os.path.join(directory, "agent.json"))
    return agent.get("name") if isinstance(agent, dict) and isinstance(agent.get("name"), str) else None


def space_of(directory):
    """The space and machine fields of this machine's hits (another machine's are set by remote())."""
    return {"space": {"id": os.path.basename(directory), "name": space_name(directory)}, "machine": None}


def question_hit(directory, space, record, cap):
    """The hit object of one question record: a search hit (cap: the answer's first characters) or a recent card
    (cap None: the whole current answer)."""
    r, v = record, current(record) or {}
    answer = str(v.get("answer") or "")
    crs = [{"id": s.get("id"), "url": s.get("url")} for s in v.get("sources") or [] if isinstance(s, dict) and s.get("kind") == "cr"]
    return dict(space, kind="question", id=r["id"], title=r.get("words"), date=v.get("checked") or r.get("asked"),
                asked=r.get("asked"), checked=v.get("checked"), state=r.get("state"),
                versions=len(r["versions"]), text=answer if cap is None else answer[:cap],
                flags=flags(directory, r),
                links={"evidence": [e.get("path") for e in v.get("evidence") or [] if isinstance(e, dict)],
                       "tasks": list(r.get("tasks") or []), "cards": list(r.get("cards") or []),
                       "changeRequests": crs,
                       "pages": [s.get("url") for s in v.get("sources") or [] if isinstance(s, dict) and s.get("kind") == "page"]},
                follows=follows_of(directory, r))


def search_questions(directory, space, wanted):
    hits = []
    for r in records(directory):
        hay = " ".join([str(r.get("words") or "")] + [str(v.get("answer") or "") for v in r["versions"] if isinstance(v, dict)])
        if matches(hay, wanted):
            hits.append(question_hit(directory, space, r, ANSWER_SHOWN))
    return hits


def search_cards(directory, space, wanted):
    hits, seen = [], set()
    numbers = pa.card_index(directory)["numbers"]
    for sub in ("decisions", pa.ARCHIVE):
        folder = os.path.join(directory, sub)
        if os.path.islink(folder) or not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            path, cid = os.path.join(folder, name), name[:-5]
            if not name.endswith(".json") or cid in seen or os.path.islink(path) or not os.path.isfile(path):
                continue
            card = pa.read_json_safe(path)
            if not isinstance(card, dict) or card.get("status") != "answered":
                continue
            seen.add(cid)
            fields = [card.get(k) for k in ("question", "context", "answer", "note")]
            if not matches(" ".join(str(f) for f in fields if f), wanted):
                continue
            task = card.get("task") if isinstance(card.get("task"), str) else None
            hits.append(dict(space, kind="card", id=cid, number=numbers.get(cid), title=first_line(card.get("question")),
                             date=card.get("answered"),
                             text=" / ".join(str(x) for x in (card.get("answer"), card.get("note")) if x)[:ANSWER_SHOWN],
                             links={"tasks": [task] if task else [],
                                    "evidence": ["evidence/{}/{}".format(task, e) for e in card.get("evidence") or []
                                                 if task and isinstance(e, str)],
                                    "urls": [l for l in card.get("links") or [] if isinstance(l, dict)]}))
    return hits


def search_tasks(directory, space, wanted):
    hits = []
    for t in pa.all_tasks(directory):
        if not matches(" ".join(str(t.get(k) or "") for k in ("id", "title", "goal")), wanted):
            continue
        cr = t.get("changeRequest") if isinstance(t.get("changeRequest"), dict) else None
        hits.append(dict(space, kind="task", id=t.get("id"), title=t.get("title"), goal=t.get("goal"), date=t.get("updated"),
                         text=str(t.get("state") or ""),
                         links={"tasks": [t.get("id")], "evidence": [t.get("evidence")] if isinstance(t.get("evidence"), str) else [],
                                "changeRequests": [{"id": cr.get("id"), "url": cr.get("url")}] if cr else [],
                                "urls": [l for l in t.get("links") or [] if isinstance(l, dict)]}))
    return hits


def search_files(directory, space, wanted, lines):
    hits = []
    for line in lines:
        name = os.path.basename(line["file"])
        hay, body = "{} {}".format(line["file"], line["what"]), ""
        if name.endswith((".md", ".txt")) and line["size"] < BODY_MAX:
            data = read_head(os.path.join(directory, "evidence", line["task"], line["file"]), BODY_MAX)
            if data is not None and b"\0" not in data:
                body = data.decode("utf-8", "replace")
        if not matches(hay + " " + body, wanted):
            continue
        found = next((l.strip() for l in body.splitlines() if any(n in l.lower() for n in wanted)), "")
        hits.append(dict(space, kind="file", id="{}/{}".format(line["task"], line["file"]), title=line["file"],
                         date=line["mtime"], text=line["what"], line=found[:LINE_MAX],
                         links={"tasks": [line["task"]], "evidence": ["evidence/{}/{}".format(line["task"], line["file"])]}))
    return hits


def all_spaces():
    base = os.path.join(pa.ROOT, "spaces")
    out = []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        directory = os.path.join(base, name)
        if pa.ID.match(name) and not os.path.islink(directory) and os.path.isfile(os.path.join(directory, "agent.json")):
            out.append(directory)
    return out


def grouped(hits, limit):
    """{kind: {"hits": newest first, at most limit, "more": how many more}}."""
    out = {}
    for kind in KINDS:
        mine = sorted((h for h in hits if h.get("kind") == kind[:-1]), key=lambda h: str(h.get("date") or ""), reverse=True)
        out[kind] = {"hits": mine[:limit], "more": len(mine) - len(mine[:limit])}
    return out


def search_here(directories, words, limit):
    """(groups, [{id, why}] of the spaces not searched)."""
    wanted, hits, skipped = needles(words), [], []
    for directory in directories:
        space = space_of(directory)
        try:
            lines = refresh(directory, os.path.basename(directory))
        except Refused as e:
            skipped.append({"id": os.path.basename(directory), "why": str(e)})
            continue
        hits += search_questions(directory, space, wanted) + search_cards(directory, space, wanted)
        hits += search_tasks(directory, space, wanted) + search_files(directory, space, wanted, lines)
    return grouped(hits, limit), skipped


def remote(machine, words, limit, deadline):
    """(groups, None) of the search on another machine, or (None, why it was not searched), by time.monotonic() deadline."""
    q64 = base64.urlsafe_b64encode(json.dumps(words).encode("utf-8")).decode("ascii").rstrip("=")
    argv = ["hc", "exec", "--on", machine, "--timeout", str(REMOTE_TIMEOUT), "--", "sh", "-c", REMOTE, "sh",
            "search", "--json", "--limit", str(limit), "--q64", q64]
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                           timeout=max(0.1, min(REMOTE_TIMEOUT + 15, deadline - time.monotonic())))
    except subprocess.TimeoutExpired:
        return None, "timed out"
    except OSError as e:
        return None, "hc did not run ({})".format(str(e)[:120])
    said = (r.stderr or r.stdout or "").strip().splitlines()
    if r.returncode == 127:
        return None, "pa-know is not installed there: run pa-sync --on {}".format(machine)
    if r.returncode == 124:
        return None, "timed out"
    if r.returncode:
        return None, "offline or failed ({})".format((said[-1] if said else "exit {}".format(r.returncode))[:160])
    try:
        doc = json.loads(r.stdout)
        groups = doc["groups"]
        assert all(isinstance(groups[k]["hits"], list) for k in KINDS)
    except (ValueError, KeyError, TypeError, AssertionError):
        return None, "its answer is not a search result"
    for k in KINDS:
        for h in groups[k]["hits"]:
            if isinstance(h, dict):
                h["machine"] = machine
    return groups, None


def machines(timeout):
    """([connected machine names], [{name, searched: False, why}]) from `hc machine ls --json`."""
    try:
        r = subprocess.run(["hc", "machine", "ls", "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
        listed = json.loads(r.stdout).get("machines") if not r.returncode else None
    except (OSError, ValueError, subprocess.TimeoutExpired, AttributeError):
        listed = None
    if not isinstance(listed, list):
        return [], [{"name": None, "searched": False, "why": "the machine list (hc machine ls) could not be read"}]
    up, down = [], []
    for m in listed:
        if not isinstance(m, dict) or not isinstance(m.get("name"), str) or not pa.ID.match(m["name"]) or m["name"].startswith("-"):
            continue
        if m.get("state") == "connected":
            up.append(m["name"])
        else:
            down.append({"name": m["name"], "searched": False, "why": "offline ({})".format(str(m.get("state"))[:40])})
    return up, down


def merge(into, groups, limit):
    for kind in KINDS:
        hits = into[kind]["hits"] + [h for h in groups[kind]["hits"] if isinstance(h, dict)]
        more = into[kind]["more"] + (groups[kind].get("more") if type(groups[kind].get("more")) is int else 0)
        hits.sort(key=lambda h: str(h.get("date") or ""), reverse=True)
        into[kind] = {"hits": hits[:limit], "more": more + len(hits) - len(hits[:limit])}


def search_words(args):
    if args.q64 is not None:
        try:
            raw = base64.urlsafe_b64decode(args.q64 + "=" * (-len(args.q64) % 4))
            words = json.loads(raw.decode("utf-8")) if re.fullmatch(r"[A-Za-z0-9_-]*", args.q64) else None
        except (binascii.Error, ValueError, UnicodeDecodeError):
            words = None
        if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
            raise Refused("--q64 is not base64url of a JSON list of words")
        if args.words:
            raise Refused("give the words with --q64 or after --, not both")
    else:
        words = list(args.words or [])
    if any("\0" in w for w in words):
        raise Refused("the search words hold a NUL character")
    if sum(len(w) for w in words) > SEARCH_MAX:
        raise Refused("the search words are longer than {} characters".format(SEARCH_MAX))
    words = [w.strip() for w in words if w.strip()]
    if not words:
        raise Refused("no search words (give them after --)")
    return words


def cmd_search(args):
    words = search_words(args)
    limit = number_ok(args.limit, "--limit", 1, 200) if args.limit is not None else 10
    if args.machines and args.q64 is not None:
        raise Refused("--machines is not for a search another machine asked for")
    directories = [space_ok(args.space)] if args.space is not None else all_spaces()
    deadline = time.monotonic() + SEARCH_BUDGET
    up, down = machines(min(20, SEARCH_BUDGET / 3)) if args.machines else ([], [])
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(up))) as pool:  # every machine at once, this Mac too
        asked = [(m, pool.submit(remote, m, words, limit, deadline)) for m in up]
        groups, skipped = search_here(directories, words, limit)
        searched = [{"name": None, "searched": True}]
        for m, future in asked:
            found, why = future.result()
            if found:
                merge(groups, found, limit)
            searched.append({"name": m, "searched": True} if found else {"name": m, "searched": False, "why": why})
    searched += down
    if args.json:
        print(json.dumps({"words": words, "groups": groups, "machines": searched, "spaces": skipped}, ensure_ascii=False))
        return 0
    print_search(words, groups, searched, skipped)
    return 0


def print_search(words, groups, searched, skipped):
    total = sum(len(g["hits"]) + g["more"] for g in groups.values())
    print("{} for {}".format("{} found".format(total) if total else "nothing found", " ".join(json.dumps(w, ensure_ascii=False) for w in words)))
    for kind in KINDS:
        g = groups[kind]
        if not g["hits"]:
            continue
        print("{} ({}{}):".format(kind.capitalize(), len(g["hits"]), ", {} more".format(g["more"]) if g["more"] else ""))
        for h in g["hits"]:
            where = "{}{}".format((h.get("space") or {}).get("name") or (h.get("space") or {}).get("id"),
                                  " on " + h["machine"] if h.get("machine") else "")
            label = "c{}".format(h["number"]) if h.get("kind") == "card" and h.get("number") else h.get("id")
            print("- {} · {} · {} · {}".format(label, shown_time(h.get("date")), where, first_line(h.get("title"))[:LINE_MAX]))
            if h.get("text"):
                print("  " + first_line(h["text"])[:ANSWER_SHOWN])
            if isinstance(h.get("follows"), dict):
                print("  follows {}".format(h["follows"].get("id")))
            if h.get("line"):
                print("  line: " + h["line"])
            for f in h.get("flags") or []:
                print("  flag: " + f)
            links = h.get("links") or {}
            shown = links.get("evidence", []) + links.get("tasks", []) + links.get("cards", []) + [
                " ".join(x for x in (c.get("id"), c.get("url")) if x) for c in links.get("changeRequests", []) if isinstance(c, dict)]
            if shown:
                print("  links: " + ", ".join(str(x) for x in dict.fromkeys(shown) if x))
    for m in searched:
        if not m.get("searched"):
            print("not searched: {}: {}".format(m.get("name") or "other machines", m.get("why")))
    for sp in skipped:
        print("not searched: space {}: {}".format(sp["id"], sp["why"]))


def record_for_gate(directory, qid):
    """(record, None) or (None, why) for pa-gate --question."""
    try:
        return read_record(directory, qid_ok(qid)), None
    except Refused as e:
        return None, str(e)


def evidence_present(directory, rel):
    try:
        evidence_ok(directory, rel)
        return True
    except Refused:
        return False


# ---- the command ---------------------------------------------------------------------------------------------------

class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused(message)


def parser():
    p = Parser(prog="pa-know", description="The space's questions and answers, searched with cards, tasks and evidence.",
               allow_abbrev=False)
    sub = p.add_subparsers(dest="command", parser_class=Parser)

    def command(name):
        return sub.add_parser(name, add_help=False, allow_abbrev=False)

    def answer_options(s):
        s.add_argument("--answer")
        s.add_argument("--answer-file")
    s = command("ask")
    s.add_argument("--words")
    s.add_argument("--words-file", action="append")
    s.add_argument("--via", required=True, choices=VIA)
    s.add_argument("--thread")
    s.add_argument("--task", action="append")
    s.add_argument("--card", action="append")
    s.add_argument("--follows", action="append")
    answer_options(s)
    s = command("answer")
    s.add_argument("q")
    answer_options(s)
    s.add_argument("--file")
    s.add_argument("--evidence", action="append")
    s.add_argument("--source", action="append")
    s.add_argument("--told", choices=VIA)
    s.add_argument("--changed")
    s.add_argument("--why")
    s = command("told")
    s.add_argument("q")
    s.add_argument("--via", required=True, choices=VIA)
    s = command("link")
    s.add_argument("q")
    s.add_argument("--task")
    s.add_argument("--card")
    command("investigating").add_argument("q")
    s = command("outdated")
    s.add_argument("q")
    s.add_argument("--words", required=True)
    s = command("show")
    s.add_argument("q")
    s.add_argument("--space")
    s.add_argument("--json", action="store_true")
    s = command("recent")
    s.add_argument("--space")
    s.add_argument("--days")
    s.add_argument("--limit")
    s.add_argument("--json", action="store_true")
    command("index").add_argument("--space")
    s = command("delete")
    s.add_argument("q")
    s.add_argument("--space", required=True)
    s = command("search")
    s.add_argument("--space")
    s.add_argument("--machines", action="store_true")
    s.add_argument("--limit")
    s.add_argument("--json", action="store_true")
    s.add_argument("--q64")
    s.add_argument("words", nargs="*")
    return p


COMMANDS = {"ask": cmd_ask, "answer": cmd_answer, "told": cmd_told, "link": cmd_link, "investigating": cmd_investigating,
            "outdated": cmd_outdated, "show": cmd_show, "recent": cmd_recent, "index": cmd_index, "search": cmd_search,
            "delete": cmd_delete}


def main(argv=None):
    try:
        args = parser().parse_args(sys.argv[1:] if argv is None else argv)
        if not args.command:
            parser().print_usage(sys.stderr)
            return 1
        return COMMANDS[args.command](args)
    except Refused as r:
        print("pa-know: refused: {}".format(r), file=sys.stderr)
        return 1
    except pa.Problem as e:
        print("pa-know: {}".format(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

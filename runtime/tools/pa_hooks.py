#!/usr/bin/env python3
"""Project Agent gates and worker hooks. Python standard library only (3.7+).

Selected by the name it is invoked as (symlinks in ~/.local/bin):

  pa-gate <task-id> [--phase P] [--space ID]    deterministic evidence check (exit 0 pass, 1 fail)
  pa-hooks install <worktree> --task ID [--fix] install the hooks below into a worktree's local settings
  pa-hooks remove <worktree>                    take them out again
  pa-full-suite [--again]                       run the full test suite once, output into build.log, one line per
                                                repo in content/suites.jsonl; a passing clean tree is not run again;
                                                at most pa_suite.CAP at once per machine (see pa_suite.py)
  pa-full-suite --last [--commit C|--tree T]    the last recorded run; --report: its parts by time
  pa-full-suite --local | --on M | --places     on this Mac only, on machine M only, or where runs can go: the
                                                machines of config.json's suiteMachines (t-089, see pa_suite.py);
                                                --places --json: the same as JSON (t-119, the panel reads it)
  pa-run [--on M|--local] [--commit C --overlay P] -- <argv...>
                                                a test command in the tree to run (HEAD plus the worktree's changes)
                                                on a configured machine or this Mac (t-107, see pa_run.py)
  pa-run --report [--days N]                    which kinds of test run are faster here or on a machine (t-107)
  pa-worktree check [--open-cards]              worktrees whose tasks are all done or parked: list them, open decision cards
  pa-worktree remove <task-id>                  delete a task's worktree, only with an answered "Delete" card
  pa-worktree remove --card c<n>                delete each worktree an answered batch card covers, each re-checked;
                                                one that changed is skipped and listed (t-168)
  pa-worktree remove --standing                 the Project Agent's: delete the clean worktrees (merged into main and
                                                pushed, nothing uncommitted or untracked, no terminal, no keep) on the
                                                person's standing permission in worktree-allow.json
  pa-worktree-allow show|on|off                 the person's worktree-allow.json (show: anyone)
  pa-worktree-allow standing on|off --space S   their standing permission to delete clean worktrees with no card
  pa-worktree-allow holders on|off --space S    their permission to delete a holder with its last package
  pa-worktree-allow migrate                     once: each space bound to a rule (the old form) becomes on or off
  pa-worker info <address>                      what deleting a worker would remove, as JSON
  pa-worker delete <address> [--keep-worktree] [--discard] [--with-task]
                                                the person's command: end a worker and remove what belongs to it
  pa-worker close <address> --evidence F         end a worker whose report is read (agents may run it; guarded)
  pa-worker close --leftovers [--dry-run]        list the workers from before one-worker-per-job on one decision card
  pa-worker close [<address>] --card ID          close the workers the person approved on that card (same guards)
  pa-worker keep <address> --quote TEXT [--off]  record that the person wants a worker kept open
  pa-trust <address> [--space ID]               a blocked worker's Claude Code folder trust prompt: accept it only for
                                                the project folder, a task's evidence folder or a job folder
                                                (~/pa-scratch/<space>/<task>-<job>; see cmd_trust); one JSON line,
                                                exit 0 accepted, 1 not, 2 usage or hc error
  pa-hook <name>                                one hook, called by the agent harness (reads its JSON on stdin):
      lint-after-edit   after each edit: lint the changed file
      affected-tests    when a task is marked complete, and (--stop) before the session ends; nothing when the
                        worktree is as it was when this worker started (t-133)
      session-start     when a session starts: record the worktree's state once per worker (temp folder)
      test-file-lock    before an edit: no test-file edits during a fix task
      guard             before a command or an edit: nothing that cannot be taken back,
                        and the short denylist in pa_guard.py

A failing hook exits with code 2, which sends the agent back to fix it.
"""
import argparse
import bisect
import collections
import contextlib
import datetime
import fnmatch
import functools
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True  # keep tools/ free of caches
import pa  # noqa: E402


def tool_spec(name):
    """The import spec of <name>.py in this file's own folder. t-147: when pa_launch.py started this process, its
    Finder (on sys.meta_path) gives one whose code comes from the compiled-code cache; else the usual source loader."""
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), name + ".py")
    for finder in sys.meta_path:
        make = getattr(finder, "pa_tool_spec", None)
        if make is not None:
            return make(name, path)
    return importlib.util.spec_from_file_location(name, path)


def _load_guard():
    """pa_guard.py from this file's own folder, found the same way when run through a symlink or loaded by a test.

    Loaded by hook_guard each time it is needed, not at import, so that a missing or broken pa_guard.py stops only
    the guard (which then refuses the call) and the other hooks keep working.
    """
    spec = tool_spec("pa_guard")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Card d-038 ("Block"): when the guard cannot load or its check fails, the call is refused, not let through.
GUARD_UNAVAILABLE = ("Refused by the Project Agent's guard: guard unavailable ({}). Commands and edits cannot be checked, "
                     "so they do not run: hc send is refused too. Stop and report this to the Project Agent by saying so as your "
                     "last message; it repairs the guard. There is no override.")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

TASK_FILE = os.path.join(".claude", "pa-task.json")
SETTINGS = os.path.join(".claude", "settings.local.json")
MARK = "pa-hook "  # every hook command we install contains this
PHASES = ["intent", "design", "plan", "build", "test", "review", "release", "maintain"]
# What each phase must leave behind before a task may leave it.
ARTIFACTS = {
    "intent": ["intent.md"],
    "design": ["spec.md"],
    "plan": ["plan.md"],
    "build": ["FINDINGS.md", "DECISIONS.md"],
    "test": ["VERIFY.md"],
    "review": ["REVIEW.md"],
}
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)test_[^/]+$|[._-](test|tests|spec)\.[^/]+$|Tests?\.[A-Za-z]+$")
# Never, whatever the handoff says. Each is (pattern, what it is).
DENY_COMMANDS = [
    (r"\bgit\s+push\b[^;&|]*(\s--force\b|\s-f\b|\s--force-with-lease\b|\s\+\S)", "a force push"),
    (r"\bgit\s+reset\s+--hard\b", "discarding uncommitted work (git reset --hard)"),
    (r"\bgit\s+clean\b[^;&|]*\s-[a-zA-Z]*f", "deleting untracked work (git clean -f)"),
    (r"\bgit\s+(checkout|restore)\s+(--\s+)?\.(\s|$)", "discarding uncommitted work"),
    (r"\bgit\s+stash\s+(drop|clear)\b", "deleting stashed work"),
    (r"\bgit\s+worktree\s+remove\b[^;&|]*(\s--force\b|\s-f\b)", "force-removing a worktree (uncommitted work is lost)"),
    (r"\bgit\s+branch\s+[^;&|]*-D\b", "force-deleting a branch"),
    (r"\bgh\s+pr\s+merge\b", "merging a change request"),
    (r"\bgh\s+release\s+create\b", "publishing a release"),
    (r"\b(npm|pnpm|yarn)\s+publish\b|\bcargo\s+publish\b|\btwine\s+upload\b", "publishing a package"),
    (r"\bterraform\s+(apply|destroy)\b|\bkubectl\s+(apply|delete|rollout)\b|\bcdk\s+(deploy|destroy)\b|\bhelm\s+(install|upgrade|uninstall)\b", "a deploy or infrastructure change"),
    (r"(^|[\s'\"=/])\.env(\.[\w.-]+)?(\s|$|['\"])|~/\.ssh\b|/\.ssh/|\bid_(rsa|ed25519|ecdsa)\b", "reading secrets"),
    # t-009 R15: billed amounts come only from the person (quotes and backslashes between the words do not hide it)
    (r"\bpa-costs['\"\s\\]+billed['\"\s\\]+(fetch|enable|import)\b", "the person's billing command (pa-costs billed fetch, enable or import)"),
    # t-032 R-S5: the price fetch downloads a price list and writes the price file: the person's (--dry-run too: it downloads)
    (r"\bpa-costs\b[^;&|\n]*?['\"\s\\]prices['\"\s\\]+([^;&|\n]*?['\"\s\\])?fetch\b", "the person's price fetch (pa-costs prices fetch)"),
]
DENY_PATHS = [(r"(^|/)\.env(\.[^/]*)?$", "an environment file with secrets"), (r"(^|/)\.ssh(/|$)", "SSH keys"),
              (r"(^|/)(credentials|\.netrc|\.npmrc|\.pypirc)$", "a credentials file")]
ROUTE = "This needs the person's approval. Stop, and report it to the Project Agent; it opens a decision card."

# The Slack listener's folder (slack-live in the Project Agent's home) holds its tokens. A Bash line reaches it when a
# word, read as a glob, names the folder or a path in it; a recursive reader, archiver or script (RECURSIVE) reaches it
# from any folder above it too, the start folder included: rg or grep -r with no path reads it.
RECURSIVE = re.compile(r"(?<![\w.-])(rg|ag|ack|ugrep|ug|pt|sift|tar|gtar|bsdtar|zip|7z|7za|rsync|cpio|pax|ditto|python[\d.]*"
                       r"|pypy\S*|perl|ruby|node|deno|bun|php|lua|osascript)(?![\w.-])"
                       r"|(?<![\w.-])(diff|gdiff|colordiff)\s([^;&|]*\s)?(-[A-Za-z]*r|--recursive|--no-index)|(?<![\w.-])(grep|egrep|fgrep|zgrep|ggrep)\s([^;&|]*\s)?(-[A-Za-z]*[rR]|--recursive"
                       r"|--directories=recurse|-d\s*recurse|--no-index)|(?<![\w.-])(cp|gcp|scp)\s([^;&|]*\s)?(-[A-Za-z]*[rRa]"
                       r"|--recursive|--archive)|(?<![\w.-])find\s[^;&|]*(-exec|-execdir|-ok|-okdir|\|\s*xargs)")
FOLDER_WORDS = ("cd", "pushd", "-C", "--directory", "--chdir")  # the next word is a folder later words may be relative to
CHDIR = re.compile(r"(?:\w+\.)*chdir")  # a script's chdir (os.chdir, Dir.chdir, process.chdir, perl's chdir)
FOLDER_BASES = 32  # past this many folders a line's relative words may be read from, the line is not checked
SLACK_SECRETS = "reading secrets (the Slack listener's folder slack-live/, which holds its tokens)"


def slack_folders(home):
    """The listener's folder, in home and in ~/.config/herdr-pa, as lower-case component tuples, as written and with
    links resolved."""
    found = set()
    for top in {home, os.path.join(pa.HOME, ".config", "herdr-pa")}:
        d = os.path.join(top, "slack-live")
        found |= {tuple(f.lower().split("/")) for f in (os.path.normpath(os.path.abspath(d)), os.path.realpath(d))}
    return found


def glob_regex(pat):
    """fnmatch.translate(pat) as Python 3.12 reads it: a reversed range in brackets ([z-a]) matches no character,
    where Python 3.9's translation fails to compile. The result compiles for every string."""
    star, res, i, n, last = object(), [], 0, len(pat), pat.rfind("]")
    while i < n:
        c, i = pat[i], i + 1
        if c == "*":
            if not res or res[-1] is not star:
                res.append(star)
        elif c == "?":
            res.append(".")
        elif c == "[":
            j = i + (i < n and pat[i] == "!")
            j += j < n and pat[j] == "]"
            j = pat.find("]", j) if j <= last else n  # past the last ], so each [ with no ] after it costs no scan
            if j >= n:
                res.append("\\[")
                continue
            if "-" not in pat[i:j]:
                stuff = pat[i:j].replace("\\", r"\\")
            else:
                chunks, k = [], i + 2 if pat[i] == "!" else i + 1
                while True:  # split at each hyphen that makes a range
                    k = pat.find("-", k, j)
                    if k < 0:
                        break
                    chunks.append(pat[i:k])
                    i, k = k + 1, k + 3
                if pat[i:j]:
                    chunks.append(pat[i:j])
                else:
                    chunks[-1] += "-"
                kept, right = [], collections.deque(chunks[-1])
                for chunk in reversed(chunks[:-1]):  # drop each empty range, from the right
                    if chunk[-1] > right[0]:
                        right.popleft()
                        right.extendleft(reversed(chunk[:-1]))
                    else:
                        kept.append("".join(right))
                        right = collections.deque(chunk)
                chunks = ["".join(right)] + kept[::-1]
                stuff = "-".join(s.replace("\\", r"\\").replace("-", r"\-") for s in chunks)
            stuff = re.sub(r"([&~|])", r"\\\1", stuff)
            i = j + 1
            if not stuff:
                res.append("(?!)")
            elif stuff == "!":
                res.append(".")
            else:
                res.append("[" + ("^" + stuff[1:] if stuff[0] == "!" else "\\" + stuff if stuff[0] in "^[" else stuff) + "]")
        else:
            res.append(re.escape(c))
    out, k = [], 0
    while k < len(res) and res[k] is not star:
        out.append(res[k])
        k += 1
    while k < len(res):  # each inner * fixed pair as a lookahead, so the match does not backtrack (as fnmatch does)
        k += 1
        fixed = []
        while k < len(res) and res[k] is not star:
            fixed.append(res[k])
            k += 1
        fixed = "".join(fixed)
        if k == len(res):
            out.append(".*" + fixed)
        else:
            out.append("(?=(?P<g{0}>.*?{1}))(?P=g{0})".format(len(out), fixed))
    return r"(?s:{})\Z".format("".join(out))


@functools.lru_cache(maxsize=256)
def _glob_compiled(pat):
    return re.compile(glob_regex(pat))


def glob_match(name, pat):
    """fnmatch.fnmatchcase(name, pat), with a reversed range matching no character (glob_regex)."""
    return _glob_compiled(pat).match(name) is not None


def _listed(folder, dirs_only):
    found = []
    try:
        with os.scandir(folder or os.curdir) as it:
            for entry in it:
                try:
                    if not dirs_only or entry.is_dir():
                        found.append(entry.name)
                except OSError:
                    pass
    except OSError:
        pass
    return found


def glob_paths(path, dirs_only=False):
    """glob.iglob(path) (not recursive: ** is *), each glob part matched with glob_match."""
    folder, name = os.path.split(path)
    if not GLOBBY.search(path):
        if os.path.lexists(path) if name else os.path.isdir(folder):
            yield path
        return
    for d in glob_paths(folder, True) if folder != path and GLOBBY.search(folder) else [folder]:
        if GLOBBY.search(name):
            hidden = name.startswith(".")
            names = [n for n in _listed(d, dirs_only) if (hidden or not n.startswith(".")) and glob_match(n, name)]
        else:
            names = [name] if (os.path.lexists(os.path.join(d, name)) if name else os.path.isdir(d)) else []
        for n in names:
            yield os.path.join(d, n)


def glob_reach(pats, comps):
    """What a glob path (its components pats; ** for any number of them) can name, seen from the folder comps: "in"
    (the folder or a path in it) and "above" (a folder that holds it)."""
    found, todo, done = set(), [(0, 0)], set()
    while todo:
        i, j = todo.pop()
        if (i, j) in done:
            continue
        done.add((i, j))
        if j == len(comps):
            found.add("in")
        elif i == len(pats):
            found.add("above")
        elif pats[i] == "**":
            todo += [(i + 1, j), (i, j + 1)]
        elif glob_match(comps[j], pats[i]):
            todo.append((i + 1, j + 1))
    return found


def shell_path(word):
    """A word as the shell may expand it: $NAME and ~ expanded, a {a,b} group as *."""
    return re.sub(r"\{[^{}]*\}", "*", os.path.expanduser(expand_vars(word)))


def expand_vars(word):
    """os.path.expandvars(word) as newer Pythons read it (3.12.16 has it), in one pass: 3.9's loop
    copies the word at each variable and scans to the end from each ${ with no } after it, which is left as written."""
    def value(m):
        name = m.group(1)
        if name[0] == "{" and name[-1] != "}":
            return m.group()
        return os.environ.get(name[1:-1] if name[0] == "{" else name, m.group())
    return re.sub(r"\$(\w+|\{[^}]*\}?)", value, word, flags=re.A)


def real_path(path):
    """os.path.realpath of a normalized path. Past its first part that is not there no part can be a link, so the
    rest is joined as written: a path of many parts costs a look-up for each part that is there, not for each part."""
    parts = path.split("/")
    for k in range(1 if path.startswith("/") else 0, len(parts)):
        head = "/".join(parts[:k + 1])
        if not os.path.lexists(head):
            return os.path.join(os.path.realpath(head), *parts[k + 1:])
    return os.path.realpath(path)


# Brackets the guard's matcher does not read as the shell does: a quote mark or backslash between a [ and a later ]
# (the shell may read a -, !, ^ or ] there literally, which the text with them taken out reads as a range, a
# negation or the bracket's end), a [^ (a negation to bash and zsh, a literal ^ to fnmatch) and a [!] (any character
# to zsh when no ] follows, a literal [ to fnmatch).
def unmatched_bracket(text):
    """text holds a [ with a quote mark or backslash after it and a ] after that, a [^ with a ] after it, or a [!]."""
    first, last = text.find("["), text.rfind("]")
    if first < 0 or last < first:
        return False
    caret = text.find("[^")
    quoted = [i for i in (text.find(c, first + 1) for c in "\\'\"") if i >= 0]
    return "[!]" in text or 0 <= caret < last - 1 or bool(quoted) and min(quoted) < last


def widened(word):
    """word with each path part's span from its first [ to its last ] read as *: it matches whatever the bracket can."""
    parts = word.split("/")
    for k, part in enumerate(parts):
        a, b = part.find("["), part.rfind("]")
        if 0 <= a < b:
            parts[k] = part[:a] + "*" + part[b + 1:]
    return "/".join(parts)


def reaches_slack(words, bases, home, recursive=False):
    """True when a word names the listener's folder or a path in it (or, with recursive, a folder above it): read
    from each base when relative, normalized, as written and with links resolved. An absolute path with
    herdr-pa/slack-live in it is the folder too (another home's)."""
    folders, bases = slack_folders(home), list(dict.fromkeys(bases + [real_path(b) for b in bases]))
    for word in dict.fromkeys(w for w in words if w):
        path = shell_path(word)
        forms = {os.path.normpath(os.path.join(base, path)) for base in ([""] if os.path.isabs(path) else bases)}
        forms |= {real_path(f) for f in forms if "/" in path}
        for pats in (f.lower().split("/") for f in forms if os.path.isabs(f)):
            if os.path.isabs(path) and any(pats[k:k + 2] == ["herdr-pa", "slack-live"] for k in range(len(pats) - 1)):
                return True
            if any("in" in r or recursive and "above" in r for r in (glob_reach(pats, c) for c in folders)):
                return True
    return False


SHELL_OPS = set("();<>|&")


def substituted(folder):
    """A folder word's folder as the shell tokenizer reads it holds a command substitution ($(...), `...`)."""
    return "$(" in folder or "`" in folder or folder.endswith("$")


# What the tokenizer does not read as bash does, wherever it sits in the line (quoted or not): a # at a word's start
# (a comment), a here-document, a line continuation, a command substitution.
UNMODELED = re.compile(r"(?:^|[\s;&|()<>])#|(?<!<)<<(?!<)|\\\n|\$\(|`")
SHELL_DEPTH = 2  # a word holding a space or an operator this many readings deep is not read again: the line is unread
UNREAD = "a comment, a here-document, a line continuation, a command substitution, an unclosed quote or bash -c three deep"


def shell_words(line, depth=0):
    """(words, folders, unread) of a line as a shell tokenizer reads its quotes and backslashes: its words; (where
    its folder word starts in line, the folder) for each folder word; unread when the line cannot be tokenized, holds
    what the tokenizer does not model (UNMODELED), or holds a word nested past SHELL_DEPTH. A word with a space or an
    operator in it is read again as a line (bash -c 'cd ..', a script's chdir('..')); such a word that cannot be
    tokenized is not a shell line, so it leaves the line read."""
    # The tokenizer keeps the $ of $'..' and $"..", which the shell drops ($'..' with an escape is refused before this).
    dollars = {m.start() for m in re.finditer(r"(?<!\\)\$(?=['\"])", line)}
    in_line = [i for i in range(len(line) + 1) if i not in dollars]
    lex = shlex.shlex("".join(c for i, c in enumerate(line) if i not in dollars), posix=True, punctuation_chars=True)
    lex.whitespace_split, lex.commenters = True, ""  # a # at a word's start is UNMODELED
    toks, unread = [], depth == 0 and bool(UNMODELED.search(line))
    try:
        while True:
            # the stream's place less what the tokenizer read ahead: the next word starts there or past its blanks
            p = in_line[lex.instream.tell() - len(lex._pushback_chars)]
            t = lex.get_token()
            if t is None:
                break
            while p < len(line) and line[p] in " \t\n\\'\"$":
                p += 1
            toks.append((p, t))
    except ValueError:
        unread |= depth == 0
    words, folders = [], []
    for k, (p, t) in enumerate(toks):
        if not set(t) <= SHELL_OPS:
            words.append(t)
        chdir = CHDIR.fullmatch(t)
        to = t.split("=", 1)[1] if t.startswith(("--chdir=", "--directory=")) else None
        if t in FOLDER_WORDS or chdir:
            skip = ("(", "q", "qq") if chdir else ()  # chdir(folder), perl's chdir q(folder)
            to = next((u for u in (toks[i][1] for i in range(k + 1, len(toks))) if not u.startswith("-") and u not in skip), None)
            to = None if to is None or set(to) <= SHELL_OPS else to
        if to is not None:
            unread |= substituted(to)
            folders.append((p, to))
        if not set(t) <= SHELL_OPS and re.search(r"[\s;&|<>()]", t):
            if depth == SHELL_DEPTH:
                unread = True
                continue
            inner, more, deep = shell_words(t, depth + 1)
            words += inner
            folders += [(p + q, f) for q, f in more]
            unread |= deep
    return words, folders, unread


def line_words(line, starts):
    """A Bash line with quote marks and backslashes taken out, its words split at shell operators (and again with
    (...) groups read as globs) and as shell_words reads them, the folders relative words are read from (the start
    folders and each folder the line names after cd, pushd or -C, past their options, read from every folder before
    it), over: past FOLDER_BASES folders, so they are not all there, and unread (shell_words). A folder is read as
    each split reads it and as the shell does: the first split cuts m:x/../mobile at ':', the second keeps it whole,
    and only the shell's reading keeps 'm x/../mobile' whole."""
    text = re.sub(r"[\\'\"]", "", line)
    in_line = [i for i, c in enumerate(line) if c not in "\\'\""]  # in_line[i]: where text[i] is in line
    globbed, at = [], []  # at[i]: where text[i] is in globbed; a (...) group's characters are all at its *
    for m in re.finditer(r"\([^()\s]*\)|[^(]+|\(", text):
        group = len(m.group()) > 1 and m.group()[0] == "("
        at += [len(globbed)] * len(m.group()) if group else range(len(globbed), len(globbed) + len(m.group()))
        globbed += ["*"] if group else list(m.group())
    globbed = "".join(globbed)
    at.append(len(globbed))
    shell, read, unread = shell_words(line)
    words = re.split(r"[\s;&|<>()`=,:]+", text) + re.split(r"[\s;&|<>`]+", globbed) + shell
    runs = {s: [m.span() for m in re.finditer(r"[^\s;&|<>`]+", s)] for s in (text, globbed)}
    run_starts = {s: [r[0] for r in spans] for s, spans in runs.items()}

    def whole(s, t, pe):
        """The second split's word of s holding index t, from past index pe when the word holds pe (--chdir=x)."""
        a, b = runs[s][bisect.bisect_right(run_starts[s], t) - 1]
        return s[pe + 1 if pe > a else a:b]

    # Each folder word's folders, by where the word starts in line: the readings of one word are each read from the
    # folders before it, not from each other.
    tos_at = {}
    for p, to in read:
        tos_at.setdefault(p, set()).add(to)
    first = list(re.finditer(r"[^\s;&|<>()`=,:]+", text))
    for k, m in enumerate(first):
        w = m.group()
        if w in FOLDER_WORDS or CHDIR.fullmatch(w):
            skip = ("q", "qq") if CHDIR.fullmatch(w) else ()  # perl's chdir q(folder)
            j = next((j for j in range(k + 1, len(first)) if not first[j].group().startswith("-")
                      and first[j].group() not in skip), None)
            if j is None:
                continue
            ts, pe = first[j].start(), first[j - 1].end()
            raw = whole(text, ts, pe)
            tos = {first[j].group(), raw, raw.rstrip(")")}  # os.chdir(folder)
            if not (ts and at[ts] == at[ts - 1]):  # not inside a group the second split reads as one *
                tos.add(whole(globbed, at[ts], at[pe]))
            tos_at.setdefault(in_line[m.start()], set()).update(tos)
    if unmatched_bracket(line):
        words += [widened(w) for w in words]
        tos_at = {p: tos | set(map(widened, tos)) for p, tos in tos_at.items()}
    bases = list(dict.fromkeys(os.path.normpath(os.path.abspath(s)) for s in starts))
    for _, tos in sorted(tos_at.items()):
        moved = [os.path.normpath(os.path.join(b, to)) for to in map(shell_path, sorted(tos))
                 for b in ([""] if os.path.isabs(to) else bases)]
        bases = list(dict.fromkeys(bases + moved))
        if len(bases) > FOLDER_BASES:
            return text, words, bases, True, unread
    return text, words, bases, False, unread


def slack_folder_refusal(line, starts, home):
    """The refusal for a Bash line that reaches the listener's folder (its words and folders as line_words reads
    them), or whose folders are not all read, or, when a folder cannot be read (unread), that names the folder."""
    text, words, bases, over, unread = line_words(line, starts)
    if over:
        return ("Blocked by the Project Agent safety hook: the guard could not check this line for {} (too many folder "
                "changes to read), so it does not run: write fewer at a time. {}".format(SLACK_SECRETS, ROUTE))
    if unread and any(literal(c) and glob_match("slack-live", c) for w in words for c in shell_path(w).lower().split("/")):
        return ("Blocked by the Project Agent safety hook: the guard could not check this line for {} (it does not "
                "read it as the shell does: {}), so it does not run. {}".format(SLACK_SECRETS, UNREAD, ROUTE))
    recursive = bool(RECURSIVE.search(text))
    if reaches_slack(words + ["."] * recursive, bases, home, recursive=recursive):
        return "Blocked by the Project Agent safety hook: {}. {}".format(SLACK_SECRETS, ROUTE)
    return None


# Past these the paths a call names are not all read, and a names row refuses the call.
GLOB_WORDS, GLOB_NAMES, PATH_WORDS = 64, 4096, 20000  # glob parts, names they match, words times folders
GLOBBY = re.compile(r"[*?\[]")
WALKERS = re.compile(r"(?<![\w.-])(find|gfind|fd|du|tree)(?![\w.-])|(?<![\w.-])ls\s([^;&|]*\s)?(-[A-Za-z]*R|--recursive)")


def deny_patterns(profile):
    """The profile's denyPatterns as (regex, names, folders, why, live) rows (regex None for a names row, live its with
    regex or None); or None and why they are malformed."""
    rows, found = (profile or {}).get("denyPatterns", []), []
    if not isinstance(rows, list):
        return None, "not a list"
    texts = lambda v: isinstance(v, list) and bool(v) and all(isinstance(x, str) and x for x in v)
    for k, row in enumerate(rows, 1):
        keys = set(row) if isinstance(row, dict) else set()
        if not (isinstance(row, dict) and isinstance(row.get("why"), str) and (
                keys == {"match", "why"} and isinstance(row["match"], str) and row["match"]
                or keys in ({"names", "why"}, {"names", "folders", "why"}) and texts(row["names"]) and texts(row.get("folders", ["~"]))
                or keys == {"names", "with", "why"} and texts(row["names"]) and isinstance(row["with"], str) and row["with"])):
            return None, ('entry {} is not {{"match": text, "why": text}}, {{"names": [text, ...], "folders": [path, ...], '
                          '"why": text}} or {{"names": [text, ...], "with": text, "why": text}}'.format(k))
        try:
            regex = re.compile(row["match"], re.I) if "match" in row else None
            live = re.compile(row["with"], re.I) if "with" in row else None
        except re.error as e:
            return None, "entry {}: {}".format(k, e)
        found.append((regex, [n.lower() for n in row.get("names", [])], row.get("folders", []), row["why"], live))
    return found, None


def expanded(path):
    """A path as the shell may expand it (shell_path), $XDG_STATE_HOME read as its default when unset."""
    return shell_path(re.sub(r"\$\{?XDG_STATE_HOME\}?", lambda _m: os.environ.get("XDG_STATE_HOME") or "~/.local/state", path))


def deny_reach(paths, bases, recursive, on_machine):
    """(forms, globs, roots, over) of the paths. forms: each path expanded, read from each base when relative,
    normalized, as written and with links resolved, and (on_machine) each glob part read as the names it matches here
    with the rest of the path after it. globs: the glob parts, in lower case. roots: the folders a recursive read
    starts from: every form when recursive, and the folder before a path's first glob part when recursive or the path
    holds **. over: a bound was passed, so the forms are not all there."""
    forms, globs, roots, left = set(), set(), set(), [GLOB_WORDS, GLOB_NAMES]
    paths = list(dict.fromkeys(p for p in paths if p))
    if len(paths) * len(bases) > PATH_WORDS:
        return forms, globs, roots, True
    for p in map(expanded, paths):
        for f in {os.path.normpath(os.path.join(b, p)) for b in ([""] if os.path.isabs(p) else bases)}:
            forms |= {f, real_path(f)}
            parts = f.split("/")
            marks = [k for k, part in enumerate(parts) if GLOBBY.search(part)]
            globs |= {parts[k].lower() for k in marks}
            if marks and (recursive or "**" in f):
                top = "/".join(parts[:marks[0]]) or "/"
                roots |= {top, real_path(top)}
            for k in marks if on_machine else []:
                left[0] -= 1
                for g in glob_paths("/".join(parts[:k + 1])) if left[0] >= 0 else []:
                    left[1] -= 1
                    if left[1] < 0:
                        break
                    forms |= {os.path.join(g, *parts[k + 1:]), os.path.join(os.path.realpath(g), *parts[k + 1:])}
    return forms, globs, roots | (forms if recursive else set()), min(left) < 0


def literal(part):
    """A glob part has a literal character besides its extension (*.py, * and ? do not)."""
    return bool(re.sub(r"\*|\?|\[[^\]]*\]?", "", re.sub(r"\.[^.*?\[\]]+$", "", part)))


def worktree_root(folder):
    """The worktree that holds folder, as written and with links resolved: the outermost of its task record's folder
    and its git root (the nearest folder above it holding .git), else folder itself."""
    real = os.path.realpath(folder)
    found, up = [], real
    task = find_task(folder)
    if task:
        found.append(os.path.realpath(task["root"]))
    while not os.path.exists(os.path.join(up, ".git")) and os.path.dirname(up) != up:
        up = os.path.dirname(up)
    if os.path.exists(os.path.join(up, ".git")):
        found.append(up)
    root = min((f for f in found if (real + "/").startswith(f.rstrip("/") + "/")), key=len, default=real)
    below = len(real.rstrip("/").split("/")) - len(root.rstrip("/").split("/"))
    written = os.path.normpath(os.path.abspath(folder)).split("/")
    return {root, "/".join(written[:len(written) - below]) or "/"}


def deny_pattern_refusal(tool, tool_input, starts, profile):
    """The refusal a profile's denyPatterns gives a call. A match row: its regex in a Bash line as written, with quote
    marks and backslashes taken out, normalized, or as its words. A names row: one of its names in that text or in a
    path the call names (a tool's path, Glob's pattern, Grep's glob, each Bash word, in each form deny_reach gives), a
    glob part with a literal character that can match a name's last part, a path in one of its folders (glob parts
    read as globs), or a recursive read (Glob, Grep, a ** path, a line RECURSIVE or WALKERS finds) starting at a folder
    that holds one of them. A names row with a with regex counts only in a Bash line that regex also finds. The path of
    the worktree that holds the start folder is not read for names, unless it is in one of the folders. With a names row that counts, a call
    whose paths are not all read (a bound passed) is refused; a $'..' escape the guard does not read is refused before
    this (ESCAPE)."""
    rows, broken = deny_patterns(profile)
    name = (profile or {}).get("name")
    if broken:
        return ("Blocked by the Project Agent safety hook: the {} profile's denyPatterns is malformed ({}), so no tool call "
                "runs until the profile is fixed. {}".format(name, broken, ROUTE))
    if not rows:
        return None
    refusal = lambda why: "Blocked by the Project Agent safety hook: {} ({} profile). {}".format(why, name, ROUTE)
    guard, line = _load_guard(), tool_input.get("command") or ""
    if tool == "Bash":
        text, words, bases, folders_over, unread = line_words(line, starts[:1])
        texts = [line, text, guard.normalized(line), " ".join(w for found in command_words(line) for w in found)]
        recursive = bool(RECURSIVE.search(text) or WALKERS.search(text))
        paths, given = words + ["."] * recursive, []
    else:
        path = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("notebook_path") or ""
        inner = tool_input.get("pattern") if tool == "Glob" else tool_input.get("glob") if tool == "Grep" else None
        inner = inner if isinstance(inner, str) and inner else None
        texts, bases, recursive, folders_over, unread = [], starts[:1], tool in ("Glob", "Grep"), False, False
        inners = [inner, widened(inner)] if inner and unmatched_bracket(inner) else [inner] if inner else []
        paths = [path or "."] + ([i if i.startswith(("/", "~", "$")) else os.path.join(path or ".", i) for i in inners]
                                 if tool == "Glob" else [])
        given = ["/" + i.lower() + "/" for i in inners] if tool == "Grep" else []
    for regex, _, _, why, _ in rows:
        if regex and any(regex.search(t) for t in texts):
            return refusal(why)
    named = [row for row in rows if row[0] is None]
    if not named:
        return None
    held = [{f.lower() + "/" for d in map(expanded, folders) for f in (os.path.normpath(os.path.abspath(d)), os.path.realpath(d))}
            for _, _, folders, _, _ in named]
    # The worktree's own path (it may be named after its task) is not read, and no folder below it is: a session folder
    # or chdir inside the worktree would otherwise hide a name's folder part (mobile/ of mobile/install.sh).
    start = {f.lower().rstrip("/") + "/" for f in worktree_root(starts[0])}
    own = [] if any(s.startswith(d) for s in start for d in set().union(*held)) else sorted(start, key=len, reverse=True)
    lowered = [t.lower() for t in texts]
    for o in (o for o in own if len(o) > 1):
        lowered = [t.replace(o[:-1], "") for t in lowered]
    forms, globs, roots, over = deny_reach(paths, bases, recursive, tool not in ("Glob", "Grep"))
    over = over or folders_over
    forms = {f.lower() for f in forms}
    seen = [next(((f + "/")[len(o):] for o in own if (f + "/").startswith(o)), f + "/") for f in forms] + given
    # A with regex is read in the line and in what its globs match here (s*e is serve where a file serve exists).
    live = [t for t in lowered + [" ".join(seen)] if tool == "Bash"]
    kept = [(row, d) for row, d in zip(named, held) if row[4] is None or any(row[4].search(t) for t in live)]
    if not kept:
        return None
    for (_, names, folders, why, _), _ in kept:
        if any(n in t for n in names for t in lowered):
            return refusal(why)
    for (_, names, folders, why, _), _ in kept:
        tops = {n.rstrip("/").rsplit("/", 1)[-1] for n in names + [expanded(d).lower() for d in folders]}
        if unread and any(n in t for n in tops for t in lowered):
            return refusal(why + ", in a line the guard does not read as the shell does ({})".format(UNREAD))
    globs |= {g for t in given for g in t.split("/") if GLOBBY.search(g)}
    roots = {r.lower().rstrip("/") + "/" for r in roots}
    inside = lambda f, d: "in" in glob_reach(f.split("/"), d[:-1].split("/")) if GLOBBY.search(f) else (f + "/").startswith(d)
    for (_, names, _, why, _), folders in kept:
        tops = {n.rstrip("/").rsplit("/", 1)[-1] for n in names}
        if (any(n in f for n in names for f in seen) or any(literal(g) and glob_match(t, g) for g in globs for t in tops)
                or any(inside(f, d) for f in forms for d in folders) or any(d.startswith(r) for r in roots for d in folders)):
            return refusal(why)
    if over:
        return ("Blocked by the Project Agent safety hook: the {} profile's denyPatterns could not check this call (too many "
                "globs, names or words to read), so it does not run: write fewer at a time. {}".format(name, ROUTE))
    return None


def find_task(start):
    """The worktree's task record ({task, space, fix, root}), walking up from start."""
    folder = os.path.realpath(start)
    while True:
        record = pa.read_json(os.path.join(folder, TASK_FILE))
        if record:
            return dict(record, root=folder)
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


def space_from_terminal():
    seen, address = set(), os.environ.get("HC_TERMINAL_ID")
    while address and address not in seen and len(seen) < 6:
        seen.add(address)
        info = pa.hc_get(address)
        if (info.get("labels") or {}).get("herdr.pa"):
            return info["labels"]["herdr.pa"]
        address = info.get("parent")
    return None


def load_context(space):
    directory = pa.space_dir(space)
    agent = pa.read_json(os.path.join(directory, "agent.json"))
    if not agent:
        raise pa.Problem("no Project Agent state for space " + space)
    return directory, agent, pa.load_profile(agent.get("profile"))


def command_for(kind, agent, profile):
    """The space's own command (agent.json "commands"), else the profile's. kind: lint | affected | full."""
    own = (agent.get("commands") or {}).get(kind)
    if own:
        return own
    value = profile.get("lint") if kind == "lint" else (profile.get("tests") or {}).get(kind)
    if value and value.startswith("hooks/"):
        value = os.path.join(profile["_folder"], value)
    return value or None


def git_status(root, every=False):
    """The worktree's uncommitted files, or None when git cannot answer in 30 s; every=True lists each file under an
    untracked folder, not the folder. -z: paths as they are, never quoted (t-136, t-133 RL6)."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "-z"] + (["--untracked-files=all"] if every else []), cwd=root,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    files, fields = [], iter(out.decode("utf-8", "surrogateescape").split("\0"))
    for entry in fields:
        if "R" in entry[:2] or "C" in entry[:2]:  # a rename or copy: its source path is the next field
            next(fields, None)
        if entry[3:] and not entry[3:].startswith(".claude/"):
            files.append(entry[3:])
    return files


def changed_files(root, every=False):
    """git_status's list; [] when git cannot answer."""
    return git_status(root, every) or []


TIMED_OUT = "(timed out after {} s)"  # run_shell's last line when the command outlived its limit
KILL_GRACE = 5  # t-147: seconds a command's process group has to end on SIGTERM before SIGKILL


def end_group(proc, grace):
    """t-147: ends what is left of proc's process group (its own, start_new_session): SIGTERM, up to grace s for it
    to go (proc itself reaped meanwhile, so it is not counted as a zombie), then SIGKILL. Never raises."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except OSError:  # ESRCH: nothing left (EPERM on macOS: only zombies left)
            return
        end = time.monotonic() + (grace if sig == signal.SIGTERM else 0)
        while time.monotonic() < end:
            proc.poll()
            try:
                os.killpg(proc.pid, 0)
            except OSError:
                return
            time.sleep(0.05)


def run_shell(command, cwd, files, timeout, extra_env=None, mark=None, first=None):
    """Runs a configured command. {file}/{files} are filled in; PA_CHANGED_FILES lists them, one per line.

    t-147: it runs in a process group of its own, stdin /dev/null, its output in a temp file (no pipe that a
    grandchild could hold open). Its limit is timeout s; with mark and first, first s unless the file mark exists by
    then (the command entered the slot step), and then timeout s from the start. At the limit the whole group is
    ended (end_group) and the last line is TIMED_OUT; what a clean exit leaves in the group is ended too."""
    quoted = " ".join(shlex.quote(f) for f in files)
    line = command.replace("{files}", quoted).replace("{file}", quoted)
    env = dict(os.environ, PA_CHANGED_FILES="\n".join(files), **(extra_env or {}))
    limit = first if mark and first is not None and first < timeout else timeout
    code = None
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(["sh", "-c", line], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        began = time.monotonic()
        try:
            while code is None:
                try:
                    code = proc.wait(timeout=max(0, began + limit - time.monotonic()))
                except subprocess.TimeoutExpired:
                    if limit == timeout or not os.path.exists(mark):
                        break
                    limit = timeout  # in the slot step: the whole limit, counted from the start
        finally:
            end_group(proc, KILL_GRACE)
            if code is None:
                try:
                    proc.wait(timeout=KILL_GRACE)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        out.seek(0)
        text = out.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    if code is None:
        return 124, text + "\n" + TIMED_OUT.format(limit)
    return code, text


def tail(text, lines=40):
    rows = text.rstrip().splitlines()
    return "\n".join((["... ({} more lines above)".format(len(rows) - lines)] if len(rows) > lines else []) + rows[-lines:])


def block(message):
    print(message, file=sys.stderr)
    sys.exit(2)


# ---- hooks ------------------------------------------------------------------------------------

def hook_input():
    try:
        return json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except ValueError:
        return {}


def hook_context(data):
    record = find_task(data.get("cwd") or os.getcwd())
    if not record:
        return None, None, None
    try:
        _dir, agent, profile = load_context(record["space"])
    except pa.Problem:
        return record, {}, {}
    return record, agent, profile


def hook_lint(data, _args):
    record, agent, profile = hook_context(data)
    path = (data.get("tool_input") or {}).get("file_path")
    command = record and command_for("lint", agent, profile)
    if not command or not path or not os.path.isfile(path):
        return 0
    code, out = run_shell(command, record["root"], [os.path.relpath(path, record["root"])], 120)
    if code:
        block("Lint failed for {} (task {}). Fix it before going on.\n{}".format(path, record["task"], tail(out)))
    return 0


# t-133: a worker that changed nothing in its worktree since it started (a reviewer, verifier, check or design worker)
# runs no affected tests at its end. The session-start hook records the worktree's state once per worker; first write
# wins, so a resume or a compaction keeps the first state. t-136 (t-133 RL2): the record is in the space's own folder
# (<space>/.hook-starts/, the user's, fenced for workers' editor writes; nothing is written into the worktree), 0600,
# and one that is not the user's or that others can write is not read. (RL5) A snapshot that cannot be taken within
# SNAPSHOT_LIMIT s (git status's own timeout included) is None: no start record, or at the end the tests run.
START_DIR = None  # None: <space>/.hook-starts (tests set a folder of their own)
SNAPSHOT_LIMIT = 20  # seconds a snapshot may take, git status and hashing together
START_KEPT_DAYS = 30  # older records are removed when a new one is written


class OverBudget(Exception):
    pass


def start_path(record, data):
    """The worker's start record, or None when the task's space has no folder here."""
    key = os.environ.get("HC_TERMINAL_ID") or "session:" + str(data.get("session_id") or "none")
    digest = hashlib.sha1("{}\0{}".format(record["root"], key).encode("utf-8")).hexdigest()[:24]
    folder = START_DIR
    if not folder:
        try:
            directory = pa.space_dir(str(record.get("space") or ""))
        except pa.Problem:
            return None
        folder = os.path.join(directory, ".hook-starts") if os.path.isdir(directory) else None
    return folder and os.path.join(folder, "pa-hook-start-{}.json".format(digest))


def hashed(path, digest, deadline):
    """Adds the file's bytes to digest, 1 MB at a time; OverBudget past the deadline."""
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
            if time.monotonic() > deadline:
                raise OverBudget()
    return digest


def entry_state(path, deadline):
    """A link's target (what git records, t-133 N2), a folder git lists whole (a nested repository: every path and
    file below it), else the sha1 of the file's bytes."""
    if os.path.islink(path):
        return "link:" + os.readlink(path)
    if not os.path.isdir(path):
        return hashed(path, hashlib.sha1(), deadline).hexdigest()
    digest = hashlib.sha1()
    for top, dirs, names in os.walk(path):
        dirs.sort()
        for name in sorted(names) + [d for d in dirs if os.path.islink(os.path.join(top, d))]:
            full = os.path.join(top, name)
            digest.update(os.path.relpath(full, path).encode("utf-8", "surrogateescape") + b"\0")
            try:
                digest.update(("link:" + os.readlink(full)).encode("utf-8", "surrogateescape") if os.path.islink(full)
                              else hashed(full, hashlib.sha1(), deadline).digest())
            except OSError:
                digest.update(b"gone")
    return "dir:" + digest.hexdigest()


def tree_state(root):
    """{head, files: {path: entry_state, or "gone"}} of the worktree's changed files, each file under an untracked
    folder listed on its own (git_status every=True), or None (git did not answer, or over SNAPSHOT_LIMIT)."""
    deadline = time.monotonic() + SNAPSHOT_LIMIT
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              universal_newlines=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    listed, files = git_status(root, every=True), {}
    if listed is None or time.monotonic() > deadline:
        return None
    for rel in listed:
        try:
            files[rel] = entry_state(os.path.join(root, rel), deadline)
        except OverBudget:
            return None
        except OSError:
            files[rel] = "gone"
    return {"head": head, "files": files}


def write_start(path, state):
    """Writes the record once: a private temp file linked into place, so the first write wins even in a race."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    old = time.time() - START_KEPT_DAYS * 86400
    for name in os.listdir(folder):
        try:
            if name.startswith("pa-hook-start-") and os.lstat(os.path.join(folder, name)).st_mtime < old:
                os.unlink(os.path.join(folder, name))
        except OSError:
            pass
    fd, temp = tempfile.mkstemp(dir=folder, prefix=".pa-hook-start-")  # 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.link(temp, path)
    except FileExistsError:
        pass
    finally:
        os.unlink(temp)


def hook_session_start(data, _args):
    record = find_task(data.get("cwd") or os.getcwd())
    path = record and start_path(record, data)
    if not path or os.path.lexists(path):
        return 0
    state = tree_state(record["root"])
    if state is None:
        return 0
    try:
        write_start(path, dict(state, root=record["root"], task=record.get("task"), at=pa.now()))
    except OSError:
        pass
    return 0


def unchanged_since_start(record, data):
    path = start_path(record, data)
    try:
        info = os.lstat(path) if path else None
    except OSError:
        info = None
    if not info or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        return False  # none, or not the user's own: the tests run
    start = pa.read_json(path)
    if not isinstance(start, dict) or start.get("root") != record["root"]:
        return False
    now = tree_state(record["root"])
    return now is not None and now["head"] == start.get("head") and now["files"] == start.get("files")


# t-079 I2 (t-072 RL-5): the affected-tests hook's run_shell limit is a whole slot wait plus a whole run, so a run
# that waited long for the suite slot still has its own time once it has it
AFFECTED_WAIT = 840  # the slot step's wait at most (pa_suite.SLOT_WAIT_LIMIT)
AFFECTED_RUN = 900  # the run's own time once it has the slot (PA_SUITE_RUN_LIMIT is this less DEADLINE_SPARE);
# t-147: also the whole limit of a command that never entered the slot step (no PA_HOOK_SLOT_MARK made)
AFFECTED_LIMIT = AFFECTED_WAIT + AFFECTED_RUN
DEADLINE_SPARE = 30  # R14: PA_SUITE_DEADLINE is this long before that limit


# t-117 R7: the slot step's own could-not-run last lines, as pa_suite prints them (NOT_RUN_PREFIX, NO_SLOT_TEXT,
# STOPPED_TEXT there): `run-all.sh: not run on <M>: ...` / `run-all.sh: not run: ...`, `<who>: no slot came free in
# ...`, `<who>: stopped waiting for the suite slot after ...`. Any other 124 or 125 is the command's own.
COULD_NOT_RUN = re.compile(r"^(?:run-all\.sh: not run(?: on |: )|\S+: no slot came free in |"
                           r"\S+: stopped waiting for the suite slot after )")


def could_not_run(out):
    """R7: the last non-empty line, when it is one of the slot step's could-not-run lines, else None."""
    lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
    return lines[-1].rstrip(".") if lines and COULD_NOT_RUN.match(lines[-1]) else None


def not_run_line(out):
    """R15: the line that says why the tests did not run: the last `... not run ...` / `no slot came free` line,
    else the last line."""
    lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
    for line in reversed(lines):
        if re.search(r"\bnot run\b|no slot came free", line):
            return line.rstrip(".")
    return lines[-1].rstrip(".") if lines else "(no output)"


def did_not_finish(out):
    """MF-J2-1: the line that says the tests started and did not end, else None: run_shell's own timeout (its last
    line) or the slot step's `run-all.sh: did not finish on <M>: ...` (the deadline or the machine's limit during the
    run). A test the change makes hang ends this way; it is a failure to fix, never "could not run"."""
    lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
    if lines and (re.fullmatch(re.escape(TIMED_OUT).replace(r"\{\}", r"\d+"), lines[-1])
                  or lines[-1].startswith("run-all.sh: did not finish on ")):
        return lines[-1].rstrip(".")
    return None


def hook_affected(data, args):
    record, agent, profile = hook_context(data)
    if not record:
        return 0
    files = changed_files(record["root"])
    command = command_for("affected", agent, profile)
    if not files or not command:
        return 0
    if unchanged_since_start(record, data):
        return 0
    # t-107 R14: the slot step's wait and a run on a machine end before this hook's own limit (less 30 s); t-079 I2:
    # a run on this Mac is ended by the slot step once it has run PA_SUITE_RUN_LIMIT s after taking the slot
    # t-147 (RL-b): a command that has not entered the slot step (run-all.sh makes the mark just before it) by
    # AFFECTED_RUN s is ended then: it had no slot wait, so it gets the run's own time only
    with tempfile.TemporaryDirectory(prefix="pa-hook-") as marks:
        mark = os.path.join(marks, "slot")
        code, out = run_shell(command, record["root"], files, AFFECTED_LIMIT,
                              {"PA_SUITE_DEADLINE": str(int(time.time()) + AFFECTED_LIMIT - DEADLINE_SPARE),
                               "PA_SUITE_RUN_LIMIT": str(AFFECTED_RUN - DEADLINE_SPARE), "PA_HOOK_SLOT_MARK": mark},
                              mark=mark, first=AFFECTED_RUN)
    if not code:
        return 0
    unfinished = did_not_finish(out) if code == 124 else None
    if code in (124, 125) and not unfinished and could_not_run(out):  # R15, t-117 R7: could not run (no slot, not
        # reachable, refused, the wait's deadline: the slot step's own last line), not a test failure
        message = "The affected tests could not run (task {}): {}. Do not change code for this; report " \
                  "it.\n{}".format(record["task"], not_run_line(out), tail(out, 20))
        if "--stop" in args:  # let the session stop, saying so
            print(message, file=sys.stderr)
            return 1
        block(message)
    if unfinished:  # MF-J2-1: started and did not end: a test may hang; fix it like a failure
        message = "The affected tests did not finish (task {}): {}. A test may hang: fix the code and run them " \
                  "again.\n{}".format(record["task"], unfinished, tail(out))
    else:
        message = "The tests affected by this session's changes fail (task {}). Fix the code and run them again.\n{}".format(record["task"], tail(out))
    if "--stop" in args:
        # Hold the session open a few times, then let it end and say so, rather than loop forever.
        counter = os.path.join(tempfile.gettempdir(), "pa-hook-stop-{}".format(re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id", "none")))))
        count = int(pa.read_text(counter).strip() or 0) + 1
        with open(counter, "w") as f:
            f.write(str(count))
        if count > 3:
            print(message + "\n(Held this session open 3 times already; letting it stop. Report the failure.)", file=sys.stderr)
            return 1
    block(message)


def hook_test_lock(data, _args):
    record = find_task(data.get("cwd") or os.getcwd())
    path = (data.get("tool_input") or {}).get("file_path")
    if not record or not record.get("fix") or not path:
        return 0
    rel = os.path.relpath(os.path.realpath(path), record["root"])
    if TEST_FILE.search(rel):
        block("Test files are locked during a fix task ({}): {} was not changed. Fix the code so the existing "
              "failing test passes; if the test itself is wrong, stop and report that.".format(record["task"], rel))
    return 0


def hook_guard(data, args):
    """The guard fails closed: anything that goes wrong in it refuses the call (block() exits through SystemExit)."""
    try:
        if not isinstance(data, dict) or not data.get("tool_name"):
            # Malformed or empty hook input (hook_input gives {}): nothing can be checked, so nothing runs.
            raise ValueError("no tool call in the hook input")
        return _hook_guard(data, args)
    except Exception as e:  # noqa: BLE001 - card d-038: every failure refuses
        block(GUARD_UNAVAILABLE.format("{}: {}".format(type(e).__name__, e)[:200]))


def guard_folders(data):
    """The folders a tool call may run in, and the task record (REVIEW-3 M5: the hook does not assume that its cwd is
    the Bash tool's folder). Tried in order: the reported cwd, the project folder, the hook's own folder; the first
    task record found wins, and its worktree root is one more folder."""
    candidates = [data.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR"), os.getcwd()]
    candidates = [c for c in dict.fromkeys(candidates) if c]
    for folder in candidates:
        record, agent, profile = hook_context(dict(data, cwd=folder))
        if record:
            return candidates + [record["root"]], (record, agent, profile)
    return candidates, hook_context(data)


PUBLISH_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
MCP_REFUSED = ("Refused by the Project Agent's guard: {} publishes or merges a change request, which this tool never does for "
               "a worker. On the person's Publish answer, publish with the command line, which the guard checks; else say in "
               "your report that it is ready to publish.")


def git_line(repo, *args):
    """git's output in repo, stripped, or None when it fails or takes more than 3 s."""
    try:
        done = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              universal_newlines=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def publish_entries(card):
    """The card's publish list when it is a non-empty list of well-formed entries, else None."""
    entries = card.get("publish")
    text = lambda e, key: e.get(key) is None or isinstance(e.get(key), str)
    if not isinstance(entries, list) or not entries or not all(
            isinstance(e, dict) and isinstance(e.get("repo"), str) and os.path.isabs(e["repo"]) and isinstance(e.get("commit"), str)
            and PUBLISH_COMMIT.fullmatch(e["commit"]) and text(e, "changeRequest") and text(e, "branch") for e in entries):
        return None
    return entries


def same_folder(a, b):
    return os.path.realpath(a).lower() == os.path.realpath(b).lower()


def publish_word(record, check):
    """None when an answered Publish card of the worker's task, read from its space's decisions/ now, has an entry for
    the worker's repository, every entry's commit is HEAD in its repo now, and check(entry) is None for that entry; else
    (reason, worded): the first reason, worded when such a card exists whatever its commit."""
    if not record:
        return "this folder has no task record", False
    task, folder = record.get("task"), os.path.join(pa.space_dir(record["space"]), "decisions")
    found, other = [], False
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        card = pa.read_json_safe(os.path.join(folder, name)) if name.endswith(".json") else None
        entries = publish_entries(card) if isinstance(card, dict) and card.get("task") == task else None
        mine = next((e for e in entries or [] if same_folder(e["repo"], record["root"])), None)
        if mine is None or card.get("status") != "answered":
            continue
        if card.get("other") is True or card.get("answer") == "Other":
            other = card.get("id") or name
        elif card.get("answer") == "Publish":
            found.append((entries, mine))
    if not found:
        return ("the card {} was answered Other: no tool acts on Other; the Project Agent asks again".format(other), False) if other \
            else ("no answered Publish card for task {}".format(task), False)
    reasons = []
    for entries, mine in found:
        heads = [(e, git_line(e["repo"], "rev-parse", "HEAD")) for e in entries]
        moved = next(((e, h) for e, h in heads if h != e["commit"]), None)
        reason = "the card's commit {} is not HEAD {} in {}: a commit after the word, so the Project Agent asks again".format(
            moved[0]["commit"], moved[1] or "(unreadable)", moved[0]["repo"]) if moved else check(mine)
        if reason is None:
            return None
        reasons.append(reason)
    return reasons[0], True


SPLITS = re.compile(r"[\s;&|()<>]")  # a blank or a character that ends a simple command or starts a redirect


def command_words(line, depth=0, guard=None):
    """The simple commands of a line as word lists, each redirect target as a word list of its own (a program may read
    its script from it), then those of each word or redirect target holding a blank or a separator, read as a line of
    its own (the script of sh -c, eval, ssh or a here-string), 4 levels deep."""
    redirects, guard = [], guard or _load_guard()
    commands = guard.simple_commands(line, redirects)
    found = list(commands) + [[t] for _, t in redirects if t]
    for text in [w for words in commands for w in words] + [t for _, t in redirects if t] if depth < 4 else []:
        if SPLITS.search(text):
            found += command_words(text, depth + 1, guard)
    return found


def command_text(words):
    """A simple command as text, each word kept one word: its blanks and separators made _."""
    return " ".join(SPLITS.sub("_", w) for w in words)


def programs_of(patterns):
    """The program each profile pattern names first (cr in \\bcr\\b..., pipelines and pipeline in \\bpipelines?\\b), its
    escapes (\\b, \\s, \\w) and flag groups ((?is)) taken out: a guess, used only to refuse more."""
    found = [re.search(r"[A-Za-z][\w.-]*(\?)?", re.sub(r"\\.|\(\?[A-Za-z]+\)", "", p.lower())) for p in patterns]
    return tuple(n for m in found if m for n in ([m.group()[:-1], m.group()[:-2]] if m.group(1) else [m.group()]))


def alone(command, hits, publishing):
    """The profile publish is the program of the line's one simple command, with nothing before it, and no other
    command text of the line matches it."""
    guard = _load_guard()
    commands = guard.simple_commands(command)
    if len(commands) != 1 or guard.program_position(commands[0]) or hits != [command_text(commands[0])]:
        return False
    return bool(re.match(publishing["match"], command_text([guard.program(commands[0][0])] + commands[0][1:])))


def one_command(command, cwd, root):
    """The reason a publish line is not a command of its own in the card's repository, or None: one simple command, no
    $, backquote, unquoted ( or ) or word the shell rewrites, and cwd inside root's repository."""
    guard = _load_guard()
    if len(guard.simple_commands(command)) != 1 or re.search(r"[`$]", command) or re.search(r"[()]", guard.unquoted(command)) \
            or guard.respelled(command):
        return guard.ALONE
    top = git_line(cwd, "rev-parse", "--show-toplevel") if cwd else None
    if top is None or not same_folder(top, root):
        return "the command runs in {}, not in the card's repository {}".format(top or cwd, root)
    return None


def target_reason(kind, args, entry, root, mains):
    """R5's checks of a gh pr or push against the card's entry for this repository: None, or the reason."""
    branch, current = entry.get("branch"), git_line(root, "rev-parse", "--abbrev-ref", "HEAD")
    if kind == "push":
        remote, pushed = args
        if remote not in (git_line(root, "remote") or "").split():
            return "the remote {} is not one git remote lists".format(remote)
        if pushed != current:
            return "the command pushes {}, the current branch is {}".format(pushed, current)
        if branch is None:
            return "the card names no branch"
        if pushed != branch:
            return "the command names {}, the card names {}".format(pushed, branch)
        return "{} is a main branch".format(pushed) if pushed in mains else None
    if kind == "create":
        if branch is None:
            return "the card names no branch"
        return None if current == branch else "the current branch is {}, the card names {}".format(current, branch)
    named, url = args[0], entry.get("changeRequest")
    if named is None:
        return None
    number = re.fullmatch(r"#?(\d+)", named)
    if url and (named == url or number and url.rstrip("/").endswith("/pull/" + number.group(1))):
        return None
    return "the command names {}, the card names {}".format(named, url or "no change request")


def change_request_reason(publishing, hits, entry):
    """R6: each publishing command (hits, as command_text) names a change request (publishing["target"], read through
    publishing["id"]), and each one named is the entry's."""
    read = lambda text: re.fullmatch(publishing["id"], text or "")
    found = [[m.group(1) for m in re.finditer(publishing["target"], text)] for text in hits]
    named, card = [t for each in found for t in each], read(entry.get("changeRequest"))
    if not all(found) or not all(read(t) for t in named):
        return "the command names no change request"
    wrong = next((t for t in named if not card or read(t).group(1) != card.group(1)), None)
    return wrong and "the command names {}, the card names {}".format(wrong, entry.get("changeRequest") or "no change request")


def option_rules(options):
    """A profile's programOptions read as (program, flags, values) entries, and the malformed ones as (program, why),
    program None when no program can be read from it: data of another shape must refuse, never loosen the list."""
    if not isinstance(options, list):
        return [], [(None, "it is not a list")]
    rules, broken = [], []
    for rule in options:
        if not isinstance(rule, dict):
            broken.append((None, "an entry is not an object"))
            continue
        given, program = rule.get("program"), _load_guard().program
        name = program(given.strip()) if isinstance(given, str) else ""
        flags, values = rule.get("flags", []), rule.get("values", {})
        if not re.fullmatch(r"\w[\w.+-]*", name):
            broken.append((None, "an entry names no program"))
        elif given != given.strip() or program(given) != given.lower():
            broken.append((name, "program is not a bare name"))
        elif not isinstance(flags, list) or not all(isinstance(f, str) for f in flags):
            broken.append((name, "flags is not a list of strings"))
        elif not isinstance(values, dict) or not all(isinstance(v, str) and compiles(v) for v in values.values()):
            broken.append((name, "values is not an object of option to regex"))
        else:
            rules.append((name, flags, values))
    return rules, broken


def compiles(pattern):
    try:
        re.compile(pattern)
        return True
    except re.error:
        return False


def options_reason(words, program, flags, values, named):
    """Why a simple command breaks a profile's programOptions entry, or None. Every word naming its program, wherever
    it stands (after a launcher, eval, find -exec), starts a use: each later word must be one of its flags, or one of
    its values options followed by a word its regex takes whole; each option once. named: the guard's program()."""
    for start in [k for k, word in enumerate(words) if named(word) == program]:
        seen, k = set(), start + 1
        while k < len(words):
            word = words[k]
            if word not in flags and word not in values:
                return "`{}` is not on the list".format(word)
            if word in seen:
                return "`{}` is given twice".format(word)
            seen.add(word)
            if word in values:
                if k + 1 == len(words):
                    return "`{}` needs a value as the next word".format(word)
                if not re.fullmatch(values[word], words[k + 1]):
                    return "`{}` is not a value `{}` takes".format(words[k + 1], word)
                k += 1
            k += 1
    return None


def _hook_guard(data, _args):
    starts, (record, agent, profile) = guard_folders(data)
    tool, tool_input = data.get("tool_name"), data.get("tool_input") or {}
    extra_commands = [(p, "a release tool ({} profile)".format(profile.get("name"))) for p in (profile or {}).get("releaseTools", [])]
    extra_paths = [(p, "a secret ({} profile)".format(profile.get("name"))) for p in (profile or {}).get("secretPaths", [])]
    mains = ["main", "master", "trunk"] + list((profile or {}).get("mainBranches", []))
    if tool == "Bash":
        command, cwd = tool_input.get("command") or "", data.get("cwd")
        options, broken = option_rules((profile or {}).get("programOptions", []))
        profiled = (profile or {}).get("publishCommands") or extra_commands or options or broken  # else a missing guard must not come before the refusals below
        lines = command_words(command) if profiled else []
        texts = [command_text(words) for words in lines]
        for publishing in (profile or {}).get("publishCommands", []):
            hits = [text for text in texts if re.search(publishing["match"], text)]
            if hits:
                found = publish_word(record, lambda e: one_command(command, cwd, record["root"]) or change_request_reason(
                    publishing, hits, e)) if alone(command, hits, publishing) else (_load_guard().ALONE, True)
                if found:
                    block(_load_guard().DENY_PUBLISH.format(_load_guard().shown(command), found[0]))
        for name, why in broken:
            if name is None and not _load_guard().reads_only(command):
                block("Blocked by the Project Agent safety hook: the {} profile's programOptions is malformed ({}), so only lines "
                      "that read run until the profile is fixed. {}".format(profile.get("name"), why, ROUTE))
            if name and name in map(_load_guard().program, (word for words in lines for word in words)):
                block("Blocked by the Project Agent safety hook: the {} profile's programOptions entry for {} is malformed ({}), so "
                      "{} does not run until the profile is fixed. {}".format(profile.get("name"), name, why, name, ROUTE))
        for name, flags, values in options:
            named = _load_guard().program
            why = next(filter(None, (options_reason(words, name, flags, values, named) for words in lines)), None)
            if why:
                listed = flags + ["{} <value>".format(o) for o in values]
                block("Blocked by the Project Agent safety hook: {}. {} runs only with these options, each at most once, spelled "
                      "exactly, a value as the next word: {} ({} profile). {}".format(
                          why, name, ", ".join(listed), profile.get("name"), ROUTE))
        for pattern, what in DENY_COMMANDS:
            if re.search(pattern, command):
                block("Blocked by the Project Agent safety hook: {}. {}".format(what, ROUTE))
        for pattern, what in extra_commands:
            if re.search(pattern, " ; ".join(texts)):
                block("Blocked by the Project Agent safety hook: {}. {}".format(what, ROUTE))
        if re.search(r"\bgit\s+push\b[^;&|]*[\s:/](" + "|".join(re.escape(b) for b in mains) + r")(\s|$)", command):
            block("Blocked by the Project Agent safety hook: a push to the main branch. " + ROUTE)
        if re.search(r"\bgit\s+push\b", command) and record:
            branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=record["root"], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()
            if branch in mains:
                block("Blocked by the Project Agent safety hook: a push from the main branch ({}). {}".format(branch, ROUTE))
        # After the refusals above (unchanged): the denylist.
        publish = (lambda kind, *args: publish_word(record, lambda e: one_command(command, cwd, record["root"]) or target_reason(
            kind, args, e, record["root"], mains))) if record else None
        listed = tuple(rule[0] for rule in options + broken if rule[0])
        refusal = slack_folder_refusal(command, starts[:1], pa.ROOT) or _load_guard().check_command(command, publish, programs_of(
            [p.get("match", "") for p in (profile or {}).get("publishCommands", [])] + (profile or {}).get("releaseTools", [])) + listed)
        if refusal:
            block(refusal)
        guard, matches = _load_guard(), [p.get("match", "") for p in (profile or {}).get("publishCommands", [])]
        loose = guard.normalized(command)  # a line that is not plain, read as its words may spell it
        if (matches or extra_commands or listed) and not guard.plain(command) and not guard.reads_only(command) and (any(
                re.search(p, loose) for p in matches + [p for p, _ in extra_commands]) or guard.names_a_publisher(
                    loose, programs_of(matches) + listed)):
            block(guard.WRITTEN_OUT.format(guard.shown(command)))
    elif tool.startswith("mcp__"):
        given = json.dumps(tool_input, sort_keys=True)
        for refused in (profile or {}).get("mcpRefusals", []):
            if re.search(refused["tool"], tool) and re.search(refused["input"], given):
                block(MCP_REFUSED.format(tool))
    else:
        path = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("notebook_path") or ""
        # The Slack listener's folder holds its tokens: no file in it is read, no folder that holds it is searched
        if reaches_slack([path or "."], starts[:1], pa.ROOT, recursive=tool == "Grep"):
            block("Blocked by the Project Agent safety hook: the Slack listener's tokens (its slack-live/ folder; {}). {}".format(
                path or "the current folder", ROUTE))
        real = os.path.realpath(os.path.join(starts[0], path)) if path else ""  # through a link, too
        for pattern, what in DENY_PATHS + extra_paths:  # any letter case: the Mac's file system ignores it
            if path and (re.search(pattern, path, re.I) or re.search(pattern, real, re.I)):
                block("Blocked by the Project Agent safety hook: {} ({}). {}".format(what, path, ROUTE))
        if tool in EDIT_TOOLS:
            refusal = _load_guard().check_edit(path, os.path.join(pa.ROOT, "spaces"), cwd=starts, home=pa.ROOT)
            if refusal:
                block(refusal)
    if not tool.startswith("mcp__"):
        refusal = deny_pattern_refusal(tool, tool_input, starts, profile)
        if refusal:
            block(refusal)
    return 0


HOOKS = {"lint-after-edit": hook_lint, "affected-tests": hook_affected, "test-file-lock": hook_test_lock, "guard": hook_guard,
         "session-start": hook_session_start}


# ---- pa-hooks install / remove ------------------------------------------------------------------

def hook_settings():
    run = lambda name: {"type": "command", "command": os.path.join("$HOME", ".local", "bin", "pa-hook") + " " + name}
    return {
        "PreToolUse": [{"matcher": "Edit|Write|MultiEdit", "hooks": [dict(run("test-file-lock"), timeout=10)]},
                       {"matcher": "Bash|Read|Glob|Grep|Edit|Write|MultiEdit|NotebookEdit|mcp__.*", "hooks": [dict(run("guard"), timeout=10)]}],
        "PostToolUse": [{"matcher": "Edit|Write|MultiEdit", "hooks": [dict(run("lint-after-edit"), timeout=150)]}],
        "TaskCompleted": [{"hooks": [dict(run("affected-tests"), timeout=AFFECTED_LIMIT + 30)]}],
        "Stop": [{"hooks": [dict(run("affected-tests --stop"), timeout=AFFECTED_LIMIT + 30)]}],
        "SessionStart": [{"hooks": [dict(run("session-start"), timeout=60)]}],
    }


DENY_RULES = ["Read(.env)", "Read(.env.*)", "Read(**/.env)", "Read(**/.env.*)", "Read(~/.ssh/**)", "Read(**/slack-live/tokens*)",
              "Bash(git push --force*)", "Bash(git push -f*)", "Bash(git reset --hard*)", "Bash(git clean -f*)"]


def ours(entry):
    return any(MARK in (h.get("command") or "") for h in entry.get("hooks", []))


def cmd_hooks(args):
    root = os.path.realpath(os.path.expanduser(args.worktree))
    if not os.path.isdir(root):
        raise pa.Problem("not a folder: " + root)
    path = os.path.join(root, SETTINGS)
    settings = pa.read_json(path, {}) or {}
    hooks = settings.setdefault("hooks", {})
    for event in list(hooks):
        hooks[event] = [e for e in hooks[event] if not ours(e)]
        if not hooks[event]:
            del hooks[event]
    task_path = os.path.join(root, TASK_FILE)
    if args.action == "remove":
        if not hooks:
            settings.pop("hooks", None)
        pa.backup(path, "pa-hooks")
        pa.write_json(path, settings)
        if os.path.exists(task_path):
            os.unlink(task_path)
        print("Project Agent hooks removed from " + root)
        return
    if not args.task:
        raise pa.Problem("pa-hooks install needs --task <id>")
    space = pa.local_id(args.space or space_from_terminal() or "")
    if not space:
        raise pa.Problem("pass --space <id>, or run this from the Project Agent's terminal")
    _directory, agent, _profile = load_context(space)
    locked = fix_lock_refusal(root, agent) if args.fix else None
    for event, entries in hook_settings().items():
        hooks.setdefault(event, []).extend(entries)
    deny = settings.setdefault("permissions", {}).setdefault("deny", [])
    deny.extend(r for r in DENY_RULES if r not in deny)
    pa.backup(path, "pa-hooks")
    pa.write_json(path, settings)
    record = {"task": args.task, "space": space, "fix": bool(args.fix), "installed": pa.now()}
    if args.fix:
        record["lockedAt"] = locked  # t-192 R1.2: HEAD when the lock went on (the tests job's last commit)
    pa.write_json(task_path, record)
    # Keep both files out of commits without touching the repo's tracked ignore file.
    try:
        exclude = subprocess.run(["git", "rev-parse", "--git-path", "info/exclude"], cwd=root, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()
        if exclude:
            exclude = os.path.join(root, exclude)
            have = pa.read_text(exclude)
            # .playwright-mcp/: page snapshots a browser tool leaves in the folder it runs in.
            missing = [p for p in (SETTINGS, TASK_FILE, ".playwright-mcp/") if p not in have]
            if missing:
                os.makedirs(os.path.dirname(exclude), exist_ok=True)
                with open(exclude, "a") as f:
                    f.write(("" if have.endswith("\n") or not have else "\n") + "\n".join(missing) + "\n")
    except OSError:
        pass
    print("Project Agent hooks installed in {} for task {}{}.".format(
        root, args.task, " (fix task: test files locked at {})".format(locked or "no commit") if args.fix else ""))


def fix_lock_refusal(root, agent):
    """t-192 R1.2: before `pa-hooks install --fix` locks test files, no live terminal other than the caller (its
    HC_TERMINAL_ID, the Project Agent's agent.json terminal) may work inside the worktree (its cwd or its foreground's,
    by realpath): the lock must not switch on under a running tests worker. Raises pa.Problem (fails closed when the
    terminal list cannot be read); else HEAD's full id (None for no commit)."""
    live = pa.live_terminals()
    if live is None:
        raise pa.Problem("the terminal list cannot be read (hc ls failed), so a tests worker may still be working in {}; "
                         "the test files are not locked. Run it again once hc answers".format(root))
    me = {a for a in (os.environ.get("HC_TERMINAL_ID"), agent.get("terminal")) if isinstance(a, str) and a}
    busy = sorted(a for a, info in live.items() if a not in me and (
        inside(info.get("cwd"), root) or inside((info.get("foreground") or {}).get("cwd"), root)))
    if busy:
        raise pa.Problem("{} {} working in {}: the test files are locked only once the tests worker is closed (close it, "
                         "then run this again). Nothing was changed".format(", ".join(clean(a) for a in busy),
                                                                           "is" if len(busy) == 1 else "are", root))
    code, head, _err = git(root, "rev-parse", "--verify", "-q", "HEAD")
    return head if not code and head else None


# ---- pa-gate ----------------------------------------------------------------------------------

def applies(rule, task, phase):
    target = str(rule.get("appliesTo") or "all").lower()
    return target in ("all", phase, str(task.get("type", "")).lower(), str(task.get("tier", "")).lower() + " tier")


def gate_commits(worktree, runner=None):
    """The pin: the commit(s) a gate run saw in a task's worktree. One entry when the folder is a git top level,
    one for each src/<name> child that is (a folder of packages), else []. Never raises; records, never fails.
    runner: how to run git, with git()'s signature and result (default: git(), the module's own)."""
    git = globals()["git"] if runner is None else runner
    if not worktree or not os.path.isdir(worktree):
        return []
    root = os.path.realpath(worktree)

    def where(path):
        """(top, common, branch) as the pre-t-094 calls read them, or None: the fallback of entry's first call."""
        code, top, _ = git(path, "rev-parse", "--show-toplevel")
        if code or not top or os.path.realpath(top) != path:
            return None
        code, common, _ = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if code or not common:  # git older than 2.31: no --path-format
            code, common, _ = git(path, "rev-parse", "--git-common-dir")
            common = os.path.join(path, common) if not code and common else None
        _c, branch, _ = git(path, "symbolic-ref", "--short", "-q", "HEAD")
        return top, common, branch or None

    def entry(path):
        # Two calls (t-094 R1, J1-D1). 1: the top level, the absolute common dir and HEAD's short name;
        # --abbrev-ref=loose shortens as symbolic-ref --short does (heads/x when a tag x exists), and HEAD means
        # detached. It fails on an unborn HEAD, a HEAD naming a missing ref, or outside a repository: then the
        # calls as before t-094 (where()).
        code, out, _ = git(path, "rev-parse", "--show-toplevel", "--path-format=absolute", "--git-common-dir",
                           "--abbrev-ref=loose", "HEAD")
        lines = out.splitlines() if not code else []
        if len(lines) == 3 and os.path.isabs(lines[1]):
            top, common, short = lines
            if not top or os.path.realpath(top) != path:
                return None
            branch = None if short == "HEAD" else short or None
        else:
            found = where(path)
            if not found:
                return None
            top, common, branch = found
        # 2: the commit and the tracked changes. --no-optional-locks stays the first argument. --no-ahead-behind
        # (t-108 review N-1): no walk to count against the upstream, which the pin never reads (branch.ab says +? -?).
        argv = ["--no-optional-locks", "status", "--porcelain=v2", "--branch", "--untracked-files=no", "--no-ahead-behind"]
        code, status, err = git(path, *argv)
        if code and "no-ahead-behind" in (err or ""):  # git 2.11-2.16 has no such option (t-139, t-108 RL-1)
            code, status, _ = git(path, *argv[:-1])
        commit, changed, oid = None, 0, None
        for line in status.splitlines() if not code else []:
            if line.startswith("# branch.oid "):
                oid = line[len("# branch.oid "):].strip()
            elif line[:2] in ("1 ", "2 ", "u "):
                # The path the porcelain v1 line starts with (for a rename or copy, the original), tested as v1's
                # "XY path" was: quotes stripped, a leading blank kept (v1 quotes a path with a blank, so the old
                # filter saw '" .claude/x"' and kept the blank; v2 leaves it unquoted; MF-1).
                # v2's fields before the path (git-status(1)): 8 on an ordinary "1" line (XY sub mH mI mW hH hI),
                # 9 on a rename or copy "2" line (... X<score>), 10 on an unmerged "u" line (... m1 m2 m3 mW h1 h2
                # h3); splitting that many times leaves the path, blanks and all, as the last field (t-108 N-2).
                fields = line.split(" ", {"1": 8, "2": 9, "u": 10}[line[0]])
                tested = fields[-1].split("\t", 1)[-1] if line[0] == "2" else fields[-1]
                if not tested.strip('"').startswith(".claude/"):
                    changed += 1
        if oid is None:  # status failed: the commit as read before t-094, no tracked change counted
            changed = 0
            c, commit, _ = git(path, "rev-parse", "--verify", "-q", "HEAD")
            commit = commit if not c and commit else None
        elif oid != "(initial)":
            commit = oid or None
        return {"repo": path, "common": os.path.realpath(common) if common else None, "branch": branch or None,
                "commit": commit, "uncommitted": changed}

    one = entry(root)
    if one:
        return [one]
    src = os.path.join(root, "src")
    if not os.path.isdir(src):
        return []
    found = []
    for name in sorted(os.listdir(src)):
        path = os.path.join(src, name)
        if os.path.isdir(path) and not os.path.islink(path):
            e = entry(path)
            if e:
                found.append(e)
    return found


# ---- t-192 R2: a task with several jobs gates each job on its own check files -------------------------------------
JOB_WORD = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")  # what pa.job_slug makes


def check_files(job=None):
    """(verify, review, gate) file names of a job: VERIFY.md, REVIEW.md, GATE.json for the main job (None or 'main');
    else VERIFY-<job>.md, REVIEW-<job>.md, GATE-<job>.json. No fallback from one to the other (Q2)."""
    if job is None or job == "main":
        return "VERIFY.md", "REVIEW.md", "GATE.json"
    return "VERIFY-{}.md".format(job), "REVIEW-{}.md".format(job), "GATE-{}.json".format(job)


def gate_job(task, job):
    """The recorded worktree path of job `job` of the ledger task (pa-gate --job, pa-queue add --job), None for the
    main job (None or exactly 'main': today's gate). Raises pa.Problem, before any file is read, for a word that is not
    exactly the `job` of one non-removed `worktrees` entry of the task (H2.1-H2.4). A job recorded on the task's own
    worktree (its `worktree` field) is the main job: None."""
    if job is None or job == "main":
        return None
    tid = clean(task.get("id"))
    if not isinstance(job, str) or not JOB_WORD.fullmatch(job):
        raise pa.Problem("{!r} is not a recorded job of {}".format(clean(job), tid))
    entries = [w for w in task.get("worktrees") or [] if isinstance(w, dict) and w.get("job") == job] \
        if isinstance(task.get("worktrees"), list) else []
    usable = [w for w in entries if isinstance(w.get("path"), str) and w["path"].strip()]
    live = [w for w in usable if not w.get("removed")]
    if not usable:
        raise pa.Problem("{!r} is not a recorded job of {}".format(job, tid))
    if len(live) > 1:
        raise pa.Problem("job {} of {} is recorded {} times ({}); name one worktree per job in the ledger".format(
            job, tid, len(live), ", ".join(clean(w["path"]) for w in live)))
    if not live:
        raise pa.Problem("job {} of {} was removed at {}".format(job, tid, clean(usable[-1].get("removed"))))
    main = task.get("worktree")
    if isinstance(main, str) and main.strip() and \
            os.path.realpath(os.path.expanduser(live[0]["path"])) == os.path.realpath(os.path.expanduser(main)):
        return None  # the job of the task's own worktree is its main job: today's files (DECISIONS D-R2-main)
    return live[0]["path"]


def files_job(task, job):
    """The job whose check files a gate, a queue entry or a handoff of `job` reads: None for the main job (check_files
    gives VERIFY.md, REVIEW.md, GATE.json), else job. Raises pa.Problem as gate_job does."""
    return job if gate_job(task, job) else None


def evaluate_gate(directory, task, phase, rules=None, runner=None, records=None, cache=None, job=None):
    """The gate's verdict for one ledger task, as GATE.json holds it. Reads only: writes and prints nothing.
    rules: the space's rules list (default: read from rules.json in directory). runner: how gate_commits and the
    content check run git (default: git()). records: a list the content check appends the content records it
    computed to (cmd_gate stores them; t-052). cache: the run's ContentCache (t-094 R3: pa-queue's command,
    pa-push-main's Session); given none, this call is its own run and makes its own, shared with no other call.
    job (t-192 R2): a recorded job other than main: its worktree is pinned and its VERIFY-<job>.md and REVIEW-<job>.md
    are read in place of VERIFY.md and REVIEW.md (raises pa.Problem for a job that is not recorded, gate_job)."""
    tree = gate_job(task, job)
    job = job if tree else None
    verify_name, review_name, _gate_name = check_files(job)
    tier = str(task.get("tier") or "normal").lower()
    code = bool(task.get("worktree")) or str(task.get("type", "")).lower() in ("feature", "bug", "chore", "code")
    # Leaving `review` (the default) needs every earlier phase's artifact too.
    needed = []
    for p in PHASES[:PHASES.index(phase) + 1] if phase == "review" else [phase]:
        for name in ARTIFACTS.get(p, []):
            if name == "spec.md" and tier == "low":
                continue  # low-tier tasks skip design
            needed.append({"VERIFY.md": verify_name, "REVIEW.md": review_name}.get(name, name))
    if code and phase in ("test", "review"):
        needed.append("build.log")
    if rules is None:
        rules = (pa.read_json(os.path.join(directory, "rules.json"), {}) or {}).get("rules", [])
    for rule in rules:
        if rule.get("status") == "active" and applies(rule, task, phase):
            needed.extend(str(x) for x in rule.get("evidence", []) if isinstance(x, str))
    evidence = os.path.join(directory, "evidence", task.get("id"))
    checks, ok = [], True
    for name in dict.fromkeys(needed):
        path = os.path.normpath(os.path.join(evidence, name))
        if not path.startswith(evidence + os.sep):
            checks.append({"check": name, "ok": False, "why": "outside the evidence folder"})
        elif job and name in (verify_name, review_name) and os.path.lexists(path) and \
                not os.path.realpath(path).startswith(os.path.realpath(evidence) + os.sep):  # H2.6: a link out
            checks.append({"check": name, "ok": False, "why": "outside the evidence folder"})
        elif not os.path.isfile(path):
            checks.append({"check": name, "ok": False, "why": "missing"})
        elif not pa.read_text(path).strip():
            checks.append({"check": name, "ok": False, "why": "empty"})
        else:
            checks.append({"check": name, "ok": True})
    if phase == "review":
        # Only a worker with an address is a reviewing worker or an author; roles are compared in lower case (card d-077).
        workers = [w for w in task.get("workers") or [] if isinstance(w, dict) and isinstance(w.get("address"), str) and w["address"].strip()]
        role = lambda w: str(w.get("role") or "").lower()
        authors = {w["address"] for w in workers if role(w) in ("build", "design")}
        # A `check` worker (verifier and reviewer in one) counts as the reviewer for low tier only (t-017 R4,
        # AC4.3); at any tier, a reviewer or check worker that is also an author fails.
        counted = ("reviewer", "check") if tier == "low" else ("reviewer",)
        reviewers = {w["address"] for w in workers if role(w) in counted}
        both = [w for w in workers if role(w) in ("reviewer", "check") and w["address"] in authors]
        separate = bool(reviewers) and not both
        if both:
            why = "{} is recorded as {} and as a build or design worker".format(both[0].get("address"), both[0].get("role"))
        elif tier == "low":
            why = "the ledger lists no reviewer or check worker separate from the build workers"
        else:
            why = "the ledger lists no reviewer worker separate from the build workers (a check worker counts for low tier only)"
        checks.append({"check": "reviewer is not the author", "ok": separate, **({} if separate else {"why": why})})
    pins = gate_commits(tree if job else task.get("worktree"), runner)
    content = []
    if phase == "review" and pins:
        check, content = content_check(directory, task, pins, runner, records, ContentCache() if cache is None else cache, job=job)
        checks.append(check)
    ok = all(c["ok"] for c in checks)
    result = {"task": task.get("id"), "phase": phase, "tier": tier, "passed": ok, "at": pa.now(), "checks": checks,
              "commits": pins, "content": content}
    if job:
        result["job"] = job
    return result


def evaluate_no_code(directory, task):
    """pa-gate <task> --no-code: the verdict for a task whose fix needs no code. intent.md, FINDINGS.md and VERIFY.md
    there and not empty, VERIFY.md's last non-empty line `Verdict: pass`, a verifier or check worker that is no build
    or design worker of the task, and no worktree recorded at all (live or removed). Reads only."""
    evidence = os.path.join(directory, "evidence", task.get("id"))
    checks = []
    for name in ("intent.md", "FINDINGS.md", "VERIFY.md"):
        path = os.path.join(evidence, name)
        if not os.path.isfile(path) or os.path.islink(path):
            checks.append({"check": name, "ok": False, "why": "missing"})
        elif not pa.read_text(path).strip():
            checks.append({"check": name, "ok": False, "why": "empty"})
        else:
            checks.append({"check": name, "ok": True})
    lines = [l.strip() for l in pa.read_text(os.path.join(evidence, "VERIFY.md")).splitlines() if l.strip()] \
        if os.path.isfile(os.path.join(evidence, "VERIFY.md")) else []
    last = lines[-1] if lines else ""
    checks.append({"check": "VERIFY.md ends in Verdict: pass", "ok": last == "Verdict: pass",
                   **({} if last == "Verdict: pass" else {"why": "its last line is {!r}".format(cut(last, 80))})})
    workers = [w for w in task.get("workers") or [] if isinstance(w, dict) and isinstance(w.get("address"), str) and w["address"].strip()]
    role = lambda w: str(w.get("role") or "").lower()
    authors = {w["address"] for w in workers if role(w) in ("build", "design")}
    checkers = {w["address"] for w in workers if role(w) in CHECKER_ROLES} - authors
    checks.append({"check": "a verifier or check worker who is not an author", "ok": bool(checkers),
                   **({} if checkers else {"why": "the ledger lists no verifier or check worker separate from the build and design workers"})})
    trees = recorded_paths_of(task)
    checks.append({"check": "no worktree recorded", "ok": not trees,
                   **({"why": "the task records {}".format(cut(clean(", ".join(trees)), 200))} if trees else {})})
    return {"task": task.get("id"), "phase": "no-code", "tier": str(task.get("tier") or "normal").lower(),
            "passed": all(c["ok"] for c in checks), "at": pa.now(), "checks": checks, "commits": [], "content": []}


def _load_know():
    """pa_know.py from this file's own folder (the one already loaded, when there is one), with the guard's secret
    path patterns."""
    module = sys.modules.get("pa_know")
    if module is None:
        spec = tool_spec("pa_know")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    module.DENY_PATHS = DENY_PATHS
    return module


def evaluate_question(directory, task, qid):
    """pa-gate <task> --question <q>: the verdict for a task or question entry that closes by its recorded answer: the
    record q exists in the space, lists the task (a question entry's id is q), is answered, its current version was
    told to the person and has an evidence file inside the space's evidence/, and the task records no worktree.
    Reads only."""
    know = _load_know()
    record, why = know.record_for_gate(directory, qid)
    failed = lambda ok, reason: {} if ok else {"why": reason}
    checks = [dict({"check": "question {}".format(clean(qid)[:20]), "ok": record is not None}, **failed(record is not None, why))]
    if record is not None:
        listed = task.get("id") == qid or task.get("id") in (record.get("tasks") or [])
        checks.append(dict({"check": "the question lists the task", "ok": listed}, **failed(
            listed, "{} lists {}".format(qid, ", ".join(record.get("tasks") or []) or "no task"))))
        answered = record.get("state") == "answered"
        checks.append(dict({"check": "the question is answered", "ok": answered}, **failed(
            answered, "its state is {}".format(clean(str(record.get("state")))[:40]))))
        version = know.current(record) or {}
        told = isinstance(version.get("told"), dict)
        checks.append(dict({"check": "its answer was told to the person", "ok": told}, **failed(
            told, "the current version has no told")))
        files = [e.get("path") for e in version.get("evidence") or [] if isinstance(e, dict) and isinstance(e.get("path"), str)]
        present = any(know.evidence_present(directory, f) for f in files)
        checks.append(dict({"check": "an evidence file of the answer exists", "ok": present}, **failed(
            present, "none of {} is a file in evidence/".format(", ".join(files)[:200]) if files
            else "the current version names no evidence file")))
    trees = recorded_paths_of(task)
    checks.append(dict({"check": "no worktree recorded", "ok": not trees}, **failed(
        not trees, "the task records {}".format(cut(clean(", ".join(trees)), 200)))))
    return {"task": task.get("id"), "phase": "question", "passed": all(c["ok"] for c in checks), "checks": checks}


# ---- t-052: what a check saw, as content ------------------------------------------------------------

CONTENT_CHECK = "the checks saw this content"
CHECKED_LINE = re.compile(r"^Checked: ([0-9a-f]{40}|[0-9a-f]{64})[ \t]*$", re.M)
CONTENT_FILES_SHOWN = 10  # files named in a failing content check, per repository
CHECKER_ROLES = ("verifier", "check")
# Every content-path git call: refs/replace/* never changes what a commit holds (round 2), and a commit-graph never
# says what its parents are (round 3): parents come from the commit objects themselves.
CONTENT_GIT = ("--no-replace-objects", "-c", "core.commitGraph=false")
# Files git reads parentage from that no option turns off for both runners (gate_git drops GIT_*, so GIT_GRAFT_FILE
# cannot reach git there): the content path refuses while one exists (t-052 J1 round 3, verify MF-R2-1).
STEERING_FILES = (("info/grafts", "a grafts file"), ("shallow", "a shallow file"))
RAW_DIFF = ("diff", "--raw", "-z", "--no-renames", "--no-abbrev", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none")
# t-104 R1: every diff of one record in one call. Each stdin line `<commit> <parent>` gives `<commit>\0` and then the
# same `:meta\0path\0` pairs as RAW_DIFF of parent..commit; --always prints that header for an empty diff too, so
# every line can be framed. The parent is always named (from the commit object, R6), never found by git.
DIFF_TREE = ("diff-tree", "--stdin", "--always", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", "--no-ext-diff",
             "--no-textconv", "--ignore-submodules=none")
PARENTS_CHANGED = ("the commit objects between {} and {} are not the chain git listed; something changed what git says "
                   "a commit's parents are during a call (a grafts or shallow file); the content cannot be compared")


class ContentError(Exception):
    pass


def content_dir(directory):
    return os.path.join(directory, "content")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def checked_commits(text):
    """The ids on `Checked: <full id>` lines, in file order: exact lines only (no short ids, no Markdown)."""
    return CHECKED_LINE.findall(text or "")


def as_text(data, errors=None):
    """bytes as both runners read a whole answer today (t-104 R2): decoded as a text-mode pipe decodes (subprocess
    universal_newlines: the pipe's encoding and errors, then \\r\\n and \\r to \\n), then stripped. Each piece of a
    batch answer goes through it on its own, so its text, and any decode error, is that of the one call it replaces."""
    pipe = io.TextIOWrapper(io.BytesIO(), errors=errors)
    return data.decode(pipe.encoding, pipe.errors).replace("\r\n", "\n").replace("\r", "\n").strip()


def raw_files(run, path, a, b, label=None):
    """[{path, status, baseMode, tipMode, baseBlob, tipBlob}] of a..b, sorted by path. NUL-separated, so any path is exact.
    label: the name a failure gives a (default a)."""
    code, out, err = run(path, *(RAW_DIFF + (a, b)))
    if code:
        raise ContentError("git diff {}..{} failed ({})".format((label or a)[:7], b[:7], clean(err)[-200:]))
    return parse_raw(out)


def parse_raw(out):
    """raw_files of one `diff --raw -z` answer (text)."""
    parts, files, i = out.split("\0"), [], 0
    while i < len(parts):
        meta = parts[i].strip("\n")
        if not meta:
            i += 1
            continue
        fields = meta.lstrip(":").split()
        if not meta.startswith(":") or len(fields) != 5 or i + 1 >= len(parts):
            raise ContentError("git diff gave a line it cannot read")
        files.append({"path": parts[i + 1], "status": fields[4], "baseMode": fields[0], "tipMode": fields[1],
                      "baseBlob": fields[2], "tipBlob": fields[3]})
        i += 2
    return sorted(files, key=lambda f: f["path"])


def commit_message(run, path, sha):
    """The commit's message as stored (git cat-file: no program runs, no signature is checked)."""
    return commit_object(run, path, sha)[1]


def commit_object(run, path, sha):
    """([parent ids], message) of the commit as stored, from one cat-file commit."""
    code, out, err = run(path, "cat-file", "commit", sha)
    if code:
        raise ContentError("cannot read commit {} ({})".format(sha[:7], clean(err)[-200:]))
    head, sep, message = out.partition("\n\n")
    return [line[7:] for line in head.split("\n") if line.startswith("parent ")], message if sep else ""


def batch_objects(run, path, ids):
    """[commit object bytes] of ids, in order, from one cat-file --batch (t-104 R1), or None when the call fails or
    its answer is not exactly one `<id> commit <size>` object per id (a missing object, another type, a short read,
    trailing bytes): the caller then asks today's per-call way (R3)."""
    try:
        data = "".join(i + "\n" for i in ids).encode("ascii")
    except UnicodeEncodeError:
        return None
    # One GIT_TIMEOUT per id (t-139, t-104 review RL-1): the per-call path gives each of its calls one.
    code, out, _err = run(path, "cat-file", "--batch", input=data, timeout=GIT_TIMEOUT * max(1, len(ids)))
    if code or not isinstance(out, bytes):
        return None
    objects, at = [], 0
    for sha in ids:
        end = out.find(b"\n", at)
        head = out[at:end].split(b" ") if end >= 0 else []
        if len(head) != 3 or head[0] != sha.encode("ascii") or head[1] != b"commit" or not head[2].isdigit():
            return None
        start = end + 1
        stop = start + int(head[2])
        if out[stop:stop + 1] != b"\n":
            return None
        objects.append(out[start:stop])
        at = stop + 1
    return objects if at == len(out) else None


def batch_diffs(run, path, pairs):
    """[raw diff bytes, as RAW_DIFF prints them] of each (commit, parent) pair, in order, from one DIFF_TREE call
    (t-104 R1), or None when the call fails or its answer cannot be framed exactly (R3). The answer is read in
    tokens: a header must be the next pair's commit id, and after it come `:meta` `path` pairs while the next token
    starts with `:`; a path is always a pair's second token, so no path can move the frame."""
    try:
        data = "".join(a + " " + b + "\n" for a, b in pairs).encode("ascii")
    except UnicodeEncodeError:
        return None
    code, out, _err = run(path, *DIFF_TREE, input=data, timeout=GIT_TIMEOUT * max(1, len(pairs)))  # as batch_objects
    if code or not isinstance(out, bytes):
        return None
    tokens = out.split(b"\0")
    if tokens[-1] != b"":
        return None
    tokens.pop()
    pieces, i = [], 0
    for sha, _parent in pairs:
        if i >= len(tokens) or tokens[i] != sha.encode("ascii"):
            return None
        i += 1
        start = i
        while i < len(tokens) and tokens[i].startswith(b":"):
            if i + 1 >= len(tokens):
                return None
            i += 2
        pieces.append(b"".join(t + b"\0" for t in tokens[start:i]))
    return pieces if i == len(tokens) else None


def object_header(obj):
    """(tree id or None, [parent ids]) of a commit object's bytes: its header lines, ASCII."""
    lines = obj.split(b"\n\n", 1)[0].split(b"\n")
    tree = lines[0][5:].decode("ascii", "replace") if lines[0].startswith(b"tree ") else None
    return tree, [line[7:].decode("ascii", "replace") for line in lines if line.startswith(b"parent ")]


def is_commit(run, path, sha):
    return run(path, "cat-file", "-e", sha + "^{commit}")[0] == 0


OBJECT_HEX = {"sha1": 40, "sha256": 64}  # the length of a full object id, per object format


def repo_facts(run, path):
    """(common dir, [(absolute path, what)], id length or None): the repository's common directory, the files that
    would change what git says a commit's parents are, as git itself resolves them (`--git-path`: the common
    directory's info/grafts or GIT_GRAFT_FILE, and its shallow file), and the length of its full object ids (t-094
    J2-D1: the cache takes a value as an id only at that length), in one call (t-094 R2). Raises ContentError when
    git cannot say where the files are."""
    names = ()
    for name, _what in STEERING_FILES:
        names += ("--git-path", name)
    code, out, err = run(path, *(CONTENT_GIT + ("rev-parse", "--show-object-format", "--path-format=absolute",
                                                "--git-common-dir") + names))
    lines = out.split("\n") if not code and out else []
    hexlen = OBJECT_HEX.get(lines[0]) if lines else None
    lines = lines[1:]
    for i, (_name, what) in enumerate(STEERING_FILES):
        if len(lines) != 1 + len(STEERING_FILES) or not os.path.isabs(lines[0]) or not os.path.isabs(lines[1 + i]):
            raise ContentError("cannot tell where {} would be ({})".format(what, clean(err)[-200:] or "no answer"))
    return lines[0], [(lines[1 + i], what) for i, (_name, what) in enumerate(STEERING_FILES)], hexlen


def repo_paths(run, path):
    """(common dir, [(absolute path, what)]) of repo_facts."""
    return repo_facts(run, path)[:2]


def steering_files(run, path):
    """[(absolute path, what)] of the files that would change what git says a commit's parents are (repo_paths)."""
    return repo_paths(run, path)[1]


def steering_refusal(path, name, what):
    why = "the repository has {} ({}), which changes what git says a commit's parents are; the content cannot be " \
          "compared".format(what, clean(name))
    if what == "a shallow file":  # t-094 R9 (t-057 item 1): the fix; the grafts file has none to name
        why += " (fix: git fetch --unshallow in {})".format(clean(path))
    return why


class ContentCache:
    """One run's answers to object-addressed content calls (t-094 R3): {(common dir, argv): (code, out, err)} as the
    runner gave them. A run is one pa-gate, one pa-queue command, one pa-push-main plan, check or run (its Session),
    or one evaluate_gate call given none. It belongs to the run, is never module-global and never written to disk.
    Objects never change, so an answer stays true across a rebase or a fast-forward of the same run; nothing that
    reads a ref, HEAD, the index or the worktree is ever stored (cacheable). A hit replays the stored answer exactly,
    its stderr included (t-104 D4). close() ends the run: a closed cache is never looked up or filled again, so a
    runner built on it and kept past its run (Ctx.run) asks git each time (t-104 R11)."""

    def __init__(self):
        self.answers = {}
        self.hits = 0
        self.closed = False

    def clear(self):
        self.answers.clear()
        self.hits = 0

    def close(self):
        self.clear()
        self.closed = True


class StdinArgv(tuple):
    """A cache key's argv for a call given stdin (t-104 R4): the argv, then the input (ASCII text) as its last word,
    so the key holds both and cacheable reads the input back from it. Only content_git makes one. It equals only a
    StdinArgv with the same words (t-139, t-104 review N-1): a key with input never matches a plain argv key."""

    def __eq__(self, other):
        return type(other) is StdinArgv and tuple.__eq__(self, other)

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return hash((StdinArgv, tuple(self)))


def cacheable(args, hexlen, input=None):
    """The exit codes under which the answer of content call args (CONTENT_GIT not included) may be stored, or None
    for a call that is never stored (t-094 R3). Only these exact shapes, every value a full object id of the
    repository's own length hexlen (J2-D1: in a SHA-1 repository 64 hex is a ref name to git, and in a SHA-256 one
    40 hex is an abbreviation, which git tries as a ref first; an unknown format caches nothing):
    cat-file commit <id>; cat-file -e <id>^{commit}; RAW_DIFF <id>[^] <id>; rev-list [--reverse] [--parents]
    [--count] <id>..<id>; rev-parse --verify -q <id>^{tree}; merge-base <id> <id>; merge-base --is-ancestor <id>
    <id> (exit 0 or 1). Everything else, a ref, HEAD, a short id, status, config, a write, is never stored.
    input (t-104 R4): the bytes given on stdin. Only two shapes take it, and they require it: cat-file --batch with
    lines `<id>`, and DIFF_TREE with lines `<id> <id>`; one space between ids, `\\n` after every line, nothing else,
    at least one line. Every other shape is never stored with input."""
    if isinstance(args, StdinArgv):
        args, input = tuple(args[:-1]), args[-1].encode("ascii")
    if hexlen not in OBJECT_HEX.values():
        return None
    args = tuple(args)

    def oid(v):
        return isinstance(v, str) and len(v) == hexlen and all(c in "0123456789abcdef" for c in v)
    if input is not None:
        if not isinstance(input, bytes) or not input.endswith(b"\n"):
            return None
        try:
            lines = input.decode("ascii")[:-1].split("\n")
        except UnicodeDecodeError:
            return None
        if args == ("cat-file", "--batch"):
            return {0} if all(oid(line) for line in lines) else None
        if args == DIFF_TREE:
            return {0} if all(len(ids) == 2 and oid(ids[0]) and oid(ids[1]) for ids in (line.split(" ") for line in lines)) else None
        return None
    n = len(RAW_DIFF)
    if len(args) == 3 and args[:2] == ("cat-file", "commit") and oid(args[2]):
        return {0}
    if len(args) == 3 and args[:2] == ("cat-file", "-e") and args[2].endswith("^{commit}") and oid(args[2][:-9]):
        return {0}
    if len(args) == n + 2 and args[:n] == RAW_DIFF and (oid(args[n]) or (args[n].endswith("^") and oid(args[n][:-1]))) \
            and oid(args[n + 1]):
        return {0}
    if len(args) >= 2 and args[0] == "rev-list":
        opts, value = args[1:-1], args[-1]
        a, sep, b = value.partition("..")
        if set(opts) <= {"--reverse", "--parents", "--count"} and len(set(opts)) == len(opts) and sep and oid(a) and oid(b):
            return {0}
        return None
    if len(args) == 4 and args[:3] == ("rev-parse", "--verify", "-q") and args[3].endswith("^{tree}") and oid(args[3][:-7]):
        return {0}
    if len(args) == 3 and args[0] == "merge-base" and oid(args[1]) and oid(args[2]):
        return {0}
    if len(args) == 4 and args[:2] == ("merge-base", "--is-ancestor") and oid(args[2]) and oid(args[3]):
        return {0, 1}
    return None


def content_git(run, cache=None):
    """run for the content path (t-052 J1 rounds 2 and 3, verify MF-1 and MF-R2-1): CONTENT_GIT before every
    subcommand, and ContentError instead of any call while a grafts or shallow file exists, checked before and
    after each call (t-094 R10: a file made during the call discards its answer). gate_git drops GIT_*, so options
    and this check, not variables, are what hold in pa-push-main too. call.common(path): the common directory, from
    the same one paths call per folder (t-094 R2). cache: the run's ContentCache (t-094 R3), looked up and filled
    here, in this order: before-check, lookup (a hit returns), git, after-check, store; so the steering check runs
    on every call, hits included, and only an answer that passed both checks is stored."""
    known = {}

    def check(path, files):
        for name, what in files:
            if os.path.lexists(name):
                raise ContentError(steering_refusal(path, name, what))

    def paths(path):
        if path not in known:
            common, files, hexlen = repo_facts(run, path)
            check(path, files)  # after the paths call itself (R10)
            known[path] = (common, files, hexlen)
        return known[path]

    def call(path, *args, input=None, **kw):
        common, files, hexlen = paths(path)
        check(path, files)
        codes = cacheable(args, hexlen, input) if cache is not None and not getattr(cache, "closed", False) else None
        key = None
        if codes:
            argv = tuple(args) if input is None else StdinArgv(tuple(args) + (input.decode("ascii"),))
            key = (os.path.realpath(common), argv)
        if key is not None and key in cache.answers:
            cache.hits += 1
            return cache.answers[key]
        if input is not None:
            kw["input"] = input
        answer = run(path, *(CONTENT_GIT + args), **kw)
        check(path, files)
        if key is not None and answer[0] in codes:
            cache.answers[key] = answer
        return answer
    def keep(path, args, answer):
        """Store answer as the answer of args, as call would have stored it (t-104 D7: the per-call answers a batch
        already holds, so a later per-call record of the same run asks git nothing). Only an R3 shape, exit 0, and
        only after the steering check passes now."""
        common, files, hexlen = paths(path)
        check(path, files)
        codes = cacheable(args, hexlen) if cache is not None and not getattr(cache, "closed", False) else None
        if codes and answer[0] in codes:
            cache.answers.setdefault((os.path.realpath(common), tuple(args)), answer)
    call.common = lambda path: paths(path)[0]
    call.keep = keep
    call.takes_input = bool(getattr(run, "takes_input", False))  # t-104: a batch only where the runner takes stdin
    return call


def common_dir(run, path):
    """(code, common dir, err) of the content path's runner: content_git's one paths answer, else a call."""
    if callable(getattr(run, "common", None)):
        return 0, run.common(path), ""
    return run(path, "rev-parse", "--path-format=absolute", "--git-common-dir")


def content_main(run, path, profile):
    """The branch a repository's change sits on until the queue says otherwise (J2): main, master, trunk, then the
    profile's mainBranches; the first that exists. None if none does. origin/HEAD is not read: the spec names main
    (3.3), and a symbolic ref the repository sets must not pick the base (t-052 J1 round 2, review L2)."""
    names = ["main", "master", "trunk"] + [b for b in (profile or {}).get("mainBranches") or [] if isinstance(b, str)]
    for name in dict.fromkeys(names):
        if name and run(path, "rev-parse", "--verify", "-q", "refs/heads/" + name + "^{commit}")[0] == 0:
            return name
    return None


def content_record(run, path, tip, onto, base=None):
    """The content record of tip against its base on onto (spec 3.2), or {"error": why}. Never raises.
    base: the base the record was made on (a stored record's), checked to be an ancestor of tip; default the merge
    base of tip and onto now (t-052 J1 round 2)."""
    try:
        if not onto:
            raise ContentError("no base branch (none of main, master, trunk or the profile's main branches)")
        if base:
            if run(path, "merge-base", "--is-ancestor", base, tip)[0] != 0:
                raise ContentError("the stored base {} is not an ancestor of {}".format(clean(base)[:7], tip[:7]))
        else:
            code, base, err = run(path, "merge-base", tip, "refs/heads/" + onto)
            if code or not base:
                raise ContentError("no merge base of {} and {}".format(tip[:7], onto))
        # One rev-list (t-094 R4): each line is a commit and its parents, oldest first; more than one parent is a
        # merge, and the newest merge (the last such line) is named. Without merges the first ids are the commits.
        code, lines, err = run(path, "rev-list", "--reverse", "--parents", base + ".." + tip)
        if code:
            raise ContentError("git rev-list failed ({})".format(clean(err)[-200:]))
        rows = [line.split() for line in lines.splitlines() if line.split()]
        merges = [row[0] for row in rows if len(row) > 2]
        if merges:
            raise ContentError("the branch has a merge commit ({}); the content check takes linear branches".format(merges[-1][:7]))
        listed = [row[0] for row in rows]
        # t-104 R6: the chain is checked against the commit objects themselves (their own parent lines), which no
        # grafts or shallow file changes: c1's parent is base, each next one's the one before, the last is tip.
        changed = ContentError(PARENTS_CHANGED.format(clean(base)[:7], tip[:7]))
        if (listed[-1] if listed else base) != tip:
            raise changed
        batched = content_batched(run, path, tip, base, listed, changed) if getattr(run, "takes_input", False) else None
        if batched is not None:
            tree, files, commits = batched
        else:  # today's calls, one per answer (t-104 R3), the parents checked the same way
            code, tree, err = run(path, "rev-parse", "--verify", "-q", tip + "^{tree}")
            files = raw_files(run, path, base, tip)
            commits, parent = [], base
            for sha in listed:
                parents, message = commit_object(run, path, sha)
                if parents != [parent]:
                    raise changed
                commits.append({"sha": sha, "raw": digest(raw_files(run, path, parent, sha, label=sha)),
                                "message": hashlib.sha256(message.encode("utf-8")).hexdigest()})
                parent = sha
        _c, common, _e = common_dir(run, path)
        return {"repo": os.path.realpath(path), "common": os.path.realpath(common) if common else None, "commit": tip,
                "tree": tree or None, "onto": onto, "base": base, "files": files, "commits": commits,
                "change": digest(files), "sequence": digest([[c["raw"], c["message"]] for c in commits]),
                "at": pa.now(), "by": "pa-gate"}
    except ContentError as e:
        return {"error": str(e)}
    except Exception as e:  # a decode error, an unexpected answer: a record error, never a crash of the gate
        return {"error": "could not compute the content of {} ({}: {})".format(tip[:7], type(e).__name__, clean(e)[:200])}


def content_batched(run, path, tip, base, listed, changed):
    """(tree, files, commits) of content_record from two batch calls (t-104 R1): one cat-file --batch for the commit
    objects (tip's alone when none is listed), then one DIFF_TREE for the whole change and each commit against the
    parent its object names. None when either call fails or cannot be framed (R3: the caller asks per call). Raises
    changed when the objects are not rev-list's chain (R6). Each piece is decoded on its own, in today's order (the
    whole change, then each commit's message and diff), so an error is today's (R2)."""
    objects = batch_objects(run, path, listed or [tip])
    if objects is None:
        return None
    heads = [object_header(obj) for obj in objects]
    tree = heads[-1][0]
    if tree is None:
        return None
    parent = base
    for sha, (_tree, parents) in zip(listed, heads):
        if parents != [parent]:
            raise changed
        parent = sha
    pieces = batch_diffs(run, path, [(tip, base)] + [(sha, heads[i][1][0]) for i, sha in enumerate(listed)])
    if pieces is None:
        return None
    whole = as_text(pieces[0])
    files = parse_raw(whole)
    commits, answers = [], [(("rev-parse", "--verify", "-q", tip + "^{tree}"), tree), (RAW_DIFF + (base, tip), whole)]
    for i, (sha, obj, piece) in enumerate(zip(listed, objects, pieces[1:])):
        text = as_text(obj)
        _head, sep, message = text.partition("\n\n")
        message = message if sep else ""
        raw = as_text(piece)
        commits.append({"sha": sha, "raw": digest(parse_raw(raw)),
                        "message": hashlib.sha256(message.encode("utf-8")).hexdigest()})
        answers += [(("cat-file", "commit", sha), text), (RAW_DIFF + (heads[i][1][0], sha), raw)]
    if callable(getattr(run, "keep", None)):
        for args, out in answers:
            run.keep(path, args, (0, out, ""))
    return tree, files, commits


def content_required(directory, task):
    """True when the task's newest verifier or check worker in the ledger started at or after content/since.json:
    it was started under the worker.md that asks for a Checked: line. False for a task in flight (t-052 AC5.2)."""
    since = pa.read_json_safe(os.path.join(content_dir(directory), "since.json"))
    stamp = pa.parse_time(str(since.get("at"))) if isinstance(since, dict) and since.get("at") else None
    if stamp is None:
        return False
    starts = [pa.parse_time(str(w.get("started"))) for w in task.get("workers") or []
              if isinstance(w, dict) and str(w.get("role") or "").lower() in CHECKER_ROLES and w.get("started")]
    starts = [t for t in starts if t is not None]
    return bool(starts) and max(starts) >= stamp


def first_checked(records):
    """Of one commit's stored records with a change, oldest first: the first stored while it was VERIFY.md's checked
    commit (source verify), else the first; None for none. The base the check saw (t-052 J2 round 2, MF-J2-1)."""
    for r in records:
        if r.get("source") == "verify":
            return r
    return records[0] if records else None


def stored_records(directory, task_id):
    data = pa.read_json_safe(os.path.join(content_dir(directory), "{}.json".format(task_id)))
    records = data.get("records") if isinstance(data, dict) else None
    return [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []


SQUASH_SOURCE = "squash"  # a stored record of the commit a queue squash replaced; its `squash` names the new commit


def squash_source(run, path, now, stored):
    """The record of the commit that HEAD's one commit squashes, computed now from git, or None. now: HEAD's content
    record. A stored record (source squash) names HEAD as the squash of a commit T; T's record on now's base must have
    the same base, the same change digest and the same tree as HEAD, and HEAD must be one commit on that base. The
    stored record only names T: every fact compared is read from git now."""
    if now.get("error") or len(now.get("commits") or []) != 1 or not now.get("tree"):
        return None
    for r in stored:
        t = r.get("commit")
        if r.get("source") != SQUASH_SOURCE or r.get("squash") != now["commit"] or r.get("common") != now.get("common") \
                or not isinstance(t, str) or t == now["commit"] or r.get("base") != now["base"]:
            continue
        found = content_record(run, path, t, now["onto"], now["base"])
        if not found.get("error") and found["base"] == now["base"] and found["change"] == now["change"] \
                and found.get("tree") == now["tree"]:
            return found
    return None


def compare_records(checked, now):
    """'' when both digests are equal, else why: the files whose entry differs and what happened to the commits."""
    if checked.get("change") == now.get("change") and checked.get("sequence") == now.get("sequence"):
        return ""
    parts = []
    if checked.get("change") != now.get("change"):
        a = {f.get("path"): f for f in checked.get("files") or [] if isinstance(f, dict)}
        b = {f.get("path"): f for f in now.get("files") or [] if isinstance(f, dict)}
        paths = sorted(p for p in set(a) | set(b) if a.get(p) != b.get(p) and isinstance(p, str))
        shown = ", ".join(clean(p) for p in paths[:CONTENT_FILES_SHOWN])
        more = " and {} more".format(len(paths) - CONTENT_FILES_SHOWN) if len(paths) > CONTENT_FILES_SHOWN else ""
        parts.append("{}{} {}".format(shown, more, "differs" if len(paths) == 1 else "differ") if paths else "the change differs")
    n, m = len(checked.get("commits") or []), len(now.get("commits") or [])
    if n != m:
        parts.append("{} commit{} checked, {} now".format(n, "" if n == 1 else "s", m))
    elif checked.get("sequence") != now.get("sequence"):
        parts.append("commits changed: reworded, reordered or split differently after the check")
    return "; ".join(parts)


def content_check(directory, task, pins, runner=None, records=None, cache=None, job=None):
    """(check, GATE.json content) for the review gate: the commit on VERIFY.md's last Checked: line makes the same
    change as HEAD, per pin (t-052 R5). records: computed records are appended here (with source verify or head).
    job (t-192 R2): a recorded job's VERIFY-<job>.md and REVIEW-<job>.md instead (check_files)."""
    raw = globals()["git"] if runner is None else runner
    run = content_git(raw, cache)
    evidence = os.path.join(directory, "evidence", str(task.get("id")))
    vname, rname, _g = check_files(job)
    verify = checked_commits(pa.read_text(os.path.join(evidence, vname)))
    review = checked_commits(pa.read_text(os.path.join(evidence, rname)))
    required = content_required(directory, task)
    stored = stored_records(directory, task.get("id"))
    try:
        agent = pa.read_json_safe(os.path.join(directory, "agent.json")) or {}
        profile = pa.load_profile(agent.get("profile")) if agent.get("profile") else None
    except (pa.Problem, OSError, ValueError):
        profile = None
    keep = records if records is not None else []
    fails, notes, summary = [], [], []
    for pin in pins:
        path, head, common = pin["repo"], pin.get("commit"), pin.get("common")
        label = (os.path.basename(path) + ": ") if len(pins) > 1 else ""
        entry = {"repo": path, "common": common, "onto": None, "base": None, "change": None, "sequence": None,
                 "checked": None, "review": None, "same": None}
        summary.append(entry)
        try:
            mine = [r for r in stored if r.get("common") == common and not r.get("error")]
            known = {r.get("commit") for r in mine}

            def made(sha):
                """The stored records of sha with a change (a base below it), oldest first."""
                return [r for r in mine if r.get("commit") == sha and isinstance(r.get("base"), str) and r["base"] and r["base"] != sha]

            def made_on(sha):
                """The first stored record of sha with a change: the base it was made on, or None."""
                found = made(sha)
                return found[0] if found else None

            def checked_on(sha):
                """The record of the checked sha: the first made while VERIFY.md named it (source verify), else the
                first (MF-J2-1: a gate run before an R8 check may store the tip against main first)."""
                return first_checked(made(sha))

            def last(ids):
                found = [x for x in ids if x in known or is_commit(run, path, x)]
                return found[-1] if found else None

            x, rv = last(verify), last(review)
            onto = content_onto(directory, task.get("id"), common, pin.get("branch"), run, path, x, job) or content_main(run, path, profile)
            entry.update(onto=onto, checked=x, review=rv)
            now = content_record(run, path, head, onto) if head else {"error": "no commit in the worktree"}
            if not now.get("error") and now["base"] == head and x != head:
                # HEAD is already on onto (a hand merge, a push card's ff): its change is where it was made, not today's
                # empty one (review M1, verify MF-2). Unknown: it cannot be compared.
                saved_head = made_on(head)
                now = content_record(run, path, head, onto, saved_head["base"]) if saved_head else {"error": (
                    "HEAD {} is already on {} and no stored record says where its change began; the content cannot be "
                    "compared".format(head[:7], onto))}
            if now.get("error"):
                entry["error"] = now["error"]
            else:
                entry.update(base=now["base"], change=now["change"], sequence=now["sequence"])
                if now["base"] != head:  # a record with no change says nothing of where it began: never stored
                    keep.append(dict(now, source="head"))
            if x is None:
                if verify and len(pins) == 1:
                    fails.append("{}{}'s Checked commit {} is not a commit in this repository".format(label, vname, verify[-1][:7]))
                elif required:
                    fails.append("{}{} has no Checked: line for this repository".format(label, vname))
                else:
                    notes.append("{}content not recorded: {} has no Checked: line, and its verifier started before the content check".format(label, vname))
                continue
            if now.get("error"):
                fails.append(label + now["error"])
                continue
            if x == head:
                entry["same"] = True
                if now["base"] != head:
                    keep.append(dict(now, source="verify"))
                notes.append("{}the checked commit is HEAD".format(label))
                continue
            saved = checked_on(x)
            if not is_commit(run, path, x):
                computed = {"error": "not a commit"}
            elif saved:  # computed now against the stored base (spec-amendment 6): never the file alone, never today's onto
                computed = content_record(run, path, x, onto, saved["base"])
                if computed.get("error"):
                    fails.append("{}the checked {}: {}".format(label, x[:7], computed["error"]))
                    continue
            else:
                computed = content_record(run, path, x, onto)
                if not computed.get("error") and computed["base"] == x:
                    fails.append("{}the checked {} is already on {} and no stored record says where its change began; "
                                 "the content cannot be compared".format(label, x[:7], onto))
                    continue
            if not computed.get("error") and saved:
                # Every stored record of X is recomputed against its own base, never trusted alone (D-J1-4).
                again = {saved["base"]: computed}
                differs = None
                for r in made(x):
                    if r["base"] not in again:
                        again[r["base"]] = content_record(run, path, x, onto, r["base"])
                    c = again[r["base"]]
                    if c.get("error") or (c.get("change"), c.get("sequence")) != (r.get("change"), r.get("sequence")):
                        differs = r
                        break
                if differs is not None:
                    entry["same"] = False
                    fails.append("{}the record of the checked {} computed now differs from the record stored at {}".format(
                        label, x[:7], clean(differs.get("at"))))
                    continue
            checked = computed if not computed.get("error") else saved
            if checked is None:
                fails.append("{}the checked {}: {}".format(label, x[:7], computed["error"]))
                continue
            if checked is computed:
                keep.append(dict(computed, source="verify"))
            squashed = squash_source(run, path, now, mine) if compare_records(checked, now) else None
            if squashed:  # HEAD squashes the commits of T: T's content is compared, under T's id
                entry["squash"] = squashed["commit"]
                notes.append("{}HEAD {} squashes {} (one commit, the same base, change and tree)".format(
                    label, head[:7], squashed["commit"][:7]))
                now, head = squashed, squashed["commit"]
            why = compare_records(checked, now)
            entry["same"] = not why
            if why:
                moved, _mwhy, shared = moved_only(run, path, checked, now)
                if moved:  # the shared-file rule (t-052 J2): change lines only moved, counted only with a short review
                    names = ", ".join(clean(f["path"]) for f in shared[:CONTENT_FILES_SHOWN])
                    entry["moved"] = [f["path"] for f in shared]
                    passed = short_review_passed(run, directory, task, common, path, head, now.get("tree"))
                    if passed:
                        entry["shortReview"] = passed.get("file")
                        notes.append("{}change lines only moved in {}; short review {} passed".format(label, names, clean(passed.get("file"))))
                    else:
                        fails.append("{}change lines only moved in {}: a short review is needed (pa-queue verify names it); "
                                     "HEAD {} against the checked {}{}".format(label, names, head[:7], x[:7],
                                                                             review_hint(directory, task.get("id"))))
                    continue
                union, _uwhy, unions, ushared = union_only(run, raw, path, checked, now)
                if union:  # d-166 (t-052 J3c): a conflict kept on both sides counts only with a doc-only short review
                    names = ", ".join(clean(u["path"]) for u in unions[:CONTENT_FILES_SHOWN])
                    entry["union"] = [u["path"] for u in unions]
                    if ushared:
                        entry["moved"] = [f["path"] for f in ushared]
                    passed = short_review_passed(run, directory, task, common, path, head, now.get("tree"), about="doc-only")
                    if passed:
                        entry["shortReview"] = passed.get("file")
                        notes.append("{}a conflict kept on both sides in {}; doc-only short review {} passed".format(
                            label, names, clean(passed.get("file"))))
                    else:
                        fails.append("{}a conflict kept on both sides in {}: a short review is needed (doc-only; pa-queue "
                                     "verify names it); HEAD {} against the checked {}{}".format(
                                         label, names, head[:7], x[:7], review_hint(directory, task.get("id"))))
                    continue
                fails.append("{}{}; HEAD {} against the checked {}".format(label, why, head[:7], x[:7]))
            else:
                notes.append("{}same content as the checked {}".format(label, x[:7]))
        except ContentError as e:  # content_git refused a call (a grafts or shallow file): never a crash, never ok
            entry["error"] = str(e)
            if not verify and not required:
                notes.append("{}content not recorded: {} has no Checked: line, and its verifier started before the content check".format(label, vname))
            else:
                fails.append(label + str(e))
    check = {"check": CONTENT_CHECK, "ok": not fails}
    if fails:
        check["why"] = "; ".join(fails)
    elif notes:
        check["note"] = "; ".join(notes)
    return check, summary


def review_hint(directory, task_id):
    """t-176 R10: '; <file> is written: pa-queue verify <task> records it' (refresh, for a queue entry) when a short
    review file of the task is in its evidence (the newest), else ''. Text only: the gate never counts a file itself;
    only a reviews.jsonl line pa-queue wrote passes the content check."""
    folder = os.path.join(directory, "evidence", str(task_id))
    pattern = re.compile(r"^SHORT-REVIEW-{}(?:-(?!stacked-)[^/]+)?-\d+\.md$".format(re.escape(str(task_id))))
    try:
        found = [n for n in os.listdir(folder) if pattern.match(n) and os.path.isfile(os.path.join(folder, n))]
    except OSError:
        return ""
    if not found:
        return ""
    name = max(found, key=lambda n: (os.path.getmtime(os.path.join(folder, n)), n))
    data = pa.read_json_safe(os.path.join(directory, "queue.json"))
    repos = data.get("repos") if isinstance(data, dict) and isinstance(data.get("repos"), dict) else {}
    queued = any(isinstance(e, dict) and e.get("task") == task_id for r in repos.values() if isinstance(r, dict)
                 for e in r.get("entries") or [])
    return "; {} is written: {} records it".format(clean(name), "pa-queue refresh" if queued else "pa-queue verify " + clean(task_id))


def content_onto(directory, task_id, common, branch, run=None, path=None, commit=None, job=None):
    """The branch a pin's change sits on as the merge queue says (t-052 J2): the queue entry of this repository whose
    branch is the pin's, its onto; else, for a task planned on another task's branch (pa-queue plan, dependsOn), that
    entry's branch; else, given git (run, path) and the checked commit (VERIFY.md's), the branch of the last entry (of
    another task) whose tip the checked commit sits on and main does not hold: a task refused for a conflict or a
    changed rebase whose R8 check saw it there, joining again with add (spec-amendment R3 step 3, R8; review MF-J2-1).
    The checked commit, not HEAD: a branch taken out of the queue whose check saw it on main stays against main (C14,
    Q21). Else None (the caller falls back to content_main)."""
    data = pa.read_json_safe(os.path.join(directory, "queue.json"))
    repos = data.get("repos") if isinstance(data, dict) else None
    if not isinstance(repos, dict) or not common:
        return None
    for rec in repos.values():
        if not isinstance(rec, dict) or rec.get("common") != common:
            continue
        entries = [e for e in rec.get("entries") or [] if isinstance(e, dict)]
        for i, e in enumerate(entries):
            if branch and e.get("branch") == branch:
                # RL-J2-1 (t-052 J3a): the onto counts only when it is main (first entry) or the entry directly ahead;
                # an onto naming a branch that left the queue (before restack) is not trusted: None, so main.
                ahead = entries[i - 1].get("branch") if i else rec.get("main")
                onto = e.get("onto")
                return onto if isinstance(onto, str) and onto and onto == ahead else None
        for p in rec.get("planned") or []:
            dep = p.get("dependsOn") if isinstance(p, dict) and p.get("task") == task_id else None
            if isinstance(dep, dict):
                ahead = next((e for e in entries if e.get("task") == dep.get("task") and e.get("job") == dep.get("job")), None)
                if ahead and isinstance(ahead.get("branch"), str) and ahead["branch"]:
                    return ahead["branch"]
        if run is not None and path and commit:
            below = entry_below(run, path, rec, entries, task_id, commit, job)
            if below:
                return below
    return None


def entry_below(run, path, rec, entries, task_id, commit, job=None):
    """The branch of the last entry, in queue order, of another task (or another job of this task: Nit-J2-R2-1, t-052
    J3a) whose tip is a proper ancestor of commit and not in main; None on any doubt (main unreadable, a git error):
    the caller then compares against main, as in J1."""
    def tip(name):
        if not isinstance(name, str) or not name:
            return None
        code, out, _e = run(path, "rev-parse", "--verify", "-q", "refs/heads/" + name + "^{commit}")
        return out.strip() if code == 0 and out.strip() else None

    def below(a, b):
        return run(path, "merge-base", "--is-ancestor", a, b)[0] == 0

    try:
        main_tip = tip(rec.get("main"))
        if not main_tip:
            return None
        for e in reversed(entries):
            mine = e.get("task") == task_id and (e.get("job") or None) == (job or None)
            at = tip(e.get("branch")) if not mine else None
            if at and at != commit and below(at, commit) and not below(at, main_tip):
                return e["branch"]
    except Exception:  # a refused call (grafts, shallow) or an unexpected answer: doubt, so main (J1)
        return None
    return None


HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def diff_hunks(run, path, a, b):
    """The -U0 hunks of blob a -> blob b: [{"old": [start, count], "new": [start, count], "lines": [bytes, ...]}], the
    change lines exact (git writes the patch to a file: the runners strip their output, which would lose trailing
    whitespace on the last line). Raises ContentError for a binary diff or a git failure."""
    folder = tempfile.mkdtemp(prefix="pa-hunks-")
    out = os.path.join(folder, "diff")
    try:
        code, _o, err = run(path, "diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", "--diff-algorithm=myers",
                            "--output=" + out, a, b)
        if code:
            raise ContentError("git diff {}..{} failed ({})".format(a[:7], b[:7], clean(err)[-200:]))
        with open(out, "rb") as f:
            data = f.read()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    hunks = []
    for line in data.split(b"\n"):
        if line.startswith(b"Binary files ") or line.startswith(b"GIT binary patch"):
            raise ContentError("a binary file")
        m = HUNK.match(line)
        if m:
            hunks.append({"old": [int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)],
                          "new": [int(m.group(3)), int(m.group(4) if m.group(4) is not None else 1)], "lines": []})
        elif hunks and line[:1] in (b"-", b"+", b"\\"):
            hunks[-1]["lines"].append(line)
    return hunks


def same_lines(run, path, a, b):
    """True when the change of one file entry a and of b is the same change lines, only moved: both modified (M) with
    the same modes, different bases (the base changed the file: a shared file), and equal -U0 hunks once positions are
    dropped. Any doubt is False."""
    if a.get("status") != "M" or b.get("status") != "M":
        return False
    if (a.get("baseMode"), a.get("tipMode")) != (b.get("baseMode"), b.get("tipMode")) or a.get("baseBlob") == b.get("baseBlob"):
        return False
    one = [h["lines"] for h in diff_hunks(run, path, a["baseBlob"], a["tipBlob"])]
    two = [h["lines"] for h in diff_hunks(run, path, b["baseBlob"], b["tipBlob"])]
    return bool(one) and one == two


def moved_only(run, path, checked, now):
    """(True, "", shared) when now makes checked's change with identical change lines that only moved in files its base
    also changed (the person's shared-file rule, t-052): the same paths; every differing file a shared file whose
    hunks are equal; the same commits (count, messages, paths), each the same or moved in the same sense. shared:
    [{path, oldBase, newBase, tip}]. Else (False, why, []). Never raises; it is never clean alone (a short review)."""
    try:
        a = {f.get("path"): f for f in checked.get("files") or [] if isinstance(f, dict)}
        b = {f.get("path"): f for f in now.get("files") or [] if isinstance(f, dict)}
        if set(a) != set(b):
            return False, "the files touched differ", []
        shared = []
        for p in sorted(x for x in a if isinstance(x, str)):
            if a[p] == b[p]:
                continue
            if not same_lines(run, path, a[p], b[p]):
                return False, "{} changed".format(clean(p)), []
            shared.append({"path": p, "oldBase": a[p]["baseBlob"], "newBase": b[p]["baseBlob"], "tip": b[p]["tipBlob"]})
        if not shared:
            return False, "the commits changed", []
        ca, cb = checked.get("commits") or [], now.get("commits") or []
        if len(ca) != len(cb) or [c.get("message") for c in ca] != [c.get("message") for c in cb]:
            return False, "the commits changed", []
        for x, y in zip(ca, cb):
            if x.get("raw") == y.get("raw"):
                continue
            for sha in (x.get("sha"), y.get("sha")):
                if not isinstance(sha, str) or not is_commit(run, path, sha):
                    return False, "cannot compare the commits (one is not in the repository)", []
            fx = {f["path"]: f for f in raw_files(run, path, x["sha"] + "^", x["sha"])}
            fy = {f["path"]: f for f in raw_files(run, path, y["sha"] + "^", y["sha"])}
            if set(fx) != set(fy):
                return False, "the commits changed", []
            for p in fx:
                if fx[p] != fy[p] and not same_lines(run, path, fx[p], fy[p]):
                    return False, "the commits changed ({})".format(clean(p)), []
        return True, "", shared
    except ContentError as e:
        return False, str(e), []
    except Exception as e:  # an unexpected answer: never moved
        return False, "{}: {}".format(type(e).__name__, clean(e)[:200]), []


REGULAR_MODES = ("100644", "100755")
# git merge-file's diff: its own default (myers), then the one a rebase's ort merge uses (histogram), so a resolution
# made from either conflict shape is found.
UNION_ALGORITHMS = ((), ("--diff-algorithm=histogram",))


def marker_size(*blobs):
    """A conflict marker size no content line can match (t-086, RL-J3c-3): one more than the longest run of <, = or >
    that starts a line in any of the blobs, at least git's 7."""
    longest = 0
    for data in blobs:
        for text in data.split(b"\n"):
            for c in b"<=>":
                run = len(text) - len(text.lstrip(bytes([c])))
                longest = max(longest, run)
    return max(7, longest + 1)


def conflict_regions(data, size=7):
    """[[first, last]] lines (1-based) of each conflict of a merge-file output with markers of `size` characters
    (merge-file --marker-size: marker_size of its blobs, so no content line starts like one), as they lie in the
    --union result of the same merge (both sides' lines, no markers)."""
    regions, line, start, inside = [], 0, None, 0
    opening, separator, closing = b"<" * size, b"=" * size, b">" * size
    for text in data.split(b"\n"):
        if inside == 0 and text.startswith(opening):
            inside, start = 1, line + 1
        elif inside == 1 and text.rstrip(b"\r") == separator:
            inside = 2
        elif inside == 2 and text.startswith(closing):
            inside = 0
            if line >= start:
                regions.append([start, line])
        else:
            line += 1
    return regions


def raw_blobs(raw, common, folder, shas):
    """({key: file name}, {key: bytes}) of each (key, blob sha) written raw (git unpack-file: no filter, no attribute)
    into folder. ContentError when one cannot be read."""
    names, blobs = {}, {}
    for key, sha in shas:
        code, out, err = raw(folder, *(CONTENT_GIT + ("--git-dir=" + common, "unpack-file", sha)))
        name = (out or "").strip()
        if code or not re.match(r"^\.merge_file_[A-Za-z0-9_]+$", name):
            raise ContentError("cannot read blob {} ({})".format(str(sha)[:7], clean(err)[-200:]))
        names[key] = name
        with open(os.path.join(folder, name), "rb") as f:
            blobs[key] = f.read()
    return names, blobs


def union_pair(x, y):
    """True when file entries x (before the rebase) and y (after) may be compared by content: status M on both, the
    same regular modes, another base blob (t-052 J3c, t-086, t-116: one guard for union_of, commit_union, replay_of)."""
    return x.get("status") == "M" and y.get("status") == "M" and x.get("baseBlob") != y.get("baseBlob") and \
        (x.get("baseMode"), x.get("tipMode")) == (y.get("baseMode"), y.get("tipMode")) and \
        x.get("tipMode") in REGULAR_MODES and x.get("baseMode") in REGULAR_MODES


def union_of(raw, common, mine, old, new, tip):
    """(order, regions) when blob tip is exactly `git merge-file --union` of the checked tip `mine` and the new base
    `new` over the old base `old`, in either order ("checked first": mine's lines first; "base first"), and the plain
    merge of the same has at least one conflict; else (None, why). The four blobs are written raw (git unpack-file:
    no filter, no attribute) into a mktemp -d folder and merge-file runs on those files only: no work tree, no
    attributes, no merge driver; nothing is written to the repository (t-052 J3c, V-U2)."""
    folder = tempfile.mkdtemp(prefix="pa-union-")
    try:
        names, blobs = raw_blobs(raw, common, folder, (("mine", mine), ("old", old), ("new", new), ("tip", tip)))
        want = blobs["tip"]
        size = marker_size(*blobs.values())
        for order, (first, second) in (("checked first", ("mine", "new")), ("base first", ("new", "mine"))):
            start = blobs[first]
            for algorithm in UNION_ALGORITHMS:
                merged = {}
                for out_name, union in (("union", ("--union",)), ("markers", ())):
                    with open(os.path.join(folder, out_name), "wb") as f:
                        f.write(start)
                    code, _o, _e = raw(folder, *(("-c", "merge.conflictStyle=merge", "merge-file", "-q",
                                                  "--marker-size={}".format(size)) + algorithm + union +
                                                (out_name, names["old"], names[second])))
                    with open(os.path.join(folder, out_name), "rb") as f:
                        merged[out_name] = (code, f.read())
                (ucode, udata), (mcode, mdata) = merged["union"], merged["markers"]
                # merge-file exits with the number of conflicts (at most 127), 255 on an error
                if ucode == 0 and udata == want and 0 < mcode < 128:
                    regions = conflict_regions(mdata, size)
                    if regions:
                        return order, regions
        return None, "not both sides kept unchanged"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def commit_union(raw, common, x, y):
    """(order, regions) when file entry y (a commit's) makes x's change (the same commit before the rebase) by keeping
    both sides of a conflict unchanged: union_pair, and union_of finds y's blob (t-086, RL-J3c-1); the regions are lines
    of y's blob (t-116: listed for the short reviewer). Else None."""
    if not union_pair(x, y):
        return None
    order, regions = union_of(raw, common, x["tipBlob"], x["baseBlob"], y["baseBlob"], y["tipBlob"])
    return (order, regions) if order else None


def replay_of(raw, common, x, y):
    """True when file entry y (a commit's) is a clean replay of x (the same commit before the rebase) whose -U0 hunks
    differ (a diff realignment, t-086 finding 2): union_pair, and a plain `git merge-file` of x's blob onto y's parent
    over x's parent exits 0 with an output equal to y's blob byte for byte, with git's own diff or the rebase's
    (UNION_ALGORITHMS). The blobs are written raw into a mktemp -d folder, as union_of does (t-116)."""
    if not union_pair(x, y):
        return False
    folder = tempfile.mkdtemp(prefix="pa-replay-")
    try:
        names, blobs = raw_blobs(raw, common, folder, (("mine", x["tipBlob"]), ("old", x["baseBlob"]),
                                                       ("new", y["baseBlob"]), ("tip", y["tipBlob"])))
        for algorithm in UNION_ALGORITHMS:
            with open(os.path.join(folder, "replay"), "wb") as f:
                f.write(blobs["mine"])
            code, _o, _e = raw(folder, *(("merge-file", "-q") + algorithm + ("replay", names["old"], names["new"])))
            with open(os.path.join(folder, "replay"), "rb") as f:
                merged = f.read()
            if code == 0 and merged == blobs["tip"]:
                return True
        return False
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def union_only(run, raw, path, checked, now):
    """union_check's first four values: (ok, why, unions, shared)."""
    return union_check(run, raw, path, checked, now)[:4]


def union_check(run, raw, path, checked, now):
    """(True, "", unions, shared, commit_unions) when now makes checked's change with a rebase conflict resolved by keeping both
    sides unchanged (d-166, t-052 J3c): the same paths; each differing file either moved only (same_lines: in shared)
    or a union: status M on both sides, the same regular modes, another base, and its tip blob exactly the
    merge-file --union of the checked tip and the new base (union_of); at least one union; the same commits (count,
    messages, paths), each the same, moved, or touching union files differently only as a union of its own
    (commit_union, t-086: every commit is checked, not just the tip) or as a clean replay of its own change (replay_of,
    t-116: a diff realignment). unions: [{path, oldBase, newBase, checkedTip, tip, order, regions}]. commit_unions
    (t-116, t-086 finding 1): [{commit, path, blob, regions, order}] of each commit's union, except one that is the tip's
    own (the same blob and regions as a tip union): a one-commit union gives []. Else (False, why, [], [], []). Never
    raises; never clean alone: a short reviewer judges that every region is only docstrings or comments."""
    try:
        a = {f.get("path"): f for f in checked.get("files") or [] if isinstance(f, dict)}
        b = {f.get("path"): f for f in now.get("files") or [] if isinstance(f, dict)}
        if set(a) != set(b):
            return False, "the files touched differ", [], [], []
        code, common, err = common_dir(run, path)
        if code or not common:
            return False, "cannot find the repository's objects ({})".format(clean(err)[-200:]), [], [], []
        unions, shared = [], []
        for p in sorted(x for x in a if isinstance(x, str)):
            x, y = a[p], b[p]
            if x == y:
                continue
            if same_lines(run, path, x, y):
                shared.append({"path": p, "oldBase": x["baseBlob"], "newBase": y["baseBlob"], "tip": y["tipBlob"]})
                continue
            if not union_pair(x, y):
                return False, "{} changed".format(clean(p)), [], [], []
            order, regions = union_of(raw, common, x["tipBlob"], x["baseBlob"], y["baseBlob"], y["tipBlob"])
            if not order:
                return False, "{} changed ({})".format(clean(p), regions), [], [], []
            unions.append({"path": p, "oldBase": x["baseBlob"], "newBase": y["baseBlob"], "checkedTip": x["tipBlob"],
                           "tip": y["tipBlob"], "order": order, "regions": regions})
        if not unions:
            return False, "no file is a conflict kept on both sides", [], [], []
        union_paths = {u["path"] for u in unions}
        tip_own = {(u["path"], u["tip"], json.dumps(u["regions"])) for u in unions}
        commit_unions = []
        ca, cb = checked.get("commits") or [], now.get("commits") or []
        if len(ca) != len(cb) or [c.get("message") for c in ca] != [c.get("message") for c in cb]:
            return False, "the commits changed", [], [], []
        for x, y in zip(ca, cb):
            if x.get("raw") == y.get("raw"):
                continue
            for sha in (x.get("sha"), y.get("sha")):
                if not isinstance(sha, str) or not is_commit(run, path, sha):
                    return False, "cannot compare the commits (one is not in the repository)", [], [], []
            fx = {f["path"]: f for f in raw_files(run, path, x["sha"] + "^", x["sha"])}
            fy = {f["path"]: f for f in raw_files(run, path, y["sha"] + "^", y["sha"])}
            if set(fx) != set(fy):
                return False, "the commits changed", [], [], []
            for p in sorted(fx):
                if fx[p] == fy[p] or same_lines(run, path, fx[p], fy[p]):
                    continue
                # t-086 (RL-J3c-1): a union file is checked in every commit that changes it otherwise, the same way
                # as at the tip: that commit's blob must be the union of its old change on its new parent, or (t-116,
                # t-086 finding 2) exactly the clean three-way replay of its old change there
                if p not in union_paths:
                    return False, "the commits changed ({})".format(clean(p)), [], [], []
                found = commit_union(raw, common, fx[p], fy[p])
                if found:
                    order, regions = found
                    if (p, fy[p]["tipBlob"], json.dumps(regions)) not in tip_own:
                        commit_unions.append({"commit": y["sha"], "path": p, "blob": fy[p]["tipBlob"],
                                              "regions": regions, "order": order})
                elif not replay_of(raw, common, fx[p], fy[p]):
                    return False, "the commits changed ({})".format(clean(p)), [], [], []
        return True, "", unions, shared, commit_unions
    except ContentError as e:
        return False, str(e), [], [], []
    except Exception as e:  # an unexpected answer: never a union
        return False, "{}: {}".format(type(e).__name__, clean(e)[:200]), [], [], []


def iso_at(ts):
    return datetime.datetime.fromtimestamp(round(ts), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_lines(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    out.append(value)
    except OSError:
        pass
    return out


def suite_runs(directory):
    """Every full suite run of content/suites.jsonl, in file order, in one shape (t-052 J2): {kind, task, worker, repo,
    commit, tree, uncommitted, untracked, moved, reusable, exit, started, ended, seconds, parts}. J1's lines have `at`
    (written at the end) and `seconds`; t-056's (pa_suite.full_suite) add `start`, `end`, `parts` ({name, ok, seconds}),
    `untracked`, and `moved: true` when the worktree changed during the run. reusable is False for a moved run or one
    with untracked files (t-056 never reuses those: pa_suite.clean): such a run is no pass or failure for its tree.
    A J1 line has no untracked count (None) and is not reusable either, as pa_suite.clean decides (t-052 J3a A6,
    D-J2-15 dropped): its tree needs a run of its own. This is the one reader of both shapes."""
    runs = []
    for l in read_lines(os.path.join(content_dir(directory), "suites.jsonl")):
        seconds = l.get("seconds") if isinstance(l.get("seconds"), (int, float)) else None
        ended = l.get("end") if isinstance(l.get("end"), str) else l.get("at")
        started = l.get("start") if isinstance(l.get("start"), str) else None
        end_ts = pa.parse_time(ended) if isinstance(ended, str) else None
        if started is None and end_ts is not None and seconds is not None:
            started = iso_at(end_ts - seconds)
        untracked = l.get("untracked") if isinstance(l.get("untracked"), int) else None
        moved = bool(l.get("moved"))
        runs.append({"kind": l.get("kind") or "suite", "task": l.get("task"), "worker": l.get("worker"), "repo": l.get("repo"),
                     "commit": l.get("commit"), "tree": l.get("tree"), "uncommitted": l.get("uncommitted"),
                     "untracked": untracked, "moved": moved,
                     "reusable": not moved and untracked == 0, "exit": l.get("exit"),
                     "started": started, "ended": ended, "seconds": seconds,
                     "parts": l.get("parts") if isinstance(l.get("parts"), list) else None,
                     # t-089: where it ran (no machine: this Mac), and why a run that could go remote did not
                     "machine": l.get("machine") if isinstance(l.get("machine"), str) else None,
                     "os": l.get("os") if isinstance(l.get("os"), str) else None,
                     "places": l.get("places") if isinstance(l.get("places"), list) else None,
                     "note": l.get("note") if isinstance(l.get("note"), str) else None,
                     # t-203 R10: pa-full-suite --module's run (one module, never the full suite)
                     "module": l.get("module") if l.get("module") else None})
    return runs


def review_runs(directory):
    """Every short review run of content/reviews.jsonl (written by pa-queue: refresh, add, and verify for a branch not
    in the queue, t-176), in file order."""
    return [l for l in read_lines(os.path.join(content_dir(directory), "reviews.jsonl")) if l.get("kind") == "short-review"]


def committer_time(run, path, sha):
    code, out, _err = run(path, "cat-file", "commit", sha)
    if code:
        return None
    for line in out.split("\n\n", 1)[0].splitlines():
        if line.startswith("committer "):
            parts = line.rsplit(" ", 2)
            if len(parts) == 3 and parts[1].isdigit():
                return int(parts[1])
    return None


def short_review_passed(run, directory, task, common, path, head, tree, about=None):
    """The passing short review record for HEAD, or None: one of reviews.jsonl for this task, repository, commit and
    tree, by a ledger reviewer of the task who is not an author, started at or after HEAD was committed. about: the
    question it must have answered ("doc-only" for a conflict kept on both sides, t-052 J3c); None: any."""
    workers = [w for w in task.get("workers") or [] if isinstance(w, dict) and isinstance(w.get("address"), str)]
    authors = {w["address"] for w in workers if str(w.get("role") or "").lower() in ("build", "design")}
    reviewers = {w["address"] for w in workers if str(w.get("role") or "").lower() == "reviewer"} - authors
    committed = committer_time(run, path, head)
    for r in reversed(review_runs(directory)):
        if (r.get("task"), r.get("common"), r.get("tip")) != (task.get("id"), common, head) or not tree or r.get("tree") != tree:
            continue
        if r.get("verdict") != "pass" or r.get("worker") not in reviewers or (about and r.get("about") != about):
            continue
        started = pa.parse_time(str(r.get("started"))) if r.get("started") else None
        if committed is None or started is None or started < committed:
            continue
        return r
    return None


@contextlib.contextmanager
def content_lock(directory):
    import fcntl
    os.makedirs(content_dir(directory), exist_ok=True)
    with open(os.path.join(content_dir(directory), ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def store_records(directory, task_id, records):
    """Append the gate's content records to content/<task-id>.json, one per (common, commit, base, source, squash):
    each squash of a commit has its own record, naming the commit it made."""
    if not records:
        return
    path = os.path.join(content_dir(directory), "{}.json".format(task_id))
    with content_lock(directory):
        data = pa.read_json_safe(path)
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            data = {"version": 1, "records": []}
        key_of = lambda r: (r.get("common"), r.get("commit"), r.get("base"), r.get("source"), r.get("squash"))
        seen = {key_of(r) for r in data["records"] if isinstance(r, dict)}
        for r in records:
            key = key_of(r)
            if key not in seen:
                seen.add(key)
                data["records"].append(r)
        pa.write_json(path, data)


def stamp_content(directory):
    """content/since.json: when this space's gate first ran with the content check (t-052 AC5.2). Written once."""
    path = os.path.join(content_dir(directory), "since.json")
    with content_lock(directory):
        if not os.path.exists(path):
            pa.write_json(path, {"version": 1, "at": pa.now()})


def write_gate(directory, task, phase, job=None, runner=None, cache=None):
    """pa-gate's run for one task: the content records it computed stored, its verdict written to the task's
    GATE.json (GATE-<job>.json for a job) when the evidence folder exists; the verdict returned."""
    stamp_content(directory)
    records = []
    result = evaluate_gate(directory, task, phase, runner=runner, records=records, cache=cache, job=job)
    evidence = os.path.join(directory, "evidence", task["id"])
    store_records(directory, task["id"], records)
    if os.path.isdir(evidence):
        pa.write_json(os.path.join(evidence, check_files(job)[2]), result)
    return result


def cmd_gate(args):
    record = find_task(os.getcwd())
    space = pa.local_id(args.space or (record or {}).get("space") or space_from_terminal() or "")
    if not space:
        base = os.path.join(pa.ROOT, "spaces")
        owners = [n for n in (os.listdir(base) if os.path.isdir(base) else [])
                  if any(t.get("id") == args.task for t in pa.all_tasks(os.path.join(base, n)))]
        if len(owners) != 1:
            raise pa.Problem("pass --space <id> ({} spaces have a task {})".format(len(owners), args.task))
        space = owners[0]
    directory, _agent, _profile = load_context(space)
    ledger = pa.read_json(os.path.join(directory, "ledger.json"), {}) or {}
    task = next((t for t in pa.all_tasks(directory, ledger.get("tasks", [])) if t.get("id") == args.task), None)
    if not task:
        raise pa.Problem("no task {} in {} or {}".format(args.task, os.path.join(directory, "ledger.json"), pa.LEDGER_ARCHIVE))
    if getattr(args, "question", None) is not None:
        if args.phase or getattr(args, "job", None) or getattr(args, "no_code", False):
            raise pa.Problem("--question takes no --phase, --job or --no-code")
        result = evaluate_question(directory, task, args.question)
        for c in result["checks"]:
            print("{}  {}{}".format("ok  " if c["ok"] else "FAIL", c["check"], "  ({})".format(c["why"]) if not c["ok"] else ""))
        print("pa-gate {} (question): {}".format(args.task, "PASSED" if result["passed"] else "FAILED. The task does not move."))
        sys.exit(0 if result["passed"] else 1)
    if getattr(args, "no_code", False):
        if args.phase or getattr(args, "job", None):
            raise pa.Problem("--no-code takes no --phase or --job")
        result = evaluate_no_code(directory, task)
        if os.path.isdir(os.path.join(directory, "evidence", task["id"])):
            pa.write_json(os.path.join(directory, "evidence", task["id"], "GATE.json"), result)
        for c in result["checks"]:
            print("{}  {}{}".format("ok  " if c["ok"] else "FAIL", c["check"], "  ({})".format(c["why"]) if not c["ok"] else ""))
        print("pa-gate {} (no-code): {}".format(args.task, "PASSED" if result["passed"] else "FAILED. The task does not move."))
        sys.exit(0 if result["passed"] else 1)
    phase = (args.phase or "review").lower()
    if phase not in PHASES:
        raise pa.Problem("unknown phase {!r}; one of {}".format(phase, ", ".join(PHASES)))
    job = getattr(args, "job", None)
    job = job if gate_job(task, job) else None  # t-192 R2: refused here, before any file is read, unless recorded
    result = write_gate(directory, task, phase, job=job)
    checks, ok = result["checks"], result["passed"]
    for c in checks:
        print("{}  {}{}".format("ok  " if c["ok"] else "FAIL", c["check"],
                                "  ({})".format(c["why"]) if not c["ok"] else "  ({})".format(c["note"]) if c.get("note") else ""))
    print("pa-gate {}{} ({} phase, {} tier): {}".format(args.task, " job " + job if job else "", phase, result["tier"],
                                                       "PASSED" if ok else "FAILED. The task does not move."))
    sys.exit(0 if ok else 1)


# ---- pa-worktree ------------------------------------------------------------------------------

GIT_TIMEOUT = 20  # seconds, for each git call made while checking or describing a worktree


def git(path, *args, timeout=None, input=None):
    """(exit code, stdout, stderr), stripped. A call that runs past the timeout gives code 124.
    input (bytes, t-104): given on stdin; stdout is then the answer's bytes as git wrote them (not decoded, not
    stripped: a batch answer is framed by byte sizes), stderr text as without it."""
    limit = timeout or GIT_TIMEOUT
    if input is not None:
        try:
            r = subprocess.run(["git", "-C", path] + list(args), input=input, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=limit)
        except subprocess.TimeoutExpired:
            return 124, b"", "git {} timed out after {} s".format(args[0] if args else "", limit)
        except OSError as e:
            return 127, b"", str(e)
        return r.returncode, r.stdout, as_text(r.stderr, "replace")
    try:
        r = subprocess.run(["git", "-C", path] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=limit)
    except subprocess.TimeoutExpired:
        return 124, "", "git {} timed out after {} s".format(args[0] if args else "", limit)
    except OSError as e:
        return 127, "", str(e)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


git.takes_input = True


def worktree_facts(path, profile=None):
    """What deleting this folder would cost. None if it is not a worktree we know how to remove:
    a linked git worktree, or the profile's own kind (a marker file plus status and remove scripts).
    {"unreadable": <why>} when it is one but its state cannot be read (git status or the profile's
    status script failed): never to be taken for gone or clean."""
    if not os.path.isdir(path):
        return None
    custom = (profile or {}).get("worktree") or {}
    if custom.get("marker") and custom.get("status") and custom.get("remove") and os.path.exists(os.path.join(path, custom["marker"])):
        script = lambda name: custom[name] if os.path.isabs(custom[name]) else os.path.join(profile["_folder"], custom[name])
        r = subprocess.run([script("status"), path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        try:
            facts = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            facts = None
        if not facts:
            return {"unreadable": "the profile's worktree status script failed"}
        # "repos" (optional): the git repositories inside it, so its card can describe each one.
        repos = [os.path.realpath(r) for r in facts.get("repos") or [] if isinstance(r, str) and os.path.isabs(r)
                 and os.path.isdir(r) and inside(r, path)]
        try:
            uncommitted, unpushed = int(facts.get("uncommitted", 0)), int(facts.get("unpushed", 0))
        except (TypeError, ValueError):
            return {"unreadable": "the profile's worktree status script gave counts it cannot read"}
        return {"main": False, "branch": facts.get("branch", ""), "uncommitted": uncommitted,
                "unpushed": unpushed, "removesBranches": bool(facts.get("removesBranches")),
                "kind": facts.get("kind", "worktree"), "remove": script("remove"), "repos": repos}
    code, top, _ = git(path, "rev-parse", "--path-format=absolute", "--show-toplevel")
    code2, common, _ = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if code or code2 or os.path.realpath(top) != os.path.realpath(path):
        return None
    if os.path.realpath(common) == os.path.realpath(os.path.join(top, ".git")):
        return {"main": True}
    files = status_files(path)
    _c, branch, _ = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    _c, ahead, _ = git(path, "rev-list", "--count", "HEAD", "--not", "--remotes")
    code3, head, _ = git(path, "rev-parse", "--verify", "-q", "HEAD")
    code4, ref, _ = git(path, "symbolic-ref", "-q", "HEAD")  # the full name: --abbrev-ref says heads/x when a tag x exists
    if files is None:
        return {"unreadable": "git status failed"}
    return {"main": False, "repo": os.path.dirname(os.path.realpath(common)), "branch": branch,
            "uncommitted": len(files), "unpushed": int(ahead) if ahead.isdigit() else 0,
            "head": head if not code3 and head else None, "ref": ref if not code4 and ref else None}


def inside(path, folder):
    path, folder = os.path.realpath(path or "/nonexistent"), os.path.realpath(folder)
    return path == folder or path.startswith(folder + os.sep)


def worker_tree(task, entry=None):
    """The realpath of the worktree a task's worker works in, always one its own task records (pa.task_worktrees):
    the one its ledger entry's `worktree` (the folder it was started in) equals or lies inside, the deepest if
    several do. A field that names no worktree of the task (another task's, stale, mistyped, relative) counts as
    absent: the task's main worktree, else None."""
    trees = pa.task_worktrees(task)
    given = (entry or {}).get("worktree") if isinstance(entry, dict) else None
    if isinstance(given, str) and given.strip():
        given = os.path.realpath(os.path.expanduser(given))
        holding = [t["path"] for t in trees if inside(given, t["path"])]
        if holding:
            return max(holding, key=len)
    main = next((t for t in trees if t["main"]), None)
    return main["path"] if main else None


def worktree_state(directory, agent, profile=None):
    """Per worktree in the ledger (every one a task records, pa.task_worktrees): its tasks (with their states,
    titles and the job it is for each), its workers' fates, and anyone else working inside it. A task's worker
    belongs to the row of its own worktree (worker_tree). A worker's fate: live, closed (its ledger entry is
    finished), killed, removed or exited."""
    ledger = pa.read_json(os.path.join(directory, "ledger.json"), {}) or {}
    live = pa.live_terminals() or {}
    rows = {}
    for task in ledger.get("tasks", []):
        if not task.get("id"):
            continue
        for tree in pa.task_worktrees(task):
            path = tree["path"]
            row = rows.setdefault(path, {"path": path, "given": tree["given"], "tasks": [], "states": {}, "titles": {}, "jobs": {}, "mains": {},
                                         "jobRecorded": {}, "keep": False, "workers": []})
            row["tasks"].append(task["id"])
            row["states"][task["id"]] = task.get("state")
            row["titles"][task["id"]] = task.get("title") or ""
            row["jobs"][task["id"]], row["mains"][task["id"]] = tree["job"], tree["main"]
            row["jobRecorded"][task["id"]] = tree["jobRecorded"]
            row["keep"] = row["keep"] or tree["keep"]
            for w in task.get("workers") or []:
                if worker_tree(task, w) != path:
                    continue
                info = pa.hc_get(w.get("address"))
                fate = "live" if info.get("state") == "live" else ("closed" if w.get("finished") else
                                                                  "killed" if info.get("reason") == "killed" else
                                                                  "removed" if not info else "exited")
                row["workers"].append({"address": w.get("address"), "name": w.get("name") or info.get("name"), "fate": fate})
    # A task counts on a row when the path it records is the worktree, inside it (a workspace package src/<Pkg>) or the
    # container that holds it (REVIEW M2, round 3): `counted` (distinct, exact ones first) is what rule (a), rule (b) and
    # a card's task set use; `related` names the paths those other tasks record, which a removal marks once they are gone.
    for row in rows.values():
        row["counted"], row["related"] = list(dict.fromkeys(row["tasks"])), {}
    for row in rows.values():
        for other in rows.values():
            if other is row or not (inside(other["path"], row["path"]) or inside(row["path"], other["path"])):
                continue
            for t in other["tasks"]:
                if t in row["tasks"]:
                    continue
                row["related"].setdefault(t, []).append(other["path"])
                if t not in row["counted"]:
                    row["counted"].append(t)
                    row["states"][t], row["titles"][t] = other["states"][t], other["titles"][t]
    for row in rows.values():
        mine = {w["address"] for w in row["workers"]}
        row["others"] = sorted(a for a, info in live.items() if a not in mine and a != agent.get("terminal") and (
            inside(info.get("cwd"), row["path"]) or inside((info.get("foreground") or {}).get("cwd"), row["path"])))
        row["facts"] = worktree_facts(row["path"], profile)
    return rows


# ---- what a worktree holds, for its Delete/Keep card (and WORKTREE.md) ----------------------------
# Read-only git calls, each with GIT_TIMEOUT. Any failure goes into "error"; the card opens anyway.

CARD_REPOS = 6  # repositories shown on the card
CARD_COMMITS = 8  # commits shown per repository
CARD_FILES = 10  # changed files shown per repository
CARD_UNCOMMITTED = 10  # uncommitted files shown per repository
SUBJECT = 72  # characters of a commit subject
PATH = 80  # characters of a file path (cut from the left)
CONTEXT_MAX = pa.TOOL_CONTEXT_MAX
MD_COMMITS, MD_FILES = 200, 500  # what WORKTREE.md lists per repository
DESCRIBE_REPOS = 20  # repositories described at all (each costs about 8 git calls)
NO_REPOS = "this kind of worktree lists no repositories; counts only"
DESCRIBE_DEADLINE = 60  # seconds for describing a whole worktree; repositories past it are named, not described
CONTROL = re.compile("[\x00-\x1f\x7f\x85\u2028\u2029]")


# A round: a '#' or '##' heading naming 'Round <n>'. A '###' one is a subsection (every one in this space's evidence
# is, e.g. '### Round 1 findings' under '## J1 round 2'), so it neither starts nor cuts a round.
ROUND_HEADING = re.compile(r"^ {0,3}(#{1,2}) .*\bRound (\d+)\b")
# The one round heading and finding line a check writes (worker.md, pa-handoff); a job sharing main's files names
# itself (a JOB_WORD) after the kind. A file with a FINDING line outside fenced code is in the form: its ROUND_FORM
# and OLD_FORM headings start rounds (else the ROUND_HEADING ones) and only its FINDING lines are findings.
ROUND_FORM = re.compile(r"^## Round \d+ (?:review|verify|check)(?: [a-z0-9][a-z0-9-]{0,39})?\s*$")
# The heading the earlier pa-handoff named: '## [<job> ]Round <n>[ review| recheck] (diff a..b)' or '(full, a..b)'.
OLD_FORM = re.compile(r"^## (?:[a-z0-9][a-z0-9-]{0,39} )?Round \d+(?: review| recheck)? \((?:diff|full,) [^()\s]+\)\s*$")
FINDING = re.compile(r"^- F\d+ \[(Must fix|Recorded limit|Nit)\] \S")


def fenced_rows(lines):
    """The indexes of the lines that open, close or sit inside a fenced code block (``` or ~~~, an unclosed one runs to
    the end), so a '#' line there is not read as a heading. A ``` line whose info string holds a backtick opens none."""
    rows, fence = set(), None
    for i, line in enumerate(lines):
        m = re.match(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})", line)
        if fence is None and m:
            fence = m.group(1)
        elif fence is not None:
            if re.match(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$", line):
                fence = None
        else:
            continue
        rows.add(i)
    return rows


def findings(lines):
    """The FINDING matches among lines, outside fenced code blocks."""
    code = fenced_rows(lines)
    return [m for i, m in enumerate(map(FINDING.match, lines)) if m and i not in code]


def last_round(text):
    """(heading, text after it) for the last ROUND_HEADING outside fenced code blocks (of a file in the form, its last
    ROUND_FORM or OLD_FORM one, when it has one); else (None, the whole text).
    After a '#' one, a '##' one starts a round only with a higher number (a '# t-x Round 1' title, then '## Round 2'),
    so a '## Round 1 findings' inside a '# Round 2' does not cut it."""
    lines = text.split("\n")
    code = fenced_rows(lines)
    if findings(lines):
        marks = [i for i, line in enumerate(lines) if i not in code and (ROUND_FORM.match(line) or OLD_FORM.match(line))]
        if marks:
            return lines[marks[-1]], "\n".join(lines[marks[-1] + 1:])
    marks, top, last = [], False, 0
    for i, line in enumerate(lines):
        m = None if i in code else ROUND_HEADING.match(line)
        if m and (len(m.group(1)) == 1 or not top or int(m.group(2)) > last):
            marks.append(i)
            top, last = top or len(m.group(1)) == 1, int(m.group(2))
    if not marks:
        return None, text
    return lines[marks[-1]], "\n".join(lines[marks[-1] + 1:])


def clean(text):
    """Repository and ledger text as one visible line: control characters (a newline in a file name, a
    terminal escape) become escapes, so they cannot add lines or styling to a card or WORKTREE.md."""
    named = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return CONTROL.sub(lambda m: named.get(m.group(), "\\x{:02x}".format(ord(m.group())) if ord(m.group()) < 256
                                           else "\\u{:04x}".format(ord(m.group()))), str(text if text is not None else ""))


def md(text, limit=300):
    """clean() for WORKTREE.md, also safe inside a code span or a table cell."""
    return cut(clean(text), limit).replace("`", "'").replace("|", "\\|")


def cut(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cut_path(path, limit=PATH):
    path = str(path or "")
    return path if len(path) <= limit else "…" + path[-(limit - 1):]


def describe_repo(path, profile=None, name=None, deadline=None, branches_go=False):
    """One git repository: its branch, the main branch it came from, the commits on the branch (merged
    into the main branch? pushed?), the files they change, and what is uncommitted (spec 4.3). branches_go: deleting
    the worktree deletes the branch too."""
    repo = {"name": name or os.path.basename(path.rstrip(os.sep)), "path": path, "branch": None, "base": None, "fork": None,
            "commits": [], "commitsTotal": 0, "merged": 0, "pushed": 0, "files": [], "filesTotal": 0, "added": 0, "removed": 0,
            "uncommitted": [], "uncommittedTotal": 0, "error": None, "head": None, "fetched": None}

    def g(*args):  # every call within GIT_TIMEOUT, and within the whole description's deadline
        left = GIT_TIMEOUT if deadline is None else min(GIT_TIMEOUT, max(0.2, deadline - time.time()))
        return git(path, *args, timeout=left)

    def fail(err):
        repo["error"] = repo["error"] or (clean(str(err or "git failed").strip())[:200] or "git failed")

    code, branch, err = g("rev-parse", "--abbrev-ref", "HEAD")
    if code:
        fail(err)
        return repo
    repo["branch"] = clean(branch)
    repo["head"] = g("rev-parse", "HEAD")[1] or None
    code, own, _ = g("symbolic-ref", "-q", "HEAD")  # the full ref: --abbrev-ref says heads/main beside a tag main
    if repo["branch"] == "HEAD":
        own = "HEAD"
    elif code or not own.startswith("refs/heads/"):
        own = None
        fail("cannot read the full name of the branch " + repo["branch"])
    # Merged and pushed come from local refs: say when they were last fetched.
    code, common, _ = g("rev-parse", "--path-format=absolute", "--git-common-dir")
    fetch_head = os.path.join(common, "FETCH_HEAD") if not code and common else None
    if fetch_head and os.path.isfile(fetch_head):
        repo["fetched"] = iso(os.path.getmtime(fetch_head))
    # The main branch: origin/HEAD's target, then main, master, trunk, then the profile's main branches.
    names = []
    code, target, _ = g("symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if not code and target:
        names.append(target)
    names += ["main", "master", "trunk"]
    for b in (profile or {}).get("mainBranches") or []:
        names += [b, "origin/" + b]
    bases = [n for n in dict.fromkeys(names) if n != branch and "refs/heads/" + n != own
             and g("rev-parse", "--verify", "--quiet", n + "^{commit}")[0] == 0]
    repo["base"] = bases[0] if bases else None
    # Where the branch began: its creation in the reflog (still right after a fast-forward merge), else the merge-base.
    fork = None
    if branch != "HEAD":
        code, out, _ = g("reflog", "show", "--format=%H", "refs/heads/" + branch)
        oldest = out.splitlines()[-1].strip() if not code and out else None
        if oldest and g("merge-base", "--is-ancestor", oldest, "HEAD")[0] == 0:
            fork = oldest
    if not fork and bases:
        code, out, err = g("merge-base", "HEAD", bases[0])
        fork = out if not code and out else None
        if code:
            fail(err)
    if fork:
        repo["fork"] = g("rev-parse", "--short", fork)[1] or fork[:7]
        code, count, _ = g("rev-list", "--count", fork + "..HEAD")
        code, out, err = g("log", "-n", str(MD_COMMITS + 1), "--format=%H%x1f%h%x1f%s", fork + "..HEAD")
        if code:
            fail(err)
        rows = [line.split("\x1f", 2) for line in out.splitlines() if line.count("\x1f") >= 2] if not code else []
        repo["commitsTotal"] = max(int(count) if count.isdigit() else 0, len(rows))
        unmerged = []  # per main-branch candidate: the branch commits it does not contain
        for b in bases:
            code, out, _ = g("rev-list", "HEAD", "--not", fork, b)
            if not code:
                unmerged.append(set(out.split()))
        picked = set()  # commits whose patch is already in the main branch (rebased or picked)
        if repo["base"] and repo["commitsTotal"] <= MD_COMMITS:
            code, out, _ = g("cherry", repo["base"], "HEAD", fork)
            picked = {line[2:].strip() for line in out.splitlines() if line.startswith("- ")} if not code else set()
        code, out, err = g("rev-list", "HEAD", "--not", "--remotes")
        if code:
            fail(err)
        unpushed = set(out.split())
        for full, short, subject in rows:
            merged = (any(full not in u for u in unmerged) or full in picked) if unmerged else None
            repo["commits"].append({"sha": short, "subject": clean(subject), "merged": merged, "pushed": not code and full not in unpushed})
        repo["merged"] = sum(1 for c in repo["commits"] if c["merged"])
        repo["pushed"] = sum(1 for c in repo["commits"] if c["pushed"])
        code, out, err = g("diff", "--numstat", "-z", "-M", fork, "HEAD")
        if code:
            fail(err)
        parts, i = (out.split("\x00") if not code else []), 0
        while i < len(parts):
            bits = parts[i].split("\t", 2)
            i += 1
            if len(bits) < 3:
                continue
            added, removed, name_ = bits
            if not name_:  # a rename: the old and the new path follow
                name_ = parts[i + 1] if i + 1 < len(parts) else ""
                i += 2
            added = int(added) if added.isdigit() else None
            removed = int(removed) if removed.isdigit() else None
            repo["filesTotal"] += 1
            repo["added"] += added or 0
            repo["removed"] += removed or 0
            if len(repo["files"]) < MD_FILES:
                repo["files"].append({"path": clean(name_), "added": added, "removed": removed})
    elif not repo["error"]:
        fail("no main branch found")
    detached = branch == "HEAD"
    # Only a detached HEAD, or a branch deleted with the folder, can lose commits: only they are compared with main.
    if repo["head"] and (detached or branches_go):
        lossy = (detached or not fork or len(repo["commits"]) < repo["commitsTotal"]
                 or any(c["merged"] is not True and not c["pushed"] for c in repo["commits"]))
        if detached or repo["commitsTotal"] or lossy:
            repo["steering"] = steering_why(path, lambda _p, *a: g(*a))
        if detached:  # a detached HEAD keeps no branch: its commits on no ref go with the folder
            code, n, _ = g(*(CONTENT_GIT + ("rev-list", "--count", "HEAD", "--not", "--branches", "--tags", "--remotes")))
            repo["orphans"] = int(n) if not code and n.isdigit() else None
        if lossy:
            known, said = (None, repo["steering"]) if repo["steering"] else main_content(
                path, "HEAD", profile, lambda *a: g(*(CONTENT_GIT + a)), own)
            repo["onMain"] = {"ref": said} if known else {"no": True} if known is False else {"unknown": clean(said)}
    files = status_files(path)
    if files is None:
        repo["statusFailed"] = True
        fail("git status failed")
    else:
        repo["uncommittedTotal"] = len(files)
        repo["uncommitted"] = [{"path": clean(f), "status": st} for st, f in files[:MD_FILES]]
    return repo


def describe_worktree(row, facts, profile):
    """The tasks using the worktree and each repository in it (spec 4.2, 4.4)."""
    desc = {"tasks": [{"id": clean(t), "title": clean(row.get("titles", {}).get(t, "")), "state": clean(row.get("states", {}).get(t))}
                      for t in row["tasks"]],
            "repos": [], "notDescribed": [], "notDescribedWhy": {}, "note": None, "error": None, "kind": clean(facts.get("kind") or "git worktree")}
    deadline = time.time() + DESCRIBE_DEADLINE
    if facts.get("remove"):  # the profile's own kind: its status script names the repositories, if it can
        paths = facts.get("repos") or []
        if not paths:
            desc["note"] = NO_REPOS
        names = [None] * len(paths)
    else:
        paths, names = [row["path"]], [os.path.basename(facts.get("repo") or row["path"])]
    for i, path in enumerate(paths):
        why = ("more than {} repositories".format(DESCRIBE_REPOS) if i >= DESCRIBE_REPOS else
               "time limit of {:g} s".format(DESCRIBE_DEADLINE) if time.time() >= deadline else None)
        if why:
            desc["notDescribed"].append(clean(os.path.basename(path)))
            desc["notDescribedWhy"].setdefault(why, []).append(clean(os.path.basename(path)))
            continue
        try:
            desc["repos"].append(describe_repo(path, profile, names[i], deadline, bool(facts.get("removesBranches"))))
        except Exception as e:  # noqa: BLE001 - a description never stops the card
            desc["repos"].append(dict(name=names[i] or os.path.basename(path), path=path, branch=None, base=None, fork=None,
                                      commits=[], commitsTotal=0, merged=0, pushed=0, files=[], filesTotal=0, added=0, removed=0,
                                      uncommitted=[], uncommittedTotal=0, error=clean(e)[:200], head=None, fetched=None))
    return desc


def counts(added, removed):
    text = " ".join(x for x in ("+{}".format(added) if added else "", "−{}".format(removed) if removed else "") if x)
    return text


def unchanged(repo):
    return not repo["commitsTotal"] and not repo["filesTotal"] and not repo["uncommittedTotal"] and not repo["error"]


def merged_word(c):
    return "merged: unknown" if c["merged"] is None else "merged" if c["merged"] else "not merged"


def merged_pushed(n, merged, pushed, base=None):
    """A branch's commits in words: "all merged into main, 2 pushed"; "no commits" for none."""
    if not n:
        return "no commits"
    into = " into {}".format(base) if base else ""
    m = "merged: unknown" if merged is None else "all merged{}".format(into) if merged == n else "{} of {} merged{}".format(merged, n, into)
    return "{}, {}".format(m, "all pushed" if pushed == n else "not pushed yet" if not pushed else "{} pushed".format(pushed))


def repo_lines(r, named=False):
    """One repository on a worktree card, as items: its branch with its commits in words, files, uncommitted."""
    n = r["commitsTotal"]
    head = "- Branch {}{}".format(r["branch"] or "?", " in " + r["name"] if named else "")
    if r["fork"]:
        head += ": {} commit{}, {}".format(n, "" if n == 1 else "s", merged_pushed(n, r["merged"] if r["base"] else None, r["pushed"], r["base"])) \
            if n else ": no commits"
    lines = [head]
    shown = r["commits"][:CARD_COMMITS]
    lines += ["  - {} {}".format(c["sha"], cut(c["subject"], SUBJECT)) for c in shown]
    if n > len(shown):
        lines.append("  - … {} shown, {} more".format(len(shown), n - len(shown)))
    if r["filesTotal"]:
        lines.append("- Files changed: {} ({})".format(r["filesTotal"], counts(r["added"], r["removed"]) or "+0"))
    lines.append("- Uncommitted: {} file{}".format(r["uncommittedTotal"], "" if r["uncommittedTotal"] == 1 else "s")
                 if r["uncommittedTotal"] else "- Nothing uncommitted.")
    if r["error"]:
        lines.append("- Could not read the changes: {}".format(r["error"]))
    return lines


REVIEWED = "it is the last revision of a merged change request"
EVERY_ON_MAIN = "nothing is uncommitted and every commit is on main"
VERDICT_LINE = 400  # characters of a card's verdict line


def on_main_text(ref):
    return "its changes are already on {} (a squash or rebase merge)".format(clean(short_ref(ref)))


def repo_loss(r, tips=()):
    """What deleting one repository whose branch goes with it would lose: ("kept", why), ("lost", n commits) or
    ("unknown", why). Its tip at a merged change request's reviewed tip, or its changes on main by content, keep it
    whole whatever its commits' marks say."""
    n = r["commitsTotal"]
    on = r.get("onMain") or {}
    if r.get("head") and r["head"] in tips:
        return "kept", REVIEWED
    if r.get("steering") and n:
        return "unknown", r["steering"]
    if r["error"]:
        return "unknown", r["error"]
    if on.get("ref"):
        return "kept", on_main_text(on["ref"])
    if len(r["commits"]) < n or n > MD_COMMITS:
        return "unknown", "more commits than described"
    if any(c["merged"] is None and not c["pushed"] for c in r["commits"]):
        return "unknown", "merged unknown"
    lost = sum(1 for c in r["commits"] if c["merged"] is not True and not c["pushed"])
    if lost and on.get("unknown"):
        return "unknown", on["unknown"]
    return ("lost", lost) if lost else ("kept", EVERY_ON_MAIN)


def branch_loss(desc, facts, tips=()):
    """When deleting also deletes the branches (removesBranches) and the repositories were described: what the
    branches' commits would come to (repo_loss). {"lost": n or None (unknown), "lostIn": [names], "lines": {index:
    line}, "states": {index: repo_loss}}; None when deleting keeps the branches or only counts are known."""
    if not facts.get("removesBranches") or not desc.get("repos"):
        return None
    out = {"lost": 0, "lostIn": [], "lines": {}, "states": {}}
    unknown = bool(desc.get("error") or desc.get("notDescribed"))
    for i, r in enumerate(desc["repos"]):
        n = r["commitsTotal"]
        state, said = out["states"][i] = repo_loss(r, tips)
        if state == "unknown":
            unknown = True
            out["lines"][i] = "  unknown if deleted: {}".format(said)
        elif state == "lost":
            out["lost"] += said
            out["lostIn"].append(r["name"])
            out["lines"][i] = "  LOST if deleted: {} of {} commits neither merged nor on a remote".format(said, n)
        elif n:
            out["lines"][i] = "  kept if deleted: " + ("all {} commits merged or pushed".format(n) if said == EVERY_ON_MAIN else said)
    if unknown:
        out["lost"] = None
    return out


def plural(n, word):
    return "{} {}{}".format(n, word, "" if n == 1 else "s")


def files_text(n, names):
    """n uncommitted or untracked files, up to 3 of them named."""
    shown = [clean(x) for x in names[:3]]
    more = ", +{} more".format(n - len(shown)) if shown and n > len(shown) else ""
    return "{} uncommitted or untracked file{}{}".format(n, "" if n == 1 else "s", " ({}{})".format(", ".join(shown), more) if shown else "")


def verdict(lost, unknown, why, expendable=None):
    """The one per-item verdict every deletion card's lossless, line and grouping come from.
    expendable: why what it loses may go (a finished task's job scratch); such an item is never lossless."""
    return {"lossless": not lost and not unknown, "lost": lost, "unknown": unknown, "why": list(dict.fromkeys(why)),
            "expendable": expendable}


def card_verdict(desc, facts, tips=()):
    """What deleting a worktree would lose. A plain git worktree loses its uncommitted and untracked files and, on a
    detached HEAD, the commits on no ref; its branch stays unless merged and pushed. A profile worktree whose removal
    deletes its branches also loses each repository's commits that are neither merged, pushed, nor on main by content
    (repo_loss). tips: the reviewed tips of the tasks' merged change requests."""
    lost, unknown, why = [], [], []
    n = max(facts.get("uncommitted", 0), sum(r["uncommittedTotal"] for r in desc["repos"]))
    if n:
        lost.append(files_text(n, [u["path"] for r in desc["repos"] for u in r["uncommitted"]]))
    if desc.get("error"):
        unknown.append(desc["error"])
    unknown += ["{}: git status failed".format(r["name"]) for r in desc["repos"] if r.get("statusFailed")]
    if facts.get("removesBranches"):
        loss = branch_loss(desc, facts, tips)
        for w, names in (desc.get("notDescribedWhy") or {}).items():
            unknown.append("{} not described ({})".format(", ".join(names), w))
        if loss is None and facts.get("unpushed"):
            unknown.append("{}; its status script counts {} on no remote".format(
                desc.get("note") or "its repositories were not described", plural(facts["unpushed"], "commit")))
        elif loss is None:
            why.append(EVERY_ON_MAIN)
        for i, r in enumerate(desc["repos"] if loss else []):
            state, said = loss["states"][i]
            if state == "lost":
                lost.append("{} on branch {} in {} whose changes are not on main".format(plural(said, "commit"), r["branch"], r["name"]))
            elif state == "unknown":
                unknown.append("{}: {}".format(r["name"], said))
            else:
                why.append(said)
        return verdict(lost, unknown, why)
    for r in desc["repos"]:
        if r["error"] or not r.get("branch"):
            if not r.get("statusFailed"):
                unknown.append("{}: {}".format(r["name"], r["error"] or "cannot read its branch"))
            continue
        if r.get("branch") != "HEAD":
            done = len(r["commits"]) == r["commitsTotal"] and all(c["merged"] and c["pushed"] for c in r["commits"])
            why.append(EVERY_ON_MAIN if done else "nothing is uncommitted and the branch {} stays with its commits".format(r["branch"]))
            continue
        on, orphans = r.get("onMain") or {}, r.get("orphans")
        if r.get("steering"):
            unknown.append(r["steering"])
        elif orphans is None:
            unknown.append("cannot count the commits on no branch (detached HEAD)")
        elif not orphans:
            why.append("nothing is uncommitted and HEAD's commits are all on a branch, tag or remote")
        elif r.get("head") in tips:
            why.append(REVIEWED)
        elif on.get("ref"):
            why.append(on_main_text(on["ref"]))
        elif on.get("unknown"):
            unknown.append(on["unknown"])
        else:
            lost.append("{} on no branch (detached HEAD)".format(plural(orphans, "commit")))
    if not desc["repos"] and not facts.get("remove") and facts.get("ref") is None:
        unknown.append("cannot read its commits (detached HEAD)")
    return verdict(lost, unknown, why)


def verdict_line(v):
    """A single card's facts line: what deleting would lose, or why nothing would be."""
    if v["lossless"]:
        rest = "Nothing would be lost{}.".format(": " + "; ".join(v["why"]) if v["why"] else "")
    elif v["unknown"]:
        rest = "Cannot tell what would be lost: {}.{}".format("; ".join(v["unknown"]), " Deleting would also lose {}.".format(
            "; ".join(v["lost"])) if v["lost"] else "")
    else:
        rest = "Deleting would lose {}{}.".format("; ".join(v["lost"]), ", " + v["expendable"] if v.get("expendable") else "")
    return cut(clean(rest), VERDICT_LINE)


def verdict_tail(v):
    """A batch item's line ends with this: what deleting it would lose, in the single line's words."""
    if v["lossless"]:
        return "; nothing lost"
    tail = "; cannot tell: " + "; ".join(v["unknown"]) if v["unknown"] else ""
    return clean(tail + ("; would lose " + "; ".join(v["lost"]) if v["lost"] else ""))


def deleting_text(facts, loss=None):
    """What deleting does to the branch and to anything not saved elsewhere, in one sentence."""
    loses_commits = facts.get("removesBranches") and facts.get("unpushed", 0) > 0
    n = facts.get("uncommitted", 0)
    lost = "; the {} uncommitted files are DISCARDED".format(n) if n else ""
    if facts.get("removesBranches") and loss is not None:
        said = ("; whether every commit is merged or pushed is unknown" if loss["lost"] is None else
                "; {} commits ({}) are neither merged nor on a remote and would be LOST".format(loss["lost"], ", ".join(loss["lostIn"]))
                if loss["lost"] else "; none of their commits would be lost")
        return "Its branches ({}) are deleted too{}{}.".format(facts.get("branch"), said, lost)
    if facts.get("removesBranches"):
        return "Its branches ({}) are deleted too{}{}.".format(
            facts.get("branch"), "; the commits that are on no remote would be LOST" if loses_commits else "", lost)
    holder = facts.get("holderNote") or ""
    return "The branch {} is deleted when every commit is merged and pushed, else kept with its commits{}.{}".format(
        facts.get("branch"), lost or "; nothing uncommitted is lost", holder)


def card_context(desc, row, facts, extra=(), md_file="WORKTREE.md", tips=()):
    """The card's context in the card text convention, at most CONTEXT_MAX characters (spec 4.5): the waiting line
    (pa.PENDING), what deleting would lose (verdict_line), what the task is, the worktree as items, what deleting does. extra:
    items after the folder (the job, rule (b)); md_file: the evidence file with the full lists (files, fork commits,
    workers); tips: the tasks' reviewed tips."""
    loss = branch_loss(desc, facts, tips)
    kind = desc.get("kind") or facts.get("kind") or "git worktree"
    states = "; ".join('{} "{}" is {}'.format(t["id"], cut(t["title"], 60), t["state"]) for t in desc["tasks"])
    lines = [pa.PENDING, "", verdict_line(card_verdict(desc, facts, tips)), states + ".", "",
             "- Folder: {}{}".format(row["path"], "" if kind == "git worktree" else " ({})".format(kind))]
    lines += ["- " + x for x in extra]
    if desc.get("error"):
        lines.append("- Could not read the changes: {}".format(desc["error"]))
    if desc.get("note") or desc.get("error"):
        lines += ["- " + desc["note"]] if desc.get("note") else []
        lines.append("- Uncommitted files: {}. Commits not on any remote: {}.".format(facts.get("uncommitted", 0), facts.get("unpushed", 0)))
    changed = [(i, r) for i, r in enumerate(desc["repos"]) if not unchanged(r)]
    for i, r in changed[:CARD_REPOS]:
        lines += repo_lines(r, len(desc["repos"]) > 1)
        if loss and i in loss["lines"]:
            lines.append("  - " + loss["lines"][i].strip())
    more = max(0, len(changed) - CARD_REPOS) + len(desc.get("notDescribed") or [])
    if more:
        lines.append("- … and {} more repositories ({})".format(more, md_file))
    still = [r["name"] for r in desc["repos"] if unchanged(r)]
    if still:
        lines.append("- Unchanged: " + ", ".join(still))
    lines += ["- No worker or terminal is working in it.", "", "Deleting removes the folder. " + deleting_text(facts, loss), "",
              "Details: " + md_file]
    text = "\n".join(lines)
    if len(text) > CONTEXT_MAX:
        tail_ = "… (the rest is in {})".format(md_file)
        keep = text[:CONTEXT_MAX - len(tail_) - 1]
        text = (keep[:keep.rfind("\n")] if "\n" in keep else keep) + "\n" + tail_
    return text


def card_changes(desc):
    """The structured description on the card, with the card's caps; truncated when anything was cut."""
    truncated = len(desc["repos"]) > CARD_REPOS or bool(desc.get("notDescribed"))
    repos = []
    for r in desc["repos"][:CARD_REPOS]:
        truncated = truncated or r["commitsTotal"] > CARD_COMMITS or r["filesTotal"] > CARD_FILES or r["uncommittedTotal"] > CARD_UNCOMMITTED \
            or any(len(c["subject"]) > SUBJECT for c in r["commits"][:CARD_COMMITS])
        repos.append(dict(r, commits=[dict(c, subject=cut(c["subject"], SUBJECT)) for c in r["commits"][:CARD_COMMITS]],
                          files=r["files"][:CARD_FILES], uncommitted=r["uncommitted"][:CARD_UNCOMMITTED]))
    return {"tasks": desc["tasks"], "repos": repos, "note": desc.get("note"), "error": desc.get("error"), "truncated": truncated, "at": pa.now()}


def worktree_md(desc, row, facts, gone, card_id, extra=(), tips=()):
    """WORKTREE.md (WORKTREE-<job>.md for a job's card): the same sections as the card, with the larger caps
    (spec 4.6). Every piece of repository or ledger text goes through md(), so it stays inside its own line,
    code span or cell."""
    loss = branch_loss(desc, facts, tips)
    out = ["# Worktree {}".format(md(row["path"], 1000)), "", "{}. Written {} with decision card {}.".format(
        md(desc.get("kind") or "git worktree"), pa.now(), card_id), "", "## Tasks", ""]
    out += ['- {} "{}" ({})'.format(md(t["id"]), md(t["title"]), md(t["state"])) for t in desc["tasks"]]
    out += ([""] + [md(line, 1000) for line in extra]) if extra else []
    if desc.get("note") or desc.get("error"):
        out += [""] + ([desc["note"]] if desc.get("note") else []) + (["Could not read the changes: " + md(desc["error"])] if desc.get("error") else [])
        out.append("Uncommitted files: {}. Commits not on any remote: {}.".format(facts.get("uncommitted", 0), facts.get("unpushed", 0)))
    for i, r in enumerate(desc["repos"]):
        out += ["", "## {}".format(md(r["name"])), "", "`{}`: branch `{}`{}.".format(md(r["path"], 1000), md(r["branch"] or "?"),
                ", from `{}` at `{}`".format(md(r["base"] or "its start"), md(r["fork"])) if r["fork"] else "")]
        if loss and i in loss["lines"]:
            out += ["", md(loss["lines"][i].strip(), 1000) + "."]
        if r["commitsTotal"]:
            out += ["", "Merged and pushed are from local refs; last fetch: {}.".format(r.get("fetched") or "never")]
        if r["error"]:
            out += ["", "Could not read the changes: {}".format(md(r["error"]))]
        out += ["", "### Commits ({}, {} merged, {} pushed)".format(r["commitsTotal"], r["merged"], r["pushed"]), ""]
        out += ["- `{}` {} ({}, {})".format(md(c["sha"]), md(c["subject"]), merged_word(c), "pushed" if c["pushed"] else "not pushed")
                for c in r["commits"][:MD_COMMITS]] or ["- none"]
        if r["commitsTotal"] > MD_COMMITS:
            out.append("- … {} more".format(r["commitsTotal"] - MD_COMMITS))
        out += ["", "### Files changed ({}, {})".format(r["filesTotal"], counts(r["added"], r["removed"]) or "+0"), ""]
        if r["files"]:
            out += ["| File | Added | Removed |", "|---|---|---|"] + ["| `{}` | {} | {} |".format(
                md(f["path"]), "binary" if f["added"] is None else f["added"], "" if f["removed"] is None else f["removed"]) for f in r["files"]]
            if r["filesTotal"] > len(r["files"]):
                out += ["", "… {} more".format(r["filesTotal"] - len(r["files"]))]
        else:
            out.append("None.")
        out += ["", "### Uncommitted ({})".format(r["uncommittedTotal"]), ""]
        out += ["- `{}` {}".format(md(u["status"]), md(u["path"])) for u in r["uncommitted"]] or ["None."]
    for why, names in (desc.get("notDescribedWhy") or {}).items():
        out += ["", "Not described ({}): {}".format(why, ", ".join(md(n) for n in names))]
    out += ["", "## Workers", "", md(gone, 2000), "", "## Deleting", "", md(deleting_text(facts, loss), 2000), ""]
    return "\n".join(out)


def card_id(task, job, main=True):
    """The Delete/Keep card of a worktree: d-wt-<task> for the task's main one (cards from before t-020 stay valid),
    d-wt-<task>-<job> for any other."""
    return "d-wt-{}".format(task) if main else "d-wt-{}-{}".format(task, job)


def md_name(job, main=True):
    """The evidence file with a worktree card's full list: WORKTREE.md, or WORKTREE-<job>.md for a job's card."""
    return "WORKTREE.md" if main else "WORKTREE-{}.md".format(job)


def card_path(directory, task, job=None, main=True):
    """Where the card is (t-054: in decisions-archive/ when only there, so an archived answer still counts). Write it
    with pa.write_card, which puts it in decisions/."""
    return pa.card_file(directory, card_id(task, job, main))


def card_owner(row):
    """(task, job, main) whose card a worktree row gets: the first task whose main worktree it is, else the row's
    first task with the job it records it for. check and remove both use this, so they agree on the card."""
    task = next((t for t in row["tasks"] if row["mains"].get(t)), None)
    if task:
        return task, row["jobs"][task], True
    return row["tasks"][0], row["jobs"][row["tasks"][0]], False


# ---- which card is a worktree's (t-073) ----------------------------------------------------------------------------
# A card answers only for the worktree path it names, on the branch it names (when it records one), and only until that
# worktree is removed. The id alone never decides: an answered card for another path, an earlier worktree at the same
# folder or another branch is not this worktree's, and the worktree gets its own card under an id no other card holds.


NEW_ID = pa.NEW_CARD


def is_new_id(cid):
    """An id pa.new_card_id gives (c<n>): such a card is told apart by its fields only, never by its id."""
    return isinstance(cid, str) and NEW_ID.fullmatch(cid) is not None


def tree_card_id(cid):
    """An id that may be a one-worktree card's (single, scratch or holder): d-wt-* but not a batch or unrecorded
    card's, or a new id."""
    return isinstance(cid, str) and (is_new_id(cid) or (cid.startswith("d-wt-") and not is_batch_id(cid)
                                                         and not cid.startswith(UNRECORDED)))


def tree_card(cid, card):
    """Whether card `cid` is a one-worktree card (single, scratch or holder) naming a worktree."""
    return (pa.delete_keep_kind(cid, card) in ("worktree",) + EXTRA_KINDS and isinstance(card.get("worktree"), str)
            and bool(card["worktree"].strip()))


def card_listing(directory):
    """The ids of every card file in decisions/ and decisions-archive/: pa-worktree check lists both once (t-131) and
    hands the set to task_cards."""
    ids = set()
    for sub in (pa.ARCHIVE, "decisions"):
        folder = os.path.join(directory, sub)
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            if name.endswith(".json"):
                ids.add(name[:-len(".json")])
    return ids


def task_cards(directory, task, listing=None):
    """{card id: card} of the task's worktree cards, in decisions/ and decisions-archive/ (decisions/ wins, t-054): files
    d-wt-<task>.json and d-wt-<task>-*.json, and c<n> files of kind worktree, whose `task` is the task and which name a
    `worktree`. listing: card_listing's set, read once by the caller; None: listed now."""
    prefix = "d-wt-" + str(task)
    ids = {cid for cid in (card_listing(directory) if listing is None else listing)
           if cid == prefix or cid.startswith(prefix + "-") or is_new_id(cid)}
    cards = {}
    for cid in sorted(ids):
        card = pa.read_json_safe(pa.card_file(directory, cid))
        if tree_card(cid, card) and card.get("task") == task and card.get("kind") not in EXTRA_KINDS:
            cards[cid] = card
    return cards


def card_tree(card):
    return os.path.realpath(os.path.expanduser(card.get("worktree") or "/nonexistent"))


STAMP = re.compile(r"^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d)(?:\.\d+)?)?\s*(Z|[+-]\d\d:?\d\d)?)?$")


def stamp_time(value):
    """(UTC datetime, date only) of a written time: ISO with Z, an offset or none (UTC), or a date only; None if it is
    not one (t-131: stamps are compared as times, never as strings)."""
    m = STAMP.match(str(value).strip()) if isinstance(value, str) else None
    if not m:
        return None
    y, mo, d, h, mi, sec, zone = m.groups()
    try:
        when = datetime.datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(sec or 0), tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    if zone and zone != "Z":
        sign = -1 if zone[0] == "-" else 1
        digits = zone[1:].replace(":", "")
        when -= sign * datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return when, h is None


def removed_after(removed, stamp):
    """Whether a ledger `removed` is at or after a card's time `stamp`: by day when either is a date only; true when the
    card has no time or `removed` is not a time (true, a word): the card then never counts, the safe way."""
    then, gone = stamp_time(stamp), stamp_time(removed)
    if then is None or gone is None:
        return True
    if then[1] or gone[1]:
        return gone[0].date() >= then[0].date()
    return gone[0] >= then[0]


def card_spent(card, entry):
    """Why a card no longer counts for any worktree, or None: its worktree was removed (`worktreeRemoved`, written by
    pa-worktree remove), or the ledger task records its path removed at or after the card was answered (or asked, for an
    open one; any removal when the card has no time): a card from before t-073 for a folder made again later."""
    if card.get("worktreeRemoved"):
        return "its worktree was removed at {}".format(clean(card["worktreeRemoved"]))
    stamp = str(card.get("answered") or card.get("created") or "")
    path = card_tree(card)
    for e in (entry or {}).get("worktrees") or [] if isinstance((entry or {}).get("worktrees"), list) else []:
        if (isinstance(e, dict) and isinstance(e.get("path"), str) and e["path"].strip() and e.get("removed")
                and os.path.realpath(os.path.expanduser(e["path"])) == path and removed_after(e["removed"], stamp)):
            return "its worktree was removed at {}, after the card".format(clean(e["removed"]))
    return None


def branch_differs(card, facts):
    """Why a card names another branch than the worktree is on now, or None (only when both are known)."""
    then, now = card.get("branch"), (facts or {}).get("branch")
    if isinstance(then, str) and then and isinstance(now, str) and now and then != now:
        return "it was asked for branch {}; the worktree is on {} now".format(clean(then), clean(now))
    return None


def card_for(directory, row, task, entry, listing=None):
    """(id, path, card) of the worktree's own card among the task's, or (None, None, None): a card whose worktree is the
    row's path, not spent and not for another branch. An open card first, then the newest answered, then the newest
    withdrawn (asked again under its id). Its items on batch cards count too, as item_view gives them (t-168 R8)."""
    mine = [(cid, c) for cid, c in list(task_cards(directory, task, listing).items()) + batch_views(directory, task, listing)
            if card_tree(c) == row["path"] and not card_spent(c, entry) and not branch_differs(c, row.get("facts"))]
    rank = {"open": 2, "answered": 1}
    mine.sort(key=lambda x: (rank.get(x[1].get("status"), 0), str(x[1].get("answered") or x[1].get("created") or "")), reverse=True)
    if not mine:
        return None, None, None
    cid, card = mine[0]
    return cid, pa.card_file(directory, cid), card


def md_for(task, cid):
    """The evidence file of card `cid`: WORKTREE.md for d-wt-<task>, WORKTREE-<rest>.md for d-wt-<task>-<rest>,
    WORKTREE-<id>.md for any other id."""
    prefix = "d-wt-{}".format(task)
    return "WORKTREE.md" if cid == prefix else "WORKTREE-{}.md".format(
        cid[len(prefix) + 1:] if cid.startswith(prefix + "-") else cid)


def stale_open_card(card, rows, entry, task=None):
    """Why an open card of a task stands for no worktree any more, or None: no task records its path, its worktree was
    removed after it was asked, the worktree is on another branch now, or (t-131) its card is another task's now (a
    shared worktree whose owner changed: check and remove read only the owner's card)."""
    path = card_tree(card)
    if path not in rows:
        return "its worktree {} is no longer recorded".format(clean(card.get("worktree")))
    owner = card_owner(rows[path])[0]
    if task is not None and owner != task:
        return "its worktree's card is now {}'s".format(owner)
    return card_spent(card, entry) or branch_differs(card, rows[path].get("facts"))


def ledger_tasks(directory):
    """{task id: ledger entry} (read only)."""
    tasks = read_ledger(directory).get("tasks")
    return {t["id"]: t for t in tasks if isinstance(t, dict) and isinstance(t.get("id"), str)} if isinstance(tasks, list) else {}


def withdraw_stale(directory, rows, entries, open_cards, listing=None):
    """pa-worktree check: an open worktree card that stands for no worktree any more (stale_open_card) is said, and
    withdrawn with --open-cards, so it is never answered Delete for nothing. Answered and withdrawn cards stay as they are."""
    for task in sorted(entries):
        for cid, card in task_cards(directory, task, listing).items():
            why = card.get("status") == "open" and stale_open_card(card, rows, entries.get(task), task)
            if not why:
                continue
            if open_cards:
                withdraw_card(directory, pa.card_file(directory, cid), card, task, why)
            else:
                print("{}: card {} is open, but {}; --open-cards withdraws it".format(task, pa.card_name(directory, cid), why))


TOOL_RECOMMENDED = "its recommendation was the tool's; asked again for the Project Agent's"


def open_delete_cards(directory, listing):
    """[(id, kind, card)] of the open Delete/Keep cards in decisions/ among card_listing's ids (regular files, not
    links)."""
    out = []
    for cid in sorted(listing):
        path = os.path.join(directory, "decisions", cid + ".json")
        card = None if os.path.islink(path) else pa.read_json_safe(path)
        kind = pa.delete_keep_kind(cid, card)
        if kind and card.get("status") == "open":
            out.append((cid, kind, card))
    return out


def withdraw_tool_recommended(directory, open_cards, listing):
    """pa-worktree check, before its loop: an open Delete/Keep card whose recommendation the tool set (no
    `recommendedBy`) is withdrawn with --open-cards, so the same pass asks again with none; else said. Returns the
    ids withdrawn that are not c<n>: such a card is asked again under a new c<n> id, with a kind."""
    named = set()
    for cid, kind, card in open_delete_cards(directory, listing):
        if card.get("recommendation") is None or "recommendedBy" in card:
            continue
        if not open_cards:
            print("card {} is open, but {}; --open-cards withdraws it and asks again".format(pa.card_name(directory, cid), TOOL_RECOMMENDED))
        elif kind == "worktrees":
            withdraw_batch(directory, cid, card, TOOL_RECOMMENDED)
        else:
            withdraw_card(directory, pa.card_file(directory, cid), card, card.get("task"), TOOL_RECOMMENDED)
        if open_cards and not is_new_id(cid):
            named.add(cid)
    return named


def say_waiting(directory, listing):
    """pa-worktree check, last: each open Delete/Keep card that waits for the Project Agent's recommendation."""
    for cid, _kind, card in open_delete_cards(directory, listing):
        if pa.waits_for_recommendation(card):
            name = pa.card_name(directory, cid)
            print("card {} waits for your recommendation: pa-decide {} --recommend <option> --because-file - "
                  "(worktrees.md, Your recommendation)".format(name, name))


def refuse_others(directory, row, task, entry, listing=None):
    """pa-worktree remove with no answered card of the worktree's own: when an answered Delete of the task names another
    worktree (another path, an earlier worktree at this folder, another branch), refuse and name it (t-073 R3)."""
    found = []
    for cid, card in task_cards(directory, task, listing).items():
        if card.get("status") != "answered" or not str(card.get("answer", "")).lower().startswith("delete"):
            continue
        if card_tree(card) != row["path"]:
            found.append((str(card.get("answered") or ""), "the card is for {}, not {} (card {} answered {!r})".format(
                clean(card.get("worktree")), row["path"], pa.card_name(directory, cid), card.get("answer"))))
        else:
            why = card_spent(card, entry) or branch_differs(card, row.get("facts"))
            if why:
                found.append((str(card.get("answered") or ""), "card {} answered {!r} was for an earlier worktree at {}: {}".format(
                    pa.card_name(directory, cid), card.get("answer"), row["path"], why)))
    if found:
        raise pa.Problem("{}; nothing was removed. {} gets its own card from `pa-worktree check --open-cards`".format(
            max(found)[1], row["path"]))


def in_worktrees_folder(path, profile=None):
    """True when the worktree sits in a folder named `worktrees`: <project>/worktrees/<container>/<repo> or
    <workspace>/worktrees/<name>, or (t-192 R3) it is a package of a holder in one (holder_of). A job's worktree
    elsewhere is neither offered nor removed (D4)."""
    parent = os.path.dirname(path)
    return os.path.basename(parent) == "worktrees" or os.path.basename(os.path.dirname(parent)) == "worktrees" or \
        holder_of(path, profile) is not None


WARNED = set()  # the profile glob warnings already printed by this process


def holder_glob(profile):
    """The profile's `worktree.repos` glob as its parts (each one path component, `*` matching within it), or [] when
    the profile names no marker or no glob (H3.6), or the glob is not a plain relative one (H3.7: warned once)."""
    custom = (profile or {}).get("worktree") or {}
    glob = custom.get("repos") if isinstance(custom, dict) else None
    if not isinstance(custom, dict) or not isinstance(custom.get("marker"), str) or not custom["marker"] or \
            not isinstance(glob, str) or not glob:
        return []
    parts = glob.split("/")
    if os.path.isabs(glob) or any(p in ("", ".", "..") for p in parts) or "\\" in glob:
        if glob not in WARNED:
            WARNED.add(glob)
            print("pa-worktree: the profile's worktree.repos {!r} is not a relative glob of plain parts; no holder is "
                  "looked for".format(clean(glob)), file=sys.stderr)
        return []
    return parts


def holder_of(path, profile):
    """t-192 R3: (H, P) when the recorded path's realpath P is a package of a holder H: H is as many folders above P as
    the profile's `worktree.repos` glob has parts, P's path below H matches it part by part, H holds the profile's
    `worktree.marker`, and H's parent folder is named `worktrees`; else None. Realpaths, so `..` and links resolve
    first and a package linked out of H is not in it."""
    import fnmatch
    parts = holder_glob(profile)
    if not parts or not isinstance(path, str) or not path.strip():
        return None
    p = os.path.realpath(os.path.expanduser(path))
    h = p
    for _ in parts:
        h = os.path.dirname(h)
    rel = os.path.relpath(p, h).split(os.sep)
    if len(rel) != len(parts) or not all(fnmatch.fnmatchcase(r, g) for r, g in zip(rel, parts)):
        return None
    if os.path.basename(os.path.dirname(h)) != "worktrees" or not os.path.isfile(os.path.join(h, profile["worktree"]["marker"])):
        return None
    written = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
    if written_holder(written, parts) and holder_parent(written, parts, profile) != h:
        return None  # the path as written names another holder, or one reached through a link
    return h, p


def written_holder(path, parts):
    """The folder as many levels above the path as written (`..` taken lexically, no link resolved) as the repos glob
    has parts, when the folder above it is named worktrees; else None."""
    w = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
    for _ in parts:
        w = os.path.dirname(w)
    return w if os.path.basename(os.path.dirname(w)) == "worktrees" else None


def not_over(desc):
    """Why a described worktree's job is not over under rule (b), or None when it is: every repository has at least
    one commit since its fork, all of them merged into a main branch (pushed is not enough while the task is in
    progress), nothing uncommitted, and the whole of it described (spec R2, AC2.1, AC2.2)."""
    if desc.get("error"):
        return "cannot tell ({})".format(desc["error"])
    if desc.get("note"):
        return "cannot tell ({})".format(desc["note"])
    if desc.get("notDescribed"):
        return "cannot tell (not every repository was described)"
    if not desc.get("repos"):
        return "cannot tell (no repository in it)"
    for r in desc["repos"]:
        n = r["commitsTotal"]
        if r["error"]:
            return "cannot tell ({})".format(r["error"])
        if not n:
            return "no commits since its fork"
        if len(r["commits"]) < n or n > MD_COMMITS:
            return "cannot tell (more commits than described)"
        if r["uncommittedTotal"]:
            return "{} uncommitted file(s)".format(r["uncommittedTotal"])
        if any(c["merged"] is None for c in r["commits"]):
            return "merged unknown"
        k = sum(1 for c in r["commits"] if c["merged"] is not True)
        if k:
            return "{} of {} commits not merged into {}".format(k, n, r["base"] or "the main branch")
    return None


def job_over(row, facts, profile):
    """Rule (b): (True, None, desc) when the worktree's job is over although a task using it is not done or parked;
    else (False, why, desc or None). The cheap checks come first; describing (git calls) only when they pass."""
    live = [w["address"] for w in row["workers"] if w["fate"] == "live"]
    if live:
        return False, "in use by " + ", ".join(live), None
    if row["others"]:
        return False, "another terminal is working in it: " + ", ".join(row["others"]), None
    if facts.get("uncommitted"):
        return False, "{} uncommitted file(s)".format(facts["uncommitted"]), None
    try:
        desc = describe_worktree(row, facts, profile)
    except Exception as e:  # noqa: BLE001 - unknown is never over
        return False, "cannot tell ({})".format(clean(e)[:200]), None
    why = not_over(desc)
    return why is None, why, desc


def under_rule_b(row, card=None):
    """True when rule (b) decides this worktree: a task using it is not done or parked, exactly one task records it, and
    (when a card is given) the card was opened under rule (b). A worktree two or more tasks record keeps rule (a): offered
    and removed only once every task using it is done or parked (spec AC7.1, VP2). check and remove both ask this.
    A task that records a path inside the worktree or its container counts too (row["counted"], round 3)."""
    return bool(tasks_still(row)) and len(row_tasks(row)) == 1 and (card is None or card.get("rule") == "b")


def row_tasks(row):
    """The distinct tasks that count on a worktree row, sorted: what a card records as the set it was asked about."""
    return sorted(set(row.get("counted") or row["tasks"]))


def card_mismatch(row, card, answered):
    """Why a card no longer stands for the worktree as the ledger has it now, or None (VERIFY M2, round 3). A card is for
    the task set it was asked about: a different set now (a card from before round 3 records none: it differs once two or
    more tasks count on the row, and stands for one). An open rule-(b) card also stops standing once every task using the
    worktree is done or parked (rule (a) asks then); an answered one keeps standing there (RL-V4, not changed here)."""
    now = row_tasks(row)
    asked = card.get("tasks")
    if not isinstance(asked, list):
        if len(now) > 1:
            return "the card does not record which tasks it was asked for, and {} record the worktree now".format(
                ", ".join(clean(t) for t in now))
    elif sorted(set(str(t) for t in asked)) != now:
        return "the card was asked for {}; the worktree is recorded by {} now".format(
            ", ".join(clean(t) for t in sorted(set(str(t) for t in asked))) or "no task", ", ".join(clean(t) for t in now))
    if not answered and card.get("rule") == "b" and not tasks_still(row):
        return ("the card was asked under rule (b), and every task using the worktree is done or parked now; it is asked again "
                "under rule (a)")
    return None


def withdraw_card(directory, path, card, task, why):
    card.update(status="withdrawn", answer=None, note="Withdrawn by pa-worktree check: " + why, answered=pa.now(),
                answeredBy="pa-worktree check: withdrawn")
    pa.write_card(directory, path, card)
    append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": task,
                               "why": "withdrew card {}: {}".format(card["id"], why)})
    print("{}: withdrew card {}: {}".format(task, pa.card_name(directory, card["id"]), why))


def card_extra(row, owner, rule):
    """(named, extra) of a worktree's card: whether the question names the job, and the lines after its Tasks line."""
    task, job, main = owner
    named = rule == "b" or not main or job != "main"
    extra = []
    if named:
        extra.append("Job: {}{}".format(clean(job), "" if row["jobRecorded"].get(task, True) else " (named from its folder; not recorded)"))
    if rule == "b":  # one task records the worktree (under_rule_b)
        extra.append("Task still {}; this job's commits are all merged".format(state_word(row["states"].get(task))))
    return named, extra


def describe_safely(row, facts, profile):
    """describe_worktree, or a description holding only the error: describing never stops a card (AC7.5)."""
    try:
        return describe_worktree(row, facts, profile)
    except Exception as e:  # noqa: BLE001
        return {"tasks": [{"id": clean(t), "title": clean(row["titles"].get(t, "")), "state": clean(row["states"].get(t))} for t in row["tasks"]],
                "repos": [], "notDescribed": [], "notDescribedWhy": {}, "note": None, "error": clean(e)[:200],
                "kind": clean(facts.get("kind") or "git worktree")}


def card_snapshot(facts, desc):
    """What pa-worktree remove compares at removal: the counts, each repository's HEAD and its uncommitted files."""
    return {"uncommitted": facts["uncommitted"], "unpushed": facts["unpushed"],
            "commits": sum(r["commitsTotal"] for r in desc["repos"]),
            "heads": {r["path"]: r["head"] for r in desc["repos"] if r.get("head")},
            "uncommittedFiles": {r["path"]: [u["path"] for u in r["uncommitted"]] for r in desc["repos"]
                                 if r.get("head") and r["uncommittedTotal"] == len(r["uncommitted"])}}


def open_worktree_card(directory, row, facts, profile, owner, rule, gone, desc=None, cid=None, listing=None):
    """Writes the Delete/Keep card of one worktree, with no recommendation, and its evidence file. `cid`: the id of
    the worktree's own withdrawn card, asked again under it; else a new id no other card holds (new_card_id, t-073)."""
    task, job, main = owner
    named, extra = card_extra(row, owner, rule)
    # its Deleting line names the holder
    facts = dict(facts, holderNote=holder_note(row, profile, os.path.basename(directory)))
    if desc is None:
        desc = describe_safely(row, facts, profile)
    tips = reviewed_tips(directory, row.get("counted") or row["tasks"])
    lossless = card_verdict(desc, facts, tips)["lossless"]
    cid = cid or pa.new_card_id(directory)
    if listing is not None:
        listing.add(cid)
    md_file = md_for(task, cid)
    evidence = []
    try:
        pa.write_text(os.path.join(directory, "evidence", task, md_file), worktree_md(desc, row, facts, gone, cid, extra, tips))
        evidence = [md_file]
    except OSError:
        pass
    titles = ", ".join('{} "{}"'.format(clean(t), cut(clean(row["titles"].get(t, "")), 60)) for t in row.get("counted") or row["tasks"])
    path = pa.card_file(directory, cid)
    carry = held_carry(worktree_holds(directory), [row]) or carried(pa.read_json(path))
    pa.write_card(directory, path, dict(carry, **{
        "id": cid, "kind": "worktree", "task": task, "worktree": row["path"], "branch": facts.get("branch") or None, "job": job, "main": main,
        "rule": rule, "tasks": row_tasks(row),
        "question": "Delete the finished worktree of {}{}?".format(titles, ", job {}".format(clean(job)) if named else ""),
        "context": card_context(desc, row, facts, extra, md_file, tips),
        "evidence": evidence,
        "changes": card_changes(desc),
        "options": [{"label": "Delete", "detail": "The folder goes{}.".format(
                     "" if lossless else "; with it, everything listed above that is not saved elsewhere")},
                    {"label": "Keep", "detail": "Leave the worktree. It will not be asked about again."}],
        "recommendation": None, "status": "open", "answer": None, "note": None,
        "snapshot": card_snapshot(facts, desc),
        "created": pa.now(), "answered": None}))
    print("{}: opened card {} ({})".format(task, pa.card_name(directory, cid), no_recommendation(directory, cid)))
    print(pa.reference_line("worktrees.md"))


def no_recommendation(directory, cid):
    return "no recommendation yet: pa-decide {} --recommend <option> --because-file -".format(pa.card_name(directory, cid))


CARRIED = ("previousAnswer", "previousNote", "previousAnswered")


def carried(old):
    """What a card asked again keeps of the withdrawn card it replaces: the answer, the person's words and when they
    were given, so the person and the Project Agent see what was said (t-046 J1b). Nothing from any other card."""
    if not isinstance(old, dict) or old.get("status") != "withdrawn" or old.get("previousAnswer") is None:
        return {}
    return {k: old[k] for k in CARRIED if old.get(k) is not None}


def remove_command(task, job, main):
    return "pa-worktree remove {}{}".format(task, "" if main else " --job " + job)


# ---- one Delete card for many worktrees (t-168 Part A) ----------------------------------------------------------
# Two or more candidates go on one card d-wt-batch-<n>, one item per worktree. An item answers for its worktree the way
# a single card does: card_for sees it through item_view, with a single card's keys, so check and remove read it the
# same way. pa-worktree remove --card <id> removes each covered item through the single card's checks (remove_one).

BATCH = pa.CARD_PREFIX["worktrees"]
BATCH_MAX = 60  # worktrees on one card, at most; the rest wait for the next card
BATCH_CONTEXT_MAX = pa.BATCH_CONTEXT_MAX
BATCH_LINE = 200  # characters of one worktree's line on it
HELD_LINE = 400  # characters of one of the person's earlier answers shown under it (the item's `held` keeps them all)
WORKTREE_LOCK = ".worktree.lock"
WORKTREE_LOCK_WAIT = 30  # seconds a second pa-worktree remove --card or --standing waits for the first


def is_batch_id(cid):
    return isinstance(cid, str) and cid.startswith(BATCH) and cid[len(BATCH):].isdigit()


def task_key(task):
    """t-9 before t-10: task ids in natural order."""
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", str(task))]


def worktrees_cards(directory, listing=None):
    """{id: card} of the batch cards in decisions/ and decisions-archive/ (decisions/ wins)."""
    cards = {}
    for cid in sorted(c for c in (card_listing(directory) if listing is None else listing) if is_batch_id(c) or is_new_id(c)):
        card = pa.read_json_safe(pa.card_file(directory, cid))
        if isinstance(card, dict) and card.get("kind") == "worktrees" and isinstance(card.get("items"), list):
            cards[cid] = card
    return cards


def answer_scope(card):
    """The scope of the option the batch card was answered with: lossless, all or keep; None when it matches none."""
    answer = str(card.get("answer") or "").strip().lower()
    return next((o.get("scope") for o in card.get("options") or [] if str(o.get("label") or "").strip().lower() == answer), None)


def item_view(cid, card, i):
    """Item i of batch card cid in the shape of a single card (id, task, worktree, branch, rule, tasks, snapshot, status,
    answer, note, answered, answeredBy, worktreeRemoved), plus `batch` and `item`. Its status: withdrawn when the item
    or the card is; open while the card is; answered when the card's answer covers the item (item_covered); else
    withdrawn: the next check asks about it again (Q3). The person's holds are read from the card itself (worktree_holds)."""
    item = card["items"][i] if isinstance(card["items"][i], dict) else {}
    status, answer = card.get("status"), card.get("answer")
    if item.get("withdrawn") or status not in ("open", "answered"):
        status = "withdrawn"
    elif status == "answered" and not item_covered(card, item):
        status, answer = "withdrawn", None
    view = {"id": cid, "batch": cid, "item": i, "task": item.get("task"), "worktree": item.get("path"),
            "branch": item.get("branch"), "job": item.get("job"), "main": item.get("main"), "rule": item.get("rule"),
            "tasks": item.get("tasks"), "snapshot": item.get("snapshot") or {}, "status": status,
            "answer": answer if status == "answered" else None, "note": card.get("note"), "answered": card.get("answered"),
            "answeredBy": card.get("answeredBy"), "created": card.get("created"), "worktreeRemoved": item.get("removed"),
            "kind": item.get("kind")}
    if card.get("other") is True and status == "answered":
        view["other"] = True
    return view


def item_covered(card, item):
    """Whether answered batch card `card`'s answer covers `item`: Other, Keep all, Delete all, an answer that is none of
    its options (fail closed: it then holds), or Delete the lossless ones for a lossless item."""
    return pa.is_other(card) or answer_scope(card) != "lossless" or bool(item.get("lossless"))


def batch_views(directory, task, listing=None):
    """[(id, view)] of the task's items on batch cards."""
    out = []
    for cid, card in worktrees_cards(directory, listing).items():
        for i, item in enumerate(card["items"]):
            if isinstance(item, dict) and item.get("task") == task and isinstance(item.get("path"), str) and item["path"].strip():
                out.append((cid, item_view(cid, card, i)))
    return out


def update_item(directory, view, **fields):
    """Writes fields into the item a view stands for, on its batch card as the file has it now."""
    path = pa.card_file(directory, view["batch"])
    card = pa.read_json(path)
    card["items"][view["item"]].update(fields)
    pa.write_card(directory, path, card)
    return card


def remove_for(directory, card, owner):
    """The command that removes the worktree of this card: remove --card for a batch item."""
    return "pa-worktree remove --card {}".format(pa.card_name(directory, card["batch"])) if card.get("batch") else remove_command(*owner)


def own_withdrawn_single(directory, row, task, entry, listing=None):
    """The id of the worktree's newest withdrawn single card (asked again under it), or None."""
    mine = [(str(c.get("answered") or c.get("created") or ""), cid) for cid, c in task_cards(directory, task, listing).items()
            if card_tree(c) == row["path"] and c.get("status") == "withdrawn" and not card_spent(c, entry)
            and not branch_differs(c, row.get("facts"))]
    return max(mine)[1] if mine else None


def candidate_why(row, profile, owner, card=None):
    """(why not, rule, desc): why the worktree is not a candidate for a Delete card now (None when it is), the rule it is
    one under (a or b) and rule (b)'s description. card: the item it is on, whose task set and rule must still stand.
    The same tests as pa-worktree check's branches."""
    facts = row["facts"]
    task, job, main = owner
    if not facts:
        return "gone or not a git worktree", None, None
    if facts.get("unreadable"):
        return "could not read it ({})".format(facts["unreadable"]), None, None
    if facts.get("main"):
        return "the project's main checkout", None, None
    if row["keep"]:
        return "keep is set", None, None
    if not main and not in_worktrees_folder(row["path"], profile):
        return "not under a worktrees folder", None, None
    mismatch = card and card_mismatch(row, card, False)
    if mismatch:
        return mismatch, None, None
    still = tasks_still(row)
    if still:
        if not under_rule_b(row, card):
            return "tasks still " + still, None, None
        over, why, desc = job_over(row, facts, profile)
        return (None if over else "job no longer over: " + why), "b", desc
    live = [w["address"] for w in row["workers"] if w["fate"] == "live"]
    if live:
        return "in use by " + ", ".join(live), None, None
    if row["others"]:
        return "another terminal is working in it: " + ", ".join(row["others"]), None, None
    return None, "a", None


def worktree_item(directory, cand, profile, on_card):
    """(item, WORKTREE*.md text) of one candidate on batch card on_card: what open_worktree_card would record for it.
    The md file is its single card's (md_for of that card's id), else one named after the batch card and the job,
    written once the card is fitted."""
    row, owner, rule, gone = cand["row"], cand["owner"], cand["rule"], cand["gone"]
    task, job, main = owner
    # its Deleting line names the holder
    facts = dict(row["facts"], holderNote=holder_note(row, profile, os.path.basename(directory)))
    _named, extra = card_extra(row, owner, rule)
    desc = cand.get("desc") or describe_safely(row, facts, profile)
    tips = reviewed_tips(directory, row.get("counted") or row["tasks"])
    v = card_verdict(desc, facts, tips)
    single = cand.get("single")
    cid = single[0] if single else cand.get("again") or "{}-{}".format(on_card, job)
    item = {"path": row["path"], "branch": facts.get("branch") or None, "task": task, "job": job, "main": main, "rule": rule,
            "tasks": row_tasks(row), "lossless": v["lossless"], "verdict": v, "snapshot": card_snapshot(facts, desc),
            "md": md_for(task, cid), "removed": None, "skipped": None, "withdrawn": None,
            "counts": {"commits": sum(r["commitsTotal"] for r in desc["repos"]), "merged": sum(r["merged"] for r in desc["repos"]),
                       "pushed": sum(r["pushed"] for r in desc["repos"]), "uncommitted": facts["uncommitted"]}}
    return item, worktree_md(desc, row, facts, gone, on_card, extra, tips)


def worktree_line(item, title=""):
    """One worktree on a batch card, as an item: task, title, job, branch, its commits in words, what deleting loses;
    the person's earlier words on it as items under it."""
    tail = verdict_tail(item["verdict"]) if isinstance(item.get("verdict"), dict) else ""
    if item.get("kind") in EXTRA_KINDS:
        return cut(clean(item.get("line")), BATCH_LINE * 2) + cut(tail, BATCH_LINE)
    c = item.get("counts") or {}
    n = c.get("commits", 0)
    named = "" if item.get("main") and item.get("job") == "main" else ", job " + cut(clean(item.get("job")), 40)
    line = '- {} "{}"{}: branch {}, {}{}'.format(
        clean(item.get("task")), cut(clean(title), 60), named, cut(clean(item.get("branch") or "?"), 60),
        "{} commit{}, ".format(n, "" if n == 1 else "s") if n else "", merged_pushed(n, c.get("merged", 0), c.get("pushed", 0)))
    lines = [cut(line, BATCH_LINE) + cut(tail, BATCH_LINE)]
    for h in item.get("held") or []:  # the person's earlier words on this worktree, each hold on its own line
        said = ["{!r}".format(clean(h["answer"]))] if h.get("answer") is not None else []
        if h.get("note"):
            said.append('note "{}"'.format(clean(h["note"])))
        lines.append("  - " + cut("You said before, on card {}: {}".format(clean(h.get("card")), ", ".join(said)), HELD_LINE))
    return "\n".join(lines)


def worktrees_card_text(items, total, titles=None):
    """(shown, context) of a batch card: the first items that fit BATCH_MAX and BATCH_CONTEXT_MAX, grouped by whether
    deleting loses something; `total` candidates in all, the rest named as waiting. titles: {task: title}."""
    titles = titles or {}

    def text(shown):
        n, more = len(shown), total - len(shown)
        kept = [i for i in shown if i["lossless"]]
        spare = [i for i in shown if not i["lossless"] and expendable(i)]
        lossy = [i for i in shown if not i["lossless"] and not expendable(i)]
        others = len(spare) + len(lossy)
        said = ("Nothing would be lost." if not others else
                "Only job scratch of finished tasks would be lost." if not lossy else
                "Each would lose what its line says." if not kept else
                "The other would lose what its line says." if others == 1 else
                "The {} others would lose what their lines say.".format(others))
        lines = [pa.PENDING, "", said, "{} worktrees whose tasks are finished.".format(n)]
        for head, group in (("Nothing is lost if you delete these ({}):", kept),
                            ("Deleting these loses only job scratch of finished tasks ({}):", spare),
                            ("Deleting these loses something ({}):", lossy)):
            if group:
                lines += ["", head.format(len(group))] + [worktree_line(i, titles.get(i.get("task"), "")) for i in group]
        if more:
            lines += ["", "… and {} more wait for the next card, once this one is answered.".format(more)]
        lines += ["", "Deleting removes each folder; a branch goes only when all its commits are merged and pushed. "
                      "Files git ignores are not counted.", "", "Details: WORKTREE*.md in each task's evidence folder."]
        if extra_footer(shown):
            lines += ["", extra_footer(shown)]
        return "\n".join(lines)
    shown = list(items[:BATCH_MAX])
    while len(shown) > 2 and len(text(shown)) > BATCH_CONTEXT_MAX:
        shown.pop()
    return shown, text(shown)


def expendable(item):
    """Whether a batch item loses only what may go (its verdict's expendable), with nothing it cannot read."""
    v = item.get("verdict")
    return isinstance(v, dict) and bool(v.get("expendable")) and not v.get("unknown")


def batch_options(shown):
    n = len(shown)
    k = sum(1 for i in shown if i["lossless"])
    m = n - k
    options = []
    if k and m:
        options.append({"label": "Delete the {} where nothing is lost".format(k), "scope": "lossless",
                        "detail": "The {} where nothing is lost are deleted. The {} that lose something stay; the next card "
                                  "asks about them again.".format(k, m)})
    options.append({"label": "Delete all {}".format(n), "scope": "all",
                    "detail": "Every worktree listed is deleted{}.".format(
                        ", including the {} that lose something: what their lines say would be lost is gone".format(m)
                        if m else "")})
    options.append({"label": "Keep all {}".format(n), "scope": "keep",
                    "detail": "They all stay. None of them is asked about again."})
    return options


def open_worktrees_card(directory, candidates, profile, old=None, listing=None):
    """Writes one batch card for two or more candidates (R1-R3, R10): their items in task order, then job; the open
    single cards of the ones on it are withdrawn (moved to it, R8). old: the batch card it replaces (carried)."""
    ordered = sorted(candidates, key=lambda c: (task_key(c["owner"][0]), str(c["owner"][1])))
    cid = pa.new_card_id(directory)
    if listing is not None:
        listing.add(cid)
    built = [(c["item"], None) if c.get("item") else worktree_item(directory, c, profile, cid) for c in ordered[:BATCH_MAX]]
    holds = worktree_holds(directory, listing)
    for (item, _text), c in zip(built, ordered):
        item["held"] = item_held(holds, c["row"])  # every hold's words, under the worktree they hold (round 6)
    shown, context = worktrees_card_text([b[0] for b in built], len(ordered),
                                         {c["owner"][0]: c["row"]["titles"].get(c["owner"][0], "") for c in ordered})
    for (item, text_), c in zip(built[:len(shown)], ordered):
        if text_ is None:
            continue
        try:
            pa.write_text(os.path.join(directory, "evidence", item["task"], item["md"]), text_)
        except OSError:
            pass
    options = batch_options(shown)
    n = len(shown)
    path = pa.card_file(directory, cid)
    # The person's standing words on any worktree on it, from the store, whichever card they were given on (round 5).
    carry = held_carry(holds, [c["row"] for c in ordered[:n]]) or carried(old)
    pa.write_card(directory, path, dict(carry, **{
        "id": cid, "kind": "worktrees", "task": None, "question": "Delete {} worktrees whose jobs are over?".format(n),
        "context": context, "options": options, "recommendation": None, "status": "open", "answer": None,
        "note": None, "items": shown, "more": len(ordered) - n, "created": pa.now(), "answered": None}))
    for c in ordered[:n]:
        if c.get("single"):
            scid, spath, scard = c["single"]
            withdraw_card(directory, spath, scard, c["owner"][0], "moved to card " + cid)
    more = len(ordered) - n
    print("opened card {} ({} worktrees{})".format(pa.card_name(directory, cid), n, "; {} more wait for the next card".format(more) if more else ""))
    print(pa.reference_line("worktrees.md"))
    return cid


def withdraw_batch(directory, cid, card, why, by="pa-worktree check"):
    card.update(status="withdrawn", answer=None, note="Withdrawn by {}: {}".format(by, why), answered=pa.now(),
                answeredBy=by + ": withdrawn")
    pa.write_card(directory, pa.card_file(directory, cid), card)
    append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": None,
                               "why": "withdrew card {}: {}".format(cid, why)})
    print("withdrew card {}: {}".format(pa.card_name(directory, cid), why))


def who(owner):
    task, job, main = owner
    return clean(task) if main and job == "main" else "{} {}".format(clean(task), clean(job))


def item_who(item):
    return who((item.get("task"), item.get("job"), bool(item.get("main"))))


def finish_candidates(directory, candidates, leaving, profile, open_cards, listing=None):
    """pa-worktree check, after its loop: the candidates on one card (R1, R8, R9, R10). An open batch card stays while
    its worktrees are the candidates (new ones wait when it is full); else it is withdrawn and one card is opened for all
    of them, a single card when only one is left."""
    old = None
    for cid, card in sorted(worktrees_cards(directory, listing).items(), key=lambda x: task_key(x[0])):
        if card.get("status") != "open":
            continue
        keys = {(c["row"]["path"], c["row"]["facts"].get("branch") or None) for c in candidates}
        left = [(i, leaving.get(os.path.realpath(i.get("path") or "")) or "no longer a candidate") for i in card["items"]
                if (os.path.realpath(i.get("path") or ""), i.get("branch")) not in keys]
        joined = [c for c in candidates if not (c.get("view") and c["view"]["batch"] == cid)]
        if not left and (not joined or card.get("more")):
            print("card {} is open ({} worktrees)".format(pa.card_name(directory, cid), len(card["items"])))
            for c in joined:
                print("{}: candidate; waits for the next card, once card {} is answered".format(c["owner"][0], pa.card_name(directory, cid)))
            return
        why = "the worktrees changed: " + ", ".join(["+ " + who(c["owner"]) for c in joined] +
                                                   ["- {} ({})".format(item_who(i), w) for i, w in left])
        if not open_cards:
            print("card {} is open, but {}; --open-cards withdraws it and opens it again".format(pa.card_name(directory, cid), why))
            return
        withdraw_batch(directory, cid, card, why)
        old = card
    if not candidates:
        return
    if len(candidates) == 1:
        c = candidates[0]
        task = c["owner"][0]
        if c.get("single"):
            print("{}: card {} is open".format(task, pa.card_name(directory, c["single"][0])))
        elif not open_cards:
            print(c["line"] + "; --open-cards asks the person")
        elif c.get("item"):
            open_extra_card(directory, c, listing)
        else:
            open_worktree_card(directory, c["row"], c["row"]["facts"], profile, c["owner"], c["rule"], c["gone"], c.get("desc"),
                               cid=c.get("again"), listing=listing)
        return
    if not open_cards:
        for c in candidates:
            print("{}; --open-cards puts it on one card with the other {}".format(
                c["line"] if not c.get("single") else "{}: card {} is open".format(c["owner"][0], c["single"][0]), len(candidates) - 1))
        return
    open_worktrees_card(directory, candidates, profile, old, listing)


# ---- worktrees no task records (t-020 J4, spec R4, R5) ---------------------------------------------
# Found only under the scanned `worktrees` folders, listed once on a card d-wt-unrecorded-<n>, never deleted.

UNRECORDED_CAP = 20  # worktrees described and listed on one card; the rest go on the next one
UNRECORDED = pa.UNRECORDED_CARD


def scan_folders(agent, rows):
    """The folders pa-worktree check looks in for worktrees no task records: <project>/worktrees (project from
    agent.json), and for each recorded worktree its nearest ancestor named `worktrees`, at any depth (how a workspace's
    own worktrees folder comes in, also from a package path inside one, t-131). Realpaths of existing folders, the
    project's first, no repeats."""
    found = []
    project = agent.get("project") if isinstance(agent.get("project"), str) and agent.get("project").strip() else None
    if project:
        found.append(os.path.join(os.path.expanduser(project), "worktrees"))
    for row in sorted(rows.values(), key=lambda r: r["path"]):
        for path in (row.get("given") or row["path"], row["path"]):
            folder = os.path.dirname(os.path.normpath(os.path.expanduser(str(path))))
            while folder and folder != os.path.dirname(folder):
                if os.path.basename(folder) == "worktrees":
                    found.append(folder)
                    break
                folder = os.path.dirname(folder)
    out = []
    for folder in found:
        real = os.path.realpath(folder)
        if os.path.isdir(real) and real not in out:
            out.append(real)
    return out


def recorded_paths(directory, agent):
    """(paths, unreadable): every worktree path any task records (removed entries too, archived tasks too) in this space
    and in every space under pa.ROOT/spaces whose agent.json names the same project folder; unreadable: [(space, why)]
    for a same-project space whose ledger or ledger archive cannot be read, or whose agent.json is there but cannot be
    read (t-131: it may be on this project), as [(space, why, "ledger" | "ledger-archive.json" | "agent.json")] (D5:
    then nothing is listed as unrecorded)."""
    folders, unreadable = project_folders(directory, agent)
    paths = set()
    for folder in folders:
        try:
            ledger = pa.read_json(os.path.join(folder, "ledger.json"), {}) or {}
            tasks = ledger.get("tasks") or [] if isinstance(ledger, dict) else None
            if not isinstance(tasks, list):
                raise ValueError("no task list")
        except (OSError, ValueError) as e:
            unreadable.append((os.path.basename(folder), clean(e)[:200], "ledger"))
            continue
        _archived, problem = pa.read_ledger_archive(folder)
        if problem:  # an archived task's removed worktrees are recorded too: unreadable fails closed, as the ledger
            unreadable.append((os.path.basename(folder), clean(problem)[:200], pa.LEDGER_ARCHIVE))
            continue
        for task in pa.all_tasks(folder, tasks):
            if not isinstance(task, dict):
                continue
            paths.update(t["path"] for t in pa.task_worktrees(task))
            entries = task.get("worktrees") if isinstance(task.get("worktrees"), list) else []
            paths.update(os.path.realpath(os.path.expanduser(e["path"])) for e in entries
                         if isinstance(e, dict) and isinstance(e.get("path"), str) and e["path"].strip())
    return sorted(paths), unreadable


def project_folders(directory, agent):
    """(folders, unreadable): this space's folder and every space under pa.ROOT/spaces whose agent.json names the same
    project folder; unreadable as recorded_paths gives it, for an agent.json that cannot be read."""
    project = agent.get("project") if isinstance(agent.get("project"), str) and agent.get("project").strip() else None
    project = os.path.realpath(os.path.expanduser(project)) if project else None
    folders, unreadable = [directory], []
    root = os.path.join(pa.ROOT, "spaces")
    if project:
        for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            folder = os.path.join(root, name)
            if os.path.realpath(folder) == os.path.realpath(directory):
                continue
            if not os.path.lexists(os.path.join(folder, "agent.json")):
                continue  # not a space
            try:
                other = pa.read_json(os.path.join(folder, "agent.json"))
                if not isinstance(other, dict):
                    raise ValueError("not a JSON object")
            except (OSError, ValueError) as e:
                unreadable.append((name, clean(e)[:200], "agent.json"))
                continue
            theirs = other.get("project")
            if isinstance(theirs, str) and theirs.strip() and os.path.realpath(os.path.expanduser(theirs)) == project:
                folders.append(folder)
    return folders, unreadable


def guess_task(name, ids):
    """The task a worktree's folder name seems to belong to: its leading t-<digits><letter> if that is a task id of
    this ledger, else its leading t-<digits> if that is one, else None (then it is taken as the person's, R5)."""
    for pattern in (r"t-\d+[a-z]?", r"t-\d+"):
        m = re.match(pattern, name)
        if m and m.group() in ids:
            return m.group()
    return None


def unrecorded_cards(directory):
    """{card id: card} of every d-wt-unrecorded-<n> card, in decisions/ and in decisions-archive/ (t-054)."""
    cards = {}
    for sub in (pa.ARCHIVE, "decisions"):  # decisions/ last: it wins over an archived copy
        folder = os.path.join(directory, sub)
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            legacy = re.fullmatch(re.escape(UNRECORDED) + r"[0-9]+\.json", name)
            if legacy or (name.endswith(".json") and is_new_id(name[:-len(".json")])):
                card = pa.read_json_safe(os.path.join(folder, name))
                if isinstance(card, dict) and (legacy or card.get("kind") == "unrecorded-worktrees"):
                    cards[name[:-len(".json")]] = card
    return cards


def looks_tree(path, profile):
    """Whether a folder looks like a worktree without asking git (t-131: the person's own are never probed): a `.git`
    file (a linked git worktree) or the profile's worktree marker."""
    marker = ((profile or {}).get("worktree") or {}).get("marker")
    return os.path.isfile(os.path.join(path, ".git")) or bool(marker and os.path.exists(os.path.join(path, marker)))


def scan_unrecorded(directory, agent, profile, ledger, rows, cards=None):
    """What is under the scanned folders that no task records. {"items": [...], "more": [...], "empty": {folder: n},
    "persons": {folder: n}, "unreadable": [(space, why, what)], "folders": [...]}. A folder's child counts when it is a
    worktree (worktree_facts: a linked git worktree or the profile's kind; never a main checkout), or for a container,
    each direct child that is one; an empty child folder is counted in "empty"; anything else (and every symlink) is
    passed over. A child whose name guesses no task of this ledger is the person's: counted by looks_tree only, never
    probed with git or the profile's script (t-131). Recorded: a recorded path equals it, lies inside it, or holds it
    from inside the scanned folder (a task that records the project folder hides nothing, t-131). Paths on an answered
    d-wt-unrecorded card are left out. Items carry path, guess and job only; describe_unrecorded adds the rest for a card
    (t-131: only when one is written). The first UNRECORDED_CAP are "items", the rest "more". cards: unrecorded_cards'."""
    folders = scan_folders(agent, rows)
    recorded, unreadable = recorded_paths(directory, agent)
    ids = {t.get("id") for t in ledger.get("tasks") or [] if isinstance(t, dict) and isinstance(t.get("id"), str)}
    answered = set()
    for card in (unrecorded_cards(directory) if cards is None else cards).values():
        if card.get("status") == "answered":
            answered.update(os.path.realpath(p) for p in card.get("paths") or [] if isinstance(p, str))
    out = {"items": [], "more": [], "empty": {}, "persons": {}, "unreadable": unreadable, "folders": folders}
    found = []
    for folder in folders:
        def known(real):
            return real in answered or any(inside(r, real) or (inside(real, r) and r != folder and inside(r, folder)) for r in recorded)
        for name in sorted(os.listdir(folder)):
            child = os.path.join(folder, name)
            if os.path.islink(child) or not os.path.isdir(child):
                continue
            guess = guess_task(name, ids)
            if guess is None:  # the person's: counted, never probed
                try:
                    inner = sorted(os.listdir(child))
                except OSError:
                    continue
                if not inner:
                    out["empty"][folder] = out["empty"].get(folder, 0) + 1
                    continue
                trees = [child] if looks_tree(child, profile) else [
                    os.path.join(child, sub) for sub in inner if not os.path.islink(os.path.join(child, sub))
                    and os.path.isdir(os.path.join(child, sub)) and looks_tree(os.path.join(child, sub), profile)]
                n = sum(1 for t in trees if not known(os.path.realpath(t)))
                if n:
                    out["persons"][folder] = out["persons"].get(folder, 0) + n
                continue
            facts = worktree_facts(child, profile)
            if facts is not None:
                trees = [] if facts.get("main") else [(child, facts)]
            else:
                trees = []
                try:
                    inner = sorted(os.listdir(child))
                except OSError:
                    continue
                if not inner:
                    out["empty"][folder] = out["empty"].get(folder, 0) + 1
                    continue
                for sub in inner:
                    path = os.path.join(child, sub)
                    if os.path.islink(path) or not os.path.isdir(path):
                        continue
                    sub_facts = worktree_facts(path, profile)
                    if sub_facts is not None and not sub_facts.get("main"):
                        trees.append((path, sub_facts))
            for path, facts_ in trees:
                real = os.path.realpath(path)
                if known(real):
                    continue
                found.append({"folder": folder, "name": name, "path": real, "facts": facts_, "guess": guess,
                              "job": pa.legacy_job(guess, path)})
    if unreadable:
        return out  # D5: another space's work is never listed as unrecorded
    out["items"], out["more"] = found[:UNRECORDED_CAP], found[UNRECORDED_CAP:]
    return out


def describe_unrecorded(scan, agent, profile):
    """The card's lines for scan["items"]: kind, branch, commits, merged, pushed, uncommitted and the terminals in each
    (git calls: only for a card about to be written, t-131)."""
    live = pa.live_terminals() or {}
    items = []
    for f in scan["items"]:
        facts_ = f["facts"]
        try:
            desc = describe_worktree({"path": f["path"], "tasks": [], "titles": {}, "states": {}}, facts_, profile)
        except Exception as e:  # noqa: BLE001 - describing never stops the scan
            desc = {"repos": [], "kind": facts_.get("kind") or "git worktree", "error": clean(e)[:200]}
        repos = desc.get("repos") or []
        items.append({
            "folder": f["folder"], "name": f["name"], "path": f["path"], "kind": clean(desc.get("kind") or facts_.get("kind") or "git worktree"),
            "branch": clean(facts_.get("branch") or (repos[0]["branch"] if repos else None) or "?"),
            "commits": sum(r["commitsTotal"] for r in repos), "merged": sum(r["merged"] for r in repos),
            "pushed": sum(r["pushed"] for r in repos), "uncommitted": facts_.get("uncommitted"),
            "terminals": sorted(a for a, info in live.items() if a != agent.get("terminal") and (
                inside(info.get("cwd"), f["path"]) or inside((info.get("foreground") or {}).get("cwd"), f["path"]))),
            "guess": f["guess"], "job": f["job"]})
    return dict(scan, items=items)


def unrecorded_card(card_id, scan, old=None):
    """The card that lists the worktrees no task records: Record as guessed or Leave them alone; no Delete option and no
    `worktree` field, so neither pa-worktree remove nor the panel's worktree path can take it (AC4.2)."""
    items = scan["items"]
    lines = ["These worktree folders belong to no task the agent knows of. Nothing on this card deletes anything.", ""]
    for i in items:
        n = i["commits"]
        lines.append("- {}: branch {}, {}{}, {}; looks like {}, job {}".format(
            clean(i["path"]), i["branch"], "{} commit{} ".format(n, "" if n == 1 else "s") if n else "",
            "({})".format(merged_pushed(n, i["merged"], i["pushed"])) if n else "no commits",
            "uncommitted files unknown" if i["uncommitted"] is None else "{} uncommitted".format(i["uncommitted"]) if i["uncommitted"]
            else "nothing uncommitted", clean(i["guess"]), clean(i["job"])))
    if scan["more"]:
        lines.append("- … and {} more (more than {}; listed on the next card)".format(len(scan["more"]), UNRECORDED_CAP))
    lines.append("")
    first = clean(items[0]["name"])
    lines.append('In the note you can say per folder: "{0}: {1}" or "{0}: leave".'.format(first, clean(items[0]["guess"])))
    card = {"id": card_id, "task": None, "kind": "unrecorded-worktrees", "paths": [i["path"] for i in items],
            "items": [{k: i[k] for k in ("path", "kind", "branch", "commits", "merged", "pushed", "uncommitted", "terminals", "guess", "job")}
                      for i in items],
            "question": "Record these worktrees no task records under the tasks they seem to belong to?",
            "context": "\n".join(lines),
            "options": [{"label": "Record as guessed", "detail": "Add each to its guessed task's worktrees with that job; it then gets its own "
                                                                 "Delete/Keep card when its job is over."},
                        {"label": "Leave them alone", "detail": "Record nothing; these are not listed again."}],
            "recommendation": "Record as guessed", "status": "open", "answer": None, "note": None,
            "created": (old or {}).get("created") or pa.now(), "answered": None}
    if old:
        card["updated"] = pa.now()
    return card


def check_unrecorded(directory, agent, profile, rows, open_cards):
    """pa-worktree check's part for worktrees no task records (R4, R5): lines always; the card only with --open-cards.
    At most one open card: updated in place when the set changes, withdrawn when nothing is left."""
    ledger = pa.read_json(os.path.join(directory, "ledger.json"), {}) or {}
    cards = unrecorded_cards(directory)
    scan = scan_unrecorded(directory, agent, profile, ledger, rows, cards)
    for space, why, what in scan["unreadable"]:
        print("could not read the {} of space {} ({}); no worktree is listed as unrecorded until it can be read".format(what, clean(space), why))
    for folder in scan["folders"]:
        if scan["empty"].get(folder):
            print("{} empty folders under {} (left by earlier removals)".format(scan["empty"][folder], clean(folder)))
        if scan["persons"].get(folder):
            print("{} worktrees under {} not named after a task of this ledger: left alone, not listed".format(scan["persons"][folder], clean(folder)))
    if scan["unreadable"]:
        return
    number = lambda cid: (0, int(cid[len(UNRECORDED):])) if cid.startswith(UNRECORDED) else (1, int(cid[1:]))
    is_open = sorted((cid for cid, c in cards.items() if c.get("status") == "open"), key=number)
    cid = is_open[0] if is_open else None
    old = cards.get(cid) if cid else None
    listed = scan["items"] + scan["more"]
    if not open_cards:
        on_card = set((old or {}).get("paths") or [])
        for i in listed:
            print("unrecorded: {} (guess {}, job {}); {}".format(clean(i["path"]), clean(i["guess"]), clean(i["job"]),
                  "on card " + cid if i["path"] in on_card else "--open-cards lists it on a card"))
        if old and sorted(old.get("paths") or []) != sorted(i["path"] for i in scan["items"]):
            print("card {} is open, but the worktrees no task records changed; --open-cards {}".format(
                pa.card_name(directory, cid), "updates it" if scan["items"] else "withdraws it"))
        return
    if not scan["items"]:
        if old:
            path = pa.card_file(directory, cid)
            why = "no unrecorded worktree is left"
            old.update(status="withdrawn", answer=None, note="Withdrawn by pa-worktree check: " + why, answered=pa.now(),
                       answeredBy="pa-worktree check: withdrawn")
            pa.write_card(directory, path, old)
            append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": None,
                                       "why": "withdrew card {}: {}".format(cid, why)})
            print("withdrew card {}: {}".format(pa.card_name(directory, cid), why))
        return
    n = len(scan["items"])
    count = "{} worktree{} no task records".format(n, "" if n == 1 else "s")
    if old and sorted(old.get("paths") or []) == sorted(i["path"] for i in scan["items"]):
        print("card {} is open ({})".format(pa.card_name(directory, cid), count))
        return
    if not old:
        cid = pa.new_card_id(directory)
    pa.write_card(directory, pa.card_file(directory, cid), unrecorded_card(cid, describe_unrecorded(scan, agent, profile), old))
    print("{} card {} ({})".format("updated" if old else "opened", pa.card_name(directory, cid), count))
    print(pa.reference_line("worktrees.md"))


def cmd_worktree(args):
    record = find_task(os.getcwd())
    space = pa.local_id(args.space or (record or {}).get("space") or space_from_terminal() or "")
    if not space:
        raise pa.Problem("pass --space <id>, or run this from the Project Agent's terminal")
    directory, agent, profile = load_context(space)
    rows = worktree_state(directory, agent, profile)
    entries = ledger_tasks(directory)
    listing = card_listing(directory)  # both card folders, listed once per run (t-131)
    if args.action == "check":
        renamed = withdraw_tool_recommended(directory, args.open_cards, listing)
        candidates, leaving = [], {}  # t-168: every candidate goes on one card after the loop; why an open item left it
        for row in rows.values():
            owner = card_owner(row)
            task, job, main = owner
            facts = row["facts"]
            # The worktree's own card only (t-073): one for another path, an earlier worktree here or another branch never counts.
            cid, path, card = card_for(directory, row, task, entries.get(task), listing)
            again = None
            if card and card.get("status") == "withdrawn":
                # asked again under its id once its job is over or every task is done or parked; a batch item under the
                # worktree's own withdrawn single card, if it has one
                again = own_withdrawn_single(directory, row, task, entries.get(task), listing) if card.get("batch") \
                    else None if cid in renamed else cid
                card = None
            fates = [w["fate"] for w in row["workers"]]
            still = tasks_still(row)
            mismatch = card and card_mismatch(row, card, card.get("status") == "answered")
            gone = ", ".join("{} ({})".format(clean(w["name"] or w["address"]), w["fate"]) for w in row["workers"]) or "no workers recorded"
            cand = {"row": row, "owner": owner, "gone": gone, "again": again, "single": None, "view": None, "desc": None}
            if card and card.get("batch") and card.get("status") == "open":
                why, rule, desc = candidate_why(row, profile, owner, card)
                if why:
                    leaving[row["path"]] = why
                    print("{}: on card {}, but {}".format(task, pa.card_name(directory, card["id"]), why))
                else:
                    candidates.append(dict(cand, rule=rule, desc=desc, view=card))
                continue
            if not facts:
                print("{}: gone or not a git worktree ({})".format(task, row["path"]))
            elif facts.get("unreadable"):
                print("{}: could not read {} ({}); asked once it can be read".format(task, row["path"], facts["unreadable"]))
            elif facts.get("main"):
                print("{}: {} is the project's main checkout; never removed".format(task, row["path"]))
            elif row["keep"]:
                print("{}: kept (keepWorktree is set)".format(task))
            elif not main and not in_worktrees_folder(row["path"], profile):
                print("{}: {} is not under a worktrees folder; not offered".format(task, row["path"]))
            elif card and card.get("status") == "answered" and pa.is_other(card):
                # The person's own words: never read as Delete or Keep, and nothing is opened.
                print("{}: card {} answered Other (\"{}\"): nothing is removed; not asked again unless the card is withdrawn".format(
                      task, pa.card_name(directory, card["id"]), cut(clean(card.get("note")), 200)))
            elif card and card.get("status") == "answered":
                delete = str(card.get("answer", "")).lower().startswith("delete")
                if card.get("batch") and str(card.get("note") or "").strip():  # Delete or Keep all with a note (R7)
                    print("{}: card {} answered {!r} with a note: run `{}`; it removes nothing, withdraws the card, and you ask "
                          "the person to say \"keep tNN\" for any to keep".format(task, pa.card_name(directory, card["id"]), card.get("answer"), remove_for(directory, card, owner)))
                elif delete and under_rule_b(row, card) and not mismatch:
                    print("{}: card {} answered {!r}: run `{}`; it re-checks".format(task, pa.card_name(directory, card["id"]), card.get("answer"), remove_for(directory, card, owner)))
                elif delete and still:
                    print("{}: card {} answered {!r}, but tasks still {}; pa-worktree remove refuses until every task using it is "
                          "done or parked".format(task, pa.card_name(directory, card["id"]), card.get("answer"), still))
                elif delete and mismatch:
                    print("{}: card {} answered {!r}, but {}; pa-worktree remove refuses it and withdraws it, and the next "
                          "--open-cards asks again".format(task, pa.card_name(directory, card["id"]), card.get("answer"), mismatch))
                else:
                    print("{}: card {} answered {!r}{}".format(task, pa.card_name(directory, card["id"]), card.get("answer"),
                          ": run `{}`".format(remove_for(directory, card, owner)) if delete else ": kept, not asked again"))
            elif card and under_rule_b(row, card) and not mismatch:
                over, why, desc = job_over(row, facts, profile)
                if over:
                    candidates.append(dict(cand, rule="b", desc=desc, single=(cid, path, card)))
                elif not args.open_cards:
                    print("{}: card {} is open, but the job is no longer over ({}); --open-cards withdraws it".format(task, pa.card_name(directory, card["id"]), why))
                else:
                    withdraw_card(directory, path, card, task, "the job is no longer over: " + why)
            elif card and still and not args.open_cards:
                print("{}: card {} is open, but tasks still {}; --open-cards withdraws it".format(task, pa.card_name(directory, card["id"]), still))
            elif card and still:
                # A task was reopened after the card opened: the question no longer stands.
                withdraw_card(directory, path, card, task,
                              "tasks still {}; it is asked again once every task using the worktree is done or parked".format(still))
            elif card and mismatch and not args.open_cards:
                print("{}: card {} is open, but {}; --open-cards withdraws it".format(task, pa.card_name(directory, card["id"]), mismatch))
            elif card and mismatch:
                withdraw_card(directory, path, card, task, mismatch)
            elif card:
                candidates.append(dict(cand, rule=card.get("rule") or ("b" if still else "a"), single=(cid, path, card)))
            elif still and not under_rule_b(row):
                print("{}: tasks still {}; asked once every task using it is done or parked; rule (b) is only for a worktree "
                      "one task records".format(task, still))
            elif still:
                over, why, desc = job_over(row, facts, profile)
                if not over:
                    print("{}: tasks still {}; asked once every task using it is done or parked; job {} not over yet ({})".format(
                        task, still, clean(job), why))
                else:
                    candidates.append(dict(cand, rule="b", desc=desc,
                                           line="{}: candidate, job {} is over (every commit merged)".format(task, clean(job))))
            elif "live" in fates:
                print("{}: in use by {}".format(task, ", ".join(w["address"] for w in row["workers"] if w["fate"] == "live")))
            elif row["others"]:
                print("{}: another terminal is working in it ({})".format(task, ", ".join(row["others"])))
            else:
                # Every task is done or parked and nothing runs inside: a candidate, however its workers ended.
                candidates.append(dict(cand, rule="a", line="{}: candidate, every task done or parked ({})".format(task, gone)))
        extra, gone_extra = extra_candidates(directory, agent, profile, space, args.open_cards, listing)
        candidates += extra
        leaving.update(gone_extra)
        finish_candidates(directory, candidates, leaving, profile, args.open_cards, listing)
        withdraw_stale(directory, rows, entries, args.open_cards, listing)
        try:
            for line in disk_warning():
                print(line)
        except Exception as e:  # noqa: BLE001 - the disk check never stops the worktree check
            print("disk: not read ({})".format(clean(e)[:200]))
        if not rows:
            print("No task in the ledger has a worktree.")
        check_unrecorded(directory, agent, profile, rows, args.open_cards)
        say_waiting(directory, listing)
        return
    if args.action == "reviewed":
        return cmd_reviewed(directory, profile, args)
    if args.action == "unmerged":
        return cmd_unmerged(directory, agent, profile)
    # remove: only what an answered card allows, re-checked now.
    if getattr(args, "card", None):
        return remove_card(directory, agent, profile, pa.card_by_word(directory, args.card))
    if getattr(args, "standing", None):
        return remove_standing(directory, space, agent, profile)
    row = pick_row(rows, args.task, args.job)
    owner = card_owner(row)
    task, job, main = owner
    _cid, path, card = card_for(directory, row, task, entries.get(task), listing)
    card = card or {}
    if card.get("batch"):
        raise pa.Problem("{} is on card {} ({}); run `pa-worktree remove --card {}`: it removes each worktree on it through "
                         "these checks. Nothing was removed".format(row["path"], pa.card_name(directory, card["id"]), card.get("status"), pa.card_name(directory, card["id"])))
    if card.get("status") != "answered":
        refuse_others(directory, row, task, entries.get(task), listing)
    if card.get("status") == "answered" and pa.is_other(card):
        raise pa.Problem('card {id} was answered Other, in the person\'s own words: "{words}". pa-worktree removes nothing on it. '
                         'Act on their words; if they ask for the worktree to go, withdraw the card (pa-decide {id} --withdraw '
                         '--why "<reason>") and the next pa-worktree check --open-cards asks again.'.format(
                             id=pa.card_name(directory, card.get("id")), words=cut(clean(card.get("note")), 200)))
    if card.get("status") != "answered" or not str(card.get("answer", "")).lower().startswith("delete"):
        raise pa.Problem("no answered \"Delete\" decision card for this worktree (run `pa-worktree check --open-cards`; the person answers it)")
    if os.path.realpath(card.get("worktree") or "") != row["path"]:
        raise pa.Problem("the card is for {}, not {}".format(card.get("worktree"), row["path"]))
    remove_one(directory, row, card, path, owner, profile)
    return 0


class RemoveFailed(pa.Problem):
    """The removal itself failed (git or the profile's script refused): not a check that stopped it."""


def remove_one(directory, row, card, path, owner, profile):
    """Removes one worktree on its answered Delete card (a single card, or a batch item's view), after every check made
    again now; raises pa.Problem (RemoveFailed when the removal itself failed) and removes nothing on a failed check.
    True when removed, None when it was already gone. path: the card's file."""
    task, job, main = owner
    facts = row["facts"]
    if not facts:
        print("Already gone: " + row["path"])
        return None
    if facts.get("unreadable"):
        raise pa.Problem("could not read {} ({}); nothing was removed".format(row["path"], facts["unreadable"]))
    if facts.get("main"):
        raise pa.Problem("{} is the project's main checkout; it is never removed".format(row["path"]))
    if row["keep"]:
        raise pa.Problem("keepWorktree is set on the task")
    if not main and not in_worktrees_folder(row["path"], profile):
        raise pa.Problem("{} is not under a worktrees folder; nothing was removed".format(row["path"]))
    still = tasks_still(row)
    if still and not under_rule_b(row, card):
        raise pa.Problem("tasks still {}; a worktree is removed only once every task using it is done or parked. Nothing was removed".format(still))
    if still:
        over, why, _desc = job_over(row, facts, profile)
        if not over:
            raise pa.Problem("tasks still {} and job {} is not over ({}); nothing was removed".format(still, clean(job), why))
    busy = [w["address"] for w in row["workers"] if w["fate"] == "live"] + row["others"]
    if busy:
        raise pa.Problem("still in use by {}; nothing was removed".format(", ".join(busy)))
    mismatch = card_mismatch(row, card, True)
    if mismatch:
        # The person answered for other tasks than the ones the worktree belongs to now: ask again with a fresh card.
        withdraw_answered(directory, path, card, task, "the card no longer stands: " + mismatch)
        raise pa.Problem(mismatch + "; the card is withdrawn and the next `pa-worktree check --open-cards` asks again. Nothing was removed")
    snapshot = card.get("snapshot") or {}
    changed = None
    if facts["uncommitted"] > snapshot.get("uncommitted", 0):
        changed = "there are more uncommitted files now ({}) than when the person answered ({})".format(
            facts["uncommitted"], snapshot.get("uncommitted", 0))
    elif facts.get("removesBranches") and facts["unpushed"] > snapshot.get("unpushed", 0):
        changed = "there are more unpushed commits now ({}) than when the person answered ({})".format(
            facts["unpushed"], snapshot.get("unpushed", 0))
    else:
        changed = changed_since_card(snapshot)
    if changed:
        # The person answered about a worktree that is no longer the same: ask again with a fresh card.
        withdraw_answered(directory, path, card, task, "the worktree changed since the person answered {!r}: {}".format(card.get("answer"), changed))
        raise pa.Problem(changed + "; the card is withdrawn and the next `pa-worktree check --open-cards` asks again. Nothing was removed")
    try:
        done, more, holder = remove_with_holder(directory, row, profile, facts)
    except pa.Problem as e:
        if not os.path.lexists(row["path"]):  # it failed, but the folder is gone: the ledger must not name it
            spend_card(directory, path, card)
            mark_removed_everywhere(directory, row, "the worktree {} is gone after a failed removal (card {})".format(row["path"], card["id"]))
        raise RemoveFailed(str(e))
    spend_card(directory, path, card)
    print(done + " (card {})".format(pa.card_name(directory, card["id"])))
    for line in more:
        print(line)
    tidy = remove_container(row["given"])
    if tidy:
        print(tidy)
    mark_removed_everywhere(directory, row, "removed the worktree {} (card {}){}{}".format(
        row["path"], card["id"], "; " + done if holder else "", "".join("; " + l.splitlines()[0].rstrip(".") for l in more if l)))
    return True


@contextlib.contextmanager
def worktree_lock(directory):
    """One pa-worktree remove --card or --standing at a time per space (R11): <state>/.worktree.lock, waited for up to
    WORKTREE_LOCK_WAIT seconds; then refused, nothing removed."""
    import fcntl
    with open(os.path.join(directory, WORKTREE_LOCK), "a") as lock:
        deadline = time.monotonic() + WORKTREE_LOCK_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise pa.Problem("another pa-worktree remove is running (it holds {}); nothing was removed. Run it again once "
                                     "that one has ended".format(os.path.join(directory, WORKTREE_LOCK)))
                time.sleep(0.1)
        yield


def refresh_busy(row, agent, profile):
    """Reads a row's facts, its workers' state and the other terminals in it again, right before it is removed (R5)."""
    row["facts"] = worktree_facts(row["path"], profile)
    for w in row["workers"]:
        if pa.hc_get(w.get("address")).get("state") == "live":
            w["fate"] = "live"
    mine = {w["address"] for w in row["workers"]}
    live = pa.live_terminals() or {}
    row["others"] = sorted(a for a, info in live.items() if a not in mine and a != agent.get("terminal") and (
        inside(info.get("cwd"), row["path"]) or inside((info.get("foreground") or {}).get("cwd"), row["path"])))


def answered_batch(directory, cid):
    """(path, card) of an answered batch card that pa-worktree remove --card may act on, or a refusal (R4, R7)."""
    path = pa.card_file(directory, cid) if is_batch_id(cid) or is_new_id(cid) else None
    card = pa.read_json_safe(path) if path else None
    if not isinstance(card, dict) or card.get("kind") != "worktrees" or not isinstance(card.get("items"), list):
        raise pa.Problem("no batch card {}; nothing was removed".format(pa.card_name(directory, cid)))
    if card.get("status") == "open":
        raise pa.Problem("card {} is not answered yet; the person answers it in the panel. Nothing was removed".format(pa.card_name(directory, cid)))
    if card.get("status") != "answered":
        raise pa.Problem("card {} is {}; nothing was removed".format(pa.card_name(directory, cid), card.get("status")))
    if "in conversation" in str(card.get("answeredBy") or ""):
        raise pa.Problem("card {} is answered in the panel only; nothing was removed".format(pa.card_name(directory, cid)))
    if pa.is_other(card):
        raise pa.Problem('card {id} was answered Other, in the person\'s own words: "{words}". pa-worktree removes nothing on it. '
                         'Act on their words; if they ask for the worktrees to go, withdraw the card (pa-decide {id} --withdraw '
                         '--why "<reason>") and the next pa-worktree check --open-cards asks again.'.format(
                             id=pa.card_name(directory, cid), words=cut(clean(card.get("note")), 200)))
    if str(card.get("note") or "").strip():
        # A note is never read: it could name a worktree to keep in any words. Remove nothing and ask again (as d-leftovers).
        words = cut(clean(card["note"]), 200)
        pa.keep_previous(card, card.get("answer"))
        card.update(status="withdrawn", answer=None, answered=pa.now(), answeredBy="pa-worktree remove: withdrawn",
                    note="Withdrawn by pa-worktree remove: it was answered with a note")
        pa.write_card(directory, path, card)
        append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": None,
                                   "why": "withdrew card {}: it was answered with a note ({}); nothing was removed".format(cid, words)})
        raise pa.Problem('card {} has a note, so nothing was removed: "{}". The note is not read. Ask the person to say "keep tNN" '
                         'for each worktree to keep (then set keep on it); the next pa-worktree check --open-cards asks again on '
                         'a new card'.format(pa.card_name(directory, cid), words))
    if answer_scope(card) is None:
        raise pa.Problem("card {} was answered {!r}, which is none of its options; nothing was removed".format(pa.card_name(directory, cid), card.get("answer")))
    return path, card


def remove_card(directory, agent, profile, cid):
    """pa-worktree remove --card <batch id> (R5, R6): each worktree the answer covers, through every check that
    pa-worktree remove <task> makes, read now and again right before each one. One that fails a check is skipped and
    listed (and asked again when it changed); the others are removed. 0 when nothing was skipped or failed this run
    and no holder's branch went with it."""
    with worktree_lock(directory):
        if is_extra_card(directory, cid):
            return remove_extra_single(directory, agent, profile, cid)
        path, card = answered_batch(directory, cid)
        scope = answer_scope(card)
        if scope == "keep":
            print("card {} answered {!r}: nothing is removed; none of them is asked about again".format(pa.card_name(directory, cid), card.get("answer")))
            return 0
        rows = worktree_state(directory, agent, profile)
        entries = ledger_tasks(directory)
        covered = removed = 0
        names, skipped, already, earlier, branch_lost = [], [], [], [], False
        for i in range(len(card["items"])):
            card = pa.read_json(path)
            item = card["items"][i]
            label = item_who(item)
            if scope == "lossless" and not item.get("lossless"):
                continue
            covered += 1
            if item.get("removed"):
                print("{}: already removed ({})".format(label, clean(item["removed"])))
                already.append(label)
                continue
            if item.get("withdrawn"):
                print("{}: skipped earlier ({}); the next card asks about it again".format(label, cut(clean(item["withdrawn"]), 200)))
                earlier.append(label)
                continue
            view = item_view(cid, card, i)
            real = os.path.realpath(os.path.expanduser(str(item.get("path") or "/nonexistent")))

            def skip(why, withdraw=False):
                why = cut(clean(why), 300)
                update_item(directory, view, skipped=why, **({"withdrawn": why} if withdraw else {}))
                skipped.append("{} ({})".format(label, why))
                print("{}: skipped: {}".format(label, why))
            if item.get("kind") in EXTRA_KINDS:
                try:
                    said, lost = remove_extra(directory, agent, profile, view, item)
                except pa.Problem as e:
                    skip(str(e), True)
                    continue
                print(said)
                branch_lost = branch_lost or lost
                update_item(directory, view, removed=pa.now(), skipped=None)
                removed += 1
                names.append(label)
                continue
            spent = card_spent(view, entries.get(item.get("task")))
            if spent:
                skip("the ledger records it removed after the card ({}); a worktree there now gets its own card".format(spent), True)
                continue
            row = rows.get(real)
            if row is None:
                if not os.path.lexists(real):
                    update_item(directory, view, removed=pa.now(), skipped=None)
                    print("{}: already gone: {}".format(label, real))
                    removed += 1
                    names.append(label)
                else:
                    skip("no task records {} now".format(real), True)
                continue
            refresh_busy(row, agent, profile)
            if not row["facts"]:
                update_item(directory, view, removed=pa.now(), skipped=None)
                print("{}: already gone: {}".format(label, real))
                mark_removed_everywhere(directory, row, "the worktree {} is already gone (card {})".format(real, cid))
                removed += 1
                names.append(label)
                continue
            differs = branch_differs(view, row["facts"])
            if differs:
                skip(differs, True)
                continue
            owner = card_owner(row)
            if owner[0] != item.get("task"):
                skip("its card is {}'s now".format(clean(owner[0])), True)
                continue
            try:
                done = remove_one(directory, row, view, path, owner, profile)
            except RemoveFailed as e:
                skip("failed: {}".format(e))
                continue
            except pa.Problem as e:
                skip(str(e))  # remove_one withdrew the item when the person must be asked again
                continue
            if done:
                removed += 1
                names.append(label)
        line = "Removed {} of {} on card {}: {}".format(removed, covered, pa.card_name(directory, cid), ", ".join(names) or "none")
        if already:
            line += "; already removed {}: {}".format(len(already), ", ".join(already))
        if earlier:
            line += "; skipped earlier {}: {}".format(len(earlier), ", ".join(earlier))
        if skipped:
            line += "; skipped {}: {}; the next pa-worktree check --open-cards asks again about the ones that changed".format(
                len(skipped), ", ".join(skipped))
        print(line)
        return 1 if skipped or branch_lost else 0


# ---- deleting clean worktrees on the person's standing permission ---------------------------------
# The person's standing permission in worktree-allow.json (written by their command pa-worktree-allow only) is their
# approval to delete, with no card, the worktrees whose every commit is merged into main and pushed, with nothing
# uncommitted or untracked, no terminal in them and no keep. Only this space's Project Agent runs it. pa_push's
# standing checks are reused; anything unknown refuses.

WORKTREE_ALLOW = "worktree-allow.json"
ALLOW_TOP = ("version", "enabled", "spaces")
ALLOW_ENTRY = ("space", "enabled", "standing", "holders", "note")
_PUSH = [None]


class _Self:
    """pa_hooks as pa_push sees it: every name read from this module's globals when used (so a test's patch counts),
    also when this module was loaded under another name or as __main__."""

    def __getattr__(self, name):
        return globals()[name]


def push_tool():
    """pa_push.py from this file's folder, loaded once with this pa and this module as its pa_hooks (it imports
    pa_hooks at its top; loading it here lazily keeps pa_hooks free of an import cycle)."""
    if _PUSH[0] is None:
        saved = {k: sys.modules.get(k) for k in ("pa", "pa_hooks")}
        sys.modules["pa"], sys.modules["pa_hooks"] = pa, _Self()
        try:
            spec = tool_spec("pa_push")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        _PUSH[0] = module
    return _PUSH[0]


def worktree_allow_path():
    return os.path.join(pa.ROOT, WORKTREE_ALLOW)


def worktree_allow_validate(data):
    """None when data is a valid worktree-allow.json; else why not. All or nothing."""
    if not isinstance(data, dict):
        return "the file must hold a JSON object"
    extra = sorted(set(data) - set(ALLOW_TOP))
    if extra:
        return "unknown key {}".format(", ".join(extra))
    if type(data.get("version")) is not int or data.get("version") != 1:
        return "version must be 1"
    if not isinstance(data.get("enabled"), bool):
        return "enabled must be true or false"
    if not isinstance(data.get("spaces"), list):
        return "spaces must be a list"
    seen = set()
    for i, e in enumerate(data["spaces"]):
        where = "spaces[{}]: ".format(i)
        if not isinstance(e, dict):
            return where + "must be an object"
        extra = sorted(set(e) - set(ALLOW_ENTRY))
        if extra:
            return where + "unknown key {}".format(", ".join(extra))
        if not isinstance(e.get("space"), str) or not pa.ID.fullmatch(e["space"]):
            return where + "space must be a space id (letters, digits, _ and -)"
        if not isinstance(e.get("enabled"), bool):
            return where + "enabled must be true or false"
        if "standing" in e and not push_tool().standing_shape(e["standing"]):
            return where + "standing must be {\"since\": <UTC time>} (pa-worktree-allow standing on)"
        if "holders" in e and e["holders"] is not True:
            return where + "holders must be true, or absent (pa-worktree-allow holders on|off)"
        if "note" in e and (not isinstance(e["note"], str) or len(e["note"]) > 200):
            return where + "note must be a string of at most 200 characters"
        if e["space"] in seen:
            return where + "space {} is listed twice".format(e["space"])
        seen.add(e["space"])
    return None


def worktree_allow_load():
    """(data, problem): (None, None) when there is no file; a problem when it cannot be read or is not valid."""
    try:
        with open(worktree_allow_path(), "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, None
    except OSError as e:
        return None, "cannot read it ({})".format(e.strerror or e)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return None, "not JSON ({})".format(e)
    return data, worktree_allow_validate(data)


def cmd_worktree_allow(args, env=None, ancestors=None):
    """pa-worktree-allow: show (anyone); on, off, standing on|off, holders on|off, migrate: the person's own changes,
    refused in an agent's shell (pa_push.caller_refusal, not strict, as pa-push-allow). The old file is kept as
    .bak-pa-worktree-allow[-n]."""
    push = push_tool()
    path = worktree_allow_path()
    data, problem = worktree_allow_load()
    space = pa.local_id(getattr(args, "space", None) or "") or None
    if args.action == "show":
        exists = data is not None or problem is not None
        state = ("off (the default): no worktree-allow.json" if not exists else "not valid, so off: " + problem if problem
                 else "on" if data["enabled"] else "off (enabled: false)")
        spaces = [dict(e, thisSpace=e["space"] == space, **worktree_view(data, e)) for e in (data or {}).get("spaces") or []
                  ] if exists and not problem else []
        if args.json:
            print(json.dumps({"file": path, "exists": exists, "valid": problem is None, "problem": problem, "state": state,
                              "enabled": bool(exists and not problem and data["enabled"]), "spaces": spaces}, indent=2))
            return 0
        print("Worktree delete permissions {}: {}".format(path, state))
        for e in spaces:
            print("  {} {} space {}: delete clean worktrees with no card: {}; holders: {}{}".format(
                "*" if e["thisSpace"] else "-", "on " if e["enabled"] else "off", e["space"],
                push.permission_words(e["permission"], "pa-worktree-allow"), "on" if e["holders"] else "off",
                "  note: " + e["note"] if e.get("note") else ""))
        return 0
    if getattr(args, "space", None) is not None and push.space_arg(args.space) is None:
        print("pa-worktree-allow: not changed: --space {!r} is not a space id (an id, or machine/id)".format(args.space),
              file=sys.stderr)
        return 2
    env = os.environ if env is None else env
    why = push.caller_refusal(env, push.ancestors() if ancestors is None else ancestors, strict=False)
    if why:
        print("pa-worktree-allow: refused: pa-worktree-allow {} is the person's command; run it in your own terminal. ({})".format(
            args.action, why), file=sys.stderr)
        return 1
    if problem:
        print("pa-worktree-allow: {} is not valid: {}; fix it by hand".format(path, problem), file=sys.stderr)
        return 1
    if args.action == "migrate":
        return worktree_allow_migrate(data)
    data = data or {"version": 1, "enabled": True, "spaces": []}
    found = [e for e in data["spaces"] if e["space"] == space]
    if args.action in ("standing", "holders"):
        on = args.onoff == "on"
        if not found and not on:
            print("{} already off in space {}: it has no entry in {} (nothing written).".format(
                "deleting clean worktrees with no card is" if args.action == "standing" else "holders are", space, path))
            return 0
        if not found:  # the entry has no other field to get wrong: it is added, on
            found = [{"space": space, "enabled": True}]
            data["spaces"].append(found[0])
        if args.action == "standing" and on:
            found[0]["standing"] = {"since": pa.now()}
        elif args.action == "holders" and on:
            found[0]["holders"] = True
        else:
            found[0].pop(args.action, None)
        what = ("deleting clean worktrees with no card is on since {} in space {}; Turn off in the panel or pa-worktree-allow "
                "standing off --space {} stops it".format(found[0]["standing"]["since"], space, space)
                if args.action == "standing" and on else
                "deleting clean worktrees with no card is off in space {}".format(space) if args.action == "standing" else
                "holders are {} in space {}: a holder is {}deleted with its last package".format(
                    args.onoff, space, "" if on else "never "))
    elif args.action in ("on", "off") and not space:
        data["enabled"] = args.action == "on"
        what = "worktree-allow.json is {}".format(args.action)
    elif not found:
        print("pa-worktree-allow: space {} is not in {}".format(space, path), file=sys.stderr)
        return 1
    else:
        found[0]["enabled"] = args.action == "on"
        what = "space {} is {}".format(space, args.action)
    return worktree_allow_write(data, what)


def worktree_allow_write(data, what):
    path = worktree_allow_path()
    problem = worktree_allow_validate(data)
    if problem:
        print("pa-worktree-allow: not changed: the result would not be valid: {}".format(problem), file=sys.stderr)
        return 1
    pa.backup(path, "pa-worktree-allow")
    pa.write_json(path, data)
    print("{} ({}).".format(what, path))
    return 0


def worktree_allow_migrate(data):
    """pa-worktree-allow migrate: each space bound to a rule becomes {"since": now} when the rule passes the checks it
    had (pa_push.legacy_why, appliesTo all), else loses standing; that same entry also gets holders: true when its
    profile's worktree.holderRule is active and the person's in the space's rules.json (holder_rule_of). Only an entry
    that still has its old binding changes, so a migrated file is never granted again. One line per space; a space of
    this PA home whose holder rule passes but that has no old binding gets a line saying holders stay off."""
    push = push_tool()
    data = data or {"version": 1, "enabled": True, "spaces": []}
    now, changed, migrated = pa.now(), 0, set()
    for e in data["spaces"]:
        b = e.get("standing")
        if push.standing_shape(b) != "legacy":
            print("space {}: {} (unchanged)".format(e["space"], "on since " + b["since"] if b else "off"))
            continue
        changed += 1
        migrated.add(e["space"])
        why = push.legacy_why(e["space"], b, ("all",))
        if why:
            e.pop("standing")
            print("space {}: off: rule {}: {}; turn it on with pa-worktree-allow standing on --space {} when you mean it".format(
                e["space"], b["rule"], why, e["space"]))
        else:
            e["standing"] = {"since": now}
            print("space {}: on since {}: rule {} passed the checks it had".format(e["space"], now, b["rule"]))
        rid, why = holder_rule_of(e["space"])
        if not rid or e.get("holders") is True:
            continue
        if why:
            print("space {}: holders off: rule {}: {}; turn them on with pa-worktree-allow holders on --space {} when you "
                  "mean it".format(e["space"], rid, why, e["space"]))
        else:
            e["holders"] = True
            print("space {}: holders on: rule {} was active and is the person's".format(e["space"], rid))
    spaces = os.path.join(pa.ROOT, "spaces")
    held = migrated | {e["space"] for e in data["spaces"] if e.get("holders") is True}
    for space in sorted(set(os.listdir(spaces) if os.path.isdir(spaces) else []) - held):
        rid, why = holder_rule_of(space)
        if rid and not why:
            print("space {}: holders off: no old binding; turn them on in your terminal when you mean it".format(space))
    if not changed:
        print("pa-worktree-allow: nothing to migrate ({}).".format(worktree_allow_path()))
        return 0
    return worktree_allow_write(data, "migrated {} change{}".format(changed, "" if changed == 1 else "s"))


def holder_rule_of(space):
    """(rule id, None) when the profile's worktree.holderRule is active and the person's (pa_push.not_persons) in that
    space's rules.json read now; (rule id, why not) when it is not; (None, None) when the profile names none (migrate)."""
    if not pa.ID.fullmatch(space):
        return None, None
    directory = os.path.join(pa.ROOT, "spaces", space)
    agent = pa.read_json_safe(os.path.join(directory, "agent.json"))
    try:
        profile = pa.load_profile(agent.get("profile")) if isinstance(agent, dict) and agent.get("profile") else None
    except pa.Problem:
        profile = None
    rid = ((profile or {}).get("worktree") or {}).get("holderRule") if isinstance((profile or {}).get("worktree"), dict) else None
    if not isinstance(rid, str) or not rid:
        return None, None
    found = [r for r in push_tool().space_rules(directory) or [] if r.get("id") == rid]
    if len(found) != 1:
        return rid, "{} rules have the id {}".format(len(found), rid)
    if found[0].get("status") != "active":
        return rid, "the rule is {}, not active".format(found[0].get("status"))
    why = push_tool().not_persons(found[0])
    return rid, "it is not the person's: " + why if why else None


def worktree_entry(space):
    """(entry, None) for the space's enabled entry of a valid, enabled worktree-allow.json, read now and nothing else;
    else (None, why not)."""
    if not push_tool().space_ok(space):
        return None, "{} is not a space of this PA home".format(cut(repr(space), 60))
    return worktree_entry_of(*worktree_allow_load(), space)


def worktree_entry_of(data, problem, space):
    """worktree_entry on a file already read: (data, problem) as worktree_allow_load gives them."""
    if data is None and problem is None:
        return None, "no worktree-allow.json ({})".format(worktree_allow_path())
    if problem:
        return None, "worktree-allow.json is not valid: {}".format(problem)
    if not data["enabled"]:
        return None, "worktree-allow.json is turned off (enabled: false)"
    entry = next((e for e in data["spaces"] if e["space"] == space), None)
    if entry is None:
        return None, "space {} is not in worktree-allow.json".format(space)
    if not entry["enabled"]:
        return None, "worktree-allow.json is turned off for space {}".format(space)
    return entry, None


def standing_delete_on(space):
    """since (epoch) when the person's standing permission to delete clean worktrees is on in this space: its entry
    (worktree_entry) has standing {"since": <pa.now()'s form, not ahead>}; else pa.Problem with why not. A push-allow.json
    entry does not count."""
    push = push_tool()

    def no(why):
        raise pa.Problem("the permission is not on: {}; nothing was removed".format(why))
    entry, why = worktree_entry(space)
    if why:
        no(why)
    if "standing" not in entry:
        no("the person has not turned it on in space {} (Turn on in the panel or pa-worktree-allow standing on --space {})".format(
            space, space))
    if push.standing_shape(entry["standing"]) == "legacy":
        no(push.LEGACY_MSG.format(entry["standing"]["rule"], "pa-worktree-allow"))
    since, why = push.since_time(entry["standing"])
    if why:
        no(why)
    return since


def holders_on(space):
    """True when the person's permission to delete a holder with its last package is on in this space: its
    entry (worktree_entry) has holders: true. Read now, nothing else."""
    return holders_of(worktree_entry(space)[0])


def holders_of(entry):
    return bool(entry) and entry.get("holders") is True


def worktree_view(data, e):
    """What show and the panel say of one space's entry of a valid file: its permission and holders, through the
    checks standing_delete_on and holders_on make (worktree_entry_of, pa_push.permission_of)."""
    push = push_tool()
    entry, why = worktree_entry_of(data, None, e["space"]) if push.space_ok(e["space"]) else (None, None)
    return {"permission": push.permission_of(e.get("standing"), e["space"], "worktree", why), "holders": holders_of(entry)}


def merged_and_pushed(path, profile, rev="HEAD", tips=()):
    """True when HEAD (or rev) is reachable from a remote-tracking ref of a main branch (local refs, no fetch, Q8): every
    commit is merged into main and on the remote. A squash merge or a picked commit is not, unless rev is one of tips
    (reviewed_tips: the exact commit a merged change request's review saw)."""
    if tips:
        code, sha, _ = git(path, "rev-parse", "--verify", "-q", rev + "^{commit}")
        if not code and sha in tips:
            return True
    names = {"main", "master", "trunk"}
    for b in (profile or {}).get("mainBranches") or []:
        names.add(str(b).split("/", 1)[-1] if str(b).startswith("origin/") else str(b))
    code, target, _ = git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if not code and "/" in target:
        names.add(target.split("/", 1)[1])
    code, out, _ = git(path, "for-each-ref", "--format=%(refname)", "refs/remotes")
    if code:
        return False
    for ref in out.splitlines():
        parts = ref[len("refs/remotes/"):].split("/", 1)
        if len(parts) == 2 and parts[1] in names and git(path, "merge-base", "--is-ancestor", rev, ref)[0] == 0:
            return True
    return False


def steering_why(repo, run):
    """Why the content of repo cannot be compared (a grafts or shallow file, or git cannot say where they would be), or
    None. run: (path, *args) -> (code, out, err)."""
    try:
        files = repo_facts(run, repo)[1]
    except ContentError as e:
        return str(e)
    for name, what in files:
        if os.path.lexists(name):
            return steering_refusal(repo, name, what)
    return None


def main_name_ok(name, g):
    """Whether a main branch name may reach git: a branch name git accepts, never an option, a revision word or a
    shorthand (@{-1}) that check-ref-format --branch would expand."""
    return (isinstance(name, str) and name and not name.startswith(("-", ".", "/")) and name != "HEAD"
            and "@{" not in name and ".." not in name and not CONTROL.search(name) and not any(c.isspace() for c in name)
            and g("check-ref-format", "--branch", name)[0] == 0)


def content_on_main(repo, rev, profile, own, deadline=None):
    """Whether every change rev makes is already on a main branch, whatever its commit ids (a squash or rebase merge):
    (True, ref) when merging rev into that main ref changes nothing, (False, None) when every main ref answered and
    none holds it, (None, why) when it cannot tell. The main refs are refs/heads/<name> and refs/remotes/<r>/<name> for
    each main name, read locally (no fetch), leaving out own: the full ref of the branch being judged, or "HEAD" when
    rev is on no branch; any other own cannot tell, so a branch named main is never its own main. A remote branch it
    tracks still counts: what is there is on a remote. merge-tree --write-tree writes unreferenced objects only: no
    ref, index or file changes."""
    def run(path, *args):
        left = GIT_TIMEOUT if deadline is None else min(GIT_TIMEOUT, max(0.2, deadline - time.time()))
        return git(path, *args, timeout=left)
    why = steering_why(repo, run)
    if why:
        return None, why
    return main_content(repo, rev, profile, lambda *a: run(repo, *(CONTENT_GIT + a)), own)


def main_content(repo, rev, profile, g, own):
    """content_on_main once the steering files were checked; g: (*args) -> (code, out, err) in repo."""
    if own != "HEAD" and not (isinstance(own, str) and own.startswith("refs/heads/") and own != "refs/heads/"):
        return None, "cannot tell which branch is being judged"
    if not isinstance(rev, str) or not rev or rev.startswith("-"):
        return None, "no commit to compare"
    code, tip, _ = g("rev-parse", "--verify", "-q", rev + "^{commit}")
    if code or not tip:
        return None, "cannot read the commit {}".format(clean(rev))
    names = []
    code, target, _ = g("symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if not code and target.startswith("origin/"):
        names.append(target[len("origin/"):])
    names += ["main", "master", "trunk"]
    for b in (profile or {}).get("mainBranches") or []:
        if isinstance(b, str):
            names.append(b[len("origin/"):] if b.startswith("origin/") else b)
    names = [n for n in dict.fromkeys(names) if main_name_ok(n, g)]
    code, out, err = g("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/remotes")
    if code:
        return None, "cannot list the refs ({})".format(clean(err)[-200:] or "no answer")
    have = {}  # {ref: object id}
    for line in out.splitlines():
        sha, _, ref = line.partition(" ")
        have[ref] = sha
    have.pop(own, None)
    refs = []
    for n in names:
        refs += ["refs/heads/" + n] if "refs/heads/" + n in have else []
        refs += sorted(r for r in have if r.startswith("refs/remotes/") and r[len("refs/remotes/"):].partition("/")[2] == n)
    if not refs:
        return None, "no main branch found"
    failed = None
    for ref in refs:
        code, tree, err = g("rev-parse", "--verify", "-q", have[ref] + "^{tree}")
        if not code and tree:
            code, out, err = g("merge-tree", "--write-tree", have[ref], tip)
            if code == 0 and out.split("\n", 1)[0].strip() == tree:
                return True, ref
            if code in (0, 1):  # another tree, or a conflict: this ref does not hold it
                continue
        failed = failed or "git merge-tree could not compare it with {} (exit {}: {})".format(
            clean(short_ref(ref)), code, clean(err)[-200:] or "no message")
    # a ref that could not answer may hold it: cannot tell
    return (None, failed) if failed else (False, None)


def short_ref(ref):
    for prefix in ("refs/heads/", "refs/remotes/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def status_branches_why(text, repos, name, profile, tips=(), note=""):
    """t-192 round 3 (R6.2a): why the branches a profile worktree's removal deletes are not all merged into main and
    pushed, or None. text: its status script's "branch", one '<Pkg>:<branch>' item per repository joined by ', ' (Pkg
    the repository folder's name, 'HEAD' when it is detached), as the profile's status scripts print it; repos: the
    repositories in it. Fails closed: a text it cannot read item for item (not a string, an item naming no repository
    or one named twice, a repository it names no branch for), a named branch that is not there, or two repositories
    of one name keep the worktree. In each repository the branch named after the worktree (name), the one the
    profile's remove script deletes with it even when no HEAD is on it, is checked too when it is there."""
    if not isinstance(text, str) or not text:
        return "its status script names no branch for its repositories"
    names = {}
    for repo in repos:
        n = os.path.basename(repo.rstrip(os.sep))
        if n in names:
            return "two of its repositories are named {}".format(clean(n))
        names[n] = repo
    named = {}
    for item in text.split(", "):
        hits = [n for n in names if item.startswith(n + ":")]
        if len(hits) != 1 or hits[0] in named:
            return "cannot read the branches its status script names ({})".format(cut(clean(text), 200))
        named[hits[0]] = item[len(hits[0]) + 1:]
    for n in sorted(set(names) - set(named)):
        return "its status script names no branch for {}".format(clean(n))
    for n in sorted(names):
        repo, b = names[n], named[n]
        if not b:
            return "its status script names no branch for {}".format(clean(n))
        for branch, said in ([] if b == "HEAD" else [(b, True)]) + ([(name, False)] if name and name != b else []):
            code, sha, _err = git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + branch)
            if code or not sha:
                if said:
                    return "branch {} its status script names is not in {}".format(clean(branch), clean(n))
                continue
            if not merged_and_pushed(repo, profile, "refs/heads/" + branch, tips):
                return "branch {} is not merged into main and pushed in {}{}".format(clean(branch), clean(n), note)
    return None

def standing_clean(directory, row, owner, profile, entries, listing=None, holds=None):
    """Why a candidate worktree is not clean enough to delete on the rule (R15), or None. Fails closed. holds: the run's
    worktree_holds (None: read now, as standing_recheck does)."""
    facts = row["facts"]
    hold = worktree_hold(worktree_holds(directory, listing, entries) if holds is None else holds, row)
    if hold:
        return hold_line(hold)
    if not in_worktrees_folder(row["path"], profile):
        return "not under a worktrees folder"
    if facts.get("uncommitted"):
        return "{} uncommitted or untracked file(s)".format(facts["uncommitted"])
    if facts.get("unpushed"):
        return "not every commit is merged into main and pushed ({} on no remote)".format(facts["unpushed"])
    repos = facts.get("repos") if facts.get("remove") else [row["path"]]
    if not repos:
        return "its repositories are not listed, so they cannot be checked"
    for repo in repos:
        files = status_files(repo)
        name = os.path.basename(repo.rstrip(os.sep))
        if files is None:
            return "cannot read {} (git status failed)".format(clean(name))
        if files:
            return "{} uncommitted or untracked file(s) in {}".format(len(files), clean(name))
        if not merged_and_pushed(repo, profile):
            return "not every commit is merged into main and pushed in {}".format(clean(name))
    if facts.get("remove") and facts.get("removesBranches"):  # t-192 round 3: the branches its removal deletes
        return status_branches_why(facts.get("branch"), repos, os.path.basename(row["path"].rstrip(os.sep)), profile)
    return None


# ---- the person's holds, one store per worktree (t-168 round 5) ---------------------------------------------------
# Every worktree card (single, and each item of a batch card), answered, withdrawn or asked again, gives events: its
# answer, when it covers the worktree, and the answer it carries from before (previous*). An event holds the worktree
# when it is Keep, Keep all, Other, an answer that is none of the options, or any answer with a note (never read). A hold
# stands until a later answer of the person that covers the worktree and holds nothing (a Delete with no note) replaces
# it: answered after it, or on a card asked after it, or the answer on the card that carries it. Keyed by the worktree's
# path; an event for another branch than the worktree is on now does not count, nor a spent card. Read by the card
# builds (open_worktree_card, open_worktrees_card carry the words) and by remove --standing (standing_clean).

def hold_time(value):
    when = stamp_time(value)
    return when[0] if when else None


def answer_hold(answer, note, other=False):
    """What of an answer given now holds its worktree: its answer when not a Delete, else its note, else None."""
    if other or answer is None or not str(answer).strip().lower().startswith("delete"):
        return "answer {!r}".format("Other" if other else str(answer))
    return "note" if str(note or "").strip() else None


def carried_hold(card):
    """What of the answer a card carries from before (previous*) holds its worktree: its note, else a not-Delete answer."""
    if str(card.get("previousNote") or "").strip():
        return "note"
    answer = card.get("previousAnswer")
    if answer is not None and not str(answer).strip().lower().startswith("delete"):
        return "answer {!r}".format(str(answer))
    return None


def card_events(cid, card, covered, unknown=False):
    """The events of one card for one worktree: (answer when `covered`, previous*). unknown: a batch card answered
    with none of its options, which holds (fail closed)."""
    base = {"cid": cid, "status": card.get("status"), "branch": card.get("branch"), "created": hold_time(card.get("created"))}
    out = []
    if card.get("status") == "answered" and covered:
        out.append(dict(base, source="answer", time=hold_time(card.get("answered")),
                        words=("answer {!r}".format(str(card.get("answer"))) if unknown and not pa.is_other(card) else
                               answer_hold(card.get("answer"), card.get("note"), pa.is_other(card))),
                        label="Other" if pa.is_other(card) else card.get("answer"),
                        carry={"previousAnswer": card.get("answer"), "previousNote": card.get("note") if str(card.get("note") or "").strip() else None,
                               "previousAnswered": card.get("answered")}))
    if card.get("previousAnswer") is not None or str(card.get("previousNote") or "").strip():
        out.append(dict(base, source="previous", time=hold_time(card.get("previousAnswered") or card.get("answered")),
                        words=carried_hold(card), label=card.get("previousAnswer"),
                        carry={k: card.get(k) for k in CARRIED}))
    return out


def worktree_holds(directory, listing=None, entries=None):
    """{worktree realpath: [event]} of every worktree card in decisions/ and the archive (see above)."""
    listing = card_listing(directory) if listing is None else listing
    entries = ledger_tasks(directory) if entries is None else entries
    holds = {}
    for cid in sorted(listing):
        if not tree_card_id(cid):
            continue
        card = pa.read_json_safe(pa.card_file(directory, cid))
        if not tree_card(cid, card):
            continue
        if card_spent(card, entries.get(card.get("task"))):
            continue
        holds.setdefault(card_tree(card), []).extend(card_events(cid, card, True))
    for cid, card in worktrees_cards(directory, listing).items():
        for i, item in enumerate(card["items"]):
            if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"].strip():
                continue
            view = item_view(cid, card, i)
            if card_spent(view, entries.get(item.get("task"))):
                continue
            events = card_events(cid, dict(card, branch=item.get("branch")), item_covered(card, item), answer_scope(card) is None)
            holds.setdefault(card_tree(view), []).extend(events)
    return holds


def replaces(answer, hold):
    """Whether a Delete with no note (`answer`) is later than `hold`, so it replaces it."""
    if answer["cid"] == hold["cid"] and hold["source"] == "previous":
        return True  # the card asked again with these words carried, answered since
    if hold["time"] is None:
        return False
    return bool((answer["time"] and answer["time"] > hold["time"]) or (answer["created"] and answer["created"] >= hold["time"]))


def standing_holds(holds, row):
    """Every event that holds the row's worktree now: the holds on its branch no later answer replaced."""
    events = [e for e in holds.get(row["path"], []) if not branch_differs(e, row.get("facts"))]
    clears = [e for e in events if e["source"] == "answer" and not e["words"]]
    return [e for e in events if e["words"] and not any(replaces(a, e) for a in clears)]


def worktree_hold(holds, row):
    """The event that holds the row's worktree now, or None: the newest hold no later answer replaced (an open card
    first among equals, as card_for ranks)."""
    standing = standing_holds(holds, row)
    if not standing:
        return None
    rank = {"open": 2, "answered": 1}
    floor = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    return max(standing, key=lambda e: (e["time"] or floor, rank.get(e["status"], 0)))


def hold_line(hold):
    if hold["source"] == "answer" and hold["words"].startswith("answer"):
        return "answered {!r} on card {}".format(hold["label"], hold["cid"])
    return "its card {} carries the person's {}; left for its card".format(hold["cid"], hold["words"])


def item_held(holds, row):
    """[{card, answer, note, answered}] of every hold on the row's worktree, oldest first, once per answer and note:
    what a batch card shows under that worktree's line (review r5 RL1), so the person answers with all their words on it."""
    floor = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    out, seen = [], set()
    for e in sorted(standing_holds(holds, row), key=lambda e: e["time"] or floor):
        c = e["carry"]
        held = {"card": e["cid"], "answer": c.get("previousAnswer"),
                "note": c.get("previousNote") if str(c.get("previousNote") or "").strip() else None,
                "answered": c.get("previousAnswered")}
        if (held["answer"], held["note"]) not in seen:
            seen.add((held["answer"], held["note"]))
            out.append(held)
    return out


def held_carry(holds, rows):
    """previous* of the newest hold on any of `rows`, for a card asked now: the person sees their words again. {} if none."""
    found = [h for h in (worktree_hold(holds, r) for r in rows) if h]
    if not found:
        return {}
    floor = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    best = max(found, key=lambda e: e["time"] or floor)
    return {k: v for k, v in best["carry"].items() if v is not None}


def standing_recheck(directory, row, owner, agent, profile, entries, listing):
    """Right before a standing removal: the facts, workers and terminals read again, and every loss fact the first read
    checked checked again on them (uncommitted, untracked, unpushed, unmerged). Why it must stay, or None. Fails closed."""
    refresh_busy(row, agent, profile)
    busy = [w["address"] for w in row["workers"] if w["fate"] == "live"] + row["others"]
    if busy:
        return "in use by " + ", ".join(busy)
    facts = row["facts"]
    if not facts:
        return "changed while it ran: gone or not a worktree"
    if facts.get("unreadable"):
        return "changed while it ran: could not read it ({})".format(facts["unreadable"])
    if facts.get("main"):
        return "changed while it ran: it is the project's main checkout"
    why = standing_clean(directory, row, owner, profile, entries, listing)
    return "changed while it ran: " + why if why else None


def standing_who(owner):
    task, job, main = owner
    return "{} (main)".format(clean(task)) if main and job == "main" else "{} {}".format(clean(task), clean(job))


def remove_standing(directory, space, agent, profile, env=None, ancs=None, cwd=None):
    """pa-worktree remove --standing: the Project Agent deletes the clean candidate worktrees on the person's
    standing permission, all in one run, and reports one line. A failed removal writes the stop line and ends the run."""
    push = push_tool()
    env = os.environ if env is None else env
    why = push.standing_caller_refusal(env, push.ancestors() if ancs is None else ancs, cwd or os.getcwd(), directory)
    if why:
        raise pa.Problem("pa-worktree remove --standing is the Project Agent's, under the person's standing permission in "
                         "its own space; without it, the person answers a card in the panel ({}). Nothing was removed".format(why))
    with worktree_lock(directory):
        since = standing_delete_on(space)
        stop = push.standing_stops(directory, since, "worktree")
        if stop:
            if stop[1]:
                push.write_stop(directory, "worktree", stop[0])
            raise pa.Problem("the permission stops here: {}; nothing was removed".format(stop[0]))
        rows = worktree_state(directory, agent, profile)
        entries = ledger_tasks(directory)
        listing = card_listing(directory)
        holds = worktree_holds(directory, listing, entries)
        removed, paths, left, failed, notes = [], [], [], None, []
        for row in rows.values():
            owner = card_owner(row)
            why, _rule, _desc = candidate_why(row, profile, owner)
            if why:
                continue  # not a candidate: not touched, not listed
            why = standing_clean(directory, row, owner, profile, entries, listing, holds)
            if not why:
                why = standing_recheck(directory, row, owner, agent, profile, entries, listing)
            if why:
                left.append("{} ({})".format(standing_who(owner), cut(clean(why), 120)))
                continue
            cid, cpath, card = card_for(directory, row, owner[0], entries.get(owner[0]), listing)
            try:
                # Clean, just checked again: its counts are 0, and they go as 0 so the removal is never forced (R15).
                done, more, holder = remove_with_holder(directory, row, profile, dict(row["facts"], uncommitted=0, unpushed=0))
                notes += ([done] if holder else []) + more
                if os.path.lexists(row["path"]):
                    raise pa.Problem("the folder is still there after its removal")
            except pa.Problem as e:
                failed = "removing {} failed: {}".format(row["path"], clean(e))
                if not os.path.lexists(row["path"]):
                    mark_removed_everywhere(directory, row, "the worktree {} is gone after a failed removal on the person's "
                                                           "standing permission".format(row["path"]))
                push.write_stop(directory, "worktree", failed)
                break
            if card and card.get("status") == "open" and not card.get("batch"):
                with contextlib.redirect_stdout(io.StringIO()):  # journaled; the report line is the run's only output
                    withdraw_card(directory, cpath, card, owner[0], "its worktree was removed on the person's standing permission")
            if card and card.get("status") in ("open", "answered", "withdrawn"):
                spend_card(directory, cpath, card)
            remove_container(row["given"])  # one report line for the person (R16): the container's outcome is not printed
            mark_removed_everywhere(directory, row, "removed the worktree {} on the person's standing permission: {}".format(
                row["path"], done))
            removed.append(standing_who(owner))
            paths.append(row["path"])
        line = "Removed {} worktrees on the person's standing permission: {}".format(len(removed), ", ".join(removed) or
                                                                                     "nothing is clean")
        if left:
            line += "; {} not clean, left for cards: {}".format(len(left), ", ".join(left))
        if notes:  # t-192 R6, R7: what became of each removed worktree's holder and branch
            line += "; " + "; ".join(n.rstrip(".") for n in notes)
        shells = [] if failed else standing_shells(directory, agent, profile, space, paths)
        if shells:
            line += "; " + "; ".join(shells)
        old = [] if failed else old_branches(directory, agent, profile, rows)  # t-192 Q5
        if old:
            line += "; deleted {} merged and pushed branch{} of worktrees removed before: {}{}".format(
                len(old), "" if len(old) == 1 else "es", ", ".join(clean(b) for b in old[:10]),
                " and {} more".format(len(old) - 10) if len(old) > 10 else "")
        if failed:
            line += "; then {}: the permission is stopped, and resuming it is the person's".format(failed)
        if removed or shells:
            append_journal(directory, {"by": "agent", "trigger": "standing", "standing": "worktree", "why": cut(line, 1000),
                                       "removed": paths})
        print(line)
        if failed:
            raise pa.Problem(failed + "; the permission is stopped")
        return 0


def spend_card(directory, path, card):
    """After its worktree is removed (or gone after a failed removal), the card never counts again (t-073 R3b)."""
    card["worktreeRemoved"] = pa.now()
    if card.get("batch"):
        update_item(directory, card, removed=card["worktreeRemoved"], skipped=None)
        return
    pa.write_card(directory, path, card)


def withdraw_answered(directory, path, card, task, why):
    """pa-worktree remove withdraws an answered card that no longer stands; the next check asks again. A batch item's
    view: that item only (its `withdrawn`), the card and its other items stay as they are."""
    if card.get("batch"):
        update_item(directory, card, withdrawn=why)
        append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": task,
                                   "why": "withdrew {} on card {}: {}".format(card.get("worktree"), card["id"], why)})
        return
    pa.keep_previous(card, card.get("answer"))
    card.update(status="withdrawn", answer=None, answered=pa.now(),
                answeredBy="pa-worktree remove: withdrawn", note="Withdrawn by pa-worktree remove: " + why)
    pa.write_card(directory, path, card)
    append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": task,
                               "why": "withdrew card {}: {}".format(card["id"], why)})


def pick_row(rows, task, job=None):
    """The row `pa-worktree remove <task> [--job <job>]` means: the job's worktree, else the task's main one, else its
    only one. Refuses (nothing removed) when there is none, or several and no main one."""
    mine = [r for r in rows.values() if task in r["tasks"]]
    if job:
        hit = [r for r in mine if r["jobs"][task] in (job, pa.job_slug(job))]
        if not hit:
            raise pa.Problem("task {} has no worktree for job {}; nothing was removed".format(task, clean(job)))
        return hit[0]
    row = next((r for r in mine if r["mains"].get(task)), None)
    if row:
        return row
    if not mine:
        raise pa.Problem("task {} has no worktree in the ledger".format(task))
    if len(mine) > 1:
        raise pa.Problem("task {} has no main worktree; name one: {}; nothing was removed".format(
            task, ", ".join("--job " + clean(r["jobs"][task]) for r in mine)))
    return mine[0]


def state_word(state):
    """A task's state as said on a line: `no state` when the ledger gives none (it counts as unfinished)."""
    return clean(state) if state not in (None, "") else "no state"


def tasks_still(row):
    """'t-003 in-progress, t-004 review' for the tasks using a worktree that are not done or parked."""
    return ", ".join("{} {}".format(clean(i), state_word(s)) for i, s in row["states"].items() if s not in ("done", "parked"))


def mark_removed_everywhere(directory, row, why):
    """After a worktree was removed (or is gone after a failed removal): every task that records it gets it marked
    removed (mark_removed), under the ledger lock, and the journal says so. No entry is left naming the folder. A task that
    counts on the row through a path inside the worktree or its container (row["related"]) gets that path marked once
    it is gone (a package inside is gone with the worktree; a container only once remove_container took it)."""
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        for t in ledger.get("tasks", []):
            if t.get("id") in row["tasks"]:
                mark_removed(t, row["path"], pa.now())
                t["updated"] = pa.now()
            gone = [p for p in (row.get("related") or {}).get(t.get("id"), []) if not os.path.lexists(p)]
            for p in gone:
                mark_removed(t, p, pa.now())
            if gone:
                t["updated"] = pa.now()
        if ledger:
            pa.write_json(os.path.join(directory, "ledger.json"), ledger)
    append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": row["tasks"][0], "why": why})


def changed_since_card(snapshot):
    """What changed in the worktree since its card's snapshot, in a way that matters: a repository's HEAD
    moved (new commits), or an uncommitted file that the card did not list. None when nothing did."""
    for path, head in (snapshot.get("heads") or {}).items():
        code, now_head, err = git(path, "rev-parse", "HEAD")
        if code:
            return "cannot read {} ({})".format(path, clean(err) or "git failed")
        if now_head != head:
            return "{} has new commits since the card (HEAD was {}, now {})".format(path, head[:7], now_head[:7])
    for path, listed in (snapshot.get("uncommittedFiles") or {}).items():
        files = status_files(path)
        if files is None:
            return "cannot read {} (git status failed)".format(path)
        new = sorted({clean(f) for _s, f in files} - set(listed))
        if new:
            return "{} has uncommitted files that were not on the card: {}".format(path, ", ".join(new[:5]) + (", +{} more".format(len(new) - 5) if len(new) > 5 else ""))
    return None


# ---- Removing a package of a holder removes the holder too, on the person's holders permission ----------
HOLDER_STATUS_LIMIT = 60  # seconds for the profile's status script on a holder
HOLDER_REMOVE_LIMIT = 900  # seconds for the profile's remove script on a holder


def holder_status(h, profile):
    """The profile's status script's JSON for the holder h, read now (HOLDER_STATUS_LIMIT), or None when it fails."""
    custom = profile["worktree"]
    script = custom["status"] if os.path.isabs(custom["status"]) else os.path.join(profile.get("_folder") or "", custom["status"])
    try:
        r = subprocess.run([script, h], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                           timeout=HOLDER_STATUS_LIMIT)
        facts = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return facts if isinstance(facts, dict) else None


def holder_why(directory, profile, h, p, status, tasks=()):
    """Why the holder h must stay when its package p is removed (R6.2 b-e and a, all read now), or None when it may go
    with it. status: holder_status(h) (None: the script failed). tasks: whose reviewed tips count (holder_tips). Fails
    closed."""
    import fnmatch
    custom, parts = profile["worktree"], holder_glob(profile)
    if os.path.basename(h).startswith("-"):
        return "its name starts with '-' (it would read as an option)"
    # b: no terminal in it, the Project Agent's own included
    live = pa.live_terminals()
    if live is None:
        return "the terminal list cannot be read"
    here = sorted(a for a, info in live.items() if inside(info.get("cwd"), h) or inside((info.get("foreground") or {}).get("cwd"), h))
    if here:
        return "a terminal is working in it: " + ", ".join(clean(a) for a in here)
    # c: no other task records a path in it
    agent = pa.read_json_safe(os.path.join(directory, "agent.json")) or {}
    folders, unreadable = project_folders(directory, agent if isinstance(agent, dict) else {})
    if unreadable:
        return "cannot read {} of space {}".format(unreadable[0][2], clean(unreadable[0][0]))
    for folder in folders:
        try:
            ledger = pa.read_json(os.path.join(folder, "ledger.json"), {}) or {}
            listed_tasks = ledger.get("tasks") if isinstance(ledger, dict) else None
            if not isinstance(listed_tasks, list):
                raise ValueError("no task list")
        except (OSError, ValueError):
            return "cannot read the ledger of space {}".format(clean(os.path.basename(folder)))
        for task in listed_tasks:
            for t in pa.task_worktrees(task) if isinstance(task, dict) else []:
                if inside(t["path"], h) and os.path.realpath(t["path"]) != p:
                    return "task {} records {} in it".format(clean(task.get("id")), clean(t["path"]))
    # e: the remove script would run without --force
    if status is None:
        return "the profile's status script failed"
    try:
        dirty, ahead = int(status.get("uncommitted", 0)), int(status.get("unpushed", 0))
    except (TypeError, ValueError):
        return "the profile's status script gave counts it cannot read"
    if dirty:
        return "its status script counts {} uncommitted and {} unpushed".format(dirty, ahead)
    listed = {os.path.realpath(r) for r in status.get("repos") or [] if isinstance(r, str) and os.path.isabs(r)}
    tips, note = holder_tips(directory, profile, tasks)
    # unpushed commits count as merged only when every listed repository's HEAD is a reviewed tip
    if ahead and not (tips and listed and all(git(r, "rev-parse", "--verify", "-q", "HEAD")[1] in tips for r in listed)):
        return "its status script counts {} uncommitted and {} unpushed{}".format(dirty, ahead, note)
    # d and a: its top level holds only the marker, the packages' folders and the profile's own names; every entry on
    # the way to the packages is a package folder; every package is a git repository the status script lists, inside
    # it, clean, merged and pushed
    own = [n for n in custom.get("own") or [] if isinstance(n, str)]
    repos = []

    def walk(folder, depth):
        for entry in sorted(os.listdir(folder)):
            path = os.path.join(folder, entry)
            if depth == 0 and (entry == custom["marker"] or entry in own):
                continue
            if not fnmatch.fnmatchcase(entry, parts[depth]):
                return "{} is in it{}".format(clean(os.path.relpath(path, h)), " (not the profile's own)" if depth == 0 else "")
            if os.path.islink(path) or not inside(path, h):
                return "{} links out of it".format(clean(os.path.relpath(path, h)))
            if depth == len(parts) - 1:
                repos.append(os.path.realpath(path))
            elif os.path.isdir(path):
                why = walk(path, depth + 1)
                if why:
                    return why
            else:
                return "{} is in it".format(clean(os.path.relpath(path, h)))
        return None
    try:
        why = walk(h, 0)
    except OSError as e:
        return "cannot list it ({})".format(clean(e)[:200])
    if why:
        return why
    if p not in repos:
        return "{} is not one of its packages".format(clean(p))
    for extra in sorted(listed - set(repos)):
        return "its status script lists {}, which is not one of its packages".format(clean(extra))
    for repo in repos:
        name = os.path.relpath(repo, h)
        if repo not in listed:
            return "{} is not listed by the profile's status script".format(clean(name))
        code, top, _err = git(repo, "rev-parse", "--path-format=absolute", "--show-toplevel")
        if code or os.path.realpath(top) != repo:
            return "{} is not a git repository".format(clean(name))
        files = status_files(repo)
        if files is None:
            return "cannot read {} (git status failed)".format(clean(name))
        if files:
            return "{} uncommitted or untracked file(s) in {}".format(len(files), clean(name))
        if not merged_and_pushed(repo, profile, "HEAD", tips):
            return "not every commit is merged into main and pushed in {}{}".format(clean(name), note)
    # the branches the remove script deletes with it: each the status script names, and the one named after H
    return status_branches_why(status.get("branch"), repos, os.path.basename(h), profile, tips, note)


def holder_note(row, profile, space):
    """t-192 R6.4: for a package of a holder, what a card and WORKTREE.md say of the holder (a leading blank), else ''."""
    hold = None if (row.get("facts") or {}).get("remove") else holder_of(row.get("given") or row["path"], profile)
    if not hold:
        return ""
    status = holder_status(hold[0], profile)
    kind = clean(status.get("kind")) if status and isinstance(status.get("kind"), str) and status["kind"].strip() else \
        "worktree that holds it"
    if not holders_on(space):
        return " The {} {} stays (holders are off in this space: pa-worktree-allow holders on --space {}).".format(
            kind, hold[0], space)
    return (" The {} {} is deleted too when everything in it is merged, pushed and clean (holders are on in this space); "
            "else it stays.".format(kind, hold[0]))


def remove_with_holder(directory, row, profile, facts):
    """Removes the worktree of a row (remove_worktree) and, for a package of a holder (holder_of) while the person's
    holders permission is on in this space (holders_on, read now), the holder with it when holder_why finds nothing to
    keep: the profile's remove script on the holder, never --force. (done, lines, holder or None): lines say what became
    of the holder. Raises pa.Problem as remove_worktree does."""
    hold = None if facts.get("remove") else holder_of(row.get("given") or row["path"], profile)
    if not hold:
        return git_route(directory, row, profile, facts, [])
    h, p = hold
    custom = profile["worktree"]
    status = holder_status(h, profile)
    kind = clean(status.get("kind")) if status and isinstance(status.get("kind"), str) and status["kind"].strip() else \
        "worktree that holds it"
    space = os.path.basename(directory)
    if not holders_on(space):
        why = "holders are off in space {} (pa-worktree-allow holders on --space {})".format(space, space)
    else:
        why = holder_why(directory, profile, h, p, status, row.get("tasks") or ())
    lines = []
    if why is None:
        script = custom["remove"] if os.path.isabs(custom["remove"]) else os.path.join(profile.get("_folder") or "", custom["remove"])
        try:
            r = subprocess.run([script, h], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                               timeout=HOLDER_REMOVE_LIMIT)
            out, code = r.stdout, r.returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            out, code = str(e), 1
        if not code and not os.path.lexists(h):
            return "Removed the {} {} with {} (holders are on).".format(kind, h, p), [], h
        lines.append("the {} {} stays: its remove script did not remove it:\n{}".format(kind, h, tail(out, 15)))
        if not os.path.lexists(row["path"]):
            return "The worktree {} is gone with the failed removal of the {} {}.".format(row["path"], kind, h), lines, None
    else:
        lines.append("the {} {} stays: {}".format(kind, h, why))
    return git_route(directory, row, profile, facts, lines)


def git_route(directory, row, profile, facts, lines):
    """remove_worktree, then (t-192 R7) for a git worktree its branch: deleted when merged and pushed (branch_after).
    (done, lines, None) as remove_with_holder gives them."""
    done = remove_worktree(row["path"], facts)
    if facts.get("remove"):
        return done, lines, None
    kept = " Branch {} is kept.".format(facts.get("branch"))
    if done.endswith(kept):
        done = done[:-len(kept)]
    return done, lines + [branch_after(directory, facts, profile, reviewed_tips(directory, row.get("tasks") or ()))], None


def old_branches(directory, agent, profile, rows):
    """t-192 Q5 (remove --standing): the branches of worktrees removed before R7, deleted now on R7's checks
    (branch_after): for each spent worktree card (single or a batch item) whose worktree the ledger records as removed
    and is gone, its branch at the HEAD its snapshot recorded, in each main checkout known here (the rows' repositories,
    the project folder or its src/* repositories) where that branch still points at that commit. Returns the names
    deleted."""
    removed = set()
    for task in pa.all_tasks(directory):  # archived tasks' removed worktrees too
        for e in task.get("worktrees") or [] if isinstance(task.get("worktrees"), list) else []:
            if isinstance(e, dict) and e.get("removed") and isinstance(e.get("path"), str) and e["path"].strip():
                removed.add(os.path.realpath(os.path.expanduser(e["path"])))
    if not removed:
        return []
    listing = card_listing(directory)
    views = []
    for cid in sorted(listing):
        if tree_card_id(cid):
            card = pa.read_json_safe(pa.card_file(directory, cid))
            if tree_card(cid, card):
                views.append(card)
    for cid, card in worktrees_cards(directory, listing).items():
        views += [item_view(cid, card, i) for i in range(len(card["items"]))]
    repos = {r["facts"]["repo"] for r in rows.values() if isinstance(r.get("facts"), dict) and isinstance(r["facts"].get("repo"), str)}
    project = agent.get("project") if isinstance(agent.get("project"), str) and agent.get("project").strip() else None
    if project:
        project = os.path.realpath(os.path.expanduser(project))
        src = os.path.join(project, "src")
        try:
            inner = [os.path.join(src, n) for n in sorted(os.listdir(src))] if os.path.isdir(src) else []
        except OSError:  # unreadable: its repositories are not searched (nothing is deleted from them)
            inner = []
        for place in [project] + inner:
            code, top, _ = git(place, "rev-parse", "--path-format=absolute", "--show-toplevel")
            if not code and os.path.realpath(top) == os.path.realpath(place):
                repos.add(os.path.realpath(place))
    deleted, seen = [], set()
    for v in views:
        path, b = card_tree(v), v.get("branch")
        if not v.get("worktreeRemoved") or path not in removed or os.path.lexists(path) or not isinstance(b, str) or not b:
            continue
        heads = (v.get("snapshot") or {}).get("heads") if isinstance(v.get("snapshot"), dict) else None
        heads = heads if isinstance(heads, dict) else {}
        sha = heads.get(v.get("worktree")) or heads.get(path) or (next(iter(heads.values())) if len(heads) == 1 else None)
        if not isinstance(sha, str) or not sha:
            continue
        for repo in sorted(repos):
            if (repo, b) in seen:
                continue
            code, now, _ = git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + b)
            if code or now != sha:
                continue
            seen.add((repo, b))
            if branch_after(directory, {"repo": repo, "branch": b, "ref": "refs/heads/" + b, "head": sha}, profile,
                            reviewed_tips(directory, [v.get("task")])).startswith("Deleted"):
                deleted.append(b)
    return deleted


def main_names(repo, profile):
    """The names a main branch goes by here: main, master, trunk, the profile's mainBranches, origin/HEAD's target."""
    names = {"main", "master", "trunk"}
    for b in (profile or {}).get("mainBranches") or []:
        names.add(str(b).split("/", 1)[-1] if str(b).startswith("origin/") else str(b))
    code, target, _ = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if not code and "/" in target:
        names.add(target.split("/", 1)[1])
    return names


def branch_after(directory, facts, profile, tips=()):
    """t-192 R7: after the git route removed a worktree, its branch B (facts["branch"], at facts["head"] when the facts
    were read) is deleted from the repository (facts["repo"]) when, read now: B is a branch name git accepts, not a main
    branch name; refs/heads/B still points at that commit; it is merged into a main branch and pushed; no other worktree
    has it checked out; no queue.json entry names it. The ref goes by update-ref with that commit as its old value
    (refused if B moved), then its config section. Never a remote ref, a tag or a push. Returns the line to print;
    never raises."""
    repo, b, sha = facts.get("repo"), facts.get("branch"), facts.get("head")
    if "ref" in facts:  # read as refs/heads/<B> (worktree_facts): no short name a tag can make ambiguous
        ref = facts["ref"]
        b = ref[len("refs/heads/"):] if isinstance(ref, str) and ref.startswith("refs/heads/") else None
    if not isinstance(b, str) or b in ("", "HEAD"):
        return "The worktree had no branch to delete (detached HEAD)."
    shown = clean(b)
    try:
        if b.startswith(("-", "refs/")) or any(c.isspace() for c in b) or git(repo, "check-ref-format", "--branch", b)[0] != 0:
            return "Branch {} is kept: not a branch name git accepts".format(shown)
        if b in main_names(repo, profile):
            return "Branch {} is kept: a main branch name".format(shown)
        code, now, _ = git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + b)
        if code or not now:
            return "Branch {} is kept: it is not there any more".format(shown)
        if not isinstance(sha, str) or now != sha:
            return "Branch {} is kept: it moved since it was read ({} now)".format(shown, now[:7])
        if not merged_and_pushed(repo, profile, sha, tips):
            return "Branch {} is kept: not every commit is merged into main and pushed".format(shown)
        code, out, _ = git(repo, "worktree", "list", "--porcelain")
        if code:
            return "Branch {} is kept: cannot list the repository's worktrees".format(shown)
        if "branch refs/heads/" + b in out.splitlines():
            return "Branch {} is kept: another worktree has it checked out".format(shown)
        queue_file = os.path.join(directory, "queue.json")
        queue = pa.read_json_safe(queue_file)
        recs = queue.get("repos") if isinstance(queue, dict) else None
        if os.path.lexists(queue_file) and not isinstance(recs, dict):
            return "Branch {} is kept: queue.json cannot be read".format(shown)
        for rec in (recs or {}).values():
            entries = rec.get("entries") if isinstance(rec, dict) and isinstance(rec.get("entries"), list) else []
            if any(isinstance(e, dict) and e.get("branch") == b for e in entries):
                return "Branch {} is kept: a queue entry names it".format(shown)
        code, _out, err = git(repo, "update-ref", "--no-deref", "-d", "refs/heads/" + b, sha)
        if code:
            return "Branch {} is kept: it moved (git update-ref refused: {})".format(shown, clean(err)[-200:])
        git(repo, "config", "--remove-section", "branch." + b)
        return "Deleted branch {} (was {}), merged and pushed".format(shown, sha[:7])
    except Exception as e:  # noqa: BLE001 - a failed deletion never fails the removal (R7.2)
        return "Branch {} is kept: {}".format(shown, clean(e)[:200])


def remove_worktree(path, facts):
    """Removes a worktree whose removal the person has approved. Forced only as far as there is
    something to lose (the caller has shown the person those counts). Returns what it did."""
    if facts.get("remove"):  # the profile's kind of worktree: its own remove script
        force = facts["uncommitted"] > 0 or (facts.get("removesBranches") and facts["unpushed"] > 0)
        r = subprocess.run([facts["remove"], path] + (["--force"] if force else []), stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, universal_newlines=True)
        if r.returncode or os.path.isdir(path):
            raise pa.Problem("the profile's remove script did not remove it:\n{}".format(tail(r.stdout, 15)))
        return "Removed the {} {}.".format(facts.get("kind", "worktree"), path)
    for extra in (TASK_FILE, SETTINGS, SETTINGS + ".bak-pa-hooks"):  # our own files must not count as changes
        target = os.path.join(path, extra)
        if os.path.isfile(target):
            os.unlink(target)
    try:
        os.rmdir(os.path.join(path, ".claude"))
    except OSError:
        pass
    code, out, err = git(facts["repo"], "worktree", "remove", *(["--force"] if facts["uncommitted"] else []), path)
    if code:
        raise pa.Problem("git would not remove it: {}".format(err or out))
    return "Removed the worktree {}. Branch {} is kept.".format(path, facts["branch"])


def remove_container(given):
    """After a worktree was removed: removes the folder that held it when that is a container,
    <...>/worktrees/<container>/<repo>, now empty. given: the worktree's path as recorded (so a symlinked container is
    seen). Never the `worktrees` folder, a project or workspace, a symlink, a non-empty folder or anything else;
    a workspace's worktree (<ws>/worktrees/<name>) has no container. One os.rmdir, no recursion; never raises.
    Returns what it did, or None when there is no container to look at."""
    try:
        parent = os.path.dirname(os.path.abspath(os.path.expanduser(given)))
        holder = os.path.dirname(parent)
        if (os.path.basename(holder) != "worktrees" or os.path.basename(parent) == "worktrees" or os.path.islink(parent)
                or not os.path.isdir(parent) or os.path.basename(os.path.realpath(holder)) != "worktrees"
                or os.path.dirname(os.path.realpath(parent)) != os.path.realpath(holder)):
            return None
        names = sorted(os.listdir(parent))
        if names:
            return "kept {}: not empty ({}{})".format(parent, ", ".join(clean(n) for n in names[:3]), ", …" if len(names) > 3 else "")
        os.rmdir(parent)
        return "Removed the empty folder {}.".format(parent)
    except OSError as e:
        return "could not remove the empty folder {}: {}".format(os.path.dirname(os.path.abspath(str(given))), clean(e))


# ---- a reviewed and merged change request's tip counts as merged --------------------------------------------------
# A squash or rebase merge leaves the branch's commits off the main branch under their own ids. The tip the last
# review saw, recorded on the change request once it merged, stands for them: only that exact commit, so one commit
# made after the review is not merged.

FULL_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
UTC_TIME = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


def change_requests(task):
    """The change request entries of a ledger task: its `changeRequest` and each one in `changeRequests`."""
    more = task.get("changeRequests") if isinstance(task.get("changeRequests"), list) else []
    return [e for e in [task.get("changeRequest")] + more if isinstance(e, dict)]


def reviewed_tips(directory, tasks):
    """The reviewedTip of every change request of these tasks (ledger and archive) recorded as merged."""
    ids = {t.get("id") if isinstance(t, dict) else t for t in tasks}  # task ids, or ledger entries
    tips = set()
    for task in pa.all_tasks(directory):
        if isinstance(task, dict) and task.get("id") in ids:
            for req in change_requests(task):
                tip, merged = req.get("reviewedTip"), req.get("merged")
                if isinstance(tip, str) and FULL_SHA.fullmatch(tip) and isinstance(merged, str) and UTC_TIME.fullmatch(merged):
                    tips.add(tip)
    return tips


def ancestry_rule(directory, profile):
    """The profile's holderRule when it is active in this space and its text asks for all of a branch's commits in the
    main branch: holders are then checked by ancestry alone (a rule outranks the core). Else None."""
    rid = ((profile or {}).get("worktree") or {}).get("holderRule")
    rules = pa.read_json_safe(os.path.join(directory, "rules.json"))
    rules = rules.get("rules") if isinstance(rules, dict) else None
    for r in rules if isinstance(rules, list) and isinstance(rid, str) and rid else []:
        if isinstance(r, dict) and r.get("id") == rid and r.get("status") == "active" and \
                re.search(r"all its commits in", str(r.get("text") or ""), re.I):
            return rid
    return None


def holder_tips(directory, profile, tasks):
    """(the tips a holder check counts, a note for its reason line): the tasks' reviewed tips, or none under the rule."""
    tips = reviewed_tips(directory, tasks)
    rid = ancestry_rule(directory, profile) if tips else None
    if rid:
        return set(), ("; rule {} asks for all its commits in the main branch, so a reviewed and merged change request "
                       "does not count".format(clean(rid)))
    return tips, ""


def task_repos(task, profile):
    """Realpaths of the git repositories a task's commits may be in: its recorded folders that are there, and the
    main checkouts of the workspace of each holder it recorded a package in."""
    recorded = recorded_paths_of(task)
    paths, found = [os.path.realpath(os.path.expanduser(p)) for p in recorded], []
    parts = holder_glob(profile)
    for p in recorded:
        h = holder_parent(p, parts, profile)
        if h:
            paths += main_repos(h, parts)
    for p in paths:
        if os.path.isdir(p):
            code, top, _ = git(p, "rev-parse", "--path-format=absolute", "--show-toplevel")
            if not code and top and os.path.realpath(top) not in found:
                found.append(os.path.realpath(top))
    return found


def cmd_reviewed(directory, profile, args):
    """pa-worktree reviewed <task> --sha S --cr ID [--merged T|now]: records on the ledger task's change request entry
    the commit its last review saw (reviewedTip) and, once known, when it merged."""
    sha, rid, merged = args.sha or "", args.cr or "", args.merged
    if not FULL_SHA.fullmatch(sha):
        raise pa.Problem("--sha must be a full commit id (40 or 64 lower-case hex characters); nothing was recorded")
    if not rid.strip() or len(rid) > 200 or any(ord(c) < 32 for c in rid) or rid.startswith("-"):
        raise pa.Problem("--cr must name the change request (its id); nothing was recorded")
    if merged == "now":
        merged = pa.now()
    if merged is not None and not (UTC_TIME.fullmatch(merged) and stamp_time(merged)):
        raise pa.Problem("--merged must be a UTC time like 2026-12-10T08:00:00Z, or now; nothing was recorded")
    task = ledger_tasks(directory).get(args.task)
    if task is None:
        archived = any(isinstance(t, dict) and t.get("id") == args.task for t in pa.all_tasks(directory))
        raise pa.Problem("no task {} in ledger.json{}; nothing was recorded".format(
            clean(args.task), " (it is archived: only pa-ledger archive and pa-task write the archive)" if archived else ""))
    repos = task_repos(task, profile)
    if not any(git(r, "cat-file", "-e", sha + "^{commit}")[0] == 0 for r in repos):
        raise pa.Problem("{} is not a commit in any repository of {} ({}); nothing was recorded".format(
            sha, args.task, ", ".join(repos) or "none found"))
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        t = next(x for x in ledger["tasks"] if isinstance(x, dict) and x.get("id") == args.task)
        entry = next((e for e in change_requests(t) if e.get("id") == rid), None)
        if entry is None:
            entry = {"id": rid}
            if not isinstance(t.get("changeRequest"), dict):
                t["changeRequest"] = entry
            else:
                t["changeRequests"] = (t.get("changeRequests") if isinstance(t.get("changeRequests"), list) else []) + [entry]
        if entry.get("reviewedTip") != sha:
            entry.pop("merged", None)  # a merge recorded for another tip says nothing of this one
        entry["reviewedTip"] = sha
        if merged:
            entry["merged"] = merged
        t["updated"] = pa.now()
        pa.write_json(os.path.join(directory, "ledger.json"), ledger)
    line = "{}: change request {} reviewed at {}{}".format(args.task, clean(rid), sha, ", merged " + merged if merged else "")
    append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": args.task, "why": line})
    print(line)
    return 0


def cmd_unmerged(directory, agent, profile):
    """pa-worktree unmerged, read only: each done or parked task's branch that keeps a worktree or a package-less holder
    because it is not merged by ancestry, the change request recorded for it, and the line that records its reviewed
    tip once the Project Agent has looked it up."""
    tasks = {t.get("id"): t for t in pa.all_tasks(directory) if isinstance(t, dict)}
    live = ledger_tasks(directory)
    found = []
    for h, task, tids in shell_candidates(directory, agent, profile) if profile else []:
        name = os.path.basename(h)
        for repo in main_repos(h, holder_glob(profile)):
            code, sha, _ = git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + name)
            if not code and sha and not merged_and_pushed(repo, profile, "refs/heads/" + name, reviewed_tips(directory, tids)):
                found.append((task, repo, name, sha))
    for row in worktree_state(directory, agent, profile).values():
        if not row["tasks"] or any(row["states"].get(t) not in ("done", "parked") for t in row["tasks"]):
            continue
        code, top, _ = git(row["path"], "rev-parse", "--path-format=absolute", "--show-toplevel")
        code2, sha, _ = git(row["path"], "rev-parse", "--verify", "-q", "HEAD")
        if code or code2 or os.path.realpath(top) != row["path"]:
            continue
        if not merged_and_pushed(row["path"], profile, "HEAD", reviewed_tips(directory, row["tasks"])):
            _c, branch, _ = git(row["path"], "rev-parse", "--abbrev-ref", "HEAD")
            found.append((row["tasks"][0], row["path"], branch, sha))
    for task, repo, branch, sha in sorted(found, key=lambda f: (task_key(f[0]), f[1])):
        _c, ahead, _ = git(repo, "rev-list", "--count", sha, "--not", "--remotes")
        reqs = change_requests(tasks.get(task) or {})
        said = "; ".join("{}{}{}".format(clean(e.get("id") or e.get("url") or "?"),
                                         ", reviewedTip " + clean(e["reviewedTip"]) if e.get("reviewedTip") else "",
                                         ", merged " + clean(e["merged"]) if e.get("merged") else "") for e in reqs)
        rid = clean(reqs[0]["id"]) if reqs and isinstance(reqs[0].get("id"), str) and reqs[0]["id"] else "<id>"
        print("{}: {} branch {} at {} is not merged by ancestry ({} commits only here); change request: {}{}".format(
            task, repo, clean(branch), sha, ahead or "?", said or "none recorded",
            "" if task in live else " (archived: pa-worktree reviewed records ledger tasks only)"))
        print("  once its last reviewed revision is {} and it merged: pa-worktree reviewed {} --sha {} --cr {} --merged "
              "<UTC time>".format(sha[:12], task, sha, rid))
    if not found:
        print("No done or parked task's branch keeps a worktree or a package-less holder.")
    return 0


# ---- disk use: a warning each pass, and a report (pa-doctor --disk) -----------------------------------------------

DISK_FILE = "disk.json"
DISK_PERCENT = 80.0  # a filesystem used more than this is warned about
DF_LIMIT = 10  # seconds one df may take
DISK_GROWTH = 10 * 1024 ** 3  # bytes above the lowest use since the last growth warning that are warned about
WALK_LIMIT = 60  # seconds a size walk may take, in all (each job scratch item has its own)
TEMP_MIN = 100 * 1024 ** 2  # a temp folder item this big or bigger is listed by the report
GIB = 1024.0 ** 3


def df_use(path):
    """(mount point, used, size, available bytes) of the filesystem holding path, as `df -kP` shows them. On a Mac
    statvfs reads an APFS volume's whole container; df gives the volume's own use and mount point. Raises OSError."""
    try:
        r = subprocess.run(["df", "-kP", path], capture_output=True, text=True, timeout=DF_LIMIT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OSError("df failed: {}".format(e))
    lines = r.stdout.splitlines()
    m = re.fullmatch(r"\S.*?\s+(\d+)\s+(\d+)\s+(\d+)\s+\d+%\s+(/.*?)\s*", lines[1]) if not r.returncode and len(lines) == 2 else None
    if not m:
        raise OSError("df gave no line for {}".format(path))
    return m.group(4), int(m.group(2)) * 1024, int(m.group(1)) * 1024, int(m.group(3)) * 1024


def fs_use(path):
    """(used, size bytes, percent used) of the filesystem holding path (df_use); the percent as df's Capacity: used
    of used and available (an APFS volume shares its container's free space)."""
    _mount, used, size, avail = df_use(path)
    return used, size, 100.0 * used / (used + avail) if used + avail else 0.0


def space_folders():
    """[(space id, state folder, agent)] of each folder under pa.ROOT/spaces with an agent.json object."""
    root = os.path.join(pa.ROOT, "spaces")
    out = []
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        agent = pa.read_json_safe(os.path.join(root, name, "agent.json"))
        if isinstance(agent, dict):
            out.append((name, os.path.join(root, name), agent))
    return out


def watched():
    """{mount point: a path on it}: the distinct filesystems (st_dev) of the home folder, the job folders, the PA home
    and each space's project folder. On a Mac the home folder's volume stands for the sealed `/`."""
    paths = [pa.HOME, pa.JOBS, pa.ROOT] + [a["project"] for _s, _f, a in space_folders() if isinstance(a.get("project"), str)]
    out, devs = {}, set()
    for p in paths:
        try:
            p = os.path.realpath(os.path.expanduser(p))
            while not os.path.exists(p):
                p = os.path.dirname(p)
            dev = os.stat(p).st_dev
            if dev not in devs:
                devs.add(dev)
                out[df_use(p)[0]] = p
        except OSError:
            continue
    return out


def walk_size(paths, deadline, since=None):
    """(bytes on disk, unreadable folders, partial) of the files under paths, each counted once; a symlink is never
    followed. since (epoch): only files changed at or after it. Stops at deadline (time.monotonic): partial."""
    total, skipped, seen = 0, 0, set()
    stack = list(paths)
    while stack:
        if time.monotonic() > deadline:
            return total, skipped, True
        path = stack.pop()
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or (st.st_dev, st.st_ino) in seen:
            continue
        seen.add((st.st_dev, st.st_ino))
        if stat.S_ISDIR(st.st_mode):
            try:
                stack.extend(e.path for e in os.scandir(path))
            except OSError:
                skipped += 1
        elif since is None or st.st_mtime >= since:
            total += getattr(st, "st_blocks", 0) * 512 or st.st_size
    return total, skipped, False


def space_paths(space, folder, agent):
    """The folders of one space that a growth and the report count: its state folder, its job folders, each live
    recorded worktree, or the holder of a recorded package."""
    try:
        profile = pa.load_profile(agent.get("profile")) if agent.get("profile") else None
    except pa.Problem:
        profile = None
    paths = [folder, os.path.join(pa.JOBS, space)]
    for task in pa.all_tasks(folder):
        for t in pa.task_worktrees(task) if isinstance(task, dict) else []:
            hold = holder_of(t["path"], profile) if profile else None
            paths.append(hold[0] if hold else t["path"])
    return list(dict.fromkeys(paths))


def size_text(n):
    return "{:.1f}G".format(n / GIB)


def growth_owner(since):
    """Which space's folders hold the most bytes in files changed since `since` (a UTC time), as the growth line says."""
    when = stamp_time(since)
    when = when[0].timestamp() if when else 0
    deadline = time.monotonic() + WALK_LIMIT
    sums, skipped, partial = {}, 0, False
    for space, folder, agent in space_folders():
        if partial:
            break
        size, sk, partial = walk_size(space_paths(space, folder, agent), deadline, when)
        skipped += sk
        sums[clean(agent.get("name") or space)] = size
    top = max(sums.values()) if sums else 0
    if not top:
        text = "no space's folders hold it"
    else:
        text = "most in space {} ({} in files changed since then)".format(
            " and ".join(sorted(n for n, v in sums.items() if v == top)), size_text(top))
    if partial:
        text += ", partial"
    if skipped:
        text += ", {} folder{} not readable".format(skipped, "" if skipped == 1 else "s")
    return text


def disk_warning():
    """The disk warning lines for this machine; its baseline (<pa.ROOT>/disk.json: per filesystem the lowest use seen
    since its last growth warning and when it was read, UTC) brought up to date. A warning for more than DISK_PERCENT
    used, and for DISK_GROWTH or more above the low point (which then starts again from now). A missing or unreadable
    baseline gives no growth warning and is written again."""
    path = os.path.join(pa.ROOT, DISK_FILE)
    data = pa.read_json_safe(path)
    fs = data.get("fs") if isinstance(data, dict) and isinstance(data.get("fs"), dict) else {}
    now, lines, grew = pa.now(), [], []
    for mount, p in sorted(watched().items()):
        try:
            used, size, pct = fs_use(p)
        except OSError:
            continue
        if pct > DISK_PERCENT:
            lines.append("disk {}: {:.1f}% used ({} of {}); pa-doctor --disk lists what is where".format(
                mount, pct, size_text(used), size_text(size)))
        base = fs.get(mount) if isinstance(fs.get(mount), dict) else {}
        low = base.get("low")
        if not isinstance(low, int) or isinstance(low, bool) or not stamp_time(base.get("at")) or used < low:
            fs[mount] = {"low": used, "at": now}
        elif used - low >= DISK_GROWTH:
            grew.append((mount, used - low, base["at"]))
            fs[mount] = {"low": used, "at": now}
    for mount, by, since in grew:
        lines.append("disk {}: grew {} since {}; {}".format(mount, size_text(by), since, growth_owner(since)))
    try:
        pa.write_json(path, {"version": 1, "fs": fs})
    except OSError:
        pass
    return lines


def temp_folders():
    out = []
    for p in (tempfile.gettempdir(), "/tmp"):
        real = os.path.realpath(p)
        if os.path.isdir(real) and real not in out:
            out.append(real)
    return out


def disk_report():
    """pa-doctor --disk: what is where on this machine. Reads only (disk.json included). Exit 0."""
    deadline = time.monotonic() + WALK_LIMIT
    partial = []

    def sized(path):
        size, skipped, part = walk_size([path], deadline)
        if part:
            partial.append(path)
        return "{}{}{}".format(size_text(size), " (partial)" if part else "", ", {} unreadable".format(skipped) if skipped else "")
    print("Disk use on this machine (reads only)")
    for mount, p in sorted(watched().items()):
        try:
            used, size, pct = fs_use(p)
            print("  {}: {:.1f}% used ({} of {})".format(mount, pct, size_text(used), size_text(size)))
        except OSError as e:
            print("  {}: cannot read ({})".format(mount, clean(e)[:100]))
    for space, folder, agent in space_folders():
        print("space {} ({})".format(clean(agent.get("name") or space), space))
        print("  state folder {}: {}".format(folder, sized(folder)))
        print("  evidence {}: {}".format(os.path.join(folder, "evidence"), sized(os.path.join(folder, "evidence"))))
        jobs = os.path.join(pa.JOBS, space)
        for name in sorted(os.listdir(jobs)) if os.path.isdir(jobs) else []:
            print("  job folder {}: {}".format(os.path.join(jobs, name), sized(os.path.join(jobs, name))))
        for p in space_paths(space, folder, agent)[2:]:
            print("  worktree {}: {}".format(p, sized(p)))
        try:
            profile = pa.load_profile(agent.get("profile")) if agent.get("profile") else None
            shells = shell_candidates(folder, agent, profile, states=None) if profile else []
        except (pa.Problem, OSError):
            shells = []
        for h, task, _tids in shells:
            print("  package-less holder {} ({}): {}".format(h, task, sized(h)))
    for folder in temp_folders():
        groups = {}
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            names = []
        for name in names:
            size, _sk, part = walk_size([os.path.join(folder, name)], deadline)
            if part:
                partial.append(name)
            if size >= TEMP_MIN:
                m = re.search(r"(?<![A-Za-z0-9])t-\d+(?![0-9])", name)
                groups.setdefault(m.group() if m else "no task id", []).append("{} {}{}".format(
                    clean(name), size_text(size), " (partial)" if part else ""))
        print("temp {}:".format(folder))
        for key in sorted(groups, key=lambda k: (k == "no task id", task_key(k))):
            print("  {}: {}".format(key, ", ".join(groups[key])))
        if not groups:
            print("  nothing of {} or more".format(size_text(TEMP_MIN)))
    if partial:
        print("partial (the {} s walk ended first): {}".format(WALK_LIMIT, ", ".join(clean(p) for p in partial[:10])))
    return 0


# ---- job scratch and package-less holders on the Delete/Keep card ------------------------------------------------
# A done or parked task's job folders (pa.JOBS/<space>/<task>-<job>) and the holders of its packages that hold no
# package any more are items on the worktree cards: kind "scratch" or "holder"; alone, single cards d-wt-scratch-<n>
# and d-wt-shell-<n>. Only the person's Delete answer deletes them, after every check read again.

EXTRA_KINDS = ("scratch", "holder")
EXTRA_PREFIX = {k: pa.CARD_PREFIX[k] for k in EXTRA_KINDS}  # the names of cards made before c<n> ids


def is_extra_id(cid):
    return isinstance(cid, str) and any(cid.startswith(p) and cid[len(p):].isdigit() for p in EXTRA_PREFIX.values())


def is_extra_card(directory, cid):
    """A single scratch or holder card: a d-wt-scratch-<n> or d-wt-shell-<n> id, or a new id whose kind says so."""
    if is_extra_id(cid):
        return True
    card = pa.read_json_safe(pa.card_file(directory, cid)) if is_new_id(cid) else None
    return isinstance(card, dict) and card.get("kind") in EXTRA_KINDS


def scratch_task(name, ids):
    """The task whose job folder `name` is (<task id>-<job word>, JOB_WORD), or None."""
    if not isinstance(name, str):
        return None
    hits = [t for t in ids if isinstance(t, str) and pa.task_id_ok(t) and name.startswith(t + "-")
            and JOB_WORD.fullmatch(name[len(t) + 1:])]
    return max(hits, key=len) if hits else None


def terminals_in(path):
    """The live terminals working inside path; one placeholder when the terminal list cannot be read."""
    live = pa.live_terminals()
    if live is None:
        return ["(the terminal list cannot be read)"]
    return sorted(a for a, info in live.items()
                  if inside(info.get("cwd"), path) or inside((info.get("foreground") or {}).get("cwd"), path))


def scratch_folders(directory):
    """[(realpath, task, state)] of the real folders directly in pa.JOBS/<space> named as a job of a task here."""
    root = os.path.join(pa.JOBS, os.path.basename(directory))
    if os.path.islink(root):
        return []
    tasks = {t.get("id"): t for t in pa.all_tasks(directory) if isinstance(t, dict)}
    out = []
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        path = os.path.join(root, name)
        try:
            if not stat.S_ISDIR(os.lstat(path).st_mode):
                continue
        except OSError:
            continue
        task = scratch_task(name, list(tasks))
        if task:
            out.append((os.path.realpath(path), task, tasks[task].get("state")))
    return out


def scratch_why(directory, path, task):
    """Why the job folder at path must stay (all read now), or None when a Delete answer may delete it."""
    given = os.path.expanduser(str(path or ""))
    try:
        st = os.lstat(given)
    except OSError:
        return "it is gone"
    if stat.S_ISLNK(st.st_mode):
        return "it is a symlink"
    if not stat.S_ISDIR(st.st_mode):
        return "it is not a folder"
    space = os.path.join(pa.JOBS, os.path.basename(directory))
    if os.path.islink(space) or os.path.islink(os.path.dirname(os.path.normpath(given))):
        return "the folder it is in is a symlink"
    real, root = os.path.realpath(given), os.path.realpath(space)
    if os.path.dirname(real) != root:
        return "it is not directly in {}".format(root)
    if scratch_task(os.path.basename(real), [task]) != task:
        return "its name is not a job folder of {}".format(clean(task))
    state = next((t.get("state") for t in pa.all_tasks(directory) if isinstance(t, dict) and t.get("id") == task), None)
    if state not in ("done", "parked"):
        return "task {} is {} now".format(clean(task), state_word(state))
    here = terminals_in(real)
    if here:
        return "a terminal is working in it: " + ", ".join(clean(a) for a in here)
    return None


def holder_parent(path, parts, profile):
    """The realpath of the holder a recorded package path is in, whether or not the package is still there, or None.
    Read from the path as written (absolute, no `..`) and never through a link: neither the holder nor the worktrees
    folder above it may be a symlink, so a link's target, which no task recorded, is never taken for the holder. Its
    marker a regular file."""
    if not parts or not isinstance(path, str) or not path.strip():
        return None
    p = os.path.expanduser(path)
    if not os.path.isabs(p) or ".." in p.split(os.sep):
        return None
    p = os.path.normpath(p)
    h = written_holder(p, parts)
    if not h or not all(fnmatch.fnmatchcase(r, g) for r, g in zip(os.path.relpath(p, h).split(os.sep), parts)):
        return None
    try:
        if stat.S_ISLNK(os.lstat(h).st_mode) or stat.S_ISLNK(os.lstat(os.path.dirname(h)).st_mode):
            return None
        return os.path.realpath(h) if stat.S_ISREG(os.lstat(os.path.join(h, profile["worktree"]["marker"])).st_mode) else None
    except OSError:
        return None


def is_shell(h, parts):
    """True when nothing in h matches the repos glob's first part, or each match is an empty real folder."""
    try:
        for entry in os.listdir(h):
            if fnmatch.fnmatchcase(entry, parts[0]):
                path = os.path.join(h, entry)
                if len(parts) == 1 or os.path.islink(path) or not os.path.isdir(path) or os.listdir(path):
                    return False
    except OSError:
        return False
    return True


def main_repos(h, parts):
    """Realpaths of the git repositories on the repos glob under the workspace that holds h (its parent's parent)."""
    found = [os.path.dirname(os.path.dirname(h))]
    for part in parts:
        nxt = []
        for folder in found:
            try:
                nxt += [os.path.join(folder, n) for n in sorted(os.listdir(folder)) if fnmatch.fnmatchcase(n, part)]
            except OSError:
                pass
        found = nxt
    out = []
    for p in found:
        if os.path.isdir(p) and not os.path.islink(p):
            code, top, _ = git(p, "rev-parse", "--path-format=absolute", "--show-toplevel")
            if not code and os.path.realpath(top) == os.path.realpath(p):
                out.append(os.path.realpath(p))
    return out


def recorded_paths_of(task):
    """Every path a task records for a worktree, live or removed, as written."""
    out = [task.get("worktree")] + list(task.get("extraWorktrees") if isinstance(task.get("extraWorktrees"), list) else [])
    if isinstance(task.get("worktrees"), list):
        out += [e.get("path") for e in task["worktrees"] if isinstance(e, dict)]
    return [p for p in out if isinstance(p, str) and p.strip()]


def shell_candidates(directory, agent, profile, states=("done", "parked")):
    """[(holder, owner task, [tasks])]: the holders of packages this space's tasks recorded (ledger and archive, live
    and removed) that hold no package now and in which no task of a space of this project records a live path. The
    owner is the first task in ledger order that recorded a package in it. states: each of those tasks is in one
    (None: any)."""
    parts = holder_glob(profile)
    if not parts:
        return []
    owners, state_of = {}, {}
    for task in pa.all_tasks(directory):
        if not isinstance(task, dict) or not pa.task_id_ok(task.get("id")):
            continue
        state_of.setdefault(task["id"], task.get("state"))
        for p in recorded_paths_of(task):
            h = holder_parent(p, parts, profile)
            if h and task["id"] not in owners.setdefault(h, []):
                owners[h].append(task["id"])
    if not owners:
        return []
    folders, _unreadable = project_folders(directory, agent)
    live = []
    for folder in folders:
        for task in pa.all_tasks(folder):
            live += [t["path"] for t in pa.task_worktrees(task)] if isinstance(task, dict) else []
    out = []
    for h, tids in owners.items():
        if any(inside(p, h) for p in live) or not is_shell(h, parts):
            continue
        if states and any(state_of.get(t) not in states for t in tids):
            continue
        out.append((h, tids[0], tids))
    return sorted(out, key=lambda x: (task_key(x[1]), x[0]))


def shell_why(directory, profile, h, status, tasks):
    """(why the shell h must stay, or None; {repo: {sha, ahead}} of the branches named after it that read as unmerged).
    unmerged is not empty only when those branches are the one blocker. holder_why's checks, all read now and failing
    closed, with no package, and the branch named after h checked in each main checkout of its workspace: checked out
    in no worktree, and merged and pushed (or at a reviewed tip of the tasks, holder_tips)."""
    custom, parts = profile["worktree"], holder_glob(profile)
    name = os.path.basename(h)
    if name.startswith("-"):
        return "its name starts with '-' (it would read as an option)", {}
    if not main_name_ok(name, lambda *a: git(os.path.dirname(h), *a)):
        return "its name is not a branch name git reads as itself", {}
    here = terminals_in(h)
    if here:
        return "a terminal is working in it: " + ", ".join(clean(a) for a in here), {}
    agent = pa.read_json_safe(os.path.join(directory, "agent.json")) or {}
    folders, unreadable = project_folders(directory, agent if isinstance(agent, dict) else {})
    if unreadable:
        return "cannot read {} of space {}".format(unreadable[0][2], clean(unreadable[0][0])), {}
    for folder in folders:
        for task in pa.all_tasks(folder):
            for t in pa.task_worktrees(task) if isinstance(task, dict) else []:
                if inside(t["path"], h):
                    return "task {} records {} in it".format(clean(task.get("id")), clean(t["path"])), {}
    if status is None:
        return "the profile's status script failed", {}
    try:
        dirty, ahead = int(status.get("uncommitted", 0)), int(status.get("unpushed", 0))
    except (TypeError, ValueError):
        return "the profile's status script gave counts it cannot read", {}
    if dirty or ahead:
        return "its status script counts {} uncommitted and {} unpushed".format(dirty, ahead), {}
    if status.get("repos"):
        return "its status script lists repositories in it", {}
    own = [n for n in custom.get("own") or [] if isinstance(n, str)]
    try:
        for entry in sorted(os.listdir(h)):
            path = os.path.join(h, entry)
            if entry == custom["marker"] or entry in own:
                continue
            if os.path.islink(path):
                return "{} links out of it".format(clean(entry)), {}
            if fnmatch.fnmatchcase(entry, parts[0]) and os.path.isdir(path) and not os.listdir(path):
                continue
            return "{} is in it (not the profile's own)".format(clean(entry)), {}
    except OSError as e:
        return "cannot list it ({})".format(clean(e)[:200]), {}
    tips, note = holder_tips(directory, profile, tasks)
    unmerged = {}
    for repo in main_repos(h, parts):
        code, sha, err = git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + name)
        if code == 1 and not sha:
            continue
        if code or not sha:
            return "cannot read its branch {} in {} ({})".format(clean(name), repo, clean(err)[-200:] or "exit {}".format(code)), {}
        code, out, _ = git(repo, "worktree", "list", "--porcelain")
        if code:
            return "cannot list the worktrees of {}".format(repo), {}
        if "branch refs/heads/" + name in out.splitlines():
            return "its branch {} is checked out in a worktree of {}".format(clean(name), repo), {}
        if not merged_and_pushed(repo, profile, "refs/heads/" + name, tips):
            _c, n, _ = git(repo, "rev-list", "--count", "refs/heads/" + name, "--not", "--remotes")
            unmerged[repo] = {"sha": sha, "ahead": int(n) if n.isdigit() else None}
    if unmerged:
        n = sum(u["ahead"] or 0 for u in unmerged.values())
        return ("its branch {} looks unmerged ({} commits only here); the main branch may hold it as a squash "
                "merge{}".format(clean(name), n, note), unmerged)
    return None, {}


def holder_kind(status):
    return clean(status.get("kind")) if status and isinstance(status.get("kind"), str) and status["kind"].strip() else "holder"


def shell_item(directory, profile, h, task, tids, state, status, why, unmerged, deadline):
    """The item of a package-less holder. Deleting it keeps the branch named after it in each main checkout of its
    workspace, so a branch it can read loses nothing; the line says it is merged and pushed, on a remote, at a reviewed
    tip of the tasks' merged change requests, on main by content (content_on_main), or that it stays with its commits.
    A branch it cannot read, or whose content it cannot compare, is unknown. snapshot.branches: every such branch's
    commit, so one that moved since the card stays at removal, and the removal reads each one again after."""
    custom, parts = profile["worktree"], holder_glob(profile)
    own = [n for n in custom.get("own") or [] if isinstance(n, str)]
    try:
        names = [n for n in sorted(os.listdir(h)) if n not in own and n != custom["marker"] and not fnmatch.fnmatchcase(n, parts[0])]
    except OSError:
        names = []
    size, _sk, part = walk_size([h], deadline)
    name, tips = os.path.basename(h), reviewed_tips(directory, tids)
    b = clean(name)
    branches, shas, unknown, whys = [], {}, [], []
    for repo in main_repos(h, parts):
        rn = clean(os.path.basename(repo))
        code, sha, err = git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + name)
        if code == 1 and not sha:
            branches.append("branch {}: absent ({})".format(b, rn))
            continue
        if code or not sha:
            branches.append("branch {}: cannot tell ({})".format(b, rn))
            unknown.append("{}: cannot read the branch {} ({})".format(rn, b, clean(err)[-200:] or "exit {}".format(code)))
            continue
        shas[repo] = sha
        ahead = unmerged[repo]["ahead"] if repo in unmerged else 0
        if sha in tips:
            said, w = "the last revision of a merged change request", REVIEWED
        elif repo not in unmerged:
            said, w = "merged and pushed", EVERY_ON_MAIN
        elif ahead == 0:
            said, w = "on a remote", "its branch {} is on a remote".format(b)
        else:
            known, ref = content_on_main(repo, sha, profile, "refs/heads/" + name)
            commits = plural(ahead, "commit") if ahead is not None else "commits"
            if known:
                said, w = "its changes are on " + clean(short_ref(ref)), on_main_text(ref)
            elif known is None:
                said, w = "cannot tell", None
                unknown.append("{}: {}".format(rn, ref))
            else:
                said, w = "stays with its " + commits, "the branch {} stays in {} with its {}".format(b, rn, commits)
        whys += [w] if w else []
        branches.append("branch {}: {} ({})".format(b, said, rn))
    if not shas and not unknown:
        whys.append("nothing is in it but the tool's own files, and no branch {}".format(b))
    v = verdict([], unknown, whys)
    line = "- {} package-less {} {} ({}{}): {}{}; task {}".format(
        clean(task), holder_kind(status), h, size_text(size), ", partial" if part else "",
        "other names: " + ", ".join(clean(n) for n in names) + "; " if names else "",
        "; ".join(branches) or "no main checkout found", state_word(state))
    if unmerged and not v["lossless"]:
        line += "; " + why
    return {"kind": "holder", "path": h, "branch": None, "task": task, "job": "shell", "main": False, "rule": "a",
            "tasks": [task], "lossless": v["lossless"], "verdict": v, "md": None, "removed": None, "skipped": None,
            "withdrawn": None, "line": line, "snapshot": {"branches": shas},
            "holderKind": holder_kind(status)}


def file_count(path, deadline):
    """(files, partial) under path, a symlink and an empty folder each counted as one, never followed. Stops at
    deadline (time.monotonic): partial."""
    n = 0
    for root, dirs, files in os.walk(path):
        if time.monotonic() > deadline:
            return n, True
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        n += len(files) + len(links) + (1 if root != path and not dirs and not files else 0)
    return n, False


def git_in(path, deadline):
    """(the first git repository found under path, relative to it, or None; whether every folder was read before
    deadline). A repository: an entry named .git in any letter case (folder, file or link), or a folder holding HEAD,
    objects and refs (a bare or mirror clone), path itself included. Links are never followed."""
    failed = []
    for root, dirs, files in os.walk(path, onerror=failed.append):
        if time.monotonic() > deadline:
            return None, False
        names = dirs + files
        if any(n.lower() == ".git" for n in names) or ("HEAD" in files and "objects" in dirs and "refs" in dirs):
            return os.path.relpath(root, path), True
    return None, not failed


def scratch_item(path, task, state, deadline):
    """The item of a job scratch folder: deleting it loses every file in it. A done or parked task's scratch with no
    git repository in it, read whole, is expendable."""
    size, unread, part = walk_size([path], deadline)
    n, part2 = file_count(path, deadline)
    repo, whole = git_in(path, deadline)
    try:
        top = sorted(os.listdir(path))[:3]
    except OSError:
        top = []
    spare = state in ("done", "parked") and not (part or part2 or unread or repo) and whole
    v = verdict(["every file in it: {}, {}{} ({})".format(plural(n, "file"), size_text(size), ", partial" if part or part2 else "",
                                                          ", ".join(clean(x) for x in top))], [], [],
                "job scratch of a finished task, with no git repository in it" if spare else None)
    git_word = "a git repository at {}".format(clean(repo)) if repo else "no git" if whole else "git not checked"
    line = "- {} job scratch {} ({}); task {}".format(clean(task), clean(path), git_word, state_word(state))
    return {"kind": "scratch", "path": path, "branch": None, "task": task, "job": os.path.basename(path)[len(task) + 1:],
            "main": False, "rule": "a", "tasks": [task], "lossless": False, "verdict": v, "md": None, "removed": None,
            "skipped": None, "withdrawn": None, "line": line, "snapshot": {}}


def extra_views(directory, listing):
    """{realpath: [(id, view)]} of every scratch and holder item: single cards, and batch items (item_view)."""
    out = {}
    for cid in sorted(listing):
        if is_extra_id(cid) or is_new_id(cid):
            card = pa.read_json_safe(pa.card_file(directory, cid))
            if isinstance(card, dict) and card.get("kind") in EXTRA_KINDS and isinstance(card.get("worktree"), str):
                out.setdefault(card_tree(card), []).append((cid, card))
    for cid, card in worktrees_cards(directory, listing).items():
        for i, item in enumerate(card["items"]):
            if isinstance(item, dict) and item.get("kind") in EXTRA_KINDS and isinstance(item.get("path"), str):
                out.setdefault(os.path.realpath(item["path"]), []).append((cid, item_view(cid, card, i)))
    return out


def view_deletes(directory, view):
    """Whether an answered view's answer deletes: a single card's Delete, a batch card's Delete scopes."""
    if view.get("batch"):
        card = pa.read_json_safe(pa.card_file(directory, view["batch"])) or {}
        return answer_scope(card) in ("all", "lossless") and not pa.is_other(card)
    return str(view.get("answer") or "").strip().lower().startswith("delete") and not pa.is_other(view)


def extra_card(views):
    """(id, view) of the card that counts for a path: not removed; open first, then the newest answered, then the
    newest withdrawn. (None, None) when there is none."""
    mine = [(cid, v) for cid, v in views if not v.get("worktreeRemoved")]
    rank = {"open": 2, "answered": 1}
    mine.sort(key=lambda x: (rank.get(x[1].get("status"), 0), str(x[1].get("answered") or x[1].get("created") or "")), reverse=True)
    return mine[0] if mine else (None, None)


def extra_candidates(directory, agent, profile, space, open_cards, listing):
    """(candidates, leaving) for pa-worktree check: the scratch and shell items to put on cards, as finish_candidates
    takes them, and why an item on an open card left the set. Empty job folders go by rmdir (open_cards only). A clean
    shell is left to remove --standing while the person's holders and standing permissions are both on."""
    leaving, emptied, items = {}, 0, []
    views = extra_views(directory, listing)
    tasks = {t.get("id"): t for t in pa.all_tasks(directory) if isinstance(t, dict)}
    titles = {k: t.get("title") or "" for k, t in tasks.items()}
    deadline = time.monotonic() + WALK_LIMIT
    for path, task, state in scratch_folders(directory):
        if state not in ("done", "parked"):
            leaving[path] = "task {} is {}".format(task, state_word(state))
            continue
        try:
            empty = not os.listdir(path)
        except OSError:
            continue
        if empty:
            if open_cards and not terminals_in(path):
                try:
                    os.rmdir(path)
                    emptied += 1
                except OSError:
                    pass
            continue
        items.append((path, task, lambda path=path, task=task, state=state:
                      scratch_item(path, task, state, time.monotonic() + WALK_LIMIT)))
    try:
        standing = holders_on(space) and bool(standing_delete_on(space))
    except pa.Problem:
        standing = False
    for h, task, tids in shell_candidates(directory, agent, profile) if profile else []:
        status = holder_status(h, profile)
        why, unmerged = shell_why(directory, profile, h, status, tids)
        if why and not unmerged:
            leaving[h] = why
            print("{}: the package-less {} {} stays: {}".format(task, holder_kind(status), h, why))
            continue
        if not why and standing:
            leaving[h] = "left to pa-worktree remove --standing"
            continue
        state = (tasks.get(task) or {}).get("state")
        items.append((h, task, lambda h=h, task=task, tids=tids, state=state, status=status, why=why, unmerged=unmerged:
                      shell_item(directory, profile, h, task, tids, state, status, why, unmerged, deadline)))
    if emptied:
        print("removed {} empty job folder{}".format(emptied, "" if emptied == 1 else "s"))
    cands, asked = [], set()
    for path, task, make in items:
        cid, view = extra_card(views.get(path, []))
        if view and view.get("status") == "answered":
            asked.add(path)
            if pa.is_other(view):
                print("{}: card {} answered Other: nothing is removed".format(task, pa.card_name(directory, cid)))
            elif view_deletes(directory, view):
                print("{}: card {} answered {!r}: run `pa-worktree remove --card {}`".format(task, pa.card_name(directory, cid), view.get("answer"), pa.card_name(directory, cid)))
            else:
                print("{}: card {} answered {!r}: kept, not asked again".format(task, pa.card_name(directory, cid), view.get("answer")))
            continue
        item = make()
        cand = {"row": {"path": path, "facts": {}, "titles": titles}, "owner": (task, item["job"], False), "gone": "",
                "again": None, "single": None, "view": None, "item": item, "line": "{}: candidate, {}".format(task, item["line"][2:])}
        if view and view.get("status") == "open":
            if view.get("batch"):
                cand["view"] = view
            else:
                cand["single"] = (cid, pa.card_file(directory, cid), view)
        asked.add(path)
        cands.append(cand)
    for path, vs in views.items():  # an open single card whose folder is no longer asked about
        for cid, v in vs:
            if not v.get("batch") and v.get("status") == "open" and path not in asked:
                why = leaving.get(path) or "it is no longer a candidate"
                if open_cards:
                    withdraw_card(directory, pa.card_file(directory, cid), v, v.get("task"), why)
                else:
                    print("{}: card {} is open, but {}; --open-cards withdraws it".format(v.get("task"), pa.card_name(directory, cid), why))
    return cands, leaving


def extra_footer(items):
    lines = []
    if any(i.get("kind") == "scratch" for i in items):
        lines.append("Deleting job scratch removes every file in it; links in it go as links.")
    if any(i.get("kind") == "holder" for i in items):
        lines.append("A package-less holder goes by the profile's remove script, never forced; the branch named after it "
                     "stays. On Delete its branch is read again: one that moved since this card keeps the holder, and one "
                     "the remove script deleted is reported with the command to restore it.")
    return " ".join(lines)


def open_extra_card(directory, cand, listing=None):
    """Writes the single Delete/Keep card of one scratch or holder item."""
    item = cand["item"]
    task, kind = item["task"], item["kind"]
    cid = pa.new_card_id(directory)
    if listing is not None:
        listing.add(cid)
    what = "job scratch" if kind == "scratch" else "package-less " + item.get("holderKind", "holder")
    context = "\n".join([pa.PENDING, "", verdict_line(item["verdict"]), worktree_line(item), "", extra_footer([item])])
    pa.write_card(directory, pa.card_file(directory, cid), {
        "id": cid, "kind": kind, "task": task, "worktree": item["path"], "branch": None, "job": item["job"], "main": False,
        "question": "Delete the {} {} of {} \"{}\"?".format(what, item["path"], clean(task),
                                                           cut(clean(cand["row"]["titles"].get(task, "")), 60)),
        "context": context, "evidence": [],
        "options": [{"label": "Delete", "detail": "The folder goes{}.".format("" if item["lossless"] else "; with it, everything listed above")},
                    {"label": "Keep", "detail": "Leave it. It will not be asked about again."}],
        "recommendation": None, "status": "open", "answer": None, "note": None,
        "snapshot": item["snapshot"], "item": item, "created": pa.now(), "answered": None})
    print("{}: opened card {} ({})".format(task, pa.card_name(directory, cid), no_recommendation(directory, cid)))
    print(pa.reference_line("worktrees.md"))


def run_holder_remove(profile, h):
    """The profile's remove script on h, never --force: (exit code, output)."""
    script = profile["worktree"]["remove"]
    script = script if os.path.isabs(script) else os.path.join(profile.get("_folder") or "", script)
    try:
        r = subprocess.run([script, h], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                           timeout=HOLDER_REMOVE_LIMIT)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def remove_extra(directory, agent, profile, view, item):
    """Deletes one scratch or holder item on its answered Delete, after every check read again now: returns (the line it
    journaled, whether the remove script deleted, moved or left unreadable a holder's branch), or raises pa.Problem
    (nothing deleted)."""
    task, kind, cid = item.get("task"), item.get("kind"), view.get("batch") or view.get("id")
    lost = False
    given = os.path.expanduser(str(view.get("worktree") or item.get("path") or ""))
    if kind == "scratch":
        why = scratch_why(directory, given, task)
        if why:
            raise pa.Problem("the job scratch {} stays: {}".format(given, why))
        real = os.path.realpath(given)
        size, _sk, _p = walk_size([real], time.monotonic() + WALK_LIMIT)
        shutil.rmtree(real)  # removes links inside as links, never what they point at
        line = "removed the job scratch {} ({}) of {} (card {})".format(real, size_text(size), clean(task), cid)
    elif kind == "holder":
        h = os.path.realpath(given)
        if os.path.normpath(given) != h:
            raise pa.Problem("the holder {} stays: its path is not the folder itself".format(given))
        found = {c[0]: c for c in shell_candidates(directory, agent, profile)} if profile else {}
        if h not in found or found[h][1] != task:
            raise pa.Problem("the holder {} stays: it is no longer a package-less holder of {} whose tasks are all done or "
                             "parked".format(h, clean(task)))
        status = holder_status(h, profile)
        why, unmerged = shell_why(directory, profile, h, status, found[h][2])
        if why and not unmerged:
            raise pa.Problem("the holder {} stays: {}".format(h, why))
        asked = (view.get("snapshot") or {}).get("branches") or {}
        for repo, u in sorted(unmerged.items()):
            if asked.get(repo) != u["sha"]:
                raise pa.Problem("the holder {} stays: its branch {} in {} moved since the card ({} now)".format(
                    h, clean(os.path.basename(h)), repo, u["sha"][:12]))
        repos = [r for r in main_repos(h, holder_glob(profile)) if isinstance(asked.get(r), str)]
        tips = holder_tips(directory, profile, found[h][2])[0]
        code, out = run_holder_remove(profile, h)
        if code or os.path.lexists(h):
            raise RemoveFailed("the holder {} stays: {}".format(
                h, "its remove script failed:\n" + tail(out, 15) if code else "the folder is still there after its remove script"))
        line = "removed the package-less {} {} of {} (card {})".format(holder_kind(status), h, clean(task), cid)
        name, b = os.path.basename(h), clean(os.path.basename(h))
        for repo in repos:
            was = asked[repo]
            code, now, _err = git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + name)
            if not code and now == was:
                line += "; its branch {} stays at {} ({})".format(b, clean(was[:12]), clean(os.path.basename(repo)))
                continue
            what = ("was deleted by the remove script" if code == 1 and not now else
                    "was moved to {} by the remove script".format(clean(now[:12])) if not code and now else
                    "cannot be read after removal")
            # Commits at the card's tip that are merged and pushed are not lost, wherever the branch went. The tip comes
            # from the card file, so it reaches git only as a full object id.
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", was) and merged_and_pushed(repo, profile, was, tips):
                if not code and now and merged_and_pushed(repo, profile, now, tips):
                    line += "; its branch {} stays at {} ({})".format(b, clean(now[:12]), clean(os.path.basename(repo)))
                else:
                    line += "; its branch {} {}; its commits are merged and pushed".format(b, what)
                continue
            line += "; its branch {} at {} in {} {}; restore it with git -C {} branch {}-- {} {}".format(
                b, clean(was), clean(repo), what, shlex.quote(clean(repo)), "" if what.startswith("was deleted") else "-f ",
                shlex.quote(b), shlex.quote(clean(was)))
            lost = True
    else:
        raise pa.Problem("not a scratch or holder item; nothing was removed")
    append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "worktree", "task": task, "why": line})
    return line, lost


def remove_extra_single(directory, agent, profile, cid):
    """pa-worktree remove --card d-wt-scratch-<n> | d-wt-shell-<n>: its folder on the answered Delete, checked now."""
    path = pa.card_file(directory, cid)
    card = pa.read_json_safe(path)
    if not isinstance(card, dict) or card.get("kind") not in EXTRA_KINDS or not isinstance(card.get("item"), dict):
        raise pa.Problem("no card {}; nothing was removed".format(pa.card_name(directory, cid)))
    if card.get("worktreeRemoved"):
        print("card {}: already removed ({})".format(pa.card_name(directory, cid), clean(card["worktreeRemoved"])))
        return 0
    if card.get("status") != "answered":
        raise pa.Problem("card {} is {}; nothing was removed".format(pa.card_name(directory, cid), card.get("status")))
    if "in conversation" in str(card.get("answeredBy") or "") or pa.is_other(card):
        raise pa.Problem("card {} is answered Delete or Keep in the panel only; nothing was removed".format(pa.card_name(directory, cid)))
    if not str(card.get("answer") or "").strip().lower().startswith("delete"):
        print("card {} answered {!r}: nothing is removed; it is not asked about again".format(pa.card_name(directory, cid), card.get("answer")))
        return 0
    try:
        line, lost = remove_extra(directory, agent, profile, card, card["item"])
    except pa.Problem as e:
        withdraw_answered(directory, path, card, card.get("task"), str(e))
        raise pa.Problem("{}; the card is withdrawn and the next pa-worktree check --open-cards asks again".format(e))
    card["worktreeRemoved"] = pa.now()
    pa.write_card(directory, path, card)
    print(line)
    return 1 if lost else 0


def standing_shells(directory, agent, profile, space, removed=()):
    """remove --standing while the person's holders permission is on: each clean shell (shell_why finds nothing: no
    branch, or a merged one) that no answer keeps, by the profile's remove script. A holder whose package this run
    removed, and which stayed then, waits for the next run. The lines said of them."""
    if not profile or not holders_on(space):
        return []
    lines, views = [], extra_views(directory, card_listing(directory))
    for h, task, tids in shell_candidates(directory, agent, profile):
        if any(inside(p, h) for p in removed):
            continue
        cid, view = extra_card(views.get(h, []))
        if view and view.get("status") == "answered" and not view_deletes(directory, view):
            continue
        status = holder_status(h, profile)
        why, _unmerged = shell_why(directory, profile, h, status, tids)
        if why:
            lines.append("the package-less {} {} stays: {}".format(holder_kind(status), h, cut(clean(why), 200)))
            continue
        code, _out = run_holder_remove(profile, h)
        if code or os.path.lexists(h):
            lines.append("the package-less {} {} stays: its remove script did not remove it".format(holder_kind(status), h))
            continue
        if view and view.get("status") == "open" and not view.get("batch"):
            with contextlib.redirect_stdout(io.StringIO()):
                withdraw_card(directory, pa.card_file(directory, cid), view, task, "removed on the person's standing permission")
        lines.append("removed the package-less {} {} of {}".format(holder_kind(status), h, clean(task)))
    return lines


def by_an_agent():
    """True inside an agent's own shell. The person's destructive commands refuse to run there:
    an agent asks with a decision card instead."""
    return any(os.environ.get(k) for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX", "CODEX_HOME_SESSION"))


def worker_facts(directory, agent, profile, address):
    """What belongs to one worker: its task, and the worktree it would take with it."""
    address = pa.local_id(address)
    ledger = pa.read_json(os.path.join(directory, "ledger.json"), {}) or {}
    task = next((t for t in ledger.get("tasks", []) if any(w.get("address") == address for w in t.get("workers") or [])), None)
    info = pa.hc_get(address)
    out = {"address": address, "name": info.get("name"), "state": info.get("state") or "gone", "task": None, "worktree": None}
    if not task:
        return out, None
    crew = task.get("workers") or []
    entry = next(w for w in crew if w.get("address") == address)
    out.update(task=task.get("id"), title=task.get("title"), taskState=task.get("state"), role=entry.get("role"),
               onlyWorker=len(crew) == 1, keep=bool(entry.get("keep")), finished=bool(entry.get("finished")), closed=entry.get("closed"))
    row = worktree_state(directory, agent, profile).get(worker_tree(task, entry))  # its own worktree only, never a sibling job's
    if row and task["id"] not in row["tasks"]:  # never another task's worktree (worker_tree gives only its own; a second guard)
        row = None
    if row and row["facts"] and not row["facts"].get("main") and not row["facts"].get("unreadable"):
        # Another task that counts on this worktree and is not done or parked keeps it (rule (a), every ledger shape: card d-094).
        # It counts the way pa-worktree does (row_tasks): it records the worktree, a folder inside it or its container
        # (t-048, t-020 RL-V5). row["counted"] is that set with the exact ones first, in ledger order.
        held = [t for t in row.get("counted") or row["tasks"] if t != task["id"] and row["states"].get(t) not in ("done", "parked")]
        others = [w["address"] for w in row["workers"] if w["fate"] == "live" and w["address"] != address] + row["others"]
        others += ["task {} ({})".format(clean(t), state_word(row["states"].get(t))) for t in held]
        out["worktree"] = {"path": row["path"], "kind": row["facts"].get("kind", "worktree"), "uncommitted": row["facts"]["uncommitted"],
                           "unpushed": row["facts"]["unpushed"], "removesBranches": bool(row["facts"].get("removesBranches")),
                           "branch": row["facts"]["branch"], "sharedWith": others, "keep": row["keep"], "heldBy": held,
                           "tasks": list(row["tasks"]),  # whose ledger entries a removal marks
                           "related": {t: list(p) for t, p in (row.get("related") or {}).items()}}  # marked once each path is gone
    return out, row


# ---- pa-worker close ------------------------------------------------------------------------
# The agent ends a worker once it has read its report. Every check below only reads; a refusal
# changes nothing. Only a terminal recorded in this space's ledger is ever ended.

CLOSABLE = ("idle", "done")  # hc statuses a worker may be closed in (also: exited, or already gone)
ORCHESTRATOR_FILES = ("intent.md",)  # the orchestrator's own artefact (sdlc.md); spec.md and plan.md are workers'
TOOL_FILES = ("GATE.json", "WORKTREE.md")  # written by pa-gate and pa-worktree, never a worker's report


def tool_file(name):
    """True for a file the tools write into a task's evidence folder: TOOL_FILES, and a job's WORKTREE-<job>.md and
    GATE-<job>.json (t-192 R2)."""
    return name in TOOL_FILES or re.fullmatch(r"WORKTREE-[a-z0-9-]+\.md|GATE-[a-z0-9-]+\.json", name) is not None


@contextlib.contextmanager
def ledger_lock(directory):
    """The lock pa-task and pa-worker take around a read-modify-write of ledger.json."""
    import fcntl
    with open(os.path.join(directory, ".ledger.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_ledger(directory):
    return pa.read_json(os.path.join(directory, "ledger.json"), {}) or {}


def append_journal(directory, line):
    with open(os.path.join(directory, "journal.jsonl"), "a") as journal:
        journal.write(json.dumps(dict({"at": pa.now()}, **line)) + "\n")


def recorded(ledger, address, info=None):
    """(task, entry) of the worker the ledger records at this address, or (None, None). When the address
    is recorded more than once (a core restart can hand an old address out again), an entry not yet
    finished comes first, and among those the one whose name is the live terminal's name."""
    found = [(t, w) for t in ledger.get("tasks", []) for w in t.get("workers") or [] if w.get("address") == address]
    live_name = (info or {}).get("name")
    found.sort(key=lambda tw: (bool(tw[1].get("finished")), not (live_name and tw[1].get("name") == live_name)))
    return found[0] if found else (None, None)


def read_terminal(address):
    """(hc get record, None); ({}, None) when hc says there is no such terminal; (None, why) when hc
    cannot tell. `pa.hc_get` gives {} for any hc error, so an empty answer is checked with `hc ls --all`."""
    info = pa.hc_get(address)
    if info:
        return info, None
    try:
        listed = json.loads(pa.call(["hc", "ls", "--all", "--json"])).get("terminals", [])
    except (pa.Problem, ValueError, AttributeError):
        return None, "hc did not answer"
    if any(t.get("address") == address for t in listed):
        return None, "hc get failed, but hc ls lists it"
    return {}, None


def worker_label(address, entry, info):
    return "{} ({})".format(address, entry.get("name") or (info or {}).get("name") or "unnamed")


def worker_start(entry, info):
    """When the worker started (epoch seconds): the later of the ledger's `started` (the agent writes it) and
    hc's created_ms (hc records it), so a wrong early `started` cannot make an older file count; None if neither."""
    known = []
    if entry.get("started"):
        stamp = pa.parse_time(str(entry["started"]))
        if stamp:
            known.append(stamp)
    created = (info or {}).get("created_ms")
    if isinstance(created, (int, float)) and created > 0:
        known.append(created / 1000.0)
    return max(known) if known else None


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def identity_refusal(address, task, entry, info):
    """The terminal at this address is no longer the recorded worker, or the person said to keep it."""
    if info:
        got, want = info.get("name") or "", entry.get("name")
        if (got != want) if want else not got.startswith(str(task.get("id")) + "-"):
            return "name", "{} is now a different terminal ({}), not {}; nothing was closed".format(
                address, got or "unnamed", want or "a worker of " + str(task.get("id")))
    if entry.get("keep"):
        return "keep", '{} is marked keep ({}: "{}"); only the person closes it, with the × in the panel'.format(
            worker_label(address, entry, info), entry.get("keptAt"), entry.get("keepQuote"))
    return None


status_word = pa.status_word  # one reading of hc status, shared with pa-pass


def status_refusal(address, entry, info):
    """Only an idle, done, exited or gone worker is closed."""
    if not info:
        return None
    status = status_word(info)
    if status == "working":
        return "working", "{} is working; close it after its report".format(worker_label(address, entry, info))
    if status == "blocked":
        return "blocked", "{} is blocked on a question or a permission; bring that to the person, do not close it".format(
            worker_label(address, entry, info))
    if status in CLOSABLE or (not status and info.get("state") == "finished"):
        return None
    return "status", "{} has status {}; nothing was closed".format(address, status or "none")


def own_file(name):
    """The files pa-hooks install writes into a worktree: never counted as work."""
    return name in (SETTINGS, TASK_FILE) or name.startswith(SETTINGS + ".bak-pa-hooks")


def status_files(path):
    """[(XY status, path)] of the uncommitted files in a git checkout, every untracked file listed
    whatever the repository's own config, without pa-hooks' own files; None if git cannot tell.
    Ignored files are not seen."""
    try:
        # --no-optional-locks (t-131): never the index lock, never an index refresh, in a worktree someone works in
        r = subprocess.run(["git", "--no-optional-locks", "-C", path, "status", "--porcelain", "-z", "--untracked-files=all", "--ignore-submodules=none"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    files, parts, i = [], r.stdout.split("\0"), 0
    while i < len(parts):
        entry, i = parts[i], i + 1
        if len(entry) < 4:
            continue
        if entry[0] in "RC" or entry[1] in "RC":
            i += 1  # a rename or copy: its old path follows
        if not own_file(entry[3:]):
            files.append((entry[:2].strip(), entry[3:]))
    return files


def uncommitted_refusal(path, names_known=True, count=None):
    """A refusal for a checkout with uncommitted files, or None."""
    files = status_files(path)
    if files is None:
        return "unreadable", "cannot tell whether {} holds uncommitted work (git status failed); nothing was closed".format(path)
    names = [f for _s, f in files]
    count = max(count or 0, len(names))
    if count:
        listed = names[:5] + (["+{} more".format(len(names) - 5)] if len(names) > 5 else [])
        return "uncommitted", "{} has {} uncommitted file(s){}; have them committed or reported first. Nothing was closed".format(
            path, count, " ({})".format(", ".join(listed)) if listed else "")
    return None


def worktree_refusal(task, profile, info=None, entry=None):
    """(refusal or None, what was checked, what could not be seen). It looks at the worker's own worktree
    (worker_tree: its entry's `worktree`, else the task's main one; never a sibling job's), each repository a
    profile kind lists, too, and at the git checkout the worker's terminal runs in.
    A worktree that is gone (or none) is fine: there is nothing in it to lose."""
    checked, unseen = [], []
    path = worker_tree(task, entry)
    if path and os.path.exists(path):
        facts = worktree_facts(path, profile)
        custom = (profile or {}).get("worktree") or {}
        if not facts:
            why = ("the profile's worktree status script failed" if custom.get("marker") and os.path.exists(os.path.join(path, custom["marker"]))
                   else "not a git worktree")
            return ("unreadable", "cannot tell whether {} holds uncommitted work ({}); nothing was closed".format(path, why)), checked, unseen
        if facts.get("unreadable"):
            return ("unreadable", "cannot tell whether {} holds uncommitted work ({}); nothing was closed".format(
                path, facts["unreadable"])), checked, unseen
        if facts.get("remove"):  # the profile's own kind: its script's count, and each repository it lists
            for repo in facts.get("repos") or []:
                refusal = uncommitted_refusal(repo)
                if refusal:
                    return refusal, checked, unseen
                checked.append(repo)
            if facts["uncommitted"]:
                return ("uncommitted", "{} has {} uncommitted file(s); have them committed or reported first. Nothing was closed".format(
                    path, facts["uncommitted"])), checked, unseen
            if not facts.get("repos"):
                unseen.append("{} is checked by its profile's script only (it lists no repositories)".format(path))
            checked.append(path)
        else:
            refusal = uncommitted_refusal(path)
            if refusal:
                return refusal, checked, unseen
            checked.append(path)
    cwd = (info or {}).get("cwd") or ((info or {}).get("foreground") or {}).get("cwd")
    if cwd and not any(inside(cwd, c) for c in checked):
        cwd = os.path.realpath(cwd)
        code, top, _ = git(cwd, "rev-parse", "--show-toplevel") if os.path.isdir(cwd) else (1, "", "")
        if code or not top:
            unseen.append("{} is not in a git checkout".format(cwd))
        elif not any(inside(top, c) for c in checked):
            refusal = uncommitted_refusal(os.path.realpath(top))
            if refusal:
                return refusal, checked, unseen
            checked.append(os.path.realpath(top))
    return None, checked, unseen


def checked_note(checked, unseen):
    return "Checked for uncommitted work: {}; ignored files are not seen{}.".format(
        ", ".join(checked) or "none (no worktree, and no git checkout where it ran)",
        "; not seen: " + "; ".join(unseen) if unseen else "")


def report_problem(folder, rel, given, address, start):
    """Why a file in the evidence folder cannot stand for this worker's report, or None."""
    if rel in ORCHESTRATOR_FILES:
        return "{} is the orchestrator's own file, not a worker's report; name the file that holds this worker's report".format(given)
    if tool_file(os.path.basename(rel)):
        return "{} is written by the Project Agent's tools, not a worker's report; name the file that holds this worker's report".format(given)
    if start is not None:
        written = os.path.getmtime(os.path.join(folder, rel))
        if written < start:
            return "evidence {} was last written before {} started ({} < {}); name the file that holds this worker's report".format(
                given, address, iso(written), iso(start))
    return None


def report_path(directory, task_id, address, given, start=None):
    """The report file the agent read, relative to evidence/<task>/. It must be inside that folder, not
    empty, not the orchestrator's or the tools' own file, and written after the worker started."""
    if not given:
        raise pa.Problem("pa-worker close needs --evidence <file>: the report you read, in evidence/{}/".format(task_id))
    folder = os.path.realpath(os.path.join(directory, "evidence", task_id))
    path = os.path.realpath(given if os.path.isabs(given) else os.path.join(folder, given))
    if not path.startswith(folder + os.sep):
        raise pa.Problem("{} is not in {}'s task evidence folder evidence/{}/".format(given, address, task_id))
    if not os.path.isfile(path):
        raise pa.Problem("evidence {} is missing".format(given))
    with open(path, "rb") as f:
        if not f.read().strip():
            raise pa.Problem("evidence {} is empty; read the report before closing".format(given))
    rel = os.path.relpath(path, folder)
    problem = report_problem(folder, rel, given, address, start)
    if problem:
        raise pa.Problem(problem)
    return rel


def end_worker(directory, ledger, task, entry, address, info, report, by, trigger, actor=None, why=None):
    """Ends one worker whose checks passed: kill if live, rm, then mark its ledger entry and journal
    it. The caller holds the ledger lock, re-read the ledger and re-checked the status (`info`, the
    `hc get` it checked; empty when the terminal is already gone). A kill that leaves the terminal
    live raises, and nothing is recorded. Returns the line to print. Never touches the worktree, the
    branch, the task or the evidence. `by` goes into the entry's closedBy; `actor` (default: `by`) is
    who the journal line says ran it."""
    note, live = "", False
    try:
        if info and info.get("state") == "live":
            pa.call(["hc", "kill", address], check=False)
            live = pa.hc_get(address).get("state") == "live"
        if info and not live:
            pa.call(["hc", "rm", address], check=False)
            note = " (ended {} but hc rm did not remove its record)".format(address) if pa.hc_get(address) else ""
    except pa.Problem as e:  # t-136 (t-133 RL4): hc did not answer (the waiter's CALL_TIMEOUT); the kill may have landed
        raise Refused("unsure", "{}: {} while it was being ended; it may have been closed".format(address, e))
    if live:
        raise pa.Problem("hc kill did not end {} (it is still live); nothing was recorded".format(address))
    stamp = pa.now()
    entry.update(finished=True, closed=stamp, closedBy=by, report=report)
    task["updated"] = stamp
    pa.write_json(os.path.join(directory, "ledger.json"), ledger)
    name = entry.get("name") or "unnamed"
    append_journal(directory, {"by": actor or by, "trigger": trigger, "task": task.get("id"),
                               "why": why or "closed worker {} ({}) after reading its report {}".format(address, name, report)})
    costs = pa.costs_module()  # t-009: one closed event for the space's costs; never changes what close does
    if costs:
        try:
            costs.record_closed(directory, address, "pa-worker close" + (" --card" if trigger == "leftovers" else ""))
        except Exception:  # noqa: BLE001
            pass
    return "Closed worker {} ({}, task {}); its worktree and branch are untouched.{}".format(address, name, task.get("id"), note)


def unrecorded(address):
    return pa.Problem("{} is not a recorded worker of this space; nothing was closed (if it is yours, close it in Herdr)".format(address))


class Refused(pa.Problem):
    """A close refused on the terminal's identity or status; `kind` is the refusal's first word (t-042)."""

    def __init__(self, kind, text):
        super().__init__(text)
        self.kind = kind


def close_worker(directory, agent, profile, address, evidence, card_id=None, trigger="close", stop=None):
    """pa-worker close <address> --evidence F (spec 3.2 and 3.3), or --card <id>: the person's answer on a
    leftovers card stands in for the evidence file (card d-031). Returns the lines to print. stop(info): the
    --when-idle waiter's own refusal ((kind, text) or None), checked with each status read, the last one under the
    ledger lock right before the kill (t-133)."""
    if "/" in address:
        raise pa.Problem("{} is on another machine; pa-worker close runs on the machine the space runs on".format(address))
    if address == agent.get("terminal"):
        raise pa.Problem("that is the Project Agent itself; it ends when its space is closed")
    info, why = read_terminal(address)
    task, entry = recorded(read_ledger(directory), address, info)
    if not entry:
        raise unrecorded(address)
    if info is None:
        raise pa.Problem("cannot read {}'s state from hc ({}); nothing was closed".format(address, why))
    refusal = identity_refusal(address, task, entry, info) or (stop and stop(info))
    if refusal:
        raise Refused(*refusal)
    if entry.get("finished") and not info:
        return ["{} is already closed.".format(address)]
    card = leftovers_card(directory, card_id) if card_id else None
    if card:
        problem = card_refusal(card, pa.card_name(directory, card["id"]), address, task, entry, info)
        if problem:
            raise pa.Problem(problem)
        report = "card " + pa.card_name(directory, card_id)
    else:
        report = report_path(directory, task["id"], address, evidence, worker_start(entry, info))
    refusal = status_refusal(address, entry, info)
    if refusal:
        raise Refused(*refusal)
    refusal, checked, unseen = worktree_refusal(task, profile, info, entry)
    if refusal:
        raise pa.Problem(refusal[1])
    by = "agent" if by_an_agent() else "person"
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        info, why = read_terminal(address)
        task, entry = recorded(ledger, address, info)
        if not entry:
            raise unrecorded(address)
        if info is None:
            raise pa.Problem("cannot read {}'s state from hc ({}); nothing was closed".format(address, why))
        refusal = identity_refusal(address, task, entry, info) or (stop and stop(info)) or status_refusal(address, entry, info)
        if refusal:
            raise Refused(*refusal)
        if card:
            problem = card_refusal(card, pa.card_name(directory, card["id"]), address, task, entry, info)
            if problem:
                raise pa.Problem(problem)
        if entry.get("finished") and not info:  # closed meanwhile (another pa-worker close)
            return ["{} is already closed.".format(address)]
        if card:
            line = end_worker(directory, ledger, task, entry, address, info, report, by, "leftovers",
                              why="closed worker {} ({}) on the person's answer to card {}".format(address, entry.get("name") or "unnamed", card_id))
        else:
            line = end_worker(directory, ledger, task, entry, address, info, report, by, trigger)
    return [line, checked_note(checked, unseen)]


# ---- pa-worker close --when-idle (t-042) ------------------------------------------------------
# A worker that reported is often still finishing its turn when the agent closes it. With --when-idle
# that refusal (and only that one) leaves one detached waiter: the same command with --idle-waiter,
# which runs close_worker again, every guard included, until the worker is idle or the limit is reached.
# It journals what happened and sends no hc message, so it starts no Project Agent pass. A worker that
# becomes blocked is never closed: it is left for the person.

WHEN_IDLE_LIMIT = 600  # seconds the waiter waits, at most (awake time and wall-clock time both, t-133)
WHEN_IDLE_POLL = 5  # seconds between its checks
WHEN_IDLE_HC_TIMEOUT = 30  # seconds one hc call of the waiter may take (t-133: a hung hc cannot hold it, or the lock)


WHEN_IDLE_START_GRACE = 60  # seconds a .starting marker counts as a waiter that has not yet taken its lock (t-136)


def idle_file(directory, address, ext):
    return os.path.join(directory, ".close-when-idle-{}.{}".format(re.sub(r"[^A-Za-z0-9_-]", "_", address), ext))


def spawn_idle_closer(directory, space, address, report, turn_ms=None):
    """Starts the waiter in its own session, detached from the caller, with no terminal input or output. turn_ms: hc's
    status_ms of the working turn it waits for (t-133)."""
    argv = [sys.executable, os.path.abspath(sys.argv[0]), "close", address, "--evidence", report, "--space", space, "--idle-waiter"]
    if turn_ms is not None:
        argv += ["--turn-ms", str(turn_ms)]
    subprocess.Popen(argv, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)


def close_when_idle(directory, agent, profile, space, address, evidence):
    """pa-worker close <address> --evidence F --when-idle: close now, or leave a waiter if it is only working."""
    try:
        return close_worker(directory, agent, profile, address, evidence)
    except Refused as e:
        if e.kind != "working":
            raise
    task, entry = recorded(read_ledger(directory), address)
    try:
        os.unlink(idle_file(directory, address, "cancel"))  # a new --when-idle: an old cancel no longer applies
    except FileNotFoundError:
        pass
    turn = pa.hc_get(address).get("status_ms")
    report = report_path(directory, task["id"], address, evidence)
    starting = idle_file(directory, address, "starting")  # t-136 (t-133 RL3): a cancel before the child holds its lock
    with open(starting, "w") as f:
        f.write(pa.now() + "\n")
    try:
        spawn_idle_closer(directory, space, address, report,
                          turn_ms=turn if isinstance(turn, (int, float)) and not isinstance(turn, bool) else None)
    except BaseException:
        os.unlink(starting)
        raise
    return ["{} is working; it will be closed once it is idle (checked every {} s, for up to {} min), under the same checks, "
            "and the result journaled (trigger close-when-idle). Nothing more to do for it. To send it a follow-up "
            "first, run pa-worker close {} --cancel-when-idle.".format(
                worker_label(address, entry, None), WHEN_IDLE_POLL, int(WHEN_IDLE_LIMIT // 60), address)]


def idle_stop(directory, address, turn_ms):
    """The waiter's own refusals (t-133): a cancel by the Project Agent, or a new turn (another status_ms while working)."""
    def stop(info):
        if os.path.exists(idle_file(directory, address, "cancel")):
            return "cancelled", "{}: the close was cancelled (pa-worker close --cancel-when-idle)".format(address)
        if turn_ms is not None and info and status_word(info) == "working" and info.get("status_ms") not in (None, turn_ms):
            return "turn", "{}: a new turn began after --when-idle (a follow-up)".format(address)
        return None
    return stop


def wait_idle(directory, agent, profile, address, evidence, turn_ms=None):
    """The waiter: one per worker (a lock in the space folder; a second one leaves at once). Every refusal
    but `working` ends it, and so does the limit; the close journals itself, anything else is journaled here."""
    import fcntl
    with open(idle_file(directory, address, "lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return
        try:
            os.unlink(idle_file(directory, address, "starting"))  # its lock now says it is here
        except FileNotFoundError:
            pass
        saved, pa.CALL_TIMEOUT = pa.CALL_TIMEOUT, WHEN_IDLE_HC_TIMEOUT
        try:
            kind, text = waiting(directory, agent, profile, address, evidence, turn_ms)
        finally:
            pa.CALL_TIMEOUT = saved
            try:
                os.unlink(idle_file(directory, address, "cancel"))
            except FileNotFoundError:
                pass
    if kind is None:
        return
    if kind == "working":
        text = "{} still working after {} s".format(address, WHEN_IDLE_LIMIT)
    what = {"blocked": "left for the person; not closed",
            "unsure": "run pa-worker close {} again to record it".format(address)}.get(kind, "not closed")
    task, _entry = recorded(read_ledger(directory), address)
    append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "close-when-idle",
                               "task": (task or {}).get("id"), "why": "{}: {} (pa-worker close --when-idle)".format(text, what)})


def waiting(directory, agent, profile, address, evidence, turn_ms):
    """The waiter's loop: (None, None) once closed, else (refusal kind, text)."""
    stop = idle_stop(directory, address, turn_ms)
    deadline, wall = time.monotonic() + WHEN_IDLE_LIMIT, time.time() + WHEN_IDLE_LIMIT
    while True:
        try:
            close_worker(directory, agent, profile, address, evidence, trigger="close-when-idle", stop=stop)
            return None, None
        except Refused as e:
            if e.kind == "working" and time.monotonic() < deadline and time.time() < wall:
                time.sleep(WHEN_IDLE_POLL)
                continue
            return e.kind, str(e)
        except Exception as e:  # noqa: BLE001 (detached: nobody sees a traceback, so it is journaled)
            return "error", str(e) or type(e).__name__


def cancel_when_idle(directory, address):
    """pa-worker close <address> --cancel-when-idle (t-133): the waiter left by --when-idle closes nothing. Written under
    the ledger lock, which the waiter's last check before the kill holds too: the cancel lands first, or it was closed."""
    import fcntl
    with ledger_lock(directory):
        # t-136 (t-133 RL3): spawned, and not yet holding its lock. Read before the lock probe: the waiter locks first and
        # then unlinks the marker, so a marker gone here means the lock is already held when the probe below runs.
        try:
            running = time.time() - os.stat(idle_file(directory, address, "starting")).st_mtime < WHEN_IDLE_START_GRACE
        except OSError:
            running = False
        with open(idle_file(directory, address, "lock"), "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock, fcntl.LOCK_UN)
            except OSError:
                running = True
        task, entry = recorded(read_ledger(directory), address)
        done = entry and entry.get("finished")
        if running and done:  # the waiter closed it and has not yet left its lock: nothing is left to cancel
            return ["{}: already closed by close --when-idle; nothing to cancel.".format(address)]
        if not running:
            return ["{}: no pa-worker close --when-idle is waiting for {}; nothing to cancel{}.".format(
                address, address, " (it is already closed)" if done else "")]
        with open(idle_file(directory, address, "cancel"), "w") as f:
            f.write(pa.now() + "\n")
        append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "close-when-idle",
                                   "task": (task or {}).get("id"),
                                   "why": "{}: close --when-idle cancelled; the worker stays open".format(address)})
    return ["{}: close --when-idle cancelled; the worker stays open (close it later with pa-worker close).".format(address)]


def keep_worker(directory, agent, address, quote, off):
    """pa-worker keep <address> --quote "<the person's words>" [--off] (spec 3.5). Both ways need the
    person's own words, stored and journaled as given. It only marks the ledger entry; it reopens nothing."""
    if "/" in address:
        raise pa.Problem("{} is on another machine; pa-worker keep runs on the machine the space runs on".format(address))
    if address == agent.get("terminal"):
        raise pa.Problem("that is the Project Agent itself; it ends when its space is closed")
    if not (quote or "").strip():
        raise pa.Problem('pa-worker keep{} needs --quote "<the person\'s own words>"'.format(" --off" if off else ""))
    quote = quote.strip()
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        task, entry = recorded(ledger, address)
        if not entry:
            raise pa.Problem("{} is not a recorded worker of this space; nothing was marked".format(address))
        name = entry.get("name") or "unnamed"
        if off and not entry.get("keep"):
            print("{} is not marked keep.".format(address))
            return
        stamp = pa.now()
        if off:
            entry.update(keep=False, unkeptAt=stamp, unkeepQuote=quote)
            why = 'the person said {} may be closed again: "{}"'.format(address, quote)
        else:
            entry.update(keep=True, keptAt=stamp, keepQuote=quote)
            why = 'the person asked to keep {} open: "{}"'.format(address, quote)
        task["updated"] = stamp
        pa.write_json(os.path.join(directory, "ledger.json"), ledger)
        append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "keep", "task": task.get("id"), "why": why})
    print("{} ({}, task {}) {}.".format(address, name, task.get("id"), "is no longer kept" if off else "is marked keep: it is not closed by the agent"))


LEFTOVERS_PER_CARD = 10  # workers on one leftovers card, at most; fewer when their lines pass CONTEXT_MAX
CLOSE_ALL, CLOSE_NONE = "Close all listed", "Close none"


def worker_words(address, name):
    """Patterns for the worker's address and name, as whole words."""
    words = [r"(?<![A-Za-z0-9]){}(?![A-Za-z0-9])".format(re.escape(address))]
    if name:
        words.append(r"(?<![A-Za-z0-9-]){}(?![A-Za-z0-9-])".format(re.escape(name)))
    return words


def line_text(line):
    return " ".join(str(v) for k, v in sorted(line.items()) if k != "at" and isinstance(v, (str, int, float)))


def read_journal(directory):
    lines = []
    for raw_line in pa.read_text(os.path.join(directory, "journal.jsonl")).splitlines():
        try:
            line = json.loads(raw_line)
        except ValueError:
            continue
        if isinstance(line, dict):
            lines.append(line)
    return lines


def idle_for(info, now=None):
    """'3 h' since hc last saw the status change (status_ms), or 'unknown'."""
    changed = (info or {}).get("status_ms")
    if not isinstance(changed, (int, float)) or changed <= 0:
        return "unknown"
    seconds = max(0, int((now or time.time()) - changed / 1000.0))
    for unit, size in (("d", 86400), ("h", 3600), ("min", 60)):
        if seconds >= size:
            return "{} {}".format(seconds // size, unit)
    return "{} s".format(seconds)


def uncommitted_in(task, profile, entry=None):
    """(worktree path or None, uncommitted count or None when it cannot be read, file names), for the worker's
    own worktree (worker_tree)."""
    path = worker_tree(task, entry)
    if not path:
        return None, 0, []
    if not os.path.exists(path):
        return path, 0, []
    facts = worktree_facts(path, profile)
    if not facts or facts.get("unreadable"):
        return path, None, []
    if facts.get("remove"):
        return path, facts["uncommitted"], []
    files = status_files(path)
    return (path, None, []) if files is None else (path, len(files), [clean(f) for _s, f in files])


def leftover_list(directory, agent, profile, ledger):
    """The old-style workers to put on the card, and the ones held back with why. It reads only: hc get,
    git status, the journal. The last journal line naming a worker is quoted for the person, never read."""
    journal = read_journal(directory)
    listed, held = [], []
    for task in ledger.get("tasks", []):
        for entry in task.get("workers") or []:
            address = entry.get("address") or ""
            if entry.get("finished") or not address or address == agent.get("terminal"):
                continue
            base = {"address": address, "name": entry.get("name"), "task": task.get("id")}
            if "/" in address:
                held.append(dict(base, why="on another machine"))
                continue
            info = pa.hc_get(address)
            if entry.get("keep"):
                held.append(dict(base, why="marked keep"))
                continue
            refusal = identity_refusal(address, task, entry, info) or status_refusal(address, entry, info)
            if refusal:
                why = {"name": "the address now names another terminal ({})".format(clean(info.get("name") or "unnamed")),
                       "working": "working", "blocked": "blocked"}.get(refusal[0], "status {}".format(clean(status_word(info) or "none")))
                held.append(dict(base, why=why))
                continue
            path, count, files = uncommitted_in(task, profile, entry)
            last = None
            for line in journal:
                if any(re.search(w, line_text(line)) for w in worker_words(address, entry.get("name"))):
                    last = line
            listed.append(dict(base, name=clean(entry.get("name")), title=clean(task.get("title")), taskState=clean(task.get("state")),
                               role=clean(entry.get("role") or "worker"), state="gone" if not info else clean(status_word(info) or info.get("state")),
                               idle="gone" if not info else idle_for(info), worktree=path, uncommitted=count, uncommittedFiles=files[:50],
                               lastLine={k: cut(clean(last.get(k)), 300) for k in ("at", "trigger", "why") if last.get(k) is not None} if last else None))
    return listed, held


def leftover_line(w):
    tree = ("; uncommitted: cannot read {}".format(w["worktree"]) if w["uncommitted"] is None else
            "; uncommitted: {} in {}{}".format(w["uncommitted"], w["worktree"], " ({})".format(", ".join(cut_path(f) for f in w["uncommittedFiles"][:5])
                                                                                       + (", …" if w["uncommitted"] > 5 else "")) if w["uncommittedFiles"] else "")
            if w["uncommitted"] else "; nothing uncommitted" if w["worktree"] else "; no worktree")
    head = '{} {} ({}, {} "{}" {}): {}, idle {}{}'.format(w["address"], w["name"] or "unnamed", w["role"], w["task"], cut(w["title"], 60),
                                                         w["taskState"], w["state"], w["idle"], tree)
    last = w.get("lastLine")
    quoted = ('  last journal line naming it (quoted, not read): "{}" ({}, {})'.format(cut(last.get("why", ""), 160), last.get("at", "?"),
                                                                                       last.get("trigger", "?")) if last else "  no journal line names it")
    return [head, quoted]


def leftovers_card_text(listed, held):
    """(the workers on the card, its context). A card holds only the workers whose lines it shows in full:
    at most LEFTOVERS_PER_CARD, and no more than fit in CONTEXT_MAX with the header and the footer. The
    panel shows the whole context, so what "Close all listed" can close is exactly what the person saw."""
    header = "Workers from before the one-worker-per-job change. Nothing is closed yet."
    held_line = ("Not listed (the agent closes them later, after their reports): " + ", ".join(
        "{} ({})".format(h["address"], h["why"]) for h in held)) if held else ""
    held_line = cut(held_line, 400)
    shown, body = [], []
    for w in listed[:LEFTOVERS_PER_CARD]:
        lines = leftover_line(w)
        more = len(listed) - len(shown) - 1
        footer = ([("{} more old-style workers did not fit on this card; they come on the next card, once this one is "
                    "answered.").format(more)] if more else []) + ([held_line] if held_line else [])
        if len("\n".join([header] + body + lines + footer)) > CONTEXT_MAX and shown:
            break
        shown.append(w)
        body += lines
    more = len(listed) - len(shown)
    footer = ([("{} more old-style workers did not fit on this card; they come on the next card, once this one is "
                "answered.").format(more)] if more else []) + ([held_line] if held_line else [])
    return shown, "\n".join([header] + body + footer)[:CONTEXT_MAX]


def shown_before(directory, policy):
    """Workers on earlier leftovers cards that the person answered: they are not offered again."""
    seen = set()
    for card_id in (policy or {}).get("cards") or []:
        card = pa.read_json(pa.card_file(directory, card_id)) or {}
        if card.get("status") == "answered":
            seen |= {(w.get("address"), w.get("task"), w.get("name")) for w in card.get("workers") or []}
    return seen


def close_leftovers(directory, agent, profile, dry_run):
    """pa-worker close --leftovers [--dry-run], as the person decided on card d-031: put the recorded workers
    from before one-worker-per-job that are idle and not finished on a decision card, one card at a time, and
    close nothing; `pa-worker close --card` does that after the person answers it in the panel. The first run
    sets workerPolicy. A later run prints the last card's step first (leftovers_next) and opens the next card
    only once that card needs nothing more; else it says it already ran."""
    ledger = read_ledger(directory)
    policy = ledger.get("workerPolicy")
    if policy:
        last_id = policy.get("card")
        last = pa.read_json(pa.card_file(directory, last_id)) if last_id else None
        step, open_next = leftovers_next(pa.card_name(directory, last_id), last)
        if not open_next:
            print("--leftovers already ran (workerPolicy since {}; card {}{}); nothing was done.".format(
                policy.get("since"), pa.card_name(directory, last_id) or "none",
                " is open: the person answers it first" if last and last.get("status") == "open" else ""))
        if step:
            print(step)
        if not open_next:
            return
    seen = shown_before(directory, policy)
    listed, held = leftover_list(directory, agent, profile, ledger)
    listed = [w for w in listed if (w["address"], w["task"], w["name"]) not in seen]
    on_card, context = leftovers_card_text(listed, held)
    cards = list((policy or {}).get("cards") or [])
    if dry_run:
        for w in on_card:
            print("would list {} ({}, {}): {}".format(w["address"], w["name"] or "unnamed", w["task"], leftover_line(w)[0].split(": ", 1)[1]))
        if len(listed) > len(on_card):
            print("{} more would wait for the next card".format(len(listed) - len(on_card)))
        for h in held:
            print("not listed {} ({}, {}): {}".format(h["address"], h.get("name") or "unnamed", h["task"], h["why"]))
        if not listed:
            print("No old-style workers to list.")
        return
    by = "agent" if by_an_agent() else "person"
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        # a run that wrote its card but not workerPolicy left it open: that card is the one, not a second
        known = set(cards) | {(policy or {}).get("card")}
        unrecorded = [cid for cid, c in pa.open_card_files(directory) if c.get("kind") == "leftovers" and cid not in known]
        existing = unrecorded[0] if on_card and unrecorded else None
        opened = bool(on_card) and not existing
        card_id = existing or (pa.new_card_id(directory) if opened else None)
        path = pa.card_file(directory, card_id) if opened else None
        if opened:
            before = carried(pa.read_json(pa.card_file(directory, last_id)) if policy and last_id else None)
            pa.write_card(directory, path, dict(dict(before, previousCard=last_id) if before else {}, **{
                "id": card_id, "kind": "leftovers", "task": None,
                "question": "Close the {} worker(s) left from before one-worker-per-job that are listed here?".format(len(on_card)),
                "context": context,
                "options": [{"label": CLOSE_ALL, "detail": "The listed workers are closed. One marked keep, working, waiting, with uncommitted "
                             "files or changed since this card is left open. Their worktrees, branches, tasks and evidence stay. Leave the "
                             "note empty: a note closes nothing."},
                            {"label": CLOSE_NONE, "detail": "Leave them. The agent closes each later, once it has read its report."}],
                "evidence": [], "recommendation": None, "status": "open", "answer": None, "note": None,
                "workers": on_card, "more": len(listed) - len(on_card), "notListed": held, "created": pa.now(), "answered": None}))
        ledger["workerPolicy"] = dict(policy or {"style": "per-job", "since": pa.now()},
                                      card=card_id or (policy or {}).get("card"), cards=cards + ([card_id] if card_id else []))
        pa.write_json(os.path.join(directory, "ledger.json"), ledger)
        append_journal(directory, {"by": by, "trigger": "leftovers", "why": "listed {} old-style worker(s) on card {} for the person: {}; {} wait for "
                                   "the next card; not listed: {}; nothing was closed".format(
                                       len(on_card), card_id if opened else "(none)", ", ".join(w["address"] for w in on_card) or "none",
                                       len(listed) - len(on_card), ", ".join("{} ({})".format(h["address"], h["why"]) for h in held) or "none")})
    for w in on_card:
        print("listed {} ({}, {}): {}".format(w["address"], w["name"] or "unnamed", w["task"], leftover_line(w)[0].split(": ", 1)[1]))
    if len(listed) > len(on_card):
        print("{} more wait for the next card: once {} is answered, run pa-worker close --leftovers again".format(len(listed) - len(on_card), pa.card_name(directory, card_id)))
    for h in held:
        print("not listed {} ({}, {}): {}".format(h["address"], h.get("name") or "unnamed", h["task"], h["why"]))
    if not on_card:
        print("No old-style workers to list; no card opened. workerPolicy is set (per-job).")
    elif opened:
        print("opened card {} for the person; nothing was closed. workerPolicy is set (per-job).".format(pa.card_name(directory, card_id)))
        print("Tell the person it is there; they answer it in the panel only. " + leftovers_steps(pa.card_name(directory, card_id)))
    else:
        print("card {} exists already; nothing was closed.".format(pa.card_name(directory, card_id)))
        print(leftovers_steps(pa.card_name(directory, card_id)))


def leftovers_steps(card_id):
    return ('Answered Close all listed: run pa-worker close --card {} (it skips a worker marked keep or changed since); a note '
            'or an Other answer closes nothing and withdraws it: ask the person to say "keep tNN" for the ones to keep; Close '
            'none: close each later, once read. Then run pa-worker close --leftovers again.'.format(card_id))


def leftovers_next(card_id, card):
    """(the step to print for the latest leftovers card, or None; whether to open the next card). The next card
    opens only once this one needs nothing more from the agent, so its own step is never skipped."""
    status = (card or {}).get("status")
    if status == "withdrawn":
        return None, True
    if status == "open":
        return leftovers_steps(card_id), False
    if status != "answered":
        return None, False
    more = bool(card.get("more"))
    if card.get("closedByCard"):
        return None, more
    acts = "in conversation" not in str(card.get("answeredBy") or "") and (pa.is_other(card) or card.get("answer") == CLOSE_ALL)
    return answered_step(card_id, card), more and not acts


def answered_step(card_id, card):
    """The one step left on an answered leftovers card; none of them sends the agent back to --leftovers."""
    # Mirrors leftovers_card: name close --card only for an answer it acts on (closes, or withdraws for a new card).
    if "in conversation" in str(card.get("answeredBy") or ""):
        return "Card {} was answered in conversation, not in the panel: close each worker later, once read.".format(card_id)
    if pa.is_other(card) or (card.get("answer") == CLOSE_ALL and str(card.get("note") or "").strip()):
        return "Answered with a note or Other: run pa-worker close --card {}; it closes nothing and withdraws the card.".format(card_id)
    if card.get("answer") == CLOSE_ALL:
        return "Answered Close all listed: run pa-worker close --card {} (it skips a worker marked keep or changed since).".format(card_id)
    return "Answered {}: close each worker later, once read.".format(card.get("answer"))


def leftovers_card(directory, card_id):
    """The answered leftovers card that lets `pa-worker close --card` close workers, or a refusal."""
    path = pa.card_file(directory, card_id) if pa.ID.match(card_id or "") else None
    card = pa.read_json(path) if path else None
    if not card or card.get("kind") != "leftovers":
        raise pa.Problem("no leftovers card {}; nothing was closed".format(pa.card_name(directory, card_id)))
    if card.get("status") == "open":
        raise pa.Problem("card {} is not answered yet; the person answers it in the panel. Nothing was closed".format(pa.card_name(directory, card_id)))
    if card.get("status") != "answered":
        raise pa.Problem("card {} is {}; nothing was closed".format(pa.card_name(directory, card_id), card.get("status")))
    if "in conversation" in str(card.get("answeredBy") or ""):
        raise pa.Problem("card {} is answered in the panel only; nothing was closed".format(pa.card_name(directory, card_id)))
    if pa.is_other(card):
        # The person's own words are never parsed, as a note: close nothing, withdraw, and the next sweep asks again.
        words = cut(clean(card.get("note")), 200)
        pa.keep_previous(card, pa.OTHER)
        card.update(status="withdrawn", answer=None, answeredBy="pa-worker close: withdrawn", withdrawnAt=pa.now())
        card.pop("other", None)
        pa.write_card(directory, path, card)
        append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "leftovers",
                                   "why": "withdrew card {}: it was answered Other ({}); nothing was closed".format(card_id, words)})
        raise pa.Problem('card {} was answered Other, in the person\'s own words: "{}". Nothing was closed; the words are not read by '
                         'this tool. Act on them (ask the person to say "keep tNN" for each worker to keep), then run pa-worker close '
                         '--leftovers to ask again on a new card.'.format(pa.card_name(directory, card_id), words))
    if card.get("answer") != CLOSE_ALL:
        raise pa.Problem("card {} was answered {!r}; nothing was closed".format(pa.card_name(directory, card_id), card.get("answer")))
    if str(card.get("note") or "").strip():
        # A note is never parsed: it could name a worker to keep in any words. Close nothing and ask again.
        pa.keep_previous(card, card.get("answer"))
        card.update(status="withdrawn", answer=None, answeredBy="pa-worker close: withdrawn", withdrawnAt=pa.now())
        pa.write_card(directory, path, card)
        append_journal(directory, {"by": "agent" if by_an_agent() else "person", "trigger": "leftovers",
                                   "why": "withdrew card {}: it was answered with a note ({}); nothing was closed".format(card_id, cut(clean(card["note"]), 200))})
        raise pa.Problem('card {} has a note, so nothing was closed: "{}". The note is not read. Ask the person to say "keep tNN" for each '
                         'worker to keep (pa-worker keep), then run pa-worker close --leftovers to ask again on a new card'.format(
                             pa.card_name(directory, card_id), cut(clean(card["note"]), 200)))
    return card


def card_refusal(card, name, address, task, entry, info):
    """Why this worker is not closed on the card's answer (the card named `name`, as the person reads it): not on
    it, named in its note, or changed since."""
    listed = next((w for w in card.get("workers") or [] if w.get("address") == address and w.get("task") == task.get("id")
                   and w.get("name") == clean(entry.get("name"))), None)
    if not listed:
        return "{} is not on card {}; nothing was closed".format(address, name)
    created = pa.parse_time(str(card.get("created") or ""))
    changed = (info or {}).get("status_ms")
    if info and not isinstance(changed, (int, float)):
        return "activity since card {} opened is unknown (hc gives no status time); not closed".format(name)
    if (listed.get("state") == "gone" and info) or (created and isinstance(changed, (int, float)) and changed / 1000.0 > created):
        return "{} has been active since card {} opened; not closed".format(address, name)
    return None


def close_by_card(directory, agent, profile, card_id):
    """pa-worker close --card <id>: every worker on the answered leftovers card, each through the normal
    guards. A worker that fails one is skipped and listed; the others are closed."""
    card = leftovers_card(directory, card_id)
    for w in card.get("workers") or []:
        try:
            for line in close_worker(directory, agent, profile, w.get("address") or "", None, card_id):
                print(line)
        except pa.Problem as e:
            print("skipped {} ({}, {}): {}".format(w.get("address"), w.get("name") or "unnamed", w.get("task"), e))
    path = pa.card_file(directory, card_id)
    pa.write_card(directory, path, dict(pa.read_json(path) or card, closedByCard=pa.now()))


def mark_removed(task, path, when):
    """Records in a ledger task that the worktree at path (a realpath) was removed: its `worktrees` entry gets
    `removed`, or one is added (path as recorded, its job) when it came from `worktree` or `extraWorktrees`;
    `worktree` becomes null only if it was that one. History is kept; nothing else changes."""
    tree = next((w for w in pa.task_worktrees(task) if w["path"] == path), None)
    real = lambda p: os.path.realpath(os.path.expanduser(p))
    entries = task.get("worktrees")
    marked = False
    if isinstance(entries, list):
        for e in entries:
            if isinstance(e, dict) and isinstance(e.get("path"), str) and e["path"].strip() and real(e["path"]) == path:
                e["removed"] = e.get("removed") or when
                marked = True
    if not marked and tree and (entries is None or isinstance(entries, list)):
        task["worktrees"] = (entries or []) + [{"path": tree["given"], "job": tree["job"], "removed": when}]
    if isinstance(task.get("worktree"), str) and task["worktree"].strip() and real(task["worktree"]) == path:
        task["worktree"] = None


def cmd_worker(args):
    given = args.space or space_from_terminal() or ""
    space = pa.local_id(given)
    if not space:
        raise pa.Problem("pass --space <id>")
    if args.action in ("close", "keep") and "/" in given and not os.path.isdir(pa.space_dir(space)):
        raise pa.Problem("space {} lives on {}; run pa-worker there (its Project Agent does)".format(given, given.split("/")[0]))
    directory, agent, profile = load_context(space)
    if getattr(args, "card", None):
        args.card = pa.card_by_word(directory, args.card)
    if args.action == "close":
        if args.leftovers:
            return close_leftovers(directory, agent, profile, args.dry_run)
        if args.card and not args.address:
            return close_by_card(directory, agent, profile, args.card)
        if args.cancel_when_idle:
            for line in cancel_when_idle(directory, args.address):
                print(line)
            return
        if args.idle_waiter:
            return wait_idle(directory, agent, profile, args.address, args.evidence, args.turn_ms)
        lines = (close_when_idle(directory, agent, profile, space, args.address, args.evidence) if args.when_idle
                 else close_worker(directory, agent, profile, args.address, args.evidence, args.card))
        for line in lines:
            print(line)
        return
    if args.action == "keep":
        return keep_worker(directory, agent, args.address, args.quote, args.off)
    facts, row = worker_facts(directory, agent, profile, args.address)
    if args.action == "info":
        print(json.dumps(facts, indent=2))
        return
    if by_an_agent():  # delete only: close is the agent's
        raise pa.Problem("pa-worker delete is the person's command. To remove a worker or a worktree, ask the person.")
    if facts["address"] == agent.get("terminal"):
        raise pa.Problem("that is the Project Agent itself; it ends when its space is closed")
    did, failed = [], None
    if facts["state"] == "live":
        pa.call(["hc", "kill", facts["address"]], check=False)
    if facts["state"] != "gone":
        pa.call(["hc", "rm", facts["address"]], check=False)
        did.append("Ended and removed worker {} ({}).".format(facts["address"], facts.get("name") or "unnamed"))
    tree = facts.get("worktree")
    if tree and not args.keep_worktree:
        if tree["keep"]:
            did.append("Kept the worktree (keepWorktree is set on the task).")
        elif tree["sharedWith"]:
            did.append("Kept the worktree: still used by {}.".format(", ".join(tree["sharedWith"])))
        elif (tree["uncommitted"] or (tree["removesBranches"] and tree["unpushed"])) and not args.discard:
            did.append("Kept the worktree: it has {} uncommitted file(s) and {} unpushed commit(s); delete again with --discard to lose them.".format(
                tree["uncommitted"], tree["unpushed"]))
        else:
            try:
                did.append(remove_worktree(tree["path"], row["facts"]))
                tree["removed"] = True
                tidy = remove_container(row["given"])
                if tidy:
                    did.append(tidy)
            except pa.Problem as e:  # the worker is ended already: the ledger is still written, the failure said
                failed = "Could not remove the worktree {}: {}".format(tree["path"], e)
                did.append(failed)
                tree["removed"] = not os.path.lexists(tree["path"])  # gone anyway: marked, so no entry names it
    if facts.get("task"):
        with open(os.path.join(directory, ".ledger.lock"), "a") as lock:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = os.path.join(directory, "ledger.json")
            ledger = pa.read_json(path)
            for t in (ledger or {}).get("tasks", []):
                if t.get("id") == facts["task"]:
                    t["workers"] = [w for w in t.get("workers") or [] if w.get("address") != facts["address"]]
                    t["updated"] = pa.now()
                if tree and tree.get("removed") and t.get("id") in tree["tasks"]:  # every task that recorded it
                    mark_removed(t, tree["path"], pa.now())
                    t["updated"] = pa.now()
                # a task that counts through a folder inside the worktree or its container: that path, once it is gone
                # (inside: with the worktree; the container: only once remove_container took it), as mark_removed_everywhere
                gone = [p for p in (tree or {}).get("related", {}).get(t.get("id"), []) if not os.path.lexists(p)] if tree and tree.get("removed") else []
                for p in gone:
                    mark_removed(t, p, pa.now())
                if gone:
                    t["updated"] = pa.now()
            if ledger:
                pa.write_json(path, ledger)
            with open(os.path.join(directory, "journal.jsonl"), "a") as journal:
                journal.write(json.dumps({"at": pa.now(), "by": "person", "trigger": "panel", "task": facts["task"],
                                          "why": "the person deleted worker {}: {}".format(facts["address"], " ".join(did))}) + "\n")
    for line in did:
        print(line)
    if args.with_task and facts.get("task"):
        subprocess.call([os.path.join(os.path.dirname(os.path.realpath(__file__)), "pa.py"), "task", "delete", facts["task"], "--space", space])
    elif facts.get("task"):
        term = pa.hc_get(agent.get("terminal"))
        if term.get("state") == "live" and pa.launcher_alive(directory, agent.get("terminal")):
            pa.call(["hc", "send", agent["terminal"], "The person deleted worker {} of task {}. {} Re-read ledger.json; do not start a replacement "
                     "unless they ask.".format(facts["address"], facts["task"], " ".join(did[1:]))], check=False)
        else:
            print("(The Project Agent is not running; it reads the ledger when it starts.)")
    if failed:
        raise pa.Problem("the worktree was not removed ({}); the worker is ended and the ledger updated".format(tree["path"]))


# ---- pa-trust: Claude Code's folder trust prompt (t-035) ---------------------------------------------------
#
# The marker table is built from real screens (tests/trust_screens/claude-real.txt and claude-2026-12.txt) and,
# as a second set, the older wording the spec remembers. Anything else
# is not recognised and goes to the person (fail closed). Nothing here writes a file or opens Claude Code's or
# Codex's own state.

BOX = "│╭╮╰╯─┃┏┓┗┛━"
CURSOR = "❯"
TRUST_WORDINGS = [
    # One entry for both saved screens: two entries with the same markers would both match, and none is taken.
    {"name": "saved 2026-11-18 and 2026-12-19", "markers": ["Accessing workspace:", "Is this a project you created or one you trust?"],
     "yes": "Yes, I trust this folder", "no": "No, exit",
     "text": "Accessing workspace: Quick safety check: Is this a project you created or one you trust? (Like your own "
             "code, a well-known open source project, or work from your team). If not, take a moment to review what's "
             "in this folder first. Claude Code'll be able to read, edit, and execute files here. Files here can run "
             "code and change settings without asking. Security guide",
     "footer": ["Enter to confirm · Esc to cancel", "enter to confirm · esc to cancel"]},
    {"name": "older, remembered", "markers": ["Do you trust the files in this folder?"],
     "yes": "1. Yes, proceed", "no": "2. No, exit",
     "text": "Do you trust the files in this folder? Claude Code may read files in this folder. Reading untrusted files "
             "may lead Claude Code to behave in unexpected ways. With your permission Claude Code may execute files in "
             "this folder. Executing untrusted code is unsafe. Learn more",
     "footer": ["Enter to confirm · Esc to exit", "Enter to confirm · Esc to cancel"]},
]
# Another dialog anywhere on the screen: a tool permission prompt, an MCP server approval, the bypass-permissions
# confirmation, an auto-mode notice, Codex.
OTHER_DIALOG_MARKERS = ["Do you want to", "don't ask again", "MCP server", ".mcp.json", "Bypass Permissions",
                        "bypass permissions", "Auto mode", "auto mode", "Codex", "Yes, I accept", "esc to interrupt"]
GRANT_WORDS = ("allow", "permission", "director", "mcp", "server", "env", "helper", "apikey")
PERMISSION_RULE = re.compile(r"\b(Bash|Read|Edit|Write|MultiEdit|NotebookEdit|WebFetch|WebSearch|Glob|Grep|Task|Agent|Skill)\(|\bmcp__")
PA_HOOK_COMMAND = re.compile(r"^(\$HOME/\.local/bin/|~/\.local/bin/|/[^\s;&|`$<>()]*/)?pa-hook [a-z][a-z-]*( --[a-z][a-z-]*)*$")
PA_HOOK_LISTED = re.compile(r"(^|\s)(\S*/)?pa-hook [a-z][a-z-]*( --[a-z][a-z-]*)*$")
TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")
CONFIRM_TRIES, CONFIRM_DELAY = 10, 0.5


def screen_line(line):
    return re.sub(r"\s+", " ", line.strip().strip(BOX).strip())


def trust_marks(text):
    """The wording whose markers are all on the screen, or None (none, or more than one)."""
    flat = re.sub(r"\s+", " ", " ".join(screen_line(l) for l in text.split("\n")))
    found = [w for w in TRUST_WORDINGS if all(m in flat for m in w["markers"])]
    return found[0] if len(found) == 1 else None


def pa_hook_line(text):
    """A listed hook that is a pa-hook command and nothing more."""
    if any(ch in text.replace("$HOME", "") for ch in ";&|`$<>()"):
        return False
    return bool(PA_HOOK_LISTED.search(text))


def trust_read(text, width=None):
    """Read a screen: (result or None, why, facts). facts: wording, shown (the folder as shown), grants (what the
    dialog lists that would be granted), cursor ("yes", "no" or None) and move (the key from No to Yes, or None)."""
    lines = [l.rstrip("\r") for l in (text or "").split("\n")]
    for m in OTHER_DIALOG_MARKERS:
        if m in (text or ""):
            return "not-this-prompt", "the screen shows another dialog ({!r})".format(m), {}
    wording = trust_marks(text or "")
    if not wording:
        return "not-this-prompt", "no folder trust prompt this tool knows is on the screen", {}
    known = re.sub(r"\s+", " ", wording["text"])
    options = {}
    for i, line in enumerate(lines):
        c = screen_line(line)
        mark = c.startswith(CURSOR)
        bare = c[len(CURSOR):].strip() if mark else c
        for key in ("yes", "no"):
            if bare == wording[key]:
                options.setdefault(key, []).append((i, mark))
    if len(options.get("yes", [])) != 1 or len(options.get("no", [])) != 1:
        return "not-this-prompt", "the yes and no choices are not each on the screen once", {}
    (yes_i, on_yes), (no_i, on_no) = options["yes"][0], options["no"][0]
    first = next(i for i, l in enumerate(lines) if wording["markers"][0] in screen_line(l))
    if first > min(yes_i, no_i):
        return "not-this-prompt", "the choices come before the dialog's text", {}
    end = max(yes_i, no_i)
    for line in lines[end + 1:]:
        c = screen_line(line)
        if c and c not in wording["footer"]:
            return "not-this-prompt", "text after the dialog it does not know: {!r}".format(c[:80]), {}
    paths, grants, unknown, section = [], [], [], None
    for i in range(first, end + 1):
        if i in (yes_i, no_i):
            continue
        c = screen_line(lines[i])
        if not c:
            section = None
            continue
        if c in wording["footer"] or (len(c) >= 3 and c in known):
            continue
        if section == "grant":
            grants.append(c)
            continue
        if section == "hooks":
            if not pa_hook_line(c):
                grants.append("a hook that is not the Project Agent's: " + c)
            continue
        low = c.lower()
        if c.endswith(":"):
            if "hook" in low:
                section = "hooks"
            elif any(w in low for w in GRANT_WORDS):
                section = "grant"
                grants.append(c)
            else:
                unknown.append(c)
            continue
        if c.startswith(("/", "~", "…", "...")):
            paths.append(i)
        elif PERMISSION_RULE.search(c) or any(w in low for w in GRANT_WORDS):
            grants.append(c)
        elif not pa_hook_line(c):
            unknown.append(c)
    if len(paths) != 1:
        return "uncertain", "{} folder lines on the dialog, not exactly one".format(len(paths)), {}
    i = paths[0]
    shown = screen_line(lines[i])
    raw = lines[i].rstrip()
    width = width or max(len(l.rstrip()) for l in lines)
    if "…" in shown or "..." in shown:
        return "uncertain", "the folder is shown cut: " + shown, {}
    if i + 1 >= len(lines) or screen_line(lines[i + 1]):
        return "uncertain", "the line under the folder is not blank: the path may go on", {}
    if raw and raw[-1] in BOX:
        if not raw[:-1].endswith("  "):
            return "uncertain", "the folder reaches the dialog's right edge: it may be wrapped", {}
    elif len(raw) >= width:
        return "uncertain", "the folder reaches the screen's right edge: it may be wrapped", {}
    if shown.startswith("~") and not shown.startswith("~/"):
        return "uncertain", "the folder starts with ~ but not ~/: " + shown, {}
    if unknown:
        return "not-this-prompt", "text on the dialog it does not know: {!r}".format(unknown[0][:80]), {}
    cursor = "yes" if on_yes and not on_no else ("no" if on_no and not on_yes else None)
    # The saved screen has Yes on the line right under No: one `down`. Any other layout is not one seen; no key.
    move = "down" if cursor == "no" and yes_i == no_i + 1 else None
    return None, "", {"wording": wording["name"], "shown": shown, "grants": grants, "cursor": cursor, "move": move}


def trust_project(project, home, pa_home=None):
    """(real project folder, None), or (None, why) when it cannot be the base of a trust: also when the home folder
    is inside it (every folder in it, the Claude home among them, would be inside), or when it overlaps the Project
    Agent's home or its spaces folder either way, on real paths (holds it, is it, or lies inside it: its state
    folders would be inside it), or holds the real path of any space folder (<pa home>/spaces/<id>, a symlink)."""
    if not isinstance(project, str) or not project.strip():
        return None, "agent.json names no project folder"
    if not os.path.isabs(project):
        return None, "the project folder is not an absolute path: " + project
    real = os.path.realpath(project)
    if not os.path.isdir(real):
        return None, "the project folder is not a folder: " + project
    if real == os.path.realpath(os.sep) or trust_inside(home, real):
        return None, "the project folder is /, the home folder or a folder holding it: every folder in the home " \
                     "folder would be inside it"
    if pa_home and any(trust_inside(x, real) or trust_inside(real, x) for x in (pa_home, os.path.join(pa_home, "spaces"))):
        return None, "the project folder overlaps the Project Agent's home (holds it or its spaces folder, or lies " \
                     "inside it): its state would be inside it"
    if pa_home:
        spaces = os.path.join(pa_home, "spaces")
        try:
            names = os.listdir(spaces)
        except FileNotFoundError:
            names = []
        except OSError as e:
            return None, TrustUncertain("the Project Agent's spaces folder could not be read ({}): whether a space "
                                        "folder lands in the project folder is not known".format(e))
        if any(trust_inside(os.path.join(spaces, n), real) for n in names):
            return None, "the project folder holds a space folder of the Project Agent's home (through a symlink): " \
                         "its state would be inside it"
        unread = None
        for n in names:
            link, why = trust_link_into(os.path.join(spaces, n), real)
            if link:
                return None, "a symlink in a space folder of the Project Agent's home ({}) lands in the project " \
                             "folder: its state would be inside it".format(link)
            unread = unread or why
        if unread:
            return None, TrustUncertain("a part of a space folder of the Project Agent's home could not be read "
                                        "({}): whether it lands in the project folder is not known".format(unread))
    return real, None


class TrustUncertain(str):
    """A why from trust_project that means uncertain (not known), not refused; no key either way."""


TRUST_WALK_DEPTH = 64  # folders deep, links followed
TRUST_WALK_ENTRIES = 200000


def trust_link_into(folder, base):
    """(the first entry under folder whose real path is base or inside it, None), else (None, what could not be
    read, or None). Links are followed to their final real path, through folders anywhere (a chain: evidence ->
    /X, /X/t-1 -> P/...); each folder is entered once by its real path (the cycle guard), up to TRUST_WALK_DEPTH
    folders deep and TRUST_WALK_ENTRIES entries. A dangling link counts by where it points. An entry that cannot be
    read (an unreadable folder, a link loop) or a bound reached is returned as the second value; the walk goes on,
    since a link into base found later still refuses (t-047 W1 and round 2: Verify L1, Review L-R1, N-R1)."""
    if trust_inside(folder, base):
        return folder, None
    seen, unread, count = set(), None, 0
    stack = [(folder, 0)]
    while stack:
        top, depth = stack.pop()
        real = os.path.realpath(top)
        if real in seen:
            continue
        seen.add(real)
        if depth >= TRUST_WALK_DEPTH:
            unread = unread or "{}: more than {} folders deep".format(top, TRUST_WALK_DEPTH)
            continue
        try:
            names = sorted(os.listdir(real))
        except OSError as e:
            unread = unread or "{}: {}".format(top, e.strerror or e)
            continue
        for name in names:
            count += 1
            if count > TRUST_WALK_ENTRIES:
                return None, unread or "{}: more than {} entries".format(folder, TRUST_WALK_ENTRIES)
            path = os.path.join(top, name)
            if trust_inside(path, base):
                return path, None
            try:
                os.stat(path)
            except FileNotFoundError:
                if not os.path.islink(path):
                    unread = unread or "{}: gone while read".format(path)
                continue  # a dangling link: where it points was checked above
            except OSError as e:
                unread = unread or "{}: {}".format(path, e.strerror or e)
                continue
            if os.path.isdir(path):
                stack.append((path, depth + 1))
    return None, unread


def trust_inside(folder, base):
    """folder is base or inside it, on real paths (symlinks and '..' resolved, separator checked)."""
    f, b = os.path.realpath(folder), os.path.realpath(base)
    return f == b or f.startswith(b.rstrip(os.sep) + os.sep)


def trust_evidence(folder, state_dir, task_ids):
    """folder is <state_dir>/evidence/<id>/ or inside it, for one of task_ids (plain names only), on real paths;
    never the state folder, evidence/ itself or the rest of the state folder."""
    base = os.path.realpath(os.path.join(state_dir, "evidence"))
    for task_id in task_ids:
        if not isinstance(task_id, str) or not TASK_ID.match(task_id) or task_id in (".", ".."):
            continue
        own = os.path.realpath(os.path.join(base, task_id))
        if os.path.dirname(own) != base or not os.path.isdir(own):
            continue  # a task folder that is a symlink elsewhere counts for nothing
        if trust_inside(folder, own):
            return True
    return False


JOB_FOLDERS = pa.JOB_FOLDERS


def trust_job_folder(folder, home, space, task_ids, pa_home):
    """folder is <home>/pa-scratch/<space>/<task id>-<job>/ or inside it, for one of task_ids (plain names only), on
    real paths; neither pa-scratch, the space folder nor the job folder a symlink (the real path must lie under
    them), the job folder holding neither the home folder nor the Project Agent's home."""
    if not isinstance(space, str) or not TASK_ID.match(space) or space in (".", ".."):
        return False
    base = os.path.join(os.path.realpath(home), JOB_FOLDERS, space)
    real = os.path.realpath(folder)
    if os.path.realpath(base) != base or not real.startswith(base + os.sep):
        return False
    name = real[len(base) + 1:].split(os.sep)[0]
    job = os.path.join(base, name)
    if trust_inside(home, job) or trust_inside(pa_home, job):
        return False
    for task_id in task_ids:
        if isinstance(task_id, str) and TASK_ID.match(task_id) and task_id not in (".", "..") \
                and name.startswith(task_id + "-") and TASK_ID.match(name[len(task_id) + 1:]):
            return True
    return False


TRUST_GIT_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_CEILING_DIRECTORIES",
                  "GIT_DISCOVERY_ACROSS_FILESYSTEM")


def trust_git_env(environ):
    """pa-trust's git environment: without the variables that move git's repository discovery or its index, without
    any GIT_CONFIG* variable (config injected by GIT_CONFIG_PARAMETERS, GIT_CONFIG_COUNT/KEY_n/VALUE_n or another
    config file: GIT_CONFIG_GLOBAL, GIT_CONFIG_SYSTEM, GIT_CONFIG_NOSYSTEM, GIT_CONFIG), so git reads its default
    config files as a plain git would, and LC_ALL=C so its messages are matched in one language."""
    env = {k: v for k, v in environ.items() if k not in TRUST_GIT_DROP and not k.startswith("GIT_CONFIG")}
    env["LC_ALL"] = "C"
    return env


def trust_git(path, *args):
    """git() for pa-trust: the same (exit code, stdout, stderr), run with trust_git_env."""
    try:
        r = subprocess.run(["git", "-C", path] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=GIT_TIMEOUT, env=trust_git_env(os.environ))
    except subprocess.TimeoutExpired:
        return 124, "", "git {} timed out after {} s".format(args[0] if args else "", GIT_TIMEOUT)
    except OSError as e:
        return 127, "", str(e)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def git_top(folder):
    code, out, _ = trust_git(folder, "rev-parse", "--show-toplevel")
    return os.path.realpath(out) if code == 0 and out else None


def trust_key_why(folder):
    """(the folder Claude Code records the trust for (spec D2), as a real path, None), or (None, why). In a git
    repository its root, and in a worktree its main checkout's root; outside git the folder itself. Outside git
    only when git finds no repository at all (exit 128, 'not a git repository (or any ...'): a broken .git file
    ('not a git repository: <gitdir>'), a timeout, 'dubious ownership' or any other failure, and a repository whose
    main checkout git cannot tell (a bare repository's worktree, a submodule), give a why."""
    real = os.path.realpath(folder)
    code, out, err = trust_git(real, "rev-parse", "--show-toplevel")
    if code == 128 and "not a git repository (or any" in err:
        dot = trust_dot_git(real)
        if dot:
            return None, "git finds no repository, yet {} holds a .git entry that a lookup for .git would take " \
                         "for one".format(dot)
        return real, None
    if code != 0 or not out:
        return None, "git could not say whether the folder is in a repository (exit {}: {})".format(
            code, (err or "no output").splitlines()[0][:200])
    code, common, _ = trust_git(real, "rev-parse", "--git-common-dir")
    if code == 0 and common:
        common = os.path.realpath(os.path.join(real, common))
        if os.path.basename(common) == ".git":
            key = os.path.dirname(common)
            top = git_top(key)
            if top != key:
                return None, "the repository at {} has its working tree at {} (core.worktree), not there".format(
                    key, top or "a place git does not name")
            return key, None
    return None, "git names a repository for the folder but not its main checkout"


def trust_dot_git(real):
    """The first of real and its ancestors that holds a .git entry (file, folder or link), else None. Used only
    when git finds no repository: such an entry is an empty or broken .git (t-047 W2a)."""
    folder = real
    while True:
        if os.path.lexists(os.path.join(folder, ".git")):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


def trust_key(folder):
    return trust_key_why(folder)[0]


def trust_area(folder, project, state_dir, task_ids, job=None):
    """Where folder lies, or None: in the state folder only a ledger task's evidence folder counts (whatever holds
    the state folder), else a job folder (job: (home, space, Project Agent's home)), else the project folder or
    inside it."""
    if trust_inside(folder, state_dir):
        return "a task's evidence folder in the state folder" if trust_evidence(folder, state_dir, task_ids) else None
    if job and trust_job_folder(folder, job[0], job[1], task_ids, job[2]):
        return "a task's job folder in ~/" + JOB_FOLDERS
    return "inside the project folder" if trust_inside(folder, project) else None


def worker_dirs(folder):
    """The worker's folder, its git top level and its main checkout root, as real paths."""
    if not isinstance(folder, str) or not folder or not os.path.isdir(folder):
        return []
    real = os.path.realpath(folder)
    out = [real]
    top = git_top(real)
    if top:
        out.append(top)
        code, common, _ = trust_git(real, "rev-parse", "--git-common-dir")
        if code == 0 and common:
            common = os.path.realpath(os.path.join(real, common))
            if os.path.basename(common) == ".git":
                out.append(os.path.dirname(common))
    return list(dict.fromkeys(out))


def trust_own(folder, dirs):
    return os.path.realpath(folder) in dirs


def local_settings_grants(path):
    """What an untracked .claude/settings.local.json grants beyond the Project Agent's own (pa-hooks)."""
    try:
        data = json.loads(pa.read_text(path))
    except ValueError:
        return ["{} is not valid JSON".format(path)]
    if not isinstance(data, dict):
        return ["{} is not a settings object".format(path)]
    found = ["{} sets {}".format(path, k) for k in sorted(set(data) - {"hooks", "permissions"})]
    perms = data.get("permissions", {})
    if not isinstance(perms, dict) or set(perms) - {"deny"} or not isinstance(perms.get("deny", []), list):
        found.append("{} has permissions other than deny rules".format(path))
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        return found + ["{} has hooks it cannot read".format(path)]
    for event, entries in hooks.items():
        for entry in entries if isinstance(entries, list) else [None]:
            inner = entry.get("hooks") if isinstance(entry, dict) and not set(entry) - {"matcher", "hooks"} else None
            for h in inner if isinstance(inner, list) else [None]:
                ok = (isinstance(h, dict) and not set(h) - {"type", "command", "timeout"} and h.get("type") == "command"
                      and isinstance(h.get("command"), str) and PA_HOOK_COMMAND.match(h["command"]))
                if not ok:
                    found.append("{} has a {} hook that is not a pa-hook command".format(path, event))
    return found


def folder_grants(dirs):
    """What the folders' own files would grant once trusted (spec R5). Repository files only."""
    found = []
    for d in dict.fromkeys(os.path.realpath(x) for x in dirs if x):
        claude = os.path.join(d, ".claude")
        if os.path.lexists(os.path.join(d, ".mcp.json")):
            found.append("{} has a .mcp.json".format(d))
        if os.path.lexists(os.path.join(claude, "settings.json")):
            found.append("{} has a .claude/settings.json".format(d))
        local = os.path.join(claude, "settings.local.json")
        if not os.path.lexists(local):
            continue
        if os.path.islink(claude) or os.path.islink(local):
            found.append("{} reaches its settings.local.json through a symlink".format(d))
            continue
        code, _, _ = trust_git(d, "ls-files", "--error-unmatch", "--", os.path.join(".claude", "settings.local.json"))
        if code == 0:
            found.append("{} tracks its .claude/settings.local.json in git".format(d))
            continue
        found += local_settings_grants(local)
    return found


def cmd_trust(args):
    if not args.address:
        raise pa.Problem("pa-trust needs a terminal address")
    address = args.address
    space = pa.local_id(args.space or space_from_terminal() or "")
    if not space:
        raise pa.Problem("pass --space <id>")
    directory, agent, _profile = load_context(space)
    home = os.path.expanduser("~")
    out = {"worker": address, "folder": None, "real": None, "project": None, "result": None, "why": ""}

    def done(result, why):
        out.update(result=result, why=why)
        print(json.dumps(out))
        sys.exit(0 if result == "accepted" else 1)

    project, why = trust_project(agent.get("project"), home, pa.ROOT)
    if why:
        done("uncertain" if isinstance(why, TrustUncertain) else "refused", why)
    out["project"] = project
    if address == agent.get("terminal") or address in (agent.get("terminals") or []):
        done("refused", "that is the Project Agent's own terminal: its trust prompt is the person's")
    ledger = read_ledger(directory)
    _task, entry = recorded(ledger, address)
    if not entry:
        done("refused", "not a worker this space's ledger records: its prompts are the person's")

    def get():
        info = pa.hc_get(address)
        if not info:
            raise pa.Problem("hc gave no record for " + address)
        return info

    def read():
        return pa.call(["hc", "read", address, "--lines", "0"])

    info = get()
    status = info.get("status") if isinstance(info.get("status"), dict) else {}
    if "codex" in str(status.get("app") or "").lower():
        done("not-this-prompt", "a Codex worker: its trust prompt goes to the person")
    if pa.status_word(info) != "blocked":
        done("not-this-prompt", "its status is {!r}, not blocked".format(pa.status_word(info)))
    size = info.get("size") if isinstance(info.get("size"), dict) else {}
    width = size.get("cols") if isinstance(size.get("cols"), int) and size.get("cols") > 0 else None
    screen = read()
    result, why, facts = trust_read(screen, width)
    if result:
        done(result, why)
    shown = facts["shown"]
    out["folder"] = shown
    path = os.path.join(home, shown[2:]) if shown.startswith("~/") else shown
    if not os.path.isdir(path):
        done("uncertain", "the folder on the screen is not a folder here (it may be cut): " + shown)
    real = os.path.realpath(path)
    out["real"] = real
    ids = [t.get("id") for t in ledger.get("tasks", []) if isinstance(t, dict)]
    job = (home, space, pa.ROOT)
    area = trust_area(real, project, directory, ids, job)
    if not area:
        done("outside", "on real paths the folder is neither the project folder or inside it (outside the state "
             "folder), nor a task's evidence folder, nor a task's job folder")
    key, why = trust_key_why(real)
    if not key:
        done("uncertain", why + ", so where the trust would be recorded is not known")
    if key != real and not trust_area(key, project, directory, ids, job):
        done("outside", "Claude Code would record the trust for {}, the folder's repository (or its main checkout), "
             "which is neither the project folder or inside it nor a task's evidence or job folder".format(key))
    cwd = (info.get("foreground") or {}).get("cwd") or info.get("cwd")
    dirs = worker_dirs(cwd)
    if not dirs:
        done("uncertain", "hc does not say which folder the worker runs in")
    if not trust_own(real, dirs):
        done("uncertain", "the folder is not the worker's own folder or its repository's")
    if facts["grants"]:
        done("grants", "the dialog lists what the folder would grant: " + "; ".join(facts["grants"])[:300])
    found = folder_grants([real, dirs[0], git_top(real), git_top(dirs[0])])
    if found:
        done("grants", "; ".join(found)[:300])
    if facts["cursor"] is None:
        done("uncertain", "the cursor is not on one choice")
    if facts["cursor"] == "no" and not facts["move"]:
        done("uncertain", "the cursor is on the no choice and the yes choice is not the line right under it")
    if read() != screen:
        done("uncertain", "the screen changed before any key was pressed")
    if pa.status_word(get()) != "blocked":
        done("uncertain", "the worker is no longer blocked")
    if facts["cursor"] == "no":
        pa.call(["hc", "keys", address, facts["move"]])
        moved = read()
        r2, _w2, f2 = trust_read(moved, width)
        if r2 or f2.get("cursor") != "yes" or moved.replace(CURSOR, " ") != screen.replace(CURSOR, " ") \
                or pa.status_word(get()) != "blocked":
            done("uncertain", "pressed {} once; the screen then did not show the cursor on the yes choice with nothing "
                 "else changed, so Enter was not pressed (the dialog is left as it is now)".format(facts["move"]))
    pa.call(["hc", "keys", address, "enter"])
    for n in range(CONFIRM_TRIES):
        if n:
            time.sleep(CONFIRM_DELAY)
        try:
            after, text = pa.hc_get(address), read()
        except pa.Problem:
            continue
        if after and pa.status_word(after) != "blocked" and not trust_marks(text):
            done("accepted", "the folder is {}, the worker's own, with no grants of its own; the prompt moved on".format(area))
    done("unconfirmed", "pressed Enter once; the screen still shows the trust prompt or the worker is still blocked")


def cmd_full_suite(args):
    """The run, its machine slot, reuse of a passing tree, --last and --report: pa_suite.py (t-056)."""
    spec = tool_spec("pa_suite")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.pa = pa
    import types
    return module.full_suite(types.SimpleNamespace(**globals()), args)  # this module's helpers (also when a test loaded it)


def load_tool(name):
    """A tool module of this folder (pa_suite, pa_run), sharing pa."""
    spec = tool_spec(name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.pa = pa
    return module


def types_namespace(names):
    import types
    return types.SimpleNamespace(**names)


def cmd_run(args):
    """pa-run (t-107): any test command in the tree to run, on a configured machine or this Mac: pa_run.py."""
    module = load_tool("pa_run")
    return sys.exit(module.main(types_namespace(globals()), args))


def suite_record(directory, record, command, code, seconds, pins=None, extra=None):
    """One line per repository of the worktree in content/suites.jsonl: what the full suite ran on (t-052 AC7.1).
    pins: the repos as taken before the run (each with its tree; t-056), else read now. extra: more keys per line."""
    lines = []
    for pin in pins or gate_commits(record["root"]) or [{"repo": os.path.realpath(record["root"]), "commit": None, "uncommitted": None}]:
        tree = pin.get("tree")
        if pin.get("commit") and "tree" not in pin:
            c, out, _ = git(pin["repo"], "rev-parse", "--verify", "-q", pin["commit"] + "^{tree}")
            tree = out if not c and out else None
        line = {"at": pa.now(), "task": record.get("task"), "worker": os.environ.get("HC_TERMINAL_ID") or None,
                "repo": pin["repo"], "commit": pin.get("commit"), "tree": tree, "uncommitted": pin.get("uncommitted"),
                "exit": code, "seconds": seconds, "command": command}
        if "untracked" in pin:
            line["untracked"] = pin["untracked"]
        lines.append(dict(line, **(extra or {})))
    os.makedirs(content_dir(directory), exist_ok=True)
    with open(os.path.join(content_dir(directory), "suites.jsonl"), "a") as f:
        f.write("".join(json.dumps(l) + "\n" for l in lines))


def main():
    kind = os.path.basename(sys.argv[0])
    parser = argparse.ArgumentParser(prog=kind)
    if kind == "pa-hook":
        name, rest = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
        if name not in HOOKS:
            raise pa.Problem("unknown hook {!r}; one of {}".format(name, ", ".join(sorted(HOOKS))))
        try:
            sys.exit(HOOKS[name](hook_input(), rest) or 0)
        except pa.Problem as e:  # a broken hook must not wedge the agent: report, don't block
            print("pa-hook {}: {}".format(name, e), file=sys.stderr)
            sys.exit(1)
    if kind == "pa-gate":
        parser.add_argument("task")
        parser.add_argument("--phase", help="the phase the task wants to leave (default: review)")
        parser.add_argument("--no-code", action="store_true", help="a task whose fix needs no code: intent.md, FINDINGS.md, "
                                                                   "VERIFY.md ending in Verdict: pass by a checker who is no "
                                                                   "author, and no worktree recorded")
        parser.add_argument("--question", help="a task or question entry that closes by its recorded answer: the record "
                                               "lists it, is answered and told, has an evidence file, and no worktree is "
                                               "recorded; writes nothing")
        parser.add_argument("--job", help="a recorded job of the task (t-192): its worktree, VERIFY-<job>.md, REVIEW-<job>.md, "
                                          "GATE-<job>.json; default or main: the task's (VERIFY.md, REVIEW.md, GATE.json)")
        parser.add_argument("--space")
        return cmd_gate(parser.parse_args())
    if kind == "pa-hooks":
        parser.add_argument("action", choices=("install", "remove"))
        parser.add_argument("worktree")
        parser.add_argument("--task")
        parser.add_argument("--space")
        parser.add_argument("--fix", action="store_true", help="a bug-fix task: lock test files")
        return cmd_hooks(parser.parse_args())
    if kind == "pa-worktree":
        parser.add_argument("action", choices=("check", "remove", "reviewed", "unmerged"))
        parser.add_argument("task", nargs="?")
        parser.add_argument("--sha", help="reviewed: the full id of the commit the change request's last review saw")
        parser.add_argument("--cr", help="reviewed: the change request's id")
        parser.add_argument("--merged", help="reviewed: when it merged (UTC, 2026-12-10T08:00:00Z) or now")
        parser.add_argument("--open-cards", action="store_true", help="open a decision card for each candidate")
        parser.add_argument("--job", help="remove: the job whose worktree to remove (default: the task's main worktree)")
        parser.add_argument("--card", help="remove: every worktree on this answered batch card, c<n> (t-168)")
        parser.add_argument("--standing", action="store_true", help="remove: the clean worktrees, on the person's standing "
                                                                    "permission (the Project Agent's)")
        parser.add_argument("--space")
        args = parser.parse_args()
        if args.action == "remove" and sum(map(bool, (args.task, args.card, args.standing))) != 1:
            raise pa.Problem("pa-worktree remove needs a task id, --card <id> or --standing")
        if (args.card or args.standing) and (args.action != "remove" or args.job):
            raise pa.Problem("--card and --standing are for pa-worktree remove, with nothing else")
        if args.action == "reviewed" and not (args.task and args.sha and args.cr):
            raise pa.Problem("pa-worktree reviewed needs a task id, --sha <full commit id> and --cr <id>")
        if args.action != "reviewed" and (args.sha or args.cr or args.merged):
            raise pa.Problem("--sha, --cr and --merged are for pa-worktree reviewed")
        code = cmd_worktree(args)
        if code:
            sys.exit(code)
        return code
    if kind == "pa-worktree-allow":
        if sys.argv[1:2] in (["set"], ["unbind"]):  # the old binding to a rule
            print("pa-worktree-allow: {} is gone: use standing {} --space S (rules no longer grant)".format(
                sys.argv[1], "off" if sys.argv[1] == "unbind" else "on"), file=sys.stderr)
            sys.exit(2)
        parser.description = "The person's permissions to delete worktrees with no card ({}).".format(worktree_allow_path())
        sub = parser.add_subparsers(dest="action")
        sub.required = True
        show = sub.add_parser("show", help="print the permissions (anyone)")
        show.add_argument("--json", action="store_true")
        show.add_argument("--space")
        for name, what in (("standing", "deleting clean worktrees with no card"),
                           ("holders", "deleting a holder with its last package")):
            p = sub.add_parser(name, help="turn the person's permission for {} on or off (the person's command)".format(what))
            p.add_argument("onoff", choices=("on", "off"))
            p.add_argument("--space", required=True)
        sub.add_parser("migrate", help="once: turn each space bound to a rule (the old form) on or off (the person's command)")
        for name in ("on", "off"):
            p = sub.add_parser(name, help="turn the file, or one space, {} (the person's command)".format(name))
            p.add_argument("--space")
        code = cmd_worktree_allow(parser.parse_args())
        if code:
            sys.exit(code)
        return 0
    if kind == "pa-worker":
        parser.add_argument("action", choices=("info", "delete", "close", "keep"))
        parser.add_argument("address", nargs="?")
        parser.add_argument("--keep-worktree", action="store_true", help="delete: leave its worktree in place")
        parser.add_argument("--discard", action="store_true", help="delete: delete the worktree even with uncommitted files or unpushed commits")
        parser.add_argument("--with-task", action="store_true", help="delete: also delete its task, with the task's evidence and cards (to the trash)")
        parser.add_argument("--evidence", help="close: the report you read, a file in evidence/<task>/")
        parser.add_argument("--leftovers", action="store_true", help="close: list the workers from before one-worker-per-job on one decision card (closes nothing)")
        parser.add_argument("--card", help="close: an answered leftovers card, in place of --evidence (without an address: every worker on it)")
        parser.add_argument("--dry-run", action="store_true", help="close --leftovers: only list what it would do")
        parser.add_argument("--when-idle", action="store_true", help="close: if it is still working, close it once idle (in the background, up to 10 min)")
        parser.add_argument("--idle-waiter", action="store_true", help=argparse.SUPPRESS)  # the --when-idle waiter itself
        parser.add_argument("--turn-ms", type=int, help=argparse.SUPPRESS)  # the waiter: hc's status_ms of the turn it waits for
        parser.add_argument("--cancel-when-idle", action="store_true", help="close: the waiter a --when-idle left closes nothing")
        parser.add_argument("--quote", help="keep: the person's own words")
        parser.add_argument("--off", action="store_true", help="keep: the person says it may be closed again")
        parser.add_argument("--space")
        args = parser.parse_args()
        if args.action == "close" and args.evidence and args.card:
            raise pa.Problem("pa-worker close takes --evidence or --card, not both")
        if args.action == "close" and (sum(map(bool, (args.address, args.leftovers))) != 1 if not args.card else bool(args.leftovers)):
            raise pa.Problem("pa-worker close needs an address and --evidence, or --leftovers, or --card <id>")
        if args.cancel_when_idle and (args.action != "close" or not args.address or args.when_idle or args.idle_waiter
                                      or args.evidence or args.card or args.leftovers):
            raise pa.Problem("pa-worker close <address> --cancel-when-idle takes nothing else")
        if (args.when_idle or args.idle_waiter) and (args.action != "close" or not args.address or not args.evidence or args.card):
            raise pa.Problem("pa-worker close --when-idle needs an address and --evidence")
        if args.action != "close" and not args.address:
            raise pa.Problem("pa-worker {} needs an address".format(args.action))
        return cmd_worker(args)
    if kind == "pa-trust":
        parser.add_argument("address")
        parser.add_argument("--space")
        return cmd_trust(parser.parse_args())
    if kind == "pa-full-suite":
        parser.add_argument("--again", action="store_true", help="run even when this clean tree already passed")
        parser.add_argument("--last", action="store_true", help="print the last recorded run (default: this worktree's tree)")
        parser.add_argument("--commit", help="--last, --status, --wait: the run for this commit (a prefix is enough)")
        parser.add_argument("--tree", help="--last: the run for this tree")
        parser.add_argument("--report", action="store_true", help="the suite's parts by time over the recorded runs")
        parser.add_argument("--status", action="store_true", help="this worktree's latest run: waiting, running or done (t-076)")
        parser.add_argument("--wait", action="store_true", help="wait for that run; a heartbeat every minute; its exit")
        parser.add_argument("--timeout", type=float, help="--wait: give up after this many seconds (default 540; exit 75)")
        parser.add_argument("--module", help="run one unit module (tests/run-all.sh --module test_x) the same way")
        parser.add_argument("--local", action="store_true", help="run on this Mac, never on a configured machine (t-089)")
        parser.add_argument("--on", metavar="M", help="run on machine M of config.json's suiteMachines only; exit 2 when "
                                                      "it is not reachable or its setup fails (no fallback)")
        parser.add_argument("--places", action="store_true", help="each configured machine (reachable or why not, "
                                                                  "cap, holders) and this Mac's slot")
        parser.add_argument("--json", action="store_true", help="--places: the same as one JSON object (t-119)")
        parser.add_argument("--space")
        return cmd_full_suite(parser.parse_args())
    if kind == "pa-run":
        parser.description = "Run a test command in the tree to run (HEAD plus the worktree's changes) on a machine of " \
                             "config.json's suiteMachines, or this Mac (t-107; see pa_run.py)."
        parser.add_argument("--on", metavar="M", help="on machine M only; 125 when it cannot run there (no fallback)")
        parser.add_argument("--local", action="store_true", help="on this Mac, never on a configured machine")
        parser.add_argument("--commit", metavar="C", help="the tree to run is commit C (an ancestor of HEAD), with only "
                                                          "the --overlay paths from the worktree")
        parser.add_argument("--overlay", metavar="PATH", action="append", help="with --commit: a path taken from the "
                                                                              "worktree (missing there: deleted); repeat")
        parser.add_argument("--cwd", metavar="SUBDIR", help="run in this folder of the tree (default: the current one)")
        parser.add_argument("--for", dest="kind", default=None, choices=("single", "failing-first", "mutation",
                            "module", "affected", "measure", "other"), help="the kind of run, for the record (default: "
                                                                          "inferred from the command)")
        parser.add_argument("--report", action="store_true", help="which kinds of test run are faster on this Mac or "
                                                                  "on a machine, from HERDR_PA_HOME/test-runs.jsonl")
        parser.add_argument("--days", type=float, help="--report: only runs of the last N days")
        parser.add_argument("argv", nargs=argparse.REMAINDER, help="-- then the command's words")
        args = parser.parse_args()
        if args.report:
            return sys.exit(load_tool("pa_run").report_main(types_namespace(globals()), args))
        if not [w for w in args.argv if w != "--"][:1]:
            parser.error("give the command after --")
        return cmd_run(args)
    raise pa.Problem("invoke as pa-gate, pa-hooks, pa-hook, pa-worktree, pa-worktree-allow, pa-worker, pa-trust, pa-full-suite or pa-run")


if __name__ == "__main__":
    try:
        main()
    except pa.Problem as e:
        print("{}: {}".format(os.path.basename(sys.argv[0]), e), file=sys.stderr)
        sys.exit(2)

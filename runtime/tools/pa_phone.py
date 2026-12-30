#!/usr/bin/env python3
"""pa-phone: the person's line-by-line screen for the Project Agents on this machine, made for a phone's browser
terminal over SSH. Python standard library only (3.7+), Linux and macOS (termios).

  pa-phone [--space ID [--card ID]]        agents, their last reply, a message, their open cards and answers
  pa-phone --link [--space ID [--card ID]] JSON {link, command, why}: the profile's SSH link to open it there
  pa-phone --hint                          a few lines for a login shell when something waits (files only)

Only the person runs it (pa_push.caller_refusal, mode "phone": an SSH login from another machine, no agent, no Herdr
terminal, the terminal in the foreground); anything else exits 3 having read and written nothing. --link reads no
space state but the space's profile name, and needs no gate. Plain lines only: no screen clearing, no colour, no
raw keys; every answer is a number or one letter, then Enter. Text from files, transcripts, hc and the person is
printed with its control characters as `?`.
"""
import argparse
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
import unicodedata
import urllib.parse

sys.dont_write_bytecode = True  # keep tools/ free of caches
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import pa  # noqa: E402
import pa_push  # noqa: E402

ID = pa.CARD_ID  # space, card and terminal ids
TEXT_MAX = 2000  # characters of a typed message or Other answer
ASK_ITEM = "Ask a question about this card (it stays open)"
TRANSCRIPT_TAIL = 2 * 1024 * 1024  # bytes of a transcript read from its end
SEND_TIMEOUT = 90  # seconds for hc send (it waits up to 60 s for a draft)
CHECK_TIMEOUT, RUN_TIMEOUT = 60, 600  # seconds for pa-push-main check and run (the panel's)
FRESH = 120  # seconds a passed check stays good for a push (the panel's)
PUSH, NOT_NOW = "Push", "Not now"
LETTERS = "b back  h home  r refresh  q quit"
MORE = "Enter more"
WAIT_ITEMS = 9  # numbered entries on one page
BIDI = (0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069)
WARN_COMMAND = "Claude Code reads a leading / ! # as a command"


class Home(Exception):
    pass


class Quit(Exception):
    pass


# ---- text ------------------------------------------------------------------------------------------------------

def is_control(ch):
    """C0, DEL, C1, and every invisible format character (bidi marks and overrides, zero-width spaces, BOM, soft
    hyphen, tags, line and paragraph separators), but the zero-width joiner that joins emoji."""
    o = ord(ch)
    return o < 0x20 or 0x7F <= o <= 0x9F or o in BIDI or o != 0x200D and unicodedata.category(ch) in ("Cf", "Zl", "Zp")


def clean(text):
    """text for the screen: newlines kept, a tab as four spaces, every other control (C0, DEL, C1, bidi) as `?`."""
    text = str(text if text is not None else "").replace("\r\n", "\n")
    return "".join("    " if ch == "\t" else "?" if ch != "\n" and is_control(ch) else ch for ch in text)


def typed_refusal(text):
    """Why typed text cannot be sent or stored, or None."""
    if any(is_control(ch) for ch in text):
        return "remove control characters"
    if len(text) > TEXT_MAX:
        return "at most {} characters".format(TEXT_MAX)
    return None


def char_width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F") or (unicodedata.category(ch) == "So" and ord(ch) >= 0x2100):
        return 2
    return 1


def display_width(text):
    return sum(char_width(ch) for ch in text)


def wrap(text, width):
    """Lines of at most `width` columns: words filled greedily with the spaces between them kept, a word wider than
    the line broken; the spaces where a line breaks are dropped."""
    out = []
    for para in str(text).split("\n"):
        line, used = "", 0
        for gap, word in re.findall(r"( *)([^ ]+)", para):
            w = display_width(word)
            if w > width:
                if line:
                    out.append(line)
                line, used = "", 0
                for ch in word:
                    c = char_width(ch)
                    if used + c > width:
                        out.append(line)
                        line, used = "", 0
                    line, used = line + ch, used + c
                continue
            if not line:
                line, used = word, w
            elif used + len(gap) + w <= width:
                line, used = line + gap + word, used + len(gap) + w
            else:
                out.append(line)
                line, used = word, w
        out.append(line)
    return out


def norm(text):
    """An answer as typed on a phone: spaces around trimmed, one trailing `.` dropped, lower case."""
    text = text.strip(" ")
    if text.endswith("."):
        text = text[:-1].strip(" ")
    return text.lower()


def parse_choice(text, count):
    """A menu answer: a number 1..count (ASCII digits), a letter b h r q, "" (Enter), or None (anything else)."""
    a = norm(text)
    if a == "":
        return ""
    if a in ("b", "h", "r", "q"):
        return a
    if re.fullmatch(r"[0-9]{1,6}", a):
        n = int(a)
        return n if 1 <= n <= count else None
    return None


def is_yes(text):
    return norm(text) in ("y", "yes")


# ---- times (UTC; now is this machine's clock when a screen is drawn) --------------------------------------------

def epoch_of(text):
    return pa.parse_stamp(text) if isinstance(text, str) else None


def span(seconds):
    s = int(abs(seconds))
    if s < 60:
        return "{} s".format(s)
    if s < 3600:
        return "{} min".format(s // 60)
    if s < 86400:
        return "{} h".format(s // 3600)
    return "{} d".format(s // 86400)


def clock(epoch):
    return time.strftime("%H:%MZ", time.gmtime(epoch))


def ago(text, now):
    """`3 min ago (14:05Z)` for a written UTC time, or `unknown time`."""
    t = epoch_of(text)
    if t is None:
        return "unknown time"
    return "{} {} ({})".format(span(now - t), "ago" if now >= t else "from now", clock(t))


def until(text, now):
    """`in 5 min (14:05Z)` or `5 min late (14:05Z)` for a UTC time to come, or `unknown time`."""
    t = epoch_of(text)
    if t is None:
        return "unknown time"
    return ("in {} ({})" if t >= now else "{} late ({})").format(span(t - now), clock(t))


# ---- the terminal ----------------------------------------------------------------------------------------------

class Term:
    """Line input and output. inp, out: text files; size: a function giving (columns, lines)."""

    def __init__(self, inp=None, out=None, size=None):
        self.inp, self.out = inp or sys.stdin, out or sys.stdout
        self._size = size or (lambda: tuple(shutil.get_terminal_size((40, 12))))

    def size(self):
        try:
            w, h = self._size()
        except (OSError, ValueError):
            w, h = 0, 0
        if w <= 0 or h <= 0:
            w, h = 40, 12
        return min(max(w, 20), 200), min(max(h, 6), 100)

    def line(self, text):
        self.out.write(text + "\n")

    def say(self, text=""):
        for line in wrap(clean(text), self.size()[0]):
            self.line(line)
        self.out.flush()

    def read(self):
        """One typed line, read as UTF-8 bytes where the input has them; a line that is not UTF-8 is asked again."""
        while True:
            self.out.write("> ")
            self.out.flush()
            raw = getattr(self.inp, "buffer", None)
            got = raw.readline() if raw is not None else self.inp.readline()
            if isinstance(got, bytes):
                try:
                    got = got.decode("utf-8")
                except UnicodeDecodeError:
                    self.say("That line is not UTF-8 text; nothing was taken from it. Type it again.")
                    continue
            if got == "":
                raise EOFError
            return got[:-1] if got.endswith("\n") else got

    def flush_input(self):
        """Drops what was typed before now (lines typed ahead, a link's extra lines)."""
        try:
            import termios
            termios.tcflush(self.inp.fileno(), termios.TCIFLUSH)
        except (ImportError, OSError, ValueError, AttributeError):
            pass


def block_lines(text, width):
    """Text in the card text convention (pa.card_blocks) as lines of at most `width` columns: an item's and an
    indented line's continuation lines start under its text. Text with no lines is one empty line."""
    out = []
    for b in pa.card_blocks(text):
        if b["kind"] == "break":
            out.append("")
            continue
        lead = "  " * b["depth"]
        mark = "\u2022 " if b["kind"] == "item" else b["mark"] + ". " if b["kind"] == "num" else ""
        hang = lead + " " * len(mark)
        for i, line in enumerate(wrap(b["text"], max(1, width - len(hang)))):
            out.append((lead + mark if i == 0 else hang) + line)
    return out or [""]


def pages(body, items, width, height):
    """The screen's lines in pages: each page at most the lines left after the letters line, and at most
    WAIT_ITEMS numbered entries. body: text; items: labels (numbered from 1)."""
    letters = len(wrap(LETTERS + "  " + MORE, width))
    room = max(1, height - 1 - letters)
    blocks = [([line], False) for t in body for line in block_lines(clean(t), width)]
    blocks += [(wrap("{}. {}".format(i + 1, clean(label)), width), True) for i, label in enumerate(items)]
    out, page, numbered = [], [], 0
    for lines, item in blocks:
        while len(lines) > room:  # one entry longer than a page
            if page:
                out.append(page)
                page, numbered = [], 0
            out.append(lines[:room])
            lines = lines[room:]
        if page and (len(page) + len(lines) > room or (item and numbered >= WAIT_ITEMS)):
            out.append(page)
            page, numbered = [], 0
        page += lines
        numbered += item
    out.append(page)
    return out


def choose(term, body, items=()):
    """Shows body and the numbered items page by page; returns the 0-based item picked, or "b" or "r". h raises
    Home, q raises Quit. A number counts only once the last page was shown, so nothing is picked on a text not yet
    read. A wrong or empty answer shows the page again with what it takes."""
    items = list(items)
    k, read_all = 0, False
    while True:
        width, height = term.size()
        all_pages = pages(body, items, width, height)
        k = min(k, len(all_pages) - 1)
        last = k == len(all_pages) - 1
        read_all = read_all or last
        for line in all_pages[k]:
            term.line(line)
        term.say(LETTERS + ("" if last else "  " + MORE))
        answer = parse_choice(term.read(), len(items))
        if answer == "" and not last:
            k += 1
            continue
        if isinstance(answer, int) and not isinstance(answer, bool) and not read_all:
            term.say("Read the rest first: Enter alone shows more; then type the number.")
            continue
        if isinstance(answer, int) and not isinstance(answer, bool):
            return answer - 1
        if answer in ("b", "r"):
            return answer
        if answer == "h":
            raise Home()
        if answer == "q":
            raise Quit()
        term.say("Type {}b, h, r or q, then Enter{}.".format(
            "a number from the list, or " if items else "", "; Enter alone shows more" if not last else ""))


def confirm(term, question):
    """y/yes (any case) is yes; anything else, or EOF, is no. Typed-ahead input is dropped first."""
    term.flush_input()
    term.say(question + " y/n")
    try:
        return is_yes(term.read())
    except EOFError:
        return False


def code_confirm(term, what):
    """A fresh 4-digit code shown after typed-ahead input is dropped; yes only when the next line is that code."""
    term.flush_input()
    code = "{:04d}".format(secrets.randbelow(10000))
    term.say("{}: type this code, then Enter (anything else cancels): {}".format(what, code))
    try:
        return norm(term.read()) == code
    except EOFError:
        return False


# ---- what is on this machine (files; hc only with checked addresses) ---------------------------------------------

def call_hc(argv, timeout=30):
    """(exit code, stdout, stderr) of an hc command; never through a shell."""
    try:
        r = subprocess.run(["hc"] + argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, errors="replace", timeout=timeout)
    except FileNotFoundError:
        return 127, "", "hc is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "hc {} did not answer in {} s; it may still arrive".format(argv[0], timeout)
    return r.returncode, r.stdout, r.stderr


def space_folder(space):
    """The state folder of a space id, or None (a bad id, a link, no folder)."""
    if not isinstance(space, str) or not ID.match(space):
        return None
    d = os.path.join(pa.ROOT, "spaces", space)
    return d if os.path.isdir(d) and not os.path.islink(d) else None


def open_cards(directory):
    """The open cards of a space, in the Project Agent's order (pa.card_order): [{id, path, text, card, why,
    number}]; why says why one is not answerable (a bad file name, a link, a broken card); number is its card number
    or None. A card with none is numbered here (pa.number_open, never raising)."""
    folder = os.path.join(directory, "decisions")
    if os.path.islink(folder) or not os.path.isdir(folder):
        return []
    out = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        cid, path = name[:-len(".json")], os.path.join(folder, name)
        entry = {"id": cid, "path": path, "text": None, "card": None, "why": None}
        if not ID.match(cid):
            out.append(dict(entry, why="its file name is not a card id: not read"))
            continue
        if os.path.islink(path):
            out.append(dict(entry, why="its file is a link: not read"))
            continue
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            card = json.loads(text)
        except (OSError, ValueError):
            out.append(dict(entry, why="broken: not a JSON card"))
            continue
        if not isinstance(card, dict):
            out.append(dict(entry, why="broken: not a card"))
            continue
        if card.get("status") != "open":
            continue
        why = None if isinstance(card.get("question"), str) and isinstance(card.get("options"), list) else \
            "broken: no question or no options list"
        out.append(dict(entry, text=text, card=card, why=why))
    if not out:
        return out
    return pa.card_order(out, pa.number_open(directory, out))


def card_item(entry):
    """A card's line in pa-phone's list: its number (else its id), its task and its question's first line."""
    c = entry["card"] or {}
    first = str(c.get("question") or "").split("\n")[0][:120]
    return "{} {} {}{}".format(pa.card_label(entry["id"], entry.get("number")), c.get("task") or "", first,
                               " (not answerable: {})".format(entry["why"]) if entry["why"] else "")


def agents():
    """The registry's agents: [{name, space, directory, agent, terminal, cards, status}], status one of idle,
    working, blocked, done, stopped, unknown (an address that is not an id) or unreadable."""
    reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json"))
    listed = reg.get("agents") if isinstance(reg, dict) else None
    rows = []
    for a in listed if isinstance(listed, list) else []:
        if not isinstance(a, dict):
            continue
        space = a.get("space")
        row = {"name": str(a.get("name") or "?"), "space": space if isinstance(space, str) else "?", "directory": None,
               "agent": {}, "terminal": None, "cards": [], "status": "unreadable", "spaceName": None}
        rows.append(row)
        d = space_folder(space)
        info = pa.read_json_safe(os.path.join(d, "agent.json")) if d else None
        if not isinstance(info, dict):
            continue
        terminal = info.get("terminal")
        row.update(directory=d, agent=info, cards=open_cards(d),
                   terminal=terminal if isinstance(terminal, str) and ID.match(terminal) else None)
        row["status"], row["spaceName"] = terminal_status(row) if row["terminal"] else ("unknown", None)
    return rows


def status_of(row):
    return terminal_status(row)[0]


def terminal_status(row):
    """(status word, the Herdr app's name of the space or None) of a row's terminal. The name is the part before
    " / " of the terminal's `where` label, which the app writes; only for a live terminal labelled for the space."""
    code, out, _err = call_hc(["get", row["terminal"], "--json"])
    try:
        info = json.loads(out) if code == 0 else {}
    except ValueError:
        info = {}
    info = info if isinstance(info, dict) else {}
    labels = info.get("labels") if isinstance(info.get("labels"), dict) else {}
    if info.get("state") != "live" or labels.get("herdr.pa") != row["space"] \
            or not pa.launcher_alive(row["directory"], row["terminal"]):
        return "stopped", None
    where = labels.get("where")
    name = " ".join(where.split(" / ", 1)[0].split()) if isinstance(where, str) else ""
    ok = 0 < len(name) <= 80 and not any(is_control(ch) for ch in name)
    return pa.status_word(info) or "unknown", name if ok else None


def last_reply(row):
    """(source, text, written) of the agent's last reply: its Claude transcript's last assistant turn after the last
    message to it, else its screen from hc read (written None). source says which, and why the screen."""
    info = row["agent"]
    path = pa.transcript_path(info.get("project"), info.get("sessionId"))
    why = "no transcript"
    if path and os.path.isfile(path) and not os.path.islink(path):
        try:
            data = pa.read_tail(path, TRANSCRIPT_TAIL).decode("utf-8", "replace")
        except OSError:
            data = ""
        records = []
        for line in data.splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and not r.get("isSidechain"):
                records.append(r)
        start = max([i for i, r in enumerate(records) if r.get("type") == "user" and pa.is_message(r)], default=-1)
        texts, written = [], None
        for r in records[start + 1:]:
            content = pa.as_dict(r.get("message")).get("content") if r.get("type") == "assistant" else None
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    texts.append(block["text"])
                    written = r.get("timestamp")
        if texts:
            return "its transcript", "\n\n".join(texts), written
        why = "no reply in its transcript"
    if not row["terminal"]:
        return "nothing ({}, and no terminal address)".format(why), "", None
    code, out, err = call_hc(["read", row["terminal"], "--json"])
    try:
        text = json.loads(out).get("text") if code == 0 else None
    except (ValueError, AttributeError):
        text = None
    if not isinstance(text, str):
        return "nothing ({}; hc read failed: {})".format(why, (err or out).strip()[:200]), "", None
    return "its screen ({})".format(why), text, None


def status_line(directory, now):
    """Tasks by state, the next due task and the next pass (ledger.json, schedule.json)."""
    ledger = pa.read_json_safe(os.path.join(directory, "ledger.json"))
    tasks = [t for t in (ledger.get("tasks") if isinstance(ledger, dict) else None) or [] if isinstance(t, dict)]
    counts = {}
    for t in tasks:
        counts[str(t.get("state") or "?")] = counts.get(str(t.get("state") or "?"), 0) + 1
    parts = ["tasks: " + (", ".join("{} {}".format(k, v) for k, v in sorted(counts.items())) or "none")]
    due = sorted((t for t in tasks if t.get("state") != "done" and epoch_of(t.get("due")) is not None),
                 key=lambda t: epoch_of(t.get("due")))
    if due:
        parts.append("next due: {} {}".format(due[0].get("id"), until(due[0].get("due"), now)))
    schedule = pa.read_json_safe(os.path.join(directory, "schedule.json"))
    if isinstance(schedule, dict):
        parts.append("passes paused" if schedule.get("paused") else
                     "next pass " + until(schedule.get("nextPass"), now) if schedule.get("nextPass") else "no pass planned")
    return "; ".join(parts)


def send(terminal, text):
    """hc send <terminal> -- <text>: (ok, what hc said)."""
    code, out, err = call_hc(["send", terminal, "--", text], timeout=SEND_TIMEOUT)
    return code == 0, (out + err).strip() or ("sent" if code == 0 else "hc send failed ({})".format(code))


# ---- push cards: pa-push-main, as the panel runs it --------------------------------------------------------------

def push_tool(argv, timeout):
    """(exit code, JSON object or None, what it said) of pa-push-main; stdin stays this terminal."""
    try:
        r = subprocess.run(["pa-push-main"] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, errors="replace", timeout=timeout)
    except FileNotFoundError:
        return None, None, "pa-push-main is not installed"
    except subprocess.TimeoutExpired:
        return None, None, "pa-push-main {} did not answer in {} s".format(argv[0], timeout)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = None
    return r.returncode, out if isinstance(out, dict) else None, (r.stderr or r.stdout or "").strip()[:600]


def check_argv(card_id, space):
    return ["check", card_id, "--space", space, "--json"]


def run_argv(card_id, label, space, seen, note):
    return ["run", card_id, "--answer", label, "--space", space] + (["--seen", seen] if seen else []) + ["--json"] \
        + (["--note", note] if note else [])


def push_options(card):
    if pa.pushing_queue_card(card):
        return [o for o in card.get("options") or [] if isinstance(o, dict) and isinstance(o.get("label"), str)]
    return [{"label": PUSH, "detail": "Push exactly what is listed above, as a fast-forward. No force."},
            {"label": NOT_NOW, "detail": "Nothing is pushed. The card closes."}]


def runs_label(card, label):
    if not label or label in (NOT_NOW, pa.OTHER):
        return False
    if pa.pushing_queue_card(card):
        return any(o["label"] == label and isinstance(o.get("count"), int) and not isinstance(o.get("count"), bool)
                   and o["count"] > 0 for o in push_options(card))
    return label == PUSH


def check_ready(check):
    return isinstance(check, dict) and check.get("ok") is True and not check.get("done") and \
        isinstance(check.get("seen"), str) and bool(check["seen"]) and pa.as_dict(check.get("caller")).get("ok") is True


def result_line(result):
    """`pushed <url> <branch> <from>..<to>` of a run's result object (the panel's resultLine), else ""."""
    if not isinstance(result, dict):
        return ""
    text = lambda v: "" if v is None else str(v)  # noqa: E731
    short = lambda sha: sha[:7] if isinstance(sha, str) and sha else "none"  # noqa: E731
    return "pushed {} {} {}..{}".format(text(result.get("url")), text(result.get("branch")), short(result.get("from")),
                                        short(result.get("to")))


def push_notice(name, card, label, note, code, out, said):
    """(notice, unknown) after pa-push-main run, as the panel words it; `name`: the card as the person reads it."""
    queue = pa.pushing_queue_card(card)
    known = [o["label"] for o in push_options(card)] + [pa.OTHER] if queue else [PUSH, NOT_NOW, pa.OTHER]
    out = out or {}
    answer = out.get("answer") if code == 0 and out.get("answer") in known else label
    pushed = out.get("ok") is True and (queue or out.get("done") is True) and isinstance(out.get("result"), dict)
    if code not in (0, 1, 2) or (code != 0 and out.get("ok") is not False) or (code == 0 and runs_label(card, answer) and not pushed):
        unknown = "pa-push-main run exited with {}{}{}".format(
            code, " without a result that says it pushed" if code == 0 else "", ": " + said if said else "")
        return "card {} answered {}; result unknown ({}); the panel checks the card again".format(name, label, unknown), True
    if code == 0:
        what = str(out.get("message") or result_line(out.get("result")) or "pushed")
        if what.startswith(name + ": "):
            what = what[len(name) + 2:]
        if answer != label:
            return "card {} was already answered {}; {}".format(name, answer, what), False
        if queue and runs_label(card, label):
            return "card {}".format(out.get("message") or "{} answered {}".format(name, label)), False
        if label == PUSH:
            return "card {} answered Push; result: {}".format(name, what), False
        if label == pa.OTHER:
            return 'card {} answered Other (nothing was pushed), in the person\'s own words: "{}"'.format(
                name, pa.words_cut(note, 400)), False
        return "card {} answered Not now".format(name), False
    error = str(pa.as_dict(out.get("refusal")).get("message") or out.get("message") or said
                or "pa-push-main run exited with {}".format(code))
    return "card {} answered {}; refused: {} (the card stays open)".format(name, label, error), False


def check_lines(check, said):
    """The push check's result in words: whether it may push, then the facts it knows (an unknown one is left out)."""
    if not isinstance(check, dict):
        return ["The push check gave no result: " + (said or "nothing printed")]
    lines = ["Checked just now (not read from the card file):"]
    refusal = pa.as_dict(check.get("refusal"))
    lines.append("Ready to push." if check.get("ok") is True else "Push is not possible now: {}".format(refusal.get("message") or "no reason given"))
    facts = pa.as_dict(check.get("facts"))
    word = lambda k: facts[k] if isinstance(facts.get(k), str) and facts[k] else None  # noqa: E731
    sha = lambda k: word(k)[:7] if word(k) and re.fullmatch(r"[0-9a-f]{7,64}", word(k)) else word(k)  # noqa: E731
    for label, value in (("Repository", word("path")), ("Pushes to", " ".join(x for x in (word("url"), word("branch")) if x)),
                         ("Remote now", sha("remoteNow")), ("Local now", sha("localNow"))):
        if value:
            lines.append("{}: {}".format(label, value))
    if isinstance(facts.get("count"), int) and not isinstance(facts.get("count"), bool):
        lines.append("Commits to push: {}".format(facts["count"]))
    for o in check.get("options") or []:
        if isinstance(o, dict):
            lines.append("{}: merges now {}".format(o.get("label"), ", ".join(map(str, o.get("mergeNow") or [])) or "nothing"))
    return lines


# ---- the SSH link and the login hint -----------------------------------------------------------------------------

def phone_command(space=None, card=None):
    return "pa-phone" + (" --space " + shlex.quote(space) if space else "") + (" --card " + shlex.quote(card) if card else "")


def host_name(fqdn):
    host = str(fqdn or "").strip().lower()
    return host[:-1] if host.endswith(".") else host


def link_for(space, card, fqdn, phone_link):
    """{link, command, why}: the profile's phoneLink {host: regex, url: template with {host} and {cmd}} filled with
    this machine's name (when it fullmatches) and the command, percent-encoded."""
    cmd = phone_command(space, card)
    if not (isinstance(phone_link, dict) and isinstance(phone_link.get("host"), str) and isinstance(phone_link.get("url"), str)):
        return {"link": None, "command": cmd, "why": "the profile has no phoneLink"}
    host = host_name(fqdn)
    try:
        ok = bool(host) and host.isascii() and len(host) <= 253 and all(1 <= len(p) <= 63 for p in host.split(".")) \
            and re.fullmatch(phone_link["host"], host) is not None
    except re.error:
        return {"link": None, "command": cmd, "why": "the profile's phoneLink host pattern is not a valid pattern"}
    if not ok:
        return {"link": None, "command": cmd, "why": "this machine's name ({}) is not one the profile's link reaches".format(host or "empty")}
    url = phone_link["url"].replace("{host}", urllib.parse.quote(host, safe=".-")).replace("{cmd}", urllib.parse.quote(cmd, safe=""))
    return {"link": url, "command": cmd, "why": None}


def profile_link(space):
    """The phoneLink of the space's profile (agent.json), else of the default profile; None when there is none."""
    d = space_folder(space) if space else None
    info = pa.read_json_safe(os.path.join(d, "agent.json")) if d else None
    try:
        p = pa.load_profile(info.get("profile") if isinstance(info, dict) and isinstance(info.get("profile"), str) else None)
    except (pa.Problem, OSError, ValueError):
        return None
    return p.get("phoneLink")


def hint_lines(now):
    """At most 6 lines: per agent with open cards or tasks done in the last 24 h, then how to open it. Files only."""
    reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json"))
    listed = reg.get("agents") if isinstance(reg, dict) else None
    lines = []
    for a in listed if isinstance(listed, list) else []:
        d = space_folder(a.get("space")) if isinstance(a, dict) else None
        if not d:
            continue
        cards = len(open_cards(d))
        ledger = pa.read_json_safe(os.path.join(d, "ledger.json"))
        tasks = (ledger.get("tasks") if isinstance(ledger, dict) else None) or []
        done = sum(1 for t in tasks if isinstance(t, dict) and t.get("state") == "done"
                   and epoch_of(t.get("updated")) is not None and now - epoch_of(t.get("updated")) <= 86400)
        if cards or done:
            lines.append(clean("{}: {} open card{}, {} task{} done in 24 h".format(
                a.get("name") or a.get("space"), cards, "" if cards == 1 else "s", done, "" if done == 1 else "s")).replace("\n", " "))
    return lines[:5] + ["Open it: pa-phone"] if lines else []


# ---- screens -----------------------------------------------------------------------------------------------------

class App:
    def __init__(self, term, now=time.time):
        self.term, self.now = term, now

    def home(self, space=None, card=None):
        while True:
            try:
                if space:
                    row = next((r for r in agents() if r["space"] == space), None)
                    target, space = space, None
                    if row is None:
                        self.term.say("No agent of space {} on this machine.".format(target))
                    else:
                        self.agent_screen(row, card)
                        continue
                self.agents_screen()
            except Home:
                continue

    def agents_screen(self):
        while True:
            rows = agents()
            body = ["Project Agents on this machine:" if rows else "No Project Agents in this machine's registry."]
            items = ["{} - {}, {} card{}, ..{}".format(r["name"], r["status"], len(r["cards"]),
                                                        "" if len(r["cards"]) == 1 else "s", r["space"][-6:]) for r in rows]
            got = choose(self.term, body, items)
            if got == "r" or got == "b":
                continue
            self.agent_screen(rows[got])

    def refresh(self, row):
        return next((r for r in agents() if r["space"] == row["space"]), row)

    def unreadable(self, row):
        """True, having said so, when the row's space cannot be read: its screen is never opened or kept open."""
        if row["status"] != "unreadable":
            return False
        self.term.say("That space cannot be read (its id, folder or agent.json); it is not opened.")
        return True

    def agent_screen(self, row, card=None):
        if self.unreadable(row):
            return
        if card:
            entry = next((e for e in row["cards"] if e["id"] == card or pa.card_word(card) == e.get("number")), None)
            if entry is None:
                self.term.say("No open card {} in this space.".format(card))
            else:
                self.card_screen(row, entry)
            row = self.refresh(row)
        while not self.unreadable(row):
            body = [row["name"] + " (" + row["status"] + ")", "space " + row["space"],
                    "project " + str(row["agent"].get("project")), "terminal " + str(row["terminal"]),
                    status_line(row["directory"], self.now())]
            got = choose(self.term, body, ["Last reply", "Send a message", "Cards ({} open)".format(len(row["cards"]))])
            if got == "b":
                return
            if got == 0:
                self.reply_screen(row)
            elif got == 1:
                self.message_screen(row)
            elif got == 2:
                self.cards_screen(row)
            row = self.refresh(row)

    def reply_screen(self, row):
        while True:
            source, text, written = last_reply(row)
            head = "Last reply, from {}{}".format(source, ", " + ago(written, self.now()) if source == "its transcript" else "")
            if choose(self.term, [head, text or "(empty)"]) == "b":
                return

    def message_screen(self, row):
        if row["status"] in ("stopped", "unknown", "unreadable"):
            self.term.say("Not sent: {} is {}.".format(row["name"], row["status"]))
            return
        self.term.say("Type one line for {}, then Enter. An empty line cancels.".format(row["name"]))
        text = self.term.read()
        if not text.strip():
            self.term.say("Nothing sent.")
            return
        why = typed_refusal(text)
        if why:
            self.term.say("Not sent: " + why + ".")
            return
        self.term.say("To send:")
        self.term.say(text)
        if text.lstrip()[:1] in ("/", "!", "#"):
            self.term.say("Warning: " + WARN_COMMAND + ".")
        if not confirm(self.term, "send?"):
            self.term.say("Not sent.")
            return
        ok, said = send(row["terminal"], text)
        self.term.say(("Sent. " if ok else "Not sent. ") + said)

    def cards_screen(self, row):
        while True:
            cards = row["cards"]
            items = [card_item(e) for e in cards]
            got = choose(self.term, ["Open cards, in the agent's order:" if cards else "No open cards."], items)
            if got == "b":
                return
            if got != "r" and not cards[got]["why"]:
                self.card_screen(row, cards[got])
            elif got != "r":
                self.term.say("Card {} is not answerable here: {}.".format(pa.card_label(cards[got]["id"], cards[got].get("number")), cards[got]["why"]))
            row = self.refresh(row)

    def card_body(self, entry):
        c, now = entry["card"], self.now()
        head = "c{}".format(entry["number"]) if pa.card_number_ok(entry.get("number")) else "Card " + entry["id"]
        body = ["{} ({}), made {}".format(head, c.get("task") or "no task", ago(c.get("created"), now)),
                str(c.get("question"))]
        if c.get("context"):
            body.append(c["context"] if isinstance(c["context"], str) else json.dumps(c["context"]))
        if isinstance(c.get("copy"), str) and c["copy"].strip():
            body += ["To copy:"] + c["copy"].split("\n")
        if c.get("recommendation"):
            r = c["recommendation"]
            body.append("Recommended: {}".format(r if isinstance(r, str) else json.dumps(r)))
        if isinstance(c.get("evidence"), list) and c["evidence"]:
            body.append("Evidence: " + ", ".join(map(str, c["evidence"])))
        return body

    def card_screen(self, row, entry):
        if pa.is_push(entry["card"]):
            return self.push_screen(row, entry)
        c = entry["card"]
        options, body = [], self.card_body(entry)
        for o in c.get("options") or []:
            label = o.get("label") if isinstance(o, dict) else None
            detail = o.get("detail") if isinstance(o, dict) else None
            if not isinstance(label, str) or not label.strip():
                body.append("(an option without a label, not offered: {})".format(json.dumps(o)[:200]))
            elif label.strip().lower() != pa.OTHER.lower():
                options.append((label, detail))
        items = ["{}{}".format(l, ": " + str(d) if d else "") for l, d in options] + ["Other (your own words)", ASK_ITEM]
        got = choose(self.term, body, items)
        if got in ("b", "r"):
            return
        if got == len(options) + 1:
            return self.ask_card(row, entry)
        other = got == len(options)
        label = pa.OTHER if other else options[got][0]
        words = self.other_words() if other else None
        if other and words is None:
            return
        decisive = bool(c.get("worktree")) or c.get("kind") in ("worktrees", "leftovers")
        what = "Answer {} with {}".format(pa.card_label(entry["id"], entry.get("number")), label)
        if not (code_confirm(self.term, what) if decisive else confirm(self.term, what + "?")):
            self.term.say("Nothing was answered.")
            return
        try:
            saved = pa.answer_card(row["directory"], entry["id"], label, words, entry["text"])
        except pa.Problem as e:
            self.term.say("Not answered: {}.".format(e))
            return
        self.term.say("Answered {}.".format(saved["answer"]))
        lower = "" if pa.is_other(saved) else label.lower()
        decided = "active" if lower.startswith("approve") else "declined" if lower.startswith("decline") else None
        if c.get("rule") and decided:
            try:
                pa.decide_rule(row["directory"], c["rule"], decided, "approved" if decided == "active" else "declined")
            except (OSError, ValueError) as e:
                self.term.say("The answer was saved; the rule was not changed: {}".format(e))
        self.tell(row, pa.panel_notice(pa.card_name(row["directory"], entry["id"]), saved))

    def other_words(self):
        """The person's own words for an Other answer, trimmed and shown back before the confirm; None (said why)
        when the line is empty or refused."""
        self.term.say("Type your answer on one line, then Enter. An empty line cancels.")
        typed = self.term.read()
        why = typed_refusal(typed) if typed.strip() else "an Other answer needs your own words"
        if why:
            self.term.say("Nothing was answered: " + why + ".")
            return None
        words = typed.strip()
        self.term.say("Your answer:")
        self.term.say(words)
        return words

    def ask_card(self, row, entry):
        """The person's question about the card: one line sent to the agent as card_ask_notice. It answers nothing and
        writes nothing; the card stays open."""
        self.term.say("Type your question on one line, then Enter. An empty line cancels.")
        typed = self.term.read()
        if not typed.strip():
            self.term.say("Nothing was asked.")
            return
        why = typed_refusal(typed.replace("\t", " "))  # a tab is folded as a space; every other control is refused
        words = re.sub(r"\s+", " ", typed).strip()
        if why:
            self.term.say("Not sent: " + why + ".")
            return
        notice = pa.card_ask_notice(pa.card_name(row["directory"], entry["id"]), words)
        row = self.refresh(row)
        if row["status"] in ("stopped", "unknown", "unreadable") or not row["terminal"]:
            ok, said = False, "the agent is {}".format(row["status"])
        else:
            ok, said = send(row["terminal"], notice)
        if not ok:
            self.term.say("Not sent ({}); nothing was recorded. Ask again later, or in chat.".format(said))
            return
        now = pa.read_json_safe(os.path.join(row["directory"], "decisions", entry["id"] + ".json"))
        open_now = isinstance(now, dict) and now.get("status") == "open"
        self.term.say("Asked; the card stays open." if open_now else "Asked; the card is no longer open.")

    def tell(self, row, notice):
        row = self.refresh(row)
        if row["status"] in ("stopped", "unknown", "unreadable") or not row["terminal"]:
            self.term.say("The agent was not told ({}); it reads the card on its next pass.".format(row["status"]))
            return
        ok, said = send(row["terminal"], notice)
        self.term.say("The agent was told." if ok else
                      "The agent was not told ({}); it reads the card on its next pass.".format(said))

    def push_screen(self, row, entry):
        c, space = entry["card"], row["space"]
        code, check, said = push_tool(check_argv(entry["id"], space), CHECK_TIMEOUT)
        checked = time.monotonic()
        options = push_options(c)
        items = ["{}{}".format(o["label"], ": " + str(o.get("detail")) if o.get("detail") else "") for o in options] \
            + ["Other (your own words; nothing is pushed)", ASK_ITEM]
        got = choose(self.term, self.card_body(entry)[:2] + check_lines(check, said), items)
        if got in ("b", "r"):
            return
        if got == len(options) + 1:
            return self.ask_card(row, entry)
        label = pa.OTHER if got == len(options) else options[got]["label"]
        runs = runs_label(c, label)
        if runs and not check_ready(check):
            self.term.say("Not answered: the check did not pass, so {} cannot run now.".format(label))
            return
        note = self.other_words() if label == pa.OTHER else None
        if label == pa.OTHER and note is None:
            return
        what = "Answer {} with {}".format(pa.card_label(entry["id"], entry.get("number")), label)
        if not code_confirm(self.term, what):
            self.term.say("Nothing was answered.")
            return
        seen = None
        if runs:
            while time.monotonic() - checked > FRESH:  # the facts confirmed are too old: show new ones, ask again
                code, check, said = push_tool(check_argv(entry["id"], space), CHECK_TIMEOUT)
                checked = time.monotonic()
                self.term.say("The check was over {} s old; pa-push-main checked again:".format(FRESH))
                for line in check_lines(check, said):
                    self.term.say(line)
                if not check_ready(check):
                    self.term.say("Not answered: the check again did not pass.")
                    return
                if not code_confirm(self.term, what + ", on this new check"):
                    self.term.say("Nothing was answered.")
                    return
            seen = check["seen"]
        self.term.say("Running pa-push-main run...")
        code, out, said = push_tool(run_argv(entry["id"], label, space, seen, note), RUN_TIMEOUT)
        notice, unknown = push_notice(pa.card_name(row["directory"], entry["id"]), c, label, note, code, out, said)
        self.term.say(notice)
        self.tell(row, notice)
        if unknown:
            _code, check, said = push_tool(check_argv(entry["id"], space), CHECK_TIMEOUT)
            for line in check_lines(check, said):
                self.term.say(line)


# ---- entry point -------------------------------------------------------------------------------------------------

def id_arg(value):
    if not ID.match(value):
        raise argparse.ArgumentTypeError("not an id: {!r}".format(value[:80]))
    return value


def parser():
    p = argparse.ArgumentParser(prog="pa-phone", allow_abbrev=False,
                                description="The Project Agents on this machine, for a phone's SSH terminal.")
    p.add_argument("--space", type=id_arg, help="open this space's agent")
    p.add_argument("--card", type=id_arg, help="with --space: open this card")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--link", action="store_true", help="print the SSH link and the command as JSON")
    mode.add_argument("--hint", action="store_true", help="a few lines for a login shell when something waits")
    return p


def gate(env=None):
    return pa_push.caller_refusal(os.environ if env is None else env, pa_push.ancestors(), mode="phone")


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if args.card and not args.space:
        p.error("--card needs --space")
    if args.hint and (args.space or args.card):
        p.error("--hint takes no --space or --card")
    if args.link:
        print(json.dumps(link_for(args.space, args.card, socket.getfqdn(), profile_link(args.space))))
        return 0
    if args.hint:
        if not (os.isatty(0) and os.isatty(1)) or not os.environ.get("SSH_TTY") or gate():
            return 0
        for line in hint_lines(time.time()):
            print(line)
        return 0
    why = gate()
    if why:
        print("pa-phone: " + why, file=sys.stderr)
        return 3
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # a character the login's locale cannot print shows as ?
    app = App(Term())
    try:
        app.home(args.space, args.card)
    except (Quit, EOFError):
        print()
        return 0
    except KeyboardInterrupt:
        print()
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())

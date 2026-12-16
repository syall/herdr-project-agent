#!/usr/bin/env python3
"""Worker places, the Project Agent's waiting list, the person's start order (t-083 J1) and the task order (t-097 J1).
Python standard library only (3.7+).

  pa-places show [--json]                     places with their limits and holders, then the waiting list
  pa-places next [--json]                     the waiting jobs in effective order, each `start` or why not
  pa-places limits [--json]                   the limits per kind, where each comes from, ignored values
  pa-places tasks [--json]                    the task ranking (the person's task order over the Project Agent's)
  pa-places add <task> --job J --kind K --role R [--source pa|queue] [--blocked-by LINE]   wait at the end
  pa-places block <id> --why LINE | unblock <id> [--why LINE] | drop <id> --why LINE   (a job keeps every reason it
                                              is blocked for; unblock --why ends one, unblock alone all)
  pa-places start <id> --worker ADDR          take it off the list; prints the place to record in the ledger

Kinds of place (their meaning is here, their numbers in space.json's `places`): working (a job that runs tests),
no-test (a job that runs none: it takes a working place, else the no-test extra place), suite (a job at the
full-suite step: a working place and one of the suite places). Seats are pooled: working and suite holders together
stay within `working`; all holders within `working` + `no-test`; suite holders within `suite`.

waiting.json, in the space's state folder, is written by this tool only, under <state>/.places.lock, whole (temp file
and rename); each change appends one journal line ("trigger": "places"). Workers' shells are refused the writes.
start-order.json and task-order.json are the person's (the panel writes them); space.json is the space's settings
(the panel, or the Project Agent at the person's word): this tool reads them and writes none of them. The waiting list's movable jobs follow their task's place in the task ranking
(task-order.json over the ledger's taskOrder, then created order) once a task order exists (a readable task-order.json
or a ledger taskOrder); until then they keep the added order. The start order's pins then move single jobs. The hold: the last journal line with a "hold" key ("on" or "off") decides; when that cannot be told,
`hold unknown` and nothing starts.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import time

sys.dont_write_bytecode = True  # keep tools/ free of caches
import pa  # noqa: E402
import pa_hooks  # noqa: E402

WAITING_FILE = "waiting.json"
ORDER_FILE = "start-order.json"
TASK_ORDER_FILE = "task-order.json"
SPACE_FILE = "space.json"
LOCK_FILE = ".places.lock"
LOCK_WAIT = 30  # seconds a write command waits for another one
KINDS = ("working", "no-test", "suite")
DEFAULTS = {"working": 4, "no-test": 0, "suite": None}  # suite None: no cap beyond working
SAFE_WHOLE = 2 ** 53 - 1  # the largest limit places.js holds exactly (Number.isSafeInteger)
SOURCES = ("pa", "queue")
ORDER_WHY = {"missing": "no start order yet", "empty": "start-order.json is empty",
             "not-json": "start-order.json is not JSON", "not-object": "start-order.json is not a JSON object",
             "version": "start-order.json is not version 1 or 2",
             "order": "start-order.json's order is not a list of job ids",
             "pins": "start-order.json's pins are not a list of {id, slot}",
             "unreadable": "start-order.json cannot be read"}
TASK_ORDER_WHY = {"empty": "task-order.json is empty", "not-json": "task-order.json is not JSON",
                  "not-object": "task-order.json is not a JSON object", "version": "task-order.json is not version 1",
                  "order": "task-order.json's order is not a list of task ids",
                  "last": "task-order.json's last is not a list of task ids",
                  "unreadable": "task-order.json cannot be read"}
RANKED = ("in-progress", "investigating", "review", "queued")  # their sections show ranks and move buttons
HIDDEN = ("needs-decision", "parked")  # in the ranking with a hidden rank: no number, no buttons, no jobs for parked
MOVES = ("up", "down", "top", "bottom")
HOLD_WHY = {"on": "hold on", "unknown": "hold unknown", "no-terminals": "terminal list unavailable"}
LABEL = {"working": "working", "no-test": "no-test extra", "suite": "suite"}


class Refused(Exception):
    pass


class Unreadable(Exception):
    """A file that is there but cannot be read (t-133, t-083 RL2): not allowed, a folder, not UTF-8 text."""


# ---- pure: limits, order, allocation, hold (the shared cases in tests/samples/places-cases.json) ----------------

def whole(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def defaults(note=None):
    return dict(DEFAULTS), {k: "default" for k in KINDS}, [note] if note else []


def limits_from(space_doc):
    """(limits, sources, notes) from space.json's document: per kind, its `places` value when it is a whole number
    >= 0 (source "space.json"); else the default. A document that is not a version 1 object gives the defaults and one
    note; bad values and unknown kinds are named once each: the known kinds in KINDS order, then the unknown ones by
    code point (places.js limitsFrom gives the same notes in the same order)."""
    if not isinstance(space_doc, dict):
        return defaults("space.json is not a JSON object; the default limits are used")
    version = space_doc.get("version")
    if type(version) is not int or version != 1:
        return defaults("space.json is not version 1; the default limits are used")
    limits, sources, notes = defaults()
    if "places" not in space_doc:
        return limits, sources, notes
    places = space_doc["places"]
    if not isinstance(places, dict):
        return limits, sources, ["space.json: places is not an object; ignored"]
    for kind in KINDS:
        if kind not in places:
            continue
        if whole(places[kind]) and places[kind] <= SAFE_WHOLE:
            limits[kind], sources[kind] = places[kind], "space.json"
        else:
            notes.append("space.json: places.{} is not a whole number >= 0; ignored".format(kind))
    for kind in sorted(k for k in places if k not in KINDS):
        notes.append("space.json: places has an unknown kind {}; ignored".format(quoted(kind)))
    return limits, sources, notes


def quoted(text):
    """The text as JSON.stringify writes it: JSON quotes, a lone surrogate as \\uXXXX, every other character as is."""
    return re.sub("[\ud800-\udfff]", lambda m: "\\u{:04x}".format(ord(m.group())), json.dumps(text, ensure_ascii=False))


def blank(text):
    """Only JSON's own white space (RFC 8259: space, tab, LF, CR): what "empty" means here and in places.js and tasks.js
    (str.strip and String.trim each strip more, and not the same more). t-211 rules round 2."""
    return not text.strip(" \t\n\r")


def no_constant(name):
    raise ValueError("{} is not JSON".format(name))


def read_space(text):
    """(limits, sources, notes) from space.json's text (None: no file, the defaults and no note). Not JSON (NaN and
    Infinity included, as JSON.parse), empty, or not a version 1 object: the defaults and one note."""
    if text is None:
        return defaults()
    if blank(text):
        return defaults("space.json is empty; the default limits are used")
    try:
        doc = json.loads(text, parse_constant=no_constant)
    except ValueError:
        return defaults("space.json is not valid JSON; the default limits are used")
    return limits_from(doc)


def strings(value):
    return isinstance(value, list) and all(isinstance(i, str) for i in value)


def read_order(text):
    """(start, error code or None, why or None) from start-order.json's text (None: no file; Unreadable: a file that
    cannot be read). start, when readable:
    {"version": 1, "order": [job ids]} (t-083's whole list) or {"version": 2, "pins": [{id, slot}]} (t-097 R10)."""
    if isinstance(text, Unreadable):
        return None, "unreadable", ORDER_WHY["unreadable"]
    if text is None:
        return None, "missing", ORDER_WHY["missing"]
    if blank(text):
        return None, "empty", ORDER_WHY["empty"]
    try:
        doc = json.loads(text)
    except ValueError:
        return None, "not-json", ORDER_WHY["not-json"]
    if not isinstance(doc, dict):
        return None, "not-object", ORDER_WHY["not-object"]
    version = doc.get("version")
    if isinstance(version, bool) or version not in (1, 2):
        return None, "version", ORDER_WHY["version"]
    if version == 1:
        if not strings(doc.get("order")):
            return None, "order", ORDER_WHY["order"]
        return {"version": 1, "order": doc["order"]}, None, None
    pins = doc.get("pins")
    if not isinstance(pins, list) or not all(isinstance(p, dict) and isinstance(p.get("id"), str) and whole(p.get("slot"))
                                             for p in pins):
        return None, "pins", ORDER_WHY["pins"]
    return {"version": 2, "pins": [{"id": p["id"], "slot": p["slot"]} for p in pins]}, None, None


def order_line(code):
    if code is None:
        return None
    if code == "missing":
        return "no start order yet; the Project Agent's order is used"
    return "start order unreadable: {}; the Project Agent's order is used".format(ORDER_WHY[code])


def job_task(j):
    return j.get("task") if isinstance(j.get("task"), str) else j["id"].partition("/")[0]


def effective_order(jobs, start, rank=None):
    """The jobs in effective order (t-097 R9, R10). Queue jobs keep their index. The movable jobs are sorted by their
    task's place in `rank` (the ranked task ids, top first; one task's jobs and the jobs of unranked tasks keep their
    added order, unranked after ranked); then the start order's pins apply oldest first, each taking its job out and
    putting it at `slot` among the movable jobs (clamped to the end; a pin whose job is not a waiting movable job is
    ignored). A version 1 start order is read as pins 0, 1, 2 ... over its ids that are waiting, so it keeps t-083's
    meaning (those jobs first, in its order, then the others)."""
    movable = [j for j in jobs if j.get("source") != "queue"]
    if rank:
        place = {}
        for k, tid in enumerate(rank):
            place.setdefault(tid, k)
        movable.sort(key=lambda j: place.get(job_task(j), len(place)))  # stable
    waiting = {j["id"] for j in movable}
    if start and start.get("version") == 1:
        named = []
        for i in start["order"]:
            if i in waiting and i not in named:
                named.append(i)
        pins = [(i, k) for k, i in enumerate(named)]
    else:
        pins = [(p["id"], p["slot"]) for p in (start or {}).get("pins") or []]
    for i, slot in pins:
        at = next((k for k, j in enumerate(movable) if j["id"] == i), None)
        if at is None:
            continue
        j = movable.pop(at)
        movable.insert(min(slot, len(movable)), j)
    it = iter(movable)
    return [j if j.get("source") == "queue" else next(it) for j in jobs]


# ---- pure: the person's task order (the shared cases in tests/samples/task-order-cases.json) ---------------------

def read_task_order(text):
    """(doc, error code or None, why or None) from task-order.json's text (None: no file; t-097 R1, R2). doc, when
    readable: {order, last, updated}; an unreadable file gives None: nothing of it is used, never the readable part."""
    if isinstance(text, Unreadable):
        return None, "unreadable", TASK_ORDER_WHY["unreadable"]
    if text is None:
        return None, "missing", None
    if blank(text):
        return None, "empty", TASK_ORDER_WHY["empty"]
    try:
        doc = json.loads(text)
    except ValueError:
        return None, "not-json", TASK_ORDER_WHY["not-json"]
    if not isinstance(doc, dict):
        return None, "not-object", TASK_ORDER_WHY["not-object"]
    if doc.get("version") != 1 or isinstance(doc.get("version"), bool):
        return None, "version", TASK_ORDER_WHY["version"]
    if not strings(doc.get("order")):
        return None, "order", TASK_ORDER_WHY["order"]
    last = doc.get("last", [])
    if not strings(last):
        return None, "last", TASK_ORDER_WHY["last"]
    updated = doc.get("updated") if isinstance(doc.get("updated"), str) else None
    return {"order": doc["order"], "last": last, "updated": updated}, None, None


def task_order_line(code):
    """The order line both sides say (R2); None when readable (each side words its own: the person's / yours)."""
    if code is None:
        return None
    if code == "missing":
        return "order: the Project Agent's"
    return "task order unreadable: {}; the Project Agent's order is used".format(TASK_ORDER_WHY[code])


def id_key(tid):
    """Task ids by number: t-9 before t-10."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", tid)]


def task_order_parts(task_order):
    """(order ids, chat entries, shape ok) from the ledger's taskOrder; anything not of its shape counts as empty."""
    if task_order is None:
        return [], [], True
    if not isinstance(task_order, dict):
        return [], [], False
    order, chat = task_order.get("order", []), task_order.get("chat", [])
    ok = isinstance(order, list) and isinstance(chat, list)
    order = [i for i in order if isinstance(i, str)] if isinstance(order, list) else []
    chat = [e for e in chat if isinstance(e, dict) and isinstance(e.get("task"), str)] if isinstance(chat, list) else []
    return order, chat, ok


def effective_tasks(tasks, task_order, doc):
    """The task ranking, top first (t-097 R3): [{id, state, source, quote?}]. tasks: the ledger's; task_order: its
    taskOrder; doc: read_task_order's doc (None: no file or unreadable, J1-D2). Ranked: the ranked and hidden-rank
    states. Chat entries that apply (over == the file's updated, null for no file), the file's order, the Project
    Agent's (taskOrder.order, then created oldest first, undated after, then id by number; reopened tasks after those,
    in the order they were reopened), the file's last. A task reopened since the file was written skips its file
    entries (stale_ids), so a reopened done task starts at the bottom of Queued (t-120)."""
    by_id = {}
    for t in tasks or []:
        if isinstance(t, dict) and isinstance(t.get("id"), str) and t.get("state") in RANKED + HIDDEN:
            by_id.setdefault(t["id"], t)
    out, placed = [], set()

    def put(tid, source, quote=None):
        if tid in by_id and tid not in placed:
            placed.add(tid)
            r = {"id": tid, "state": by_id[tid]["state"], "source": source}
            if source == "chat":
                r["quote"] = quote
            out.append(r)

    order, chat, _ok = task_order_parts(task_order)
    updated = doc["updated"] if doc else None
    stale = stale_ids(by_id.values(), doc)
    for e in chat:
        if e.get("over") == updated:
            put(e["task"], "chat", e.get("quote"))
    for tid in (doc or {}).get("order", []):
        if tid not in stale:
            put(tid, "person")
    last = set(x for x in (doc or {}).get("last", []) if x not in stale)
    for tid in order:
        if tid not in last:
            put(tid, "agent")
    dated = lambda t: isinstance(t.get("created"), str)
    reopened = lambda t: isinstance(t.get("reopened"), str)
    rest = sorted((t for t in by_id.values() if t["id"] not in placed and t["id"] not in last),
                  key=lambda t: (reopened(t), t["reopened"] if reopened(t) else "", not dated(t),
                                 t["created"] if dated(t) else "", id_key(t["id"])))
    for t in rest:
        put(t["id"], "agent")
    for tid in (doc or {}).get("last", []):
        if tid not in stale:
            put(tid, "person")
    return out


def stale_ids(tasks, doc):
    """The tasks reopened at or after the file was written (t-120, t-097 R5): the file's old place for them is not
    read (prune on read; the panel's next write leaves them out). A file with no `updated` counts as older."""
    updated = doc["updated"] if doc else None
    return {t["id"] for t in tasks if isinstance(t, dict) and isinstance(t.get("reopened"), str)
            and (updated is None or t["reopened"] >= updated)}


def move_task(ranking, section, tid, move, order, last):
    """The reference for the panel's moveTask (t-097 R7, J1-D1; no command uses it): the new {order, last} after a
    move of task `tid` in the section of state `section`, or None for a no-op. ranking: [{id, state, source}], top
    first; order, last: the readable file's (empty when there is none). The neighbour is the nearest task of the same
    state; other tasks keep their places. up/down/top write the ranking from the top down to the lower moved place
    into order (the person's ids below stay after it, last keeps only the ids below it); bottom sends the task to the
    end of last. Every write also puts the chat tasks at the top into order (R12). Pure: the inputs are not changed."""
    ids = [r["id"] for r in ranking]
    if tid not in ids or section in HIDDEN or section not in RANKED:
        return None
    i = ids.index(tid)
    if ranking[i]["state"] != section:
        return None
    same = [k for k, r in enumerate(ranking) if r["state"] == section]
    pos = same.index(i)
    seq = list(ids)
    chat_ids = [r["id"] for r in ranking if r["source"] == "chat"]
    chats = len(chat_ids)
    if move == "up" or move == "top":
        if pos == 0:
            return None
        if move == "up":
            j = same[pos - 1]
            seq[i], seq[j] = seq[j], seq[i]
            end = i
        else:
            end = same[0]
            seq.insert(end, seq.pop(i))
    elif move == "down" or move == "bottom":
        if pos == len(same) - 1:
            return None
        if move == "down":
            j = same[pos + 1]
            seq[i], seq[j] = seq[j], seq[i]
            end = j
        else:
            seq.pop(i)
            end = -1
    else:
        return None
    # the prefix runs to the lower moved place and to every chat task's place after the move (a top can shift them)
    lowest_chat = max((k for k, x in enumerate(seq) if x in chat_ids), default=-1)
    prefix = seq[:max(end, lowest_chat) + 1] if move != "bottom" else [x for x in ids[:chats] if x != tid]
    new_order = list(prefix)
    for x in order:
        if x not in new_order and not (move == "bottom" and x == tid):
            new_order.append(x)
    new_last = []
    for x in last:
        if x not in prefix and x not in new_last and x != (tid if move == "bottom" else None):
            new_last.append(x)
    if move == "bottom":
        new_last.append(tid)
    return {"order": new_order, "last": new_last}


def counts(holders):
    """(b, n, s): working-type holders (working, suite, not recorded), no-test holders, suite holders."""
    n = sum(1 for p in holders if p == "no-test")
    s = sum(1 for p in holders if p == "suite")
    return len(holders) - n, n, s


def working_used(b, n, w):
    """The working places in use as drawn: working-type holders, then no-test holders while a working place is free."""
    return b + min(n, max(0, w - b))


def allocate(jobs, limits, holders, hold):
    """One reason per job, in the given (effective) order: {id, action: start|skip|blocked|hold, place, full}.
    holders: the recorded place of each live unfinished worker (None: not recorded). hold: off|on|unknown|no-terminals.
    A working or suite job needs b < working and b + n < working + no-test (the no-test place is only for no-test
    jobs; a no-test holder in a working place takes it). A job marked start counts as a holder for the jobs after it;
    a full kind is skipped, never waited on."""
    w, x, cap = limits["working"], limits["no-test"], limits["suite"]
    b, n, s = counts(holders)
    out = []
    for j in jobs:
        r = {"id": j["id"], "action": None, "place": None, "full": None}
        out.append(r)
        if hold != "off":
            r["action"] = "hold"
            continue
        if j.get("blockedBy"):
            r["action"] = "blocked"
            continue
        kind = j.get("kind")
        free = {"working": w - working_used(b, n, w), "no-test": x - max(0, b + n - w),
                 "suite": None if cap is None else cap - s, "used": working_used(b, n, w), "limit": w}
        if kind == "no-test":
            if b + n < w + x:
                r["action"], r["place"], r["free"] = "start", ("working" if b + n < w else "no-test"), free
                n += 1
            elif x:
                r["action"], r["full"] = "skip", {"kind": "no-test", "used": max(0, b + n - w), "limit": x}
            else:
                r["action"], r["full"] = "skip", {"kind": "working", "used": working_used(b, n, w), "limit": w}
            continue
        if kind == "suite" and cap is not None and s >= cap:
            r["action"], r["full"] = "skip", {"kind": "suite", "used": s, "limit": cap}
        elif b >= w or b + n >= w + x:  # working-type holders below working, and the pooled total below both
            r["action"], r["full"] = "skip", {"kind": "working", "used": working_used(b, n, w), "limit": w}
        else:
            r["action"], r["place"], r["free"] = "start", kind, free
            b += 1
            s += kind == "suite"
    return out


def hold_state(text):
    """off | on | unknown from journal.jsonl's text (None: no journal). The last line with a "hold" key decides;
    a line that is not JSON after it (or with none at all) means it cannot be told."""
    state, doubt = "off", False
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError:
            doubt = True
            continue
        if isinstance(value, dict) and "hold" in value:
            v = value["hold"]
            state = "on" if v == "on" or v is True else "off" if v == "off" or v is False else "unknown"  # t-133: 0, 1 unknown
            doubt = False
    return "unknown" if doubt else state


def start_why(r):
    """Why a job starts (t-133, t-083 nit 7): the place it takes and what is free there, before it takes it."""
    f = r.get("free")
    if not f:
        return "start"
    if r["place"] == "no-test":
        return "start: no-test extra {} free (working {} of {})".format(f["no-test"], f["used"], f["limit"])
    if r["place"] == "suite" and f["suite"] is not None:
        return "start: suite {} free (working {} free)".format(f["suite"], f["working"])
    return "start: working {} free".format(f["working"])


def reason_text(r, job):
    if r["action"] == "start":
        return "{}   record place: {}".format(start_why(r), r["place"])
    if r["action"] == "blocked":
        return "blocked: {}".format(job.get("blockedBy"))
    if r["action"] == "skip":
        f = r["full"]
        return "skip: kind full: {} {} of {}".format(LABEL[f["kind"]], f["used"], f["limit"])
    return r.get("why") or "hold"


# ---- the space's files ------------------------------------------------------------------------------------------

def read_text(path):
    """The file's text; None when there is no such file; Unreadable when it is there but cannot be read."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise Unreadable(getattr(e, "strerror", None) or type(e).__name__)


def read_or_unreadable(path):
    """read_text, with an unreadable file given back as its Unreadable (read_order and read_task_order say so)."""
    try:
        return read_text(path)
    except Unreadable as e:
        return e


def load_waiting(directory):
    path = os.path.join(directory, WAITING_FILE)
    bad = "{} is not a valid waiting list ({}); nothing was changed (the person decides what to do with it)"
    try:
        text = read_text(path)
    except Unreadable as e:
        raise Refused(bad.format(path, "it cannot be read: {}".format(e)))
    if text is None:
        return {"version": 1, "jobs": []}
    try:
        data = json.loads(text)
    except ValueError:
        raise Refused(bad.format(path, "not JSON"))
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise Refused(bad.format(path, 'it needs a "jobs" list'))
    for i, j in enumerate(data["jobs"]):
        if not isinstance(j, dict) or not isinstance(j.get("id"), str) or j.get("kind") not in KINDS \
                or j.get("source", "pa") not in SOURCES:
            raise Refused(bad.format(path, "job {} needs an id, a kind ({}) and a source (pa or queue)".format(
                i + 1, ", ".join(KINDS))))
    seen = set()
    for j in data["jobs"]:
        if j["id"] in seen:
            raise Refused(bad.format(path, "{} is listed twice".format(j["id"])))
        seen.add(j["id"])
    return data


def save_waiting(directory, data):
    data["version"] = 1
    data["updated"] = pa.now()
    pa.write_json(os.path.join(directory, WAITING_FILE), data)


def load_space(directory):
    """(limits, sources, notes) from the space's space.json; one that cannot be read gives the defaults and one note."""
    try:
        return read_space(read_text(os.path.join(directory, SPACE_FILE)))
    except Unreadable as e:
        return defaults("space.json cannot be read ({}); the default limits are used".format(e))


def holders_from(ledger, live, skip=None):
    """The live unfinished workers of the ledger: [{address, task, role, name, started, place, recorded}]."""
    out = []
    for t in ledger.get("tasks") or [] if isinstance(ledger, dict) else []:
        for w in t.get("workers") or [] if isinstance(t, dict) else []:
            if not isinstance(w, dict) or w.get("finished"):
                continue
            address = pa.local_id(str(w.get("address") or ""))
            if not address or address not in live or (skip and address == pa.local_id(skip)):
                continue
            place = w.get("place")
            out.append({"address": address, "task": t.get("id"), "role": w.get("role"), "name": w.get("name"),
                        "started": w.get("started"), "place": place if place in KINDS else None,
                        "recorded": place in KINDS})
    return out


class State:
    """Everything one read command needs, read once."""

    def __init__(self, directory, skip=None):
        self.directory = directory
        self.waiting = load_waiting(directory)
        self.limits, self.sources, self.notes = load_space(directory)
        self.start, self.order_error, _ = read_order(read_or_unreadable(os.path.join(directory, ORDER_FILE)))
        ledger = pa_hooks.read_ledger(directory)
        ledger = ledger if isinstance(ledger, dict) else {}
        self.tasks = [t for t in ledger.get("tasks") or [] if isinstance(t, dict)] if isinstance(ledger.get("tasks"), list) else []
        self.task_order_doc, self.task_order_error, _ = read_task_order(read_or_unreadable(os.path.join(directory, TASK_ORDER_FILE)))
        self.task_order = ledger.get("taskOrder")
        if not task_order_parts(self.task_order)[2]:
            self.notes = self.notes + ["ledger taskOrder is not {order, chat}; ignored"]
        self.ranking = effective_tasks(self.tasks, self.task_order, self.task_order_doc)
        live = pa.live_terminals()
        self.terminals = live is not None
        self.holders = holders_from(ledger, live or {}, skip)
        journal = read_or_unreadable(os.path.join(directory, "journal.jsonl"))
        self.hold = ("unknown" if isinstance(journal, Unreadable) else hold_state(journal)) if self.terminals else "no-terminals"
        # Until a task order exists (a readable task-order.json or a ledger taskOrder), the waiting list keeps the
        # added order, today's priorities (R27, J1-D10); the start order's pins apply either way.
        has_order = self.task_order_doc is not None or (self.task_order is not None and task_order_parts(self.task_order)[2])
        self.jobs = effective_order(self.waiting["jobs"], self.start, [r["id"] for r in self.ranking] if has_order else None)
        self.reasons = allocate(self.jobs, self.limits, [h["place"] for h in self.holders], self.hold)
        for r in self.reasons:
            if r["action"] == "hold":
                r["why"] = HOLD_WHY[self.hold]

    def limit_text(self, kind):
        value = self.limits[kind]
        shown = "none" if value is None else value
        source = self.sources[kind]
        return "{} {} {}".format(kind, shown, "(default)" if source == "default" else "from " + source)


# ---- the lock and the worker refusal ----------------------------------------------------------------------------

@contextlib.contextmanager
def places_lock(directory):
    """<state>/.places.lock: one write command at a time in a space."""
    with open(os.path.join(directory, LOCK_FILE), "a") as f:
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    raise Refused("another pa-places is running in this space; try again in a minute")
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def refuse_worker(directory):
    """Workers never run a write command: a task record above this folder, or this terminal is a ledger worker."""
    record = pa_hooks.find_task(os.getcwd())
    if record:
        raise Refused("workers do not run pa-places (this folder is the worktree of task {}); say in your report "
                      "what is ready".format(record.get("task")))
    me = pa.local_id(os.environ.get("HC_TERMINAL_ID") or "")
    if me:
        for t in pa_hooks.read_ledger(directory).get("tasks", []):
            for w in t.get("workers") or []:
                if isinstance(w, dict) and pa.local_id(str(w.get("address") or "")) == me:
                    raise Refused("workers do not run pa-places ({} is a worker of {} in the ledger)".format(me, t.get("id")))


def space(args):
    directory, _agent = pa.space_for_command(args.space)
    return directory


@contextlib.contextmanager
def writing(args):
    directory = space(args)
    refuse_worker(directory)
    with places_lock(directory):
        yield directory, load_waiting(directory)


def journal(directory, event, job, **kw):
    line = {"trigger": "places", "event": event, "task": job.get("task"), "job": job.get("job"), "id": job["id"]}
    line.update(kw)
    pa_hooks.append_journal(directory, line)


def find(data, job_id):
    for i, j in enumerate(data["jobs"]):
        if j.get("id") == job_id:
            return i, j
    raise Refused("{} is not waiting; nothing was changed".format(job_id))


# ---- commands ---------------------------------------------------------------------------------------------------

def cmd_add(args):
    pa.ident(args.task, "task id")
    pa.ident(args.job, "job")
    job_id = "{}/{}".format(args.task, args.job)
    with writing(args) as (directory, data):
        if any(j.get("id") == job_id for j in data["jobs"]):
            raise Refused("{} is already waiting; nothing was changed".format(job_id))
        job = {"id": job_id, "task": args.task, "job": args.job, "kind": args.kind, "role": args.role,
               "source": args.source, "added": pa.now(), "blockedBy": args.blocked_by or None}
        data["jobs"].append(job)
        save_waiting(directory, data)
        journal(directory, "add", job, kind=args.kind, source=args.source, **({"why": job["blockedBy"]} if job["blockedBy"] else {}))
    print("{} waits at {} ({})".format(job_id, len(data["jobs"]), args.kind))
    return 0


def given_why(args):
    """--why must say something (t-133, t-083 nit 6): a blank one would store a blocker that reads as none."""
    if not (args.why or "").strip():
        raise Refused("--why needs the reason, in words; nothing was changed")
    return args.why


def reasons_of(job):
    """Every reason a job is blocked for, first first (t-120): blockedBy, then blockedAlso."""
    also = job.get("blockedAlso") if isinstance(job.get("blockedAlso"), list) else []
    return [r for r in [job.get("blockedBy")] + also if isinstance(r, str) and r]


def set_reasons(job, reasons):
    job["blockedBy"] = reasons[0] if reasons else None
    if len(reasons) > 1:
        job["blockedAlso"] = reasons[1:]
    else:
        job.pop("blockedAlso", None)


def cmd_block(args):
    """A job already blocked keeps its earlier reason (t-120, t-097 J3 RL-2): blockedBy stays the first, the others
    are in blockedAlso, and each is ended by its own unblock --why."""
    given_why(args)
    with writing(args) as (directory, data):
        _i, job = find(data, args.id)
        reasons = reasons_of(job)
        if args.why not in reasons:
            reasons.append(args.why)
        set_reasons(job, reasons)
        save_waiting(directory, data)
        journal(directory, "block", job, why=args.why)
    print("{} blocked: {}".format(args.id, args.why))
    if len(reasons) > 1:
        print("also blocked: {}".format("; ".join(r for r in reasons if r != args.why)))
    return 0


def cmd_unblock(args):
    """unblock <id>: every reason ends. unblock <id> --why LINE: that reason alone; the job stays blocked by the others."""
    if args.why is not None:
        given_why(args)
    with writing(args) as (directory, data):
        _i, job = find(data, args.id)
        reasons = reasons_of(job)
        if args.why is not None:
            if args.why not in reasons:
                raise Refused("{} is not blocked by: {}; nothing was changed".format(args.id, args.why))
            reasons = [r for r in reasons if r != args.why]
        else:
            reasons = []
        set_reasons(job, reasons)
        save_waiting(directory, data)
        journal(directory, "unblock", job, **({"why": args.why} if args.why is not None else {}))
    print("{} unblocked".format(args.id) if not reasons else "{}: {} ended; still blocked: {}".format(args.id, args.why, "; ".join(reasons)))
    return 0


def cmd_drop(args):
    given_why(args)
    with writing(args) as (directory, data):
        i, job = find(data, args.id)
        del data["jobs"][i]
        save_waiting(directory, data)
        journal(directory, "drop", job, why=args.why)
    print("{} dropped".format(args.id))
    return 0


def cmd_start(args):
    with writing(args) as (directory, data):
        _i, job = find(data, args.id)
        st = State(directory, skip=args.worker)
        r = allocate([job], st.limits, [h["place"] for h in st.holders], st.hold)[0]
        if r["action"] == "hold":
            r["why"] = HOLD_WHY[st.hold]
        if r["action"] != "start":
            raise Refused("{} would not start now: {}; nothing was changed".format(args.id, reason_text(r, job)))
        i, job = find(data, args.id)
        del data["jobs"][i]
        save_waiting(directory, data)
        journal(directory, "start", job, worker=args.worker, place=r["place"], kind=job.get("kind"))
    print("{} started on {}".format(args.id, args.worker))
    print("record place: {}".format(r["place"]))
    return 0


def next_lines(st, notes=True):
    lines = []
    note = order_line(st.order_error)
    lines.append("order: {}".format("the person's" if note is None else note))
    lines += st.notes if notes else []
    if st.hold != "off":
        lines.append("{}: nothing starts".format(HOLD_WHY[st.hold]))
    if not st.jobs:
        lines.append("nothing waiting")
    width = max([len(j["id"]) for j in st.jobs] + [0])
    for k, (j, r) in enumerate(zip(st.jobs, st.reasons), 1):
        fixed = "   (merge queue, fixed)" if j.get("source") == "queue" else ""
        lines.append("{}. {:<{w}}  {:<8} {}{}".format(k, j["id"], j.get("kind"), reason_text(r, j), fixed, w=width))
    return lines


def json_jobs(st):
    return [dict(j, action=r["action"], place=r["place"], full=r["full"], reason=reason_text(r, j))
            for j, r in zip(st.jobs, st.reasons)]


def json_head(st):
    return {"limits": st.limits, "sources": st.sources, "notes": st.notes,
            "order": {"error": st.order_error, "line": order_line(st.order_error)},
            "hold": st.hold, "terminals": st.terminals}


def cmd_next(args):
    st = State(space(args))
    if args.json:
        print(json.dumps(dict(json_head(st), jobs=json_jobs(st)), indent=2))
    else:
        print("\n".join(next_lines(st)))
    return 0


def holder_line(h, suite=False):
    what = "{} · {} {}".format(h["address"], h["task"], h.get("name") or "")
    parts = [what.rstrip(), h.get("role") or "?"]
    if not h["recorded"]:
        parts.append("kind not recorded")
    elif h["place"] == "suite" and not suite:
        parts.append("suite step")
    parts.append("since {}".format(h.get("started") or "?"))
    return "    " + " · ".join(parts)


def cmd_show(args):
    st = State(space(args))
    if args.json:
        print(json.dumps(dict(json_head(st), holders=st.holders, jobs=json_jobs(st)), indent=2))
        return 0
    w, x, cap = st.limits["working"], st.limits["no-test"], st.limits["suite"]
    b, n, s = counts([h["place"] for h in st.holders])
    used = working_used(b, n, w)
    in_working = [h for h in st.holders if h["place"] != "no-test"]
    no_test = [h for h in st.holders if h["place"] == "no-test"]
    seat_w = in_working + no_test[:used - b]
    extra = no_test[used - b:]
    out = ["Places (limits: {})".format(", ".join(st.limit_text(k) for k in KINDS))]
    out += st.notes
    if not st.terminals:
        out.append("terminal list unavailable: holders not known")
    out.append("Working · {} of {}".format(used, w))
    out += [holder_line(h) for h in seat_w] or ["    free"]
    if x or extra:
        out.append("No-test extra · {} of {}".format(len(extra), x))
        out += [holder_line(h) for h in extra] or ["    free"]
    if cap is not None:
        out.append("Suite step · {} of {}  (held within Working)".format(s, cap))
        out += [holder_line(h, suite=True) for h in st.holders if h["place"] == "suite"]
    out.append("")
    out.append("Waiting · {}".format(len(st.jobs)))
    out += next_lines(st, notes=False)  # the notes are under the limits line already
    print("\n".join(out))
    return 0


def cmd_limits(args):
    st_dir = space(args)
    limits, sources, notes = load_space(st_dir)
    if args.json:
        print(json.dumps({"limits": limits, "sources": sources, "notes": notes}, indent=2))
        return 0
    for kind in KINDS:
        value = "none" if limits[kind] is None else limits[kind]
        print("{} {} {}".format(kind, value, "(default)" if sources[kind] == "default" else "from " + sources[kind]))
    for note in notes:
        print(note)
    return 0


def task_rows(st):
    """One row per ranked task (R24): rank (its place in the whole ranking), id, state, source, paused, the after
    tasks not done (an id in neither ledger file counts as not done; an archived one is done unless a live one has it), its first open card, hidden, quote."""
    states = {t.get("id"): t.get("state") for t in pa.all_tasks(st.directory, st.tasks)}
    by_id = {}
    for t in st.tasks:
        by_id.setdefault(t.get("id"), t)
    cards = pa.open_cards(st.directory)
    rows = []
    for k, r in enumerate(st.ranking, 1):
        t = by_id[r["id"]]
        after = t.get("after") if isinstance(t.get("after"), list) else []
        rows.append({"rank": k, "id": r["id"], "state": r["state"], "source": r["source"], "paused": bool(t.get("paused")),
                     "after": [a for a in after if isinstance(a, str) and states.get(a) != "done"],
                     "card": cards.get(r["id"]), "hidden": r["state"] in HIDDEN, "quote": r.get("quote")})
    return rows


def cmd_tasks(args):
    st = State(space(args))
    rows = task_rows(st)
    line = task_order_line(st.task_order_error)
    if args.json:
        updated = st.task_order_doc["updated"] if st.task_order_doc else None
        print(json.dumps({"order": {"error": st.task_order_error, "line": line, "updated": updated},
                          "notes": [n for n in st.notes if n.startswith("ledger taskOrder")], "tasks": rows}, indent=2))
        return 0
    out = [line or "order: the person's"]
    out += [n for n in st.notes if n.startswith("ledger taskOrder")]
    if not rows:
        out.append("no ranked tasks")
    for r in rows:
        extra = (["paused"] if r["paused"] else []) + (["waits for {} (after)".format(", ".join(r["after"]))] if r["after"] else [])
        extra += (["card " + r["card"]] if r["card"] else []) + (["hidden rank"] if r["hidden"] else [])
        extra += (['"{}"'.format(r["quote"])] if r["source"] == "chat" and r["quote"] else [])
        out.append("{}. {} {} {}".format(r["rank"], r["id"], r["state"], r["source"]) + "".join(" · " + x for x in extra))
    print("\n".join(out))
    return 0


COMMANDS = {"show": cmd_show, "next": cmd_next, "limits": cmd_limits, "tasks": cmd_tasks, "add": cmd_add,
            "block": cmd_block, "unblock": cmd_unblock, "drop": cmd_drop, "start": cmd_start}


def parser():
    p = argparse.ArgumentParser(prog="pa-places", description="Worker places, the waiting list and the task order of a space (t-083, t-097).")
    sub = p.add_subparsers(dest="command")
    for name in ("show", "next", "limits", "tasks"):
        s = sub.add_parser(name)
        s.add_argument("--json", action="store_true")
        s.add_argument("--space")
    s = sub.add_parser("add")
    s.add_argument("task")
    s.add_argument("--job", required=True)
    s.add_argument("--kind", required=True, choices=KINDS)
    s.add_argument("--role", required=True)
    s.add_argument("--source", default="pa", choices=SOURCES)
    s.add_argument("--blocked-by")
    s.add_argument("--space")
    for name in ("block", "unblock", "drop", "start"):
        s = sub.add_parser(name)
        s.add_argument("id", help="<task>/<job>")
        if name in ("block", "drop"):
            s.add_argument("--why", required=True)
        if name == "unblock":
            s.add_argument("--why", help="end this reason only; the job stays blocked by any other (t-120)")
        if name == "start":
            s.add_argument("--worker", required=True, help="the address of the worker started for it")
        s.add_argument("--space")
    return p


def main():
    args = parser().parse_args(sys.argv[1:])
    if not args.command:
        parser().print_usage(sys.stderr)
        return 2
    try:
        return COMMANDS[args.command](args)
    except Refused as r:
        print("pa-places: refused: {}".format(r), file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except pa.Problem as e:
        print("pa-places: {}".format(e), file=sys.stderr)
        sys.exit(2)

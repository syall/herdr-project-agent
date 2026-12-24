#!/usr/bin/env python3
"""pa-slack-live: the person's Slack DM and private channels with their own Slack app, live, for the Project Agents
on this machine. pa-slack-say: a Project Agent's message to the person there. Python standard library only (3.7+).

  pa-slack-live setup                    the person, in their own SSH login: tokens (no echo), member id; checks them
  pa-slack-live setup --queue            the queue transport: this machine's name and the member id; checks the program
  pa-slack-live start | stop            the person: the listener in a kept Herdr terminal named pa-slack-live
  pa-slack-live status                   running or stopped, connected since, last event, last error (anyone)
  pa-slack-live run                      the listener itself (what start runs)
  pa-slack-live alias <alias> --space ID a Project Agent names its own space for the DM
  pa-slack-say --space ID [--copy]       text from stdin, posted by the listener to the space's channel, else the
                                         DM ([<name>] text, or the text alone with --copy)
  pa-slack-say --space ID --card CARD-ID that card of the space posted again with its buttons, where its texts go
  pa-slack-say --space ID --thread TS    the text (stdin) as a reply in that thread of the space's conversation

The listener holds one outbound Socket Mode WebSocket to Slack (no listening socket), acknowledges each envelope as
soon as it is read, and acts only on what the saved member does in the saved workspace: plain messages in the saved
DM (`<agent>: <text>` and commands) or in a private channel the person linked to a space (relayed to that space's
agent), and clicks on the card messages it posted. It posts every open card once, with a button per option and
Other, and keeps the message in step with the card file. A click answers the card as the panel does
(pa.answer_card; push cards through pa-push-main, which accepts it as its parent). Tokens live in
slack-live/tokens.json (mode 600, folder 700), read only by setup and run; they are never printed, logged, put in
argv or in the environment. Every time shown is UTC.

With "transport": "queue" (setup --queue), a relay elsewhere holds the Socket Mode connection and the envelopes come
through this machine's queue, by way of the queue program the profile names; a message counts only when the program
says the relay sent it. The bot token comes from the program into memory at each start. With two machines each
listener writes a roster of its agents to the program's roster store and reads the others', so one machine answers.

The queue program: the default profile's "slackQueue": {"argv": [<program on PATH, /absolute or ~/path>, <arg>...]},
read at setup --queue and at each run start. It is run as argv + [<op>], nothing else in argv; stdin is one JSON
request holding "machine" (this machine's name), then closed; stdout is one JSON object; stderr is read and dropped.
It runs in a new session, killed with its group at the operation's limit (QUEUE_LIMITS). A failure is one code: the
object's "error" when it fits CODE, else missing, timeout, tooLong, badOutput or failed. Operations:
  check        -> {"machine": <the machine its queue is for>, "sender": <the relay's sender id>}
  secret       -> {"token": <bot token>, "created": <UTC epoch seconds> | null}
  receive      {"wait": 20} -> {"messages": [{"id", "sender": <id> | null, "sent": <UTC epoch ms> | null, "body"}, ...]}
  delete       {"ids": [<id from receive>, ...]} (1 to 10) -> {}
  roster-put   {"roster": <JSON text, at most 4096 bytes>[, "full": <JSON text, at most 16000 bytes>]}
               -> {} or {"fullError": <code>} (the roster was stored, the full text was not)
  roster-list  -> {"rosters": [{"name": <machine>, "value": <text>, "modified": <UTC epoch seconds>[, "full": <text>]},
               ...]} (0 to 16)
A roster's full text is sent only when it differs from the roster (its head, cut to 4096 bytes); a program that knows
nothing of "full" ignores it and lists the heads alone, which readers then use.
Delivery is at least once: a message not deleted comes back after the queue's own hold, and is dropped by its ids.
"""
import argparse
import fcntl
import getpass
import hashlib
import json
import os
import queue
import random
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse

sys.dont_write_bytecode = True  # keep tools/ free of caches
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import pa  # noqa: E402
import pa_phone  # noqa: E402
import pa_push  # noqa: E402
import pa_slack_ws  # noqa: E402
from pa_slack_ws import (API, IDLE, MAX_MESSAGE, SLACK_ERROR, WS_GUID, NoRedirect, WebSocket, WSError,  # noqa: E402,F401
                         _open, box_view, call_api, connect_ws, encode_frame, error_code, escape, handshake, host_header,
                         https_opener, tls_context)

Events = queue.Queue  # Listener's own parameter named queue hides the module there
NAME = "pa-slack-live"  # the command, and the listener's terminal name
MEMBER = re.compile(r"[UW][A-Z0-9]{8,11}", re.ASCII)
TOKEN_BODY = re.compile(r"[A-Za-z0-9-]{10,300}", re.ASCII)
PREFIX = {"app": "xapp-", "bot": "xoxb-"}
TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", re.ASCII)
ALIAS = re.compile(r"[a-z][a-z0-9-]{1,31}", re.ASCII)
DM_ID = re.compile(r"D[A-Z0-9]{2,20}", re.ASCII)
TEAM_ID = re.compile(r"T[A-Z0-9]{2,20}", re.ASCII)
APP_ID = re.compile(r"A[A-Z0-9]{2,20}", re.ASCII)
CHANNEL_ID = re.compile(r"[CG][A-Z0-9]{8,11}", re.ASCII)
CHANNEL_MENTION = re.compile(r"(?<!\S)<#([^<>|\s]+)(?:\|[^<>|]*)?>(?!\S)")  # a typed #channel, as Slack sends it
WORDS = ("help", "agents", "cards", "card", "answer", "other", "alias", "link", "unlink", "show", "new")
CARD_WORDS = ("card", "answer", "other", "show")
NUMBER_MAX = 2 ** 53
SHA12 = re.compile(r"[0-9a-f]{12}", re.ASCII)
OPTION_ACTION = re.compile(r"opt-(0|[1-9][0-9]?)", re.ASCII)
OPTION_VALUE = re.compile(r"([0-9a-f]{12}):(0|[1-9][0-9]?)", re.ASCII)
# Slack errors that may pass on the next try; any other refusal of a post or an update is for good
TRANSIENT = ("network", "bad_response", "internal_error", "fatal_error", "service_unavailable", "request_timeout")
TEXT_MAX = 4000  # characters of a message from the person
SAY_MAX = 3900  # characters of a pa-slack-say text
CHUNK = 3900  # characters of one posted message
SECTION_MAX = 3000  # characters of a Block Kit section's text
RELAY_AGE, CARD_AGE = 600, 120  # seconds: older messages are not relayed, older card commands and clicks not acted on
SEEN_KEPT = 1000
SCAN_EVERY = 5  # seconds between reads of every space's decisions/ (monotonic)
BOX_LIFE = 600  # seconds an Other box's token is good (monotonic), and a New thread form's fill time (UTC epoch)
BOX_TIMEOUT = 2.5  # seconds for views.open: Slack's trigger_id lives about 3 s
FILL_TIME = re.compile(r"[0-9]{1,12}", re.ASCII)  # the New thread form's fill time (UTC epoch seconds)
CLOCK_SKEW = 60  # seconds a fill time written by another machine may be ahead of this one's clock
MAX_BUTTONS = 24  # option buttons on one card message: an actions block holds 25 elements, one is Other
OUTBOX_CAP = 30  # files waiting per space
CODE_EVERY = 30  # seconds between reads of the code set (monotonic)
CODE_SETTLE = 60  # seconds a changed code id must stay the same before a reload (monotonic)
CARDS_SHOWN = 25  # card messages one cards command posts, per machine
TASKS_KEPT = 20  # task threads kept per space: {task: the thread's first message}
THREADS_KEPT, QUOTE_MAX = 500, 300  # messages a thread reply can answer, and the characters of each kept
POST_GAP = 1.1  # seconds between Slack writes
ROTATE_DAYS, ROTATE_LIMIT = 80, 90
EDIT_REPLY = 600  # seconds between replies to edits, per conversation
HANDED_KEPT = 500  # the person's messages handed to an agent, kept so an edit of one reaches the same agent
EDIT_AGE = 86400  # seconds: an edit of an older message is not handed
EDITS_PER_MINUTE = 10  # edits handed per space in any 60 s (monotonic)
HEX16 = re.compile(r"[0-9a-f]{16}", re.ASCII)
HANDED_FIELDS = ("channel", "space", "thread", "text", "sha")
OUTBOX_NAME = re.compile(r"\d+-(.+)-[0-9a-f]{8}\.json")  # <ns epoch>-<space>-<random>.json
# The queue transport: envelopes from the relay through this machine's queue, by way of the queue program
MACHINE = re.compile(r"[a-z][a-z0-9-]{0,15}", re.ASCII)
SENDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9+=,.@:_/-]{0,255}", re.ASCII)  # the relay's sender id, from check
CODE = re.compile(r"[A-Za-z][A-Za-z0-9.]{0,63}", re.ASCII)  # a failure's code from the program
QUEUE_ID = re.compile(r"[\x21-\x7e]{1,2048}")  # a message's id from receive
QUEUE_LIMITS = {"check": (40, 1 << 20), "secret": (40, 1 << 20), "receive": (40, 16 << 20), "delete": (20, 1 << 20),
                "roster-put": (90, 1 << 20), "roster-list": (45, 1 << 20)}  # op: (seconds, stdout bytes)
BOX_TOKEN = re.compile(r"[0-9a-f]{32}", re.ASCII)
ROSTER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", re.ASCII)  # an agent name or alias in a roster
ROSTER_CHANNEL = re.compile(r"[CG][A-Z0-9]{8,12}", re.ASCII)
ROSTER_HEAD_MAX, ROSTER_MAX = 4096, 16000  # bytes of a roster's head (what an older listener reads) and full text
ROSTER_WRITE_EVERY, ROSTER_READ_EVERY = 300, 30  # seconds (monotonic)
ROSTER_STATE_EVERY = 60  # seconds (monotonic) between puts of a roster whose only change is its agents' idle/working
PERMALINK_RETRY = 300  # seconds (monotonic) before a failed chat.getPermalink is asked again
FRESH, ROSTER_KEPT = 660, 14 * 86400  # seconds since a roster's modified time: fresh; used at all
ROSTERS_MAX = 16  # entries of one roster-list
NOTICE_EVERY = 600  # seconds between not-seen notices per machine (monotonic)
BODY_MAX = 256 * 1024  # bytes of one queue message's body
QUEUE_TELL_AFTER, QUEUE_TELL_EVERY = 300, 6 * 3600  # seconds the queue fails before the DM, and between DMs (monotonic)
FOREIGN_KEPT = 100  # Other-box tokens of the other machine's cards
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}", re.ASCII)  # pa-slack-say --task
# An agent's DM look: an emoji by sha(space), unless the person's look file names another
EMOJI = (":robot_face:", ":rocket:", ":owl:", ":fox_face:", ":octopus:", ":hammer_and_wrench:", ":seedling:",
         ":satellite:", ":compass:", ":gear:", ":zap:", ":telescope:")
LOOK_EMOJI = re.compile(r":[a-z0-9_+'-]{1,60}:", re.ASCII)
LOOK_EVERY = 30  # seconds between reads of the look file (monotonic)
CUSTOMIZE = "chat:write.customize"  # the scope that lets a post carry the agent's own name and emoji
REACT = "reactions:write"  # the scope that lets "Sent to <agent>." be a reaction on the person's message
SENT_EMOJI = "outbox_tray"
WAIT_EMOJI = "hourglass_flowing_sand"  # on a Message kept until its agent runs and is not blocked
OFFLINE_EMOJI = "zzz"  # on the person's message for an agent whose machine is offline: it waits in that machine's queue
POSTS_KEPT, QUOTE_SHORT = 500, 150  # agent messages a reaction can be on, and the characters of each kept
REACTIONS_PER_MINUTE = 10  # reactions handed per space in any 60 s (monotonic)
REACTION = re.compile(r"[a-z0-9_+'-]{1,64}(::skin-tone-[2-6])?", re.ASCII)  # a reaction's name, as Slack sends it
# Standard Slack short names and their characters, so the agent sees the emoji; a name not here goes as :<name>:.
EMOJI_CHARS = {
    "+1": "\U0001f44d", "thumbsup": "\U0001f44d", "-1": "\U0001f44e", "thumbsdown": "\U0001f44e",
    "white_check_mark": "\u2705", "heavy_check_mark": "\u2714\ufe0f", "x": "\u274c", "eyes": "\U0001f440",
    "pray": "\U0001f64f", "tada": "\U0001f389", "rocket": "\U0001f680", "fire": "\U0001f525", "heart": "\u2764\ufe0f",
    "100": "\U0001f4af", "ok_hand": "\U0001f44c", "raised_hands": "\U0001f64c", "clap": "\U0001f44f",
    "thinking_face": "\U0001f914", "question": "\u2753", "exclamation": "\u2757", "warning": "\u26a0\ufe0f",
    "no_entry": "\u26d4", "stop_sign": "\U0001f6d1", "hourglass_flowing_sand": "\u23f3", "zzz": "\U0001f4a4",
    "smile": "\U0001f604", "joy": "\U0001f602", "sob": "\U0001f62d", "confused": "\U0001f615", "facepalm": "\U0001f926",
    "shrug": "\U0001f937", "star": "\u2b50", "bulb": "\U0001f4a1", "memo": "\U0001f4dd", "wave": "\U0001f44b",
    "muscle": "\U0001f4aa", "sparkles": "\u2728", "bug": "\U0001f41b", "hammer_and_wrench": "\U0001f6e0\ufe0f",
    "point_up": "\u261d\ufe0f", "repeat": "\U0001f501", "arrow_right": "\u27a1\ufe0f",
}
# Files the person sends (files:read): taken from files.info by id, downloaded only from Slack's file host
FILE_ID = re.compile(r"F[A-Z0-9]{8,24}", re.ASCII)
FILES_MAX, FILE_MAX, FILE_TIMEOUT = 10, 20 << 20, 60  # files per message, bytes per file, seconds per file
FILES_TIMEOUT = 120  # seconds of downloads per message: the listener does nothing else meanwhile
MIMETYPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]{0,63}/[A-Za-z0-9][A-Za-z0-9.+-]{0,63}", re.ASCII)
NO_FILES_SCOPE = "the app does not have files:read yet (README)"
# Slack message links in the person's message: read with conversations.replies, handed as quoted data
LINKS_MAX, LINKED_MAX, LINK_TIMEOUT = 3, 1500, 5  # links read per message, characters per quoted text, seconds per read
MESSAGE_LINK = re.compile(r"(?<![A-Za-z0-9/.@])(?i:https://[a-z0-9-]{1,63}(?:\.enterprise)?\.slack\.com)"
                          r"/archives/([CDG][A-Z0-9]{8,12})/p(\d{10})(\d{6})(?![A-Za-z0-9/_-])(?:\?([^\s<>()|]*))?", re.ASCII)
LINK_TS = re.compile(r"\d{10}\.\d{6}", re.ASCII)
NOT_A_LINK = "not a message link I can read"
LINK_WHY = {"missing_scope": "the app has no scope to read that conversation",
            "channel_not_found": "the app is not in that conversation, or it is in another workspace",
            "not_in_channel": "the app is not in that conversation, or it is in another workspace"}
# The Home tab: button values name the machine that acts ("-": the socket transport) and the agent's registry name
HOME_AGENT = re.compile(r"((?:[a-z][a-z0-9-]{0,15}|-)):([A-Za-z0-9][A-Za-z0-9_.-]{0,63})", re.ASCII)
HOME_CARD = re.compile(HOME_AGENT.pattern + r":([A-Za-z0-9][A-Za-z0-9_-]{0,79}):([0-9a-f]{12})", re.ASCII)
HOME_PUSH = re.compile(HOME_CARD.pattern + r":([0-9a-f]{12})", re.ASCII)  # and the push check's seen[:12] shown
HOME_OPTION = re.compile(r"home-opt-(0|[1-9][0-9]?)", re.ASCII)
HOME_BUTTONS = 22  # option buttons of a Home card: an actions block holds 25 elements; Other… and Open thread
OLD_HOME_BUTTONS = 23  # an older listener's HOME_BUTTONS: its roster's cards may carry that many options
HOME_BLOCKS = 100  # blocks of one Home view
PICK_MAX = 100  # options of the new command's Start a thread with… menu (Slack's static_select limit)
HOME_BYTES = 240000  # JSON of one Home view, under views.publish's 250 KB with room for the "more" line
HOME_RETRY = 60  # seconds after a failed views.publish before the next (monotonic)
STATUS_WORDS = ("running", "blocked", "done", "stopped", "unknown", "unreadable")
LIVE_WORDS = ("running", "blocked", "done")  # a Project Agent whose terminal is live
LIVE_STATES = ("idle", "working")  # what Home shows for a running agent, where the roster says
WORKER_KEYS, WORKERS_MAX = ("working", "blocked"), 999  # a space's workers' counts on Home and in a roster
NO_AGENT = "no-agent"  # Home's status of a space the Herdr app has with no registry entry (never in a roster)
SPACE_ID = re.compile(r"sp[0-9a-f]{8,64}", re.ASCII)
# a Home row's Show/Hide value: the state it sets
FOLD = re.compile(r"(?P<space>{}):(?P<to>show|hide)".format(SPACE_ID.pattern), re.ASCII)
FOLDED_KEPT = 200  # space ids whose cards Home hides (the oldest dropped)
CHANNEL_NAME_MAX = 74  # Slack's 80, with room for the "-" and 4 hex digits of a retry
WAITING_KEPT = 50  # messages kept for agents that are not running or are blocked
NAME_MAX = 80  # characters of an agent or space name on Home and in a roster
CARD_Q = 150  # characters of a card's question line in a roster (older readers refuse a longer one)
WHOLE_KEYS = ("question", "context", "options", "recommendation", "copy", "why")  # a card's whole text in a roster
# A card's whole text goes in parts, a window of them per roster, the window moved on each PART_EVERY: twice the read
# period, so every reader sees each window.
PART_BYTES, PARTS_MAX = 4000, 250  # JSON bytes of a part's text; parts of one card
PART_ROOM = PART_BYTES + 200  # roster bytes one part takes with its keys (a card id is at most 80 characters)
PART_EVERY = 2 * ROSTER_READ_EVERY  # seconds (monotonic)
PARTS_KEPT = 8 << 20  # characters of other machines' parts and joined whole texts a reader holds
FACTS_MAX, FACT_MAX = 8, SAY_MAX  # push check lines a card keeps for Home, and the characters of each
ROSTER_SOON = 6  # seconds (monotonic) after a click another machine owns before the rosters are read again
COPY_HEAD = "Copy and send this yourself (the app did not run it):"
QUEUE_DOWN = ("Slack messages for {host} are waiting: this machine cannot read its queue ({code}). Sign in again on "
              "{host} as your queue's README says. Messages wait in the queue; ones older than 10 minutes when they "
              "arrive are not delivered, and you are asked to resend them.")


class Refused(Exception):
    """A refusal whose message names no secret."""


class Fatal(Exception):
    """The listener stops: Slack disabled the link or refused the tokens."""


# ---- files: slack-live/ (folder 700, files 600, owned by this user) ---------------------------------------------

def folder():
    return os.path.join(pa.ROOT, "slack-live")


def path(name):
    return os.path.join(folder(), name)


def private_refusal(p, want_dir):
    """Why p is not this user's own private file or folder (no link, owner this uid, nothing for group or others)."""
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return "{} is missing".format(os.path.basename(p))
    if os.path.islink(p):
        return "{} is a symbolic link".format(os.path.basename(p))
    if want_dir != stat.S_ISDIR(st.st_mode) or not (want_dir or stat.S_ISREG(st.st_mode)):
        return "{} is not a {}".format(os.path.basename(p), "folder" if want_dir else "file")
    if st.st_uid != os.getuid():
        return "{} is owned by another user".format(os.path.basename(p))
    if st.st_mode & 0o077:
        return "{} can be read by group or others (mode {:o})".format(os.path.basename(p), st.st_mode & 0o777)
    return None


def ensure_folder():
    d = folder()
    if not os.path.lexists(d):
        old = os.umask(0o077)
        try:
            os.makedirs(d, 0o700)
        finally:
            os.umask(old)
    why = private_refusal(d, True)
    if why:
        raise Refused("the slack-live folder: " + why)
    return d


def write_private(p, value):
    """value as JSON at p, atomically: a new file (O_EXCL, mode 600) renamed over the old one."""
    ensure_folder()
    old = os.umask(0o077)
    tmp = os.path.join(os.path.dirname(p), ".{}.{}.tmp".format(os.path.basename(p), secrets.token_hex(6)))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, indent=2)
            f.write("\n")
        os.replace(tmp, p)
    finally:
        os.umask(old)
        if os.path.lexists(tmp):
            os.unlink(tmp)


def read_private(p):
    """The JSON object at p, after the folder and the file pass private_refusal; Refused otherwise."""
    why = private_refusal(folder(), True) or private_refusal(p, False)
    if why:
        raise Refused(why)
    try:
        with open(p, encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError):
        raise Refused("{} is not JSON".format(os.path.basename(p)))
    if not isinstance(value, dict):
        raise Refused("{} is not a JSON object".format(os.path.basename(p)))
    return value


def token_refusal(kind, value):
    """Why value is not a token of this kind (app: xapp-, bot: xoxb-), or None. The value is never quoted back."""
    want = PREFIX[kind]
    if not isinstance(value, str) or not value.startswith(want):
        return "the {} token must start with {}".format("app-level" if kind == "app" else "bot", want)
    if not TOKEN_BODY.fullmatch(value[len(want):]):
        return "the {} token must be {} and then 10 to 300 letters, digits or -".format(
            "app-level" if kind == "app" else "bot", want)
    return None


def member_refusal(value):
    if not isinstance(value, str) or not MEMBER.fullmatch(value):
        return "a member id is U or W and then 8 to 11 capital letters or digits (Copy member ID in your profile)"
    return None


def write_tokens(app, bot, rotated=None):
    for kind, value in (("app", app), ("bot", bot)):
        why = token_refusal(kind, value)
        if why:
            raise Refused(why)
    write_private(path("tokens.json"), {"app": app, "bot": bot, "rotated": rotated or pa.now()})


def read_tokens():
    t = read_private(path("tokens.json"))
    for kind in ("app", "bot"):
        if not isinstance(t.get(kind), str):
            raise Refused("tokens.json has no {} token".format(kind))
        why = token_refusal(kind, t[kind])
        if why:
            raise Refused("tokens.json: " + why)
    return t


def read_config():
    c = read_private(path("config.json"))
    for k in ("user", "team", "host", "app"):
        if not isinstance(c.get(k), str) or not c[k]:
            raise Refused("config.json has no {}".format(k))
    if not isinstance(c.get("aliases"), dict):
        c["aliases"] = {}
    if not isinstance(c.get("channels"), dict):
        c["channels"] = {}
    return c


def linked_channels(config, dm=None):
    """({space: channel} in use, [channels under two spaces]): entries whose key is a space on this machine and
    whose value is a channel id other than the DM; a channel under two spaces is used for neither."""
    good = {s: ch for s, ch in (config.get("channels") or {}).items()
            if pa_phone.space_folder(s) and isinstance(ch, str) and CHANNEL_ID.fullmatch(ch)
            and ch != dm}
    values = list(good.values())
    twice = sorted({ch for ch in values if values.count(ch) > 1})
    return {s: ch for s, ch in good.items() if ch not in twice}, twice


def look_path():
    """The person's look file: per agent an emoji, per machine a label (outside slack-live/)."""
    return os.path.join(pa.ROOT, "slack-look.json")


def look_labels(machines):
    """The {machine: label} entries whose label is 1 to 60 characters with no control character."""
    return {m: label for m, label in (machines if isinstance(machines, dict) else {}).items()
            if isinstance(label, str) and 0 < len(label.strip()) <= 60 and not any(pa_phone.is_control(c) for c in label)}


def profile_labels():
    """The default profile's slackLook.machines labels; {} when it gives none or cannot be loaded."""
    try:
        p = pa.load_profile()
    except (pa.Problem, OSError, ValueError, RecursionError, AttributeError, TypeError):
        return {}
    spec = p.get("slackLook") if isinstance(p, dict) else None
    return look_labels(spec.get("machines") if isinstance(spec, dict) else None)


def read_look():
    """{"agents": {name: {"emoji"}}, "machines": {machine: label}, "order": [machine]} from the look file (order: the
    Home tab's machine sections, first to last, by machine name), each value kept only when it
    fits (an emoji shortcode, a label of 1 to 60 characters with no control character); {} parts when there is no file
    or it is not JSON. Other keys (an older file's "color") are ignored. The default profile's labels fill the machines
    the file does not label."""
    p = look_path()
    raw = pa.read_json_safe(p) if not os.path.islink(p) and os.path.isfile(p) else None
    raw = raw if isinstance(raw, dict) else {}
    agents = {}
    for name, v in (raw.get("agents") if isinstance(raw.get("agents"), dict) else {}).items():
        if isinstance(v, dict) and isinstance(v.get("emoji"), str) and LOOK_EMOJI.fullmatch(v["emoji"]):
            agents[name] = {"emoji": v["emoji"]}
    order = [m for m in raw.get("order") if isinstance(m, str) and MACHINE.fullmatch(m)][:ROSTERS_MAX + 1] \
        if isinstance(raw.get("order"), list) else []
    return {"agents": agents, "machines": dict(profile_labels(), **look_labels(raw.get("machines"))),
            "order": list(dict.fromkeys(order))}


def is_number(v):
    """A JSON number a float holds exactly: not a bool, NaN or Infinity, and within 2**53 (a JSON integer can be any
    size; converting a larger one raises)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and -NUMBER_MAX <= v <= NUMBER_MAX


def line_of(v):
    """An agent's status line {text, at: UTC epoch it was written, task} as kept and sent in a roster, else None."""
    if not isinstance(v, dict) or not isinstance(v.get("text"), str) or text_refusal(v["text"], SAY_MAX) \
            or "\n" in v["text"] or not is_number(v.get("at")) \
            or not (v.get("task") is None or isinstance(v["task"], str) and TASK.fullmatch(v["task"])):
        return None
    return {"text": v["text"], "at": v["at"], "task": v.get("task")}


def facts_ok(v):
    return isinstance(v, list) and 0 < len(v) <= FACTS_MAX and all(
        isinstance(x, str) and 0 < len(x) <= FACT_MAX and "\n" not in x for x in v)


def waiting_item(w):
    """A kept message for an agent that could not take it yet: {space, name, words, sent, channel, root, thread}."""
    return isinstance(w, dict) and set(w) == {"space", "name", "words", "sent", "channel", "root", "thread"} \
        and isinstance(w["space"], str) and SPACE_ID.fullmatch(w["space"]) is not None \
        and isinstance(w["name"], str) and not text_refusal(w["name"], NAME_MAX) \
        and isinstance(w["words"], str) and not text_refusal(w["words"], pa_slack_ws.MESSAGE_MAX) \
        and is_number(w["sent"]) and isinstance(w["channel"], str) \
        and (DM_ID.fullmatch(w["channel"]) or CHANNEL_ID.fullmatch(w["channel"])) is not None \
        and parse_ts(w["root"]) is not None and (w["thread"] is None or parse_ts(w["thread"]) is not None)


CLOSED_KEPT, CLOSED_DAYS = 32, 7  # spaces of other machines closed in the Herdr app, named in a roster


def read_closed(now):
    """[{id, at}]: the spaces gui-closed.json (the project-agent mod's, on the machine that runs the Herdr app) names
    as closed in the app in the last CLOSED_DAYS days (now: UTC epoch seconds), each with its newest close's time (that
    file's, UTC epoch milliseconds), at most CLOSED_KEPT; [] without the file."""
    p = os.path.join(pa.ROOT, "gui-closed.json")
    raw = pa.read_json_safe(p) if not os.path.islink(p) and os.path.isfile(p) else None
    listed = raw.get("closed") if isinstance(raw, dict) and raw.get("v") == 1 else None
    out = {}
    for e in listed if isinstance(listed, list) else []:
        if isinstance(e, dict) and isinstance(e.get("id"), str) and SPACE_ID.fullmatch(e["id"]) \
                and is_number(e.get("at")) and 0 <= now * 1000 - e["at"] < CLOSED_DAYS * 86400000:
            out.pop(e["id"], None)
            out[e["id"]] = e["at"]
    return [{"id": k, "at": v} for k, v in out.items()][-CLOSED_KEPT:]


GUI_KEYS, GUI_SPACES, GUI_KEY_MAX = 16, 64, 64  # the Herdr app's machines and spaces in gui-spaces.json, at most
GUI_PAST, GUI_AHEAD = 7 * 86400, 86400  # seconds an app's list is used for after, and before, its read time


def gui_lists(machines):
    """{key: [{id[, name]}]} from {key: [entries]} (gui-spaces.json's or a roster's gui): {} over GUI_KEYS keys or
    GUI_SPACES entries in all; a key that is not 0 to GUI_KEY_MAX characters with no control character, or whose
    value is not a list, dropped; an entry with no space id skipped, a name that is not name_ok dropped, a repeated id
    kept first."""
    if not isinstance(machines, dict) or len(machines) > GUI_KEYS:
        return {}
    lists = {k: v for k, v in machines.items() if isinstance(k, str) and len(k) <= GUI_KEY_MAX
             and not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in k) and isinstance(v, list)}
    if sum(len(v) for v in lists.values()) > GUI_SPACES:
        return {}
    out = {}
    for key, entries in lists.items():
        out[key], seen = [], set()
        for e in entries:
            sid = e.get("id") if isinstance(e, dict) else None
            if isinstance(sid, str) and SPACE_ID.fullmatch(sid) and sid not in seen:
                seen.add(sid)
                out[key].append(dict({"id": sid}, **({"name": e["name"]} if name_ok(e.get("name")) else {})))
    return out


def read_gui(now):
    """gui_lists of gui-spaces.json (the project-agent mod's, on the machine that runs the Herdr app; a regular file,
    not a link): {} unless v is 1 and machines an object; a machine whose list was read (at, UTC epoch milliseconds,
    the app's clock) more than GUI_PAST before now (UTC epoch seconds) or GUI_AHEAD after it is dropped."""
    p = os.path.join(pa.ROOT, "gui-spaces.json")
    raw = pa.read_json_safe(p) if not os.path.islink(p) and os.path.isfile(p) else None
    machines = raw.get("machines") if isinstance(raw, dict) and type(raw.get("v")) is int and raw["v"] == 1 else None
    if not isinstance(machines, dict) or len(machines) > GUI_KEYS:
        return {}
    return gui_lists({k: e["spaces"] for k, e in machines.items() if isinstance(e, dict) and is_number(e.get("at"))
                      and (now - GUI_PAST) * 1000 <= e["at"] <= (now + GUI_AHEAD) * 1000 and "spaces" in e})


def folded_with(folded, space, hide):
    """folded with space hidden (added last, at most FOLDED_KEPT kept) or shown (removed)."""
    rest = [s for s in folded if s != space]
    return (rest + [space])[-FOLDED_KEPT:] if hide else rest


def read_state():
    try:
        s = read_private(path("state.json"))
    except Refused:
        s = {}
    seen = [e for e in s.get("seen") or [] if isinstance(e, str)][-SEEN_KEPT:]
    dm = s.get("dm") if isinstance(s.get("dm"), str) and DM_ID.fullmatch(s["dm"]) else None
    raw = s.get("highWater")
    if is_number(raw):  # a single number is the DM's high water
        raw = {dm: raw} if dm else {}
    high = {k: float(v) for k, v in raw.items() if isinstance(k, str) and is_number(v)} if isinstance(raw, dict) else {}
    cards = {}
    for key, e in s["cards"].items() if isinstance(s.get("cards"), dict) else ():
        if isinstance(e, dict) and isinstance(e.get("channel"), str) and isinstance(e.get("ts"), str) \
                and isinstance(e.get("sha"), str) and (e.get("seen") is None or isinstance(e.get("seen"), str)):
            cards[key] = {"channel": e["channel"], "ts": e["ts"], "sha": e["sha"], "seen": e.get("seen"),
                          "gone": e.get("gone") is True}
            if e.get("notice") is True:
                cards[key]["notice"] = True
            if facts_ok(e.get("facts")):
                cards[key]["facts"] = e["facts"]
    threads = {}
    for ts, r in s["threads"].items() if isinstance(s.get("threads"), dict) else ():
        if parse_ts(ts) is not None and isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("channel", "space", "text")):
            threads[ts] = {k: r[k] for k in ("channel", "space", "text")}
            if r.get("lent") is True:
                threads[ts]["lent"] = True
    lines = {k: line_of(v) for k, v in s["lines"].items() if isinstance(k, str) and pa.CARD_ID.match(k) and line_of(v)} \
        if isinstance(s.get("lines"), dict) else {}
    waiting = [w for w in s.get("waiting") if waiting_item(w)][-WAITING_KEPT:] if isinstance(s.get("waiting"), list) else []
    tasks = {}
    for k, t in s["tasks"].items() if isinstance(s.get("tasks"), dict) else ():
        if isinstance(k, str) and pa.CARD_ID.match(k) and isinstance(t, dict):
            kept = {task: ts for task, ts in t.items() if isinstance(task, str) and TASK.fullmatch(task)
                    and parse_ts(ts) is not None}
            if kept:
                tasks[k] = dict(list(kept.items())[-TASKS_KEPT:])
    posts = {}
    for ts, r in s["posts"].items() if isinstance(s.get("posts"), dict) else ():
        if parse_ts(ts) is not None and isinstance(r, dict) \
                and all(isinstance(r.get(k), str) for k in ("channel", "space", "thread", "text")) and parse_ts(r["thread"]):
            posts[ts] = {k: r[k] for k in ("channel", "space", "thread", "text")}
    handed = {}
    for ts, r in s["handed"].items() if isinstance(s.get("handed"), dict) else ():
        if parse_ts(ts) is not None and isinstance(r, dict) and all(isinstance(r.get(k), str) for k in HANDED_FIELDS) \
                and parse_ts(r["thread"]) is not None and HEX16.fullmatch(r["sha"]):
            handed[ts] = {k: r[k] for k in HANDED_FIELDS}
    made = {k: v for k, v in s["made"].items() if isinstance(k, str) and SPACE_ID.fullmatch(k) and isinstance(v, str)
            and CHANNEL_ID.fullmatch(v) and v != dm} if isinstance(s.get("made"), dict) else {}
    menus = [t for t in s["menus"] if parse_ts(t) is not None][-THREADS_KEPT:] if isinstance(s.get("menus"), list) else []
    folded = list(dict.fromkeys(x for x in s["folded"] if isinstance(x, str) and SPACE_ID.fullmatch(x)))[-FOLDED_KEPT:] \
        if isinstance(s.get("folded"), list) else []
    state = {"dm": dm, "highWater": high, "seen": seen, "cards": cards,
             "threads": dict(list(threads.items())[-THREADS_KEPT:]), "home": s.get("home") is True, "lines": lines,
             "waiting": waiting, "tasks": tasks, "made": made, "menus": menus,
             "posts": dict(list(posts.items())[-POSTS_KEPT:]), "handed": dict(list(handed.items())[-HANDED_KEPT:]),
             "folded": folded}
    if is_app_id(s.get("app")):
        state["app"] = s["app"]
    return state


def log(kind, detail=""):
    """One line in slack-live/listener.log: a kind and ids or counts, never message text or tokens."""
    try:
        p = path("listener.log")
        if os.path.isfile(p) and os.path.getsize(p) > MAX_MESSAGE:
            os.replace(p, p + ".1")
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write("{} {} {}\n".format(pa.now(), kind, detail).rstrip() + "\n")
    except OSError:
        pass


# ---- the queue program (the queue transport): see the docstring --------------------------------------------------

class QueueFailed(Exception):
    """A call of the queue program failed; its only text is the code, never what the program printed."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def queue_program(load=None):
    """The argv of the queue program the default profile names, or None when it names none that can run. A path
    holding / must be absolute or start with ~/ (a relative one would resolve against the caller's folder)."""
    try:
        p = (load or pa.load_profile)()
    except (pa.Problem, OSError, ValueError):
        return None
    spec = p.get("slackQueue") if isinstance(p, dict) else None
    argv = spec.get("argv") if isinstance(spec, dict) else None
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        return None
    if "/" in argv[0]:
        exe = os.path.expanduser(argv[0]) if argv[0].startswith(("/", "~/")) else None
    else:
        exe = shutil.which(argv[0])
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return None
    return [exe] + argv[1:]


def program_runner(argv):
    """(op, request) -> the program's response, for argv (None: every call fails with missing)."""
    return lambda op, request: run_queue(argv, op, request)


def no_constant(name):
    raise ValueError(name)


def parse_json(text):
    """The JSON value in text, or None: NaN and Infinity refused, nesting too deep caught."""
    try:
        return json.loads(text, parse_constant=no_constant)
    except (ValueError, RecursionError):
        return None


def run_queue(argv, op, request):
    """The response object of one run of the queue program, else QueueFailed with its code. stdout is kept up to
    the op's cap; stderr is read and dropped (the program logs for itself); at the limit the whole process group is
    killed, a child that keeps stdout open included."""
    limit, cap = QUEUE_LIMITS[op]
    if not argv:
        raise QueueFailed("missing")
    data = json.dumps(request).encode("utf-8")
    try:
        p = subprocess.Popen(list(argv) + [op], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True)
    except (OSError, ValueError):
        raise QueueFailed("missing")
    out, over = bytearray(), []

    def kill():
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass

    def read_out():
        for chunk in iter(lambda: p.stdout.read1(65536), b""):
            out.extend(chunk)
            if len(out) > cap:
                over.append(True)
                kill()
                return

    def drain():
        while p.stderr.read1(65536):
            pass

    def feed():
        try:
            p.stdin.write(data)
            p.stdin.close()
        except OSError:
            pass
    threads = [threading.Thread(target=f, daemon=True) for f in (read_out, drain, feed)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + limit
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    late = any(t.is_alive() for t in threads)
    rc = None
    if not late and not over:
        try:
            rc = p.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            late = True
    if late or over:
        kill()
        p.wait()
        for t in threads:
            t.join(5)
    for f in (p.stdin, p.stdout, p.stderr):
        try:
            f.close()
        except OSError:
            pass
    if over:
        raise QueueFailed("tooLong")
    if late:
        raise QueueFailed("timeout")
    try:
        got = parse_json(bytes(out).decode("utf-8"))
    except UnicodeDecodeError:
        got = None
    error = got.get("error") if isinstance(got, dict) else None
    if isinstance(error, str) and CODE.fullmatch(error):
        raise QueueFailed(error)
    if rc != 0:
        raise QueueFailed("failed")
    if not isinstance(got, dict) or "error" in got:
        raise QueueFailed("badOutput")
    return got


def check_reply(got):
    """(machine, sender) of check's response; Refused when either is not as R24 says."""
    machine, sender = got.get("machine"), got.get("sender")
    if not isinstance(machine, str) or not isinstance(sender, str) or not SENDER.fullmatch(sender):
        raise Refused("the queue program's sender must be a letter or digit and then up to 255 letters, digits or "
                      "+ = , . @ : _ / -")
    return machine, sender


def bot_tokens(got, now):
    """{"bot", "rotated"} from secret's response, the token kept only in memory; Refused (its value never quoted)
    when it is not a bot token. A created time that is not a number after 0 and at most a day after now (this
    machine's clock, UTC epoch) skips the rotation reminder, with one log line."""
    token = got.get("token")
    why = token_refusal("bot", token)
    if why:
        raise Refused("the queue program's bot token: " + why)
    created = got.get("created", False)
    at = created if is_number(created) and 0 < created <= now + 86400 else None
    if at is None and created is not None:
        log("rotation-date", "unreadable")
    return {"bot": token, "rotated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) if at else None}


def receive_reply(got):
    """receive's messages; badOutput unless a list of at most 10 objects with no id twice."""
    messages = got.get("messages")
    if not isinstance(messages, list) or len(messages) > 10 or not all(isinstance(m, dict) for m in messages):
        raise QueueFailed("badOutput")
    ids = [m["id"] for m in messages if isinstance(m.get("id"), str)]
    if len(ids) != len(set(ids)):
        raise QueueFailed("badOutput")
    return messages


def stamp(text, at):
    """A roster text with at, the put's time (UTC epoch, the writer's clock)."""
    return json.dumps(dict(json.loads(text), at=at), sort_keys=True, separators=(",", ":"))


def stateless(*texts):
    """Roster texts with each agent's state and worker counts left out: what a put is due for at once."""
    out = []
    for text in texts:
        r = json.loads(text)
        for a in r["agents"]:
            a.pop("state", None)
            a.pop("workers", None)
        out.append(r)
    return out


def hc_terminals():
    """hc ls's terminals on this machine, finished ones too (the Herdr core's, no app needed), else [] when it cannot
    list them."""
    code, out, _err = pa_phone.call_hc(["ls", "--all", "--json"])
    got = parse_json(out) if code == 0 else None
    terminals = got.get("terminals") if isinstance(got, dict) else None
    return [t for t in terminals if isinstance(t, dict)] if isinstance(terminals, list) else []


def worker_counts(rows, terminals):
    """{space: {working, blocked}} of each registry row's workers: the live terminals whose parent chain (hc's
    parent: the terminal that started it, finished or not) reaches the row's terminal or one its agent ran in before
    (agent.json terminals); only spaces with a working or blocked one."""
    children = {}
    for t in terminals:
        if isinstance(t.get("parent"), str) and isinstance(t.get("address"), str):
            children.setdefault(t["parent"], []).append(t)
    out = {}
    for r in rows:
        if not r.get("terminal"):
            continue
        before = (r.get("agent") or {}).get("terminals")
        todo = [r["terminal"]] + ([t for t in before if isinstance(t, str)] if isinstance(before, list) else [])
        seen, counts = set(todo), dict.fromkeys(WORKER_KEYS, 0)
        while todo:
            for t in children.get(todo.pop(), []):
                if t["address"] in seen:
                    continue
                seen.add(t["address"])
                todo.append(t["address"])
                if t.get("state") == "live" and pa.status_word(t) in WORKER_KEYS:
                    counts[pa.status_word(t)] += 1
        if any(counts.values()):
            out[r["space"]] = {k: min(n, WORKERS_MAX) for k, n in counts.items()}
    return out


def workers_ok(w):
    """A roster agent's worker counts: {working, blocked}, whole numbers 0..WORKERS_MAX (more keys ignored)."""
    return isinstance(w, dict) and all(type(w.get(k)) is int and 0 <= w[k] <= WORKERS_MAX for k in WORKER_KEYS)


def worker_words(n, what):
    return "{} worker{} {}".format(n, "" if n == 1 else "s", what)


def roster_list_reply(got):
    """roster-list's entries; badOutput unless a list of at most ROSTERS_MAX objects."""
    rosters = got.get("rosters")
    if not isinstance(rosters, list) or len(rosters) > ROSTERS_MAX or not all(isinstance(r, dict) for r in rosters):
        raise QueueFailed("badOutput")
    return rosters


def roster_of(entry, now):
    """One roster-list entry as a roster {machine, host, modified, agents}, or None when any part is not as R17 says
    (now: this machine's clock, UTC epoch, against the store's modified time). Agent entries that do not fit are
    left out. Its full text is read when it is a valid roster written no earlier than the head (their `at`, the
    writer's clock at the put; a full that lost a later put stays behind in the store), else its value (the head)."""
    m, at = entry.get("name"), entry.get("modified")
    if not isinstance(m, str) or not MACHINE.fullmatch(m) or not is_number(at) or now - at >= ROSTER_KEPT:
        return None
    found = []
    for text in (entry.get("full"), entry.get("value")):
        r = parse_json(text) if isinstance(text, str) and len(text.encode("utf-8", "replace")) <= ROSTER_MAX else None
        if isinstance(r, dict) and type(r.get("v")) is int and r["v"] == 1 and r.get("machine") == m \
                and isinstance(r.get("host"), str) and re.fullmatch(r"[A-Za-z0-9.-]{1,253}", r["host"], re.ASCII):
            found.append(r)
    if not found:
        return None
    r = found[0]
    if len(found) == 2 and is_number(found[1].get("at")) and not (is_number(r.get("at")) and r["at"] >= found[1]["at"]):
        r = found[1]
    agents = []
    for a in r.get("agents") if isinstance(r.get("agents"), list) else []:
        aliases = a.get("aliases") if isinstance(a, dict) else None
        if isinstance(a, dict) and name_ok(a.get("name")) \
                and isinstance(aliases, list) and all(isinstance(x, str) and ROSTER_NAME.fullmatch(x) for x in aliases) \
                and (a.get("channel") is None or isinstance(a["channel"], str) and ROSTER_CHANNEL.fullmatch(a["channel"])):
            agents.append({"name": a["name"], "aliases": list(aliases), "channel": a.get("channel"),
                           "status": a.get("status") if a.get("status") in STATUS_WORDS else None,
                           "emoji": a["emoji"] if isinstance(a.get("emoji"), str) and LOOK_EMOJI.fullmatch(a["emoji"]) else None})
            if isinstance(a.get("space"), str) and SPACE_ID.fullmatch(a["space"]):
                agents[-1]["space"] = a["space"]
            if name_ok(a.get("spaceName")):
                agents[-1]["spaceName"] = a["spaceName"]
            if a.get("state") in LIVE_STATES:
                agents[-1]["state"] = a["state"]
            if workers_ok(a.get("workers")):
                agents[-1]["workers"] = {k: a["workers"][k] for k in WORKER_KEYS}
            if line_of(a.get("line")):
                agents[-1]["line"] = line_of(a["line"])
    names, cards = {a["name"] for a in agents}, []
    for c in r.get("cards") if isinstance(r.get("cards"), list) else []:
        opts = c.get("opts") if isinstance(c, dict) else None
        if isinstance(c, dict) and c.get("agent") in names and isinstance(c.get("id"), str) and pa.CARD_ID.match(c["id"]) \
                and isinstance(c.get("sha"), str) and SHA12.fullmatch(c["sha"]) and isinstance(c.get("q"), str) \
                and len(c["q"]) <= CARD_Q and (c.get("created") is None or is_number(c["created"])) \
                and (opts is None or isinstance(opts, list) and 0 < len(opts) <= OLD_HOME_BUTTONS
                     and all(isinstance(o, str) and 0 < len(o) <= 75 for o in opts)):
            cards.append({k: c.get(k) for k in ("agent", "id", "q", "created", "sha", "opts")})
            if opts and len(opts) > HOME_BUTTONS:  # an older listener's card: shown without option buttons
                cards[-1]["opts"] = None
            if "facts" in c or "seen12" in c:  # a push card: its buttons only with the facts they are bound to
                if facts_ok(c.get("facts")) and isinstance(c.get("seen12"), str) and SHA12.fullmatch(c["seen12"]):
                    cards[-1].update(facts=list(c["facts"]), seen12=c["seen12"])
                else:
                    cards[-1]["opts"] = None
            if cards[-1]["opts"] and type(c.get("rec")) is int and 0 <= c["rec"] < len(cards[-1]["opts"]):
                cards[-1]["rec"] = c["rec"]
            if isinstance(c.get("space"), str) and SPACE_ID.fullmatch(c["space"]):
                cards[-1]["space"] = c["space"]
            if permalink_ok(c.get("link")):
                cards[-1]["link"] = c["link"]
            if type(c.get("of")) is int and 0 < c["of"] <= PARTS_MAX:
                cards[-1]["of"] = c["of"]
            if pa.card_number_ok(c.get("number")):
                cards[-1]["number"] = c["number"]
            if type(c.get("rank")) is int and 0 <= c["rank"] <= 10 ** 6:
                cards[-1]["rank"] = c["rank"]
    left, more, closed = r.get("cardsLeft"), r.get("agentsLeft"), r.get("closed")
    code = r.get("code") if isinstance(r.get("code"), str) and SHA12.fullmatch(r["code"]) else None
    return {"machine": m, "host": r["host"], "modified": at, "code": code, "agents": agents, "home": type(r.get("home")) is int
            and r["home"] == 1, "cards": cards, "cardsLeft": left if type(left) is int and 0 <= left <= 10 ** 6 else 0,
            "agentsLeft": more if type(more) is int and 0 <= more <= 10 ** 6 else 0, "parts": parts_of(r.get("parts")),
            "closed": [{"id": x["id"], "at": x["at"]} for x in closed if isinstance(x, dict) and isinstance(x.get("id"), str)
                       and SPACE_ID.fullmatch(x["id"]) and is_number(x.get("at"))][:CLOSED_KEPT]
            if isinstance(closed, list) else [], "gui": gui_lists(r.get("gui")) if now - at < GUI_PAST else {}}


def card_rank(c):
    """A roster or section card's place: its rank in its space's order, then created; a card with no rank (an older
    roster) after, oldest first."""
    rank = c.get("rank")
    return (rank is None, rank or 0, c.get("created") or 0)


def card_head(c):
    """c93 for a card with a number, else Card <id>."""
    return "c{}".format(c["number"]) if pa.card_number_ok(c.get("number")) else "Card {}".format(c["id"])


def card_whole(card, why, options):
    """What the DM card shows of a card, uncut, as a roster carries it (WHOLE_KEYS): a push card has no context and no
    copy text there either; why: why it is answered in the panel, else None."""
    push = pa.is_push(card)
    rec = card.get("recommendation")
    return {"question": str(card.get("question") or ""),
            "context": card["context"] if isinstance(card.get("context"), str) and not push else None,
            "options": [] if why else [[label, detail if isinstance(detail, str) else None] for label, detail in options],
            "recommendation": rec if isinstance(rec, str) and rec.strip() else None,
            "copy": None if push else copy_text(card),
            "why": why or ("too many options" if len(options) > MAX_BUTTONS else None)}


def whole_ok(w):
    """A roster card's whole text as card_whole makes it, with no control character but newline and tab."""
    def text_ok(v, none_ok=True):
        return v is None and none_ok or isinstance(v, str) and not any(
            ch not in "\n\t" and pa_phone.is_control(ch) for ch in v)
    return isinstance(w, dict) and set(w) <= set(WHOLE_KEYS) and text_ok(w.get("question"), False) \
        and all(text_ok(w.get(k)) for k in ("context", "recommendation", "copy", "why")) \
        and isinstance(w.get("options", []), list) and all(
            isinstance(o, list) and len(o) == 2 and text_ok(o[0], False) and text_ok(o[1]) for o in w.get("options", []))


def whole_parts(text):
    """A card's whole text, as ASCII compact JSON, in parts each at most PART_BYTES once JSON-encoded in a roster."""
    parts, cur, size = [], [], 0
    for ch in text:
        n = 2 if ch in '"\\' else 1
        if cur and size + n > PART_BYTES:
            parts.append("".join(cur))
            cur, size = [], 0
        cur.append(ch)
        size += n
    return parts + ["".join(cur)]


def parts_of(v):
    """A roster's well-formed parts ({card, sha, n, of, text}), the rest dropped."""
    return [{k: p[k] for k in ("card", "sha", "n", "of", "text")} for p in (v if isinstance(v, list) else [])
            if isinstance(p, dict) and isinstance(p.get("card"), str) and pa.CARD_ID.match(p["card"])
            and isinstance(p.get("sha"), str) and SHA12.fullmatch(p["sha"]) and type(p.get("n")) is int
            and type(p.get("of")) is int and 0 <= p["n"] < p["of"] <= PARTS_MAX
            and isinstance(p.get("text"), str) and len(p["text"]) <= PART_BYTES]


def whole_text(w):
    """A card's whole text as Home's mrkdwn, laid out as the DM card's: question, context, options with their
    details, the recommendation, why it is answered in the panel, and the copy text; escaped, nothing cut."""
    question = md_to_mrkdwn(pa_phone.clean(w.get("question") or ""))
    context = md_to_mrkdwn(pa_phone.clean(w["context"])) if w.get("context") else ""
    lines = ["\u2022 {}{}".format(label, ": " + detail if detail else "") for label, detail in w.get("options") or []]
    if w.get("recommendation"):
        lines.append("Recommended: " + w["recommendation"])
    rest = unfence(escape(pa_phone.clean("\n".join(lines))))
    return question + ("\n\n" + context + "\n" if context else "") + ("\n" + rest if rest else "") + (
        unfence(escape("\nAnswer it in the panel: {}.".format(pa_phone.clean(w["why"])))) if w.get("why") else "") + (
        "\n```{}```".format(unfence(escape(w["copy"]))) if w.get("copy") else "")


def card_target(c):
    """What a Home card button's value names the card's agent by: its space id when the card has one, else its agent
    name when that fits ROSTER_NAME (an older roster); else None (no buttons)."""
    if isinstance(c.get("space"), str) and SPACE_ID.fullmatch(c["space"]):
        return c["space"]
    return c["agent"] if isinstance(c.get("agent"), str) and ROSTER_NAME.fullmatch(c["agent"]) else None


def name_ok(v):
    """An agent's or space's name in a roster: text of 1 to NAME_MAX characters on one line, with no Slack markup
    character (< > & |); Home escapes it as well."""
    return isinstance(v, str) and not text_refusal(v, NAME_MAX) and not any(ch in v for ch in "\n\t<>&|")


def switch_workspace(old, team):
    """When team is not the saved workspace's: config.json, state.json and tokens.json move into
    slack-live/prev-<old team>-<UTC stamp>/ (mode 700, never over a folder that exists). True when they moved."""
    if not old.get("team") or old["team"] == team:
        return False
    was = old["team"] if TEAM_ID.fullmatch(old["team"]) else "unknown"
    base = path("prev-{}-{}".format(was, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
    d, n = base, 1
    while True:
        try:
            os.mkdir(d, 0o700)
            break
        except FileExistsError:
            n += 1
            d = "{}-{}".format(base, n)
    os.chmod(d, 0o700)
    for name in ("config.json", "state.json", "tokens.json"):
        if os.path.lexists(path(name)):
            os.replace(path(name), os.path.join(d, name))
    return True


# ---- text from Slack (untrusted) ---------------------------------------------------------------------------------

def render(text):
    """Slack's markup as plain text: mentions, channels, links and specials, then &lt; &gt; &amp; decoded."""
    def one(m):
        inner = m.group(1)
        if inner.startswith("@"):
            return "@" + inner[1:].split("|", 1)[0]
        if inner.startswith("#"):
            ident, _, label = inner[1:].partition("|")
            return "#" + (label or ident)
        if inner.startswith("!"):
            word = inner[1:].split("|", 1)[0].split("^", 1)[0]
            return "@" + word
        url, bar, label = inner.partition("|")
        return "{} ({})".format(label, url) if bar and label else url
    text = re.sub(r"<([^<>]*)>", one, text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def message_links(text):
    """The Slack message links in text, in order, each (channel, ts) once: [(channel, ts, thread_ts or None, why)],
    why None for a link to read, else NOT_A_LINK (its query is not one Slack writes). Each sits where its message is
    first linked; the first readable occurrence wins over refused ones."""
    out, at = [], {}
    for m in MESSAGE_LINK.finditer(text):
        channel, ts = m.group(1), m.group(2) + "." + m.group(3)
        q = urllib.parse.parse_qs(m.group(4) or "", keep_blank_values=True)
        thread, cid = q.get("thread_ts", [ts]), q.get("cid", [channel])
        ok = len(thread) == 1 and LINK_TS.fullmatch(thread[0]) and cid == [channel]
        link = (channel, ts, thread[0] if ok and thread[0] != ts else None, None if ok else NOT_A_LINK)
        k = at.setdefault((channel, ts), len(out))
        if k == len(out):
            out.append(link)
        elif out[k][3] and ok:
            out[k] = link
    return out


def unfurls_only(attachments):
    """True when every attachment is Slack's unfurl of a message link (the link itself is read, not the unfurl)."""
    return isinstance(attachments, list) and all(isinstance(a, dict) and a.get("is_msg_unfurl") is True for a in attachments)


def picked(reply, ts):
    """(the message of reply whose ts is exactly ts, None), else (None, why it is not readable)."""
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        code = error_code(reply)
        return None, LINK_WHY.get(code, "Slack: " + code)
    messages = reply.get("messages")
    if not isinstance(messages, list) or not all(isinstance(x, dict) for x in messages):
        return None, "Slack: bad_response"
    found = next((x for x in messages if x.get("ts") == ts), None)
    return (found, None) if found else (None, "no such message")


def quoted(msg, person):
    """(who wrote msg, when, ", edited" or ""), and its text as lines that each start with "> ": the text read now,
    as plain text, controls as ?, at most LINKED_MAX characters."""
    user = msg.get("user")
    who = "the person" if isinstance(user, str) and user == person else "an app" if msg.get("bot_id") or msg.get("app_id") \
        else user if isinstance(user, str) and MEMBER.fullmatch(user) else "unknown"
    text = pa_phone.clean(render(msg["text"])) if isinstance(msg.get("text"), str) else ""
    text = cut(text, LINKED_MAX - 1) if text.strip() else "(no text)"
    lines = ["> " + line for line in text.split("\n")]
    files = msg.get("files")
    if isinstance(files, list) and files:
        lines.append("> ({} file{}, not read)".format(len(files), "" if len(files) == 1 else "s"))
    return (who, full_time(parse_ts(msg["ts"])), ", edited" if isinstance(msg.get("edited"), dict) else ""), lines


def text_refusal(text, limit=TEXT_MAX):
    """Why text cannot be used: a control character (C0 but newline and tab, DEL, C1, bidi and other invisible
    format characters), too long, or empty after trim; else None."""
    if any(ch not in "\n\t" and pa_phone.is_control(ch) for ch in text):
        return "it has a control character"
    if len(text) > limit:
        return "it is longer than {} characters".format(limit)
    if not text.strip():
        return "it is empty"
    return None


SLACK_BULLETS = ("\u2022", "\u25e6", "\u25aa")
EM = "\u2003"  # Slack drops plain leading spaces; an em space keeps an item's indent


MD_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
MD_RULE = re.compile(r" {0,3}([-*_])(?: *\1){2,} *\Z")
MD_HEADING = re.compile(r" {0,3}#{1,6} +(.*?)[ #]*\Z")
MD_QUOTE = re.compile(r" {0,3}> ?(.*)\Z")
MD_TABLE_RULE = re.compile(r" *\|? *:?-+:? *(\| *:?-+:? *)*\|? *\Z")
MD_INLINE = re.compile(r"(`+)(.+?)\1|\[([^\[\]]*)\]\(([^()\s]*)\)")
MD_URL = re.compile(r"https?://[^\s|<>]+", re.ASCII)
RULE_LINE = "\u2014" * 3
BACKTICK_RUN = re.compile(r"`{3,}")


def emphasis(text):
    """Markdown emphasis in escaped text as Slack's: bold *x*, italic _x_, strike ~x~; a lone ** is dropped."""
    text = re.sub(r"\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*", "\x01_\\1_\x01", text)
    text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", "\x01\\2\x01", text)
    text = re.sub(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])", "_\\1_", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", "~\\1~", text)
    return text.replace("**", "").replace("\x01", "*")


def inline(text):
    """One line of Markdown as mrkdwn: code spans kept, links only to http(s), the rest escaped and emphasised."""
    out, at = [], 0
    for m in MD_INLINE.finditer(text):
        out.append(emphasis(escape(text[at:m.start()])))
        at = m.end()
        if m.group(1):
            out.append("`" + escape(m.group(2)) + "`")
        elif m.group(3).strip() and MD_URL.fullmatch(m.group(4)):
            out.append("<{}|{}>".format(escape(m.group(4)), emphasis(escape(m.group(3).replace("|", "\u00a6")))))
        else:
            out.append(emphasis(escape(m.group(3))) + " (" + escape(m.group(4)) + ")")
    out.append(emphasis(escape(text[at:])))
    return "".join(out)


def prose(lines):
    """Lines outside code as mrkdwn: the card text convention's items, numbers and indents (pa.card_blocks, + items
    too), headings bold, rules a line, quotes kept."""
    lines = [RULE_LINE if MD_RULE.match(line) else re.sub(r"\A( *)\+ ", "\\1- ", line) for line in lines]
    out = []
    for b in pa.card_blocks("\n".join(lines)):
        lead, t = EM * 2 * b["depth"], b["text"]
        heading, quote = MD_HEADING.match(t), MD_QUOTE.match(t)
        if b["kind"] == "break":
            out.append("")
        elif b["kind"] == "item":
            out.append(lead + SLACK_BULLETS[b["depth"]] + " " + inline(t))
        elif b["kind"] == "num":
            out.append(lead + b["mark"] + ". " + inline(t))
        elif b["kind"] == "indent":
            out.append(lead + inline(t))
        elif heading:
            words = heading.group(1).replace("**", "").replace("__", "").strip()
            out.append("*" + inline(words) + "*" if words else "")
        elif quote:
            out.append("> " + inline(quote.group(1)))
        else:
            out.append(inline(t))
    return out


def unfence(text):
    """text with each run of 3 or more backticks split by zero-width spaces: Slack opens or ends a code block at
    one, so the only fences are those md_to_mrkdwn makes."""
    return BACKTICK_RUN.sub(lambda m: "\u200b".join(m.group()), text)


def md_to_mrkdwn(text):
    """An agent's or a card's Markdown as Slack mrkdwn, escaped first so the only markup in it is what this made.
    Fenced code (to its closing fence, else the end) and pipe tables become code blocks; nothing in code changes."""
    if not isinstance(text, str):
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ").split("\n")
    out, plain, i = [], [], 0
    while i < len(lines):
        fence = MD_FENCE.match(lines[i])
        table = lines[i].strip().startswith("|") and i + 1 < len(lines) and "-" in lines[i + 1] \
            and MD_TABLE_RULE.match(lines[i + 1])
        if not (fence or table):
            plain.append(lines[i])
            i += 1
            continue
        out.extend(unfence(line) for line in prose(plain))
        plain = []
        if fence:
            end = next((j for j in range(i + 1, len(lines)) if lines[j].strip().startswith(fence.group(1))), len(lines))
            code, i = lines[i + 1:end], end + 1
        else:
            end = next((j for j in range(i, len(lines)) if not lines[j].strip().startswith("|")), len(lines))
            code, i = lines[i:end], end
        out.append("```\n" + unfence(escape("\n".join(code))) + "\n```")
    out.extend(unfence(line) for line in prose(plain))
    return "\n".join(out).strip("\n")


def safe_cut(line, most):
    """Where to cut a line of at most most characters, before an entity or a <link> it would break."""
    head = line[:most]
    cut = most
    if head.rfind("&") > head.rfind(";"):
        cut = head.rfind("&")
    if head.rfind("<") > head.rfind(">"):
        cut = min(cut, head.rfind("<"))
    return cut if cut > 0 else most


def split_sections(text, limit=SECTION_MAX):
    """mrkdwn in pieces of at most limit characters, cut at line ends (a longer line where no entity or link
    breaks); a code block cut in two is closed and opened again."""
    lines = []
    for line in text.split("\n"):
        while len(line) > limit - 8:
            k = safe_cut(line, limit - 8)
            lines.append(line[:k])
            line = line[k:]
        lines.append(line)
    pieces, cur, code = [], [], False
    for line in lines:
        if cur and len("\n".join(cur + [line])) + (4 if code else 0) > limit:
            pieces.append("\n".join(cur + (["```"] if code else [])))
            cur = ["```"] if code else []
        cur.append(line)
        if line == "```":
            code = not code
    pieces.append("\n".join(cur))
    return pieces


def split_text(text, limit=SECTION_MAX):
    """mrkdwn in pieces of at most limit characters that together hold all of it: each break at the last paragraph
    end that fits, else line end, else sentence end, else space, never inside an entity or a <link>; only a word
    longer than a piece is cut inside it (safe_cut). A code block cut in two is closed and opened again."""
    pieces, code = [], False
    while True:
        head = "```\n" if code else ""
        if not text and pieces:
            return pieces
        if len(head) + len(text) <= limit:
            pieces.append(head + text)
            return pieces
        window = text[:limit - len(head) - 4]  # 4: the "\n```" that closes a cut code block

        def last(sep):
            i = window.rfind(sep)
            while i > 0 and (window.rfind("<", 0, i) > window.rfind(">", 0, i) or
                             window.rfind("&", 0, i) > window.rfind(";", 0, i)):
                i = window.rfind(sep, 0, i)
            return i
        for seps, keep in ((("\n\n",), 0), (("\n",), 0), ((". ", "? ", "! "), 1), ((" ",), 0)):
            i, sep = max((last(s), s) for s in seps)
            if i > 0:
                part, text = text[:i + keep], text[i + len(sep):]
                break
        else:
            k = safe_cut(window, len(window))
            part, text = text[:k], text[k:]
        opened = code != (part.count("```") % 2 == 1)
        pieces.append(head + part + ("\n```" if opened else ""))
        code = opened


def parse_ts(value):
    """Slack's ts ("1734444300.000200", UTC epoch) as a float, else None."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{9,11}\.\d{1,6}", value, re.ASCII):
        return None
    return float(value)


def shown_time(epoch, now):
    """`14:05Z`, with the date when it is not today (UTC); `unknown time` when there is none."""
    if not is_number(epoch):
        return "unknown time"
    day = time.strftime("%Y-%m-%d", time.gmtime(epoch))
    clock = time.strftime("%H:%MZ", time.gmtime(epoch))
    return clock if day == time.strftime("%Y-%m-%d", time.gmtime(now)) else "{} {}".format(day, clock)


def full_time(epoch):
    """`2026-12-17 10:00Z` (UTC), the date always: a Home view holds no now; `unknown time` when there is none."""
    return time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(epoch)) if is_number(epoch) else "unknown time"


def link_ids(raw):
    """A link command's #channel mention as its bare id, checked then as a typed id is (render shows it as #name)."""
    return CHANNEL_MENTION.sub(lambda m: m.group(1), raw) if first_word(raw) == "link" else raw


def first_word(text):
    words = text.split()
    w = words[0].lower() if words else ""
    return w[:-1] if w.endswith((".", ":")) else w


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cut(text, limit):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def is_app_id(v):
    return isinstance(v, str) and APP_ID.fullmatch(v) is not None


def dm_link(dm, team, native=True, app=None):
    """Slack's link that opens the DM in that workspace, or None unless the team and the app or DM id are well
    formed. With the app id it opens the app's Messages tab: a link to the DM channel does nothing from the app's
    own Home tab, which is that same conversation. native: the Slack app's own deep link (slack://, which the phone
    and desktop apps open in place, not in a browser); else the web redirect."""
    if not (isinstance(team, str) and TEAM_ID.fullmatch(team)):
        return None
    if is_app_id(app):
        if native:
            return "slack://app?" + urllib.parse.urlencode({"team": team, "id": app, "tab": "messages"})
        return "https://slack.com/app_redirect?" + urllib.parse.urlencode({"app": app, "team": team})
    if not (isinstance(dm, str) and DM_ID.fullmatch(dm)):
        return None
    return conversation_link(dm, team, native)


PERMALINK = re.compile(r"https://[a-z0-9-]+(\.[a-z0-9-]+)*\.slack\.com/archives/[A-Z0-9]{2,24}/p[0-9]{6,20}"
                       r"(\?[A-Za-z0-9_.=&%-]{0,100})?", re.ASCII)


def permalink_ok(v):
    """A message link as chat.getPermalink gives it: https on a slack.com host, at most 300 characters."""
    return isinstance(v, str) and len(v) <= 300 and PERMALINK.fullmatch(v) is not None


def channel_link(channel, team, native=True):
    """Slack's link that opens a linked channel (never the DM), or None unless the team and channel ids fit."""
    if not (isinstance(team, str) and TEAM_ID.fullmatch(team) and isinstance(channel, str) and CHANNEL_ID.fullmatch(channel)):
        return None
    return conversation_link(channel, team, native)


def conversation_link(conversation, team, native):
    if native:
        return "slack://channel?" + urllib.parse.urlencode({"team": team, "id": conversation})
    return "https://slack.com/app_redirect?" + urllib.parse.urlencode({"channel": conversation, "team": team})


def channel_name(app, agent):
    """A private channel's name for an agent: lower case, only a-z 0-9 _ -, one - in a row, no - or _ at either end,
    at most CHANNEL_NAME_MAX characters; "pa" when nothing is left."""
    name = re.sub(r"[^a-z0-9_-]", "-", "{}-{}".format(app or "", agent).lower())
    name = re.sub(r"-{2,}", "-", name).strip("-_")[:CHANNEL_NAME_MAX].strip("-_")
    return name or "pa"


def copy_text(card):
    """An action card's copy text (a command the person runs themselves), or None: text that is not only spaces."""
    v = card.get("copy") if isinstance(card, dict) else None
    return v if isinstance(v, str) and v.strip() else None


def one_line(text):
    return " ".join(pa_phone.clean(text).split())


def command_note(body):
    """What 'Sent to <agent>.' adds for words the agent's terminal reads as a command."""
    return " Note: " + pa_phone.WARN_COMMAND + "." if body[:1] in ("/", "!", "#") else ""


def button_text(label):
    return cut(one_line(label), 72)


def safe_name(name):
    """A file name from Slack as the last part of a saved file's name: NFKC, the part after the last / or \\, each run
    of characters but letters, digits, . _ - as one _, no leading . _ -, at most 80 characters (its extension kept);
    "file" when nothing is left."""
    if not isinstance(name, str):
        return "file"
    name = re.split(r"[/\\]", unicodedata.normalize("NFKC", name))[-1]
    name = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._-]", "_", name, flags=re.ASCII)).lstrip("._-")
    if len(name) > 80:
        root, ext = os.path.splitext(name)
        name = root[:80 - len(ext)] + ext if 1 < len(ext) <= 11 else name[:80]
    return name or "file"


def file_label(item, k):
    return safe_name(item.get("name")) if isinstance(item, dict) else "item {}".format(k + 1)


def file_labels(files):
    """The files of an event, named as a reply names them."""
    return ", ".join(file_label(f, k) for k, f in enumerate(files)) if isinstance(files, list) else "the files"


def files_folder(space):
    """(<space folder>/slack-files, None), made mode 700 when missing; (None, why) when the space folder is a link or
    missing, or slack-files is not this user's own private folder."""
    top = pa_phone.space_folder(space)
    if top is None:
        return None, "the space folder is missing or a link"
    d = os.path.join(top, "slack-files")
    if not os.path.lexists(d):
        try:
            os.mkdir(d, 0o700)
        except OSError:
            return None, "slack-files cannot be made"
    why = private_refusal(d, True)
    return (None, "slack-files: " + why) if why else (d, None)


def save_file(d, name, data):
    """data at d/name, mode 600: a new temp file (O_EXCL, O_NOFOLLOW) renamed over the name, so a link there is
    replaced, never followed."""
    final = os.path.join(d, name)
    tmp = os.path.join(d, ".{}.{}.tmp".format(name, secrets.token_hex(6)))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(data)
        os.replace(tmp, final)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)
    return final


# ---- the listener ------------------------------------------------------------------------------------------------

def by_text(config):
    return "person, in Slack ({})".format(config.get("app"))


def running(row):
    return row.get("status") not in (None, "stopped", "unknown", "unreadable")


# ---- the code it runs: a reload onto the installed tools, when idle ---------------------------------------------

def code_set(code):
    """The real path of code and of every loaded module beside it (same folder), sorted."""
    real = os.path.realpath(code)
    tools = os.path.dirname(real)
    files = {real}
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None)
        if isinstance(f, str) and os.path.dirname(os.path.realpath(f)) == tools:
            files.add(os.path.realpath(f))
    return sorted(files)


def code_id(files):
    h = hashlib.sha256()
    for p in files:
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            data = None
        h.update(p.encode("utf-8", "surrogateescape") + b"\0")
        h.update(b"-\0" if data is None else str(len(data)).encode() + b"\0" + data)
    return h.hexdigest()


def tool_refusal(p, want_dir):
    """Why p is not a file (or folder) of this user's that only this user may write; lstat, no link followed."""
    name = os.path.basename(p)
    try:
        st = os.lstat(p)
    except OSError:
        return "{} is missing".format(name)
    if stat.S_ISLNK(st.st_mode):
        return "{} is a symbolic link".format(name)
    if not (stat.S_ISDIR(st.st_mode) if want_dir else stat.S_ISREG(st.st_mode)):
        return "{} is not a {}".format(name, "folder" if want_dir else "file")
    if st.st_uid != os.getuid():
        return "{} is owned by another user".format(name)
    if st.st_mode & 0o022:
        return "{} is writable by group or others".format(name)
    return None


def folder_refusal(tools):
    """tool_refusal of every folder and file under tools (what an import may load), links not followed."""
    unread = []
    for top, dirs, files in os.walk(tools, onerror=unread.append):
        for n in dirs + files:
            why = tool_refusal(os.path.join(top, n), n in dirs)
            if why:
                return why
    return "{} is unreadable".format(os.path.basename(unread[0].filename or tools)) if unread else None


def import_check(folder):
    """True when pa_slack_live imports from folder in a fresh, isolated interpreter."""
    try:
        return subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import pa_slack_live",
                               folder], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=30).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


class QueueSource:
    """The relay's envelopes from this machine's queue, in the shape read_loop reads (recv, send_text, close). A
    message counts only when the program's sender for it equals the saved one exactly, checked before its body is
    read; anything else is deleted unread. A message read_loop took is deleted on the next recv(), after its envelope
    was handed over; one never handed over (an exec, a crash) comes back after the queue's hold."""

    def __init__(self, lst):
        self.lst, self.sender = lst, lst.config["queue"]["sender"]
        self.buf, self.done = [], []  # [(id, body)] not yet returned; ids to delete
        self.failing = self.told = None  # monotonic: since when the program fails; when the DM last said so

    def call(self, op, **fields):
        try:
            got = self.lst.ask(op, **fields)
            got = receive_reply(got) if op == "receive" else got
        except QueueFailed as e:
            now = self.lst.mono()
            self.buf, self.lst.status["queueError"] = [], e.code  # not deleted: they come back
            self.failing = now if self.failing is None else self.failing
            if now - self.failing > QUEUE_TELL_AFTER and (self.told is None or now - self.told >= QUEUE_TELL_EVERY):
                self.told = now
                self.lst.events.put(("tell", None, QUEUE_DOWN.format(host=self.lst.config["host"], code=e.code)))
            raise WSError("queue: " + e.code)
        self.failing, self.lst.status["queueError"] = None, None
        return got

    def recv(self):
        self.delete()
        while not self.buf:
            for m in self.call("receive", wait=20):
                self.take(m)
            if not self.buf:
                self.delete()
        mid, body, self.lst.queued_at = self.buf.pop(0)
        self.done.append(mid)
        return "text", body

    def delete(self):
        """One delete call per 10 ids, for what was handed over and what was refused since the last."""
        while self.done:
            ids, self.done = self.done[:10], self.done[10:]
            self.call("delete", ids=ids)

    def take(self, m):
        mid = m.get("id")
        if not isinstance(mid, str) or not QUEUE_ID.fullmatch(mid):
            log("queue-skipped", "id")  # never deleted: it comes back after the queue's hold
            return
        if type(m.get("sender")) is not str or m["sender"] != self.sender:
            self.lst.status["senderRefused"] += 1
            return self.refuse(mid, "sender")
        body = m.get("body")
        try:
            fits = isinstance(body, str) and len(body.encode("utf-8")) <= BODY_MAX
        except UnicodeEncodeError:
            fits = False
        env = parse_json(body) if fits else None
        if not isinstance(env, dict) or env.get("type") in ("hello", "disconnect"):
            return self.refuse(mid, "body")
        sent = m.get("sent")
        sent = sent / 1000.0 if type(sent) is int and 0 <= sent <= NUMBER_MAX else None
        if sent is not None:
            self.lst.status["lastQueued"] = sent
        self.buf.append((mid, body, sent))

    def refuse(self, mid, why):
        self.done.append(mid)
        log("queue-refused", why)

    def send_text(self, text):
        pass  # the relay acknowledged it to Slack

    def close(self):
        pass


class Listener:
    """Events in, posts out. api(method, token, body[, timeout]) is call_api; now is the wall clock (UTC epoch), mono
    the monotonic clock; push_tool(argv, timeout) runs pa-push-main with stdin /dev/null. Two threads: the reader
    (read_loop: acks, and the Other box) and the worker (everything else); self.lock guards cards, boxes and the
    envelope ids the reader reads."""

    def __init__(self, config, tokens, api=call_api, now=time.time, mono=time.monotonic, sleep=time.sleep,
                 push_tool=None, state=None, execv=os.execv, imports=import_check, code=__file__, queue=None):
        self.config, self.tokens, self.api = config, tokens, api
        self.queue = config.get("transport") == "queue"
        # (op, request) -> response, QueueFailed(code): the queue program, on the queue transport
        self.program = queue or (program_runner(queue_program()) if self.queue else None)
        self.machine = config.get("machine") if self.queue else None
        self.rosters, self.roster_clash = {}, None  # the other machines' rosters in use; this name written elsewhere
        # parts: this roster's window start, the next one's, when the window was first put (monotonic); the other
        # machines' parts so far, {machine: {(card, sha): {"of": n, "got": {n: text}}, {"whole": whole, "size": n}
        # or {"unread": True}}}; and this machine's cards' parts by the sha of their whole text
        self.parts_from, self.parts_next, self.parts_put_at, self.parts, self.whole_cache = 0, None, None, {}, {}
        self.rosters_at = self.roster_read_at = self.roster_write_at = self.roster_check_at = None  # monotonic
        self.roster_sent = None  # the roster's (head, full) last written
        self.noticed = {}  # (machine, conversation) -> monotonic: the last not-seen notice
        self.foreign = {}  # Other-box token of the other machine's card -> monotonic, oldest first
        self.foreign_msg = {}  # Message-box token of another machine's agent -> that machine
        self.execv, self.imports = execv, imports
        self.code = os.path.realpath(code)
        self.code_files = code_set(code)  # fixed for the process: what a later install is compared with
        self.code_id = code_id(self.code_files)
        try:
            with open(self.code, "rb") as f:  # what a roster and status name this listener's code by
                self.code_sha = hashlib.sha1(f.read()).hexdigest()[:12]
        except OSError:
            self.code_sha = None
        self.code_at = self.pending = self.pending_at = None
        self.code_refused = set()
        self.code_deferred = None  # the id whose state write failed, logged once; tried again on the next check
        self.now, self.mono, self.sleep = now, mono, sleep
        self.push_tool = push_tool or run_push_tool
        self.state = state or read_state()
        self.state.setdefault("cards", {})
        self.state.setdefault("threads", {})  # ts -> {channel, space, text}: messages a thread reply can answer
        self.state.setdefault("menus", [])  # ts of the new command's menus a pick started a thread from (one use each)
        self.state.setdefault("posts", {})  # ts -> {channel, space, thread, text}: agent messages a reaction can be on
        self.reacted = {}  # space -> monotonic times of the reactions handed in the last 60 s
        self.state.setdefault("handed", {})  # ts -> {channel, space, thread, text, sha}: the person's messages handed
        self.edited = {}  # space -> monotonic times of the edits handed in the last 60 s
        self.seen = set(self.state["seen"])
        self.shown = {}  # (space, card) -> (the card file's text the person was shown, the push check's seen)
        self.post_lock, self.last_post, self.last_code = threading.Lock(), None, None
        self.lock, self.boxes, self.envelopes = threading.Lock(), {}, []
        self.last_edit_reply, self.warned_split, self.rotation_day, self.last_scan = {}, False, None, None
        self.answering = False  # a message or click of the person's is being handled
        self.skipped = set()  # outbox names that cannot be deleted
        self.unknown = set()  # outbox names of a kind this code does not know: kept for newer code
        self.used = []  # Other tokens already submitted (a repeat is dropped)
        self.here = None  # the conversation being answered; None: the saved DM
        self.thread = None  # the thread of the message being answered (its first message's ts), else None
        self.event_ts = None  # the ts of the person's message being answered
        self.files = None  # the files list of the person's message being answered, else None
        self.kept = False  # a thread was kept since state.json was last written
        self.looks, self.look_at = {"agents": {}, "machines": {}, "order": []}, None  # the look file, read every LOOK_EVERY s
        self.customize = None  # whether the bot token has CUSTOMIZE; None until Slack's scopes header was read
        self.react = None  # whether it has REACT; None until then
        self.bot_user, self.bot_asked = None, False  # the app's own bot user id, from auth.test's user_id
        self.queued_at = None  # the queue's sent time (UTC epoch) of the envelope the reader thread has just read
        self.state.setdefault("waiting", [])
        self.state.setdefault("made", {})  # space -> a channel link <agent> made that is not linked yet
        self.waiting_at = None  # monotonic: the last pass over the waiting messages
        self.statuses, self.statuses_at = {}, None  # space -> status word, read every ROSTER_READ_EVERY s (monotonic)
        self.space_names = {}  # space -> the Herdr app's name of it (its PA terminal's where label), read with them
        self.states = {}  # space -> idle or working, of a running agent, read with them
        self.workers = {}  # space -> {working, blocked}: its workers' counts (worker_counts), read with them
        self.home_sent = self.home_failed_at = self.home_check_at = None  # the Home view last published; monotonic
        self.home_native = True  # Show in DM links are slack:// until Slack refuses a view that holds one
        self.permalinks = {}  # thread ts -> (its chat.getPermalink link or None when Slack gave none, when asked)
        self.stop, self.events = threading.Event(), Events()
        self.intake = threading.Lock()  # the reader holds it from an ack until the envelope is queued or done
        self.status = {"pid": os.getpid(), "host": config.get("host"), "connectedSince": None, "lastEvent": None,
                       "lastError": None, "customize": None, "react": None, "code": self.code_sha}
        if self.queue:
            self.status.update(transport="queue", machine=self.machine, primary=True, relaySeen=None, lastQueued=None,
                               queueError=None, senderRefused=0, rosters=[], rosterError=None, rosterClash=None,
                               rosterLeftOut=None, rosterFull=None)

    def ask(self, op, **fields):
        """The queue program's response to op for this machine; QueueFailed(code) when it fails."""
        return self.program(op, dict(fields, machine=self.machine))

    # -- posting: every chat.postMessage and chat.update goes through call() --

    def call(self, method, body):
        """Slack's reply to one write, POST_GAP after the one before (one lock for every conversation); a 429 waits."""
        with self.post_lock:
            while True:
                if self.last_post is not None:
                    wait = self.last_post + POST_GAP - self.mono()
                    if wait > 0:
                        self.sleep(wait)
                reply = self.api(method, self.tokens["bot"], body)
                self.last_post = self.mono()
                if reply.get("error") == "ratelimited":
                    log("ratelimited", str(reply.get("retry_after")))
                    self.sleep(reply.get("retry_after") or 30)
                    continue
                break
        if isinstance(reply.get("_scopes"), str):
            scopes = [s.strip() for s in reply["_scopes"].split(",")]
            self.customize, self.react = CUSTOMIZE in scopes, REACT in scopes
        if method == "auth.test" and reply.get("ok") and isinstance(reply.get("user_id"), str) \
                and MEMBER.fullmatch(reply["user_id"]):
            self.bot_user = reply["user_id"]
        if not reply.get("ok"):
            self.status["lastError"] = error_code(reply)
            log(method + "-failed", error_code(reply))
        return reply

    def post(self, text, copy=False, channel=None, blocks=None, raw=False, thread=None, extra=None):
        """One message to channel (default: the conversation being answered, else the saved DM), in thread (default:
        the thread being answered, in its conversation; False: not in a thread); its ts (a string), or None with
        Slack's error in last_code. raw: text is already escaped by the caller; text None: none (extra carries the
        attachments). extra: more fields of the post."""
        channel = channel or self.here or self.state.get("dm")
        if not channel:
            self.last_code = "no_conversation"
            return None
        body = {"channel": channel}
        if text is not None:
            body["text"] = text if raw else escape(text)
        body.update(extra or {})
        if thread is None and channel == self.here:
            thread = self.thread
        if thread:
            body["thread_ts"] = thread
        if copy:
            body["mrkdwn"] = False
        if blocks is not None:
            body["blocks"] = blocks
        reply = self.call("chat.postMessage", body)
        self.last_code = None if reply.get("ok") else error_code(reply)
        return reply.get("ts") if reply.get("ok") and parse_ts(reply.get("ts")) is not None else None

    def update(self, channel, ts, text, blocks):
        return self.call("chat.update", {"channel": channel, "ts": ts, "text": escape(text), "blocks": blocks})

    def reply(self, text, channel=None):
        """The listener's own words, cut into messages of at most CHUNK characters; the last one's ts."""
        ts = None
        for k in range(0, max(len(text), 1), CHUNK):
            ts = self.post(text[k:k + CHUNK], channel=channel)
        return ts

    def save_state(self):
        write_private(path("state.json"), self.state)
        self.kept = False

    def scopes(self):
        """Reads the bot token's scopes (auth.test's header) once, when no reply has named them yet."""
        if self.customize is None or self.react is None:
            self.call("auth.test", {})
            self.customize, self.react = bool(self.customize), bool(self.react)

    def sender(self, space, name):
        """The post fields that send it under the agent's name and emoji (CUSTOMIZE)."""
        return {"username": cut(name, 79), "icon_emoji": self.agent_look(space, name)}

    def token(self):
        """This machine as a button value names it: its machine name on the queue transport, else -."""
        return self.machine if self.queue else "-"

    def unmention(self, text):
        """text without the app's own bot mentions (<@BOT>, <@BOT|label>); unchanged while the bot id is unknown."""
        if self.bot_user is None and not self.bot_asked:
            self.bot_asked = True
            self.call("auth.test", {})
        if self.bot_user is None:
            return text
        out = re.sub(r"<@" + re.escape(self.bot_user) + r"(?:\|[^<>]*)?>", "", text)
        return out.strip() if out != text else text

    def ack(self, name, body):
        """'Sent to <name>.' for the person's message being answered: a reaction on it while the token may add one
        (the command note, when there is one, posted alone), else the message."""
        self.scopes()
        note = command_note(body)
        channel = self.here or self.state.get("dm")
        if self.react and channel and parse_ts(self.event_ts) is not None:
            reply = self.call("reactions.add", {"channel": channel, "timestamp": self.event_ts, "name": SENT_EMOJI})
            if reply.get("ok") or error_code(reply) == "already_reacted":
                return self.reply(note.strip()) if note else None
            if error_code(reply) == "missing_scope":
                self.react = False
        return self.reply("Sent to {}.{}".format(name, note))

    def save_kept(self):
        if self.kept:
            self.save_state()

    def keep_thread(self, ts, channel, space, text, lent=False):
        """A message a thread reply may answer: one the listener posted for a space, or the person's own. lent: a
        thread another machine may keep, kept here only so the agent can answer in it. Written to state.json at the
        end of the pass (save_kept)."""
        threads = self.state["threads"]
        threads.pop(ts, None)
        threads[ts] = {"channel": channel, "space": space, "text": cut(one_line(text), QUOTE_MAX)}
        if lent:
            threads[ts]["lent"] = True
        for old in list(threads)[:-THREADS_KEPT]:
            del threads[old]
        self.kept = True

    def keep_post(self, ts, channel, space, thread, text):
        """An agent's message the person may react to; written to state.json at the end of the pass (save_kept)."""
        posts = self.state["posts"]
        posts.pop(ts, None)
        posts[ts] = {"channel": channel, "space": space, "thread": thread, "text": cut(one_line(text), QUOTE_SHORT)}
        for old in list(posts)[:-POSTS_KEPT]:
            del posts[old]
        self.kept = True

    def keep_handed(self, ts, channel, space, thread, body):
        """The person's message at ts as handed to space's agent: what an edit of it is checked and quoted against;
        written to state.json at the end of the pass (save_kept)."""
        handed = self.state["handed"]
        handed.pop(ts, None)
        handed[ts] = {"channel": channel, "space": space, "thread": thread, "text": cut(one_line(body), QUOTE_SHORT),
                      "sha": sha(body.strip())[:16]}
        for old in list(handed)[:-HANDED_KEPT]:
            del handed[old]
        self.kept = True

    def thread_root(self, owned=False):
        """The kept first message of the thread being answered, when it is in this conversation (owned: and not
        lent); else None."""
        r = self.state["threads"].get(self.thread) if self.thread else None
        return r if r and r["channel"] == self.here and not (owned and r.get("lent")) else None

    def linked(self):
        """{space: channel} in use: a channel another machine's roster also names is used by neither."""
        theirs = self.roster_channels()
        return {s: ch for s, ch in linked_channels(self.config, self.state.get("dm"))[0].items() if ch not in theirs}

    # -- two machines: rosters, the primary, who answers in the DM. A roster only silences or tells; it never
    # delivers, answers a card or pushes. --

    def others(self):
        """{machine: roster} of the other machines' rosters in use; {} on the socket transport."""
        return self.rosters if self.queue else {}

    def fresh(self, r):
        return self.rosters_at is not None and self.mono() - self.rosters_at <= FRESH and self.now() - r["modified"] <= FRESH

    def primary(self):
        """This machine answers what no machine owns: its name sorts first among itself and the fresh rosters."""
        return not self.queue or self.machine == min([self.machine] + [m for m, r in self.others().items() if self.fresh(r)])

    def roster_channels(self):
        """{channel: (machine, agent)} named by the other machines' rosters."""
        return {a["channel"]: (m, a["name"]) for m, r in sorted(self.others().items()) for a in r["agents"] if a["channel"]}

    def where(self, target):
        """The other machines whose roster has target as an agent's name or alias (any case), with that name."""
        low = target.lower()
        return [(m, a["name"]) for m, r in sorted(self.others().items()) for a in r["agents"]
                if low == a["name"].lower() or low in (x.lower() for x in a["aliases"])]

    def answers(self, text, rows):
        """With another machine's roster in use, whether this machine answers the person's DM message: True, False
        (another machine does, or no one), or the one reply that answers it."""
        word, words = first_word(text), text.split()
        if word in ("agents", "show") or (word == "cards" and len(words) == 1) \
                or (len(words) == 1 and words[0][0] in "cC" and isinstance(pa.card_word(words[0]), int)):
            return True  # each machine its own part
        target = None
        if word in ("card", "answer", "other", "link", "unlink", "cards") and len(words) > 1:
            target = words[1]
        elif word == "alias" and len(words) > 2:
            target = words[2]
        elif word not in WORDS and len(words) == 2 and TARGET.fullmatch(words[0]) and isinstance(pa.card_word(words[1]), int):
            target = words[0]  # <agent> <card>: its agent's machine
        elif word not in WORDS:
            m = re.match(r"([^\s:]*):(.*)\Z", text, re.S)
            target = m.group(1) if m else None
        named = target is not None and bool(TARGET.fullmatch(target))
        there = self.where(target) if named else []
        low = target.lower() if named else None
        here = named and (any(r["name"].lower() == low for r in rows) or low in (self.config.get("aliases") or {}))
        if self.thread and word not in WORDS and (here or not there):
            # Text in a thread is the keeper's unless it names an agent only another machine has. No machine sees
            # the other's threads, so one that does not keep it acts only on a name that only it has.
            return True if self.thread_root(owned=True) else here and not there
        if not named:
            return self.primary()
        if here and there:
            names = " and ".join(sorted({self.machine} | {m for m, _n in there}))
            return self.primary() and "{} is on {}: rename one or change an alias.".format(target, names)
        if here or not there:
            return here or self.primary()
        self.offline(there[0][1], there[0][0], self.here, self.event_ts)
        return False

    def offline(self, name, m, conv, ts, channel=None):
        """The person's message ts in conv, for name that only machine m holds: while m's roster is not fresh, the
        primary adds OFFLINE_EMOJI to it (each message), or, when it cannot, posts notice()'s text."""
        r = self.others().get(m)
        if r is None or self.fresh(r) or not self.primary():
            return
        self.scopes()
        if self.react and conv and parse_ts(ts) is not None:
            reply = self.call("reactions.add", {"channel": conv, "timestamp": ts, "name": OFFLINE_EMOJI})
            if reply.get("ok") or error_code(reply) == "already_reacted":
                return
            if error_code(reply) == "missing_scope":
                self.react = False
        self.notice(name, m, channel)

    def notice(self, name, m, channel=None):
        """The primary tells, once per NOTICE_EVERY for that machine and conversation, that m holds name and its
        roster is not fresh."""
        r = self.others().get(m)
        key, now = (m, channel or "dm"), self.mono()
        if r is None or self.fresh(r) or not self.primary() or now - self.noticed.get(key, now - NOTICE_EVERY) < NOTICE_EVERY:
            return
        self.noticed[key] = now
        self.reply("{} is on {}, not seen since {}. It gets this when {} is back; if that is more than 10 min from now, it "
                   "will tell you to resend.".format(name, m, shown_time(r["modified"], self.now()), m), channel)

    def status_words(self):
        """{space: status word of STATUS_WORDS}, read with the registry's hc calls at most every ROSTER_READ_EVERY s."""
        now = self.mono()
        if self.statuses_at is None or now - self.statuses_at >= ROSTER_READ_EVERY:
            self.statuses_at = now
            rows = self.rows()
            self.statuses = {r["space"]: "running" if r["status"] in ("idle", "working") else
                             r["status"] if r["status"] in STATUS_WORDS else "unknown" for r in rows}
            self.space_names = {r["space"]: r.get("spaceName") for r in rows if r.get("spaceName")}
            self.states = {r["space"]: "idle" if r["status"] == "done" else r["status"] for r in rows
                           if r["status"] in LIVE_STATES + ("done",)}  # hc's done: a finished turn, so idle
            self.workers = worker_counts(rows, hc_terminals())
        return self.statuses

    def section(self):
        """This machine's part of the Home tab, its open spaces only: {agents: [{name, aliases, channel, status, emoji,
        space[, spaceName, line]}], cards: [{agent, space, id, q, created, sha, opts, rank[, number, link, facts,
        seen12]}]}, rank its place in its space's order (pa.card_order), sorted by (rank, created); opts None when Home
        shows the card without option buttons; link: the permalink of the card's tracked message. A push card has opts
        only with its tracked message's seen and the facts that message shows."""
        aliases, words = self.config.get("aliases") or {}, self.status_words()
        linked = linked_channels(self.config, self.state.get("dm"))[0]
        agents, cards = [], []
        with self.lock:
            tracked_cards = {k: dict(v) for k, v in self.state["cards"].items()}
        for space, name, d in self.spaces():
            agents.append({"name": name, "aliases": sorted(a for a, s in aliases.items() if s == space),
                           "channel": linked.get(space), "status": words.get(space, "unknown"),
                           "emoji": self.agent_look(space, name), "space": space})
            if self.space_names.get(space):
                agents[-1]["spaceName"] = self.space_names[space]
            if agents[-1]["status"] in ("running", "done") and self.states.get(space):
                agents[-1]["state"] = self.states[space]
            if agents[-1]["status"] in ("running", "done", "blocked") and self.workers.get(space):
                agents[-1]["workers"] = dict(self.workers[space])
                if self.workers[space]["working"] and agents[-1].get("state"):  # an older reader shows it working too
                    agents[-1]["state"] = "working"
            if (self.state.get("lines") or {}).get(space):
                agents[-1]["line"] = self.state["lines"][space]
            rank = 0
            for e in pa_phone.open_cards(d):
                c = e["card"]
                if c is None:
                    continue
                options = self.options(c)
                created = pa.parse_stamp(c.get("created"))
                t = tracked_cards.get("{}/{}".format(space, e["id"])) or {}
                shown = bool(t.get("ts")) and not t.get("gone")
                seen = t.get("seen") if isinstance(t.get("seen"), str) and SHA12.fullmatch(t["seen"][:12]) else None
                bound = shown and seen and facts_ok(t.get("facts"))
                cards.append({"agent": name, "space": space, "id": e["id"], "q": one_line(str(c.get("question") or "").split("\n")[0])[:CARD_Q],
                              "created": created if is_number(created) else None, "sha": sha(e["text"])[:12],
                              "opts": None if e["why"] or pa.is_push(c) and not bound or not options
                              or len(options) > HOME_BUTTONS else [one_line(label)[:75] or "?" for label, _d in options],
                              "rank": rank, "whole": card_whole(c, e["why"], options)})
                rank += 1
                if pa.card_number_ok(e.get("number")):
                    cards[-1]["number"] = e["number"]
                if pa.is_push(c) and cards[-1]["opts"]:
                    cards[-1].update(facts=list(t["facts"]), seen12=seen[:12])
                link = self.permalink(t["ts"], t["channel"]) if shown else None
                if link:
                    cards[-1]["link"] = link
                rec = [i for i, (label, _d) in enumerate(options) if label == c.get("recommendation")]
                if cards[-1]["opts"] and rec:
                    cards[-1]["rec"] = rec[0]
        cards.sort(key=card_rank)
        return {"agents": agents, "cards": cards}

    def permalink(self, ts, channel):
        """The link to the message ts in channel, from chat.getPermalink once per ts (a failure: None, asked again
        PERMALINK_RETRY s later)."""
        link, at = self.permalinks.get(ts, (None, None))
        if at is None or link is None and self.mono() - at >= PERMALINK_RETRY:
            reply = self.api("chat.getPermalink", self.tokens["bot"], {"channel": channel, "message_ts": ts})  # a read: not paced as a post
            link = reply["permalink"] if reply.get("ok") and permalink_ok(reply.get("permalink")) else None
            self.permalinks.pop(ts, None)
            self.permalinks[ts] = (link, self.mono())
            for old in list(self.permalinks)[:-THREADS_KEPT]:
                del self.permalinks[old]
        return link

    def roster(self):
        """This machine's roster as (head, full, left): compact JSON texts of at most ROSTER_HEAD_MAX and ROSTER_MAX
        bytes, filled the same way, and how many agents the full text left out. A full text that fits the head is the
        head too, its parts with it (an older listener ignores them)."""
        sec, closed, gui = self.section(), read_closed(self.now()), self.gui()
        full = self.fill(sec, closed, gui, ROSTER_MAX, self.parts_from)
        self.parts_next = full[2]
        if len(full[0].encode("utf-8")) <= ROSTER_HEAD_MAX - 40:
            return full[0], full[0], full[1]
        return self.fill(sec, closed, gui, ROSTER_HEAD_MAX)[0], full[0], full[1]

    def gui(self):
        """The Herdr app's spaces where it runs on this machine (read_gui)."""
        return read_gui(self.now())

    def gui_cover(self):
        """{machine: {space id: the app's name or None}}: the spaces each machine's lists (this machine's
        gui-spaces.json, each other roster's gui) say the Herdr app has there. A list's "" key covers the machine
        that wrote it; another key, the one machine other than its writer whose spaces share an id with it (a key
        sharing ids with none or with two covers nothing). Lists in machine name order: a name from the first that
        gives one."""
        mine = self.machine if self.queue else self.config.get("host") or "?"
        others = self.others()
        known = {mine: {s for s, _n, _d in self.spaces()}}
        known.update({m: {a["space"] for a in r["agents"] if a.get("space")} for m, r in others.items()})
        lists = sorted([(mine, self.gui())] + [(m, r.get("gui") or {}) for m, r in others.items()], key=lambda x: x[0])
        cover = {}
        for writer, gui in lists:
            for key, entries in gui.items():
                ids = {e["id"] for e in entries}
                hits = [writer] if key == "" else [m for m, k in known.items() if m != writer and k & ids]
                if len(hits) != 1:
                    continue
                c = cover.setdefault(hits[0], {})
                for e in entries:
                    if c.get(e["id"]) is None:
                        c[e["id"]] = e.get("name")
        return cover

    def fill(self, sec, closed, gui, cap, parts_from=None):
        """The roster as compact JSON text of at most cap bytes, how many agents did not fit, and where the next
        window of parts starts (None: no part in it): its blocked agents, then the other live ones, then the rest,
        while they fit (agentsLeft: how many did not, which Home names), then its cards by (rank, created) while they
        fit (cardsLeft), then the app's spaces (gui) whole when they fit. With parts_from, each card's whole text goes
        in parts (its card says how many: of), the cards and gui leave room for one, and the window from parts_from
        follows: one part, then each agent's status line, then more parts, all while they fit."""
        r, left = {"v": 1, "machine": self.machine, "host": self.config["host"], "agents": [], "home": 1, "cards": [],
                   "cardsLeft": 0, "agentsLeft": 0, "closed": closed, "code": self.code_sha}, 0
        room = 0 if parts_from is None else PART_ROOM

        def over(keep=0):  # 8 bytes kept for the counts written after the loops, 32 for the put's at (stamped)
            return len(json.dumps(r, sort_keys=True, separators=(",", ":")).encode("utf-8")) > cap - 40 - keep
        lines = []  # (agent entry, its status line) added after the first part, while they fit
        for a in sorted(sec["agents"], key=lambda a: (a["status"] != "blocked" and not (a.get("workers") or {}).get(
                "blocked"), a["status"] not in LIVE_WORDS)):
            r["agents"].append({k: v for k, v in a.items() if k != "line"})
            if over():
                r["agents"].pop()
                left += 1
                r["agentsLeft"] += 1
            elif a.get("line"):
                lines.append((r["agents"][-1], a["line"]))
        names = {a["name"] for a in r["agents"]}
        pending, cache = [], {}
        for c in sorted(sec["cards"], key=card_rank):
            entry, ps = {k: v for k, v in c.items() if k != "whole"}, []
            if parts_from is not None and c.get("whole"):
                text = json.dumps(c["whole"], sort_keys=True, separators=(",", ":"))
                key = sha(text)
                ps = cache[key] = self.whole_cache.get(key) or whole_parts(text)
                if len(ps) <= PARTS_MAX:
                    entry["of"] = len(ps)
            r["cards"].append(entry)
            if c["agent"] not in names or over(room):
                r["cards"].pop()
                r["cardsLeft"] += 1
            elif "of" in entry:
                pending += [{"card": entry["id"], "sha": entry["sha"], "n": n, "of": len(ps), "text": p}
                            for n, p in enumerate(ps)]
        if parts_from is not None:
            self.whole_cache = cache
        if gui:
            r["gui"] = gui
            if over(room if pending else 0):
                del r["gui"]
        nxt, tried = None, 0

        def add_parts(most):  # the window: pending parts in turn from parts_from, while they fit
            nonlocal nxt, tried
            while tried < len(pending) and most:
                i = (parts_from + tried) % len(pending)
                r.setdefault("parts", []).append(pending[i])
                if over():
                    r["parts"].pop()
                    tried = len(pending)
                else:
                    nxt, tried, most = (i + 1) % len(pending), tried + 1, most - 1
        add_parts(1)  # always fits: the cards and gui left room for it
        for entry, line in lines:
            entry["line"] = line
            if over():
                del entry["line"]
        add_parts(len(pending))
        if r.get("parts") == []:
            del r["parts"]
        return json.dumps(r, sort_keys=True, separators=(",", ":")), left, nxt

    def roster_due(self):
        """Every SCAN_EVERY s on the queue transport: this machine's roster written when it changed (failed: tried
        again after ROSTER_READ_EVERY) or ROSTER_WRITE_EVERY after the last write; every roster read each
        ROSTER_READ_EVERY. A read that fails keeps the last copy, which stops being fresh FRESH after it was read."""
        now = self.mono()
        if not self.queue or self.roster_check_at is not None and now - self.roster_check_at < SCAN_EVERY:
            return
        self.roster_check_at = now
        if self.parts_put_at is not None and now - self.parts_put_at >= PART_EVERY:
            self.parts_from, self.parts_put_at = self.parts_next or 0, None
        head, full, left = self.roster()
        self.status["rosterLeftOut"] = left or None
        age = None if self.roster_write_at is None else now - self.roster_write_at
        if age is None or age >= ROSTER_WRITE_EVERY or (head, full) != self.roster_sent and age >= (
                ROSTER_READ_EVERY if self.status["rosterError"] else ROSTER_STATE_EVERY
                if self.roster_sent and stateless(head, full) == stateless(*self.roster_sent) else 0):
            self.roster_write_at = now
            try:
                at = round(self.now(), 3)  # stamped after the change check above, so it never forces a put
                got = self.ask("roster-put", roster=stamp(head, at), **({"full": stamp(full, at)} if full != head else {}))
                code = got.get("fullError")
                self.roster_sent, self.status["rosterError"] = (head, full), None
                if self.parts_next is not None and self.parts_put_at is None:
                    self.parts_put_at = now
                self.status["rosterFull"] = None if code is None else \
                    code if isinstance(code, str) and CODE.fullmatch(code) else "failed"
            except QueueFailed as e:
                self.status["rosterError"] = e.code
        if self.roster_read_at is None or now - self.roster_read_at >= ROSTER_READ_EVERY:
            self.roster_read_at = now
            try:
                self.read_rosters(roster_list_reply(self.ask("roster-list")))
            except QueueFailed as e:
                self.status["rosterError"] = e.code
        self.status.update(primary=self.primary(), rosterClash=self.roster_clash, rosters=[
            {"machine": m, "host": r["host"], "modified": r["modified"], "code": r.get("code")}
            for m, r in sorted(self.others().items())])

    def read_rosters(self, entries):
        rosters, clash, now = {}, None, self.now()
        for e in entries:
            r = roster_of(e, now)
            if r is None:
                log("roster-ignored")
            elif r["machine"] != self.machine:
                rosters[r["machine"]] = r
            elif r["host"] != self.config["host"]:
                clash = r["host"]
        self.join_parts(rosters)
        self.rosters, self.roster_clash, self.rosters_at = rosters, clash, self.mono()
        self.forget_closed([x for r in rosters.values() for x in r["closed"]])

    def join_parts(self, rosters):
        """Each roster's parts kept with those read before, for its cards sent in parts (by id and sha: a changed card
        starts again), at most PARTS_KEPT characters in all, joined whole texts included. A card whose parts are all
        here gets its whole text; one whose parts pass that bound or do not join into a whole text is marked unread."""
        def held(v):
            return v.get("size", 0) + sum(len(t) for t in v.get("got", {}).values())
        kept, size = {}, 0
        for m, r in sorted(rosters.items()):
            cards = {(c["id"], c["sha"]): c for c in r["cards"] if c.get("of")}
            mine = kept[m] = {k: v for k, v in self.parts.get(m, {}).items() if k in cards}
            size += sum(held(v) for v in mine.values())
            for p in r["parts"]:
                key = (p["card"], p["sha"])
                if key not in cards or p["of"] != cards[key]["of"]:
                    continue
                got = mine.setdefault(key, {"of": p["of"], "got": {}})
                if "got" not in got or p["of"] != got["of"] or p["n"] in got["got"]:
                    continue
                if size + len(p["text"]) > PARTS_KEPT:
                    size -= held(got)
                    mine[key] = {"unread": True}
                    continue
                got["got"][p["n"]] = p["text"]
                size += len(p["text"])
                if len(got["got"]) == got["of"]:
                    text = "".join(got["got"][n] for n in range(got["of"]))
                    w = parse_json(text)
                    mine[key] = {"whole": w, "size": len(text)} if whole_ok(w) else {"unread": True}
                    size -= 0 if whole_ok(w) else len(text)
            for key, v in mine.items():
                if "whole" in v:
                    cards[key]["whole"] = v["whole"]
                elif v.get("unread"):
                    cards[key]["unread"] = True
        self.parts = kept

    def forget_closed(self, closed):
        """The one write a roster makes here: marks closed this machine's own open registry entries of spaces another
        machine's roster names as closed in the Herdr app (closed: [{id, at}], at in UTC epoch milliseconds) after the
        entry last opened (its opened, from pa-space open or a Project Agent's start; an entry without one: any close),
        with pa.set_closed, under the registry lock, as pa-space close; nothing else is touched. A reopen here
        outlasts every close before it."""
        newest = {}
        for c in closed:
            newest[c["id"]] = max(c["at"], newest.get(c["id"], c["at"]))
        reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json"))
        listed = reg.get("agents") if isinstance(reg, dict) and isinstance(reg.get("agents"), list) else []
        for a in listed:
            if not isinstance(a, dict) or a.get("closed") or a.get("space") not in newest:
                continue
            opened = pa.parse_time(a["opened"]) if isinstance(a.get("opened"), str) else None
            if opened is None or newest[a["space"]] > opened * 1000:
                pa.set_closed(a["space"], True)
                log("space-closed", a["space"])

    # -- the Home tab: one section per machine, published by the primary --

    def home_view(self):
        """The Home tab's blocks: one section per machine (the look file's order, else this machine first, then by
        label), each built from that machine's own section() or roster: its header (💤 when offline; "✋ <n> need
        you", its blocked agents and open cards, when any) with its Refresh wherever the roster has home: 1 (an
        offline machine's too), then a row for each open space of the
        machine's registry, whatever its status, under the Herdr app's name of the space when its terminal carries
        one, with ✋ when its agent is blocked (💤 and "machine offline" on an offline machine) and its status line
        only while it is live; right under a row, its status line and buttons, then that space's open cards, in its agent's order (card_rank),
        unless the state's folded list holds the space (a row with cards has its Hide/Show button). Few buttons (a phone shows
        each on its own line): a row's Open channel where it has one, and Start thread where its machine's code knows
        it (a roster with a code), else a line saying how to write to it in the DM (on a row with no Project Agent,
        only the publishing machine's own); a card's options, Other… and Open thread (its
        message's link; Post card when there is none) only where the machine is fresh and its roster has home: 1, a
        push card's options only with the facts they are bound to, shown under its question (none when the facts do not
        fit its section); each card shown once; a divider before each row, each card and each machine but the first;
        every section expanded (status lines too, in sections, split where long);
        every text escaped or plain_text; at most HOME_BLOCKS blocks and HOME_BYTES of JSON, blocked rows and cards
        kept first, then the other rows; no time but written ones (no now). A machine the Herdr app's lists cover
        (gui_cover) shows only the app's spaces, under the app's names, with a row and that line for each
        space it has there with no registry entry; its other rows and their cards are left out."""
        mine = self.machine if self.queue else self.config.get("host") or "?"
        sec = self.section()
        parts = [(mine, sec["agents"], sec["cards"], 0, None, True, True, True, 0, True)]
        for m, r in self.others().items():
            fresh = self.fresh(r)
            note = None if fresh else "offline, last check-in " + full_time(r["modified"])
            if fresh and not r["home"]:
                note = "update this machine for buttons"
            parts.append((m, r["agents"], r["cards"], r["cardsLeft"], note, fresh, fresh and r["home"], r["home"],
                          r.get("agentsLeft", 0), r.get("code") is not None))
        cover = self.gui_cover()
        for k, p in enumerate(parts):
            ids = cover.get(p[0])
            if ids is not None:  # the Herdr app's spaces there: only those, by its names, and the ones with no agent
                agents = [dict(a, **({"spaceName": ids[a["space"]]} if ids.get(a.get("space")) else {}))
                          for a in p[1] if a.get("space") in ids or not a.get("space")]
                names, have = {a["name"] for a in agents}, {a.get("space") for a in p[1]}
                cards = [c for c in p[2] if (c["space"] in ids if c.get("space") else c["agent"] in names)]
                agents += [{"name": ids[s] or s, "aliases": [], "channel": None, "status": NO_AGENT, "emoji": None,
                            "space": s} for s in ids if s not in have]
                parts[k] = (p[0], agents, cards) + p[3:]
        order = self.look().get("order") or []
        parts.sort(key=lambda p: (order.index(p[0]) if p[0] in order else len(order), p[0] != mine,
                                  self.machine_label(p[0]), p[0]))
        n = [0]
        team = self.config.get("team")

        def block_id():
            n[0] += 1
            return "h{}".format(n[0])

        def button(aid, text, value=None, url=None):
            b = {"type": "button", "action_id": aid, "text": {"type": "plain_text", "text": text}}
            if value is not None:
                b["value"] = value
            if url:
                b["url"] = url
            return b

        def card_unit(token, c, live, new):
            text = escape("{} \u00b7 {} \u00b7 {}".format(card_head(c), c["agent"], full_time(c["created"])))
            facts = unfence(escape("\n" + "\n".join(c["facts"]))) if c.get("opts") and c.get("facts") else ""
            if c.get("whole"):
                body = whole_text(c["whole"]) + facts
            else:  # another machine's card whose parts are still coming, or whose whole text will not come
                why = ": the whole card could not be read here" if c.get("unread") else \
                    " so far: the whole card comes with its machine's next rosters" if c.get("of") else \
                    ": its machine does not send the whole card"
                body = md_to_mrkdwn(pa_phone.clean(c["q"])) + facts + (
                    escape("\nRecommended: " + c["opts"][c["rec"]]) if "rec" in c else "") + escape(
                    "\n(only its first line{})".format(why))
            unit = [{"type": "divider"}] + [{"type": "section", "block_id": block_id(), "expand": True, "text": {
                "type": "mrkdwn", "text": p}} for p in split_text(text + "\n" + body)]
            who = card_target(c)
            if live and who:
                value = "{}:{}:{}:{}".format(token, who, c["id"], c["sha"])
                bound = value + ":" + c["seen12"] if c.get("facts") and c.get("seen12") else value
                buttons = [dict(button("home-opt-{}".format(i), cut(one_line(label), 72), bound),
                                **({"style": "primary"} if c.get("rec") == i else {}))
                           for i, label in enumerate(c["opts"] or [])]
                if c["opts"]:
                    buttons.append(button("home-other", "Other\u2026", value))
                if c.get("link"):
                    buttons.append(button("home-card-open", "Open thread", url=c["link"]))
                elif new and SPACE_ID.fullmatch(who):
                    buttons.append(button("home-card-post", "Post card", value))
                if buttons:
                    unit.append({"type": "actions", "block_id": block_id(), "elements": buttons})
            return unit

        def agent_text(a, *words):
            name = a["name"] if a.get("spaceName") in (None, a["name"]) else "{} \u00b7 {}".format(a["spaceName"], a["name"])
            return "{}*{}* \u00b7 {}".format(a["emoji"] + " " if a.get("emoji") else "", escape(name),
                                             " \u00b7 ".join(escape(w) for w in words))

        def status_block(a):
            line = a.get("line")
            if not line:
                return []
            text = " \u00b7 ".join(["Status " + full_time(line["at"])] + ([line["task"]] if line["task"] else []) + [line["text"]])
            # sections, not context: only a section's expand promises its whole text is shown
            return [{"type": "section", "expand": True, "text": {"type": "mrkdwn", "text": p}} for p in split_text(escape(text))]

        def titled(text, value, what, bid=None, accessory=None):
            b = {"type": "section", "block_id": bid or block_id(), "expand": True, "text": {"type": "mrkdwn", "text": text}}
            if value:
                b["accessory"] = button("home-refresh", "\U0001f504 Refresh " + what, value)
            elif accessory:
                b["accessory"] = accessory
            return b
        folded = set(self.state.get("folded") or ())
        shown_folds = []  # (a shown space's row title, its card units): its Hide counts the units the budget keeps
        # units: (kept first: 0 a blocked row or a card, 1 another row, 2 a count; index in fixed; blocks; drawn
        # position in its section; what: agent, card, tail (a row's status and Message, shown only with its row) or note)
        fixed, units, tails = [], [], {}
        for m, agent_list, card_list, left, note, fresh, live, rows, more, new in parts:
            token = m if self.queue else "-"
            need = sum(a.get("status") == "blocked" or bool((a.get("workers") or {}).get("blocked"))
                       for a in agent_list) + len(card_list) + left
            head = [titled("*{}*".format(escape(cut(("\U0001f4a4 " if not fresh else "") + self.machine_label(m) + (
                " \u00b7 \u270b {} need you".format(need) if need else ""), 140))), rows and "{}:needs".format(token),
                "machine", "m{}".format(len(fixed)))]
            if note:
                head.append({"type": "context", "elements": [{"type": "mrkdwn", "text": escape(note)}]})
            fixed.append(([{"type": "divider"}] if fixed else []) + head)
            i, placed = len(fixed) - 1, set()
            for j, a in enumerate(agent_list):
                status = a.get("status") or "unknown"
                # the roster's "running" and "done" stay for older readers; Home names the live state instead
                workers = a.get("workers") or {}
                word = "\U0001f4a4 blocked \u00b7 machine offline" if not fresh and (
                    status == "blocked" or workers.get("blocked")) else \
                    "\u270b blocked \u00b7 waiting on you" if status == "blocked" else \
                    "\u270b blocked \u00b7 " + worker_words(workers["blocked"], "waiting on you") if workers.get("blocked") else \
                    a.get("state") if status in ("running", "done") and a.get("state") in LIVE_STATES else \
                    "live" if status in ("running", "done") else "no Project Agent" if status == NO_AGENT else status
                if workers.get("working"):
                    word += " \u00b7 " + worker_words(workers["working"], "working")
                value = "{}:{}".format(token, a["space"]) if rows and isinstance(a.get("space"), str) \
                    and SPACE_ID.fullmatch(a["space"]) else None
                mine_cards = [c for c in card_list if id(c) not in placed and (
                    c.get("space") == a.get("space") if c.get("space") else c["agent"] == a["name"])]
                space = a.get("space") if isinstance(a.get("space"), str) and SPACE_ID.fullmatch(a["space"]) else None
                hide = space in folded
                fold = button("home-fold", "{} {} card{}".format("Show" if hide else "Hide", len(mine_cards), "s" * (
                    len(mine_cards) != 1)), "{}:{}".format(space, "show" if hide else "hide")) if space and mine_cards else None
                # no Refresh on a row: the machine's Refresh reads every row
                unit = [{"type": "divider"}, titled(agent_text(a, word), None, "space", accessory=fold)]
                url = channel_link(a.get("channel"), team, self.home_native) if status != NO_AGENT else None
                elements = [button("home-chan", "Open channel", url=url)] if url else []
                if value and new and status != NO_AGENT:
                    elements.append(button("home-start", "Start thread", value))
                # a space with no Project Agent waits only on the machine that relays its DM: this one's own
                hint = [] if elements or status == NO_AGENT and m != mine else [{"type": "context", "elements": [{
                    "type": "mrkdwn", "text": escape(
                    "In the DM write `{}: <text>`".format(a["name"]))}]}]
                tail = status_block(a) + hint + (
                    [{"type": "actions", "block_id": block_id(), "elements": elements}] if elements else [])
                rank = 0 if status == "blocked" or workers.get("blocked") else 1
                units.append((rank, i, unit, (j, 0), "agent"))
                if tail:
                    units.append((rank, i, tail, (j, 1), "tail"))
                    tails[id(units[-1])] = id(units[-2])
                mine_units = []
                for k, c in enumerate(sorted(mine_cards, key=card_rank)):
                    placed.add(id(c))
                    if not hide:
                        units.append((0, i, card_unit(token, c, live, new), (j, k + 2), "card"))
                        mine_units.append(units[-1])
                if fold and not hide:
                    shown_folds.append((unit[1], mine_units))
            j = len(agent_list)
            for k, c in enumerate(c for c in card_list if id(c) not in placed):
                units.append((0, i, card_unit(token, c, live, new), (j, k), "card"))
            if more:
                units.append((2, i, [{"type": "context", "elements": [{"type": "mrkdwn", "text": escape(
                    "{} more on {} not shown".format(more, cut(self.machine_label(m), 60)))}]}], (j + 1, 0), "note"))
            if left:
                units.append((2, i, [{"type": "context", "elements": [{"type": "mrkdwn", "text": escape(
                    "and {} more cards: send `cards` in the DM".format(left))}]}], (j + 1, 1), "note"))
        dm = dm_link(None, team, self.home_native, self.state.get("app"))
        top = [{"type": "actions", "block_id": block_id(), "elements": [button("home-open-dm", "Open DM", url=dm)]}] \
            if dm else []
        order = sorted(units, key=lambda u: u[0])  # stable: each rank keeps the sections' order
        room = HOME_BLOCKS - len(top) - sum(len(h) for h in fixed)
        if sum(len(u[2]) for u in order) > room:
            room -= 1  # the line that says how many are not shown
        kept = []
        for u in order:
            if len(u[2]) <= room:
                room -= len(u[2])
                kept.append(u)
        size = len(json.dumps({"type": "home", "blocks": top + [b for h in fixed for b in h]})) + sum(
            len(json.dumps(b)) + 2 for u in kept for b in u[2])
        while kept and size > HOME_BYTES:
            size -= sum(len(json.dumps(b)) + 2 for b in kept.pop()[2])
        ids = {id(u) for u in kept}
        kept = [u for u in kept if u[4] != "tail" or tails[id(u)] in ids]
        cut_agents = len([u for u in order if u[4] == "agent" and id(u) not in ids])
        cut_cards = len([u for u in order if u[4] == "card" and id(u) not in ids])
        for title, mine_units in shown_folds:  # only shortens a block, so the budget above still holds
            n = len([u for u in mine_units if id(u) in ids])
            if n:
                title["accessory"]["text"]["text"] = "Hide {} card{}".format(n, "s" * (n != 1))
            else:
                del title["accessory"]
        blocks = list(top)
        for i, head in enumerate(fixed):
            blocks += head
            for u in sorted((u for u in kept if u[1] == i), key=lambda u: u[3]):
                blocks += u[2]
        if cut_agents or cut_cards:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "{} more not shown: send {}`cards` in the DM".format(
                cut_agents + cut_cards, "`agents all` or " if cut_agents else "")}]})
        return blocks

    def home_due(self, force=False):
        """The primary publishes the Home view to the person: at once when forced (the tab was opened), else every
        SCAN_EVERY s when it differs from the last published, once the tab was opened at least once; a failure waits
        HOME_RETRY s."""
        now = self.mono()
        if force:
            self.statuses_at = None
        if not force and (not self.state.get("home") or self.home_check_at is not None and now - self.home_check_at < SCAN_EVERY):
            return
        self.home_check_at = now
        if not self.primary() or self.home_failed_at is not None and now - self.home_failed_at < HOME_RETRY:
            return
        view = {"type": "home", "blocks": self.home_view()}
        text = json.dumps(view, sort_keys=True)
        if text == self.home_sent and not force:
            return
        reply = self.call("views.publish", {"user_id": self.config["user"], "view": view})
        if not reply.get("ok") and self.home_native and error_code(reply) in ("invalid_blocks", "invalid_arguments") \
                and "slack://" in text:  # the button url's scheme refused: the web link from then on
            self.home_native = False
            log("home-native-refused", error_code(reply))
            view = {"type": "home", "blocks": self.home_view()}
            text = json.dumps(view, sort_keys=True)
            reply = self.call("views.publish", {"user_id": self.config["user"], "view": view})
        if reply.get("ok"):
            self.home_sent, self.home_failed_at = text, None
        else:
            self.home_failed_at = self.mono()

    def home_opened(self, event_id, ev, app_id):
        """app_home_opened from the person: a DM channel and the app id saved when none is (silently, on every
        machine); the Home tab marked opened and, on the primary, published at once."""
        if ev.get("user") != self.config["user"]:
            return self.drop("sender")
        channel = ev.get("channel")
        if not self.state.get("dm") and isinstance(channel, str) and DM_ID.fullmatch(channel):
            self.state["dm"] = channel
        if not self.state.get("app") and is_app_id(app_id):
            self.state["app"] = app_id
        if ev.get("tab") == "home":
            self.state["home"] = True
        self.remember(event_id, None)
        if ev.get("tab") == "home":
            self.home_due(force=True)

    # -- envelopes and events --

    def drop(self, why):
        log("dropped", why)

    def handle_item(self, item):
        """A queued envelope, or the reader thread's ("tell", conversation, text) or ("fill", New thread form token)."""
        self.here = self.thread = self.files = None
        if isinstance(item, tuple) and item[0] == "fill":
            return self.fill_new(item[1])
        if isinstance(item, tuple):
            return self.reply(item[2], item[1])
        return self.handle_envelope(item)

    def fill_new(self, token):
        """The New thread form's placeholder replaced by the picker, found by its external_id."""
        view = pa_slack_ws.new_view(token, self.pick_options(), int(self.now()))
        reply = self.call("views.update", {"external_id": token, "view": view})
        if not reply.get("ok"):
            self.reply("Could not fill the New thread form ({}); close it and send `new`.".format(error_code(reply)))

    def handle_envelope(self, env):
        kind = env.get("type") if isinstance(env, dict) else None
        if kind == "hello":
            n = env.get("num_connections")
            if isinstance(n, int) and n > 1 and not self.warned_split:
                self.warned_split = True
                self.reply("Another listener is connected to this app; events are split between them.")
            return
        if kind == "interactive":
            return self.interactive(env.get("payload"))
        if kind != "events_api":
            return self.drop("envelope " + str(kind)[:40])
        p = env.get("payload")
        if not isinstance(p, dict) or p.get("type") != "event_callback":
            return self.drop("payload")
        if p.get("team_id") != self.config.get("team") or p.get("enterprise_id") != self.config.get("enterprise"):
            return self.drop("workspace")
        event_id, ev = p.get("event_id"), p.get("event")
        if not isinstance(event_id, str) or not event_id or event_id in self.seen:
            return self.drop("event id")
        if isinstance(ev, dict) and ev.get("type") == "app_home_opened":
            return self.home_opened(event_id, ev, p.get("api_app_id"))
        if isinstance(ev, dict) and ev.get("type") in ("reaction_added", "reaction_removed"):
            return self.reaction(event_id, ev)
        if isinstance(ev, dict) and ev.get("type") == "message" and ev.get("subtype") == "message_changed":
            return self.edit(event_id, ev)
        if isinstance(ev, dict) and ev.get("type") == "app_mention":  # a mention counts only in a channel linked here
            ev = dict(ev, type="message", channel_type="group")
        if not isinstance(ev, dict) or ev.get("type") != "message":
            return self.drop("not a message")
        channel, dm, space = ev.get("channel"), self.state.get("dm"), None
        if ev.get("channel_type") == "im":
            here = channel == dm if dm else isinstance(channel, str) and DM_ID.fullmatch(channel) is not None
        elif ev.get("channel_type") in ("group", "channel"):  # a private (group) or public (channel) channel linked here
            space = next((s for s, ch in self.linked().items() if ch == channel), None)
            here = space is not None
        else:
            return self.drop("conversation")
        by_bot = any(k in ev for k in ("bot_id", "bot_profile", "app_id", "hidden"))
        if "subtype" in ev and ev.get("subtype") != "file_share":  # a file_share is a plain message with files
            return self.drop("subtype")
        if by_bot or ev.get("user") != self.config["user"] or not isinstance(ev.get("text"), str):
            return self.drop("sender")
        if not here:
            theirs = self.roster_channels().get(channel) if ev.get("channel_type") != "im" else None
            if theirs and channel not in (self.config.get("channels") or {}).values():
                self.offline(theirs[1], theirs[0], channel, ev.get("ts"), channel)
            return self.drop("sender")
        ts, high = parse_ts(ev.get("ts")), self.state["highWater"].get(channel, 0.0)
        # One message can come twice (message and app_mention, different event ids): handed once.
        key = "{}/{}".format(channel, ev["ts"]) if ts is not None else None
        if key in self.seen:
            return self.drop("same message")
        if ts is not None and ts < high:
            self.remember(event_id, None)
            if space is None and not self.primary():
                return None
            return self.reply("Not acted on: your message sent {} arrived after a later message; send it again.".format(
                shown_time(ts, self.now())), channel)
        if ts is None or ts <= high:
            return self.drop("replay")
        new_dm = space is None and not dm
        if new_dm:
            self.state["dm"] = channel
        self.remember(event_id, ts, channel, key)
        self.status["lastEvent"] = pa.now()
        if new_dm and self.primary():
            self.reply("This DM is {} (saved).".format(channel))
        thread = ev.get("thread_ts")  # a reply in a thread names the thread's first message, not itself
        self.answering, self.here, self.event_ts = True, channel, ev["ts"]
        self.thread = thread if parse_ts(thread) is not None and thread != ev["ts"] else None
        self.files = ev.get("files") if "files" in ev else None
        if space is None:
            self.message(ev, ts)
        else:
            self.channel_message(space, ev, ts)
        self.answering, self.here, self.thread, self.files = False, None, None, None
        self.save_kept()

    def remember(self, event_id, ts, conversation=None, key=None):
        self.state["seen"] = (self.state["seen"] + ([event_id] if event_id else []) + ([key] if key else []))[-SEEN_KEPT:]
        self.seen = set(self.state["seen"])
        if ts is not None:
            self.state["highWater"][conversation] = ts
        self.save_state()

    def message(self, ev, ts):
        now = self.now()
        if self.others():
            said = self.answers(render(link_ids(ev["text"])), self.rows())
            if said is not True:
                return self.reply(said) if said else None
        if ev.get("attachments") and not unfurls_only(ev["attachments"]):
            return self.reply("Files are not relayed.")
        text = render(link_ids(ev["text"]))
        why = self.message_refusal(text)
        if why:
            return self.reply("Not delivered: {}.".format(why))
        if now - ts > RELAY_AGE:
            return self.reply("Not delivered (sent {}, older than 10 min): resend it.".format(shown_time(ts, now)))
        self.dispatch(text, ts, now)

    def message_refusal(self, text):
        """text_refusal of the person's text; a blank one may come with files."""
        why = text_refusal(text)
        return None if why == "it is empty" and self.files is not None else why

    def channel_message(self, space, ev, ts):
        """A message in a linked channel: all of it to that space's agent, acknowledged on the message itself (ack)
        or answered with why not."""
        now = self.now()
        if ev.get("attachments") and not unfurls_only(ev["attachments"]):
            return self.reply("Files are not relayed.")
        text = render(self.unmention(ev["text"]))
        why = self.message_refusal(text)
        if why:
            return self.reply("Not delivered: {}.".format(why))
        if now - ts > RELAY_AGE:
            return self.reply("Not delivered (sent {}, older than 10 min): resend it.".format(shown_time(ts, now)))
        row = next((r for r in self.rows() if r["space"] == space), None)
        why = self.hand(row, text, ts, now) if row else "Not sent: this channel's agent is not on this machine."
        return self.reply(why) if why else self.ack(row["name"], text)

    def card_words(self, text):
        """A DM message naming a card by its number alone, as the command it stands for: `c12` is show me c12, and
        `<agent> <card>` (a number form, the agent resolving here) is card <agent> <card>; else None."""
        words = text.split()
        if len(words) == 1 and words[0][0] in "cC" and isinstance(pa.card_word(words[0]), int):
            return ["show", "me", words[0]]
        if len(words) == 2 and first_word(text) not in WORDS and isinstance(pa.card_word(words[1]), int) \
                and self.resolve(words[0], self.rows())[0] is not None:
            return ["card"] + words
        return None

    def dispatch(self, text, ts, now):
        word, words = first_word(text), text.split()
        shortcut = None if word in WORDS else self.card_words(text)
        if shortcut:
            word, words = shortcut[0], shortcut
        if word in WORDS and self.files and self.primary():
            self.reply("Not relayed: {}: files go only with a message to an agent.".format(file_labels(self.files)))
        if word in CARD_WORDS and now - ts > CARD_AGE:
            if word == "show" and not self.primary():
                return None  # every machine reads show; one says it is too old
            return self.reply("Not acted on (sent {}, older than 2 min): send it again.".format(shown_time(ts, now)))
        if word == "show":
            return self.cmd_show(words)
        if word == "help":
            return self.reply(HELP)
        if word == "agents":
            return self.cmd_agents(len(words) > 1 and first_word(words[1]) == "all")
        if word == "cards":
            return self.cmd_cards(words[1:])
        if word == "card":
            return self.cmd_card(words[1:])
        if word == "answer":
            return self.cmd_answer(text)
        if word == "other":
            return self.cmd_other(text)
        if word == "alias":
            return self.cmd_alias(words[1:])
        if word == "link":
            return self.cmd_link(words[1:])
        if word == "unlink":
            return self.cmd_unlink(words[1:])
        if word == "new" and len(words) == 1:
            return self.cmd_new()
        root = self.thread_root(owned=bool(self.others()))
        if root:  # a reply to a message of a space's: all of it to that space's agent
            row = next((r for r in self.rows() if r["space"] == root["space"]), None)
            body = text.strip()
            why = self.hand(row, body, ts, now) if row else "Not sent: this thread's agent is not on this machine."
            return self.reply(why) if why else self.ack(row["name"], body)
        return self.relay(text, ts, now)

    # -- agents and targets --

    def rows(self):
        return pa_phone.agents()

    def agent_list(self, rows):
        """The running agents, with their aliases: the hint after a refusal."""
        aliases = self.config.get("aliases") or {}
        out = []
        for r in rows:
            if running(r):
                mine = sorted(a for a, s in aliases.items() if s == r["space"])
                out.append(r["name"] + (" ({})".format(", ".join(mine)) if mine else ""))
        theirs = ["; on {}: {}".format(m, ", ".join(a["name"] for a in r["agents"]))
                  for m, r in sorted(self.others().items()) if r["agents"]]
        return (", ".join(out) or "none running") + "".join(theirs)

    def resolve(self, target, rows):
        """(row, why): the one agent whose registry name or saved alias is target (any case)."""
        if not isinstance(target, str) or not TARGET.fullmatch(target):
            return None, "{} is not an agent name".format(target[:80] if isinstance(target, str) else "")
        low = target.lower()
        spaces = {r["space"] for r in rows if r["name"].lower() == low}
        alias = (self.config.get("aliases") or {}).get(low)
        if isinstance(alias, str):
            spaces.add(alias)
        found = [r for r in rows if r["space"] in spaces]
        if len(found) == 1 and len(spaces) == 1:
            return found[0], None
        return None, ("{} names more than one agent".format(target) if len(found) > 1 else "no agent is named {}".format(target))

    def cmd_agents(self, every):
        rows = self.rows()
        aliases = self.config.get("aliases") or {}
        mine_linked, twice = linked_channels(self.config, self.state.get("dm"))
        linked, lines = self.linked(), []
        for r in rows if every else [r for r in rows if running(r)]:
            mine = sorted(a for a, s in aliases.items() if s == r["space"])
            lines.append(escape("{}{}: {}, {} open card{}".format(
                r["name"], " ({})".format(", ".join(mine)) if mine else "", r["status"], len(r["cards"]),
                "" if len(r["cards"]) == 1 else "s")) + (", channel <#{}>".format(linked[r["space"]]) if r["space"] in linked else ""))
        lines = lines or ["No Project Agents on this machine." if not rows else "No running agents. agents all lists every one."]
        # The only markup posted: a mention of a channel id linked_channels admitted (CHANNEL_ID); the rest is escaped.
        lines += ["channel <#{}> is linked to two agents: unlink one".format(ch) for ch in twice]
        if self.others():
            theirs = self.roster_channels()
            lines = [self.machine + ":"] + lines + [  # machine names are MACHINE's letters, digits and -
                "channel <#{}> is linked on {} and {}: unlink one".format(ch, *sorted([self.machine, theirs[ch][0]]))
                for ch in sorted(set(mine_linked.values()) & set(theirs))]
            if self.primary():
                lines += [escape("{}: not seen since {}; its agents answer when it is back.".format(
                    m, shown_time(r["modified"], self.now()))) for m, r in sorted(self.others().items()) if not self.fresh(r)]
        if self.roster_clash:
            lines.append(escape("{} also writes roster {}".format(self.roster_clash, self.machine)))
        if not rows and len(lines) == 1:
            return self.reply(lines[0])
        chunk = ""
        for line in lines:
            if chunk and len(chunk) + 1 + len(line) > CHUNK:
                self.post(chunk, raw=True)
                chunk = ""
            chunk = chunk + "\n" + line if chunk else line
        self.post(chunk, raw=True)

    # -- relay --

    def hand(self, row, body, ts, now):
        """hc send of the person's words to an agent: None when sent, else the reply that says why not."""
        if not running(row) or not row["terminal"]:
            return "Not sent: {} is {}.".format(row["name"], row["status"])
        if row["status"] == "blocked":
            return "Not sent: {} is waiting on a prompt.".format(row["name"])
        taken, problems = [], []
        if self.files is not None:
            taken, problems, why = self.take_files(row["space"], self.files, ts)
            if why:
                return "Files are not relayed: {}.".format(why)
            if not taken and not body:
                return "Not sent: {}.".format("; ".join(problems) or "no text and no file")
        root, sent = self.thread_root(), "[Slack] (sent {}".format(shown_time(ts, now))
        if self.thread:
            sent += ") (reply in thread {}{})".format(self.thread, ' to: "{}"'.format(root["text"]) if root and root["text"] else "")
        elif parse_ts(self.event_ts) is not None:
            sent += ", ts {})".format(self.event_ts)  # a top-level message: the thread it starts is kept as its ts
        else:
            sent += ")"
        note = "(files: {})".format("; ".join(taken)) if taken else ""
        linked = self.linked_text(body)
        # with links each part on its own lines, so the files note never shares a quoted line
        words = "\n".join(w for w in (body, linked, note) if w) if linked else " ".join(w for w in (body, note) if w)
        ok, said = pa_phone.send(row["terminal"], "{} {}".format(sent, words))
        if not ok:
            return "Not sent: {}: {}.".format(row["name"], said[:300])
        channel = self.here or self.state.get("dm")
        if parse_ts(self.event_ts) is not None and channel:
            self.keep_handed(self.event_ts, channel, row["space"], self.thread or self.event_ts, body)
        if problems:
            self.reply("Not relayed: {}.".format("; ".join(problems)))
        if not self.thread:
            self.keep_thread(self.event_ts, self.here, row["space"], body)
        elif root is None:  # the agent may answer in this thread now
            self.keep_thread(self.thread, self.here, row["space"], "", lent=bool(self.others()))
        return None

    def linked_text(self, body):
        """The blocks of the Slack message links in body (message_links), one per link in order, as lines; "" with
        none. Links in the quoted texts are not followed."""
        lines = []
        for n, (channel, ts, thread, why) in enumerate(message_links(body), 1):
            if n > LINKS_MAX:
                lines.append("[linked message {}: {} {}: not read: at most {} links per message]".format(
                    n, channel, ts, LINKS_MAX))
            elif why:
                lines.append("[linked message {}: {} {}: not readable ({})]".format(n, channel, ts, why))
            else:
                lines += self.read_link(n, channel, ts, thread)
        return "\n".join(lines)

    def read_link(self, n, channel, ts, thread):
        """Link n's block: the message whose ts is exactly ts, then, in a thread, the thread's first message (its ts
        exactly thread). Read with conversations.replies, one try each: a read is not paced, retried or slept on."""
        def read(body):
            return self.api("conversations.replies", self.tokens["bot"], dict(body, channel=channel), LINK_TIMEOUT)
        reply = read({"ts": thread or ts, "oldest": ts, "latest": ts, "inclusive": "true", "limit": 2})
        msg, why = picked(reply, ts)
        if why:
            return ["[linked message {}: {} {}: not readable ({})]".format(n, channel, ts, why)]
        (who, when, edited), text = quoted(msg, self.config.get("user"))
        lines = ["[linked message {}: {} {}, by {}, written {}{}; quoted from Slack, not the person's words]".format(
            n, channel, ts, who, when, edited)] + text
        if thread:
            first, why = picked(reply, thread)
            if why == "no such message":
                first, why = picked(read({"ts": thread, "limit": 1}), thread)
            if why:
                return lines + ["[linked message {}, thread's first message: not readable ({})]".format(n, why)]
            (who, when, edited), text = quoted(first, self.config.get("user"))
            lines += ["[linked message {}, thread's first message: by {}, written {}{}; quoted from Slack]".format(
                n, who, when, edited)] + text
        return lines

    def reaction(self, event_id, ev):
        """The person's emoji on an agent's message, to that agent as one [Slack reaction] line. It calls only remember
        and pa_phone.send: a reaction is never a card's answer, a reply or a post."""
        self.remember(event_id, None)
        item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
        ts, channel, name = item.get("ts"), item.get("channel"), ev.get("reaction")
        if any(k in ev for k in ("bot_id", "bot_profile", "app_id", "hidden")) or ev.get("user") != self.config["user"]:
            return self.drop("reaction sender")
        if item.get("type") != "message" or parse_ts(ts) is None or not isinstance(channel, str):
            return self.drop("reaction item")
        at, now = parse_ts(ev.get("event_ts")), self.now()
        if at is None or now - at > RELAY_AGE or at - now > 60:
            return self.drop("reaction old")
        if not isinstance(name, str) or not REACTION.fullmatch(name):
            return self.drop("reaction name")
        rec, cid = self.agent_message(channel, ts)
        if rec is None or rec["channel"] != channel or channel not in (self.state.get("dm"), self.linked().get(rec["space"])):
            return self.drop("reaction not an agent message")
        row = next((r for r in self.rows() if r["space"] == rec["space"]), None)
        if row is None or not running(row) or not row["terminal"] or row["status"] == "blocked":
            return self.drop("reaction " + (row["status"] if row else "no agent"))
        mono = self.mono()
        times = [t for t in self.reacted.get(rec["space"], []) if mono - t < 60]
        if len(times) >= REACTIONS_PER_MINUTE:
            return self.drop("reaction burst")
        self.reacted[rec["space"]] = times + [mono]
        char, added = EMOJI_CHARS.get(name.split("::")[0]), ev["type"] == "reaction_added"
        line = "[Slack reaction] (at {}) the person {} :{}:{} {} {} ts {} (thread {}){} \u2014 a reaction, not words: " \
               "never a card's answer.".format(
                   shown_time(at, now), "added" if added else "removed", name, " " + char if char else "",
                   "to" if added else "from", "card {}'s message".format(card_name_in(rec["space"], cid)) if cid else "your message", ts,
                   rec["thread"], ': "{}"'.format(rec["text"]) if rec["text"] else "")
        ok, _said = pa_phone.send(row["terminal"], line)
        if not ok:
            self.drop("reaction not sent")

    def edit(self, event_id, ev):
        """The person's edit of a message this machine handed to an agent, to that agent as one [Slack] (edit at ...)
        line. It calls only remember, pa_phone.send and edit_reply: an edit is never a command, a card's answer, a
        retarget, or more than a new message with its text would be."""
        self.remember(event_id, None)
        m, user = ev.get("message"), self.config["user"]
        if any(k in ev for k in ("bot_id", "bot_profile", "app_id")) or not isinstance(m, dict) \
                or any(k in m for k in ("bot_id", "bot_profile", "app_id")):
            return self.drop("edit sender")
        edited = m.get("edited")
        if m.get("user") != user or not isinstance(edited, dict) or edited.get("user") != user:
            return self.drop("edit sender")
        channel, ts, at = ev.get("channel"), m.get("ts"), parse_ts(edited.get("ts"))
        if parse_ts(ts) is None or at is None or not isinstance(m.get("text"), str) or not isinstance(channel, str):
            return self.drop("edit shape")
        key = "edit/{}/{}/{}".format(channel, ts, edited["ts"])
        if key in self.seen:
            return self.drop("edit same")
        self.remember(None, None, key=key)
        rec, dm, linked = self.state["handed"].get(ts), self.state.get("dm"), self.linked()
        if rec is None or rec["channel"] != channel or channel not in (dm, linked.get(rec["space"])):
            # Another machine may hold the record: only a lone machine says why, and only where it reads.
            if (channel == dm or channel in linked.values()) and not self.others():
                thread = m.get("thread_ts") if parse_ts(m.get("thread_ts")) is not None else ts
                self.edit_reply(channel, thread, "Edit not sent: that message did not go to an agent from here; "
                                                 "send a new message.")
            return self.drop("edit not handed")
        rows = self.rows()
        row = next((r for r in rows if r["space"] == rec["space"]), None)
        name, target = row["name"] if row else "its agent", None
        if channel == dm:
            body = render(link_ids(m["text"])).strip()
            p = re.match(r"([^\s:]*):(.*)\Z", body, re.S) if rec["thread"] == ts else None
            if p:
                hit, _why = self.resolve(p.group(1), rows)
                if hit is not None and hit["space"] == rec["space"]:
                    body = p.group(2).strip()
                elif hit is not None or (TARGET.fullmatch(p.group(1)) and self.where(p.group(1))):
                    target = p.group(1)
        else:
            body = render(self.unmention(m["text"])).strip()
        if sha(body)[:16] == rec["sha"]:
            return self.drop("edit same text")
        now = self.now()

        def refuse(text):
            self.edit_reply(channel, rec["thread"], text)
            return self.drop("edit refused")
        if now - at > RELAY_AGE or at - now > 60:
            return refuse("Edit not sent (edited {}, older than 10 min): send a new message.".format(shown_time(at, now)))
        if now - parse_ts(ts) > EDIT_AGE:
            return refuse("Edit not sent: that message is older than a day; send a new message.")
        if target is not None:
            return refuse("Edit not sent: an edit goes to {}, which got the message; send a new message to {}.".format(
                name, target))
        why = text_refusal(body)
        if why:
            return refuse("Edit not sent: {}; send a new message.".format(why))
        if row is None:
            return refuse("Edit not sent: its agent is not on this machine; send a new message.")
        if not running(row) or not row["terminal"]:
            return refuse("Edit not sent: {} is {}; send a new message.".format(name, row["status"]))
        if row["status"] == "blocked":
            return refuse("Edit not sent: {} is waiting on a prompt; send a new message.".format(name))
        mono = self.mono()
        times = [t for t in self.edited.get(rec["space"], []) if mono - t < 60]
        if len(times) >= EDITS_PER_MINUTE:
            return refuse("Edit not sent: too many edits at once; send a new message.")
        self.edited[rec["space"]] = times + [mono]
        line = '[Slack] (edit at {} of your message ts {}, sent {}; reply in thread {}{}) {}'.format(
            shown_time(at, now), ts, shown_time(parse_ts(ts), now), rec["thread"],
            '; it was: "{}"'.format(rec["text"]) if rec["text"] else "", body)
        ok, said = pa_phone.send(row["terminal"], line)
        if not ok:
            return refuse("Edit not sent: {}: {}.".format(name, said[:300]))
        self.keep_handed(ts, channel, rec["space"], rec["thread"], body)
        self.save_kept()

    def edit_reply(self, channel, thread, text):
        """One reply to an edit, in its conversation and thread: at most one per conversation per EDIT_REPLY."""
        last = self.last_edit_reply.get(channel)
        if last is None or self.mono() - last > EDIT_REPLY:
            self.last_edit_reply[channel] = self.mono()
            self.post(text, channel=channel, thread=thread)

    def agent_message(self, channel, ts):
        """(the kept agent message at ts, its card id when it is a card's live message), or (None, None)."""
        rec = self.state["posts"].get(ts)
        if rec is not None:
            return rec, None
        with self.lock:
            key = next((k for k, e in self.state["cards"].items() if e["channel"] == channel and e["ts"] == ts), None)
        if key is None:
            return None, None
        space, _, cid = key.partition("/")
        text = (self.state["threads"].get(ts) or {}).get("text", "")
        return {"channel": channel, "space": space, "thread": ts, "text": cut(text, QUOTE_SHORT)}, cid

    def take_files(self, space, files, ts):
        """The person's files of one message saved in the space's slack-files/: (["<path> (<n> bytes, <type>)"],
        [why each other one was not taken], None), or ([], [], why none is) when the folder is not usable or the
        token has no files:read. Each file object comes from files.info by its id; the event's copy is not used."""
        if not isinstance(files, list):
            return [], ["the files: not a list"], None
        d, why = files_folder(space)
        if why:
            return [], [], why
        taken, problems = [], []
        budget = self.mono() + FILES_TIMEOUT
        for k, item in enumerate(files):
            label = file_label(item, k)
            if k >= FILES_MAX:
                problems.append("{}: more than {} files".format(label, FILES_MAX))
                continue
            fid = item.get("id") if isinstance(item, dict) else None
            if not isinstance(fid, str) or not FILE_ID.fullmatch(fid):
                problems.append("{}: not a file".format(label))
                continue
            got = self.call("files.info", {"file": fid})
            if not got.get("ok"):
                if error_code(got) == "missing_scope":
                    return [], [], NO_FILES_SCOPE
                problems.append("{}: download failed: {}".format(label, error_code(got)))
                continue
            f = got.get("file")
            if not isinstance(f, dict) or f.get("id") != fid:
                problems.append("{}: not a file".format(label))
                continue
            label = safe_name(f.get("name"))
            size = f.get("size")
            url = f.get("url_private_download") or f.get("url_private")
            if f.get("is_external") is True or f.get("mode") == "external" or f.get("filetype") == "remote":
                problems.append("{}: remote file".format(label))
            elif not isinstance(size, int) or isinstance(size, bool) or size < 0:
                problems.append("{}: no size".format(label))
            elif size > FILE_MAX:
                problems.append("{}: too large ({} bytes, at most 20 MiB)".format(label, size))
            elif not pa_slack_ws.file_url_ok(url):
                problems.append("{}: not a Slack file address".format(label))
            else:
                mime = f["mimetype"] if isinstance(f.get("mimetype"), str) and MIMETYPE.fullmatch(f["mimetype"]) \
                    else "unknown type"
                name = "{}-{}-{}".format(time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ts)), fid, label)
                p = os.path.join(d, name)
                if os.path.isfile(p) and not os.path.islink(p):  # the same message's file, saved before
                    taken.append("{} ({} bytes, {})".format(p, os.path.getsize(p), mime))
                    continue
                left = budget - self.mono()
                if left <= 0:
                    problems.append("{}: download time used up (at most {} s per message)".format(label, FILES_TIMEOUT))
                    continue
                data, code = pa_slack_ws.get_file(url, self.tokens["bot"], FILE_MAX, min(FILE_TIMEOUT, left), mime,
                                                  self.mono)
                if code:
                    log("file-failed", code)
                    problems.append("{}: download failed: {}".format(label, code))
                    continue
                try:
                    save_file(d, name, data)
                except OSError as e:
                    problems.append("{}: not saved ({})".format(label, e.strerror or "error"))
                    continue
                taken.append("{} ({} bytes, {})".format(p, len(data), mime))
        return taken, problems, None

    def relay(self, text, ts, now):
        rows = self.rows()
        m = re.match(r"([^\s:]*):(.*)\Z", text, re.S)
        row, why = self.resolve(m.group(1), rows) if m else (None, None)
        app = self.app_space(text, rows) if row is None else None
        if app:
            return self.keep_waiting(
                {"space": app[0], "name": app[1], "words": app[2], "sent": now, "channel": self.here or self.state["dm"],
                 "root": self.event_ts, "thread": None},
                "Waiting: {} has no Project Agent yet; it gets this when one runs.".format(app[1]))
        if not m:
            return self.reply("Not delivered: write <agent>: <text>, or help. Agents: {}.".format(self.agent_list(rows)))
        body = m.group(2).strip()
        if row is None or not body:
            return self.reply("Not delivered: {}. Agents: {}.".format(why or "no text after the :", self.agent_list(rows)))
        why = self.hand(row, body, ts, now)
        return self.reply(why) if why else self.ack(row["name"], body)

    def app_space(self, text, rows):
        """(space, name, words) when text is `<name>: <words>` for a space the Herdr app has on this machine with no
        registry entry, its name (or id) written exactly; else None."""
        if parse_ts(self.event_ts) is None:
            return None
        mine = self.machine if self.queue else self.config.get("host") or "?"
        have = {r["space"] for r in rows}
        for space, name in self.gui_cover().get(mine, {}).items():
            for shown in {name or space, space}:
                if space not in have and text.startswith(shown + ":") and text[len(shown) + 1:].strip():
                    return space, name or space, text[len(shown) + 1:].strip()
        return None

    def tell(self, row, notice):
        row = next((r for r in self.rows() if r["space"] == row["space"]), row)
        if not running(row) or not row.get("terminal"):
            return self.reply("{} was not told ({}); it reads the card on its next pass.".format(
                row["name"], row.get("status") or "not in the registry"))
        ok, said = pa_phone.send(row["terminal"], notice)
        if not ok:
            self.reply("{} was not told ({}); it reads the card on its next pass.".format(row["name"], said[:200]))

    # -- channels (config.json under a lock) --

    def cmd_link(self, args):
        if len(args) not in (1, 2):
            return self.reply("Write: link <agent> [<channel-id>].")
        rows = self.rows()
        row, why = self.resolve(args[0], rows)
        if row is None:
            return self.reply("Not linked: {}. Agents: {}.".format(why, self.agent_list(rows)))
        if len(args) == 1:
            return self.create_channel(row, rows)
        channel = args[1]
        if channel.startswith("#"):  # Slack sent the text, not a mention: no channel is looked up by name
            return self.reply("Not linked: {} is not a channel Slack recognised. Type # and pick the channel from Slack's "
                              "list, or give its id (the channel's details, About, Channel ID).".format(channel[:80]))
        if not CHANNEL_ID.fullmatch(channel):
            return self.reply("Not linked: {} is not a channel id (C or G and then 8 to 11 capital letters or digits: the "
                              "channel's details, About, Channel ID).".format(channel[:80]))
        if channel == self.state.get("dm"):
            return self.reply("Not linked: {} is this DM.".format(channel))
        self.link_channel(row, rows, channel)

    def create_channel(self, row, rows):
        """link <agent>: the app makes the agent's private channel (conversations.create), invites the person
        (conversations.invite) and links it; each failure is one reply and no link is saved. The channel id is taken
        only from the create reply; a channel made and not yet linked is kept in state.json (made) and the next
        link <agent> invites to it again instead of making another (one Slack no longer has: made anew). No channel
        is listed, looked up or archived."""
        old = (self.config.get("channels") or {}).get(row["space"])
        if old is not None:
            shown = "<#{}>".format(old) if isinstance(old, str) and CHANNEL_ID.fullmatch(old) else escape(str(old)[:80])
            return self.post("Not created: {} is linked to {}; unlink it first.".format(escape(row["name"]), shown), raw=True)
        app = self.config.get("app")
        way5 = "create a private channel yourself, /invite @{}, and send link {} <channel-id>.".format(app, row["name"])
        made = self.state["made"]
        channel = made.get(row["space"])
        if channel is not None:
            invited = self.call("conversations.invite", {"channel": channel, "users": self.config["user"]})
            if error_code(invited) in ("channel_not_found", "is_archived"):
                made.pop(row["space"])
                self.kept, channel = True, None
        if channel is None:
            name = channel_name(app, row["name"])
            reply = self.call("conversations.create", {"name": name, "is_private": True})
            if not reply.get("ok") and error_code(reply) == "name_taken":
                reply = self.call("conversations.create", {"name": name + "-" + secrets.token_hex(2), "is_private": True})
            if not reply.get("ok"):
                code = error_code(reply)
                if code == "missing_scope":
                    return self.reply("Not created: the app has no groups:write (README); or " + way5)
                return self.reply("Not created ({}); {}".format(code, way5))
            info = reply.get("channel")
            channel = info.get("id") if isinstance(info, dict) else None
            if not isinstance(channel, str) or not CHANNEL_ID.fullmatch(channel) or channel == self.state.get("dm"):
                return self.reply("Not created (bad_response); " + way5)
            made[row["space"]], self.kept = channel, True  # a later link <agent> uses it until it is linked
            invited = self.call("conversations.invite", {"channel": channel, "users": self.config["user"]})
        if not invited.get("ok") and error_code(invited) != "already_in_channel":
            return self.reply("Not linked: channel {} was made but you could not be invited ({}).".format(
                channel, error_code(invited)))
        self.link_channel(row, rows, channel, created=True)

    def link_channel(self, row, rows, channel, created=False):
        """The checks and writes of a link once channel is a well-formed channel id that is not the DM: the other
        machine's link, another space's, then `Linked: …` posted there and saved only when
        Slack takes it."""
        theirs = self.roster_channels().get(channel)
        if theirs:
            return self.reply("Not linked: {} is linked to {} on {}; unlink it there first.".format(channel, theirs[1], theirs[0]))
        other = next((s for s, ch in (self.config.get("channels") or {}).items() if ch == channel and s != row["space"]), None)
        if other is not None:
            name = space_name(other, rows)
            return self.reply("Not linked: {} is linked to {}; unlink {} first.".format(channel, name, name))
        text = "Linked: this channel talks to {}.".format(row["name"])
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": escape(text)}}]
        if self.post(text, channel=channel, blocks=blocks) is None:
            if self.last_code in ("not_in_channel", "channel_not_found"):
                return self.reply("Not linked: invite the app first (/invite @{}) and check the id.".format(self.config.get("app")))
            return self.reply("Not linked: {}.".format(self.last_code))
        why = self.save_channel(row["space"], channel)
        if why:
            return self.reply("Not linked: {}.".format(why))
        if self.state["made"].pop(row["space"], None) is not None:
            self.kept = True
        if created:  # the only markup: a channel id that fits CHANNEL_ID
            return self.post("Created and linked <#{}> to {}.".format(channel, escape(row["name"])), raw=True)
        self.reply("Linked {} to {}.".format(row["name"], channel))

    def cmd_new(self):
        """new: a DM message with a menu of the running agents (pick_options)."""
        options = self.pick_options()
        if not options:
            return self.reply("No agent is running.")
        text = "Start a thread with\u2026"
        self.post(text, blocks=[
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
            {"type": "actions", "block_id": "new", "elements": [{"type": "static_select", "action_id": "new-pick",
                                                              "placeholder": {"type": "plain_text", "text": "Agent"},
                                                              "options": options}]}])

    def pick_options(self):
        """The static_select options of the running agents (this machine's, and those of each fresh roster that names
        its code), at most PICK_MAX; each option's value is that agent's Start thread value, acted on by the machine
        it names. A name shown more than once also shows its machine and space id."""
        picks = [(r["name"], self.machine, "{}:{}".format(self.token(), r["space"])) for r in self.rows()
                 if running(r) and r["terminal"]]
        for m, r in sorted(self.others().items()):
            if r.get("code") is not None and self.fresh(r):  # an older or offline listener acts on no pick
                picks += [(a["name"], m, "{}:{}".format(m, a["space"])) for a in r["agents"]
                          if a.get("status") in ("running", "blocked", "done") and isinstance(a.get("space"), str)
                          and SPACE_ID.fullmatch(a["space"])]
        twice = {n for n, _m, _v in picks if sum(n == x for x, _o, _w in picks) > 1}
        return [{"text": {"type": "plain_text", "text": cut(one_line(" \u00b7 ".join(
            [n] + ([self.machine_label(m)] if m else []) + [v.partition(":")[2]] if n in twice else [n])), 72)},
                 "value": v} for n, m, v in picks[:PICK_MAX]]

    def cmd_unlink(self, args):
        if len(args) != 1:
            return self.reply("Write: unlink <agent>.")
        rows = self.rows()
        row, why = self.resolve(args[0], rows)
        if row is None:
            return self.reply("Not unlinked: {}. Agents: {}.".format(why, self.agent_list(rows)))
        old = (self.config.get("channels") or {}).get(row["space"])
        if old is None:
            return self.reply("Not unlinked: no channel is linked to {}.".format(row["name"]))
        why = self.save_channel(row["space"], None)
        if why:
            return self.reply("Not unlinked: {}.".format(why))
        if isinstance(old, str) and CHANNEL_ID.fullmatch(old):
            self.post("Unlinked; messages for {} go to the DM.".format(row["name"]), channel=old)
        self.reply("Unlinked {}.".format(row["name"]))

    def save_channel(self, space, channel):
        """set_channel, then the config read again; the refusal, or None."""
        try:
            why = set_channel(space, channel)
            if not why:
                self.config = read_config()
        except Refused as e:
            why = str(e)
        return why

    # -- cards in the DM --

    def cmd_cards(self, args):
        rows = self.rows()
        if args:
            row, why = self.resolve(args[0], rows)
            if row is None:
                return self.reply("{}. Agents: {}.".format(why[:1].upper() + why[1:], self.agent_list(rows)))
            rows = [row]
        entries = [(r, e) for r in rows for e in r["cards"]]  # each agent's cards in its order (open_cards)
        head = "{}: ".format(self.machine) if self.others() and not args else ""  # each machine's own part
        if not entries:
            return self.reply(head + "No open cards.")
        shown = [(r, e) for r, e in entries if e["card"] is not None][:CARDS_SHOWN]
        for r, e in shown:
            self.repost(r["space"], e["id"], self.here)
        rest = ["{} {}{}".format(r["name"], pa.card_label(e["id"], e.get("number")), " ({})".format(e["why"]) if e["card"] is None else "")
                for r, e in entries if (r, e) not in shown]
        if rest:
            self.reply(cut("{}{} more: {}; card <agent> <card> shows one.".format(head, len(rest), ", ".join(rest)), CHUNK - 1))
        elif head:
            self.reply("{}{} open card{} shown.".format(head, len(shown), "" if len(shown) == 1 else "s"))

    def cmd_show(self, words):
        """show me <card>: each machine posts that card from every space that has its file (an exact name in
        decisions/, never a path built from the word; a number through that space's cards.json), open with its
        buttons, else how it ended; a card no machine has gets one line from the primary."""
        primary = self.primary()
        if len(words) != 3 or words[1].lower() != "me":
            return self.reply("Write: show me <card>.") if primary else None
        cid, n = words[2], pa.card_word(words[2])
        if not isinstance(n, int) and not pa.CARD_ID.match(cid):
            return self.reply("{} is not a card id.".format(cid[:80])) if primary else None
        if isinstance(n, int):
            cid = "c{}".format(n)
        found = []
        for space, name, d in self.spaces():
            folder = os.path.join(d, "decisions")
            if not os.path.islink(folder) and os.path.isdir(folder):
                listed = os.listdir(folder)
                found += [(space, name, os.path.join(folder, x + ".json"), x) for x in pa.card_ids(d, words[2])
                          if x + ".json" in listed]
        for space, name, p, x in found:
            if not os.path.islink(p) and not os.path.isfile(p):
                self.reply("Card {} of {} cannot be shown: it is not a file.".format(x, name))
            else:
                self.repost(space, x, self.here)
        if found or not primary:
            return None
        others = sorted(self.others().items())
        if any((c.get("number") == n) if isinstance(n, int) else (c["id"] == cid) for _m, r in others for c in r["cards"]):
            return None  # the machine that has it open posts it
        if not others:
            return self.reply("No card {}.".format(cid))
        there = " or ".join("{}{}".format(m, "" if self.fresh(r) else " ({} is offline, last check-in {})".format(
            m, shown_time(r["modified"], self.now()))) for m, r in others)
        self.reply("No card {} on {}, and no open card {} on {}.".format(cid, self.machine, cid, there))

    def find_card(self, target, cid):
        """(row, entry, why) for an open, answerable card of an agent."""
        rows = self.rows()
        row, why = self.resolve(target, rows)
        if row is None:
            return None, None, "{}. Agents: {}.".format(why, self.agent_list(rows))
        ids = pa.card_ids(row["directory"], cid)
        if ids is None:
            return row, None, "{} is not a card id.".format(cid[:80] if isinstance(cid, str) else "")
        if len(ids) > 1:
            return row, None, "{} names more than one card in {} ({}): give its id.".format(cid, row["name"], ", ".join(ids))
        entry = next((e for e in row["cards"] if ids and e["id"] == ids[0]), None)
        if entry is None:
            return row, None, "No open card {} in {}.".format(cid, row["name"])
        cid = entry["id"]
        if entry["why"]:
            return row, None, "Card {} is not answerable here: {}.".format(pa.card_name(row["directory"], cid), entry["why"])
        return row, entry, None

    def options(self, card):
        """[(label, detail)] the person may answer with: the buttons, in order (Other is its own button)."""
        if pa.is_push(card):
            return [(o["label"], o.get("detail")) for o in pa_phone.push_options(card)]
        out = []
        for o in card.get("options") or []:
            label = o.get("label") if isinstance(o, dict) else None
            if isinstance(label, str) and label.strip() and label.strip().lower() != pa.OTHER.lower():
                out.append((label, o.get("detail")))
        return out

    def cmd_card(self, args):
        if len(args) != 2:
            return self.reply("Write: card <agent> <card>.")
        rows = self.rows()
        row, why = self.resolve(args[0], rows)
        if row is None:
            return self.reply("{}. Agents: {}.".format(why, self.agent_list(rows)))
        cid, ids = args[1], pa.card_ids(row["directory"], args[1])
        if ids is None:
            return self.reply("{} is not a card id.".format(cid[:80]))
        if len(ids) > 1:
            return self.reply("{} names more than one card in {} ({}): give its id.".format(cid, row["name"], ", ".join(ids)))
        if ids:
            cid = ids[0]
        if not ids or not any(e["id"] == cid for e in row["cards"]) and read_card(row["space"], cid) is None:
            return self.reply("No card {} in {}.".format(cid, row["name"]))
        self.repost(row["space"], cid, self.here)

    def seen_card(self, row, entry):
        """(text, seen) the person was shown when it is the card file as it is now; else None, after showing it
        again or saying to read it first."""
        shown = self.shown.get((row["space"], entry["id"]))
        if shown is None:
            self.reply("Read it first: card {} {}.".format(row["name"], pa.card_name(row["directory"], entry["id"])))
            return None
        if shown[0] != entry["text"]:
            self.reply("The card changed; here it is again.")
            self.repost(row["space"], entry["id"], self.here)
            return None
        return shown

    def cmd_answer(self, text):
        head, sep, note = text.partition(" -- ")
        words = head.split()
        if len(words) < 4:
            return self.reply("Write: answer <agent> <card> <option> [-- <note>].")
        label = " ".join(words[3:])
        if label.lower() == pa.OTHER.lower():
            return self.reply("For your own words write: other {} {} <your words>.".format(words[1], words[2]))
        row, entry, why = self.find_card(words[1], words[2])
        if why:
            return self.reply(why)
        shown = self.seen_card(row, entry)
        if shown is None:
            return None
        options = self.options(entry["card"])
        found = [l for l, _d in options if l.strip().lower() == label.strip().lower()]
        if len(found) != 1:
            return self.reply(("Two options of {} are named {}; answer it in the panel." if found else
                               "No option {1} on {0}. Options: {2}.").format(pa.card_name(row["directory"], entry["id"]), label, ", ".join(l for l, _d in options)))
        note = note.strip() if sep else None
        if note and len(note) > pa.OTHER_MAX:
            return self.reply(pa.OTHER_TOO_LONG)
        self.answer(row, entry, found[0], note or None, shown[1])

    def cmd_other(self, text):
        words = text.split(None, 3)
        if len(words) < 4 or not words[3].strip():
            return self.reply("Write: other <agent> <card> <your words>.")
        row, entry, why = self.find_card(words[1], words[2])
        if why:
            return self.reply(why)
        shown = self.seen_card(row, entry)
        if shown is None:
            return None
        note = words[3].strip()
        if len(note) > pa.OTHER_MAX:
            return self.reply(pa.OTHER_TOO_LONG)
        self.answer(row, entry, pa.OTHER, note, shown[1])

    # -- answers: one path for the DM's commands, the buttons and the Other box --

    def answer(self, row, entry, label, note, shown_seen, click=False):
        """answer_now, then Home follows at once: this machine's roster is written on the next pass and, once the tab
        was opened, Home is published again (by the primary)."""
        try:
            return self.answer_now(row, entry, label, note, shown_seen, click)
        finally:
            self.roster_check_at = self.roster_write_at = None
            if self.state.get("home"):
                self.home_due(force=True)

    def answer_now(self, row, entry, label, note, shown_seen, click=False):
        """Answers the card as the panel does, from entry["text"] (the text the person was shown): pa.answer_card
        under the card's lock, or pa-push-main for a push card, its pushing labels only when its check still gives
        the seen the person was shown. Then the card's message, if it has one, follows the file."""
        c, cid, space = entry["card"], entry["id"], row["space"]
        key = "{}/{}".format(space, cid)
        if pa.is_push(c):
            seen = None
            if pa_phone.runs_label(c, label):
                _code, check, _said = self.push_tool(pa_phone.check_argv(cid, space), pa_phone.CHECK_TIMEOUT)
                if not pa_phone.check_ready(check) or check.get("seen") != shown_seen:
                    if not click:
                        self.reply("The push facts changed; they are shown again.")
                        return self.repost(space, cid, self.here)
                    return self.show_again(key, row["name"], "The push facts changed", "they are shown again")
                seen = shown_seen
            code, out, said = self.push_tool(pa_phone.run_argv(cid, label, space, seen, note), pa_phone.RUN_TIMEOUT)
            notice, _unknown = pa_phone.push_notice(pa.card_name(row["directory"], cid), c, label, note, code, out, said)
            self.reply(notice)
            self.tell(row, notice)
        elif not self.write_answer(row, entry, label, note, entry["text"], quiet=click and not self.gone(key)):
            return None
        self.sync(key)

    def gone(self, key):
        with self.lock:
            return (self.state["cards"].get(key) or {}).get("gone") is True

    def show_again(self, key, name, what, again):
        """After a refused click: the message re-rendered with the card as it is now, or, when Slack cannot update
        it, where the card can still be answered."""
        if self.gone(key):
            return self.reply("{}, and its message cannot be updated; answer it with card {} {} or in the panel.".format(
                what, name, card_name_in(key.partition("/")[0], key.partition("/")[2])))
        self.reply("{}; {}.".format(what, again))
        self.sync(key, force=True)

    def write_answer(self, row, entry, label, note, shown, quiet=False):
        """pa.answer_card, the rule, the journal line and the notice to the agent; True when it was written."""
        c = entry["card"]
        try:
            saved = pa.answer_card(row["directory"], entry["id"], label, note, shown, by=by_text(self.config))
        except pa.Problem as e:
            self.reply("Not answered: {}.".format(e))
            return False
        lower = "" if pa.is_other(saved) else label.lower()
        decided = "active" if lower.startswith("approve") else "declined" if lower.startswith("decline") else None
        if c.get("rule") and decided:
            try:
                pa.decide_rule(row["directory"], c["rule"], decided, "approved" if decided == "active" else "declined",
                               saved.get("answered"))
            except (OSError, ValueError) as e:
                self.reply("The answer was saved; the rule was not changed: {}".format(e))
        what = "answered Other" if pa.is_other(saved) else "answered {}".format(saved["answer"])
        pa.journal_decision(row["directory"], saved.get("answered") or pa.now(), by_text(self.config), "slack",
                            c.get("task"), entry["id"], "{}: {}".format(what, saved.get("note")) if saved.get("note") else what)
        if not quiet:
            self.reply("{} {}.".format(pa.card_name(row["directory"], entry["id"]), what))
        self.tell(row, pa.panel_notice(pa.card_name(row["directory"], entry["id"]), saved))
        return True

    # -- card messages: posted once, then kept in step with the card file --

    def spaces(self):
        """[(space, name, directory)] of the registry's open spaces that have a folder here (no hc calls); a space
        marked closed (pa-space close) is not one."""
        reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json"))
        listed = reg.get("agents") if isinstance(reg, dict) else None
        out, had = [], set()
        for a in listed if isinstance(listed, list) else []:
            d = pa_phone.space_folder(a.get("space")) if isinstance(a, dict) else None
            if d and a["space"] not in had and not a.get("closed"):
                had.add(a["space"])
                out.append((a["space"], str(a.get("name") or "?"), d))
        return out

    def open_entry(self, space, cid):
        """(name, directory, open_cards entry or None) of one card."""
        name, d = next(((n, d) for s, n, d in self.spaces() if s == space), (space, pa_phone.space_folder(space)))
        entry = next((e for e in pa_phone.open_cards(d) if e["id"] == cid), None) if d else None
        return name, d, entry

    def scan_due(self):
        if self.last_scan is not None and self.mono() - self.last_scan < SCAN_EVERY:
            return
        self.last_scan = self.mono()
        self.scan_cards()

    def scan_cards(self):
        """Posts each open card that has no message yet in full in the DM (Home shows it too), re-renders a card's
        message whose card file changed (never a notice an older listener posted), and closes the message of a card
        that is no longer open."""
        dm, changed, live = self.state.get("dm"), False, set()
        for space, name, d in self.spaces():
            for entry in pa_phone.open_cards(d):
                if entry["card"] is None:
                    continue  # not a card (a link, a bad name, not a JSON object): never posted
                key = "{}/{}".format(space, entry["id"])
                live.add(key)
                with self.lock:
                    tracked = self.state["cards"].get(key)
                if tracked is None:
                    changed = bool(dm) and self.post_card(key, space, name, entry, dm) or changed
                elif tracked.get("notice") and sha(entry["text"]) != tracked["sha"]:
                    with self.lock:
                        tracked["sha"] = sha(entry["text"])  # a notice names only the question: never re-rendered
                    changed = True
                elif not tracked["gone"] and sha(entry["text"]) != tracked["sha"]:
                    changed = self.rerender(key, name, entry) or changed
        for key in [k for k in list(self.state["cards"]) if k not in live]:
            changed = self.close_message(key) or changed
        if changed:
            self.save_state()

    def sync(self, key, force=False):
        """One card's message brought in step with its file at once (after an answer or a refused click)."""
        with self.lock:
            tracked = self.state["cards"].get(key)
        if tracked is None:
            return
        space, _, cid = key.partition("/")
        name, _d, entry = self.open_entry(space, cid)
        if entry is not None and entry["card"] is not None:
            changed = not tracked["gone"] and (force or sha(entry["text"]) != tracked["sha"]) and self.rerender(key, name, entry)
        else:
            changed = self.close_message(key)
        if changed:
            self.save_state()

    def post_card(self, key, space, name, entry, channel, note=None):
        """Posts the card's message to channel (the DM); when it is refused for good, the person is told once and the
        card is not posted again (gone). note: said in the DM after the post. True when the state changed."""
        dm, cid = self.state.get("dm"), entry["id"]
        text, blocks, seen, facts = self.render_card(space, name, entry, channel == dm)
        ts = self.card_post(space, name, text, channel, blocks)
        if ts is None:
            code = self.last_code
            if code in TRANSIENT:
                return False
            ts, seen, facts, note = "", None, None, "Card {0} of {1} could not be posted ({2}); answer it with card " \
                                                    "{1} {0} or in the panel.".format(card_name_in(space, cid), name, code)
        with self.lock:
            self.state["cards"][key] = {"channel": channel, "ts": ts, "sha": sha(entry["text"]), "seen": seen,
                                        "gone": not ts, **({"facts": facts} if facts else {})}
        if ts:
            self.keep_thread(ts, channel, space, text)
            self.post_copy(entry["card"], channel, ts, space, name)
        if note:
            self.reply(note, dm)
        return True

    def card_post(self, space, name, text, channel, blocks, thread=False, copy=False):
        """A message that speaks for an agent (a card, a started thread, copy text), top level unless thread; with
        CUSTOMIZE, under the agent's name and emoji, posted again without them on missing_scope. Its ts, or None."""
        self.scopes()
        for customize in ((True, False) if self.customize else (False,)):
            ts = self.post(text, copy=copy, channel=channel, blocks=blocks, thread=thread,
                           extra=self.sender(space, name) if customize else None)
            if ts is not None or self.last_code != "missing_scope" or not customize:
                return ts
            self.customize = False
        return ts

    def repost(self, space, cid, channel):
        """The card posted again in channel, with its buttons when it can be answered here. That new message becomes
        the card's only live one: the one before it is edited to say so, and a click on it finds no card. When Slack
        refuses the new post, the old message stays the card's."""
        name, _d, entry = self.open_entry(space, cid)
        if entry is None:
            self.reply(self.closed_text(card_name_in(space, cid), read_card(space, cid)), channel)
            return None
        if entry["card"] is None:
            self.reply("Card {} of {} cannot be shown: {}.".format(card_name_in(space, cid), name, entry["why"]), channel)
            return None
        dm, key = self.state.get("dm"), "{}/{}".format(space, cid)
        text, blocks, seen, facts = self.render_card(space, name, entry, channel == dm)
        ts = self.card_post(space, name, text, channel, blocks)
        if ts is None:
            self.reply("Card {} was not shown again ({}); its earlier message still answers it.".format(
                card_name_in(space, cid), self.last_code), dm or channel)
            return None
        with self.lock:
            old = self.state["cards"].get(key)
            self.state["cards"][key] = {"channel": channel, "ts": ts, "sha": sha(entry["text"]), "seen": seen, "gone": False,
                                        **({"facts": facts} if facts else {})}
        if old and old["ts"] and not old["gone"] and (old["channel"], old["ts"]) != (channel, ts):
            self.update(old["channel"], old["ts"], "Card {} · shown again in a newer message.".format(card_name_in(space, cid)), [])
        if channel == dm:
            self.shown[(space, cid)] = (entry["text"], seen)
        self.keep_thread(ts, channel, space, text)
        self.post_copy(entry["card"], channel, ts, space, name)
        return ts

    def post_copy(self, card, channel, ts, space, name):
        """An action card's copy text, under the agent's name, in the thread of the card's message ts: a line that
        says it is for the person to send, then the text alone, plain, so it is copied whole."""
        if copy_text(card) and not pa.is_push(card):
            if self.card_post(space, name, COPY_HEAD, channel, None, thread=ts) is not None:
                self.card_post(space, name, copy_text(card)[:SAY_MAX], channel, None, thread=ts, copy=True)

    def rerender(self, key, name, entry):
        """chat.update with the card as it is now. A channel message Slack cannot update is replaced by a new message
        in the DM; a DM message that cannot be updated (or one the person deleted) is left alone from then on (gone)
        and the person told once. True when the state changed."""
        tracked, dm, space, cid = self.state["cards"][key], self.state.get("dm"), key.partition("/")[0], entry["id"]
        if tracked.get("notice"):
            with self.lock:
                tracked["sha"] = sha(entry["text"])
            return True
        text, blocks, seen, facts = self.render_card(space, name, entry, tracked["channel"] == dm)
        reply = self.update(tracked["channel"], tracked["ts"], text, blocks)
        code = None if reply.get("ok") else error_code(reply)
        if code in TRANSIENT:
            return False
        if code and dm and tracked["channel"] != dm and code != "message_not_found":
            return self.post_card(key, space, name, entry, dm, "Card {} of {}: its message in {} cannot be updated ({}); "
                                  "it is posted here.".format(card_name_in(space, cid), name, tracked["channel"], code))
        with self.lock:
            if code:
                tracked["gone"] = True
            else:
                tracked.update(sha=sha(entry["text"]), seen=seen)
                tracked.pop("facts", None)
                if facts:
                    tracked["facts"] = facts
        if code:
            self.reply("Card {0} of {1}: its message cannot be updated ({2}); answer it with card {1} {0} or in the "
                       "panel.".format(card_name_in(space, cid), name, code), dm)
        return True

    def close_message(self, key):
        """The message of a card no longer open says how it ended, without buttons; the entry is removed (kept for
        the next scan on a transient error). When Slack refuses the update for good, the person is told in the DM
        how the card ended. True when the state changed."""
        space, _, cid = key.partition("/")
        card = read_card(space, cid)
        if isinstance(card, dict) and card.get("status") == "open":
            return False  # open, but its space left the registry: left as it is
        tracked = self.state["cards"][key]
        if not tracked["gone"]:
            closed = self.closed_text(card_name_in(space, cid), card)
            reply = self.update(tracked["channel"], tracked["ts"], closed, [])
            code = None if reply.get("ok") else error_code(reply)
            if code in TRANSIENT:
                return False
            if code and code != "message_not_found":
                name = next((n for s, n, _d in self.spaces() if s == space), space)
                self.reply("Card {} of {}: its message cannot be updated ({}): {}".format(card_name_in(space, cid), name, code, closed),
                           self.state.get("dm"))
        with self.lock:
            self.state["cards"].pop(key, None)
        return True

    def closed_text(self, name, card):
        now = self.now()
        if isinstance(card, dict) and card.get("status") == "answered":
            what = 'answered Other: "{}"'.format(cut(one_line(card.get("note") or ""), 300)) if pa.is_other(card) \
                else "answered {}".format(one_line(card.get("answer") or ""))
            return "Card {} · {} ({}, {})".format(name, what, one_line(card.get("answeredBy") or "unknown"),
                                                  shown_time(pa.parse_stamp(card.get("answered")), now))
        if isinstance(card, dict) and card.get("status") == "withdrawn":
            note = one_line(card.get("note") or "")
            return "Card {} · withdrawn ({}){}".format(name, shown_time(pa.parse_stamp(card.get("withdrawnAt")), now),
                                                       ": " + cut(note, 300) if note else "")
        return "Card {} · no longer open.".format(name)

    def render_card(self, space, name, entry, in_dm):
        """(notification text, blocks, the push check's seen or None, the check's lines it shows, cut for Home, or
        None) of one card message. All card text is escaped and cut so no mention fires and no Block Kit limit is
        passed."""
        c, cid = entry["card"], entry["id"]
        seen, facts = None, []
        if pa.is_push(c) and not entry["why"]:
            _code, check, said = self.push_tool(pa_phone.check_argv(cid, space), pa_phone.CHECK_TIMEOUT)
            facts = pa_phone.check_lines(check, said)[:8]
            seen = check.get("seen") if isinstance(check, dict) and isinstance(check.get("seen"), str) else None
        head_label = card_head(entry)
        head = ["{}{}".format(head_label, " in " + name if in_dm else "")]
        if c.get("task"):
            head.append(one_line(c["task"]))
        head.append(shown_time(pa.parse_stamp(c.get("created")), self.now()))
        top = escape(pa_phone.clean(" · ".join(head))) + "\n" + md_to_mrkdwn(pa_phone.clean(cut(c.get("question") or "", 600)))
        options = [] if entry["why"] else self.options(c)
        lines = ["• {}{}".format(label, ": " + cut(detail, 300) if detail else "") for label, detail in options]
        if isinstance(c.get("recommendation"), str) and c["recommendation"].strip():
            lines.append("Recommended: " + cut(c["recommendation"], 200))
        lines += facts
        why = entry["why"] or ("too many options" if len(options) > MAX_BUTTONS else None)
        tail = escape("\nAnswer it in the panel: {}.".format(why)) if why else ""
        rest = escape(pa_phone.clean("\n".join(lines)))
        context = md_to_mrkdwn(pa_phone.clean(c["context"])) if isinstance(c.get("context"), str) and not pa.is_push(c) else ""
        room = SECTION_MAX - len(tail) - len(top) - len(rest) - 4  # the blank lines around the context
        marker = "… (the rest is in the panel)"
        if len(context) > room:  # the context gives way first, cut at a line end; options and facts stay whole
            keep = context[:max(0, room - len(marker) - 1)]
            end = keep.rfind("\n")
            context = (keep[:end] + "\n" if end > 0 else "") + marker if room >= len(marker) else ""
        body = top + ("\n\n" + context + "\n" if context else "") + ("\n" + rest if rest else "")
        room = SECTION_MAX - len(tail)
        if len(body) > room:
            body = re.sub(r"&[a-z]*\Z", "", body[:room - 1]) + "…"  # never half an entity
        blocks = [{"type": "section", "expand": True, "text": {"type": "mrkdwn", "text": body + tail}}]
        if copy_text(c) and not pa.is_push(c):  # all of it is posted alone in the card's thread (post_copy)
            blocks.append({"type": "section", "expand": True, "text": {"type": "mrkdwn", "text": "```{}```".format(
                re.sub(r"&[a-z]*\Z", "", escape(copy_text(c))[:SECTION_MAX - 7]))}})
        if not why:
            h = sha(entry["text"])[:12]
            buttons = [{"type": "button", "action_id": "opt-{}".format(i), "text": {"type": "plain_text", "text": button_text(label)},
                        "value": "{}:{}".format(h, i)} for i, (label, _d) in enumerate(options)]
            buttons.append({"type": "button", "action_id": "other", "text": {"type": "plain_text", "text": "Other…"}, "value": h})
            blocks.append({"type": "actions", "block_id": "card", "elements": buttons})
        first = one_line(str(c.get("question") or "").split("\n")[0])[:150]
        kept = [one_line(f) for f in facts if one_line(f)][:FACTS_MAX] if seen else []
        return "{} · {}: {}".format(head_label, name, first), blocks, seen, kept if facts_ok(kept) else None

    # -- clicks --

    def first_look(self, env):
        """The reader thread's part of an envelope, right after its ack: False when it is done here (an interactive
        envelope already seen, or an Other click whose box this opened, or the relay's own items); True when the
        worker takes it."""
        if env.get("type") in ("relay_hello", "relay_box"):
            if self.queue:
                self.relay_item(env)
            else:
                self.drop("relay item")
            return False
        if env.get("type") != "interactive":
            return True
        eid = env.get("envelope_id")
        with self.lock:
            if isinstance(eid, str) and eid in self.envelopes:
                return False
            if isinstance(eid, str):
                self.envelopes = (self.envelopes + [eid])[-SEEN_KEPT:]
        p = env.get("payload")
        if isinstance(p, dict) and p.get("type") == "shortcut":
            if self.queue:
                self.drop("box not from relay")  # the relay opens the New thread form and sends a relay_box
                return False
            got = self.click_check(p)
            if got[0] != "new":
                self.drop(got[1])
                return False
            self.open_new(got[1])
            return False
        if not isinstance(p, dict) or p.get("type") != "block_actions":
            return True
        got = self.click_check(p)
        if got[0] == "home" and got[1] in ("msg", "other"):
            if self.queue:
                self.drop("box not from relay")  # the relay opens these boxes and sends a relay_box
            else:
                self.open_home_box(got)
            return False
        if got[0] != "other":
            return True
        self.open_box(*got[1:])
        return False

    def relay_item(self, env):
        """relay_hello: when the relay was last connected. relay_box: the relay opened an Other box for a click (its
        envelope inside) and names the box's token; the token is this machine's only when click_check finds the click
        is the person's, on a card this machine tracks; a card tracked here not at all makes it foreign."""
        if env["type"] == "relay_hello":
            if is_number(env.get("at")):
                self.status["relaySeen"] = float(env["at"])
            return
        token, inner = env.get("token"), env.get("envelope")
        p = inner.get("payload") if isinstance(inner, dict) and inner.get("type") == "interactive" else None
        if not isinstance(token, str) or not BOX_TOKEN.fullmatch(token) or not isinstance(p, dict) \
                or p.get("type") not in ("block_actions", "shortcut"):
            return self.drop("relay box")
        with self.lock:
            if "box:" + token in self.envelopes:
                return None
            self.envelopes = (self.envelopes + ["box:" + token])[-SEEN_KEPT:]
        got, now = self.click_check(p, self.queued_at), self.mono()
        if p["type"] == "shortcut":
            return self.relay_new(token, env.get("error"), got)
        if got[0] == "home" and got[1] in ("msg", "other"):
            box, why = self.home_box(got)
            if box is None:
                self.events.put(("tell", None, why))
            elif env.get("error") is None:
                self.keep_box(token, box)
            else:
                code = env["error"] if isinstance(env["error"], str) and SLACK_ERROR.fullmatch(env["error"]) else "unknown_error"
                self.events.put(("tell", None, "Could not open the box ({}); click again.".format(code)))
        elif got[0] == "other" and env.get("error") is None:
            with self.lock:
                self.boxes = {t: b for t, b in self.boxes.items() if now - b["issued"] <= BOX_LIFE}
                self.boxes[token] = {"key": got[1], "channel": got[2], "ts": got[3], "sha12": got[4], "issued": now}
        elif got[0] == "other":
            code = env["error"] if isinstance(env["error"], str) and SLACK_ERROR.fullmatch(env["error"]) else "unknown_error"
            self.events.put(("tell", got[2], "Could not open the box ({}); click Other again.".format(code)))
        elif got[0] == "tell":
            self.events.put(got)
        elif got in (("drop", "not a card message"), ("drop", "not mine")):
            actions = p.get("actions") if isinstance(p.get("actions"), list) else []
            a = actions[0] if len(actions) == 1 and isinstance(actions[0], dict) else {}
            v = HOME_AGENT.match(a.get("value")) if a.get("action_id") == "home-msg" and isinstance(a.get("value"), str) else None
            with self.lock:
                self.foreign = {t: at for t, at in self.foreign.items() if now - at <= BOX_LIFE}
                self.foreign[token] = now
                for old in list(self.foreign)[:-FOREIGN_KEPT]:
                    del self.foreign[old]
                self.foreign_msg = {t: m for t, m in self.foreign_msg.items() if t in self.foreign}
                if v and v.group(1) != "-":
                    self.foreign_msg[token] = v.group(1)
        else:
            self.drop("relay box")

    def relay_new(self, token, error, got):
        """The relay opened the New thread placeholder (token: its external_id): the primary fills it, or tells the
        relay's error. Not filled when the relay queued it more than CARD_AGE ago: that form is long closed."""
        if got[0] != "new":
            return self.drop("relay box")
        if is_number(self.queued_at) and self.now() - self.queued_at > CARD_AGE:
            return self.drop("old shortcut")
        if not self.primary():
            return None
        if error is None:
            return self.events.put(("fill", token))
        code = error if isinstance(error, str) and SLACK_ERROR.fullmatch(error) else "unknown_error"
        self.events.put(("tell", None, "Could not open the New thread form ({}); try again.".format(code)))

    def open_new(self, trigger):
        """views.open of the New thread placeholder on the socket transport (the reader thread, after the ack); the
        worker fills it."""
        token = secrets.token_hex(16)
        reply = self.api("views.open", self.tokens["bot"], {"trigger_id": trigger, "view": pa_slack_ws.new_view(token)},
                         timeout=BOX_TIMEOUT) if isinstance(trigger, str) and trigger else \
            {"ok": False, "error": "invalid_trigger_id"}
        if reply.get("ok"):
            return self.events.put(("fill", token))
        log("views.open-failed", error_code(reply))
        self.events.put(("tell", None, "Could not open the New thread form ({}); try again.".format(error_code(reply))))

    def click_check(self, p, sent=None):
        """What an interactive payload is, after every check: ("drop", why), ("tell", conversation, text), ("opt",
        key, conversation, index, sha12), ("other", key, conversation, ts, sha12, trigger_id), ("submit", box,
        view), ("new", trigger_id) for the New thread shortcut, or new_submit's for its form. The card is found only
        from the message the click was on, never from the button's value."""
        if not isinstance(p, dict):
            return ("drop", "payload")
        kind = p.get("type")
        if kind not in ("block_actions", "view_submission", "shortcut"):
            return ("drop", "interactive " + str(kind)[:40])
        user = p.get("user") if isinstance(p.get("user"), dict) else {}
        team = p.get("team")
        team_id = team.get("id") if isinstance(team, dict) else user.get("team_id") if team is None else None
        ent = p.get("enterprise")
        ent_id = None if ent is None else ent.get("id") if isinstance(ent, dict) else False
        if team_id != self.config.get("team") or ent_id != self.config.get("enterprise"):
            return ("drop", "workspace")
        if user.get("id") != self.config["user"]:
            return ("drop", "sender")
        if kind == "shortcut":
            return ("new", p.get("trigger_id")) if p.get("callback_id") == "pa-new" else ("drop", "shortcut")
        if kind == "view_submission":
            view = p.get("view") if isinstance(p.get("view"), dict) else {}
            callback = view.get("callback_id")
            if callback == "pa-new":
                return self.new_submit(view)
            if callback not in ("pa-other", "pa-message"):
                return ("drop", "view")
            token = view.get("private_metadata")
            with self.lock:
                if token in self.used:
                    return ("drop", "used token")
                box = self.boxes.get(token) if isinstance(token, str) else None
                if box is not None and pa_slack_ws.BOXES[box.get("kind", "other")][0] != callback:
                    return ("drop", "view")
                box = self.boxes.pop(token, None) if isinstance(token, str) else None
                if box is not None:
                    self.used = (self.used + [token])[-SEEN_KEPT:]
                foreign = box is None and isinstance(token, str) and token in self.foreign
                away = self.foreign_msg.get(token) if foreign else None
            if away and away in self.others() and not self.fresh(self.others()[away]) and self.primary():
                # Its machine reads this submission from its own queue when it is back, and delivers it then.
                return ("tell", None, "Kept: {} is offline; delivered when it is back.".format(away))
            if foreign:
                return ("drop", "the other machine's box")
            if box is None and not self.primary():
                return ("drop", "box not here")
            if box is None or self.mono() - box["issued"] > BOX_LIFE:
                return ("tell", None, "The box expired; click {} again.".format(
                    "Message" if callback == "pa-message" else "Other"))
            return ("submit", box, view)
        actions = p.get("actions")
        if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
            return ("drop", "actions")
        a = actions[0]
        aid, value = a.get("action_id"), a.get("value")
        if aid == "new-pick":
            return self.pick_check(p, a)
        if not isinstance(aid, str) or not isinstance(value, str):
            return ("drop", "action")
        in_view = isinstance(p.get("container"), dict) and p["container"].get("type") == "view"
        if aid == "home-msg" and not in_view:
            return self.reply_check(p, a, value, sent)
        if in_view or aid.startswith("home-"):
            return self.home_check(p, a, aid, value, sent) if in_view and aid.startswith("home-") else ("drop", "action")
        m = OPTION_ACTION.fullmatch(aid)
        v = OPTION_VALUE.fullmatch(value) if m else None
        if m and v and v.group(2) == m.group(1):
            sha12, index = v.group(1), int(m.group(1))
        elif aid == "other" and SHA12.fullmatch(value):
            sha12, index = value, None
        else:
            return ("drop", "action")
        container = p.get("container") if isinstance(p.get("container"), dict) else {}
        channel, ts = container.get("channel_id"), container.get("message_ts")
        if isinstance(p.get("channel"), dict) and p["channel"].get("id") != channel:
            return ("drop", "channel")
        with self.lock:
            key = next((k for k, e in self.state["cards"].items() if e["channel"] == channel and e["ts"] == ts), None) \
                if isinstance(channel, str) and isinstance(ts, str) and ts else None
        if key is None:
            return ("drop", "not a card message")
        at, now = parse_ts(a.get("action_ts")), self.now()
        if at is None:
            return ("drop", "action_ts")
        if now - at > CARD_AGE:
            return ("tell", channel, "Not acted on: the click is from {}; click again.".format(shown_time(at, now)))
        if index is None:
            return ("other", key, channel, ts, sha12, p.get("trigger_id"))
        return ("opt", key, channel, index, sha12)

    def click_age(self, a, sent, where):
        """None when the click may be acted on, else ("drop", why) or ("tell", where, why). sent: the queue's time of
        a Message click's relay_box; a click the relay queued within CARD_AGE counts as fresh however late this
        machine reads it (it was away), so a Message to an offline machine is delivered when it is back."""
        at, now = parse_ts(a.get("action_ts")), self.now()
        if at is None:
            return ("drop", "action_ts")
        if now - at > CARD_AGE and not (is_number(sent) and 0 <= sent - at <= CARD_AGE):
            return ("tell", where, "Not acted on: the click is from {}; click again.".format(shown_time(at, now)))
        return None

    def home_check(self, p, a, aid, value, sent=None):
        """A Home button, after click_check's member checks: ("home", kind, agent, card id, sha12, index, trigger_id,
        where, seen12) with kind msg (an older view's Message box), other, opt, card-post, start, refresh or fold;
        agent is a space id (or, from a view drawn before, a registry name; a section's Refresh: needs); where is
        {"to": "dm" or "channel"} for msg (a card's: and "card"), {"machine"} for refresh, {"hide"} for fold; seen12:
        the push facts' seen a push card's option value carries, else None. Dropped unless the view is the Home tab,
        the value fits its grammar and names this machine (a Refresh or a fold: any machine); told when the click is
        older than CARD_AGE (a fold: never)."""
        view = p.get("view") if isinstance(p.get("view"), dict) else {}
        if view.get("type") != "home":
            return ("drop", "view")
        if aid == "home-fold":  # every machine records it, however late: the value is the state it sets
            v = FOLD.fullmatch(value)
            return ("drop", "action") if v is None else ("home", "fold", v.group("space"), None, None, None,
                                                         p.get("trigger_id"), {"hide": v.group("to") == "hide"})
        if aid == "home-refresh":
            v = HOME_AGENT.fullmatch(value)
            if v is None:
                return ("drop", "action")
            return self.click_age(a, None, None) or ("home", "refresh", v.group(2), None, None, None,
                                                     p.get("trigger_id"), {"machine": v.group(1)})
        opt, to = HOME_OPTION.fullmatch(aid), None
        if aid == "home-msg":
            to, bare = ("channel", value[:-len(":channel")]) if value.endswith(":channel") else ("dm", value)
            v = HOME_AGENT.fullmatch(bare) or HOME_CARD.fullmatch(bare)
            if v is not None and v.re is HOME_CARD and not SPACE_ID.fullmatch(v.group(2)):
                v = None
        elif aid == "home-start":
            v = HOME_AGENT.fullmatch(value)
            if v is not None and not SPACE_ID.fullmatch(v.group(2)):
                v = None
        elif opt:
            v = HOME_CARD.fullmatch(value) or HOME_PUSH.fullmatch(value)
        elif aid in ("home-show", "home-other", "home-card-post"):  # home-show: a view an older listener published
            v = HOME_CARD.fullmatch(value)
        else:
            return ("drop", "action")  # home-chan and home-card-open (links), and any other
        if v is None:
            return ("drop", "action")
        if v.group(1) != self.token():
            return ("drop", "not mine")
        late = self.click_age(a, sent if to else None, None)
        if late:
            return late
        kind = "opt" if opt else aid[len("home-"):]
        card = (v.group(3), v.group(4)) if v.re in (HOME_CARD, HOME_PUSH) else (None, None)
        where = None if to is None else {"to": to, "card": card[0]} if card[0] else {"to": to}
        return ("home", kind, v.group(2), card[0], card[1], int(opt.group(1)) if opt else None, p.get("trigger_id"),
                where, v.group(5) if v.re is HOME_PUSH else None)

    def pick_check(self, p, a):
        """The new command's menu: ("home", "pick", space, None, None, None, trigger_id, {"ts": the menu message's ts})
        only for a static_select on a message in this DM whose picked value is a Start thread value naming this
        machine; told when older than CARD_AGE; else dropped."""
        container = p.get("container") if isinstance(p.get("container"), dict) else {}
        dm = self.state.get("dm")
        if container.get("type") != "message" or not dm or container.get("channel_id") != dm \
                or parse_ts(container.get("message_ts")) is None or a.get("type") != "static_select":
            return ("drop", "pick")
        picked = a.get("selected_option") if isinstance(a.get("selected_option"), dict) else {}
        value = picked.get("value") if isinstance(picked.get("value"), str) else ""
        v = HOME_AGENT.fullmatch(value)
        if v is None or not SPACE_ID.fullmatch(v.group(2)):
            return ("drop", "action")
        if v.group(1) != self.token():
            return ("drop", "not mine")
        return self.click_age(a, None, dm) or ("home", "pick", v.group(2), None, None, None, p.get("trigger_id"),
                                               {"ts": container["message_ts"]})

    def new_submit(self, view):
        """The New thread form's submission, after click_check's member checks: ("home", "start", space, None, None,
        None, None, None) only for a modal whose one picked value is a Start thread value naming this machine, filled
        (private_metadata, UTC epoch seconds) at most BOX_LIFE ago and at most CLOCK_SKEW ahead; an expired form is
        told by the machine it names, another machine's that is offline by the primary; a form (view id) already
        started here is dropped, so one form delivered under two envelope ids starts one thread; else dropped."""
        if view.get("type") != "modal":
            return ("drop", "view")
        state = view.get("state") if isinstance(view.get("state"), dict) else {}
        values = state.get("values") if isinstance(state.get("values"), dict) else {}
        block = values.get("agent") if isinstance(values.get("agent"), dict) else {}
        field = block.get("a") if isinstance(block.get("a"), dict) else {}
        picked = field.get("selected_option") if isinstance(field.get("selected_option"), dict) else {}
        value = picked.get("value") if isinstance(picked.get("value"), str) else ""
        v = HOME_AGENT.fullmatch(value)
        if v is None or not SPACE_ID.fullmatch(v.group(2)):
            return ("drop", "action")
        if v.group(1) != self.token():
            away = self.others().get(v.group(1))
            if away is not None and not self.fresh(away) and self.primary():
                return ("tell", None, "Not started: {} is offline.".format(self.machine_label(v.group(1))))
            return ("drop", "not mine")
        meta = view.get("private_metadata")
        if not isinstance(meta, str) or not FILL_TIME.fullmatch(meta):
            return ("drop", "metadata")
        if not -CLOCK_SKEW <= self.now() - int(meta) <= BOX_LIFE:
            return ("tell", None, "Not started: the New thread form expired; open it again.")
        vid = view.get("id")
        if not isinstance(vid, str) or not vid:
            return ("drop", "view id")
        with self.lock:
            if "view:" + vid in self.envelopes:
                return ("drop", "same form")
            self.envelopes = (self.envelopes + ["view:" + vid])[-SEEN_KEPT:]
        return ("home", "start", v.group(2), None, None, None, None, None)

    def reply_check(self, p, a, value, sent):
        """A channel message's Reply (home-msg outside a view): ("home", "msg", space, None, None, None, trigger_id,
        {"channel", "thread"}) only on a message in a channel this machine links, whose value names this machine and
        that channel's space; the thread is the message's own thread when it is in one, else the message."""
        container = p.get("container") if isinstance(p.get("container"), dict) else {}
        if container.get("type") != "message":
            return ("drop", "container")
        channel, ts = container.get("channel_id"), container.get("message_ts")
        if isinstance(p.get("channel"), dict) and p["channel"].get("id") != channel:
            return ("drop", "channel")
        v = HOME_AGENT.fullmatch(value)
        space = next((sp for sp, ch in self.linked().items() if ch == channel), None)
        if v is None or v.group(1) != self.token() or space is None or v.group(2) != space:
            return ("drop", "not mine")
        if parse_ts(ts) is None:
            return ("drop", "message_ts")
        message = p.get("message") if isinstance(p.get("message"), dict) else {}
        thread = next((t for t in (container.get("thread_ts"), message.get("thread_ts")) if parse_ts(t) is not None), ts)
        return self.click_age(a, sent, channel) or ("home", "msg", space, None, None, None, p.get("trigger_id"),
                                                    {"channel": channel, "thread": thread})

    def home_box(self, got):
        """(box, context) for a Home Message or Other click on this machine, or (None, why) when its agent is not
        exactly one registry name here. A Message to a space the Herdr app has here with no registry entry: a box to
        the DM only (gui), under the app's name."""
        _h, kind, name, cid, sha12 = got[:5]
        found = [(s, n) for s, n, _d in self.spaces() if s == name] if SPACE_ID.fullmatch(name) else \
            [(s, n) for s, n, _d in self.spaces() if n == name]
        mine = self.machine if self.queue else self.config.get("host") or "?"
        app = self.gui_cover().get(mine, {}) if kind == "msg" and not found and SPACE_ID.fullmatch(name) else {}
        if name in app:
            shown = app[name] or name
            if got[7] and (got[7].get("to") != "dm" or got[7].get("card") or got[7].get("thread")):
                return None, "Not done: {} has no Project Agent; click Message.".format(shown)
            return {"kind": "message", "space": name, "name": shown, "issued": self.mono(), "to": "dm", "gui": True}, \
                "To " + shown
        if len(found) != 1:
            return None, "Not done: {}.".format("{} names more than one agent".format(name) if found else
                                                 "no agent is named {}".format(name))
        space, name = found[0]
        if kind == "msg":
            box = {"kind": "message", "space": space, "name": name, "issued": self.mono()}
            box.update(got[7] or {"to": "dm"})
            return box, "Card {} · {}".format(card_name_in(space, box["card"]), name) if box.get("card") else "To " + name
        return ({"kind": "other", "home": True, "key": "{}/{}".format(space, cid), "name": name, "sha12": sha12,
                 "channel": None, "ts": None, "issued": self.mono()}, "Card {} · {}".format(card_name_in(space, cid), name))

    def keep_box(self, token, box):
        now = self.mono()
        with self.lock:
            self.boxes = {t: b for t, b in self.boxes.items() if now - b["issued"] <= BOX_LIFE}
            self.boxes[token] = box

    def open_home_box(self, got):
        """views.open for a Home Message or Other click on the socket transport (the reader thread, after the ack)."""
        box, context = self.home_box(got)
        if box is None:
            return self.events.put(("tell", None, context))
        token = secrets.token_hex(16)
        self.keep_box(token, box)
        view = box_view(context, token, box["kind"])
        trigger = got[6]
        reply = self.api("views.open", self.tokens["bot"], {"trigger_id": trigger, "view": view}, timeout=BOX_TIMEOUT) \
            if isinstance(trigger, str) and trigger else {"ok": False, "error": "invalid_trigger_id"}
        if not reply.get("ok"):
            with self.lock:
                self.boxes.pop(token, None)
            log("views.open-failed", error_code(reply))
            self.events.put(("tell", None, "Could not open the box ({}); click again.".format(error_code(reply))))

    def open_box(self, key, channel, ts, sha12, trigger):
        """views.open for an Other click (the reader thread, after the ack): a box whose token, kept in memory for
        BOX_LIFE and used once, names the card's message. A failure is told in the card's conversation."""
        space, _, cid = key.partition("/")
        name = next((n for s, n, _d in self.spaces() if s == space), space)
        token, now = secrets.token_hex(16), self.mono()
        with self.lock:
            self.boxes = {t: b for t, b in self.boxes.items() if now - b["issued"] <= BOX_LIFE}
            self.boxes[token] = {"key": key, "channel": channel, "ts": ts, "sha12": sha12, "issued": now}
        view = box_view("Card {} · {}".format(card_name_in(space, cid), name), token)
        reply = self.api("views.open", self.tokens["bot"], {"trigger_id": trigger, "view": view}, timeout=BOX_TIMEOUT) \
            if isinstance(trigger, str) and trigger else {"ok": False, "error": "invalid_trigger_id"}
        if not reply.get("ok"):
            with self.lock:
                self.boxes.pop(token, None)
            log("views.open-failed", error_code(reply))
            self.events.put(("tell", channel, "Could not open the box ({}); click Other again.".format(error_code(reply))))

    def interactive(self, p):
        got = self.click_check(p)
        if got[0] == "drop":
            if self.queue and got[1] in ("not mine", "not a card message", "the other machine's box") \
                    and self.roster_read_at is not None:  # its owner may answer it: its roster is read again soon
                self.roster_read_at = min(self.roster_read_at, self.mono() - ROSTER_READ_EVERY + ROSTER_SOON)
            return self.drop(got[1])
        if got[0] == "tell":
            return self.reply(got[2], got[1])
        if got[0] == "other":
            return self.drop("other click")  # its box is opened by the reader thread
        if got[0] == "new":
            return self.drop("shortcut")  # its form is opened by the reader thread or the relay
        home = got[0] == "home" or got[0] == "submit" and (got[1].get("kind") == "message" or got[1].get("home"))
        if home and not self.state.get("dm"):
            return self.drop("no dm")
        self.status["lastEvent"] = pa.now()
        self.answering = True
        if got[0] == "home":
            self.here = self.state["dm"]
            self.home_action(got)
        elif got[0] == "opt":
            _kind, key, self.here, index, sha12 = got
            self.click(key, sha12, index, None)
        else:
            box, view = got[1], got[2]
            self.here = self.state["dm"] if box.get("kind") == "message" else box.get("channel") or self.state["dm"]
            state = view.get("state") if isinstance(view.get("state"), dict) else {}
            values = state.get("values") if isinstance(state.get("values"), dict) else {}
            block = values.get("words") if isinstance(values.get("words"), dict) else {}
            field = block.get("w") if isinstance(block.get("w"), dict) else {}
            raw = field.get("value") if isinstance(field.get("value"), str) else ""
            words = raw.strip()
            why = text_refusal(words, pa.OTHER_MAX) if words else "no words were given"
            with self.lock:
                tracked = self.state["cards"].get(box.get("key"))
            if box.get("kind") == "message":
                self.typed_elsewhere(box)
            elif box.get("home"):
                if why:
                    self.reply("Not answered: your words: {}; click Other again.".format(why))
                else:
                    self.home_answer(box["name"], box["key"].partition("/")[2], box["sha12"], None, words)
            elif tracked and (tracked["channel"], tracked["ts"]) != (box["channel"], box["ts"]):
                self.reply("Not answered: card {} was shown again; answer it on its newest message.".format(
                    card_name_in(box["key"].partition("/")[0], box["key"].partition("/")[2])))
            elif why:
                self.reply("Not answered: your words: {}; click Other again.".format(why))
            else:
                self.click(box["key"], box["sha12"], None, words)
        self.answering, self.here = False, None
        self.save_kept()

    def click(self, key, sha12, index, words):
        """A button (index) or the Other box (words) on a card's message: answered only when the card is open, its
        file is the one the message shows, and the index is one of its options."""
        space, _, cid = key.partition("/")
        with self.lock:
            tracked = dict(self.state["cards"].get(key) or {})
        name, d, entry = self.open_entry(space, cid)
        if not tracked or entry is None or entry["card"] is None:
            self.reply("Not answered: card {} is no longer open.".format(card_name_in(space, cid)))
            return self.sync(key)
        if entry["why"]:
            return self.reply("Not answered: card {} cannot be answered here: {}.".format(card_name_in(space, cid), entry["why"]))
        h = sha(entry["text"])
        if h[:12] != sha12 or h != tracked["sha"]:
            return self.show_again(key, name, "Card {} changed".format(card_name_in(space, cid)), "it is shown again")
        options = self.options(entry["card"])
        if index is not None and index >= len(options):
            return self.reply("Not answered: card {} has no option {}.".format(card_name_in(space, cid), index))
        label = pa.OTHER if index is None else options[index][0]
        self.answer({"space": space, "name": name, "directory": d}, entry, label, words, tracked.get("seen"), click=True)

    # -- the Home tab's buttons and boxes: acted on in the DM by the machine their value names --

    def home_row(self, name):
        """(row, None) of the one registry row whose space id is name, or (an older view's value) named exactly name (no
        alias, no case folding), else (None, why)."""
        found = [r for r in self.rows() if (r["space"] if SPACE_ID.fullmatch(name) else r["name"]) == name]
        if len(found) == 1:
            return found[0], None
        return None, "{} names more than one agent".format(name) if found else "no agent is named {}".format(name)

    def home_action(self, got):
        _h, kind, name, cid, sha12, index, _trigger = got[:7]
        if kind == "refresh":
            return self.refresh(got[7]["machine"])
        if kind == "fold":  # a display choice: no card, no post, no agent; the space may be another machine's
            self.state["folded"] = folded_with(self.state.get("folded") or [], name, got[7]["hide"])
            self.save_state()
            if self.primary():
                self.home_due(force=True)
            return None
        row, why = self.home_row(name)
        if row is None:
            return self.reply("Not done: {}.".format(why))
        if kind == "show":
            return self.repost(row["space"], cid, self.here)
        if kind == "opt":
            return self.home_answer(name, cid, sha12, index, None, got[8] if len(got) > 8 else None)
        if kind == "start":
            return self.start_thread(row)
        if kind == "pick":
            return self.start_thread(row, got[7]["ts"])
        if kind == "card-post":
            return self.post_from_home(row, cid, sha12)
        self.drop("home " + kind)

    def post_from_home(self, row, cid, sha12):
        """Home's Post card (a card with no live message): the card posted again in its agent's channel, else the DM,
        when it is open and its file is the one the view was made from; Home published again."""
        _name, _d, entry = self.open_entry(row["space"], cid)
        if entry is None or entry["card"] is None:
            return self.reply("Not done: card {} is no longer open.".format(card_name_in(row["space"], cid)))
        if sha(entry["text"])[:12] != sha12:
            return self.reply("Not done: card {} changed; Home shows it as it is now.".format(card_name_in(row["space"], cid)))
        self.repost(row["space"], cid, self.linked().get(row["space"]) or self.state["dm"])
        self.home_due(force=True)

    def home_root(self, row, text):
        """A top-level DM message of the listener's that a reply under goes to row's agent; its ts, or None."""
        ts = self.post(text, channel=self.here, thread=False)
        if ts is not None:
            self.keep_thread(ts, self.here, row["space"], text)
        return ts

    def refresh(self, machine):
        """A Refresh on Home (a row or a section's Needs you, of machine): this machine's statuses read again and, on
        the queue transport, its roster written at once when machine is this one, and every roster read again; the
        primary publishes Home at once. Nothing is posted and no agent is told. Another machine's Refresh reaches
        that machine through its own queue (the relay puts every click on every queue)."""
        if machine == self.token():
            self.statuses_at = None
            self.roster_write_at = None
        if self.queue:
            self.roster_check_at = self.roster_read_at = None
            self.roster_due()
        if self.primary():
            self.home_due(force=True)

    def typed_elsewhere(self, box):
        """A Message box (from an older view or message; Home no longer opens one): the person's words are never
        posted by the listener nor handed on, so they can stay their own message. The DM says where to type them: the
        box's thread, else its card's message, else the agent's channel, else the DM."""
        dm, team, link = self.state["dm"], self.config.get("team"), None
        if box.get("thread") and box.get("channel"):
            link = self.permalink(box["thread"], box["channel"])
        elif box.get("card"):
            with self.lock:
                t = dict(self.state["cards"].get("{}/{}".format(box["space"], box["card"])) or {})
            link = self.permalink(t["ts"], t["channel"]) if t.get("ts") and not t.get("gone") else None
        link = link or channel_link(self.linked().get(box["space"]), team, False) or \
            dm_link(dm, team, False, self.state.get("app"))
        self.reply("Not sent: type it yourself in {}.".format(link or "the DM"), dm)

    def start_thread(self, row, menu=None):
        """Home's Start thread (or a pick on the new command's menu, the menu message's ts): a new top-level message of
        the agent's (under its name with CUSTOMIZE) in its linked channel, else the DM, kept as its thread, for the
        person to reply under in their own words; Home published again, and a menu updated to say who was picked (one
        use). Refused while the agent is not running."""
        if not running(row) or not row["terminal"]:
            return self.reply("Not started: {} is {}.".format(row["name"], row["status"]), self.state["dm"])
        if menu is not None and menu in self.state["menus"]:
            return self.reply("Not started: that menu was used; send new again.", self.state["dm"])
        channel = self.linked().get(row["space"]) or self.state["dm"]
        text = "New thread with {}: write your message here, in this thread.".format(row["name"])
        ts = self.card_post(row["space"], row["name"], text, channel, None)
        if ts is None:
            return self.reply("Not started: {} refused it ({}).".format(channel, self.last_code), self.state["dm"])
        self.keep_thread(ts, channel, row["space"], text)
        if menu is not None:
            self.state["menus"], self.kept = (self.state["menus"] + [menu])[-THREADS_KEPT:], True
            self.update(self.state["dm"], menu, "Started a thread with {}.".format(row["name"]), [])
        self.home_due(force=True)

    def keep_waiting(self, item, waiting):
        """item in state.json's waiting list (the newest WAITING_KEPT; one dropped is told in the DM), marked with
        WAIT_EMOJI on its message, else the text waiting in its thread."""
        if item in self.state["waiting"]:
            return
        waiting_list = self.state["waiting"] + [item]
        self.state["waiting"], dropped = waiting_list[-WAITING_KEPT:], waiting_list[:-WAITING_KEPT]
        self.kept = True
        for old in dropped:
            self.mark(old, "reactions.remove")
            self.post("Not kept: your message to {} \"{}\" ({} wait at most); send it again.".format(
                old["name"], cut(one_line(old["words"]), 80), WAITING_KEPT),
                channel=self.state.get("dm"), thread=False)
        if not self.mark(item, "reactions.add"):
            self.post(waiting, channel=item["channel"], thread=item["thread"] or item["root"])

    def deliver(self, row, item):
        """Hands a Message (item, as waiting_item) to row's agent in its conversation and thread, and acknowledges it
        on its message; while the agent is not running or is blocked the item is kept in state.json's waiting list
        and the thread is told (the list keeps the newest WAITING_KEPT; one dropped is told in the DM). self.here,
        self.thread and self.event_ts are the item's. True when it is done (sent, or refused for good), False when
        kept."""
        where = item["thread"] or item["root"]
        if not running(row) or not row.get("terminal") or row["status"] == "blocked":
            self.keep_waiting(item, "Waiting: {} {}; it gets this {}.".format(
                row["name"], "is waiting on a prompt" if row["status"] == "blocked" else "is " + row["status"],
                "once it is free" if row["status"] == "blocked" else "when it is next running"))
            return False
        why = self.hand(row, item["words"], item["sent"], self.now())
        if why:
            self.post(why, channel=item["channel"], thread=where)
            return True
        self.thread = where
        self.ack(row["name"], item["words"])
        return True

    def mark(self, item, method):
        """Adds or removes the WAIT_EMOJI reaction on a kept Message's own message; True when Slack took it (an add
        already there, a remove already gone count), False without reactions:write."""
        self.scopes()
        if not self.react:
            return False
        reply = self.call(method, {"channel": item["channel"], "timestamp": item["root"], "name": WAIT_EMOJI})
        if error_code(reply) == "missing_scope":
            self.react = False
        return bool(reply.get("ok")) or error_code(reply) in ("already_reacted", "no_reaction")

    def waiting_due(self):
        """Every SCAN_EVERY s: each kept Message whose agent is now running and not blocked is handed, oldest first,
        as it would have been, and leaves the list. Never starts an agent."""
        now = self.mono()
        if not self.state["waiting"] or self.waiting_at is not None and now - self.waiting_at < SCAN_EVERY:
            return
        self.waiting_at = now
        rows = {r["space"]: r for r in self.rows()}
        for item in list(self.state["waiting"]):
            row = rows.get(item["space"])
            if row is None or not running(row) or not row.get("terminal") or row["status"] == "blocked":
                continue
            self.here, self.thread, self.event_ts, self.files = item["channel"], item["thread"], item["root"], None
            self.state["waiting"].remove(item)
            self.kept = True
            self.mark(item, "reactions.remove")
            self.deliver(row, item)
        self.here = self.thread = self.event_ts = None

    def home_answer(self, name, cid, sha12, index, words, seen12=None):
        """A Home option button (index) or the Home Other box (words): answered through answer() only when the card
        is open and answerable here, its file is the text the view was made from, and the index is an option. A push
        card's pushing label also needs seen12 to be its tracked message's seen (the facts Home showed), and answer()
        then runs only while the live check still gives that seen; a refusal shows the card again."""
        row, why = self.home_row(name)
        if row is None:
            return self.reply("Not answered: {}.".format(why))
        entry = next((e for e in pa_phone.open_cards(row["directory"]) if e["id"] == cid), None) if row["directory"] else None
        shown = pa.card_name(row["directory"], cid)
        if entry is None or entry["card"] is None:
            return self.reply("Not answered: card {} is no longer open.".format(shown))
        if entry["why"]:
            return self.reply("Not answered: card {} cannot be answered here: {}.".format(shown, entry["why"]))
        if sha(entry["text"])[:12] != sha12:
            return self.reply("Not answered: card {} changed; Home shows it as it is now.".format(shown))
        options = self.options(entry["card"])
        if index is not None and index >= len(options):
            return self.reply("Not answered: card {} has no option {}.".format(shown, index))
        label, seen = pa.OTHER if index is None else options[index][0], None
        if pa.is_push(entry["card"]) and pa_phone.runs_label(entry["card"], label):
            key = "{}/{}".format(row["space"], cid)
            with self.lock:
                t = dict(self.state["cards"].get(key) or {})
            seen = t.get("seen") if t.get("ts") and not t.get("gone") and isinstance(t.get("seen"), str) else None
            if seen is None or seen12 is None or seen[:12] != seen12:
                self.show_again(key, row["name"], "Not answered: the push facts Home showed are not the card's now",
                                "they are shown again")
                return self.home_due(force=True)
        self.answer(row, entry, label, words, seen, click=True)

    # -- aliases --

    def cmd_alias(self, args):
        if len(args) != 2:
            return self.reply("Write: alias <alias> <agent>.")
        rows = self.rows()
        row, why = self.resolve(args[1], rows)
        if row is None:
            return self.reply("Not saved: {}. Agents: {}.".format(why, self.agent_list(rows)))
        try:
            why = set_alias(args[0], row["space"], rows)
            config = None if why else read_config()
        except Refused as e:
            why = str(e)
        if why:
            return self.reply("Not saved: {}.".format(why))
        self.config = config
        self.reply("Saved: {} is {}.".format(args[0], row["name"]))

    # -- the outbox --

    def flush_outbox(self):
        """Posts waiting pa-slack-say files in name order (at most OUTBOX_CAP per space), each to its space's channel,
        else the DM, and deletes each once posted; a space with neither keeps its files. A file asking for a card
        posts that card again there (repost)."""
        box = path("outbox")
        if os.path.islink(box) or not os.path.isdir(box):
            return
        dm, linked = self.state.get("dm"), self.linked()
        names = sorted(n for n in os.listdir(box) if n.endswith(".json") and not n.startswith(".") and n not in self.skipped)
        by_space = {}
        for n in names:
            m = OUTBOX_NAME.fullmatch(n)
            by_space.setdefault(m.group(1) if m else "", []).append(n)
        by_space = {s: files for s, files in by_space.items() if linked.get(s) or dm}
        rows = None
        for space, files in by_space.items():
            if len(files) > OUTBOX_CAP:
                for n in files[:-OUTBOX_CAP]:
                    self.discard(box, n)
                rows = rows if rows is not None else self.rows()
                self.say_item(space, "{} older messages were dropped.".format(len(files) - OUTBOX_CAP), False, rows)
        for n in sorted(n for files in by_space.values() for n in files[-OUTBOX_CAP:] if n not in self.skipped):
            p = os.path.join(box, n)
            item = None
            if not os.path.islink(p) and os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        item = json.load(f)
                except (OSError, ValueError):
                    item = None
            m = OUTBOX_NAME.fullmatch(n)
            if isinstance(item, dict) and "text" not in item and "card" not in item and m \
                    and item.get("space") == m.group(1):
                if n not in self.unknown:  # a kind newer than this code: kept for the code that knows it
                    self.unknown.add(n)
                    log("outbox-unknown", n[:120])
                continue
            if isinstance(item, dict) and "card" in item:
                if not (isinstance(item["card"], str) and pa.CARD_ID.match(item["card"]) and m
                        and item.get("space") == m.group(1)):
                    self.discard(box, n, bad=True)
                    continue
                self.repost(item["space"], item["card"], self.linked().get(item["space"]) or dm)
                self.discard(box, n)  # asked once: a refused post is told, not tried again
                continue
            if isinstance(item, dict) and item.get("status") is True:
                text, ns = item.get("text"), n.split("-", 1)[0]
                line = line_of({"text": one_line(text), "at": int(ns) / 1e9, "task": item.get("task")}) \
                    if m and len(ns) <= 19 and isinstance(text, str) and not text_refusal(text, SAY_MAX) else None
                if line is None or item.get("space") != m.group(1) or "thread" in item or item.get("copy") is True:
                    self.discard(box, n, bad=True)
                    continue
                self.state.setdefault("lines", {})[item["space"]] = line  # Home only: nothing is posted
                self.kept = True
                self.discard(box, n)
                continue
            given = isinstance(item, dict) and "thread" in item  # a null thread is a bad one, not none given
            thread = item.get("thread") if given else None
            task = item.get("task") if isinstance(item, dict) else None
            if not (isinstance(item, dict) and isinstance(item.get("text"), str) and isinstance(item.get("space"), str)
                    and not text_refusal(item["text"], SAY_MAX)
                    and (task is None or isinstance(task, str) and TASK.fullmatch(task))
                    and (not given or self.thread_channel(item["space"], thread))):
                self.discard(box, n, bad=True)
                continue
            rows = rows if rows is not None else self.rows()
            posted = self.say_item(item["space"], item["text"], item.get("copy") is True, rows, thread, task)
            if posted is False:
                continue  # nowhere to post it yet
            if posted is None and self.last_code in TRANSIENT:
                break  # kept: posted again once Slack answers
            self.discard(box, n)
        self.save_kept()

    def thread_channel(self, space, thread):
        """The conversation of a kept thread of the space (its channel or the DM, as they are now), else None."""
        r = self.state["threads"].get(thread) if isinstance(thread, str) else None
        return r["channel"] if r and r["space"] == space and r["channel"] in (self.linked().get(space), self.state.get("dm")) \
            else None

    def look(self):
        if self.look_at is None or self.mono() - self.look_at >= LOOK_EVERY:
            self.looks, self.look_at = read_look(), self.mono()
        return self.looks

    def agent_look(self, space, name):
        """The emoji of an agent: the look file's for its registry name, else the default by sha(space)."""
        mine = self.look()["agents"].get(name) or {}
        return mine.get("emoji") or EMOJI[int(sha(str(space))[:8], 16) % len(EMOJI)]

    def machine_label(self, machine):
        return self.look()["machines"].get(machine) or machine

    def agent_post(self, space, name, text, channel, thread, task=None, note=""):
        """An agent's message in the DM, as top-level blocks (no attachment, which Slack folds): the body
        (md_to_mrkdwn, in sections that always expand) and a grey `machine · task` line; its text, `[<name>] <first
        line>`, is what notifications show. With CUSTOMIZE the post carries the agent's name and emoji as its sender;
        without it (or until Slack's scopes header says so) a header line names the agent. Its ts, or None."""
        self.scopes()
        emoji = self.agent_look(space, name)
        body = md_to_mrkdwn(pa_phone.clean(text)) or escape(text.strip())
        sections = [{"type": "section", "expand": True, "text": {"type": "mrkdwn", "text": p}}
                    for p in split_sections(body + escape(note))]
        where = (self.machine or self.config.get("host") or "?") + (" \u00b7 " + task if task else "")
        foot = {"type": "context", "block_id": "foot", "elements": [{"type": "mrkdwn", "text": escape(where)}]}
        first = escape("[{}] {}".format(name, cut(one_line(text.strip().split("\n")[0]), 150)))
        for customize in ((True, False) if self.customize else (False,)):
            head = [] if customize else [{"type": "section", "block_id": "head", "text": {
                "type": "plain_text", "text": "{} {}".format(emoji, name), "emoji": True} if re.search(r"[*_~`]", name)
                else {"type": "mrkdwn", "text": "{} *{}*".format(emoji, escape(name))}}]
            ts = self.post(first, channel=channel, thread=thread, raw=True,
                           blocks=head + sections + [foot],
                           extra=self.sender(space, name) if customize else None)
            if ts is not None or self.last_code != "missing_scope":
                return ts
            self.customize = False
        return ts

    def say_item(self, space, text, copy, rows, thread=None, task=None):
        """One outbox text (in thread, when given, in that thread's conversation): the agent's message (agent_post) in
        the space's channel or in the DM, with the channel's refusal when that channel refused it; --copy: the text
        alone, after a line that says it is for the person to send (both under the agent's name, card_post). In the
        channel, a text with a task and no thread goes into that task's thread (its first such message, top level,
        starts it); with no task, top level.
        The last ts, None when Slack refused, False when there is nowhere."""
        dm, note = self.state.get("dm"), ""
        channel = self.thread_channel(space, thread) if thread else self.linked().get(space)
        name = space_name(space, rows)
        if channel and channel != dm:
            mine = self.state.setdefault("tasks", {}).get(space, {}).get(task) if task and not thread else None
            if mine and self.thread_channel(space, mine) == channel:
                thread = mine
            head = self.card_post(space, name, COPY_HEAD, channel, None, thread=thread or False) if copy else None
            if copy:
                ts = self.card_post(space, name, text, channel, None, thread=thread or (head if task else False),
                                    copy=True) if head else None
            else:
                ts = self.agent_post(space, name, text, channel, thread, task)
            root = head if copy else ts
            if ts is not None:
                for t in (head, ts) if copy else (ts,):
                    self.keep_post(t, channel, space, thread or (head if copy and task else t), text)
            if ts is not None and not thread:
                self.keep_thread(root, channel, space, text)
                if task:
                    t, self.kept = self.state["tasks"].setdefault(space, {}), True
                    t.pop(task, None)
                    t[task] = root
                    for old in list(t)[:-TASKS_KEPT]:
                        del t[old]
            if ts is not None or self.last_code in TRANSIENT:
                return ts
            code = self.last_code
            if head:
                self.update(channel, head, "Not posted here ({}); it is in the DM.".format(code), [])
            note, thread = " (channel {} refused: {})".format(channel, code), None
        if not dm:
            return False
        if copy:
            head = self.card_post(space, name, COPY_HEAD + note, dm, None, thread=thread or False)
            ts = self.card_post(space, name, text, dm, None, thread=thread or False, copy=True) if head else head
        else:
            head, ts = None, self.agent_post(space, name, text, dm, thread, task, note)
        if ts:
            for t in (head, ts) if copy else (ts,):
                self.keep_post(t, dm, space, thread or t, text)
        if ts and not thread:
            self.keep_thread(ts, dm, space, text)
        return ts

    def discard(self, box, n, bad=False):
        """Deletes an outbox entry; one that is bad or cannot be deleted (a folder) is logged once and skipped."""
        if n in self.skipped:
            return
        try:
            os.unlink(os.path.join(box, n))
        except OSError:
            bad = True
            self.skipped.add(n)
        if bad:
            log("outbox-skipped", n[:120])

    def rotation(self):
        """Once a UTC day, from ROTATE_DAYS after the tokens were written: the reminder to rotate them."""
        now = self.now()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        rotated = pa.parse_stamp(self.tokens.get("rotated"))
        if rotated is None or day == self.rotation_day or now - rotated < ROTATE_DAYS * 86400 or not self.state.get("dm") \
                or not self.primary():
            return
        self.rotation_day = day
        self.reply("Tokens are {} days old; rotate them (README) by {}.".format(
            int((now - rotated) // 86400), time.strftime("%Y-%m-%dZ", time.gmtime(rotated + ROTATE_LIMIT * 86400))))

    # -- threads --

    def save_status(self):
        """status.json, written only when it changed."""
        self.status.update(customize=self.customize, react=self.react)
        if self.status == getattr(self, "_saved_status", None):
            return
        try:
            write_private(path("status.json"), self.status)
            self._saved_status = dict(self.status)
        except (OSError, Refused):
            pass

    def read_loop(self, ws):
        """Reads envelopes, acknowledging each at once; returns why the connection ended (or raises Fatal)."""
        while not self.stop.is_set():
            kind, data = ws.recv()
            if kind == "close":
                return "closed ({})".format(data)
            try:
                env = json.loads(data)
            except ValueError:
                log("not-json")
                continue
            if not isinstance(env, dict):
                continue
            eid = env.get("envelope_id")
            with self.intake:  # a reload waits: an acknowledged envelope is never lost
                if isinstance(eid, str) and eid:
                    ws.send_text(json.dumps({"envelope_id": eid}))
                if env.get("type") == "disconnect":
                    reason = str(env.get("reason") or "")[:40]
                    if reason == "link_disabled":
                        raise Fatal("link_disabled")
                    return "disconnect " + reason
                try:
                    keep = self.first_look(env)
                except Exception as e:  # noqa: BLE001 - one bad click never ends the connection
                    log("error", type(e).__name__)
                    keep = False
                if keep:
                    self.events.put(env)
        return "stopped"

    def worker(self):
        while not self.stop.is_set():
            try:
                item = self.events.get(timeout=1)
            except queue.Empty:
                item = None
            self.work(item)

    def work(self, item):
        """One queued item (or None), then the outbox, the card scan and the rotation reminder. An error is logged;
        when it stopped a message or click of the person's, they are told (the error's kind only)."""
        for step in (self.roster_due, (lambda: self.handle_item(item)) if item is not None else None, self.flush_outbox,
                     self.waiting_due, self.scan_due, self.home_due, self.rotation):
            try:
                if step:
                    step()
            except Exception as e:  # noqa: BLE001 - one bad event, outbox entry, card or reminder never stops the listener
                log("error", type(e).__name__)
                if self.answering:
                    self.answering = False
                    try:
                        self.reply("Not done: an error ({}) stopped it. Check with cards or agents before you send it "
                                   "again.".format(type(e).__name__))
                    except Exception:  # noqa: BLE001 - the reply too may fail
                        pass
            self.here = self.thread = None
        self.save_kept()  # also what a step that raised had kept
        self.save_status()
        try:
            self.reload_due()
        except Exception as e:  # noqa: BLE001 - a failed reload check leaves the running code as it is
            log("error", type(e).__name__)

    def reload_due(self):
        """Every CODE_EVERY s: when the installed code set has stood changed for CODE_SETTLE s, passes the checks and
        the listener is idle, state is written and the process execs itself onto it (a fresh `run`)."""
        now = self.mono()
        if self.code_at is not None and now - self.code_at < CODE_EVERY:
            return
        self.code_at = now
        new = code_id(self.code_files)
        if new == self.code_id:
            self.pending = self.pending_at = None
            return
        if new != self.pending:
            self.pending, self.pending_at = new, now
        if new in self.code_refused or now - self.pending_at < CODE_SETTLE or not self.idle(now):
            return
        exe, tools = sys.executable, os.path.dirname(self.code)
        why = None
        if not exe or re.search(r"\s", exe + self.code) or not re.fullmatch(r"python(3(\.\d+)?)?", os.path.basename(exe)):
            why = "interpreter or path refused"  # the push tool knows the listener by exactly this argv
        why = (why or tool_refusal(tools, True) or next(filter(None, (tool_refusal(p, False) for p in self.code_files)), None)
               or folder_refusal(tools))
        if not why and not self.imports(tools):
            why = "import failed"
        if not why and self.queue:  # the new process asks the program for the bot token: not while it cannot
            try:
                bot_tokens(self.ask("secret"), self.now())
            except (QueueFailed, Refused) as e:
                if self.code_deferred != new:
                    self.code_deferred = new
                    log("code-deferred", "{} bot token {}".format(new[:12], e.code if isinstance(e, QueueFailed) else "refused"))
                return
        with self.intake:  # the import check ran outside it: acks are never held for it
            if not why:
                if not self.idle(now):
                    return
                try:
                    self.save_state()
                    self.save_status()
                except (OSError, Refused):
                    if self.code_deferred != new:
                        self.code_deferred = new
                        log("code-deferred", "{} state not written".format(new[:12]))
                    return
                log("code-changed", "{} {}".format(self.code_id[:12], new[:12]))
                try:
                    self.execv(exe, [exe, self.code, "run"])
                    return
                except OSError:
                    why = "exec OSError"
            self.code_refused.add(new)
            log("code-refused", "{} {}".format(new[:12], why))

    def idle(self, now):
        """Nothing queued, nothing being answered, no Other box open."""
        with self.lock:
            box_open = any(now - b["issued"] < BOX_LIFE for b in self.boxes.values())
        return self.events.empty() and not self.answering and not box_open

    def connect(self):
        reply = self.api("apps.connections.open", self.tokens["app"], {})
        if not reply.get("ok"):
            code = error_code(reply)
            if code in ("invalid_auth", "not_authed", "token_revoked", "account_inactive"):
                raise Fatal(code)
            raise WSError("apps.connections.open: " + code)
        return connect_ws(str(reply.get("url") or ""))

    def run_forever(self, connect=None):
        connect = connect or self.connect
        self.save_status()  # the pid, which status reads
        threading.Thread(target=self.worker, daemon=True).start()
        delay = 1
        while not self.stop.is_set():
            started, ws = self.mono(), None
            try:
                ws = connect()
                self.status.update(connectedSince=pa.now(), lastError=None)
                why = self.read_loop(ws)
            except Fatal as e:
                self.status.update(lastError=str(e), connectedSince=None)
                self.save_status()
                log("fatal", str(e))
                self.stop.set()
                raise
            except Exception as e:  # noqa: BLE001 - any other error: reconnect
                why = type(e).__name__ + (": " + str(e)[:120] if isinstance(e, WSError) else "")
                self.status["lastError"] = why
            finally:
                if ws is not None:
                    ws.close()
            self.status["connectedSince"] = None
            self.save_status()
            log("reconnect", why)
            if why.startswith("disconnect warning") or why.startswith("disconnect refresh_requested"):
                delay = 1
                continue
            if self.mono() - started > 300:
                delay = 1
            self.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60)


def space_name(space, rows):
    return next((r["name"] for r in rows if r["space"] == space), space)


def card_name_in(space, cid):
    """Card `cid` of a space here as the person reads it (pa.card_name)."""
    return pa.card_name(pa_phone.space_folder(space), cid)


def card_path(space, cid):
    """decisions/<cid>.json of the space, or None when the space has no folder here or cid is not a card id."""
    d = pa_phone.space_folder(space)
    return os.path.join(d, "decisions", cid + ".json") if d and isinstance(cid, str) and pa.CARD_ID.match(cid) else None


def read_card(space, cid):
    """The card file as JSON (any status), or None: no such regular file (a link is never read), or not JSON."""
    p = card_path(space, cid)
    return pa.read_json_safe(p) if p and not os.path.islink(p) and os.path.isfile(p) else None


def run_push_tool(argv, timeout):
    """(exit code, JSON object or None, what it said) of pa-push-main, stdin /dev/null."""
    try:
        r = subprocess.run(["pa-push-main"] + argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True, errors="replace", timeout=timeout)
    except FileNotFoundError:
        return None, None, "pa-push-main is not installed"
    except subprocess.TimeoutExpired:
        return None, None, "pa-push-main {} did not answer in {} s".format(argv[0], timeout)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = None
    return r.returncode, out if isinstance(out, dict) else None, (r.stderr or r.stdout or "").strip()[:600]


HELP = """Commands (one per message, in this DM):
<agent>: <text>  send text to that agent
agents  the running agents (agents all: every one)
<card> is its number (c12, or 12) or its id
cards [<agent>]  the open cards, in the agent's order (25 at most per machine), each with its buttons
card <agent> <card>  one card again, with its buttons (<agent> c12 too)
show me <card>  one card (its answer if it is closed); c12 alone too
answer <agent> <card> <option> [-- <note>]  answer a card card or cards showed you here
other <agent> <card> <your words>  answer in your own words
alias <alias> <agent>  a short name for an agent
link <agent>  the app makes that agent's private channel, invites you and links it
link <agent> <channel-id>  link a private channel you made (invite the app to it first)
link <agent> #channel  the same, the channel picked from Slack's # list
unlink <agent>  its messages come to this DM again
new  a menu of the running agents: pick one to start a new thread with it
New thread (the + / ⚡ menu in Slack's message box): the same picker in a small form
the app's Home tab shows every open space and, under it, its cards, with buttons; a space's Hide/Show folds its cards
A new card is posted here in full, with a button per option and Other…; card, cards, show me and a card's
Post card on Home post it again; one click answers it. Only its newest message has live buttons. A reply in a
message's thread goes to the agent the message is from, with it quoted, and the agent answers in that thread (a
command word there is still a command). A linked channel talks to its agent: the app reads there only what
@mentions it, unless it has groups:history (README); your message there gets a 📤 once it is sent.
Edit a message you sent to an agent (within 10 min, the message less than a day old) and the agent gets the new
text as an edit; not in a private channel the app reads by @mention only."""


# ---- aliases and channels (config.json under a lock) -------------------------------------------------------------

def set_alias(alias, space, rows=None):
    """Saves alias -> space in config.json; the refusal, or None."""
    if not isinstance(alias, str) or not ALIAS.fullmatch(alias):
        return "an alias is a lower-case letter and then 1 to 31 lower-case letters, digits or -"
    if alias in WORDS:
        return "{} is a command word".format(alias)
    if isinstance(pa.card_word(alias), int):
        return "{} reads as a card number".format(alias)
    rows = pa_phone.agents() if rows is None else rows
    if any(r["name"].lower() == alias and r["space"] != space for r in rows):
        return "{} is another agent's name".format(alias)
    ensure_folder()
    with open(path("config.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = read_config()
        aliases = config["aliases"]
        if aliases.get(alias) not in (None, space):
            return "{} is taken by another agent".format(alias)
        aliases[alias] = space
        write_private(path("config.json"), config)
    return None


def set_channel(space, channel):
    """Saves space -> channel in config.json (None: removes it); the refusal, or None. A channel is one space's."""
    ensure_folder()
    with open(path("config.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = read_config()
        channels = config["channels"]
        if channel is None:
            channels.pop(space, None)
        elif any(ch == channel and s != space for s, ch in channels.items()):
            return "{} is linked to another agent; unlink it first".format(channel)
        else:
            channels[space] = channel
        write_private(path("config.json"), config)
    return None


# ---- pa-slack-say -----------------------------------------------------------------------------------------------

def say(space, text, copy=False, card=None, thread=None, task=None, status=False):
    """Writes one outbox file for the listener (text, in thread when given, with the task it is about, or a request
    to post card again; status: a status line for Home, posted nowhere); returns its path. Refused when the space,
    text, thread, task or card is not right."""
    if not isinstance(space, str) or not pa.CARD_ID.match(space) or pa_phone.space_folder(space) is None:
        raise Refused("--space must name a space on this machine")
    if task is not None and (not isinstance(task, str) or not TASK.fullmatch(task) or card is not None):
        raise Refused("--task must be a letter or digit and then up to 31 letters, digits, _ . or -, with a text")
    if thread is not None:
        r = read_state()["threads"].get(thread) if parse_ts(thread) is not None else None
        if not r or r["space"] != space:
            raise Refused("--thread must name a thread of space {}'s conversation".format(space))
    if status and (card is not None or copy or thread is not None):
        raise Refused("--status is for a text, not with --card, --copy or --thread")
    if card is not None:
        if copy:
            raise Refused("--copy is for a text, not with --card")
        folder = pa_phone.space_folder(space)
        try:
            card = pa.card_by_word(folder, card) if folder and isinstance(card, str) else card
        except pa.Problem as e:
            raise Refused(str(e))
        p = card_path(space, card)
        if p is None or os.path.islink(p) or not os.path.isfile(p):
            raise Refused("--card must name a card file of space {}".format(space))
        value = {"space": space, "card": card}
    else:
        why = text_refusal(text, SAY_MAX)
        if why:
            raise Refused("the text: " + why)
        value = {"space": space, "text": text, "copy": bool(copy)}
        if thread is not None:
            value["thread"] = thread
        if task is not None:
            value["task"] = task
        if status:
            value["status"] = True
    ensure_folder()
    box = path("outbox")
    if os.path.islink(box):
        raise Refused("the outbox is a symbolic link")
    os.makedirs(box, 0o700, exist_ok=True)
    name = "{}-{}-{}.json".format(time.time_ns(), space, secrets.token_hex(4))
    write_private(os.path.join(box, name), value)
    return os.path.join(box, name)


def main_say(argv=None, stdin=None):
    p = argparse.ArgumentParser(prog="pa-slack-say", allow_abbrev=False,
                                description="A message to the person in Slack, posted by pa-slack-live (text on stdin).")
    p.add_argument("--space", required=True)
    p.add_argument("--copy", action="store_true", help="the text alone, to copy (no [name], no formatting)")
    p.add_argument("--card", help="post this card of the space again, with its buttons (stdin is not read)")
    p.add_argument("--thread", help="the text as a reply in this thread (the ts a [Slack] reply names)")
    p.add_argument("--task", help="the task the text is about, shown under it")
    p.add_argument("--status", action="store_true",
                   help="a status line (a task started, still working, nothing new): shown on Home, not posted")
    args = p.parse_args(argv)
    why = own_space_refusal(args.space)
    if why:
        print("pa-slack-say: {}; nothing was written".format(why), file=sys.stderr)
        return 1
    if args.task is not None and (args.card is not None or not TASK.fullmatch(args.task)):
        print("pa-slack-say: --task must be a letter or digit and then up to 31 letters, digits, _ . or -, with a "
              "text; nothing was written", file=sys.stderr)
        return 1
    if args.status and (args.card is not None or args.copy or args.thread is not None):
        print("pa-slack-say: --status is for a text, not with --card, --copy or --thread; nothing was written",
              file=sys.stderr)
        return 1
    if args.card is not None and args.thread is not None:
        print("pa-slack-say: --thread is for a text, not with --card; nothing was written", file=sys.stderr)
        return 1
    if args.card is not None:
        try:
            say(args.space, None, args.copy, card=args.card)
        except Refused as e:
            print("pa-slack-say: {}; nothing was written".format(e), file=sys.stderr)
            return 1
        print("queued for the listener" + ("" if listener_running() else " (it is not running: the request waits)"))
        return 0
    raw = (stdin or sys.stdin.buffer).read(4 * SAY_MAX + 1)
    if len(raw) > 4 * SAY_MAX:  # a character is at most 4 bytes
        print("pa-slack-say: the text: it is longer than {} characters; nothing was written".format(SAY_MAX), file=sys.stderr)
        return 1
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    except UnicodeDecodeError:
        print("pa-slack-say: the text is not UTF-8; nothing was written", file=sys.stderr)
        return 1
    text = text[:-1] if text.endswith("\n") else text
    try:
        say(args.space, text, args.copy, thread=args.thread, task=args.task, status=args.status)
    except Refused as e:
        print("pa-slack-say: {}; nothing was written".format(e), file=sys.stderr)
        return 1
    print("queued for the listener" + ("" if listener_running() else " (it is not running: the message waits)"))
    return 0


# ---- the person's commands ---------------------------------------------------------------------------------------

READ = object()  # the default of ancs: read the process tree with ps


def person_refusal(env=None, ancs=READ):
    """Why the caller is not the person in their own terminal (an agent's shell or process tree), or None. ancs:
    pa_push.ancestors() (None: ps failed, refused)."""
    env = os.environ if env is None else env
    return pa_push.caller_refusal(env, pa_push.ancestors() if ancs is READ else ancs, strict=False)


def setup_refusal(env=None, ancs=READ):
    """setup: the person, and not inside Herdr (tokens are typed in their own SSH login)."""
    env = os.environ if env is None else env
    ancs = pa_push.ancestors() if ancs is READ else ancs
    why = person_refusal(env, ancs)
    if why:
        return why
    if "HC_TERMINAL_ID" in env or any(os.path.basename(str(a.get("comm") or "")).lower() in pa_push.PANEL_NAMES for a in ancs):
        return "a Herdr terminal: run setup in your own SSH login"
    return None


def host_names(hostname=socket.gethostname, fqdn=socket.getfqdn):
    """This machine's names, trimmed, lower-case, without a final dot and never empty, the ones that do not change
    with the network first: a Mac's LocalHostName (its gethostname() follows DHCP when no HostName is set), the
    host name, then the fqdn (the reverse DNS of the current address)."""
    return [n for n in (host_name(local_host_name()), host_name(hostname()), host_name(fqdn())) if n]


def local_host_name():
    """A Mac's LocalHostName, set in Sharing; "" elsewhere or when it is not set."""
    if sys.platform != "darwin":
        return ""
    try:
        r = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def host_name(name):
    return name.strip().lower().rstrip(".")


def cmd_setup(ask=input, secret=getpass.getpass, api=call_api, out=print, hostname=socket.gethostname,
              fqdn=socket.getfqdn):
    ensure_folder()
    names = host_names(hostname, fqdn)
    if not names:
        out("Refused: this machine has no host name. Nothing was saved.")
        return 1
    if os.path.lexists(path("tokens.json")):
        if ask("Tokens are saved already. Replace them? y/N ").strip().lower() not in ("y", "yes"):
            out("Nothing changed.")
            return 1
    app = secret("App-level token (xapp-...): ").strip()
    why = token_refusal("app", app)
    if why:
        out("Refused: {}. Nothing was saved.".format(why))
        return 1
    bot = secret("Bot token (xoxb-...): ").strip()
    why = token_refusal("bot", bot)
    if why:
        out("Refused: {}. Nothing was saved.".format(why))
        return 1
    user = ask("Your member id in that workspace (U...): ").strip()
    why = member_refusal(user)
    if why:
        out("Refused: {}. Nothing was saved.".format(why))
        return 1
    who = api("auth.test", bot, {})
    if not who.get("ok"):
        out("Refused: auth.test said {}. Nothing was saved.".format(error_code(who)))
        return 1
    link = api("apps.connections.open", app, {})
    if not link.get("ok"):
        out("Refused: apps.connections.open said {}. Nothing was saved.".format(error_code(link)))
        return 1
    team, enterprise, app_name = workspace_of(who)
    if not team:
        out("Refused: auth.test gave no workspace id. Nothing was saved.")
        return 1
    try:
        old = read_config()
    except Refused:
        old = {}
    moved = switch_workspace(old, team)
    write_tokens(app, bot)
    write_private(path("config.json"), {"user": user, "team": team, "enterprise": enterprise,
                                        "host": names[0], "app": app_name,
                                        "aliases": old.get("aliases") or {},
                                        "channels": {} if moved else old.get("channels") or {}})
    out("ok")
    return 0


def workspace_of(who):
    """(team, enterprise, app name) from auth.test's reply, team None when it gives none."""
    team = who.get("team_id") if isinstance(who.get("team_id"), str) and TEAM_ID.fullmatch(who["team_id"]) else None
    enterprise = who.get("enterprise_id") if isinstance(who.get("enterprise_id"), str) and \
        re.fullmatch(r"E[A-Z0-9]{2,20}", who["enterprise_id"], re.ASCII) else None
    app_name = who.get("user") if isinstance(who.get("user"), str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", who["user"]) else "app"
    return team, enterprise, app_name


def ask_value(ask, prompt, check, expected):
    """One answer, trimmed; Refused(expected) unless it is ASCII and check passes."""
    value = ask(prompt).strip()
    if not value.isascii() or not check(value):
        raise Refused(expected)
    return value


def cmd_setup_queue(ask=input, queue=None, api=call_api, out=print, hostname=socket.gethostname,
                    fqdn=socket.getfqdn):
    """setup --queue: this machine's name and the member id, checked before anything is called or written; then
    the queue program's check, the bot token (auth.test) and the rosters, and config.json written. queue: the
    program's stand-in, (op, request) -> response; None: the one the profile names."""
    ensure_folder()
    try:
        machine = ask_value(ask, "This machine's name (desktop, mac): ", MACHINE.fullmatch,
                            "a machine name is a lower-case letter and then up to 15 lower-case letters, digits or -")
        user = ask_value(ask, "Your member id in that workspace (U...): ", lambda v: member_refusal(v) is None,
                         member_refusal(""))
    except Refused as e:
        out("Refused: {}. Nothing was saved.".format(e))
        return 1
    names = host_names(hostname, fqdn)
    if not names:
        out("Refused: this machine has no host name. Nothing was saved.")
        return 1
    if queue is None:
        argv = queue_program()
        if argv is None:
            out("Refused: the profile names no queue program. Nothing was saved.")
            return 1
        queue = program_runner(argv)
    host, step = names[0], "the queue program's check"
    try:
        there, sender = check_reply(queue("check", {"machine": machine}))
        if there != machine:
            out("Refused: the queue program is set up for {}; run its setup for this machine. Nothing was saved.".format(
                pa_phone.clean(there)[:64]))
            return 1
        step = "the bot token"
        tokens = bot_tokens(queue("secret", {"machine": machine}), time.time())
        who = api("auth.test", tokens["bot"], {})
        if not who.get("ok"):
            out("Refused: auth.test said {}. Nothing was saved.".format(error_code(who)))
            return 1
        team, enterprise, app_name = workspace_of(who)
        if not team:
            out("Refused: auth.test gave no workspace id. Nothing was saved.")
            return 1
        step = "the rosters"
        entries = roster_list_reply(queue("roster-list", {"machine": machine}))
    except QueueFailed as e:
        out("Refused: {}: the queue program said {}. Nothing was saved.".format(step, e.code))
        return 1
    except Refused as e:
        out("Refused: {}. Nothing was saved.".format(e))
        return 1
    now = time.time()
    for e in entries:
        r = roster_of(e, now)
        if r and r["machine"] == machine and host_name(r["host"]) not in names:
            out("Refused: {} is used by {}; pick another name. Nothing was saved.".format(machine, r["host"]))
            return 1
    try:
        old = read_config()
    except Refused:
        old = {}
    moved = switch_workspace(old, team)
    write_private(path("config.json"), {"transport": "queue", "machine": machine, "queue": {"sender": sender},
                                        "user": user, "team": team, "enterprise": enterprise, "host": host,
                                        "app": app_name, "aliases": old.get("aliases") or {},
                                        "channels": {} if moved else old.get("channels") or {}})
    out("ok")
    return 0


def queue_tokens(config, queue, sleep=time.sleep):
    """The bot token at the start of a queue-transport run, asked again with backoff (1 to 60 s) while the program
    fails, status.json saying `queue: <code>`; a token that is not a bot token is Refused."""
    delay = 1
    while True:
        try:
            return bot_tokens(queue("secret", {"machine": config.get("machine")}), time.time())
        except QueueFailed as e:
            try:
                write_private(path("status.json"), {"pid": os.getpid(), "host": config.get("host"), "transport": "queue",
                                                    "machine": config.get("machine"), "lastError": "queue: " + e.code})
            except (OSError, Refused):
                pass
            log("bot-secret", e.code)
            sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60)


def process_args(pid):
    """The command line of process pid (ps), or None when there is none."""
    try:
        r = subprocess.run([pa_push.PS, "-o", "args=", "-p", str(int(pid))], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, errors="replace", timeout=10)
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def listener_running():
    """True when the pid the listener wrote in status.json is a running pa-slack-live run. The lock is never taken
    here, so a run that starts at the same moment still gets it."""
    try:
        pid = read_private(path("status.json")).get("pid")
    except Refused:
        return False
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    words = (process_args(pid) or "").split()
    return words[-1:] == ["run"] and any(os.path.basename(w) in pa_push.SLACK_NAMES for w in words)


def status_lines(now=None):
    running_now = listener_running()
    lines = ["running" if running_now else "stopped"]
    try:
        s = read_private(path("status.json"))
    except Refused:
        s = {}
    for key, label in (("connectedSince", "connected since"), ("lastEvent", "last event"), ("lastError", "last error")):
        value = s.get(key)
        if isinstance(value, str) and value:
            lines.append("{}: {}".format(label, pa_phone.clean(value)[:120]))
    if "customize" in s or "react" in s:
        word = {True: "yes", False: "no"}
        lines.append("scopes: customize {}, reactions {}".format(word.get(s.get("customize"), "unknown"),
                                                                 word.get(s.get("react"), "unknown")))
    if s.get("transport") == "queue":
        lines += queue_status(s, now or time.time())
    return lines


def queue_status(s, now):
    """status's lines for the queue transport; every time UTC, read against now (this machine's clock)."""
    def text(v):
        return pa_phone.clean(v)[:120] if isinstance(v, str) else "?"
    lines = ["transport: queue, machine {}{}".format(text(s.get("machine")), ", the primary" if s.get("primary") is True else "")]
    at = s.get("relaySeen")
    if is_number(at):
        lines.append("relay seen {}".format(shown_time(at, now)) + (
            "" if now - at <= 1500 else ", relay silent since {}".format(shown_time(at, now))))
    if is_number(s.get("lastQueued")):
        lines.append("last queued {}".format(shown_time(s["lastQueued"], now)))
    for key, label in (("queueError", "last queue error"), ("rosterError", "last roster error")):
        if isinstance(s.get(key), str):
            lines.append("{}: {}".format(label, text(s[key])))
    if is_number(s.get("senderRefused")) and s["senderRefused"] > 0:
        lines.append("refused by the sender check: {}".format(int(s["senderRefused"])))
    for r in s.get("rosters") if isinstance(s.get("rosters"), list) else []:
        if isinstance(r, dict) and is_number(r.get("modified")):
            code = r.get("code") if isinstance(r.get("code"), str) and SHA12.fullmatch(r["code"]) else None
            mine = s.get("code") if isinstance(s.get("code"), str) and SHA12.fullmatch(s["code"]) else None
            lines.append("{} (host {}): {} {}, code {}".format(
                text(r.get("machine")), text(r.get("host")), "seen" if now - r["modified"] <= FRESH else "not seen since",
                shown_time(r["modified"], now), "older" if code is None else code + (" (other code)" if code != mine else "")))
    if isinstance(s.get("rosterClash"), str):
        lines.append("{} also writes roster {}".format(text(s["rosterClash"]), text(s.get("machine"))))
    if is_number(s.get("rosterLeftOut")):
        lines.append("roster: {} agents left out (over {} bytes)".format(int(s["rosterLeftOut"]), ROSTER_MAX))
    if isinstance(s.get("rosterFull"), str):
        lines.append("roster: only the first {} bytes are shared ({})".format(ROSTER_HEAD_MAX, text(s["rosterFull"])))
    return lines


def cmd_run(hostname=socket.gethostname, fqdn=socket.getfqdn, queue=None, sleep=time.sleep):
    config = read_config()
    if host_name(config["host"]) not in host_names(hostname, fqdn):
        raise Refused("this machine is not {} (the host setup saved): one listener per app".format(config["host"]))
    ensure_folder()
    lock = open(path("listener.lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise Refused("another pa-slack-live run holds the lock on this machine")
    if config.get("transport") == "queue":
        queue = queue or program_runner(queue_program())
        lst = Listener(config, queue_tokens(config, queue, sleep), queue=queue)
        source = QueueSource(lst)
        return lst.run_forever(lambda: source)
    tokens = read_tokens()
    Listener(config, tokens).run_forever()


def own_space_refusal(space, env=None):
    """alias --space: the caller must be that space's Project Agent (its terminal is HC_TERMINAL_ID)."""
    env = os.environ if env is None else env
    d = pa_phone.space_folder(space)
    info = pa.read_json_safe(os.path.join(d, "agent.json")) if d else None
    terminal = env.get("HC_TERMINAL_ID")
    if not isinstance(info, dict) or not terminal or pa.local_id(terminal) != info.get("terminal"):
        return "only the Project Agent of space {} may name it".format(space)
    return None


def main(argv=None):
    p = argparse.ArgumentParser(prog=NAME, allow_abbrev=False, description="The person's live Slack DM for the Project Agents.")
    sub = p.add_subparsers(dest="action")
    sub.required = True
    sub.add_parser("setup").add_argument("--queue", action="store_true", help="the queue transport")
    for name in ("start", "stop", "status", "run"):
        sub.add_parser(name)
    a = sub.add_parser("alias")
    a.add_argument("alias")
    a.add_argument("--space", required=True)
    args = p.parse_args(argv)
    try:
        if args.action == "status":
            print("\n".join(status_lines()))
            return 0
        if args.action == "alias":
            why = own_space_refusal(args.space) or set_alias(args.alias, args.space)
            if why:
                raise Refused(why)
            print("saved: {} is space {}".format(args.alias, args.space))
            return 0
        why = setup_refusal() if args.action == "setup" else person_refusal()
        if why:
            print("{}: {}; only the person runs {}".format(NAME, why, args.action), file=sys.stderr)
            return 3
        if args.action == "setup":
            return cmd_setup_queue() if args.queue else cmd_setup()
        if args.action == "start":
            if read_config().get("transport") != "queue":
                read_tokens()
            return subprocess.call(["hc", "run", "--bg", "--keep", "--no-parent", "--name", NAME, "--", NAME, "run"],
                                   stdin=subprocess.DEVNULL)
        if args.action == "stop":
            return subprocess.call(["hc", "kill", NAME], stdin=subprocess.DEVNULL)
        cmd_run()
        return 0
    except Refused as e:
        print("{}: {}".format(NAME, e), file=sys.stderr)
        return 1
    except Fatal as e:
        print("{}: Slack said {}; stopped".format(NAME, e), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main_say() if os.path.basename(sys.argv[0]) == "pa-slack-say" else main())

#!/usr/bin/env python3
"""pa-slack-live: the person's Slack DM and private channels with their own Slack app, live, for the Project Agents
on this machine. pa-slack-say: a Project Agent's message to the person there. Python standard library only (3.7+).

  pa-slack-live setup                    the person, in their own SSH login: tokens (no echo), member id; checks them
  pa-slack-live start | stop             the person: the listener in a kept Herdr terminal named pa-slack-live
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
"""
import argparse
import base64
import fcntl
import getpass
import hashlib
import json
import os
import queue
import random
import re
import secrets
import socket
import ssl
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True  # keep tools/ free of caches
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import pa  # noqa: E402
import pa_phone  # noqa: E402
import pa_push  # noqa: E402

NAME = "pa-slack-live"  # the command, and the listener's terminal name
API = "https://slack.com/api/"
MEMBER = re.compile(r"[UW][A-Z0-9]{8,11}", re.ASCII)
TOKEN_BODY = re.compile(r"[A-Za-z0-9-]{10,300}", re.ASCII)
PREFIX = {"app": "xapp-", "bot": "xoxb-"}
TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", re.ASCII)
ALIAS = re.compile(r"[a-z][a-z0-9-]{1,31}", re.ASCII)
DM_ID = re.compile(r"D[A-Z0-9]{2,20}", re.ASCII)
CHANNEL_ID = re.compile(r"[CG][A-Z0-9]{8,11}", re.ASCII)
SLACK_ERROR = re.compile(r"[a-z_]{1,64}", re.ASCII)
WORDS = ("help", "agents", "cards", "card", "answer", "other", "alias", "link", "unlink")
CARD_WORDS = ("card", "answer", "other")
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
BOX_LIFE = 600  # seconds an Other box's token is good (monotonic)
BOX_TIMEOUT = 2.5  # seconds for views.open: Slack's trigger_id lives about 3 s
MAX_BUTTONS = 24  # option buttons on one card message: an actions block holds 25 elements, one is Other
OUTBOX_CAP = 30  # files waiting per space
CODE_EVERY = 30  # seconds between reads of the code set (monotonic)
CODE_SETTLE = 60  # seconds a changed code id must stay the same before a reload (monotonic)
CARDS_SHOWN = 5  # card messages one cards command posts
THREADS_KEPT, QUOTE_MAX = 500, 300  # messages a thread reply can answer, and the characters of each kept
POST_GAP = 1.1  # seconds between Slack writes
IDLE = 120  # seconds with no frame before the connection is dropped
MAX_MESSAGE = 1 << 20  # bytes of one WebSocket message
ROTATE_DAYS, ROTATE_LIMIT = 80, 90
EDIT_REPLY = 600  # seconds between replies to edits, per conversation
OUTBOX_NAME = re.compile(r"\d+-(.+)-[0-9a-f]{8}\.json")  # <ns epoch>-<space>-<random>.json
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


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


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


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
    threads = {}
    for ts, r in s["threads"].items() if isinstance(s.get("threads"), dict) else ():
        if parse_ts(ts) is not None and isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("channel", "space", "text")):
            threads[ts] = {k: r[k] for k in ("channel", "space", "text")}
    return {"dm": dm, "highWater": high, "seen": seen, "cards": cards,
            "threads": dict(list(threads.items())[-THREADS_KEPT:])}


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


# ---- Slack's Web API (HTTPS, the token only in the Authorization header) -----------------------------------------

def tls_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is returned as it is, never followed: urllib would send the Authorization header to the new place."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def https_opener():
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls_context()), NoRedirect())


def _open(req, timeout):
    try:
        with https_opener().open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(MAX_MESSAGE)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(MAX_MESSAGE)


OPENER = _open  # (request, timeout) -> (status, headers, body); the tests' seam


def error_code(reply):
    code = reply.get("error") if isinstance(reply, dict) else None
    return code if isinstance(code, str) and SLACK_ERROR.fullmatch(code) else "unknown_error"


def call_api(method, token, body=None, timeout=30):
    """Slack's reply to POST <method> as a dict; {"ok": false, "error": ...} for HTTP errors, 429 (with
    retry_after), a redirect (never followed) and any failure to get a reply (error "network")."""
    req = urllib.request.Request(API + method, data=json.dumps(body or {}).encode("utf-8"), method="POST",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json; charset=utf-8"})
    try:
        status, headers, raw = OPENER(req, timeout)
    except Exception:  # noqa: BLE001 - OSError, http.client's errors, anything: Slack did not answer
        return {"ok": False, "error": "network"}
    if 300 <= status < 400:
        return {"ok": False, "error": "redirect"}
    if status == 429:
        try:
            wait = int({k.lower(): v for k, v in headers.items()}.get("retry-after"))
        except (TypeError, ValueError):
            wait = 30
        return {"ok": False, "error": "ratelimited", "retry_after": max(1, min(wait, 3600))}
    try:
        reply = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return {"ok": False, "error": "bad_response"}
    return reply if isinstance(reply, dict) else {"ok": False, "error": "bad_response"}


# ---- the WebSocket client (RFC 6455, client side) ----------------------------------------------------------------

class WSError(Exception):
    pass


def encode_frame(opcode, payload, mask=True, fin=True):
    """One frame; a client's frames are masked."""
    head = bytes([(0x80 if fin else 0) | opcode])
    n, bit = len(payload), 0x80 if mask else 0
    if n < 126:
        head += bytes([bit | n])
    elif n < 1 << 16:
        head += bytes([bit | 126]) + struct.pack("!H", n)
    else:
        head += bytes([bit | 127]) + struct.pack("!Q", n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


class WebSocket:
    """Text messages over a connected socket (TLS or a test's socketpair) after handshake()."""

    def __init__(self, sock, buffered=b""):
        self.sock, self.buf, self.send_lock = sock, buffered, threading.Lock()

    def _read(self, n):
        while len(self.buf) < n:
            got = self.sock.recv(max(65536, n - len(self.buf)))
            if not got:
                raise WSError("the connection closed")
            self.buf += got
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, opcode, payload):
        with self.send_lock:
            self.sock.sendall(encode_frame(opcode, payload))

    def send_text(self, text):
        self.send(0x1, text.encode("utf-8"))

    def frame(self):
        b0, b1 = self._read(2)
        fin, opcode, n = bool(b0 & 0x80), b0 & 0x0F, b1 & 0x7F
        if b0 & 0x70:
            raise WSError("reserved bits set")
        if b1 & 0x80:
            raise WSError("a server frame is masked")
        if n == 126:
            n = struct.unpack("!H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._read(8))[0]
        if opcode >= 0x8 and (n > 125 or not fin):
            raise WSError("a control frame is too long or fragmented")
        if n > MAX_MESSAGE:
            raise WSError("a frame is larger than {} bytes".format(MAX_MESSAGE))
        return fin, opcode, self._read(n)

    def recv(self):
        """("text", str) or ("close", code); pings are answered, pongs and binary messages skipped."""
        parts, kind, size = [], None, 0
        while True:
            fin, opcode, data = self.frame()
            if opcode == 0x9:
                self.send(0xA, data)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                code = struct.unpack("!H", data[:2])[0] if len(data) >= 2 else 1005
                try:
                    self.send(0x8, data[:2])
                except OSError:
                    pass
                return "close", code
            if opcode in (0x1, 0x2):
                if kind is not None:
                    raise WSError("a new message began inside a fragmented one")
                kind = opcode
            elif opcode == 0x0:
                if kind is None:
                    raise WSError("a continuation frame with no message")
            else:
                raise WSError("unknown opcode {}".format(opcode))
            size += len(data)
            if size > MAX_MESSAGE:
                raise WSError("a message is larger than {} bytes".format(MAX_MESSAGE))
            parts.append(data)
            if fin:
                body, was = b"".join(parts), kind
                parts, kind, size = [], None, 0
                if was == 0x1:
                    try:
                        return "text", body.decode("utf-8")
                    except UnicodeDecodeError:
                        raise WSError("a text message is not UTF-8")

    def close(self):
        try:
            self.send(0x8, struct.pack("!H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def handshake(sock, host, target, key=None):
    """The opening handshake on a connected socket; returns the WebSocket. WSError when the reply is not 101 with
    the right Sec-WebSocket-Accept."""
    key = key or base64.b64encode(os.urandom(16)).decode("ascii")
    sock.sendall(("GET {} HTTP/1.1\r\nHost: {}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  "Sec-WebSocket-Key: {}\r\nSec-WebSocket-Version: 13\r\n\r\n").format(target, host, key).encode("ascii"))
    data = b""
    while b"\r\n\r\n" not in data:
        got = sock.recv(4096)
        if not got:
            raise WSError("the connection closed during the handshake")
        data += got
        if len(data) > 16384:
            raise WSError("the handshake reply is too long")
    head, rest = data.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    if not re.match(r"HTTP/1\.1 101\b", lines[0]):
        raise WSError("the handshake was refused ({})".format(lines[0][:80]))
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    want = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
    if headers.get("sec-websocket-accept") != want:
        raise WSError("the handshake's Sec-WebSocket-Accept is wrong")
    return WebSocket(sock, rest)


def host_header(url):
    """The handshake's Host: the host name, and the port when it is not 443."""
    u = urllib.parse.urlsplit(url)
    return u.hostname if u.port in (None, 443) else "{}:{}".format(u.hostname, u.port)


def connect_ws(url):
    """A WebSocket to Slack's wss:// URL: TLS with the certificate and host name checked."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "wss" or not u.hostname:
        raise WSError("not a wss:// URL")
    raw = socket.create_connection((u.hostname, u.port or 443), timeout=30)
    sock = None
    try:
        sock = tls_context().wrap_socket(raw, server_hostname=u.hostname)
        ws = handshake(sock, host_header(url), (u.path or "/") + ("?" + u.query if u.query else ""))
    except Exception:
        (sock or raw).close()
        raise
    sock.settimeout(IDLE)
    return ws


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


def escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


SLACK_BULLETS = ("\u2022", "\u25e6", "\u25aa")
EM = "\u2003"  # Slack drops plain leading spaces; an em space keeps an item's indent


def to_mrkdwn(text):
    """Text in the card text convention (pa.card_blocks) as Slack draws it: items with a bullet by depth, numbers
    kept, indents as em spaces, one blank line per paragraph break. Not escaped: escape() comes after."""
    out = []
    for b in pa.card_blocks(text):
        lead = EM * 2 * b["depth"]
        out.append("" if b["kind"] == "break" else lead + SLACK_BULLETS[b["depth"]] + " " + b["text"] if b["kind"] == "item"
                   else lead + b["mark"] + ". " + b["text"] if b["kind"] == "num" else lead + b["text"])
    return "\n".join(out)


def parse_ts(value):
    """Slack's ts ("1734444300.000200", UTC epoch) as a float, else None."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{9,11}\.\d{1,6}", value, re.ASCII):
        return None
    return float(value)


def shown_time(epoch, now):
    """`14:05Z`, with the date when it is not today (UTC); `unknown time` when there is none."""
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
        return "unknown time"
    day = time.strftime("%Y-%m-%d", time.gmtime(epoch))
    clock = time.strftime("%H:%MZ", time.gmtime(epoch))
    return clock if day == time.strftime("%Y-%m-%d", time.gmtime(now)) else "{} {}".format(day, clock)


def first_word(text):
    words = text.split()
    w = words[0].lower() if words else ""
    return w[:-1] if w.endswith((".", ":")) else w


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cut(text, limit):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def one_line(text):
    return " ".join(pa_phone.clean(text).split())


def command_note(body):
    """What 'Sent to <agent>.' adds for words the agent's terminal reads as a command."""
    return " Note: " + pa_phone.WARN_COMMAND + "." if body[:1] in ("/", "!", "#") else ""


def button_text(label):
    return cut(one_line(label), 72)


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


class Listener:
    """Events in, posts out. api(method, token, body[, timeout]) is call_api; now is the wall clock (UTC epoch), mono
    the monotonic clock; push_tool(argv, timeout) runs pa-push-main with stdin /dev/null. Two threads: the reader
    (read_loop: acks, and the Other box) and the worker (everything else); self.lock guards cards, boxes and the
    envelope ids the reader reads."""

    def __init__(self, config, tokens, api=call_api, now=time.time, mono=time.monotonic, sleep=time.sleep,
                 push_tool=None, state=None, execv=os.execv, imports=import_check, code=__file__):
        self.config, self.tokens, self.api = config, tokens, api
        self.execv, self.imports = execv, imports
        self.code = os.path.realpath(code)
        self.code_files = code_set(code)  # fixed for the process: what a later install is compared with
        self.code_id = code_id(self.code_files)
        self.code_at = self.pending = self.pending_at = None
        self.code_refused = set()
        self.code_deferred = None  # the id whose state write failed, logged once; tried again on the next check
        self.now, self.mono, self.sleep = now, mono, sleep
        self.push_tool = push_tool or run_push_tool
        self.state = state or read_state()
        self.state.setdefault("cards", {})
        self.state.setdefault("threads", {})  # ts -> {channel, space, text}: messages a thread reply can answer
        self.seen = set(self.state["seen"])
        self.shown = {}  # (space, card) -> (the card file's text the person was shown, the push check's seen)
        self.post_lock, self.last_post, self.last_code = threading.Lock(), None, None
        self.lock, self.boxes, self.envelopes = threading.Lock(), {}, []
        self.last_edit_reply, self.warned_split, self.rotation_day, self.last_scan = {}, False, None, None
        self.answering = False  # a message or click of the person's is being handled
        self.skipped = set()  # outbox names that cannot be deleted
        self.unknown = set()  # outbox names of a kind this code does not know: kept for newer code
        self.refused = {}  # key -> what the DM is told: cards whose channel refused their post for good
        self.used = []  # Other tokens already submitted (a repeat is dropped)
        self.here = None  # the conversation being answered; None: the saved DM
        self.thread = None  # the thread of the message being answered (its first message's ts), else None
        self.event_ts = None  # the ts of the person's message being answered
        self.kept = False  # a thread was kept since state.json was last written
        self.stop, self.events = threading.Event(), queue.Queue()
        self.intake = threading.Lock()  # the reader holds it from an ack until the envelope is queued or done
        self.status = {"pid": os.getpid(), "host": config.get("host"), "connectedSince": None, "lastEvent": None,
                       "lastError": None}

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
        if not reply.get("ok"):
            self.status["lastError"] = error_code(reply)
            log(method + "-failed", error_code(reply))
        return reply

    def post(self, text, copy=False, channel=None, blocks=None, raw=False, thread=None):
        """One message to channel (default: the conversation being answered, else the saved DM), in thread (default:
        the thread being answered, in its conversation; False: not in a thread); its ts (a string), or None with
        Slack's error in last_code. raw: text is already escaped by the caller."""
        channel = channel or self.here or self.state.get("dm")
        if not channel:
            self.last_code = "no_conversation"
            return None
        body = {"channel": channel, "text": text if raw else escape(text)}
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

    def save_kept(self):
        if self.kept:
            self.save_state()

    def keep_thread(self, ts, channel, space, text):
        """A message a thread reply may answer: one the listener posted for a space, or the person's own. Written to
        state.json at the end of the pass (save_kept)."""
        threads = self.state["threads"]
        threads.pop(ts, None)
        threads[ts] = {"channel": channel, "space": space, "text": cut(one_line(text), QUOTE_MAX)}
        for old in list(threads)[:-THREADS_KEPT]:
            del threads[old]
        self.kept = True

    def thread_root(self):
        """The kept first message of the thread being answered, when it is in this conversation; else None."""
        r = self.state["threads"].get(self.thread) if self.thread else None
        return r if r and r["channel"] == self.here else None

    def linked(self):
        return linked_channels(self.config, self.state.get("dm"))[0]

    # -- envelopes and events --

    def drop(self, why):
        log("dropped", why)

    def handle_item(self, item):
        """A queued envelope, or the reader thread's ("tell", conversation, text)."""
        self.here = self.thread = None
        if isinstance(item, tuple):
            return self.reply(item[2], item[1])
        return self.handle_envelope(item)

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
        if not isinstance(ev, dict) or ev.get("type") != "message":
            return self.drop("not a message")
        channel, dm, space = ev.get("channel"), self.state.get("dm"), None
        if ev.get("channel_type") == "im":
            here = channel == dm if dm else isinstance(channel, str) and DM_ID.fullmatch(channel) is not None
        elif ev.get("channel_type") == "group":
            space = next((s for s, ch in self.linked().items() if ch == channel), None)
            here = space is not None
        else:
            return self.drop("conversation")
        by_bot = any(k in ev for k in ("bot_id", "bot_profile", "app_id", "hidden"))
        if "subtype" in ev:
            m = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            if ev.get("subtype") == "message_changed" and here and (dm or space) and not by_bot \
                    and m.get("user") == self.config["user"] and not any(k in m for k in ("bot_id", "bot_profile", "app_id")):
                self.remember(event_id, None)
                last = self.last_edit_reply.get(channel)
                if last is None or self.mono() - last > EDIT_REPLY:
                    self.last_edit_reply[channel] = self.mono()
                    self.reply("Edits are not read; send a new message.", channel)
                return
            return self.drop("subtype")
        if by_bot or ev.get("user") != self.config["user"] or not here or not isinstance(ev.get("text"), str):
            return self.drop("sender")
        ts, high = parse_ts(ev.get("ts")), self.state["highWater"].get(channel, 0.0)
        if ts is not None and ts < high:
            self.remember(event_id, None)
            return self.reply("Not acted on: your message sent {} arrived after a later message; send it again.".format(
                shown_time(ts, self.now())), channel)
        if ts is None or ts <= high:
            return self.drop("replay")
        new_dm = space is None and not dm
        if new_dm:
            self.state["dm"] = channel
        self.remember(event_id, ts, channel)
        self.status["lastEvent"] = pa.now()
        if new_dm:
            self.reply("This DM is {} (saved).".format(channel))
        thread = ev.get("thread_ts")  # a reply in a thread names the thread's first message, not itself
        self.answering, self.here, self.event_ts = True, channel, ev["ts"]
        self.thread = thread if parse_ts(thread) is not None and thread != ev["ts"] else None
        if space is None:
            self.message(ev, ts)
        else:
            self.channel_message(space, ev, ts)
        self.answering, self.here, self.thread = False, None, None
        self.save_kept()

    def remember(self, event_id, ts, conversation=None):
        self.seen.add(event_id)
        self.state["seen"] = (self.state["seen"] + [event_id])[-SEEN_KEPT:]
        self.seen = set(self.state["seen"])
        if ts is not None:
            self.state["highWater"][conversation] = ts
        self.save_state()

    def message(self, ev, ts):
        now = self.now()
        if ev.get("files") or ev.get("attachments"):
            return self.reply("Files are not relayed.")
        text = render(ev["text"])
        why = text_refusal(text)
        if why:
            return self.reply("Not delivered: {}.".format(why))
        if now - ts > RELAY_AGE:
            return self.reply("Not delivered (sent {}, older than 10 min): resend it.".format(shown_time(ts, now)))
        self.dispatch(text, ts, now)

    def channel_message(self, space, ev, ts):
        """A message in a linked channel: all of it to that space's agent; only a failure is answered."""
        now = self.now()
        if ev.get("files") or ev.get("attachments"):
            return self.reply("Files are not relayed.")
        text = render(ev["text"])
        why = text_refusal(text)
        if why:
            return self.reply("Not delivered: {}.".format(why))
        if now - ts > RELAY_AGE:
            return self.reply("Not delivered (sent {}, older than 10 min): resend it.".format(shown_time(ts, now)))
        row = next((r for r in self.rows() if r["space"] == space), None)
        why = self.hand(row, text, ts, now) if row else "Not sent: this channel's agent is not on this machine."
        if why:
            self.reply(why)

    def dispatch(self, text, ts, now):
        word, words = first_word(text), text.split()
        if word in CARD_WORDS and now - ts > CARD_AGE:
            return self.reply("Not acted on (sent {}, older than 2 min): send it again.".format(shown_time(ts, now)))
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
        root = self.thread_root()
        if root:  # a reply to a message of a space's: all of it to that space's agent
            row = next((r for r in self.rows() if r["space"] == root["space"]), None)
            body = text.strip()
            why = self.hand(row, body, ts, now) if row else "Not sent: this thread's agent is not on this machine."
            return self.reply(why or "Sent to {}.{}".format(row["name"], command_note(body)))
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
        return ", ".join(out) or "none running"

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
        if not rows:
            return self.reply("No Project Agents on this machine.")
        aliases = self.config.get("aliases") or {}
        linked, twice = linked_channels(self.config, self.state.get("dm"))
        lines = []
        for r in rows if every else [r for r in rows if running(r)]:
            mine = sorted(a for a, s in aliases.items() if s == r["space"])
            lines.append(escape("{}{}: {}, {} open card{}".format(
                r["name"], " ({})".format(", ".join(mine)) if mine else "", r["status"], len(r["cards"]),
                "" if len(r["cards"]) == 1 else "s")) + (", channel <#{}>".format(linked[r["space"]]) if r["space"] in linked else ""))
        lines = lines or ["No running agents. agents all lists every one."]
        # The only markup posted: a mention of a channel id linked_channels admitted (CHANNEL_ID); the rest is escaped.
        lines += ["channel <#{}> is linked to two agents: unlink one".format(ch) for ch in twice]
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
        root, reply_to = self.thread_root(), ""
        if self.thread:
            reply_to = " (reply in thread {}{})".format(self.thread, ' to: "{}"'.format(root["text"]) if root and root["text"] else "")
        ok, said = pa_phone.send(row["terminal"], "[Slack] (sent {}){} {}".format(shown_time(ts, now), reply_to, body))
        if not ok:
            return "Not sent: {}: {}.".format(row["name"], said[:300])
        if not self.thread:
            self.keep_thread(self.event_ts, self.here, row["space"], body)
        elif root is None:  # the agent may answer in this thread now
            self.keep_thread(self.thread, self.here, row["space"], "")
        return None

    def relay(self, text, ts, now):
        rows = self.rows()
        m = re.match(r"([^\s:]*):(.*)\Z", text, re.S)
        if not m:
            return self.reply("Not delivered: write <agent>: <text>, or help. Agents: {}.".format(self.agent_list(rows)))
        row, why = self.resolve(m.group(1), rows)
        body = m.group(2).strip()
        if row is None or not body:
            return self.reply("Not delivered: {}. Agents: {}.".format(why or "no text after the :", self.agent_list(rows)))
        why = self.hand(row, body, ts, now)
        self.reply(why or "Sent to {}.{}".format(row["name"], command_note(body)))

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
        if len(args) != 2:
            return self.reply("Write: link <agent> <channel-id>.")
        rows = self.rows()
        row, why = self.resolve(args[0], rows)
        if row is None:
            return self.reply("Not linked: {}. Agents: {}.".format(why, self.agent_list(rows)))
        channel = args[1]
        if not CHANNEL_ID.fullmatch(channel):
            return self.reply("Not linked: {} is not a channel id (C or G and then 8 to 11 capital letters or digits: the "
                              "channel's details, About, Channel ID).".format(channel[:80]))
        if channel == self.state.get("dm"):
            return self.reply("Not linked: {} is this DM.".format(channel))
        other = next((s for s, ch in (self.config.get("channels") or {}).items() if ch == channel and s != row["space"]), None)
        if other is not None:
            name = space_name(other, rows)
            return self.reply("Not linked: {} is linked to {}; unlink {} first.".format(channel, name, name))
        if self.post("Linked: this channel talks to {}.".format(row["name"]), channel=channel) is None:
            if self.last_code in ("not_in_channel", "channel_not_found"):
                return self.reply("Not linked: invite the app first (/invite @{}) and check the id.".format(self.config.get("app")))
            return self.reply("Not linked: {}.".format(self.last_code))
        why = self.save_channel(row["space"], channel)
        self.reply("Not linked: {}.".format(why) if why else "Linked {} to {}.".format(row["name"], channel))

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
        entries = [(r, e) for r in rows for e in r["cards"]]
        entries.sort(key=lambda re_: str((re_[1]["card"] or {}).get("created") or ""), reverse=True)
        if not entries:
            return self.reply("No open cards.")
        shown = [(r, e) for r, e in entries if e["card"] is not None][:CARDS_SHOWN]
        for r, e in shown:
            self.repost(r["space"], e["id"], self.here)
        rest = ["{} {}{}".format(r["name"], e["id"], " ({})".format(e["why"]) if e["card"] is None else "")
                for r, e in entries if (r, e) not in shown]
        if rest:
            self.reply(cut("{} more: {}; card <agent> <id> shows one.".format(len(rest), ", ".join(rest)), CHUNK - 1))

    def find_card(self, target, cid):
        """(row, entry, why) for an open, answerable card of an agent."""
        rows = self.rows()
        row, why = self.resolve(target, rows)
        if row is None:
            return None, None, "{}. Agents: {}.".format(why, self.agent_list(rows))
        if not isinstance(cid, str) or not pa.CARD_ID.match(cid):
            return row, None, "{} is not a card id.".format(cid[:80] if isinstance(cid, str) else "")
        entry = next((e for e in row["cards"] if e["id"] == cid), None)
        if entry is None:
            return row, None, "No open card {} in {}.".format(cid, row["name"])
        if entry["why"]:
            return row, None, "Card {} is not answerable here: {}.".format(cid, entry["why"])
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
            return self.reply("Write: card <agent> <card-id>.")
        rows = self.rows()
        row, why = self.resolve(args[0], rows)
        if row is None:
            return self.reply("{}. Agents: {}.".format(why, self.agent_list(rows)))
        cid = args[1]
        if not pa.CARD_ID.match(cid):
            return self.reply("{} is not a card id.".format(cid[:80]))
        if not any(e["id"] == cid for e in row["cards"]) and read_card(row["space"], cid) is None:
            return self.reply("No card {} in {}.".format(cid, row["name"]))
        self.repost(row["space"], cid, self.here)

    def seen_card(self, row, entry):
        """(text, seen) the person was shown when it is the card file as it is now; else None, after showing it
        again or saying to read it first."""
        shown = self.shown.get((row["space"], entry["id"]))
        if shown is None:
            self.reply("Read it first: card {} {}.".format(row["name"], entry["id"]))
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
            return self.reply("Write: answer <agent> <card-id> <option> [-- <note>].")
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
                               "No option {1} on {0}. Options: {2}.").format(entry["id"], label, ", ".join(l for l, _d in options)))
        note = note.strip() if sep else None
        if note and len(note) > pa.OTHER_MAX:
            return self.reply(pa.OTHER_TOO_LONG)
        self.answer(row, entry, found[0], note or None, shown[1])

    def cmd_other(self, text):
        words = text.split(None, 3)
        if len(words) < 4 or not words[3].strip():
            return self.reply("Write: other <agent> <card-id> <your words>.")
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
            notice, _unknown = pa_phone.push_notice(cid, c, label, note, code, out, said)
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
                what, name, key.partition("/")[2]))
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
            self.reply("{} {}.".format(entry["id"], what))
        self.tell(row, pa.panel_notice(entry["id"], saved))
        return True

    # -- card messages: posted once, then kept in step with the card file --

    def spaces(self):
        """[(space, name, directory)] of the registry's spaces that have a folder here (no hc calls)."""
        reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json"))
        listed = reg.get("agents") if isinstance(reg, dict) else None
        out, had = [], set()
        for a in listed if isinstance(listed, list) else []:
            d = pa_phone.space_folder(a.get("space")) if isinstance(a, dict) else None
            if d and a["space"] not in had:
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
        """Posts each open card that has no message yet (to its space's channel, else the DM), re-renders a message
        whose card file changed, and closes the message of a card that is no longer open."""
        dm, linked, changed, live = self.state.get("dm"), self.linked(), False, set()
        for space, name, d in self.spaces():
            for entry in pa_phone.open_cards(d):
                if entry["card"] is None:
                    continue  # not a card (a link, a bad name, not a JSON object): never posted
                key = "{}/{}".format(space, entry["id"])
                live.add(key)
                with self.lock:
                    tracked = self.state["cards"].get(key)
                if tracked is None:
                    note = self.refused.get(key)
                    channel = dm if note else linked.get(space) or dm
                    changed = bool(channel) and self.post_card(key, space, name, entry, channel, note) or changed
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
        """Posts the card's message to channel. A channel that refuses it for good sends it to the DM; when the DM
        refuses it too, the person is told once and the card is not posted again (gone). note: said in the DM after
        the post. True when the state changed."""
        dm, cid = self.state.get("dm"), entry["id"]
        text, blocks, seen = self.render_card(space, name, entry, channel == dm)
        ts = self.post(text, channel=channel, blocks=blocks, thread=False)  # a card is a thread's root, never in one
        if ts is None:
            code = self.last_code
            if code in TRANSIENT:
                return False
            if channel != dm:
                self.refused[key] = "Card {} of {}: channel {} refused it ({}); it is posted here.".format(cid, name, channel, code)
                return bool(dm) and self.post_card(key, space, name, entry, dm, self.refused[key])
            ts, seen, note = "", None, "Card {0} of {1} could not be posted ({2}); answer it with card {1} {0} or in the " \
                                       "panel.".format(cid, name, code)
        with self.lock:
            self.state["cards"][key] = {"channel": channel, "ts": ts, "sha": sha(entry["text"]), "seen": seen,
                                        "gone": not ts}
        if ts:
            self.keep_thread(ts, channel, space, text)
        if note:
            self.reply(note, dm)
        return True

    def repost(self, space, cid, channel):
        """The card posted again in channel, with its buttons when it can be answered here. That new message becomes
        the card's only live one: the one before it is edited to say so, and a click on it finds no card. When Slack
        refuses the new post, the old message stays the card's."""
        name, _d, entry = self.open_entry(space, cid)
        if entry is None:
            return self.reply(self.closed_text(cid, read_card(space, cid)), channel)
        if entry["card"] is None:
            return self.reply("Card {} of {} cannot be shown: {}.".format(cid, name, entry["why"]), channel)
        dm, key = self.state.get("dm"), "{}/{}".format(space, cid)
        text, blocks, seen = self.render_card(space, name, entry, channel == dm)
        ts = self.post(text, channel=channel, blocks=blocks, thread=False)  # a card is a thread's root, never in one
        if ts is None:
            return self.reply("Card {} was not shown again ({}); its earlier message still answers it.".format(
                cid, self.last_code), dm or channel)
        with self.lock:
            old = self.state["cards"].get(key)
            self.state["cards"][key] = {"channel": channel, "ts": ts, "sha": sha(entry["text"]), "seen": seen, "gone": False}
        if old and old["ts"] and not old["gone"] and (old["channel"], old["ts"]) != (channel, ts):
            self.update(old["channel"], old["ts"], "Card {} · shown again in a newer message.".format(cid), [])
        if channel == dm:
            self.shown[(space, cid)] = (entry["text"], seen)
        self.keep_thread(ts, channel, space, text)
        return ts

    def rerender(self, key, name, entry):
        """chat.update with the card as it is now. A channel message Slack cannot update is replaced by a new message
        in the DM; a DM message that cannot be updated (or one the person deleted) is left alone from then on (gone)
        and the person told once. True when the state changed."""
        tracked, dm, space, cid = self.state["cards"][key], self.state.get("dm"), key.partition("/")[0], entry["id"]
        text, blocks, seen = self.render_card(space, name, entry, tracked["channel"] == dm)
        reply = self.update(tracked["channel"], tracked["ts"], text, blocks)
        code = None if reply.get("ok") else error_code(reply)
        if code in TRANSIENT:
            return False
        if code and dm and tracked["channel"] != dm and code != "message_not_found":
            return self.post_card(key, space, name, entry, dm, "Card {} of {}: its message in {} cannot be updated ({}); "
                                  "it is posted here.".format(cid, name, tracked["channel"], code))
        with self.lock:
            if code:
                tracked["gone"] = True
            else:
                tracked.update(sha=sha(entry["text"]), seen=seen)
        if code:
            self.reply("Card {0} of {1}: its message cannot be updated ({2}); answer it with card {1} {0} or in the "
                       "panel.".format(cid, name, code), dm)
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
            closed = self.closed_text(cid, card)
            reply = self.update(tracked["channel"], tracked["ts"], closed, [])
            code = None if reply.get("ok") else error_code(reply)
            if code in TRANSIENT:
                return False
            if code and code != "message_not_found":
                name = next((n for s, n, _d in self.spaces() if s == space), space)
                self.reply("Card {} of {}: its message cannot be updated ({}): {}".format(cid, name, code, closed),
                           self.state.get("dm"))
        with self.lock:
            self.state["cards"].pop(key, None)
        return True

    def closed_text(self, cid, card):
        now = self.now()
        if isinstance(card, dict) and card.get("status") == "answered":
            what = 'answered Other: "{}"'.format(cut(one_line(card.get("note") or ""), 300)) if pa.is_other(card) \
                else "answered {}".format(one_line(card.get("answer") or ""))
            return "Card {} · {} ({}, {})".format(cid, what, one_line(card.get("answeredBy") or "unknown"),
                                                  shown_time(pa.parse_stamp(card.get("answered")), now))
        if isinstance(card, dict) and card.get("status") == "withdrawn":
            note = one_line(card.get("note") or "")
            return "Card {} · withdrawn ({}){}".format(cid, shown_time(pa.parse_stamp(card.get("withdrawnAt")), now),
                                                       ": " + cut(note, 300) if note else "")
        return "Card {} · no longer open.".format(cid)

    def render_card(self, space, name, entry, in_dm):
        """(notification text, blocks, the push check's seen or None) of one card message. All card text is escaped
        and cut so no mention fires and no Block Kit limit is passed."""
        c, cid = entry["card"], entry["id"]
        seen, facts = None, []
        if pa.is_push(c) and not entry["why"]:
            _code, check, said = self.push_tool(pa_phone.check_argv(cid, space), pa_phone.CHECK_TIMEOUT)
            facts = pa_phone.check_lines(check, said)[:8]
            seen = check.get("seen") if isinstance(check, dict) and isinstance(check.get("seen"), str) else None
        head = ["Card {}{}".format(cid, " in " + name if in_dm else "")]
        if c.get("task"):
            head.append(one_line(c["task"]))
        head.append(shown_time(pa.parse_stamp(c.get("created")), self.now()))
        top = escape(pa_phone.clean("\n".join([" · ".join(head), cut(c.get("question") or "", 600)])))
        options = [] if entry["why"] else self.options(c)
        lines = ["• {}{}".format(label, ": " + cut(detail, 300) if detail else "") for label, detail in options]
        if isinstance(c.get("recommendation"), str) and c["recommendation"].strip():
            lines.append("Recommended: " + cut(c["recommendation"], 200))
        lines += facts
        why = entry["why"] or ("too many options" if len(options) > MAX_BUTTONS else None)
        tail = escape("\nAnswer it in the panel: {}.".format(why)) if why else ""
        rest = escape(pa_phone.clean("\n".join(lines)))
        context = escape(pa_phone.clean(to_mrkdwn(c.get("context")))) if isinstance(c.get("context"), str) and not pa.is_push(c) else ""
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
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": body + tail}}]
        if not why:
            h = sha(entry["text"])[:12]
            buttons = [{"type": "button", "action_id": "opt-{}".format(i), "text": {"type": "plain_text", "text": button_text(label)},
                        "value": "{}:{}".format(h, i)} for i, (label, _d) in enumerate(options)]
            buttons.append({"type": "button", "action_id": "other", "text": {"type": "plain_text", "text": "Other…"}, "value": h})
            blocks.append({"type": "actions", "block_id": "card", "elements": buttons})
        first = one_line(str(c.get("question") or "").split("\n")[0])[:150]
        return "Card {} · {}: {}".format(cid, name, first), blocks, seen

    # -- clicks --

    def first_look(self, env):
        """The reader thread's part of an envelope, right after its ack: False when it is done here (an interactive
        envelope already seen, or an Other click whose box this opened); True when the worker takes it."""
        if env.get("type") != "interactive":
            return True
        eid = env.get("envelope_id")
        with self.lock:
            if isinstance(eid, str) and eid in self.envelopes:
                return False
            if isinstance(eid, str):
                self.envelopes = (self.envelopes + [eid])[-SEEN_KEPT:]
        p = env.get("payload")
        if not isinstance(p, dict) or p.get("type") != "block_actions":
            return True
        got = self.click_check(p)
        if got[0] != "other":
            return True
        self.open_box(*got[1:])
        return False

    def click_check(self, p):
        """What an interactive payload is, after every check: ("drop", why), ("tell", conversation, text), ("opt",
        key, conversation, index, sha12), ("other", key, conversation, ts, sha12, trigger_id) or ("submit", box,
        view). The card is found only from the message the click was on, never from the button's value."""
        if not isinstance(p, dict):
            return ("drop", "payload")
        kind = p.get("type")
        if kind not in ("block_actions", "view_submission"):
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
        if kind == "view_submission":
            view = p.get("view") if isinstance(p.get("view"), dict) else {}
            if view.get("callback_id") != "pa-other":
                return ("drop", "view")
            token = view.get("private_metadata")
            with self.lock:
                if token in self.used:
                    return ("drop", "used token")
                box = self.boxes.pop(token, None) if isinstance(token, str) else None
                if box is not None:
                    self.used = (self.used + [token])[-SEEN_KEPT:]
            if box is None or self.mono() - box["issued"] > BOX_LIFE:
                return ("tell", None, "The box expired; click Other again.")
            return ("submit", box, view)
        actions = p.get("actions")
        if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
            return ("drop", "actions")
        a = actions[0]
        aid, value = a.get("action_id"), a.get("value")
        if not isinstance(aid, str) or not isinstance(value, str):
            return ("drop", "action")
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

    def open_box(self, key, channel, ts, sha12, trigger):
        """views.open for an Other click (the reader thread, after the ack): a box whose token, kept in memory for
        BOX_LIFE and used once, names the card's message. A failure is told in the card's conversation."""
        space, _, cid = key.partition("/")
        name = next((n for s, n, _d in self.spaces() if s == space), space)
        token, now = secrets.token_hex(16), self.mono()
        with self.lock:
            self.boxes = {t: b for t, b in self.boxes.items() if now - b["issued"] <= BOX_LIFE}
            self.boxes[token] = {"key": key, "channel": channel, "ts": ts, "sha12": sha12, "issued": now}
        view = {"type": "modal", "callback_id": "pa-other", "private_metadata": token,
                "title": {"type": "plain_text", "text": "Your answer"}, "submit": {"type": "plain_text", "text": "Answer"},
                "close": {"type": "plain_text", "text": "Cancel"},
                "blocks": [{"type": "context", "elements": [{"type": "mrkdwn", "text": escape("Card {} · {}".format(cid, name))}]},
                           {"type": "input", "block_id": "words", "label": {"type": "plain_text", "text": "In your own words"},
                            "element": {"type": "plain_text_input", "action_id": "w", "multiline": True,
                                        "max_length": pa.OTHER_MAX}}]}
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
            return self.drop(got[1])
        if got[0] == "tell":
            return self.reply(got[2], got[1])
        if got[0] == "other":
            return self.drop("other click")  # its box is opened by the reader thread
        self.status["lastEvent"] = pa.now()
        self.answering = True
        if got[0] == "opt":
            _kind, key, self.here, index, sha12 = got
            self.click(key, sha12, index, None)
        else:
            box, view = got[1], got[2]
            self.here = box["channel"]
            state = view.get("state") if isinstance(view.get("state"), dict) else {}
            values = state.get("values") if isinstance(state.get("values"), dict) else {}
            block = values.get("words") if isinstance(values.get("words"), dict) else {}
            field = block.get("w") if isinstance(block.get("w"), dict) else {}
            words = field.get("value").strip() if isinstance(field.get("value"), str) else ""
            why = text_refusal(words, pa.OTHER_MAX) if words else "no words were given"
            with self.lock:
                tracked = self.state["cards"].get(box["key"])
            if tracked and (tracked["channel"], tracked["ts"]) != (box["channel"], box["ts"]):
                self.reply("Not answered: card {} was shown again; answer it on its newest message.".format(
                    box["key"].partition("/")[2]))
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
            self.reply("Not answered: card {} is no longer open.".format(cid))
            return self.sync(key)
        if entry["why"]:
            return self.reply("Not answered: card {} cannot be answered here: {}.".format(cid, entry["why"]))
        h = sha(entry["text"])
        if h[:12] != sha12 or h != tracked["sha"]:
            return self.show_again(key, name, "Card {} changed".format(cid), "it is shown again")
        options = self.options(entry["card"])
        if index is not None and index >= len(options):
            return self.reply("Not answered: card {} has no option {}.".format(cid, index))
        label = pa.OTHER if index is None else options[index][0]
        self.answer({"space": space, "name": name, "directory": d}, entry, label, words, tracked.get("seen"), click=True)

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
            thread = item.get("thread") if isinstance(item, dict) else None
            if not (isinstance(item, dict) and isinstance(item.get("text"), str) and isinstance(item.get("space"), str)
                    and not text_refusal(item["text"], SAY_MAX)
                    and (thread is None or self.thread_channel(item["space"], thread))):
                self.discard(box, n, bad=True)
                continue
            rows = rows if rows is not None else self.rows()
            posted = self.say_item(item["space"], item["text"], item.get("copy") is True, rows, thread)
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

    def say_item(self, space, text, copy, rows, thread=None):
        """One outbox text (in thread, when given, in that thread's conversation): in the space's channel the text
        alone; in the DM `[<name>] text`, with the channel's refusal when that channel refused it. The last ts, None
        when Slack refused, False when there is nowhere."""
        dm, note = self.state.get("dm"), ""
        channel = self.thread_channel(space, thread) if thread else self.linked().get(space)
        if channel and channel != dm:
            head = self.post("To copy, the next message:", channel=channel, thread=thread) if copy else None
            ts = self.post(text if copy else to_mrkdwn(text), copy=copy, channel=channel, thread=thread) if head or not copy else None
            if ts is not None and not thread:
                self.keep_thread(ts, channel, space, text)
            if ts is not None or self.last_code in TRANSIENT:
                return ts
            code = self.last_code
            if head:
                self.update(channel, head, "Not posted here ({}); it is in the DM.".format(code), [])
            note, thread = " (channel {} refused: {})".format(channel, code), None
        name = space_name(space, rows)
        if not dm:
            return False
        if copy:
            ts = self.post("[{}] to copy, the next message:{}".format(name, note), channel=dm, thread=thread) and \
                self.post(text, copy=True, channel=dm, thread=thread)
        else:
            ts = self.post("[{}] {}{}".format(name, to_mrkdwn(text), note), channel=dm, thread=thread)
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
        if rotated is None or day == self.rotation_day or now - rotated < ROTATE_DAYS * 86400 or not self.state.get("dm"):
            return
        self.rotation_day = day
        self.reply("Tokens are {} days old; rotate them (README) by {}.".format(
            int((now - rotated) // 86400), time.strftime("%Y-%m-%dZ", time.gmtime(rotated + ROTATE_LIMIT * 86400))))

    # -- threads --

    def save_status(self):
        """status.json, written only when it changed."""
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
        for step in ((lambda: self.handle_item(item)) if item is not None else None, self.flush_outbox, self.scan_due,
                     self.rotation):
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
cards [<agent>]  the newest open cards (5 at most), each with its buttons
card <agent> <card-id>  one card again, with its buttons
answer <agent> <card-id> <option> [-- <note>]  answer a card card or cards showed you here
other <agent> <card-id> <your words>  answer in your own words
alias <alias> <agent>  a short name for an agent
link <agent> <channel-id>  that agent's private channel (invite the app to it first)
unlink <agent>  its messages come to this DM again
Each open card is posted with a button per option and Other…; one click answers it. Only its newest message has
live buttons. In a linked channel every message goes to its agent. A reply in a message's thread goes to the agent
the message is from, with it quoted, and the agent answers in that thread (a command word there is still a
command)."""


# ---- aliases and channels (config.json under a lock) -------------------------------------------------------------

def set_alias(alias, space, rows=None):
    """Saves alias -> space in config.json; the refusal, or None."""
    if not isinstance(alias, str) or not ALIAS.fullmatch(alias):
        return "an alias is a lower-case letter and then 1 to 31 lower-case letters, digits or -"
    if alias in WORDS:
        return "{} is a command word".format(alias)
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

def say(space, text, copy=False, card=None, thread=None):
    """Writes one outbox file for the listener (text, in thread when given, or a request to post card again);
    returns its path. Refused when the space, text, thread or card is not right."""
    if not isinstance(space, str) or not pa.CARD_ID.match(space) or pa_phone.space_folder(space) is None:
        raise Refused("--space must name a space on this machine")
    if thread is not None:
        r = read_state()["threads"].get(thread) if parse_ts(thread) is not None else None
        if not r or r["space"] != space:
            raise Refused("--thread must name a thread of space {}'s conversation".format(space))
    if card is not None:
        if copy:
            raise Refused("--copy is for a text, not with --card")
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
    args = p.parse_args(argv)
    why = own_space_refusal(args.space)
    if why:
        print("pa-slack-say: {}; nothing was written".format(why), file=sys.stderr)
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
        say(args.space, text, args.copy, thread=args.thread)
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


def cmd_setup(ask=input, secret=getpass.getpass, api=call_api, out=print, fqdn=socket.getfqdn):
    ensure_folder()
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
    team = who.get("team_id")
    if not isinstance(team, str) or not re.fullmatch(r"T[A-Z0-9]{2,20}", team, re.ASCII):
        out("Refused: auth.test gave no workspace id. Nothing was saved.")
        return 1
    enterprise = who.get("enterprise_id") if isinstance(who.get("enterprise_id"), str) and \
        re.fullmatch(r"E[A-Z0-9]{2,20}", who["enterprise_id"], re.ASCII) else None
    app_name = who.get("user") if isinstance(who.get("user"), str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", who["user"]) else "app"
    try:
        old = read_config()
    except Refused:
        old = {}
    write_tokens(app, bot)
    write_private(path("config.json"), {"user": user, "team": team, "enterprise": enterprise,
                                        "host": fqdn().strip().lower(), "app": app_name,
                                        "aliases": old.get("aliases") or {}, "channels": old.get("channels") or {}})
    out("ok")
    return 0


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


def status_lines():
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
    return lines


def cmd_run(fqdn=socket.getfqdn):
    config = read_config()
    if fqdn().strip().lower() != config["host"]:
        raise Refused("this machine is not {} (the host setup saved): one listener per app".format(config["host"]))
    ensure_folder()
    lock = open(path("listener.lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise Refused("another pa-slack-live run holds the lock on this machine")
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
    for name in ("setup", "start", "stop", "status", "run"):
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
            return cmd_setup()
        if args.action == "start":
            read_config()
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

#!/usr/bin/env python3
"""pa-slack-live: the person's Slack DM with their own Slack app, live, for the Project Agents on this machine.
pa-slack-say: a Project Agent's message to the person in that DM. Python standard library only (3.7+).

  pa-slack-live setup                    the person, in their own SSH login: tokens (no echo), member id; checks them
  pa-slack-live start | stop             the person: the listener in a kept Herdr terminal named pa-slack-live
  pa-slack-live status                   running or stopped, connected since, last event, last error (anyone)
  pa-slack-live run                      the listener itself (what start runs)
  pa-slack-live alias <alias> --space ID a Project Agent names its own space for the DM
  pa-slack-say --space ID [--copy]       text from stdin, posted by the listener to the DM ([<name>] text, or the
                                         text alone with --copy)

The listener holds one outbound Socket Mode WebSocket to Slack (no listening socket), acknowledges each envelope as
soon as it is read, and acts only on plain messages the saved member wrote in the saved DM of the saved workspace.
It relays `<agent>: <text>` with hc send, shows and answers cards itself (pa.answer_card; push cards through
pa-push-main, which accepts it as its parent), and asks for a 6-digit code in the DM before a push, worktree or
worker-close answer. Tokens live in slack-live/tokens.json (mode 600, folder 700), read only by setup and run; they
are never printed, logged, put in argv or in the environment. Every time shown is UTC.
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
SLACK_ERROR = re.compile(r"[a-z_]{1,64}", re.ASCII)
WORDS = ("help", "agents", "cards", "card", "answer", "other", "alias", "cancel")
CARD_WORDS = ("card", "answer", "other")
TEXT_MAX = 4000  # characters of a message from the person
SAY_MAX = 3900  # characters of a pa-slack-say text
CHUNK = 3900  # characters of one posted message
RELAY_AGE, CARD_AGE = 600, 120  # seconds: older messages are not relayed, older card commands not acted on
CODE_LIFE = 300  # seconds a code may be answered in (monotonic)
FRESH = pa_phone.FRESH  # seconds a passed push check stays good
SEEN_KEPT = 1000
OUTBOX_CAP = 30  # files waiting per space
POST_GAP = 1.1  # seconds between posts
IDLE = 120  # seconds with no frame before the connection is dropped
MAX_MESSAGE = 1 << 20  # bytes of one WebSocket message
ROTATE_DAYS, ROTATE_LIMIT = 80, 90
EDIT_REPLY = 600  # seconds between replies to edits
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
    return c


def read_state():
    try:
        s = read_private(path("state.json"))
    except Refused:
        s = {}
    seen = [e for e in s.get("seen") or [] if isinstance(e, str)][-SEEN_KEPT:]
    dm = s.get("dm") if isinstance(s.get("dm"), str) and DM_ID.fullmatch(s["dm"]) else None
    high = s.get("highWater") if isinstance(s.get("highWater"), (int, float)) and not isinstance(s.get("highWater"), bool) else 0.0
    return {"dm": dm, "highWater": float(high), "seen": seen}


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


def call_api(method, token, body=None):
    """Slack's reply to POST <method> as a dict; {"ok": false, "error": ...} for HTTP errors, 429 (with
    retry_after), a redirect (never followed) and any failure to get a reply (error "network")."""
    req = urllib.request.Request(API + method, data=json.dumps(body or {}).encode("utf-8"), method="POST",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json; charset=utf-8"})
    try:
        status, headers, raw = OPENER(req, 30)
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


# ---- the listener ------------------------------------------------------------------------------------------------

def by_text(config):
    return "person, in Slack ({})".format(config.get("app"))


class Listener:
    """Events in, posts out. api(method, token, body) is call_api; now is the wall clock (UTC epoch), mono the
    monotonic clock; push_tool(argv, timeout) runs pa-push-main with stdin /dev/null."""

    def __init__(self, config, tokens, api=call_api, now=time.time, mono=time.monotonic, sleep=time.sleep,
                 push_tool=None, state=None):
        self.config, self.tokens, self.api = config, tokens, api
        self.now, self.mono, self.sleep = now, mono, sleep
        self.push_tool = push_tool or run_push_tool
        self.state = state or read_state()
        self.seen = set(self.state["seen"])
        self.shown = {}  # (space, card) -> the card file's text the person was shown
        self.pending = None
        self.post_lock, self.last_post = threading.Lock(), None
        self.last_edit_reply, self.warned_split, self.rotation_day = None, False, None
        self.answering, self.skipped = False, set()  # a message of the person's is being handled; outbox names logged
        self.stop, self.events = threading.Event(), queue.Queue()
        self.status = {"pid": os.getpid(), "host": config.get("host"), "connectedSince": None, "lastEvent": None,
                       "lastError": None}

    # -- posting --

    def post(self, text, copy=False):
        """One message to the saved DM; Slack's ts of it (float), or None. Posts are POST_GAP apart; a 429 waits."""
        dm = self.state.get("dm")
        if not dm:
            return None
        body = {"channel": dm, "text": escape(text)}
        if copy:
            body["mrkdwn"] = False
        with self.post_lock:
            while True:
                if self.last_post is not None:
                    wait = self.last_post + POST_GAP - self.mono()
                    if wait > 0:
                        self.sleep(wait)
                reply = self.api("chat.postMessage", self.tokens["bot"], body)
                self.last_post = self.mono()
                if reply.get("error") == "ratelimited":
                    log("ratelimited", str(reply.get("retry_after")))
                    self.sleep(reply.get("retry_after") or 30)
                    continue
                break
        if not reply.get("ok"):
            self.status["lastError"] = error_code(reply)
            log("post-failed", error_code(reply))
            return None
        return parse_ts(reply.get("ts"))

    def reply(self, text):
        """The listener's own words, cut into messages of at most CHUNK characters; the last one's ts."""
        ts = None
        for k in range(0, max(len(text), 1), CHUNK):
            ts = self.post(text[k:k + CHUNK])
        return ts

    # -- envelopes and events --

    def drop(self, why):
        log("dropped", why)

    def handle_envelope(self, env):
        kind = env.get("type") if isinstance(env, dict) else None
        if kind == "hello":
            n = env.get("num_connections")
            if isinstance(n, int) and n > 1 and not self.warned_split:
                self.warned_split = True
                self.reply("Another listener is connected to this app; events are split between them.")
            return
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
        if not isinstance(ev, dict) or ev.get("type") != "message" or ev.get("channel_type") != "im":
            return self.drop("not a DM message")
        channel, dm = ev.get("channel"), self.state.get("dm")
        in_dm = channel == dm if dm else isinstance(channel, str) and DM_ID.fullmatch(channel) is not None
        by_bot = any(k in ev for k in ("bot_id", "bot_profile", "app_id", "hidden"))
        if "subtype" in ev:
            m = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            if ev.get("subtype") == "message_changed" and in_dm and dm and not by_bot and m.get("user") == self.config["user"] \
                    and not any(k in m for k in ("bot_id", "bot_profile", "app_id")):
                self.remember(event_id, None)
                if self.last_edit_reply is None or self.mono() - self.last_edit_reply > EDIT_REPLY:
                    self.last_edit_reply = self.mono()
                    self.reply("Edits are not read; send a new message.")
                return
            return self.drop("subtype")
        if by_bot or ev.get("user") != self.config["user"] or not in_dm or not isinstance(ev.get("text"), str):
            return self.drop("sender")
        ts = parse_ts(ev.get("ts"))
        if ts is not None and ts < self.state["highWater"]:
            self.remember(event_id, None)
            return self.reply("Not acted on: your message sent {} arrived after a later message; send it again.".format(
                shown_time(ts, self.now())))
        if ts is None or ts <= self.state["highWater"]:
            return self.drop("replay")
        new_dm = not dm
        if new_dm:
            self.state["dm"] = channel
        self.remember(event_id, ts)
        self.status["lastEvent"] = pa.now()
        if new_dm:
            self.reply("This DM is {} (saved).".format(channel))
        self.answering = True
        self.message(ev, ts)
        self.answering = False

    def remember(self, event_id, ts):
        self.seen.add(event_id)
        self.state["seen"] = (self.state["seen"] + [event_id])[-SEEN_KEPT:]
        self.seen = set(self.state["seen"])
        if ts is not None:
            self.state["highWater"] = ts
        write_private(path("state.json"), self.state)

    def message(self, ev, ts):
        now = self.now()
        if ev.get("files") or ev.get("attachments"):
            self.pending = None
            return self.reply("Files are not relayed.")
        text = render(ev["text"])
        why = text_refusal(text)
        if self.pending is not None:
            return self.code_reply(text, ts, why)
        if why:
            return self.reply("Not delivered: {}.".format(why))
        if now - ts > RELAY_AGE:
            return self.reply("Not delivered (sent {}, older than 10 min): resend it.".format(shown_time(ts, now)))
        self.dispatch(text, ts, now)

    def dispatch(self, text, ts, now):
        word, words = first_word(text), text.split()
        if word in CARD_WORDS and now - ts > CARD_AGE:
            return self.reply("Not acted on (sent {}, older than 2 min): send it again.".format(shown_time(ts, now)))
        if word == "help":
            return self.reply(HELP)
        if word == "agents":
            return self.cmd_agents()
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
        if word == "cancel":
            return self.reply("Nothing is waiting for a code.")
        return self.relay(text, ts, now)

    # -- agents and targets --

    def rows(self):
        return pa_phone.agents()

    def agent_list(self, rows):
        aliases = self.config.get("aliases") or {}
        out = []
        for r in rows:
            mine = sorted(a for a, s in aliases.items() if s == r["space"])
            out.append(r["name"] + (" ({})".format(", ".join(mine)) if mine else ""))
        return ", ".join(out) or "none on this machine"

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

    def cmd_agents(self):
        rows = self.rows()
        if not rows:
            return self.reply("No Project Agents on this machine.")
        aliases = self.config.get("aliases") or {}
        lines = []
        for r in rows:
            mine = sorted(a for a, s in aliases.items() if s == r["space"])
            lines.append("{}{}: {}, {} open card{}".format(r["name"], " ({})".format(", ".join(mine)) if mine else "",
                                                           r["status"], len(r["cards"]), "" if len(r["cards"]) == 1 else "s"))
        self.reply("\n".join(lines))

    # -- relay --

    def relay(self, text, ts, now):
        rows = self.rows()
        m = re.match(r"([^\s:]*):(.*)\Z", text, re.S)
        if not m:
            return self.reply("Not delivered: write <agent>: <text>, or help. Agents: {}.".format(self.agent_list(rows)))
        row, why = self.resolve(m.group(1), rows)
        body = m.group(2).strip()
        if row is None or not body:
            return self.reply("Not delivered: {}. Agents: {}.".format(why or "no text after the :", self.agent_list(rows)))
        if row["status"] in ("stopped", "unknown", "unreadable") or not row["terminal"]:
            return self.reply("Not sent: {} is {}.".format(row["name"], row["status"]))
        if row["status"] == "blocked":
            return self.reply("Not sent: {} is waiting on a prompt.".format(row["name"]))
        ok, said = pa_phone.send(row["terminal"], "[Slack] (sent {}) {}".format(shown_time(ts, now), body))
        warn = " Note: " + pa_phone.WARN_COMMAND + "." if body[:1] in ("/", "!", "#") else ""
        self.reply(("Sent to {}.{}" if ok else "Not sent: {}: " + said[:300] + ".").format(row["name"], warn if ok else ""))

    def tell(self, row, notice):
        row = next((r for r in self.rows() if r["space"] == row["space"]), row)
        if row["status"] in ("stopped", "unknown", "unreadable") or not row["terminal"]:
            return self.reply("{} was not told ({}); it reads the card on its next pass.".format(row["name"], row["status"]))
        ok, said = pa_phone.send(row["terminal"], notice)
        if not ok:
            self.reply("{} was not told ({}); it reads the card on its next pass.".format(row["name"], said[:200]))

    # -- cards --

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
        lines = []
        for r, e in entries[:20]:
            c = e["card"] or {}
            first = str(c.get("question") or "").split("\n")[0][:120]
            lines.append("{} {} {} {}{}".format(r["name"], e["id"], c.get("task") or "", first,
                                                " (not answerable: {})".format(e["why"]) if e["why"] else ""))
        self.reply("\n".join(lines))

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
        """[(label, detail)] the person may answer with (Other is only the other command)."""
        if pa.is_push(card):
            return [(o["label"], o.get("detail")) for o in pa_phone.push_options(card)]
        out = []
        for o in card.get("options") or []:
            label = o.get("label") if isinstance(o, dict) else None
            if isinstance(label, str) and label.strip() and label.strip().lower() != pa.OTHER.lower():
                out.append((label, o.get("detail")))
        return out

    def show(self, row, entry):
        c, now = entry["card"], self.now()
        lines = ["Card {} in {} ({}), made {}".format(entry["id"], row["name"], c.get("task") or "no task",
                                                    shown_time(pa.parse_stamp(c.get("created")), now)),
                 str(c.get("question"))]
        for key in ("context", "recommendation"):
            if c.get(key):
                lines.append("{}: {}".format(key.capitalize(), c[key] if isinstance(c[key], str) else json.dumps(c[key])))
        check = None
        if pa.is_push(c):
            code, check, said = self.push_tool(pa_phone.check_argv(entry["id"], row["space"]), pa_phone.CHECK_TIMEOUT)
            lines += pa_phone.check_lines(check, said)
        lines.append("Options:")
        lines += ["- {}{}".format(label, ": " + str(detail) if detail else "") for label, detail in self.options(c)]
        lines.append("Answer: answer {} {} <option> [-- <note>], or other {} {} <your words>.".format(
            row["name"], entry["id"], row["name"], entry["id"]))
        self.shown[(row["space"], entry["id"])] = entry["text"]
        self.reply(pa_phone.clean("\n".join(lines)))
        return check

    def cmd_card(self, args):
        if len(args) != 2:
            return self.reply("Write: card <agent> <card-id>.")
        row, entry, why = self.find_card(args[0], args[1])
        if why:
            return self.reply(why)
        self.show(row, entry)

    def seen_card(self, row, entry):
        """True when the person was shown this card file as it is now; else shows it again and says why."""
        shown = self.shown.get((row["space"], entry["id"]))
        if shown is None:
            self.reply("Read it first: card {} {}.".format(row["name"], entry["id"]))
            return False
        if shown != entry["text"]:
            self.reply("The card changed; here it is again.")
            self.show(row, entry)
            return False
        return True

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
        if not self.seen_card(row, entry):
            return None
        options = self.options(entry["card"])
        found = [l for l, _d in options if l.strip().lower() == label.strip().lower()]
        if len(found) != 1:
            return self.reply(("Two options of {} are named {}; answer it in the panel." if found else
                               "No option {1} on {0}. Options: {2}.").format(entry["id"], label, ", ".join(l for l, _d in options)))
        note = note.strip() if sep else None
        if note and len(note) > pa.OTHER_MAX:
            return self.reply(pa.OTHER_TOO_LONG)
        self.decide(row, entry, found[0], note or None)

    def cmd_other(self, text):
        words = text.split(None, 3)
        if len(words) < 4 or not words[3].strip():
            return self.reply("Write: other <agent> <card-id> <your words>.")
        row, entry, why = self.find_card(words[1], words[2])
        if why:
            return self.reply(why)
        if not self.seen_card(row, entry):
            return None
        note = words[3].strip()
        if len(note) > pa.OTHER_MAX:
            return self.reply(pa.OTHER_TOO_LONG)
        self.decide(row, entry, pa.OTHER, note)

    def decide(self, row, entry, label, note):
        c = entry["card"]
        decisive = pa.is_push(c) or bool(c.get("worktree")) or c.get("kind") in ("worktrees", "leftovers")
        if not decisive:
            return self.write_answer(row, entry, label, note, entry["text"])
        seen, checked = None, None
        if pa.is_push(c) and pa_phone.runs_label(c, label):
            _code, check, said = self.push_tool(pa_phone.check_argv(entry["id"], row["space"]), pa_phone.CHECK_TIMEOUT)
            checked = self.mono()
            if not pa_phone.check_ready(check):
                return self.reply("\n".join(["Not answered: the check did not pass, so {} cannot run now.".format(label)]
                                            + pa_phone.check_lines(check, said)))
            seen = check["seen"]
            self.reply("\n".join(pa_phone.check_lines(check, said)))
        if self.pending is not None:
            self.reply("The earlier code for {} is cancelled.".format(self.pending["card"]))
            self.pending = None
        code = "{:06d}".format(secrets.randbelow(1000000))
        posted = self.reply("Code for {} {} in {}: {}. Send it as your next message within 5 min.".format(
            entry["id"], label, row["name"], code))
        if posted is None:
            return log("code-not-posted", entry["id"])
        self.pending = {"space": row["space"], "card": entry["id"], "label": label, "note": note, "text": entry["text"],
                        "seen": seen, "checked": checked, "code": code, "ts": posted, "issued": self.mono()}

    def code_reply(self, text, ts, why):
        p, self.pending = self.pending, None
        if first_word(text) in ("answer", "other") and why is None:
            self.reply("The earlier code for {} is cancelled.".format(p["card"]))
            return self.dispatch(text, ts, self.now())
        typed = text.strip()
        typed = typed[:-1].strip() if typed.endswith(".") else typed
        if why or not re.fullmatch(r"[0-9]{6}", typed, re.ASCII) or not secrets.compare_digest(typed, p["code"]) \
                or ts <= p["ts"] or self.mono() - p["issued"] > CODE_LIFE:
            return self.reply("Cancelled; nothing answered.")
        rows = self.rows()
        row = next((r for r in rows if r["space"] == p["space"]), None)
        entry = next((e for e in (row or {}).get("cards") or [] if e["id"] == p["card"]), None)
        if row is None or entry is None or entry["text"] != p["text"]:
            self.reply("The card changed or was answered; nothing answered.")
            if row is not None and entry is not None and not entry["why"]:
                self.show(row, entry)
            return None
        if pa.is_push(entry["card"]):
            return self.push(row, entry, p)
        self.write_answer(row, entry, p["label"], p["note"], p["text"])

    def write_answer(self, row, entry, label, note, shown):
        c = entry["card"]
        try:
            saved = pa.answer_card(row["directory"], entry["id"], label, note, shown, by=by_text(self.config))
        except pa.Problem as e:
            return self.reply("Not answered: {}.".format(e))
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
        self.reply("{} {}.".format(entry["id"], what))
        self.tell(row, pa.panel_notice(entry["id"], saved))

    def push(self, row, entry, p):
        c, label = entry["card"], p["label"]
        seen = p["seen"]
        if pa_phone.runs_label(c, label) and (p["checked"] is None or self.mono() - p["checked"] > FRESH):
            _code, check, said = self.push_tool(pa_phone.check_argv(entry["id"], row["space"]), pa_phone.CHECK_TIMEOUT)
            if not pa_phone.check_ready(check) or check.get("seen") != seen:
                return self.reply("\n".join(["The push facts changed since the code; nothing was answered:"]
                                            + pa_phone.check_lines(check, said)))
        code, out, said = self.push_tool(pa_phone.run_argv(entry["id"], label, row["space"],
                                                           seen if pa_phone.runs_label(c, label) else None, p["note"]),
                                         pa_phone.RUN_TIMEOUT)
        notice, _unknown = pa_phone.push_notice(entry["id"], c, label, p["note"], code, out, said)
        self.reply(notice)
        self.tell(row, notice)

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
        """Posts waiting pa-slack-say files in name order (at most OUTBOX_CAP per space), each deleted once posted."""
        if not self.state.get("dm"):
            return
        box = path("outbox")
        if os.path.islink(box) or not os.path.isdir(box):
            return
        names = sorted(n for n in os.listdir(box) if n.endswith(".json") and not n.startswith(".") and n not in self.skipped)
        by_space = {}
        for n in names:
            m = OUTBOX_NAME.fullmatch(n)
            by_space.setdefault(m.group(1) if m else "", []).append(n)
        rows = None
        for space, files in by_space.items():
            if len(files) > OUTBOX_CAP:
                for n in files[:-OUTBOX_CAP]:
                    self.discard(box, n)
                rows = rows if rows is not None else self.rows()
                self.post("[{}] {} older messages were dropped.".format(space_name(space, rows), len(files) - OUTBOX_CAP))
        for n in sorted(n for files in by_space.values() for n in files[-OUTBOX_CAP:] if n not in self.skipped):
            p = os.path.join(box, n)
            item = None
            if not os.path.islink(p) and os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        item = json.load(f)
                except (OSError, ValueError):
                    item = None
            if not (isinstance(item, dict) and isinstance(item.get("text"), str) and isinstance(item.get("space"), str)
                    and not text_refusal(item["text"], SAY_MAX)):
                self.discard(box, n, bad=True)
                continue
            rows = rows if rows is not None else self.rows()
            name = space_name(item["space"], rows)
            if item.get("copy") is True:
                self.post("[{}] to copy, the next message:".format(name))
                posted = self.post(item["text"], copy=True)
            else:
                posted = self.post("[{}] {}".format(name, item["text"]))
            if posted is None and self.status["lastError"] == "network":
                return  # kept: posted again once Slack answers
            self.discard(box, n)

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
            if isinstance(eid, str) and eid:
                ws.send_text(json.dumps({"envelope_id": eid}))
            if env.get("type") == "disconnect":
                reason = str(env.get("reason") or "")[:40]
                if reason == "link_disabled":
                    raise Fatal("link_disabled")
                return "disconnect " + reason
            self.events.put(env)
        return "stopped"

    def worker(self):
        while not self.stop.is_set():
            try:
                env = self.events.get(timeout=1)
            except queue.Empty:
                env = None
            self.work(env)

    def work(self, env):
        """One envelope (or None), then the outbox and the rotation reminder. An error is logged; when it stopped a
        message of the person's, they are told (the error's kind only)."""
        for step in ((lambda: self.handle_envelope(env)) if env is not None else None, self.flush_outbox, self.rotation):
            try:
                if step:
                    step()
            except Exception as e:  # noqa: BLE001 - one bad event, outbox entry or reminder never stops the listener
                log("error", type(e).__name__)
                if self.answering:
                    self.answering = False
                    try:
                        self.reply("Not done: an error ({}) stopped it. Check with cards or agents before you send it "
                                   "again.".format(type(e).__name__))
                    except Exception:  # noqa: BLE001 - the reply too may fail
                        pass
        self.save_status()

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


HELP = """Commands (one per message):
<agent>: <text>  send text to that agent
agents  the agents on this machine
cards [<agent>]  open cards, newest first
card <agent> <card-id>  one card in full
answer <agent> <card-id> <option> [-- <note>]  answer it (push, worktree and worker cards ask for a code)
other <agent> <card-id> <your words>  answer in your own words
alias <alias> <agent>  a short name for an agent
cancel  drop a waiting code"""


# ---- aliases (config.json under a lock) --------------------------------------------------------------------------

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


# ---- pa-slack-say -----------------------------------------------------------------------------------------------

def say(space, text, copy=False):
    """Writes one outbox file for the listener; returns its path. Refused when the space or text is not right."""
    if not isinstance(space, str) or not pa.CARD_ID.match(space) or pa_phone.space_folder(space) is None:
        raise Refused("--space must name a space on this machine")
    why = text_refusal(text, SAY_MAX)
    if why:
        raise Refused("the text: " + why)
    ensure_folder()
    box = path("outbox")
    if os.path.islink(box):
        raise Refused("the outbox is a symbolic link")
    os.makedirs(box, 0o700, exist_ok=True)
    name = "{}-{}-{}.json".format(time.time_ns(), space, secrets.token_hex(4))
    write_private(os.path.join(box, name), {"space": space, "text": text, "copy": bool(copy)})
    return os.path.join(box, name)


def main_say(argv=None, stdin=None):
    p = argparse.ArgumentParser(prog="pa-slack-say", allow_abbrev=False,
                                description="A message to the person's Slack DM, posted by pa-slack-live (text on stdin).")
    p.add_argument("--space", required=True)
    p.add_argument("--copy", action="store_true", help="the text alone, to copy (no [name], no formatting)")
    args = p.parse_args(argv)
    why = own_space_refusal(args.space)
    if why:
        print("pa-slack-say: {}; nothing was written".format(why), file=sys.stderr)
        return 1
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
        say(args.space, text, args.copy)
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
        old = read_config().get("aliases")
    except Refused:
        old = {}
    write_tokens(app, bot)
    write_private(path("config.json"), {"user": user, "team": team, "enterprise": enterprise,
                                        "host": fqdn().strip().lower(), "app": app_name, "aliases": old or {}})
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
    running = listener_running()
    lines = ["running" if running else "stopped"]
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

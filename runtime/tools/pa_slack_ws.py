"""Slack's Web API, the Socket Mode WebSocket client and the Other box's view, shared by pa-slack-live and the relay
a profile may ship for the queue transport. Python standard library only (3.7+); it imports no other Herdr module,
so a relay can be packaged with only this file beside it."""
import base64
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://slack.com/api/"
SLACK_ERROR = re.compile(r"[a-z_]{1,64}", re.ASCII)
IDLE = 120  # seconds with no frame before the connection is dropped
MAX_MESSAGE = 1 << 20  # bytes of one WebSocket message
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OTHER_MAX = 2000  # characters of the person's own words in the Other box (pa.OTHER_MAX)
MESSAGE_MAX = 3000  # characters of the Message box: Slack's plain-text input maximum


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


FORM_METHODS = ("files.info", "chat.getPermalink", "conversations.replies")  # read methods: Slack takes their arguments only as a form, a JSON body is invalid_arguments


def call_api(method, token, body=None, timeout=30):
    """Slack's reply to POST <method> as a dict; {"ok": false, "error": ...} for HTTP errors, 429 (with
    retry_after), a redirect (never followed) and any failure to get a reply (error "network")."""
    if method in FORM_METHODS:
        data, kind = urllib.parse.urlencode(body or {}).encode("ascii"), "application/x-www-form-urlencoded"
    else:
        data, kind = json.dumps(body or {}).encode("utf-8"), "application/json; charset=utf-8"
    req = urllib.request.Request(API + method, data=data, method="POST",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": kind})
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
    if not isinstance(reply, dict):
        return {"ok": False, "error": "bad_response"}
    scopes = {k.lower(): v for k, v in headers.items()}.get("x-oauth-scopes")
    if isinstance(scopes, str):
        reply["_scopes"] = scopes  # the token's granted scopes, as Slack's header names them
    return reply


# ---- a file the person sent (files:read): only from Slack's file host, the token only in the header ------------

FILE_HOST = "files.slack.com"
URL_CHARS = re.compile(r"[\x21-\x7e]+")  # printable ASCII: no space, control or look-alike character


def file_url_ok(url):
    """True only for https://files.slack.com/... (any case of the host, port none or 443, no user part)."""
    if not isinstance(url, str) or not URL_CHARS.fullmatch(url) or "\\" in url:
        return False
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return False
    return u.scheme == "https" and u.hostname == FILE_HOST and u.username is None and u.password is None \
        and port in (None, 443) and "@" not in u.netloc


def _open_file(req, timeout):
    try:
        return https_opener().open(req, timeout=timeout)
    except urllib.error.HTTPError as e:  # a 3xx (never followed) or an error status: its status is read
        return e


FILE_OPENER = _open_file  # (request, timeout) -> a response (status or code, headers, read1, close); the tests' seam


def _read_timeout(r, seconds):
    """The next read of an http.client response blocks at most seconds: its socket's own timeout, which each read
    otherwise waits in full, so a drip would outlast the deadline. A response without that socket is left as it is."""
    sock = getattr(getattr(getattr(r, "fp", None), "raw", None), "_sock", None)
    if hasattr(sock, "settimeout"):
        sock.settimeout(seconds)


def get_file(url, token, limit, timeout, mimetype, mono=time.monotonic):
    """(bytes, None) of one file, or (None, error code): a GET with the token in the Authorization header, no
    redirect followed, at most limit bytes, all of it within timeout seconds (mono's clock). An HTML page for a file
    that is not HTML is not_file (Slack's sign-in page)."""
    if not file_url_ok(url):
        return None, "bad_url"
    req = urllib.request.Request(url, method="GET", headers={"Authorization": "Bearer " + token})
    deadline = mono() + timeout
    try:
        r = FILE_OPENER(req, timeout)
    except (socket.timeout, TimeoutError):
        return None, "timeout"
    except Exception:  # noqa: BLE001 - OSError, http.client's errors: no file
        return None, "network"
    try:
        status = getattr(r, "status", None) or getattr(r, "code", None)
        if not isinstance(status, int) or 300 <= status < 400:
            return None, "redirect" if isinstance(status, int) else "bad_response"
        if status != 200:
            return None, "http_{}".format(status)
        kind = str((r.headers or {}).get("Content-Type") or "").split(";")[0].strip().lower()
        if kind == "text/html" and mimetype != "text/html":
            return None, "not_file"
        chunks, n = [], 0
        while True:
            left = deadline - mono()
            if left <= 0:
                return None, "timeout"
            _read_timeout(r, left)
            got = r.read1(65536)
            if not got:
                break
            n += len(got)
            if n > limit:
                return None, "too_large"
            chunks.append(got)
        return b"".join(chunks), None
    except (socket.timeout, TimeoutError):
        return None, "timeout"
    except Exception:  # noqa: BLE001
        return None, "network"
    finally:
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass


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


# ---- text to Slack -----------------------------------------------------------------------------------------------

def escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


BOXES = {"other": ("pa-other", "Your answer", "Answer", "In your own words", OTHER_MAX, None),
         "message": ("pa-message", "Message", "Send", "Your message", MESSAGE_MAX,
                     "Starts a thread with the agent; replies under it go on talking (in a channel: Reply or @mention the "
                     "app).")}


NEW_WAIT = "Finding your agents\u2026 If this stays, close it and send `new` in the DM."


def new_view(token, options=None, filled=None):
    """The New thread form, found again by its external_id (token): the placeholder (options None), the agent picker
    (options: static_select options, filled: the fill's UTC epoch seconds as private_metadata), or, with no options,
    a line saying none is running. Only the picker has a submit button."""
    view = {"type": "modal", "callback_id": "pa-new", "external_id": token,
            "title": {"type": "plain_text", "text": "New thread"}, "close": {"type": "plain_text", "text": "Cancel"}}
    if not options:
        text = NEW_WAIT if options is None else "No agent is running."
        return dict(view, blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": text}}])
    return dict(view, private_metadata=str(filled), submit={"type": "plain_text", "text": "Start"}, blocks=[
        {"type": "input", "block_id": "agent", "label": {"type": "plain_text", "text": "Agent"},
         "element": {"type": "static_select", "action_id": "a", "options": options,
                     "placeholder": {"type": "plain_text", "text": "Agent"}}}])


def box_view(context, token, kind="other"):
    """The Other box or the Message box: a modal whose private_metadata is the token, with context (escaped here)
    above the field; no context block when context is empty (Slack refuses an empty element). Kind new: the New
    thread placeholder (context unused)."""
    if kind == "new":
        return new_view(token)
    callback, title, submit, label, most, hint = BOXES[kind]
    blocks = [{"type": "context", "elements": [{"type": "mrkdwn", "text": escape(context)}]}] if context else []
    blocks.append({"type": "input", "block_id": "words", "label": {"type": "plain_text", "text": label},
                   "element": {"type": "plain_text_input", "action_id": "w", "multiline": True, "max_length": most}})
    if hint:
        blocks[-1]["hint"] = {"type": "plain_text", "text": hint}
    return {"type": "modal", "callback_id": callback, "private_metadata": token,
            "title": {"type": "plain_text", "text": title}, "submit": {"type": "plain_text", "text": submit},
            "close": {"type": "plain_text", "text": "Cancel"}, "blocks": blocks}

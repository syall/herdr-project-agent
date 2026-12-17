"""pa-slack-live and pa-slack-say (runtime/tools/pa_slack_live.py): setup and the token files, the WebSocket client,
the event filter, the DM's grammar, card answers and codes, the outbox, and pa-push-main's slack caller mode
(pa_push.caller_refusal mode "slack", slack_parent, answeredBy).

Run: python3 -m unittest -v tests/test_pa_slack_live.py
Temp homes only (HERDR_PA_HOME, CLAUDE_CONFIG_DIR, HERDR_APP_HOME). No network: Slack's Web API is a recorder
(Listener(api=...), pa_slack_live.OPENER), the WebSocket peer is the other end of socket.socketpair() (no listening
socket), hc and pa-push-main are recorders. Tokens are placeholders (xapp-TEST..., xoxb-TEST...); no real token file
is read.
"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TOOLS = os.path.join(REPO, "runtime", "tools")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="t217-slack-"))

_HOMES = {"HERDR_PA_HOME": os.path.join(TMP, "pa"), "CLAUDE_CONFIG_DIR": os.path.join(TMP, "claude"),
          "HERDR_APP_HOME": os.path.join(TMP, "app")}
_saved_env = {k: os.environ.get(k) for k in _HOMES}
_saved_mods = {k: sys.modules.get(k) for k in ("pa", "pa_hooks", "pa_push", "pa_phone", "pa_slack_live")}
_saved_path = list(sys.path)
os.environ.update(_HOMES)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(TOOLS, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pa = _load("pa")
pa_hooks = _load("pa_hooks")
pa_push = _load("pa_push")
pa_phone = _load("pa_phone")
try:
    sl = _load("pa_slack_live")
except FileNotFoundError:  # before the tool exists (the failing-tests commit)
    sl = None
for _k, _v in _saved_mods.items():
    if _v is None:
        sys.modules.pop(_k, None)
    else:
        sys.modules[_k] = _v
for _k, _v in _saved_env.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v
sys.path[:] = _saved_path
assert pa.ROOT.startswith(TMP), "pa.py must use the temp homes"

APP_TOKEN, BOT_TOKEN = "xapp-TEST-0000000000-app", "xoxb-TEST-0000000000-bot"
OWNER, OTHER_USER, TEAM, ENT, DM = "U0123ABCD", "U0999ZZZZ", "T0TEAM01", "E0ENT001", "D0DM00001"
SPACE, SPACE2 = "sp1aaaaaaaaaaaa", "sp2bbbbbbbbbbbb"
NOW = 1797500000.0  # 2026-12-15T... UTC
CONFIG = {"user": OWNER, "team": TEAM, "enterprise": ENT, "host": "box.example", "app": "herdr-me", "aliases": {}}
TOKENS = {"app": APP_TOKEN, "bot": BOT_TOKEN, "rotated": "2026-12-01T00:00:00Z"}


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        if sl is None:
            self.fail("runtime/tools/pa_slack_live.py does not exist yet")
        shutil.rmtree(os.path.join(pa.ROOT, "slack-live"), ignore_errors=True)
        pa.write_json(os.path.join(pa.ROOT, "registry.json"), {"version": 1, "agents": []})


# ---- fixtures ----------------------------------------------------------------------------------------------------

def space_dir(space=SPACE):
    return os.path.join(pa.ROOT, "spaces", space)


def make_space(space=SPACE, name="Proj", terminal="t9", cards=(), rules=None):
    d = space_dir(space)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(os.path.join(d, "decisions"))
    pa.write_json(os.path.join(d, "agent.json"), {"space": space, "name": name, "project": os.path.join(TMP, "proj"),
                                                  "profile": "personal", "terminal": terminal, "sessionId": "session-abcdefgh"})
    for c in cards:
        pa.write_json(os.path.join(d, "decisions", c["id"] + ".json"), c)
    pa.write_json(os.path.join(d, "rules.json"), rules or {"version": 1, "rules": []})
    pa.write_json(os.path.join(d, "ledger.json"), {"version": 1, "tasks": []})
    reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json")) or {"version": 1, "agents": []}
    reg["agents"] = [a for a in reg["agents"] if a.get("space") != space] + [
        {"space": space, "name": name, "project": "p", "profile": "personal", "terminal": terminal}]
    pa.write_json(os.path.join(pa.ROOT, "registry.json"), reg)
    with open(os.path.join(d, "heartbeat"), "w") as f:
        f.write("{} {}\n".format(int(time.time()), terminal))
    return d


def card(cid="d-1", **kw):
    c = {"id": cid, "status": "open", "task": "t-1", "created": "2026-12-17T10:00:00Z", "question": "Which one?",
         "options": [{"label": "Alpha", "detail": "a"}, {"label": "Beta", "detail": "b"}]}
    c.update(kw)
    return c


def card_json(cid="d-1", space=SPACE):
    with open(os.path.join(space_dir(space), "decisions", cid + ".json")) as f:
        return json.load(f)


class Hc:
    """pa_phone.call_hc's stand-in: every argv kept; get says live and idle (or as set)."""

    def __init__(self, status="idle", send_ok=True):
        self.calls, self.status, self.send_ok = [], status, send_ok

    def __call__(self, argv, timeout=30):
        self.calls.append(argv)
        if argv[0] == "get":
            space = SPACE2 if argv[1] == "t8" else SPACE
            return 0, json.dumps({"state": "live", "labels": {"herdr.pa": space}, "status": {"state": self.status}}), ""
        if argv[0] == "send":
            return (0, "sent", "") if self.send_ok else (1, "", "hc: the program is blocked")
        return 1, "", "unexpected"

    def sends(self):
        return [c for c in self.calls if c[0] == "send"]


class Api:
    """Slack's Web API stand-in: every (method, token, body) kept; chat.postMessage answers ok with a ts after the
    clock's now."""

    def __init__(self, clock):
        self.calls, self.clock, self.n, self.replies = [], clock, 0, []

    def __call__(self, method, token, body=None):
        self.calls.append((method, token, body))
        if self.replies:
            return self.replies.pop(0)
        if method == "chat.postMessage":
            self.n += 1
            return {"ok": True, "ts": "{:.6f}".format(self.clock.t + self.n / 1000.0)}
        return {"ok": True}

    def posts(self):
        return [b["text"].replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
                for m, _t, b in self.calls if m == "chat.postMessage"]

    def bodies(self):
        return [b for m, _t, b in self.calls if m == "chat.postMessage"]


class Clock:
    def __init__(self):
        self.t, self.m, self.slept = NOW, 1000.0, []

    def now(self):
        return self.t

    def mono(self):
        return self.m

    def sleep(self, s):
        self.slept.append(s)
        self.m += s
        self.t += s


class Push:
    """pa-push-main's stand-in: check passes with seen S1 (or as set); run answers ok."""

    def __init__(self, seen="S1", ok=True):
        self.calls, self.seen, self.ok = [], seen, ok

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        if argv[0] == "check":
            return 0, {"ok": self.ok, "done": False, "seen": self.seen, "caller": {"ok": True}, "facts": {"commit": "abc1234"},
                       "refusal": None if self.ok else {"check": "C9", "message": "behind"}}, ""
        return 0, {"ok": True, "done": True, "answer": argv[argv.index("--answer") + 1],
                   "result": {"url": "u", "branch": "main", "from": "a" * 40, "to": "b" * 40}, "message": "pushed"}, ""


class Live(Base):
    """A listener with recorders; send(text) delivers one event from the owner in the DM."""

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.api = Api(self.clock)
        self.hc = Hc()
        self.push = Push()
        p = mock.patch.object(pa_phone, "call_hc", self.hc)
        p.start()
        self.addCleanup(p.stop)
        self.n = 0
        sl.write_private(sl.path("config.json"), dict(CONFIG))
        self.lst = self.listener()

    def listener(self, state=None, config=None):
        return sl.Listener(dict(config or CONFIG, aliases=dict((config or CONFIG)["aliases"])), dict(TOKENS), api=self.api,
                           now=self.clock.now, mono=self.clock.mono, sleep=self.clock.sleep, push_tool=self.push,
                           state=state or {"dm": None, "highWater": 0.0, "seen": []})

    def envelope(self, text=None, user=OWNER, channel=DM, ts=None, eid=None, team=TEAM, ent=ENT, extra=None, **event):
        self.n += 1
        self.clock.t += 1
        ev = {"type": "message", "channel_type": "im", "channel": channel, "user": user,
              "ts": ts or "{:.6f}".format(self.clock.t), "text": text}
        ev.update(event)
        if text is None:
            ev.pop("text")
        payload = {"type": "event_callback", "team_id": team, "enterprise_id": ent, "event_id": eid or "Ev{:06d}".format(self.n),
                   "event": ev}
        payload.update(extra or {})
        return {"envelope_id": "env-{}".format(self.n), "type": "events_api", "payload": payload,
                "accepts_response_payload": False}

    def send(self, text, **kw):
        before = len(self.api.posts())
        self.lst.handle_envelope(self.envelope(text, **kw))
        return self.api.posts()[before:]

    def first(self):
        """The DM saved by a first message."""
        got = self.send("help")
        self.assertIn("This DM is {} (saved).".format(DM), got[0])
        return got


# ---- V1, V2: setup and the token files (R3, R4; H1..H4) ----------------------------------------------------------

class Setup(Base):
    def run_setup(self, answers, secrets_, api=None, exist_answer=None):
        out = []
        asks = list(([exist_answer] if exist_answer is not None else []) + answers)
        secs = list(secrets_)
        api = api or (lambda method, token, body=None: {"ok": True, "team_id": TEAM, "enterprise_id": ENT, "user": "herdr-me"})
        code = sl.cmd_setup(ask=lambda q: asks.pop(0), secret=lambda q: secs.pop(0), api=api, out=out.append,
                            fqdn=lambda: "Box.Example")
        return code, out

    def test_h1_member_ids(self):
        for bad in ("u0123abcd", "U0123ABCD please", "<@U0123ABCD>", "@name", "https://x.slack.com/team/U0123ABCD",
                    "C0123ABCD", "B0123ABCD", "T0123ABCD", "", "-x", "--help", "\uff350123ABCD", "U012345", "U0123456789AB",
                    "U0123\x07ABC", "U0123ABCD\n"):
            self.assertIsNotNone(sl.member_refusal(bad), repr(bad))
        for good in ("U0123ABCD", "W0123ABCDEF", "U01234567890"):
            self.assertIsNone(sl.member_refusal(good), good)
        code, out = self.run_setup(["<@U0123ABCD>"], [APP_TOKEN, BOT_TOKEN])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(sl.path("tokens.json")))
        self.assertFalse(os.path.exists(sl.path("config.json")))

    def test_h2_tokens(self):
        for kind, bad in (("app", "xoxp-TEST-0000000000"), ("app", "xoxc-TEST-0000000000"), ("app", BOT_TOKEN),
                          ("bot", APP_TOKEN), ("bot", 'xoxb-TEST"000000000'), ("bot", "xoxb-" + "a" * 9),
                          ("bot", "xoxb-" + "a" * 301), ("app", "xapp-TEST\x00000000000")):
            self.assertIsNotNone(sl.token_refusal(kind, bad), (kind, bad[:12]))
            self.assertNotIn("TEST", sl.token_refusal(kind, bad))
        self.assertIsNone(sl.token_refusal("bot", "xoxb-" + "a" * 300))
        code, out = self.run_setup([OWNER], [APP_TOKEN + " \n", " " + BOT_TOKEN])  # trimmed
        self.assertEqual((code, out), (0, ["ok"]))
        self.assertEqual(sl.read_tokens()["bot"], BOT_TOKEN)

    def test_h2_slack_refusal_names_only_the_code(self):
        def api(method, token, body=None):
            return {"ok": False, "error": "invalid_auth", "warning": "xoxb-TEST leaked?"}
        code, out = self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN], api=api)
        self.assertEqual(code, 1)
        self.assertEqual(out, ["Refused: auth.test said invalid_auth. Nothing was saved."])
        self.assertFalse(os.path.exists(sl.path("tokens.json")))
        code, out = self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN], api=lambda m, t, b=None: {"ok": False, "error": "<b>" + BOT_TOKEN})
        self.assertNotIn("TEST", " ".join(out))

    def test_v1_no_token_in_any_output_or_file_but_tokens_json(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code, said = self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN])
        self.assertEqual(code, 0)
        self.assertNotIn("TEST", out.getvalue() + " ".join(said))
        for name in os.listdir(sl.folder()):
            if name != "tokens.json":
                with open(os.path.join(sl.folder(), name)) as f:
                    self.assertNotIn("TEST", f.read(), name)
        config = sl.read_config()
        self.assertEqual((config["user"], config["team"], config["enterprise"], config["host"], config["app"]),
                         (OWNER, TEAM, ENT, "box.example", "herdr-me"))

    def test_v2_modes_and_replace(self):
        self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN])
        self.assertEqual(stat.S_IMODE(os.stat(sl.folder()).st_mode), 0o700)
        for name in ("tokens.json", "config.json"):
            self.assertEqual(stat.S_IMODE(os.stat(sl.path(name)).st_mode), 0o600, name)
        inode = os.stat(sl.path("tokens.json")).st_ino
        code, out = self.run_setup([], [], exist_answer="n")
        self.assertEqual((code, out), (1, ["Nothing changed."]))
        code, out = self.run_setup([OWNER], [APP_TOKEN, "xoxb-TEST-1111111111-bot"], exist_answer="y")
        self.assertEqual(code, 0)
        self.assertEqual(sl.read_tokens()["bot"], "xoxb-TEST-1111111111-bot")
        self.assertNotEqual(os.stat(sl.path("tokens.json")).st_ino, inode)  # a new file, never edited in place

    def test_h3_token_file_refusals(self):
        self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN])
        p = sl.path("tokens.json")
        good = open(p).read()

        def put(text, mode=0o600):
            if os.path.lexists(p):
                os.unlink(p)
            with open(p, "w") as f:
                f.write(text)
            os.chmod(p, mode)

        for mode in (0o644, 0o640, 0o604):
            put(good, mode)
            with self.assertRaises(sl.Refused) as e:
                sl.read_tokens()
            self.assertIn("group or others", str(e.exception))
        put("not json")
        self.assertRaises(sl.Refused, sl.read_tokens)
        put(json.dumps({"app": APP_TOKEN}))
        with self.assertRaises(sl.Refused) as e:
            sl.read_tokens()
        self.assertNotIn("TEST", str(e.exception))
        os.unlink(p)
        other = os.path.join(TMP, "other.json")
        with open(other, "w") as f:
            f.write(good)
        os.chmod(other, 0o600)
        for target in (other, "/dev/null"):
            if os.path.lexists(p):
                os.unlink(p)
            os.symlink(target, p)
            with self.assertRaises(sl.Refused) as e:
                sl.read_tokens()
            self.assertIn("symbolic link", str(e.exception))
        os.unlink(p)
        put(good)
        uid = os.getuid()
        with mock.patch.object(sl.os, "getuid", lambda: uid + 1):
            with self.assertRaises(sl.Refused) as e:
                sl.read_tokens()
            self.assertIn("another user", str(e.exception))
        self.assertEqual(sl.read_tokens()["app"], APP_TOKEN)
        os.chmod(sl.folder(), 0o750)
        self.assertRaises(sl.Refused, sl.read_tokens)
        os.chmod(sl.folder(), 0o700)

    def test_h3_folder_is_a_link(self):
        real = os.path.join(TMP, "elsewhere")
        os.makedirs(real, 0o700, exist_ok=True)
        os.symlink(real, sl.folder())
        try:
            self.assertRaises(sl.Refused, sl.ensure_folder)
            self.assertRaises(sl.Refused, sl.read_tokens)
        finally:
            os.unlink(sl.folder())

    def test_h4_agent_callers(self):
        person = [{"pid": 300, "comm": "-zsh", "args": "-zsh"}, {"pid": 299, "comm": "sshd", "args": "sshd: p"},
                  {"pid": 1, "comm": "systemd", "args": "/sbin/init"}]
        self.assertIsNone(sl.setup_refusal({"PATH": "/bin"}, person))
        self.assertIn("CLAUDECODE", sl.setup_refusal({"CLAUDECODE": "1"}, person))
        self.assertIn("claude", sl.setup_refusal({}, [{"pid": 5, "comm": "claude", "args": "claude"}] + person))
        self.assertIn("Herdr", sl.setup_refusal({"HC_TERMINAL_ID": "t3"}, person))  # hc run pa-slack-live setup
        self.assertIn("Herdr", sl.setup_refusal({}, [{"pid": 5, "comm": "herdr-core", "args": "herdr-core"}] + person))
        self.assertIn("ps failed", sl.setup_refusal({}, None))
        self.assertIn("claude", sl.person_refusal({}, [{"pid": 5, "comm": "claude", "args": "claude"}] + person))
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), contextlib.redirect_stderr(out):
            for action in ("setup", "start", "stop", "run"):
                self.assertEqual(sl.main([action]), 3, action)
        self.assertFalse(os.path.exists(sl.path("tokens.json")))

    def test_r6_run_only_on_the_saved_host(self):
        self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN])
        with self.assertRaises(sl.Refused) as e:
            sl.cmd_run(fqdn=lambda: "other.example")
        self.assertIn("box.example", str(e.exception))

    def test_r6_start_argv(self):
        self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN])
        calls = []
        with mock.patch.object(sl, "person_refusal", lambda: None), \
                mock.patch.object(sl.subprocess, "call", lambda argv, **kw: calls.append(argv) or 0):
            self.assertEqual(sl.main(["start"]), 0)
            self.assertEqual(sl.main(["stop"]), 0)
        self.assertEqual(calls, [["hc", "run", "--bg", "--keep", "--no-parent", "--name", "pa-slack-live", "--",
                                  "pa-slack-live", "run"], ["hc", "kill", "pa-slack-live"]])
        self.assertNotIn("TEST", json.dumps(calls))

    def test_r6_one_listener_and_status(self):
        self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN])
        self.assertEqual(sl.status_lines()[0], "stopped")
        import fcntl
        with open(sl.path("listener.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            with self.assertRaises(sl.Refused) as e:
                sl.cmd_run(fqdn=lambda: "box.example")
            self.assertIn("another", str(e.exception))

    def test_r6_status_never_takes_the_lock(self):
        """status and pa-slack-say read the listener's pid from status.json: a run that starts at that instant
        still gets the lock."""
        self.run_setup([OWNER], [APP_TOKEN, BOT_TOKEN])
        sl.write_private(sl.path("status.json"), {"pid": os.getpid(), "host": "box.example"})
        listener = "/usr/bin/python3 /home/p/.local/bin/pa-slack-live run"
        with mock.patch.object(sl.fcntl, "flock", mock.Mock(side_effect=AssertionError("status took the lock"))):
            with mock.patch.object(sl, "process_args", lambda pid: listener if pid == os.getpid() else None):
                self.assertEqual(sl.status_lines()[0], "running")
                self.assertTrue(sl.listener_running())
            with mock.patch.object(sl, "process_args", lambda pid: "/usr/bin/python3 -m unittest"):
                self.assertEqual(sl.status_lines()[0], "stopped")  # the pid is another program now
            with mock.patch.object(sl, "process_args", lambda pid: None):
                self.assertEqual(sl.status_lines()[0], "stopped")  # no such process
        sl.write_private(sl.path("status.json"), {"pid": "x"})
        self.assertEqual(sl.status_lines()[0], "stopped")
        args = sl.process_args(os.getpid())
        self.assertIn("python", (args or "").lower())

    def test_r6_run_writes_its_pid_at_once(self):
        clock = Clock()
        lst = sl.Listener(dict(CONFIG), dict(TOKENS), api=Api(clock), now=clock.now, mono=clock.mono, sleep=clock.sleep,
                          push_tool=Push(), state={"dm": None, "highWater": 0.0, "seen": []})

        def connect():
            self.assertEqual(sl.read_private(sl.path("status.json"))["pid"], os.getpid())
            raise sl.Fatal("invalid_auth")
        with mock.patch.object(sl.threading, "Thread", mock.MagicMock()):
            self.assertRaises(sl.Fatal, lst.run_forever, connect)

    def test_api_puts_the_token_only_in_the_header(self):
        seen = []

        def opener(req, timeout):
            seen.append(req)
            return 200, {}, b'{"ok": true}'
        with mock.patch.object(sl, "OPENER", opener):
            self.assertEqual(sl.call_api("auth.test", BOT_TOKEN), {"ok": True})
        req = seen[0]
        self.assertEqual(req.full_url, "https://slack.com/api/auth.test")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + BOT_TOKEN)
        self.assertNotIn("TEST", req.full_url + req.data.decode())
        with mock.patch.object(sl, "OPENER", lambda r, t: (429, {"Retry-After": "7"}, b"")):
            self.assertEqual(sl.call_api("chat.postMessage", BOT_TOKEN, {})["retry_after"], 7)
        with mock.patch.object(sl, "OPENER", lambda r, t: (_ for _ in ()).throw(OSError("down " + BOT_TOKEN))):
            self.assertEqual(sl.call_api("auth.test", BOT_TOKEN), {"ok": False, "error": "network"})


# ---- V3, V4: the WebSocket client (R7, R8) -----------------------------------------------------------------------

def server_frame(opcode, payload, fin=True):
    return sl.encode_frame(opcode, payload, mask=False, fin=fin)


def read_client_frame(sock):
    """(fin, opcode, payload, masked) of one frame the client sent."""
    def exact(n):
        out = b""
        while len(out) < n:
            got = sock.recv(n - len(out))
            if not got:
                raise EOFError
            out += got
        return out
    b0, b1 = exact(2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack("!H", exact(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", exact(8))[0]
    key = exact(4) if b1 & 0x80 else b"\0\0\0\0"
    data = bytes(b ^ key[i % 4] for i, b in enumerate(exact(n)))
    return bool(b0 & 0x80), b0 & 0x0F, data, bool(b1 & 0x80)


def send_in_thread(sock, data):
    """A thread sending data on sock (more than a socketpair buffers), and the list its send error goes to."""
    errors = []

    def send():
        try:
            sock.sendall(data)
        except OSError as e:
            errors.append(e)
    t = threading.Thread(target=send)
    t.start()
    return t, errors


class WebSocketClient(Base):
    def pair(self):
        a, b = socket.socketpair()
        a.settimeout(5)
        b.settimeout(5)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        return sl.WebSocket(a), b

    def test_handshake(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        got = {}

        def server(accept=None):
            req = b""
            while b"\r\n\r\n" not in req:
                req += b.recv(4096)
            lines = req.decode().split("\r\n")
            got["line"] = lines[0]
            key = next(l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("sec-websocket-key"))
            acc = accept or base64.b64encode(hashlib.sha1((key + sl.WS_GUID).encode()).digest()).decode()
            b.sendall("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Accept: {}\r\n\r\n".format(acc).encode() + server_frame(1, b"hi"))
        t = threading.Thread(target=server)
        t.start()
        ws = sl.handshake(a, "wss-primary.slack.com", "/link/?ticket=x")
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(got["line"], "GET /link/?ticket=x HTTP/1.1")
        self.assertEqual(ws.recv(), ("text", "hi"))  # bytes after the headers are kept
        a2, b2 = socket.socketpair()
        self.addCleanup(a2.close)
        self.addCleanup(b2.close)
        b = b2
        t = threading.Thread(target=server, kwargs={"accept": "wrong"})
        t.start()
        with self.assertRaises(sl.WSError):
            sl.handshake(a2, "h", "/")
        t.join(5)
        self.assertFalse(t.is_alive())

    def test_v3_masked_frames_and_fragments(self):
        ws, peer = self.pair()
        ws.send_text("héllo")
        fin, op, data, masked = read_client_frame(peer)
        self.assertEqual((fin, op, data.decode(), masked), (True, 1, "héllo", True))
        peer.sendall(server_frame(1, b"ab", fin=False) + server_frame(0x9, b"p1") + server_frame(0, b"cd", fin=False)
                     + server_frame(0, b"ef"))
        self.assertEqual(ws.recv(), ("text", "abcdef"))
        fin, op, data, masked = read_client_frame(peer)  # the ping got its pong, masked
        self.assertEqual((op, data, masked), (0xA, b"p1", True))
        # 70 kB (a 64-bit length) is more than a Mac socketpair buffers: sent from a thread while recv reads it
        t, errors = send_in_thread(peer, server_frame(2, b"\x00\x01") + server_frame(0xA, b"") + server_frame(1, b"x" * 70000))
        self.assertEqual(ws.recv(), ("text", "x" * 70000))  # binary and pong skipped; a 64-bit length
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(errors, [])

    def test_v3_close_handshake(self):
        ws, peer = self.pair()
        peer.sendall(server_frame(8, struct.pack("!H", 1001)))
        self.assertEqual(ws.recv(), ("close", 1001))
        fin, op, data, masked = read_client_frame(peer)
        self.assertEqual((op, data, masked), (8, struct.pack("!H", 1001), True))

    def test_v3_refusals(self):
        for frames in (struct.pack("!BBQ", 0x81, 127, sl.MAX_MESSAGE + 1),  # a frame over 1 MB
                       bytes([0x81, 0x81]) + b"\0\0\0\0a",  # a masked server frame
                       server_frame(0, b"x"),  # continuation with no message
                       bytes([0x89, 126]) + struct.pack("!H", 200) + b"p" * 200,  # a long control frame
                       server_frame(1, b"\xff\xfe"),  # not UTF-8
                       bytes([0xC1, 0x01, 0x61])):  # reserved bit
            ws, peer = self.pair()
            peer.sendall(frames)
            with self.assertRaises(sl.WSError):
                ws.recv()
        ws, peer = self.pair()  # a message over 1 MB in two frames
        t, _ = send_in_thread(peer, server_frame(1, b"a", fin=False) + server_frame(0, b"b" * sl.MAX_MESSAGE))
        with self.assertRaises(sl.WSError):
            ws.recv()
        ws.sock.close()  # the rest of the 1 MB is never read: the sender stops with a broken pipe
        t.join(5)
        self.assertFalse(t.is_alive())
        ws, peer = self.pair()
        peer.close()
        self.assertRaises(sl.WSError, ws.recv)

    def test_v3_tls_checks(self):
        ctx = sl.tls_context()
        self.assertTrue(ctx.check_hostname)
        import ssl
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        with self.assertRaises(sl.WSError):
            sl.connect_ws("ws://slack.example/x")  # only wss://
        with self.assertRaises(sl.WSError):
            sl.connect_ws("https://slack.example/x")

    def test_v4_ack_first(self):
        """Each envelope is acknowledged on the reader thread before any handling: with no worker running at all,
        the acks still arrive, in order, and the envelopes wait in the queue."""
        clock = Clock()
        lst = sl.Listener(dict(CONFIG), dict(TOKENS), api=Api(clock), now=clock.now, mono=clock.mono, sleep=clock.sleep,
                          push_tool=Push(), state={"dm": None, "highWater": 0.0, "seen": []})
        order, put = [], lst.events.put
        lst.events.put = lambda env: (order.append(("put", env["envelope_id"])), time.sleep(0.3), put(env))  # a slow put
        ws, peer = self.pair()
        send = ws.send_text
        ws.send_text = lambda text: (order.append(("ack", json.loads(text)["envelope_id"])), send(text))
        out = {}
        t = threading.Thread(target=lambda: out.update(why=lst.read_loop(ws)))
        t.start()
        for k in range(3):
            peer.sendall(server_frame(1, json.dumps({"envelope_id": "e{}".format(k), "type": "events_api",
                                                     "payload": {}}).encode()))
        acks = [json.loads(read_client_frame(peer)[2]) for _ in range(3)]
        self.assertEqual(acks, [{"envelope_id": "e0"}, {"envelope_id": "e1"}, {"envelope_id": "e2"}])
        deadline = time.monotonic() + 5  # read_loop puts each envelope after its ack, on its own thread
        while lst.events.qsize() < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(lst.events.qsize(), 3)
        self.assertEqual(order, [(step, "e{}".format(k)) for k in range(3) for step in ("ack", "put")])
        peer.sendall(server_frame(1, json.dumps({"envelope_id": "e9", "type": "disconnect", "reason": "refresh_requested"}).encode()))
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(out["why"], "disconnect refresh_requested")
        self.assertEqual(json.loads(read_client_frame(peer)[2]), {"envelope_id": "e9"})
        ws, peer = self.pair()
        peer.sendall(server_frame(1, json.dumps({"type": "disconnect", "reason": "link_disabled"}).encode()))
        self.assertRaises(sl.Fatal, lst.read_loop, ws)

    def test_r7_reconnect_backoff_and_fatal(self):
        clock = Clock()
        lst = sl.Listener(dict(CONFIG), dict(TOKENS), api=Api(clock), now=clock.now, mono=clock.mono, sleep=clock.sleep,
                          push_tool=Push(), state={"dm": None, "highWater": 0.0, "seen": []})
        tries = []

        def connect():
            tries.append(1)
            if len(tries) < 5:
                raise OSError("refused")
            raise sl.Fatal("invalid_auth")
        with mock.patch.object(sl.threading, "Thread", mock.MagicMock()):
            self.assertRaises(sl.Fatal, lst.run_forever, connect)
        self.assertEqual(len(tries), 5)
        delays = clock.slept
        for got, base in zip(delays, (1, 2, 4, 8)):
            self.assertTrue(0.8 * base <= got <= 1.2 * base, (got, base))
        self.assertEqual(sl.read_private(sl.path("status.json"))["lastError"], "invalid_auth")
        api = Api(clock)
        api.replies = [{"ok": False, "error": "invalid_auth"}]
        lst.api = api
        self.assertRaises(sl.Fatal, lst.connect)


# ---- V5: the event filter (R9, R10; H5..H7) ----------------------------------------------------------------------

class Events(Live):
    def setUp(self):
        super().setUp()
        make_space()

    def test_owner_message_is_handled_and_the_dm_saved(self):
        got = self.first()
        self.assertIn("Commands", got[-1])
        self.assertEqual(sl.read_state()["dm"], DM)

    def test_h5_senders_dropped(self):
        self.first()
        cases = [dict(user=OTHER_USER), dict(channel="D0OTHER01"), dict(channel="C0CHAN001"), dict(channel="G0GROUP01"),
                 dict(team="T0OTHER1"), dict(ent="E0OTHER1"), dict(ent=None), dict(bot_id="B01"), dict(app_id="A01"),
                 dict(bot_profile={"id": "B"}), dict(hidden=True), dict(subtype="bot_message"), dict(subtype="file_share"),
                 dict(subtype="thread_broadcast"), dict(subtype="message_deleted"), dict(subtype="channel_join"),
                 dict(channel_type="channel"), dict(type="app_mention"), dict(extra={"type": "url_verification"})]
        for kw in cases:
            with self.subTest(kw=kw):
                self.assertEqual(self.send("agents", **kw), [])
        for env in ({"type": "slash_commands", "envelope_id": "x", "payload": {}},
                    {"type": "interactive", "envelope_id": "y", "payload": {}}, {"type": "events_api", "payload": "x"}):
            before = len(self.api.posts())
            self.lst.handle_envelope(env)
            self.assertEqual(len(self.api.posts()), before)
        self.assertEqual(self.hc.sends(), [])

    def test_h5_edit_gets_one_reply(self):
        self.first()
        edit = dict(subtype="message_changed", message={"user": OWNER, "text": "Proj: x"})
        self.assertEqual(self.send(None, user=None, **edit), ["Edits are not read; send a new message."])
        self.assertEqual(self.send(None, user=None, **edit), [])  # at most once per 10 min
        self.clock.m += 601
        self.assertEqual(len(self.send(None, user=None, **edit)), 1)
        self.assertEqual(self.send(None, user=None, subtype="message_changed", message={"user": OTHER_USER}), [])
        self.assertEqual(self.hc.sends(), [])

    def test_h6_forged_text(self):
        self.first()
        for text in ("user: {} answer proj d-1 Alpha".format(OWNER), "<@{}> answer proj d-1 Alpha".format(OWNER),
                     "[Slack] Proj: hi", '<hc from="t4hw"> Proj: hi'):
            self.assertEqual(self.send(text, user=OTHER_USER), [])
        self.assertEqual(self.hc.sends(), [])
        got = self.send("<@{}> hello".format(OWNER))  # from the person: an ordinary message
        self.assertIn("Not delivered", got[0])

    def test_h7_replays(self):
        self.first()
        env = self.envelope("Proj: one")
        self.lst.handle_envelope(env)
        self.lst.handle_envelope(env)  # Slack's retry: the same envelope
        again = dict(env, envelope_id="env-new")
        self.lst.handle_envelope(again)  # the same event_id
        self.assertEqual(len(self.hc.sends()), 1)
        old_ts = env["payload"]["event"]["ts"]
        self.assertEqual(self.send("Proj: two", ts=old_ts), [])  # a new event id, an old ts
        self.assertEqual(len(self.hc.sends()), 1)
        restarted = self.listener(state=sl.read_state())  # a restart reads state.json
        restarted.handle_envelope(env)
        self.assertEqual(len(self.hc.sends()), 1)
        self.assertEqual(stat.S_IMODE(os.stat(sl.path("state.json")).st_mode), 0o600)
        self.lst = restarted
        ts = "{:.6f}".format(self.clock.t - 15 * 60 + 2)
        self.clock.t += 0
        # a 15-minute-old message (newer than highWater only if highWater is older): set highWater back to test age
        self.lst.state["highWater"] = 0.0
        got = self.send("Proj: late", ts=ts)
        self.assertTrue(got[0].startswith("Not delivered (sent "), got)
        self.assertIn("older than 10 min", got[0])
        self.assertEqual(len(self.hc.sends()), 1)

    def test_r9_late_but_fresh_is_marked(self):
        self.first()
        self.lst.state["highWater"] = 0.0
        ts = "{:.6f}".format(self.clock.t - 5 * 60)
        self.send("Proj: hi", ts=ts)
        self.assertRegex(self.hc.sends()[-1][3], r"^\[Slack\] \(sent \d\d:\d\dZ\) hi$")

    def test_r9_seen_is_capped(self):
        self.first()
        for k in range(sl.SEEN_KEPT + 5):
            self.lst.remember("E{}".format(k), None)
        self.assertEqual(len(sl.read_state()["seen"]), sl.SEEN_KEPT)

    def test_hello_with_two_connections(self):
        self.first()
        self.lst.handle_envelope({"type": "hello", "num_connections": 2})
        self.lst.handle_envelope({"type": "hello", "num_connections": 2})
        self.assertEqual(self.api.posts().count("Another listener is connected to this app; events are split between them."), 1)


# ---- V6: text, targets and relay (R11, R12, R14; H8..H10) --------------------------------------------------------

class Relay(Live):
    def setUp(self):
        super().setUp()
        make_space()
        make_space(SPACE2, name="Big-Proj-Migration", terminal="t8")
        self.first()

    def relayed(self, text):
        """What hc send carries for a message sent just now: its sent time (UTC) and the text."""
        return "[Slack] (sent {}) {}".format(sl.shown_time(self.clock.t, self.clock.t), text)

    def test_render(self):
        self.assertEqual(sl.render("<@U0123ABCD> see <#C0123|general> <https://a.example/x?a=1&amp;b=2|the doc> "
                                   "<https://b.example> <!channel> <!here> &lt;script&gt; &amp;"),
                         "@U0123ABCD see #general the doc (https://a.example/x?a=1&b=2) https://b.example @channel @here "
                         "<script> &")

    def test_h8_text(self):
        for text in ("x" * 4001, "", "   ", "a\x1b[201~b", "a\x1b]52;c;eA==\x07", "a\x9bb", "a\x00b", "a\rb", "a\x07b",
                     "a\x7fb", "a\u202eb", "a\u2066b"):
            with self.subTest(text=repr(text[:12])):
                got = self.send("Proj: " + text if text.strip() else text)
                self.assertTrue(got and got[0].startswith("Not delivered"), got)
        self.assertEqual(self.hc.sends(), [])
        for text, sent in (("Proj: a\tb", "a\tb"), ("Proj: &lt;script&gt;", "<script>"), ("Proj: <!channel> hi", "@channel hi"),
                           ("Proj: <https://x.example/a|b|c>", "b|c (https://x.example/a)"), ("Proj: 你好 🎉", "你好 🎉")):
            self.send(text)
            self.assertEqual(self.hc.sends()[-1], ["send", "t9", "--", self.relayed(sent)])
        self.assertEqual(self.send("Proj: look", files=[{"id": "F1"}]), ["Files are not relayed."])
        self.assertEqual(self.send("Proj: look", attachments=[{"x": 1}]), ["Files are not relayed."])

    def test_h9_targets(self):
        self.lst.config["aliases"] = {"proj2": SPACE2}
        self.send("Proj: a")
        self.send("proj2: b")
        self.send("big-proj-migration: c")
        self.assertEqual([c[1] for c in self.hc.sends()], ["t9", "t8", "t8"])
        for text in ("proj : x", "proj.: x", "Big: x", "../x: y", "-x: y", "--force: y", "t4hw: y", ": x", ":x",
                     "a" * 81 + ": x", "\uff21dsep: x", "Proj:", "Proj:   ", "hello"):
            with self.subTest(text=text):
                got = self.send(text)
                self.assertTrue(got[0].startswith("Not delivered"), got)
                self.assertIn("Agents: Proj, Big-Proj-Migration (proj2)", got[0])
        self.assertEqual(len(self.hc.sends()), 3)

    def test_h9_ambiguous(self):
        make_space("sp3ccccccccccc", name="proj", terminal="t7")
        got = self.send("PROJ: x")
        self.assertIn("more than one agent", got[0])
        self.assertEqual(self.hc.sends(), [])

    def test_h10_text_after_dashdash(self):
        for text in ("-x", "--force", "/clear", "!ls", "#x", "$(rm -rf ~)", "'; rm -rf ~'"):
            got = self.send("Proj: " + text)
            self.assertEqual(self.hc.sends()[-1], ["send", "t9", "--", self.relayed(text)])
            self.assertEqual("starts with" in got[0] or "leading / ! #" in got[0], text[0] in "/!#", (text, got))
        self.assertFalse(any("--force" in c[:3] for c in self.hc.calls))

    def test_r14_replies(self):
        self.assertEqual(self.send("Proj: hi"), ["Sent to Proj."])
        self.hc.send_ok = False
        self.assertIn("Not sent: Proj: hc: the program is blocked", self.send("Proj: hi")[0])
        self.hc.status = "blocked"
        self.assertEqual(self.send("Proj: hi"), ["Not sent: Proj is waiting on a prompt."])
        os.unlink(os.path.join(space_dir(), "heartbeat"))
        self.assertEqual(self.send("Proj: hi"), ["Not sent: Proj is stopped."])

    def test_agents_and_help(self):
        got = self.send("Agents.")
        self.assertIn("Proj: idle, 0 open cards", got[0])
        self.assertIn("cards [<agent>]", self.send("HELP:")[0])


# ---- V7, V8: cards, aliases and codes (R12a, R13, R15, R16; H11..H14) --------------------------------------------

class Cards(Live):
    def setUp(self):
        super().setUp()
        self.d = make_space(cards=[card(), card("d-wt", worktree="/x/wt", options=[{"label": "Delete"}, {"label": "Keep"}]),
                                   card("d-r", rule="r-1", options=[{"label": "Approve"}, {"label": "Decline"}])],
                            rules={"version": 1, "rules": [{"id": "r-1", "status": "proposed"}]})
        make_space(SPACE2, name="Other", terminal="t8")
        self.first()

    def journal(self):
        with open(os.path.join(self.d, "journal.jsonl")) as f:
            return [json.loads(l) for l in f if l.strip()]

    def test_v7_plain_answer(self):
        got = self.send("answer Proj d-1 Beta")
        self.assertIn("Read it first: card Proj d-1.", got[0])
        self.assertEqual(card_json()["status"], "open")
        shown = self.send("card proj d-1")
        self.assertIn("Which one?", shown[0])
        self.assertIn("- Beta: b", shown[0])
        self.assertEqual(self.send("answer Proj d-1 beta -- my  note"), ["d-1 answered Beta."])
        c = card_json()
        self.assertEqual((c["status"], c["answer"], c["note"], c["answeredBy"]),
                         ("answered", "Beta", "my  note", "person, in Slack (herdr-me)"))
        line = self.journal()[-1]
        self.assertEqual((line["by"], line["trigger"], line["task"], line["decision"], line["why"]),
                         ("person, in Slack (herdr-me)", "slack", "t-1", "d-1", "answered Beta: my  note"))
        self.assertEqual(self.hc.sends()[-1], ["send", "t9", "--", "decision d-1 answered"])

    def test_rule_declined_in_slack(self):
        rules = {"version": 1, "rules": [{"id": "r-2", "status": "proposed"}]}
        self.d = make_space(cards=[card("d-r2", rule="r-2", options=[{"label": "Approve"}, {"label": "Decline"}])], rules=rules)
        self.send("card Proj d-r2")
        self.send("answer Proj d-r2 Decline")
        rule = pa.read_json_safe(os.path.join(self.d, "rules.json"))["rules"][0]
        self.assertEqual((rule["status"], rule["history"][-1]["change"]), ("declined", "declined"))

    def test_v7_other_and_rule(self):
        self.send("card Proj d-1")
        self.assertEqual(self.send("other Proj d-1 neither, ask me later"), ["d-1 answered Other."])
        c = card_json()
        self.assertEqual((c["answer"], c["other"], c["note"]), ("Other", True, "neither, ask me later"))
        self.assertEqual(self.hc.sends()[-1][3], 'decision d-1 answered Other, in the person\'s own words: "neither, ask me later"')
        self.send("card Proj d-r")
        self.send("answer Proj d-r Approve")
        rules = pa.read_json_safe(os.path.join(self.d, "rules.json"))
        self.assertEqual(rules["rules"][0]["status"], "active")
        self.assertEqual(rules["rules"][0]["history"][-1]["change"], "approved")  # pa-phone's and the panel's word
        self.assertIsNotNone(pa.rule_new_at(rules["rules"][0]))  # a newly approved rule

    def test_h12_ids_and_labels(self):
        for text in ("card Proj ../d-1", "card Proj d-1.json", "card Proj -rf", "card Proj d 1", "card Proj"):
            got = self.send(text)
            self.assertTrue(any(w in got[0] for w in ("not a card id", "No open card", "Write: card")), (text, got))
        self.send("card Proj d-1")
        self.assertIn("No option Gamma", self.send("answer Proj d-1 Gamma")[0])
        self.assertIn("For your own words", self.send("answer Proj d-1 other")[0])
        self.assertIn("For your own words", self.send("answer Proj d-1 OTHER")[0])
        self.assertEqual(card_json()["status"], "open")
        d = make_space(SPACE2, name="Other", terminal="t8",
                       cards=[card("d-2", options=[{"label": "Same"}, {"label": "same"}, {"label": "Other"}])])
        self.send("card Other d-2")
        self.assertIn("Two options", self.send("answer Other d-2 same")[0])
        self.assertNotIn("- Other", "\n".join(self.api.posts()[-3:]))
        os.unlink(os.path.join(d, "decisions", "d-2.json"))
        os.symlink(os.path.join(self.d, "decisions", "d-1.json"), os.path.join(d, "decisions", "d-2.json"))
        self.assertIn("link", self.send("card Other d-2")[0])

    def test_h12_answered_card(self):
        self.send("card Proj d-1")
        c = card_json()
        c["status"] = "answered"
        pa.write_json(os.path.join(self.d, "decisions", "d-1.json"), c)
        self.assertIn("No open card", self.send("answer Proj d-1 Alpha")[0])

    def test_h14_changed_card_is_shown_again(self):
        self.send("card Proj d-1")
        c = card_json()
        c["question"] = "Which one, really?"
        pa.write_json(os.path.join(self.d, "decisions", "d-1.json"), c)
        got = self.send("answer Proj d-1 Alpha")
        self.assertEqual(got[0], "The card changed; here it is again.")
        self.assertIn("Which one, really?", got[1])
        self.assertEqual(card_json()["status"], "open")
        self.assertEqual(self.send("answer Proj d-1 Alpha"), ["d-1 answered Alpha."])

    def test_h7_old_card_command(self):
        self.send("card Proj d-1")
        self.lst.state["highWater"] = 0.0
        got = self.send("answer Proj d-1 Alpha", ts="{:.6f}".format(self.clock.t - 180))
        self.assertIn("older than 2 min", got[0])
        self.assertEqual(card_json()["status"], "open")

    def code_of(self, text):
        import re
        return re.search(r": (\d{6})\. Send it", text).group(1)

    def test_v8_worktree_card_needs_the_code(self):
        self.send("card Proj d-wt")
        got = self.send("answer Proj d-wt Delete")
        self.assertRegex(got[-1], r"^Code for d-wt Delete in Proj: \d{6}\. Send it as your next message within 5 min\.$")
        self.assertEqual(card_json("d-wt")["status"], "open")
        self.assertEqual(self.send(" {}. ".format(self.code_of(got[-1]))), ["d-wt answered Delete."])
        c = card_json("d-wt")
        self.assertEqual((c["answer"], c["answeredBy"]), ("Delete", "person, in Slack (herdr-me)"))
        self.assertNotIn("in conversation", c["answeredBy"])  # pa-worktree remove --card accepts it

    def test_h13_codes(self):
        cases = [lambda code: code[:3] + " " + code[3:], lambda code: "".join(chr(0xFF10 + int(ch)) for ch in code),
                 lambda code: str((int(code) + 1) % 1000000).zfill(6), lambda code: "cancel", lambda code: code + "0"]
        for wrong in cases:
            self.send("card Proj d-wt")
            code = self.code_of(self.send("answer Proj d-wt Delete")[-1])
            self.assertEqual(self.send(wrong(code)), ["Cancelled; nothing answered."])
            self.assertEqual(self.send(code)[0][:13], "Not delivered")  # one try: the right one later is no answer
            self.assertEqual(card_json("d-wt")["status"], "open")
        self.send("card Proj d-wt")
        code = self.code_of(self.send("answer Proj d-wt Delete")[-1])
        self.clock.m += 301
        self.assertEqual(self.send(code), ["Cancelled; nothing answered."])  # after 5 min
        self.send("card Proj d-wt")
        code = self.code_of(self.send("answer Proj d-wt Delete")[-1])
        self.lst.state["highWater"] = 0.0
        self.assertEqual(self.send(code, ts="{:.6f}".format(self.lst.pending["ts"] - 1)), ["Cancelled; nothing answered."])
        self.assertEqual(card_json("d-wt")["status"], "open")

    def test_h13_new_answer_replaces_the_pending_code(self):
        d = make_space(cards=[card("d-wt", worktree="/x/wt", options=[{"label": "Delete"}, {"label": "Keep"}]),
                              card("d-wt2", kind="leftovers", options=[{"label": "Close all"}, {"label": "Keep"}])])
        self.send("card Proj d-wt")
        self.send("card Proj d-wt2")
        code_a = self.code_of(self.send("answer Proj d-wt Delete")[-1])
        got = self.send("answer Proj d-wt2 Keep")
        self.assertEqual(got[0], "The earlier code for d-wt is cancelled.")
        code_b = self.code_of(got[-1])
        if code_a != code_b:
            self.assertEqual(self.send(code_a), ["Cancelled; nothing answered."])
            self.assertEqual(card_json("d-wt")["status"], "open")
        self.assertIsNone(self.lst.pending)
        _ = d

    def test_h13_restart_drops_the_code(self):
        self.send("card Proj d-wt")
        code = self.code_of(self.send("answer Proj d-wt Delete")[-1])
        self.lst = self.listener(state=sl.read_state())
        self.lst.config = dict(CONFIG)
        got = self.send(code)
        self.assertTrue(got[0].startswith("Not delivered"), got)
        self.assertEqual(card_json("d-wt")["status"], "open")

    def test_h13_code_from_someone_else_or_an_edit(self):
        self.send("card Proj d-wt")
        code = self.code_of(self.send("answer Proj d-wt Delete")[-1])
        self.assertEqual(self.send(code, user=OTHER_USER), [])
        self.assertEqual(self.send(code, bot_id="B1"), [])
        self.assertEqual(self.send(None, user=None, subtype="message_changed", message={"user": OWNER, "text": code}),
                         ["Edits are not read; send a new message."])
        self.assertIsNotNone(self.lst.pending)
        self.assertEqual(self.send(code), ["d-wt answered Delete."])

    def test_h14_card_changed_before_the_code(self):
        self.send("card Proj d-wt")
        code = self.code_of(self.send("answer Proj d-wt Delete")[-1])
        c = card_json("d-wt")
        c["context"] = "new facts"
        pa.write_json(os.path.join(self.d, "decisions", "d-wt.json"), c)
        got = self.send(code)
        self.assertIn("changed", got[0])
        self.assertEqual(card_json("d-wt")["status"], "open")

    def test_h11_aliases(self):
        self.assertEqual(self.send("alias proj Proj"), ["Saved: proj is Proj."])
        self.assertEqual(sl.read_config()["aliases"], {"proj": SPACE}) if os.path.exists(sl.path("config.json")) else None
        for text in ("alias help Proj", "alias Proj2 Proj", "alias a Proj", "alias proj-1 nobody", "alias other Other",
                     "alias proj Other"):
            with self.subTest(text=text):
                self.assertTrue(self.send(text)[0].startswith("Not saved"), text)

    def test_h11_project_agent_alias_only_its_own(self):
        self.assertIsNotNone(sl.own_space_refusal(SPACE, {"HC_TERMINAL_ID": "t8"}))
        self.assertIsNotNone(sl.own_space_refusal(SPACE, {}))
        self.assertIsNotNone(sl.own_space_refusal("../x", {"HC_TERMINAL_ID": "t9"}))
        self.assertIsNone(sl.own_space_refusal(SPACE, {"HC_TERMINAL_ID": "t9"}))

    def test_cards_list(self):
        got = self.send("cards")
        self.assertIn("Proj d-1 t-1 Which one?", got[0])
        self.assertIn("Not delivered" if False else "d-wt", got[0])
        self.assertEqual(self.send("cards Other"), ["No open cards."])

    def test_v8_push_card(self):
        d = make_space(cards=[card("d-p", kind="push", push={"commit": "abc"})])
        got = self.send("card Proj d-p")
        self.assertIn("Ready.", got[0])
        self.assertIn("- Push", got[0])
        self.assertEqual(self.push.calls[-1], ["check", "d-p", "--space", SPACE, "--json"])
        got = self.send("answer Proj d-p push")
        code = self.code_of(got[-1])
        self.assertFalse(any(c[0] == "run" for c in self.push.calls))
        got = self.send(code)
        run = [c for c in self.push.calls if c[0] == "run"]
        self.assertEqual(run, [["run", "d-p", "--answer", "Push", "--space", SPACE, "--seen", "S1", "--json"]])
        self.assertIn("decision d-p answered Push", got[0])
        self.assertIn("decision d-p answered Push", self.hc.sends()[-1][3])
        _ = d

    def test_h14_push_check_failed_or_changed(self):
        make_space(cards=[card("d-p", kind="push", push={"commit": "abc"})])
        self.send("card Proj d-p")
        self.push.ok = False
        got = self.send("answer Proj d-p Push")
        self.assertIn("check did not pass", got[0])
        self.assertIsNone(self.lst.pending)
        self.push.ok = True
        code = self.code_of(self.send("answer Proj d-p Push")[-1])
        self.clock.m += sl.FRESH + 1
        self.push.seen = "S2"
        got = self.send(code)
        self.assertIn("push facts changed", got[0])
        self.assertFalse(any(c[0] == "run" for c in self.push.calls))

    def test_v8_push_not_now_and_other(self):
        make_space(cards=[card("d-p", kind="push", push={"commit": "abc"})])
        self.send("card Proj d-p")
        code = self.code_of(self.send("other Proj d-p wait for Monday")[-1])
        self.send(code)
        run = [c for c in self.push.calls if c[0] == "run"][-1]
        self.assertEqual(run, ["run", "d-p", "--answer", "Other", "--space", SPACE, "--json", "--note", "wait for Monday"])
        self.assertNotIn("--seen", run)


# ---- V10: the outbox (R19; H16) ----------------------------------------------------------------------------------

class Outbox(Live):
    def setUp(self):
        super().setUp()
        make_space()

    def test_h16_say_refusals(self):
        for space, text in ((SPACE, "x" * 3901), (SPACE, "a\x1bb"), (SPACE, ""), (SPACE, "  \n"), ("../x", "hi"),
                            ("-x", "hi"), ("sp9nothere", "hi")):
            with self.subTest(space=space, text=text[:5]):
                self.assertRaises(sl.Refused, sl.say, space, text)
        self.assertFalse(os.path.isdir(sl.path("outbox")) and os.listdir(sl.path("outbox")))
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}):
            self.assertEqual(sl.main_say(["--space", SPACE], io.BytesIO(b"\xff\xfe")), 1)
            self.assertEqual(sl.main_say(["--space", SPACE], io.BytesIO(b"hello\n")), 0)
        p = os.path.join(sl.path("outbox"), os.listdir(sl.path("outbox"))[0])
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(json.load(open(p)), {"space": SPACE, "text": "hello", "copy": False})

    def test_v10_posts_in_order_with_names_and_copy(self):
        self.first()
        sl.say(SPACE, "first <@U1> & co")
        sl.say(SPACE, "pa-phone --space x <!channel>", copy=True)
        self.lst.flush_outbox()
        bodies = self.api.bodies()[-3:]
        self.assertEqual(bodies[0]["text"], "[Proj] first &lt;@U1&gt; &amp; co")
        self.assertNotIn("mrkdwn", bodies[0])
        self.assertEqual(bodies[1]["text"], "[Proj] to copy, the next message:")  # whose text it is, before it
        self.assertEqual(bodies[2], {"channel": DM, "text": "pa-phone --space x &lt;!channel&gt;", "mrkdwn": False})
        self.assertEqual(os.listdir(sl.path("outbox")), [])

    def test_v10_waits_for_a_dm(self):
        sl.say(SPACE, "early")
        self.lst.flush_outbox()
        self.assertEqual(self.api.bodies(), [])
        self.assertEqual(len(os.listdir(sl.path("outbox"))), 1)

    def test_h16_bad_files_and_the_cap(self):
        self.first()
        box = sl.path("outbox")
        os.makedirs(box, exist_ok=True)
        with open(os.path.join(box, "10-{}-0000aaaa.json".format(SPACE)), "w") as f:
            f.write("not json")
        os.symlink(os.path.join(TMP, "x"), os.path.join(box, "11-{}-0000bbbb.json".format(SPACE)))
        for k in range(40):
            sl.say(SPACE, "m{}".format(k))
        before = len(self.api.bodies())
        self.lst.flush_outbox()
        texts = [b["text"] for b in self.api.bodies()[before:]]
        self.assertEqual(texts[0], "[Proj] 12 older messages were dropped.")  # 42 files, 30 kept
        self.assertEqual(texts[1:], ["[Proj] m{}".format(k) for k in range(10, 40)])
        self.assertEqual(os.listdir(box), [])

    def test_v10_spacing_and_retry_after(self):
        self.first()
        self.api.replies = [{"ok": False, "error": "ratelimited", "retry_after": 7}]
        self.clock.slept.clear()
        sl.say(SPACE, "a")
        sl.say(SPACE, "b")
        self.lst.flush_outbox()
        self.assertIn(7, self.clock.slept)
        gaps = [s for s in self.clock.slept if s != 7]
        self.assertTrue(all(abs(g - sl.POST_GAP) < 0.01 or g <= sl.POST_GAP for g in gaps), gaps)
        self.assertEqual([b["text"] for b in self.api.bodies()[-2:]], ["[Proj] a", "[Proj] b"])

    def test_r4a_rotation_reminder(self):
        self.first()
        self.lst.tokens["rotated"] = "2026-09-01T00:00:00Z"
        self.lst.rotation()
        self.lst.rotation()  # once a day
        texts = [t for t in self.api.posts() if t.startswith("Tokens are")]
        self.assertEqual(len(texts), 1)
        self.assertRegex(texts[0], r"^Tokens are \d+ days old; rotate them \(README\) by 2026-11-30Z\.$")


# ---- one bad message, outbox entry or network error never stops the listener; Slack's redirects; pa-slack-say ---

class Robust(Live):
    def setUp(self):
        super().setUp()
        make_space()
        self.first()

    def log_lines(self, kind):
        try:
            with open(sl.path("listener.log")) as f:
                return [l for l in f if " {} ".format(kind) in l]
        except OSError:
            return []

    def test_outbox_entry_that_cannot_be_deleted(self):
        box = sl.path("outbox")
        os.makedirs(box, 0o700, exist_ok=True)
        os.mkdir(os.path.join(box, "1000-{}-aaaaaaaa.json".format(SPACE)))
        sl.say(SPACE, "hello after the bad entry")
        for _ in range(3):
            self.lst.flush_outbox()
        self.assertEqual(self.api.posts().count("[Proj] hello after the bad entry"), 1)
        self.assertEqual(len(self.log_lines("outbox-skipped")), 1)  # logged once, not on every pass

    def test_outbox_over_the_cap_with_an_undeletable_entry(self):
        box = sl.path("outbox")
        os.makedirs(box, 0o700, exist_ok=True)
        os.mkdir(os.path.join(box, "1-{}-00000000.json".format(SPACE)))
        for k in range(31):
            sl.say(SPACE, "m{}".format(k))
        self.lst.flush_outbox()
        self.lst.flush_outbox()
        posts = [t for t in self.api.posts() if t.startswith("[Proj] m")]
        self.assertEqual(posts, ["[Proj] m{}".format(k) for k in range(1, 31)])

    def test_one_bad_message_is_answered(self):
        with mock.patch.object(self.lst, "cmd_agents", mock.Mock(side_effect=RuntimeError("boom"))):
            before = len(self.api.posts())
            self.lst.work(self.envelope("agents"))
        got = self.api.posts()[before:]
        self.assertEqual(len(got), 1, got)
        self.assertIn("Not done: an error (RuntimeError)", got[0])
        self.assertNotIn("boom", got[0])
        with mock.patch.object(self.lst, "flush_outbox", mock.Mock(side_effect=OSError("x"))):
            self.lst.work(None)  # an outbox failure: logged, no reply, no raise
        self.assertEqual(len(self.api.posts()), before + 1)

    def test_alias_with_an_unreadable_config_is_answered(self):
        os.chmod(sl.path("config.json"), 0o644)
        got = self.send("alias pp Proj")
        self.assertEqual(len(got), 1, got)
        self.assertTrue(got[0].startswith("Not saved: "), got)

    def test_a_message_that_arrives_after_a_later_one_is_answered(self):
        self.send("Proj: b")
        later = self.lst.state["highWater"]
        env = self.envelope("Proj: a", ts="{:.6f}".format(later - 5))
        before = len(self.api.posts())
        self.lst.handle_envelope(env)
        got = self.api.posts()[before:]
        self.assertEqual(len(got), 1, got)
        self.assertIn("arrived after a later message", got[0])
        self.assertEqual(len(self.hc.sends()), 1)  # not relayed
        self.lst.handle_envelope(env)  # Slack's retry of it: dropped
        self.assertEqual(len(self.api.posts()), before + 1)
        self.assertEqual(self.lst.state["highWater"], later)

    def test_any_error_while_connecting_reconnects(self):
        import http.client
        for exc in (http.client.IncompleteRead(b"x"), http.client.BadStatusLine("x"), http.client.LineTooLong("header"),
                    RuntimeError("x"), struct.error("x"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "x")):
            with self.subTest(exc=type(exc).__name__):
                tries = []

                def connect(exc=exc):
                    tries.append(1)
                    if len(tries) == 1:
                        raise exc
                    raise sl.Fatal("invalid_auth")
                lst = self.listener()
                with mock.patch.object(sl.threading, "Thread", mock.MagicMock()):
                    self.assertRaises(sl.Fatal, lst.run_forever, connect)
                self.assertEqual(len(tries), 2)
        for exc in (http.client.IncompleteRead(b"x"), http.client.BadStatusLine("x"), RuntimeError("x")):
            with mock.patch.object(sl, "OPENER", lambda r, t, exc=exc: (_ for _ in ()).throw(exc)):
                self.assertEqual(sl.call_api("auth.test", BOT_TOKEN), {"ok": False, "error": "network"})

    def test_connect_ws_closes_the_tls_socket(self):
        raw, tls = mock.Mock(), mock.Mock()
        ctx = mock.Mock()
        ctx.wrap_socket.return_value = tls
        with mock.patch.object(sl.socket, "create_connection", lambda *a, **k: raw), \
                mock.patch.object(sl, "tls_context", lambda: ctx), \
                mock.patch.object(sl, "handshake", mock.Mock(side_effect=sl.WSError("refused"))):
            self.assertRaises(sl.WSError, sl.connect_ws, "wss://wss.example/link")
        tls.close.assert_called()
        ctx.wrap_socket.side_effect = OSError("tls")
        with mock.patch.object(sl.socket, "create_connection", lambda *a, **k: raw), \
                mock.patch.object(sl, "tls_context", lambda: ctx):
            self.assertRaises(OSError, sl.connect_ws, "wss://wss.example/link")
        raw.close.assert_called()

    def test_host_header_keeps_a_port(self):
        self.assertEqual(sl.host_header("wss://wss-primary.slack.com/link/?ticket=x"), "wss-primary.slack.com")
        self.assertEqual(sl.host_header("wss://wss.example:443/x"), "wss.example")
        self.assertEqual(sl.host_header("wss://wss.example:8443/x"), "wss.example:8443")

    def test_tokens_never_follow_a_redirect(self):
        for code in (301, 302, 303, 307, 308):
            with mock.patch.object(sl, "OPENER", lambda r, t, code=code: (code, {"Location": "http://elsewhere.example/x"},
                                                                          b'{"ok": true}')):
                self.assertEqual(sl.call_api("chat.postMessage", BOT_TOKEN, {}), {"ok": False, "error": "redirect"})
        import urllib.request
        opener = sl.https_opener()
        redirects = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
        self.assertTrue(redirects)
        req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=b"{}", method="POST",
                                     headers={"Authorization": "Bearer " + BOT_TOKEN})
        for h in redirects:
            self.assertIsNone(h.redirect_request(req, None, 302, "Found", {}, "http://elsewhere.example/x"))

    def test_say_long_multibyte_text(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}):
            self.assertEqual(sl.main_say(["--space", SPACE], io.BytesIO(("\u20ac" * 6000).encode("utf-8"))), 1)
        self.assertIn("longer than 3900 characters", err.getvalue())
        self.assertNotIn("UTF-8", err.getvalue())

    def test_say_only_for_the_callers_own_space(self):
        make_space(SPACE2, name="Other", terminal="t8")
        for env in ({"HC_TERMINAL_ID": "t8"}, {}):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("HC_TERMINAL_ID", None) if not env else None
                self.assertEqual(sl.main_say(["--space", SPACE], io.BytesIO(b"hi")), 1)
            self.assertIn("only the Project Agent of space", err.getvalue())
        self.assertFalse(os.path.isdir(sl.path("outbox")) and os.listdir(sl.path("outbox")))


# ---- V9: pa-push-main's slack caller (R17, R18; H15) -------------------------------------------------------------

LISTENER_ARGS = "/usr/bin/python3 {} run".format(os.path.join(TOOLS, "pa_slack_live.py"))
HERDR_TREE = [{"pid": 600, "comm": "herdr-core", "args": "herdr-core"}, {"pid": 1, "comm": "systemd", "args": "/sbin/init"}]


class PushCaller(Base):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(pa.ROOT, "slack-live"), mode=0o700, exist_ok=True)
        pa.write_json(os.path.join(pa.ROOT, "slack-live", "config.json"), dict(CONFIG))

    def tree(self, args=LISTENER_ARGS):
        return [{"pid": 700, "comm": "python3", "args": args}] + HERDR_TREE

    def refusal(self, env=None, tree=None, names=(), tty=False):
        with mock.patch.object(pa_push, "parent_env_names", lambda pid: list(names)), \
                mock.patch.object(pa_push.os, "isatty", lambda fd: tty):
            return pa_push.push_caller_refusal({"HC_TERMINAL_ID": "t5", "PATH": "/bin"} if env is None else env,
                                               self.tree() if tree is None else tree)

    def test_listener_parent_is_accepted(self):
        self.assertTrue(pa_push.slack_parent(self.tree()))
        self.assertIsNone(self.refusal())
        link = os.path.join(TMP, "bin", "pa-slack-live")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if not os.path.lexists(link):
            os.symlink(os.path.join(TOOLS, "pa_slack_live.py"), link)
        self.assertTrue(pa_push.slack_parent(self.tree("python3 {} run".format(link))))
        self.assertTrue(pa_push.slack_parent(self.tree("/usr/bin/python3.11 {} run".format(link))))

    def test_h15_only_the_exact_listener_argv(self):
        """Only <python> <the listener's file> run: any option, a script from stdin or other words run other code."""
        tool = os.path.join(TOOLS, "pa_slack_live.py")
        for args in ("python3 - {} run", "python3 -i {} run", "python3 -I {} run", "python3 -X importtime {} run",
                     "python3 -W error::x.Y {} run", "python3 -E {} run", "python3 -- {} run", "{} run",
                     "python3 {} run extra", "python3 {} run --x", "perl {} run", "python3 {}  status"):
            with self.subTest(args=args):
                self.assertFalse(pa_push.slack_parent(self.tree(args.format(tool))))

    def test_h15_python_variables_in_the_listener_environment(self):
        for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONINSPECT", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONWARNINGS",
                     "PYTHONEXECUTABLE", "PYTHONPLATLIBDIR", "PYTHONBREAKPOINT"):
            with self.subTest(name=name):
                self.assertIn(name, self.refusal(names=["PATH", name]) or "")
        self.assertIsNone(self.refusal(names=["PATH", "PYTHONUNBUFFERED", "PYTHONIOENCODING", "PYTHONDONTWRITEBYTECODE",
                                              "PYTHONUTF8"]))

    def test_h15_other_parents(self):
        fake = os.path.join(TMP, "pa_slack_live.py")
        open(fake, "w").close()
        for args in ("python3 {} run".format(fake), "python3 -c 'import x' {} run".format(os.path.join(TOOLS, "pa_slack_live.py")),
                     "python3 -m pa_slack_live run", "python3 -Ic x {} run".format(os.path.join(TOOLS, "pa_slack_live.py")),
                     "/usr/bin/python3 {} status".format(os.path.join(TOOLS, "pa_slack_live.py")),
                     "/usr/bin/python3 {}".format(os.path.join(TOOLS, "pa_slack_live.py")),
                     "python3 runtime/tools/pa_slack_live.py run", "bash -c pa-slack-live", "-zsh", ""):
            with self.subTest(args=args):
                self.assertFalse(pa_push.slack_parent(self.tree(args)))
                self.assertIn("belongs to the panel", self.refusal(tree=self.tree(args)) or "")  # strict C0, as before
                self.assertIn("not the panel", self.refusal(env={"PATH": "/bin"}, tree=self.tree(args)[:1] + HERDR_TREE[1:]) or "")
        self.assertIn("CLAUDECODE", self.refusal(names=["PATH", "CLAUDECODE"]))
        self.assertIn("CLAUDE_CODE_ENTRYPOINT", self.refusal(names=["CLAUDE_CODE_ENTRYPOINT"]))
        self.assertIn("CLAUDECODE", self.refusal(env={"CLAUDECODE": "1"}))
        self.assertIn("claude", self.refusal(tree=self.tree() [:1] + [{"pid": 5, "comm": "claude", "args": "claude"}] + HERDR_TREE))
        self.assertIn("stdin", self.refusal(tty=True))
        with mock.patch.object(pa_push, "parent_env_names", lambda pid: None):
            self.assertIn("could not be read", pa_push.push_caller_refusal({}, self.tree()))
        self.assertIn("ps failed", pa_push.push_caller_refusal({}, None))
        os.unlink(os.path.join(pa.ROOT, "slack-live", "config.json"))
        self.assertIn("not set up", self.refusal())

    def test_answered_by(self):
        self.assertEqual(pa_push.answerer(self.tree()), ["person, in Slack (herdr-me)", "slack"])
        self.assertEqual(pa_push.answerer(HERDR_TREE), ["person, in the panel", "panel"])
        card_ = {}
        with mock.patch.object(pa_push, "ANSWERER", ["person, in Slack (herdr-me)", "slack"]):
            pa_push.answered(card_, "Push", None)
        self.assertEqual(card_["answeredBy"], "person, in Slack (herdr-me)")

    def test_parent_env_names_reads_this_process(self):
        names = pa_push.parent_env_names(os.getpid())
        self.assertIsNotNone(names)
        self.assertIn("PATH", names)


# ---- the journal helper both answer paths use (R15) --------------------------------------------------------------

class JournalHelper(Base):
    def test_pa_decide_line_shape_unchanged(self):
        d = make_space(cards=[card()])
        args = mock.Mock(space=SPACE, card="d-1", withdraw=False, why=None, answer="Alpha", quote="the person said Alpha")
        with mock.patch.object(pa, "space_for_command", lambda s: (d, {})), contextlib.redirect_stdout(io.StringIO()):
            pa.cmd_decide(args)
        with open(os.path.join(d, "journal.jsonl")) as f:
            line = json.loads(f.read().splitlines()[-1])
        self.assertEqual(sorted(line), ["at", "by", "decision", "task", "trigger", "why"])
        self.assertEqual((line["by"], line["trigger"], line["why"]), ("orchestrator", "conversation", "answered Alpha: the person said Alpha"))


class Docs(unittest.TestCase):
    def test_readme_says_a_lost_listener_terminal_is_not_resumed(self):
        with open(os.path.join(REPO, "README.md"), encoding="utf-8") as f:
            section = f.read().split("## Slack, live")[1].split("\n## ")[0]
        self.assertIn("not resumed in place", section)
        self.assertIn("pa-slack-live start", section)


if __name__ == "__main__":
    unittest.main()

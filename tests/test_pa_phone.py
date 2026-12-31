"""pa-phone, the person's line-by-line screen over SSH (runtime/tools/pa_phone.py), its caller check (the
"phone" mode of pa_push.caller_refusal, and pa-push-main's parent rule), the panel's card write in Python
(pa.answer_card, pa.decide_rule) and pa-slack-watch.

Run: python3 -m unittest -v tests/test_pa_phone.py
Temp homes only (HERDR_PA_HOME, CLAUDE_CONFIG_DIR, HERDR_APP_HOME); hc and pa-push-main are never run: their calls
are replaced by recorders. One real process: pa_phone.py with a pipe for stdin, which must refuse (exit 3).
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import pty
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TOOLS = os.path.join(REPO, "runtime", "tools")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="t216-phone-"))
sys.path.insert(0, HERE)
import agent_env  # noqa: E402
import card_find  # noqa: E402

_HOMES = {"HERDR_PA_HOME": os.path.join(TMP, "pa"), "CLAUDE_CONFIG_DIR": os.path.join(TMP, "claude"),
          "HERDR_APP_HOME": os.path.join(TMP, "app")}
_saved_env = {k: os.environ.get(k) for k in _HOMES}
_saved_mods = {k: sys.modules.get(k) for k in ("pa", "pa_hooks", "pa_push", "pa_phone")}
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
try:
    pa_phone = _load("pa_phone")
except FileNotFoundError:  # before the tool exists (the failing-tests commit)
    pa_phone = None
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

SPACE = "sp1aaaaaaaaaaaa"
PHONE_ENV = {"HOME": os.path.join(TMP, "home"), "PATH": "/usr/bin:/bin",
             "SSH_CONNECTION": "192.0.2.7 50000 10.0.0.9 22", "SSH_TTY": "/dev/pts/3"}
LOGIN_TREE = [{"pid": 300, "comm": "-zsh", "args": "-zsh"}, {"pid": 299, "comm": "sshd", "args": "sshd: person@pts/3"},
              {"pid": 200, "comm": "sshd", "args": "sshd: person [priv]"}, {"pid": 1, "comm": "systemd", "args": "/sbin/init"}]
PHONE_PARENT = {"pid": 400, "comm": "python3", "args": "python3 /home/person/.local/bin/pa-phone --space s"}
PANEL_TREE = [{"pid": 50, "comm": "/bin/zsh", "args": "zsh"},
              {"pid": 40, "comm": "/Applications/Herdr.app/Contents/MacOS/herdr-core", "args": "herdr-core"},
              {"pid": 1, "comm": "/sbin/launchd", "args": "/sbin/launchd"}]
OK_TTY = lambda: None  # noqa: E731
NOT_LOCAL = lambda address: False  # noqa: E731


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def phone(env=None, tree=None, tty=OK_TTY, is_local=NOT_LOCAL):
    return pa_push.caller_refusal(PHONE_ENV if env is None else env, LOGIN_TREE if tree is None else tree,
                                  mode="phone", tty=tty, is_local=is_local)


def need_tool(test):
    return unittest.skipIf(pa_phone is None, "pa_phone.py is not there yet")(test)


class Fake:
    """A scripted terminal: lines to read, every line written kept; size as given."""

    def __init__(self, lines, size=(40, 12)):
        self.inp = io.StringIO("".join(l + "\n" for l in lines))
        self.out = io.StringIO()
        self.wh = size

    def term(self):
        return pa_phone.Term(self.inp, self.out, lambda: self.wh)

    def lines(self):
        return self.out.getvalue().replace("> ", "\n").split("\n")


# ---- fixture spaces --------------------------------------------------------------------------------------------

def space_dir(space=SPACE):
    return os.path.join(pa.ROOT, "spaces", space)


def make_space(space=SPACE, name="Proj", terminal="t9", session="session-abcdefgh", cards=(),
               rules=None, ledger=None, registry=True):
    d = space_dir(space)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(os.path.join(d, "decisions"))
    pa.write_json(os.path.join(d, "agent.json"), {"space": space, "name": name, "project": os.path.join(TMP, "proj"),
                                                  "profile": "personal", "terminal": terminal, "sessionId": session})
    for c in cards:
        pa.write_json(os.path.join(d, "decisions", c["id"] + ".json"), c)
    pa.write_json(os.path.join(d, "rules.json"), rules or {"version": 1, "rules": []})
    pa.write_json(os.path.join(d, "ledger.json"), ledger or {"version": 1, "tasks": []})
    if registry:
        reg = pa.read_json_safe(os.path.join(pa.ROOT, "registry.json")) or {"version": 1, "agents": []}
        reg["agents"] = [a for a in reg["agents"] if a.get("space") != space] + [
            {"space": space, "name": name, "project": "p", "profile": "personal", "terminal": terminal}]
        pa.write_json(os.path.join(pa.ROOT, "registry.json"), reg)
    return d


def reset_registry():
    pa.write_json(os.path.join(pa.ROOT, "registry.json"), {"version": 1, "agents": []})


def card(cid="d-1", **kw):
    c = {"id": cid, "status": "open", "task": "t-1", "created": "2026-12-17T10:00:00Z", "question": "Which one?",
         "options": [{"label": "Alpha", "detail": "a"}, {"label": "Beta", "detail": "b"}]}
    c.update(kw)
    return c


def text_of(cid, directory=None):
    with open(os.path.join(directory or space_dir(), "decisions", cid + ".json")) as f:
        return f.read()


# ---- V1: the gate (R1, R1a; H15..H21, H23) ---------------------------------------------------------------------

class Gate(unittest.TestCase):
    def test_person_login_passes(self):
        self.assertIsNone(phone())

    def test_h15_agent_variables_and_ancestors(self):
        for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX", "CODEX_HOME_SESSION", "CODEX_X", "CLAUDE_CODE_SSE_PORT"):
            self.assertIn(k, phone(dict(PHONE_ENV, **{k: "1"})) or "")
        for a in ({"pid": 7, "comm": "claude", "args": "claude"}, {"pid": 7, "comm": "codex", "args": "codex"},
                  {"pid": 7, "comm": "node", "args": "node /x/claude-code/cli.js"}):
            self.assertIn("ancestor", phone(tree=[a] + LOGIN_TREE) or "")

    def test_h16_no_tty(self):
        self.assertEqual(phone(tty=lambda: "not a terminal"), "not a terminal")
        r, w = os.pipe()
        try:
            self.assertIn("terminal", pa_push.tty_refusal((r, w, 2)) or "")
            self.assertIn("terminal", pa_push.tty_refusal((r,)) or "")
        finally:
            os.close(r)
            os.close(w)

    def test_h17_fake_tty_keeps_the_agent(self):
        tree = [{"pid": 8, "comm": "script", "args": "script -q /dev/null pa-phone"},
                {"pid": 7, "comm": "/usr/local/bin/claude", "args": "claude"}] + LOGIN_TREE
        self.assertIn("claude", phone(tree=tree) or "")

    def test_h18_env_tricks(self):
        self.assertIn("SSH_CONNECTION", phone(env={"HOME": "/h"}) or "")  # env -i
        no_sshd = [{"pid": 300, "comm": "-zsh", "args": "-zsh"}, {"pid": 1, "comm": "launchd", "args": "launchd"}]
        self.assertIn("no sshd", phone(tree=no_sshd) or "")  # SSH_CONNECTION set by hand
        herdr = [{"pid": 300, "comm": "zsh", "args": "zsh"}, {"pid": 40, "comm": "herdr-core", "args": "herdr-core"}] + LOGIN_TREE
        self.assertIn("herdr-core", phone(tree=herdr) or "")  # HC_TERMINAL_ID unset inside a Herdr terminal
        self.assertIn("orphaned", phone(tree=[{"pid": 1, "comm": "systemd", "args": "/sbin/init"}]) or "")
        self.assertIn("ps failed", pa_push.caller_refusal(PHONE_ENV, None, mode="phone", tty=OK_TTY, is_local=NOT_LOCAL))

    def test_h19_herdr_routes(self):
        self.assertIn("HC_TERMINAL_ID", phone(dict(PHONE_ENV, HC_TERMINAL_ID="t3")) or "")
        for name in ("herdr", "herdr-core", "/Applications/Herdr.app/Contents/MacOS/Herdr"):
            self.assertIn("Herdr terminal", phone(tree=[{"pid": 9, "comm": name, "args": name}] + LOGIN_TREE) or "")

    def test_h21_own_machine(self):
        for addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "0.0.0.0", "not-an-address", ""):
            self.assertTrue(pa_push.local_address(addr), addr)
        self.assertFalse(pa_push.local_address("192.0.2.7"))  # a documentation address is never this machine's
        for addr in ("127.0.0.1", "::1"):
            env = dict(PHONE_ENV, SSH_CONNECTION="{} 5 {} 22".format(addr, addr))
            self.assertIn("this machine", pa_push.caller_refusal(env, LOGIN_TREE, mode="phone", tty=OK_TTY) or "")
        self.assertIn("this machine", phone(is_local=lambda a: a == "192.0.2.7") or "")
        self.assertIsNone(pa_push.caller_refusal(PHONE_ENV, LOGIN_TREE, mode="phone", tty=OK_TTY))

    def test_h23_push_main_parent_rule(self):
        for parent in ("python3 /home/p/.local/bin/pa-phone", "/usr/bin/python3.12 -I /x/tools/pa_phone.py --space s",
                       "/x/pa-phone", "Python /x/pa_phone.py"):
            self.assertTrue(pa_push.phone_parent([{"pid": 4, "comm": "python3", "args": parent}]), parent)
        for parent in ("-zsh", "bash -c pa-phone", "python3 -c 'import x' pa_phone.py", "python3 -m pa_phone",
                       "python3 /x/not-pa-phone", "sh /x/pa-phone-wrapper", ""):
            self.assertFalse(pa_push.phone_parent([{"pid": 4, "comm": "x", "args": parent}]), parent)
        self.assertFalse(pa_push.phone_parent([]))
        # Any other parent from an SSH login: strict C0, as before.
        self.assertIn("not the panel", pa_push.push_caller_refusal(PHONE_ENV, LOGIN_TREE) or "")
        self.assertIsNone(pa_push.push_caller_refusal({"PATH": "/bin"}, PANEL_TREE))
        # pa-phone's child: the phone mode (its stdin the terminal); in this test stdin's terminal is not checked.
        with mock.patch.object(pa_push, "tty_refusal", lambda fds=(0, 1, 2): None), \
                mock.patch.object(pa_push, "local_address", NOT_LOCAL):
            self.assertIsNone(pa_push.push_caller_refusal(PHONE_ENV, [PHONE_PARENT] + LOGIN_TREE))
            self.assertIn("CLAUDECODE", pa_push.push_caller_refusal(dict(PHONE_ENV, CLAUDECODE="1"), [PHONE_PARENT] + LOGIN_TREE))
            self.assertIn("HC_TERMINAL_ID", pa_push.push_caller_refusal(dict(PHONE_ENV, HC_TERMINAL_ID="t1"),
                                                                       [PHONE_PARENT] + LOGIN_TREE) or "")
        seen = []
        with mock.patch.object(pa_push, "tty_refusal", lambda fds=(0, 1, 2): seen.append(fds) or "no tty"):
            self.assertEqual(pa_push.push_caller_refusal(PHONE_ENV, [PHONE_PARENT] + LOGIN_TREE), "no tty")
        self.assertEqual(seen, [(0,)])

    def test_v13_strict_and_loose_unchanged(self):
        self.assertIsNone(pa_push.caller_refusal({"PATH": "/bin"}, PANEL_TREE))
        self.assertIn("not the panel", pa_push.caller_refusal(PHONE_ENV, LOGIN_TREE) or "")
        self.assertIsNone(pa_push.caller_refusal(PHONE_ENV, LOGIN_TREE, strict=False))
        self.assertIn("orphaned", pa_push.caller_refusal(PHONE_ENV, [{"pid": 1, "comm": "launchd"}], strict=False))

    @need_tool
    def test_v1_real_process_pipe_exits_3(self):
        env = agent_env.without_agent(dict(os.environ, **_HOMES))
        env.pop("HC_TERMINAL_ID", None)
        before = sorted(os.listdir(pa.ROOT)) if os.path.isdir(pa.ROOT) else []
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "pa_phone.py")], input="1\n3\n1\ny\n",
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("pa-phone: ", r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(sorted(os.listdir(pa.ROOT)) if os.path.isdir(pa.ROOT) else [], before)


# ---- V2, V3: input and confirms (R1b, R9a; H5, H6, H22) ------------------------------------------------------------

@need_tool
class Input(unittest.TestCase):
    def test_h5_parse_choice(self):
        table = {"1": 1, "01": 1, " 2 ": 2, "2.": 2, "3": 3, "q": "q", "Q": "q", " Q.": "q", "B": "b", "H": "h", "R": "r",
                 "": "", "  ": ""}
        for text, want in table.items():
            self.assertEqual(pa_phone.parse_choice(text, 3), want, repr(text))
        for text in ("0", "-1", "４", "２", "1e3", "1 2", "4", "99999999999", "quit", "back", "\x1b[A", "x" * 10000,
                     "9" * 10000, "1..", "y", "\t"):
            self.assertIsNone(pa_phone.parse_choice(text, 3), repr(text[:20]))

    def test_h6_yes(self):
        for text in ("y", "Y", "yes", "Yes", "YES", " yes ", "Yes."):
            self.assertTrue(pa_phone.is_yes(text), text)
        for text in ("ye", "yess", "yes please", "n", "No", "", "y y", "yes.."):
            self.assertFalse(pa_phone.is_yes(text), text)

    def test_h5_choose_reprints_and_never_acts_on_junk(self):
        f = Fake(["", "0", "\x1b[A", "quit", "x" * 10000, "2"])
        self.assertEqual(pa_phone.choose(f.term(), ["Pick one"], ["a", "b"]), 1)
        self.assertGreaterEqual(f.out.getvalue().count("Pick one"), 6)
        self.assertIn("Type a number from the list", f.out.getvalue())
        with self.assertRaises(pa_phone.Home):
            pa_phone.choose(Fake(["h"]).term(), ["x"], ["a"])
        with self.assertRaises(pa_phone.Quit):
            pa_phone.choose(Fake([" Q. "]).term(), ["x"], ["a"])
        with self.assertRaises(EOFError):
            pa_phone.choose(Fake([]).term(), ["x"], ["a"])
        self.assertEqual(pa_phone.choose(Fake(["B"]).term(), ["x"], ["a"]), "b")

    def test_confirm(self):
        self.assertTrue(pa_phone.confirm(Fake(["Yes."]).term(), "send?"))
        self.assertFalse(pa_phone.confirm(Fake(["yes please"]).term(), "send?"))
        self.assertFalse(pa_phone.confirm(Fake([]).term(), "send?"))  # EOF

    def test_v2_code_on_a_real_pty(self):
        master, slave = os.openpty()
        inp = os.fdopen(slave, "r")
        try:
            def term():
                return pa_phone.Term(inp, io.StringIO(), lambda: (40, 12))

            def code(value, then):
                def randbelow(n):
                    self.assertEqual(n, 10000)
                    os.write(master, then.encode())
                    return value
                return mock.patch.object(pa_phone.secrets, "randbelow", randbelow)

            os.write(master, b"4321\n")  # typed ahead, before the code is shown: dropped
            time.sleep(0.1)
            with code(4321, "0000\n"):
                self.assertFalse(pa_phone.code_confirm(term(), "Answer"))
            with code(4321, "  4321  \n"):
                self.assertTrue(pa_phone.code_confirm(term(), "Answer"))
            with code(7, "0007\n"):
                self.assertTrue(pa_phone.code_confirm(term(), "Answer"))
            with code(1111, "4321\n"):  # the previous screen's code
                self.assertFalse(pa_phone.code_confirm(term(), "Answer"))
            with code(1111, "111\n"):
                self.assertFalse(pa_phone.code_confirm(term(), "Answer"))
        finally:
            inp.close()
            os.close(master)

    def test_h22_lines_after_the_one_read_are_dropped_by_the_flush(self):
        master, slave = os.openpty()
        inp = os.fdopen(slave, "r")
        try:
            t = pa_phone.Term(inp, io.StringIO(), lambda: (40, 12))
            os.write(master, b"3\nmy words typed ahead\n")  # two lines at once, as a link's command sends them
            time.sleep(0.1)
            self.assertEqual(t.read(), "3")
            t.flush_input()
            os.write(master, b"next\n")
            time.sleep(0.1)
            self.assertEqual(t.read(), "next")
        finally:
            inp.close()
            os.close(master)

    def test_main_eof_and_ctrl_c(self):
        reset_registry()
        with mock.patch.object(pa_phone, "gate", lambda env=None: None), \
                mock.patch.object(sys, "stdin", io.StringIO("")), mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(pa_phone.main([]), 0)

        class Interrupt(io.StringIO):
            def readline(self, *a):
                raise KeyboardInterrupt

        with mock.patch.object(pa_phone, "gate", lambda env=None: None), \
                mock.patch.object(sys, "stdin", Interrupt()), mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(pa_phone.main([]), 130)


# ---- V4, V5: width, paging, clean (R9, R11; H12, H14, H7) ---------------------------------------------------------

HOSTILE = ["plain words " * 30, "\x1b[31mred\x1b[0m and OSC 52 \x1b]52;c;aGVsbG8=\x07 title \x1b]0;x\x07",
           "over\rwrite\x08\x08 back", "x" * 10000, "漢字かな交じり文" * 20, "emoji 😀👍🏽👨‍👩‍👧 " * 10,
           "bidi \u202eevil\u202c \u2066x\u2069", "C1 \x9b31m \x85", "tab\there", "ＦＵＬＬ ｗｉｄｔｈ" * 10]


@need_tool
class Screen(unittest.TestCase):
    def test_v4_every_line_fits(self):
        for w in (20, 40, 45, 50, 80):
            for h in (6, 12):
                f = Fake(["", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "b"] + [""] * 400, (w, h))
                pa_phone.choose(f.term(), HOSTILE, ["option " + s[:300] for s in HOSTILE])
                for line in f.out.getvalue().split("\n"):
                    line = line[2:] if line.startswith("> ") else line
                    self.assertLessEqual(pa_phone.display_width(line), w, (w, h, line[:40]))
                for page in pa_phone.pages(HOSTILE, ["item"] * 30, w, h):
                    self.assertLessEqual(len(page), h - 2, (w, h))
                    self.assertLessEqual(sum(1 for l in page if re.match(r"^\d+\. ", l)), 9)

    def test_h14_size(self):
        self.assertEqual(pa_phone.Term(io.StringIO(), io.StringIO(), lambda: (0, 0)).size(), (40, 12))
        self.assertEqual(pa_phone.Term(io.StringIO(), io.StringIO(), lambda: (5, 2)).size(), (20, 6))
        self.assertEqual(pa_phone.Term(io.StringIO(), io.StringIO(), lambda: (900, 900)).size(), (200, 100))
        now = [(80, 24)]
        f = Fake(["b", "b"])
        t = pa_phone.Term(f.inp, f.out, lambda: now[0])
        pa_phone.choose(t, ["a " * 30], [])
        first = f.out.getvalue()
        now[0] = (20, 6)  # resized between screens
        pa_phone.choose(t, ["a " * 30], [])
        second = f.out.getvalue()[len(first):]
        self.assertTrue(any(len(l) > 20 for l in first.split("\n")))
        self.assertFalse(any(len(l) > 20 for l in second.split("\n") if not l.startswith("> ")))

    def test_v5_clean(self):
        for s in HOSTILE:
            out = pa_phone.clean(s)
            for bad in ("\x1b", "\x07", "\x9b", "\x85", "\u202e", "\u2066", "\r", "\x08", "\t"):
                self.assertNotIn(bad, out)
        self.assertEqual(pa_phone.clean("a\tb\nc\x1bd"), "a    b\nc?d")
        for s in ("\x1b[201~", "\x9b", "\x07", "\x00", "\r", "\x7f", "\u202e", "\t", "x" * 2001):
            self.assertIsNotNone(pa_phone.typed_refusal("hi " + s), repr(s))
        for s in ('"', "'", "`", "$(rm -rf ~)", "; | & > <", "\\", "--force", "-x", "--if idle", "/clear", "!ls", "#x",
                  "x" * 1997):
            self.assertIsNone(pa_phone.typed_refusal(s), s)


# ---- V7, V8: messages, routing, notices (R4, R6, R8; H7, H11) -------------------------------------------------------

class Recorder:
    def __init__(self, status="idle", send_ok=True):
        self.calls, self.status, self.send_ok = [], status, send_ok

    def __call__(self, argv, timeout=30):
        self.calls.append(argv)
        if argv[0] == "get":
            return 0, json.dumps({"state": "live", "labels": {"herdr.pa": SPACE}, "status": {"state": self.status}}), ""
        if argv[0] == "send":
            return (0, "sent", "") if self.send_ok else (1, "", "hc: the program is blocked")
        if argv[0] == "read":
            return 0, json.dumps({"text": "screen \x1b[2J text"}), ""
        return 1, "", "unexpected"

    def sends(self):
        return [c for c in self.calls if c[0] == "send"]


def live_heartbeat(directory, terminal="t9"):
    with open(os.path.join(directory, "heartbeat"), "w") as f:
        f.write("{} {}\n".format(int(time.time()), terminal))


@need_tool
class Flows(unittest.TestCase):
    def setUp(self):
        reset_registry()

    def app(self, lines, rec):
        f = Fake(lines, (60, 40))
        patches = [mock.patch.object(pa_phone, "call_hc", rec)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return pa_phone.App(f.term()), f

    def row(self):
        return next(r for r in pa_phone.agents() if r["space"] == SPACE)

    def test_h7_message_verbatim_after_dashdash(self):
        d = make_space()
        live_heartbeat(d)
        for text in ('say "hi" \'x\' `y` $(rm -rf ~) ; | & > < \\', "--force", "-x", "--if idle", "/clear", "!ls", "#x"):
            rec = Recorder()
            app, f = self.app([text, "yes"], rec)
            app.message_screen(self.row())
            self.assertEqual(rec.sends(), [["send", "t9", "--", text]])
            self.assertEqual("Warning" in f.out.getvalue(), text[0] in "/!#", text)
        for text in ("", "   ", "a\x1b[201~b", "a\x07", "x" * 2001):
            rec = Recorder()
            app, f = self.app([text, "yes"], rec)
            app.message_screen(self.row())
            self.assertEqual(rec.sends(), [], repr(text[:10]))
        rec = Recorder()
        app, f = self.app(["hello", "ye"], rec)
        app.message_screen(self.row())
        self.assertEqual(rec.sends(), [])

    def test_stopped_agent_gets_nothing(self):
        make_space()  # no heartbeat: stopped
        rec = Recorder()
        app, f = self.app(["hello", "yes"], rec)
        row = self.row()
        self.assertEqual(row["status"], "stopped")
        app.message_screen(row)
        self.assertEqual(rec.sends(), [])
        self.assertIn("Not sent", f.out.getvalue())

    def test_v6_v8_plain_card_answer_and_notice(self):
        d = make_space(cards=[card()])
        live_heartbeat(d)
        rec = Recorder()
        app, f = self.app(["2", "y"], rec)
        row = self.row()
        app.card_screen(row, row["cards"][0])
        c = json.loads(text_of("d-1"))
        self.assertEqual((c["status"], c["answer"], c["note"], c["answeredBy"]), ("answered", "Beta", None, pa.PHONE_BY))
        self.assertNotIn("other", c)
        self.assertEqual(rec.sends(), [["send", "t9", "--", "card {} answered: Beta".format(card_find.label(d, "d-1"))]])

    def test_v6_other_answer(self):
        d = make_space(cards=[card()])
        live_heartbeat(d)
        rec = Recorder()
        app, f = self.app(["3", "keep  both,\tplease", "3", "  keep both   please ", "y"], rec)
        row = self.row()
        app.card_screen(row, row["cards"][0])  # the tab is refused
        self.assertEqual(json.loads(text_of("d-1"))["status"], "open")
        app.card_screen(row, row["cards"][0])
        c = json.loads(text_of("d-1"))
        self.assertEqual((c["answer"], c["other"], c["note"]), ("Other", True, "keep both   please"))
        self.assertEqual(rec.sends(), [["send", "t9", "--", 'card {} answered Other, in the person\'s own words: "keep both   please"'.format(card_find.label(d, "d-1"))]])

    def test_v7_decisive_cards_need_the_code(self):
        for kind in ({"worktree": "/x/wt"}, {"kind": "worktrees"}, {"kind": "leftovers"}):
            d = make_space(cards=[card(**kind)])
            live_heartbeat(d)
            rec = Recorder()
            app, f = self.app(["1", "y"], rec)
            row = self.row()
            app.card_screen(row, row["cards"][0])
            self.assertEqual(json.loads(text_of("d-1"))["status"], "open", kind)
            app, f = self.app(["1", "4242"], rec)
            with mock.patch.object(pa_phone.secrets, "randbelow", lambda n: 4242):
                app.card_screen(row, row["cards"][0])
            self.assertEqual(json.loads(text_of("d-1"))["answer"], "Alpha", kind)

    def test_v7_worktree_remove_accepts_the_answer(self):
        cid = "d-wt-batch-1"
        d = make_space(cards=[card(cid, kind="worktrees", items=[{"task": "t-1"}],
                                   options=[{"label": "Remove all", "scope": "all"}, {"label": "Keep", "scope": "keep"}])])
        saved = pa.answer_card(d, cid, "Remove all", None, text_of(cid))
        self.assertEqual(saved["answeredBy"], pa.PHONE_BY)
        path, got = pa_hooks.answered_batch(d, cid)
        self.assertEqual(got["answer"], "Remove all")

    def test_v7_push_cards_run_pa_push_main(self):
        for c in (card("d-p", kind="push", push={"commit": "abc"}),
                  card("d-q", kind="queue", queue={"push": {}}, options=[{"label": "Merge 2", "count": 2}, {"label": "Not now", "count": 0}])):
            d = make_space(cards=[c])
            live_heartbeat(d)
            calls = []

            def tool(argv, timeout, calls=calls, c=c):
                calls.append(argv)
                if argv[0] == "check":
                    return 0, {"ok": True, "done": False, "seen": "S1", "caller": {"ok": True}, "facts": {"commit": "abc"}}, ""
                return 0, {"ok": True, "done": True, "answer": argv[3], "result": {"state": "pushed"}, "message": c["id"] + ": pushed 1 commit"}, ""

            rec = Recorder()
            app, f = self.app(["1", "1234"], rec)
            with mock.patch.object(pa_phone, "push_tool", tool), \
                    mock.patch.object(pa_phone.secrets, "randbelow", lambda n: 1234), \
                    mock.patch.object(pa_phone.pa, "answer_card", lambda *a: self.fail("answer_card on a push card")):
                row = self.row()
                app.card_screen(row, row["cards"][0])
            label = "Push" if c["kind"] == "push" else "Merge 2"
            self.assertEqual(calls, [["check", c["id"], "--space", SPACE, "--json"],
                                     ["run", c["id"], "--answer", label, "--space", SPACE, "--seen", "S1", "--json"]])
            self.assertEqual(len(rec.sends()), 1)
            self.assertEqual(json.loads(text_of(c["id"]))["status"], "open")  # pa-phone never writes a push card

    def test_v7_push_needs_a_passed_check_and_the_code(self):
        d = make_space(cards=[card("d-p", kind="push", push={})])
        live_heartbeat(d)
        calls = []
        tool = lambda argv, timeout: calls.append(argv) or (1, {"ok": False, "refusal": {"check": "C5", "message": "moved"}}, "")  # noqa: E731
        app, f = self.app(["1", "1234"], Recorder())
        with mock.patch.object(pa_phone, "push_tool", tool), mock.patch.object(pa_phone.secrets, "randbelow", lambda n: 1234):
            row = self.row()
            app.card_screen(row, row["cards"][0])
        self.assertEqual([c[0] for c in calls], ["check"])
        self.assertIn("Push is not possible now: moved", f.out.getvalue())
        ok = lambda argv, timeout: calls.append(argv) or (0, {"ok": True, "seen": "S", "caller": {"ok": True}}, "")  # noqa: E731
        calls.clear()
        app, f = self.app(["1", "9999"], Recorder())
        with mock.patch.object(pa_phone, "push_tool", ok), mock.patch.object(pa_phone.secrets, "randbelow", lambda n: 1234):
            app.card_screen(row, row["cards"][0])
        self.assertEqual([c[0] for c in calls], ["check"])

    def test_v8_push_notices(self):
        c = card("d-p", kind="push", push={})
        n = pa_phone.push_notice
        self.assertEqual(n("d-p", c, "Push", None, 0, {"ok": True, "done": True, "answer": "Push", "result": {}, "message": "d-p: pushed"}, ""),
                         ("card d-p answered Push; result: pushed", False))
        self.assertEqual(n("d-p", c, "Not now", None, 0, {"ok": True, "answer": "Not now", "result": None}, ""),
                         ("card d-p answered Not now", False))
        self.assertEqual(n("d-p", c, "Other", "my  words", 0, {"ok": True, "answer": "Other", "result": None}, ""),
                         ('card d-p answered Other (nothing was pushed), in the person\'s own words: "my  words"', False))
        self.assertEqual(n("d-p", c, "Push", None, 1, {"ok": False, "refusal": {"message": "moved"}}, ""),
                         ("card d-p answered Push; refused: moved (the card stays open)", False))
        self.assertTrue(n("d-p", c, "Push", None, 0, {"ok": True}, "")[1])
        self.assertTrue(n("d-p", c, "Push", None, None, None, "crash")[1])
        self.assertEqual(n("d-p", c, "Not now", None, 0, {"ok": True, "done": True, "answer": "Push", "result": {}, "message": "d-p: pushed"}, ""),
                         ("card d-p was already answered Push; pushed", False))
        self.assertEqual(pa.panel_notice("c1", {"answer": "Other", "other": True, "note": "x" * 500}),
                         'card c1 answered Other, in the person\'s own words: "' + "x" * 399 + '… (the rest is on the card)"')

    def test_notice_not_delivered_is_said(self):
        d = make_space(cards=[card()])
        live_heartbeat(d)
        rec = Recorder(send_ok=False)
        app, f = self.app(["1", "y"], rec)
        row = self.row()
        app.card_screen(row, row["cards"][0])
        self.assertIn("it reads the card on its next pass", " ".join(f.out.getvalue().split()))

    # ---- a question about the card (V4: H8-H10) ----
    ASK = "Ask a question about this card (it stays open)"

    def asked(self, cards, lines, rec=None, live=True, tool=None):
        d = make_space(cards=cards)
        if live:
            live_heartbeat(d)
        rec = rec or Recorder()
        app, f = self.app(lines, rec)
        calls = []
        tool = tool or (lambda argv, timeout: calls.append(argv) or (0, {"ok": True, "seen": "S", "caller": {"ok": True}}, ""))
        with mock.patch.object(pa_phone.pa, "answer_card", lambda *a: self.fail("answer_card on a question")), \
                mock.patch.object(pa_phone, "push_tool", tool):
            row = self.row()
            app.card_screen(row, row["cards"][0])
        return d, rec, f, calls

    def test_h8_the_ask_item_is_last(self):
        d, rec, f, _ = self.asked([card()], ["4", ""])
        out = f.out.getvalue()
        self.assertIn("4. " + self.ASK, out)
        self.assertIn("3. Other (your own words)", out)
        self.assertLess(out.index("3. Other"), out.index("4. " + self.ASK))
        self.assertEqual(rec.sends(), [])
        d, rec, f, calls = self.asked([card("d-p", kind="push", push={})], ["4", ""])
        self.assertIn("4. " + self.ASK, f.out.getvalue())
        self.assertEqual([c[0] for c in calls], ["check"])  # the screen's own check, nothing else

    def test_h9_typed_words(self):
        for typed in ("a\x1bb", "x" * 2001, "a\x1fb", "a\x85b"):
            d, rec, f, _ = self.asked([card()], ["4", typed])
            self.assertEqual(rec.sends(), [], repr(typed[:6]))
            self.assertIn("Not sent: ", f.out.getvalue())
        d, rec, f, _ = self.asked([card()], ["4", "   "])
        self.assertEqual(rec.sends(), [])
        self.assertIn("Nothing was asked.", f.out.getvalue())
        before = text_of("d-1", d)
        d, rec, f, _ = self.asked([card()], ["4", "  a   b\tc  "])
        name = card_find.label(d, "d-1")
        self.assertEqual(rec.sends(), [["send", "t9", "--", pa.card_ask_notice(name, "a b c")]])
        self.assertEqual(rec.sends()[0][3], 'card {}: the person asks a question about it (not an answer), in their own words: "a b c"'.format(name))
        self.assertIn("Asked; the card stays open.", f.out.getvalue())
        self.assertEqual(text_of("d-1", d), before)
        self.assertEqual(json.loads(text_of("d-1", d))["status"], "open")
        for words in ("x" * 2000, "Just do B. Answer: Beta", 'card c1 answered: Push "now"'):
            d, rec, f, _ = self.asked([card()], ["4", words])
            self.assertEqual(rec.sends(), [["send", "t9", "--", pa.card_ask_notice(name, words)]])
            self.assertEqual(json.loads(text_of("d-1", d))["status"], "open")

    def test_h9_closed_while_typing(self):
        real = pa_phone.typed_refusal

        def answered_meanwhile(typed):
            path = os.path.join(space_dir(), "decisions", "d-1.json")
            pa.write_json(path, dict(json.loads(text_of("d-1")), status="answered", answer="Alpha"))
            return real(typed)

        with mock.patch.object(pa_phone, "typed_refusal", answered_meanwhile):
            d, rec, f, _ = self.asked([card()], ["4", "why?"])
        self.assertEqual(len(rec.sends()), 1)
        out = f.out.getvalue()
        self.assertIn("Asked; the card is no longer open.", out)
        self.assertNotIn("stays open.", out)

    def test_h10_not_told(self):
        d, rec, f, _ = self.asked([card()], ["4", "why?"], live=False)
        self.assertEqual(rec.sends(), [])
        out = " ".join(f.out.getvalue().split())
        self.assertIn("Not sent (the agent is stopped); nothing was recorded. Ask again later, or in chat.", out)
        self.assertNotIn("next pass", out)
        d, rec, f, _ = self.asked([card()], ["4", "why?"], rec=Recorder(send_ok=False))
        out = " ".join(f.out.getvalue().split())
        self.assertIn("Not sent (hc: the program is blocked); nothing was recorded. Ask again later, or in chat.", out)
        self.assertEqual(json.loads(text_of("d-1", d))["status"], "open")
        d, rec, f, calls = self.asked([card("d-p", kind="push", push={})], ["4", "what does it push?"])
        self.assertEqual([c[0] for c in calls], ["check"])  # no pa-push-main run
        self.assertEqual(rec.sends(), [["send", "t9", "--", pa.card_ask_notice(card_find.label(d, "d-p"), "what does it push?")]])
        self.assertEqual(json.loads(text_of("d-p", d))["status"], "open")

    def test_v7_argv_matches_the_panel(self):
        with open(os.path.join(REPO, "mods", "project-agent", "push.js")) as fh:
            js = fh.read()
        self.assertIn('["check", entry.id, "--space", localId(space.id), "--json"]', js)
        self.assertIn('["run", entry.id, "--answer", label, "--space", localId(space.id), ...(runs ? ["--seen", st.check.seen] : []), "--json", ...(note ? ["--note", note] : [])]', js)
        self.assertEqual(pa_phone.run_argv("d", "Other", "s", None, "w"), ["run", "d", "--answer", "Other", "--space", "s", "--json", "--note", "w"])


# ---- V6: the card write (R7; H9, H10, A2, A3) ---------------------------------------------------------------------

class Write(unittest.TestCase):
    def setUp(self):
        reset_registry()

    def test_v6_shape_matches_the_panel(self):
        d = make_space(cards=[card()])
        before = json.loads(text_of("d-1"))
        saved = pa.answer_card(d, "d-1", "Alpha", None, text_of("d-1"))
        after = json.loads(text_of("d-1"))
        self.assertEqual(saved, after)
        self.assertEqual(set(after) - set(before), {"answer", "answered", "answeredBy", "note"})
        self.assertRegex(after["answered"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(after["answeredBy"], "person, in the panel (pa-phone)")
        self.assertTrue(after["answeredBy"].startswith("person, in the panel"))
        self.assertNotIn("in conversation", after["answeredBy"])

    def test_h9_changed_or_answered_is_refused(self):
        d = make_space(cards=[card()])
        shown = text_of("d-1")
        pa.write_json(os.path.join(d, "decisions", "d-1.json"), card(context="edited"))
        with self.assertRaisesRegex(pa.Problem, "changed"):
            pa.answer_card(d, "d-1", "Alpha", None, shown)
        shown = text_of("d-1")
        pa.answer_card(d, "d-1", "Alpha", None, shown)
        now = text_of("d-1")
        with self.assertRaisesRegex(pa.Problem, "changed"):  # a second session with the old copy
            pa.answer_card(d, "d-1", "Beta", None, shown)
        with self.assertRaisesRegex(pa.Problem, "already answered"):
            pa.answer_card(d, "d-1", "Beta", None, now)
        self.assertEqual(text_of("d-1"), now)

    def test_h10_labels(self):
        d = make_space(cards=[card(options=[{"label": "Same"}, {"label": "Same"}, {"label": " OTHER "}, {"label": 5}, {"label": ""}])])
        for label in ("Other", "other", " OTHER "):
            with self.assertRaisesRegex(pa.Problem, "own words"):
                pa.answer_card(d, "d-1", label, "  ", text_of("d-1"))
        with self.assertRaisesRegex(pa.Problem, "no longer on the card"):
            pa.answer_card(d, "d-1", "Missing", None, text_of("d-1"))
        with self.assertRaises(pa.Problem):
            pa.answer_card(d, "d-1", "x", "y" * 2001, text_of("d-1"))
        self.assertEqual(pa.answer_card(d, "d-1", "Same", None, text_of("d-1"))["answer"], "Same")

    def test_push_and_bad_ids_refused(self):
        d = make_space(cards=[card("d-p", push={"x": 1}), card("d-q", kind="queue", queue={"push": {}})])
        for cid in ("d-p", "d-q"):
            with self.assertRaisesRegex(pa.Problem, "pa-push-main"):
                pa.answer_card(d, cid, "Alpha", None, text_of(cid))
        for cid in ("-x", "../d-1", "d.1", "", "d 1"):
            with self.assertRaises(pa.Problem):
                pa.answer_card(d, cid, "Alpha", None, "")

    def test_h8_link_not_answered(self):
        d = make_space(cards=[card()])
        os.symlink(os.path.join(d, "decisions", "d-1.json"), os.path.join(d, "decisions", "d-2.json"))
        with self.assertRaisesRegex(pa.Problem, "link"):
            pa.answer_card(d, "d-2", "Alpha", None, text_of("d-1"))

    def test_rule_card_and_pa_decide_share_decide_rule(self):
        rules = {"version": 1, "rules": [{"id": "r-x", "text": "t", "status": "proposed"}, {"id": "r-y", "text": "t", "status": "proposed"}]}
        d = make_space(cards=[card(rule="r-x", options=[{"label": "Approve"}, {"label": "Decline"}]),
                              card("d-2", rule="r-y", options=[{"label": "Approve"}, {"label": "Decline"}])], rules=rules)
        live_heartbeat(d)
        rec = Recorder()
        f = Fake(["1", "y"], (60, 40))
        with mock.patch.object(pa_phone, "call_hc", rec):
            row = next(r for r in pa_phone.agents() if r["space"] == SPACE)
            entry = next(e for e in row["cards"] if e["id"] == "d-1")
            pa_phone.App(f.term()).card_screen(row, entry)
        got = {r["id"]: r for r in pa.read_json(os.path.join(d, "rules.json"))["rules"]}
        self.assertEqual(got["r-x"]["status"], "active")
        self.assertEqual([(h["by"], h["change"]) for h in got["r-x"]["history"]], [("person", "approved")])
        # pa-decide, through the same helper: its text unchanged ("... in conversation") and a journal line.
        args = argparse.Namespace(space=SPACE, card="d-2", answer="Decline", quote="no thanks", withdraw=False, why=None)
        with contextlib.redirect_stdout(io.StringIO()):
            pa.decide_card(d, pa.card_file(d, "d-2"), args)
        got = {r["id"]: r for r in pa.read_json(os.path.join(d, "rules.json"))["rules"]}
        self.assertEqual((got["r-y"]["status"], got["r-y"]["history"][0]["change"]), ("declined", "declined in conversation"))
        self.assertEqual(got["r-y"]["history"][0]["at"], json.loads(text_of("d-2"))["answered"])

    def test_is_push(self):
        self.assertTrue(pa.is_push({"push": {}}))
        self.assertTrue(pa.is_push({"kind": "push"}))
        self.assertTrue(pa.is_push({"kind": "queue", "queue": {"push": {}}}))
        for c in ({"push": "x"}, {"kind": "queue", "queue": {"push": []}}, {"kind": "queue"}, None, [], {"kind": "rule"}):
            self.assertFalse(pa.is_push(c), c)


# ---- V9: ids, files, transcripts (R16; H1..H3, H8, H13) -------------------------------------------------------------

@need_tool
class Files(unittest.TestCase):
    def setUp(self):
        reset_registry()

    def test_h1_argv(self):
        for argv in (["--space", ""], ["--space", "../x"], ["--space", "/etc"], ["--space", "-x"], ["--space", "a b"],
                     ["--space", "a.b"], ["--space", "spé"], ["--space", "s", "--card", "d-1.json"],
                     ["--space", "s", "--card", "../../d-1"], ["--space", "s", "--card", "-rf"], ["--card", "d-1"],
                     ["--sp", "s"], ["--li"], ["--link", "--hint"], ["--hint", "--space", "s"], ["extra"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                pa_phone.main(argv)
            self.assertEqual(e.exception.code, 2, argv)

    def test_h2_h3_registry(self):
        make_space()
        make_space("sp2bad-terminal", terminal="--help")
        link_target = make_space("sp3target", registry=False)
        os.symlink(link_target, space_dir("sp4link"))
        os.makedirs(space_dir("sp5noagent"))
        os.makedirs(space_dir("sp6badjson"))
        with open(os.path.join(space_dir("sp6badjson"), "agent.json"), "w") as f:
            f.write("{nope")
        reg = pa.read_json(os.path.join(pa.ROOT, "registry.json"))
        reg["agents"] += [{"space": s, "name": s} for s in ("../x", "sp4link", "sp5noagent", "sp6badjson", "-x")] + ["junk", {"space": 5}]
        pa.write_json(os.path.join(pa.ROOT, "registry.json"), reg)
        rec = Recorder()
        with mock.patch.object(pa_phone, "call_hc", rec):
            rows = {r["space"]: r["status"] for r in pa_phone.agents()}
        for s in ("../x", "sp4link", "sp5noagent", "sp6badjson", "-x"):
            self.assertEqual(rows[s], "unreadable", s)
        self.assertEqual(rows["sp2bad-terminal"], "unknown")
        self.assertEqual(rec.calls, [["get", "t9", "--json"]])

    def test_h8_card_files(self):
        d = make_space(cards=[card()])
        pa.write_json(os.path.join(d, "decisions", "d-x.json"), card("other-id"))
        for name in ("-x.json", "d.1.json", ".json", "d 1.json", "dé.json"):
            with open(os.path.join(d, "decisions", name), "w") as f:
                json.dump(card(), f)
        os.symlink("/etc/passwd", os.path.join(d, "decisions", "d-link.json"))
        with open(os.path.join(d, "decisions", "d-broken.json"), "w") as f:
            f.write("{")
        pa.write_json(os.path.join(d, "decisions", "d-noq.json"), {"status": "open", "options": []})
        pa.write_json(os.path.join(d, "decisions", "d-done.json"), card(status="answered"))
        got = {e["id"]: e["why"] for e in pa_phone.open_cards(d)}
        self.assertIsNone(got["d-1"])
        self.assertIsNone(got["d-x"])  # its own id differs: the file name is used
        for cid in ("-x", "d.1", "", "d 1", "dé"):
            self.assertIn("file name", got[cid], cid)
        self.assertIn("link", got["d-link"])
        self.assertIn("broken", got["d-broken"])
        self.assertIn("broken", got["d-noq"])
        self.assertNotIn("d-done", got)

    def test_h13_transcripts(self):
        d = make_space()
        live_heartbeat(d)
        info = pa.read_json(os.path.join(d, "agent.json"))
        path = pa.transcript_path(info["project"], info["sessionId"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        user = {"type": "user", "message": {"content": "do it"}, "timestamp": "2026-12-17T10:00:00.000Z"}
        tool = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}, "toolUseResult": {}}
        a1 = {"type": "assistant", "message": {"content": [{"type": "text", "text": "old"}]}}
        a2 = {"type": "assistant", "message": {"content": [{"type": "tool_use"}, {"type": "text", "text": "new \x1b[2J"}]},
              "timestamp": "2026-12-17T10:05:00.123Z"}
        side = {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "side"}]}}
        a3 = {"type": "assistant", "message": {"content": [{"type": "text", "text": "more"}]}, "timestamp": "2026-12-17T10:06:00.000Z"}
        with open(path, "w") as f:
            for r in (a1, user, a2, tool, side, a3):
                f.write(json.dumps(r) + "\n")
            f.write('{"cut mid-rec')
        rec = Recorder()
        with mock.patch.object(pa_phone, "call_hc", rec):
            row = next(r for r in pa_phone.agents() if r["space"] == SPACE)
            self.assertEqual(pa_phone.last_reply(row), ("its transcript", "new \x1b[2J\n\nmore", "2026-12-17T10:06:00.000Z"))
            with open(path, "w") as f:
                f.write(json.dumps(user) + "\n")
            source, text, _ = pa_phone.last_reply(row)
            self.assertIn("screen", source)
            row["agent"] = dict(row["agent"], sessionId="../../etc")
            source, text, _ = pa_phone.last_reply(row)
            self.assertIn("no transcript", source)
        self.assertEqual([c[0] for c in rec.calls].count("read"), 2)
        with mock.patch.object(pa_phone, "TRANSCRIPT_TAIL", 200):  # only the tail is read; its cut first line dropped
            with open(path, "w") as f:
                f.write(json.dumps(dict(a1, message={"content": [{"type": "text", "text": "x" * 500}]})) + "\n" + json.dumps(a3) + "\n")
            with mock.patch.object(pa_phone, "call_hc", rec):
                self.assertEqual(pa_phone.last_reply(dict(row, agent=info))[1], "more")


# ---- V10..V12: link, hint, times (R10, R13, R15; H4) ---------------------------------------------------------------

LINK = {"host": r"^box-[a-z0-9-]+(\.[a-z0-9-]+)*\.example\.com$", "url": "https://ssh.example.com/?host={host}&readonly=false&cmd={cmd}"}


@need_tool
class LinkHintTimes(unittest.TestCase):
    def test_h4_link(self):
        for name, ok in (("evil.com", False), ("box-x.example.com.evil.com", False), ("a b.example.com", False),
                         ("box-x.example.com.", True), ("BOX-X.Example.COM", True), ("", False),
                         ("box-" + "a" * 60 + ".example.com", False), ("box-x.zone-2.example.com", True),
                         ("box-ü.example.com", False)):
            got = pa_phone.link_for("sp1", "d-1", name, LINK)
            self.assertEqual(got["command"], "pa-phone --space sp1 --card d-1")
            self.assertEqual(got["link"] is not None, ok, name)
            if ok:
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(got["link"]).query)
                self.assertEqual(q["cmd"], [got["command"]])
                self.assertEqual(q["host"], [name.lower().rstrip(".")])
            else:
                self.assertTrue(got["why"])
        self.assertIsNone(pa_phone.link_for(None, None, "box-x.example.com", None)["link"])
        self.assertEqual(pa_phone.link_for(None, None, "x", None)["command"], "pa-phone")

    def test_v11_hint(self):
        reset_registry()
        now = time.time()
        for i in range(6):
            make_space("sp{}hint".format(i), name="P{}".format(i), cards=[card()] if i % 2 else [],
                       ledger={"tasks": [{"id": "t-1", "state": "done", "updated": pa.iso_time(now - 60)},
                                         {"id": "t-2", "state": "done", "updated": pa.iso_time(now - 90000)}]})
        start = time.monotonic()
        with mock.patch.object(pa_phone, "call_hc", lambda *a, **k: self.fail("hc called")):
            lines = pa_phone.hint_lines(now)
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(len(lines), 6)
        self.assertEqual(lines[-1], "Open it: pa-phone")
        self.assertEqual(lines[1], "P1: 1 open card, 1 task done in 24 h")
        reset_registry()
        self.assertEqual(pa_phone.hint_lines(now), [])
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(pa_phone.os, "isatty", lambda fd: False):
            self.assertEqual(pa_phone.main(["--hint"]), 0)
        with mock.patch.object(sys, "stdout", out), mock.patch.object(pa_phone.os, "isatty", lambda fd: True), \
                mock.patch.dict(os.environ, {"SSH_TTY": ""}):
            self.assertEqual(pa_phone.main(["--hint"]), 0)
        with mock.patch.object(sys, "stdout", out), mock.patch.object(pa_phone.os, "isatty", lambda fd: True), \
                mock.patch.dict(os.environ, {"SSH_TTY": "/dev/pts/1", "CLAUDECODE": "1"}):
            self.assertEqual(pa_phone.main(["--hint"]), 0)
        self.assertEqual(out.getvalue(), "")

    def test_v12_times(self):
        now = pa.parse_time("2026-12-17T14:10:00Z")
        self.assertEqual(pa_phone.ago("2026-12-17T14:05:00Z", now), "5 min ago (14:05Z)")
        self.assertEqual(pa_phone.ago("2026-12-17T14:05:00.500Z", now), "4 min ago (14:05Z)")
        self.assertEqual(pa_phone.ago("2026-12-15T14:05:00Z", now), "2 d ago (14:05Z)")
        self.assertEqual(pa_phone.until("2026-12-17T14:40:00Z", now), "in 30 min (14:40Z)")
        self.assertEqual(pa_phone.until("2026-12-17T13:10:00Z", now), "1 h late (13:10Z)")
        for bad in ("yesterday", "2026-12-17 14:05", "2026-12-17T14:05:00+01:00", None, 5, ""):
            self.assertEqual(pa_phone.ago(bad, now), "unknown time")
            self.assertEqual(pa_phone.until(bad, now), "unknown time")

    def test_r12_status_line(self):
        now = pa.parse_time("2026-12-17T14:10:00Z")
        d = make_space(ledger={"tasks": [{"id": "t-1", "state": "queued", "due": "2026-12-17T14:20:00Z"},
                                         {"id": "t-2", "state": "done"}, {"id": "t-3", "state": "queued", "due": "2026-12-17T15:00:00Z"}]})
        pa.write_json(os.path.join(d, "schedule.json"), {"paused": True})
        self.assertEqual(pa_phone.status_line(d, now), "tasks: done 1, queued 2; next due: t-1 in 10 min (14:20Z); passes paused")


# ---- R17: pa-slack-watch (H24..H26) --------------------------------------------------------------------------------

class SlackWatch(unittest.TestCase):
    def setUp(self):
        reset_registry()
        make_space()
        make_space("sp2other")
        self.path = pa.slack_watch_path()
        if os.path.lexists(self.path):
            os.unlink(self.path)

    def add(self, cid, space=SPACE, label="team", quote="the id is that"):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            pa.cmd_slack_watch(argparse.Namespace(action="add", space=space, id=cid, label=label, quote=quote))
        return out.getvalue()

    def test_adds_and_keeps(self):
        self.add("C0123ABCD")
        self.add(" G0123ABCDEF ", space="sp2other")
        doc = pa.read_json(self.path)
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        self.assertEqual([e["id"] for e in doc["spaces"][SPACE]], ["C0123ABCD"])
        self.assertEqual([e["id"] for e in doc["spaces"]["sp2other"]], ["G0123ABCDEF"])
        self.assertRegex(doc["spaces"][SPACE][0]["added"], r"Z$")
        self.assertIn("already listed", self.add("C0123ABCD"))

    def test_h24_ids(self):
        for bad in ("#general", "general", "https://x.slack.com/archives/C0123ABCD", "U0123ABCD", "W0123ABCD", "T0123ABCD",
                    "B0123ABCD", "c0123abcd", "C0123ABCD please", "C0123ABCD,D0456EFGH", "C0123ABCD D0456EFGH", '"C0123ABCD"',
                    "-x", "--id=-x", "", "C0123", "C0123ABCDEFGH", "Ｃ0123ABCD", "C0123ÀBCD", "C0123AB\x1bD", "C0123ABC\n"):
            with self.assertRaises(pa.Problem, msg=repr(bad)):
                self.add(bad)
        self.assertFalse(os.path.exists(self.path))

    def test_h25_conflicts_and_fields(self):
        self.add("D0123ABCD")
        with self.assertRaisesRegex(pa.Problem, "sp2other|" + SPACE):
            self.add("D0123ABCD", space="sp2other")
        for kw in ({"space": "../x"}, {"space": "nosuch"}, {"quote": "x"}, {"quote": " "}, {"label": "x" * 81},
                   {"label": "a\x07"}, {"label": ""}):
            with self.assertRaises(pa.Problem, msg=kw):
                self.add("C0999ABCD", **kw)

    def test_h26_bad_files(self):
        for content in ("{", "[]", '{"version": 2, "spaces": {}}', '{"version": 1, "spaces": []}', '{"version": 1, "spaces": {"s": [1]}}'):
            with open(self.path, "w") as f:
                f.write(content)
            with self.assertRaises(pa.Problem, msg=content):
                self.add("C0123ABCD")
            with open(self.path) as f:
                self.assertEqual(f.read(), content)
        os.unlink(self.path)
        target = os.path.join(TMP, "elsewhere.json")
        with open(target, "w") as f:
            f.write('{"version": 1, "spaces": {}}')
        os.symlink(target, self.path)
        with self.assertRaisesRegex(pa.Problem, "link"):
            self.add("C0123ABCD")
        os.unlink(self.path)


# ---- ids, routes, push facts, own addresses, input (H1..H3, H5, H8, H11, H21, R6, R7, R8, R9a, R17) -----------------

def _clock_jump(seconds):
    """A monotonic clock that jumps `seconds` at the first code confirm, so the first check is stale by then."""
    now, real = [1000.0], pa_phone.code_confirm if pa_phone else None
    calls = []

    def confirm(term, what):
        calls.append(what)
        if len(calls) == 1:
            now[0] += seconds
        return real(term, what)
    return now, calls, confirm


@need_tool
class WholeIds(unittest.TestCase):
    """An id is the whole word: a trailing newline or other white space is not part of one (H1, H3, H8)."""

    def setUp(self):
        reset_registry()

    def test_card_id_takes_no_trailing_white_space(self):
        for bad in ("abc\n", "abc\r\n", "abc ", "abc\t", "\nabc", "abc\x00", "abc\n\n"):
            self.assertIsNone(pa.CARD_ID.match(bad), repr(bad))
            self.assertIsNone(pa_phone.ID.match(bad), repr(bad))
            with self.assertRaises(argparse.ArgumentTypeError, msg=repr(bad)):
                pa_phone.id_arg(bad)
        self.assertEqual(pa_phone.id_arg("sp1-a_b"), "sp1-a_b")

    def test_argv_with_a_newline_exits_2(self):
        for argv in (["--space", "sp1\n"], ["--space", "s", "--card", "d-1\n"], ["--link", "--space", "sp1\n"]):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as out, \
                    self.assertRaises(SystemExit) as e:
                pa_phone.main(argv)
            self.assertEqual(e.exception.code, 2, argv)
            self.assertEqual(out.getvalue(), "", argv)

    def test_space_card_and_terminal_with_a_newline_are_not_used(self):
        d = make_space(cards=[card()])
        os.makedirs(space_dir(SPACE + "\n"))
        self.assertIsNone(pa_phone.space_folder(SPACE + "\n"))
        pa.write_json(os.path.join(d, "decisions", "d-2\n.json"), card("d-2"))
        got = {e["id"]: e["why"] for e in pa_phone.open_cards(d)}
        self.assertIn("file name", got["d-2\n"])
        with self.assertRaises(pa.Problem):
            pa.answer_card(d, "d-2\n", "Alpha", None, text_of("d-2\n"))
        self.assertEqual(json.loads(text_of("d-2\n"))["status"], "open")
        make_space("sp7newline", terminal="t1\n")
        rec = Recorder()
        with mock.patch.object(pa_phone, "call_hc", rec):
            rows = {r["space"]: r for r in pa_phone.agents()}
        self.assertEqual(rows["sp7newline"]["status"], "unknown")
        self.assertNotIn(["get", "t1\n", "--json"], rec.calls)


@need_tool
class UnreadableRoutes(unittest.TestCase):
    """An unreadable space is listed, never opened, on every route into its screen (H2)."""

    def setUp(self):
        reset_registry()

    def test_space_route_refuses_an_unreadable_row(self):
        target = make_space("sp3target", registry=False)
        if not os.path.lexists(space_dir("sp4link")):
            os.symlink(target, space_dir("sp4link"))
        reg = pa.read_json(os.path.join(pa.ROOT, "registry.json"))
        reg["agents"].append({"space": "sp4link", "name": "linked"})
        pa.write_json(os.path.join(pa.ROOT, "registry.json"), reg)
        f = Fake(["q"], (60, 40))
        with mock.patch.object(pa_phone, "call_hc", Recorder()), self.assertRaises(pa_phone.Quit):
            pa_phone.App(f.term()).home("sp4link", "d-1")
        self.assertIn("cannot be read", f.out.getvalue())

    def test_a_space_that_turns_unreadable_is_left(self):
        d = make_space()
        rec = Recorder()
        with mock.patch.object(pa_phone, "call_hc", rec):
            row = next(r for r in pa_phone.agents() if r["space"] == SPACE)
            with open(os.path.join(d, "agent.json"), "w") as fh:
                fh.write("{nope")
            f = Fake(["1", "b", "b"], (60, 40))
            pa_phone.App(f.term()).agent_screen(row)  # last reply, back: the refreshed row is unreadable
        self.assertIn("cannot be read", f.out.getvalue())


@need_tool
class PushFactsShown(unittest.TestCase):
    """A push runs only with the token of a check whose facts were shown and confirmed after them (R6, H11)."""

    def setUp(self):
        reset_registry()

    def tool(self, calls, checks):
        def tool(argv, timeout):
            calls.append(argv)
            if argv[0] == "check":
                n = len([c for c in calls if c[0] == "check"])
                k = checks[min(n, len(checks)) - 1]
                return 0, {"ok": True, "done": False, "seen": "S{}".format(k), "caller": {"ok": True},
                           "facts": {"count": k}}, ""
            return 0, {"ok": True, "done": True, "answer": argv[3], "result": {}, "message": "d-p: pushed"}, ""
        return tool

    def run_screen(self, lines, checks):
        d = make_space(cards=[card("d-p", kind="push", push={})])
        live_heartbeat(d)
        calls = []
        now, confirms, confirm = _clock_jump(500)
        f = Fake(lines, (60, 40))
        with mock.patch.object(pa_phone, "call_hc", Recorder()), mock.patch.object(pa_phone, "push_tool", self.tool(calls, checks)), \
                mock.patch.object(pa_phone.secrets, "randbelow", lambda n: 1234), \
                mock.patch.object(pa_phone, "code_confirm", confirm), \
                mock.patch.object(pa_phone.time, "monotonic", lambda: now[0]):
            row = next(r for r in pa_phone.agents() if r["space"] == SPACE)
            pa_phone.App(f.term()).card_screen(row, row["cards"][0])
        return calls, confirms, f.out.getvalue()

    def test_a_stale_check_is_shown_and_asked_again(self):
        calls, confirms, out = self.run_screen(["1", "1234", "1234"], [1, 2])
        runs = [c for c in calls if c[0] == "run"]
        self.assertEqual(runs, [["run", "d-p", "--answer", "Push", "--space", SPACE, "--seen", "S2", "--json"]])
        self.assertEqual(len(confirms), 2)
        self.assertLess(out.index("Commits to push: 2"), out.rindex("type this code"))

    def test_no_run_without_a_second_code(self):
        calls, confirms, out = self.run_screen(["1", "1234", "0000"], [1, 2])
        self.assertEqual([c[0] for c in calls], ["check", "check"])
        self.assertIn("Commits to push: 2", out)

    def test_numbers_count_only_after_the_last_page(self):
        f = Fake(["1"] + [""] * 30 + ["1"], (20, 6))
        got = pa_phone.choose(f.term(), ["fact " * 40], ["Push"])
        self.assertEqual(got, 0)
        self.assertIn("the rest first", " ".join(f.out.getvalue().split()))


class CardText(unittest.TestCase):
    """Card text drawn in the card text convention (t-226 R6, R8)."""

    def test_block_lines_hang_under_the_text(self):
        text = "Intro line.\n\n- " + "word " * 20 + "\n  - nested " + "deep " * 10 + "\n12. numbered " + "n " * 30 + "\n  continued"
        lines = pa_phone.block_lines(text, 40)
        self.assertEqual(lines[:2], ["Intro line.", ""])
        self.assertTrue(lines[2].startswith("\u2022 word"))
        k = 3
        while lines[k].startswith("  word") or lines[k] == "  word":
            k += 1
        self.assertGreater(k, 3, lines)
        self.assertTrue(lines[k].startswith("  \u2022 nested"), lines[k])
        self.assertTrue(lines[k + 1].startswith("    deep"), lines)
        num = next(i for i, l in enumerate(lines) if l.startswith("12. "))
        self.assertTrue(lines[num + 1].startswith("    n"), lines[num + 1])
        self.assertEqual(lines[-1], "  continued")
        for line in lines:
            self.assertLessEqual(pa_phone.display_width(line), 40, line)

    def test_block_lines_old_text(self):
        self.assertEqual(pa_phone.block_lines("", 40), [""])
        self.assertEqual(pa_phone.block_lines("a\nb", 40), ["a", "b"])
        self.assertEqual(pa_phone.block_lines("x" * 50, 20), ["x" * 20, "x" * 20, "x" * 10])

    def test_card_body_has_no_context_prefix(self):
        app = pa_phone.App(Fake([]).term())
        entry = {"id": "d-1", "card": {"question": "Q?", "context": "- one\n- two", "recommendation": "A", "evidence": ["spec.md"],
                                        "created": "2026-12-18T00:00:00Z"}}
        body = app.card_body(entry)
        self.assertEqual(body[1:], ["Q?", "- one\n- two", "Recommended: A", "Evidence: spec.md"])
        lines = [l for t in body for l in pa_phone.block_lines(t, 40)]
        self.assertIn("\u2022 one", lines)
        self.assertFalse(any(l.startswith("Context") for l in lines))

    def test_check_lines_in_words(self):
        push = {"ok": True, "facts": {"path": "/r", "url": "https://example.com/r.git", "branch": "main", "remoteNow": "a" * 40,
                                      "localNow": "b" * 40, "count": 3, "commits": [{"sha": "c" * 40}], "allow": {"entry": {"x": 1}},
                                      "commands": [["git", "push"]], "gate": {"x": [1]}}}
        lines = pa_phone.check_lines(push, "")
        self.assertEqual(lines[1:], ["Ready to push.", "Repository: /r", "Pushes to: https://example.com/r.git main",
                                     "Remote now: aaaaaaa", "Local now: bbbbbbb", "Commits to push: 3"])
        queue = {"ok": False, "refusal": {"check": "Q3", "message": "main moved"}, "facts": {"path": "/r", "remoteNow": None, "allow": {}},
                 "options": [{"label": "Merge 2", "mergeNow": ["t-1", "t-2"]}, {"label": "Not now", "mergeNow": []}]}
        lines = pa_phone.check_lines(queue, "")
        self.assertEqual(lines[1:], ["Push is not possible now: main moved", "Repository: /r", "Merge 2: merges now t-1, t-2",
                                     "Not now: merges now nothing"])
        for line in pa_phone.check_lines(push, "") + lines:
            self.assertNotIn("{", line)
            self.assertNotIn("[", line)


class OwnAddresses(unittest.TestCase):
    """Every spelling of this machine's own address is local (R1a.6, H21)."""

    def test_link_local_and_embedded_loopback(self):
        for addr in ("fe80::1", "fe80::1%lo0", "fe80::1%eth0", "FE80::abcd%99", "fe80::1%", "169.254.1.1",
                     "::127.0.0.1", "::ffff:127.0.0.1", "2002:7f00:1::1", "::ffff:169.254.1.1"):
            self.assertTrue(pa_push.local_address(addr), addr)
        self.assertFalse(pa_push.local_address("192.0.2.7"))
        self.assertFalse(pa_push.local_address("2001:db8::7"))

    def test_own_scoped_addresses(self):
        import socket
        own = []
        for _i, name in socket.if_nameindex():
            try:
                infos = socket.getaddrinfo("fe80::1%" + name, 0, socket.AF_INET6, socket.SOCK_DGRAM)
            except OSError:
                continue
            own += [i[4][0] for i in infos]
        for addr in own:
            self.assertTrue(pa_push.local_address(addr), addr)


@need_tool
class InputAndDisplay(unittest.TestCase):
    def setUp(self):
        reset_registry()

    def test_undecodable_line_is_asked_again(self):
        inp = io.TextIOWrapper(io.BytesIO(b"\xff\xfe\n2\n"), encoding="utf-8")
        out = io.StringIO()
        self.assertEqual(pa_phone.choose(pa_phone.Term(inp, out, lambda: (40, 12)), ["Pick"], ["a", "b"]), 1)
        self.assertIn("not UTF-8", out.getvalue())

    def test_undecodable_tool_output(self):
        bin_dir = os.path.join(TMP, "bin-bad-bytes")
        os.makedirs(bin_dir, exist_ok=True)
        for name in ("hc", "pa-push-main"):
            with open(os.path.join(bin_dir, name), "w") as fh:
                fh.write("#!/bin/sh\nprintf '\\377\\376'\nprintf '\\377' >&2\nexit 1\n")
            os.chmod(os.path.join(bin_dir, name), 0o755)
        with mock.patch.dict(os.environ, {"PATH": bin_dir + os.pathsep + os.environ.get("PATH", "")}):
            code, out, err = pa_phone.call_hc(["get", "t9", "--json"])
            self.assertEqual(code, 1)
            code, got, said = pa_phone.push_tool(["check", "d-1"], 10)
            self.assertEqual((code, got), (1, None))

    def test_other_words_shown_before_the_confirm(self):
        d = make_space(cards=[card(), card("d-p", kind="push", push={})])
        live_heartbeat(d)
        f = Fake(["3", "keep both please", "n"], (60, 40))
        with mock.patch.object(pa_phone, "call_hc", Recorder()):
            row = next(r for r in pa_phone.agents() if r["space"] == SPACE)
            entry = next(e for e in row["cards"] if e["id"] == "d-1")
            pa_phone.App(f.term()).card_screen(row, entry)
        out = f.out.getvalue()
        self.assertLess(out.index("keep both please"), out.index("y/n"))
        tool = lambda argv, timeout: (0, {"ok": True, "seen": "S", "caller": {"ok": True}}, "")  # noqa: E731
        f = Fake(["3", "not this week", "0000"], (60, 40))
        with mock.patch.object(pa_phone, "call_hc", Recorder()), mock.patch.object(pa_phone, "push_tool", tool), \
                mock.patch.object(pa_phone.secrets, "randbelow", lambda n: 1234):
            entry = next(e for e in row["cards"] if e["id"] == "d-p")
            pa_phone.App(f.term()).card_screen(row, entry)
        out = f.out.getvalue()
        self.assertLess(out.index("not this week"), out.index("type this code"))

    def test_letters_line_keeps_its_double_spaces(self):
        f = Fake(["b"], (60, 40))
        pa_phone.choose(f.term(), ["x"], ["a"])
        self.assertIn("b back  h home  r refresh  q quit", f.out.getvalue())
        self.assertEqual(pa_phone.wrap("a  b", 10), ["a  b"])
        self.assertEqual(pa_phone.wrap("aaaa  bbbb", 5), ["aaaa", "bbbb"])
        for line in pa_phone.wrap("w  " * 50, 20):
            self.assertLessEqual(pa_phone.display_width(line), 20)


class SmallParity(unittest.TestCase):
    def test_is_push_takes_what_the_panel_takes(self):
        for c in ({"push": []}, {"push": [1]}, {"push": {}}, {"kind": "push"}, {"kind": "queue", "queue": {"push": {}}}):
            self.assertTrue(pa.is_push(c), c)
        for c in ({"push": None}, {"push": "x"}, {"push": 0}, {"kind": "queue", "queue": {"push": []}}):
            self.assertFalse(pa.is_push(c), c)

    def test_no_notice_words_wrapper(self):
        self.assertFalse(hasattr(pa, "notice_words"))

    @need_tool
    def test_push_notice_uses_the_result_line(self):
        c = card("d-p", kind="push", push={})
        out = {"ok": True, "done": True, "answer": "Push",
               "result": {"url": "git@example.com:x.git", "branch": "main", "from": "aaaaaaa111", "to": "bbbbbbb222"}}
        self.assertEqual(pa_phone.push_notice("d-p", c, "Push", None, 0, out, ""),
                         ("card d-p answered Push; result: pushed git@example.com:x.git main aaaaaaa..bbbbbbb", False))
        out["result"] = {"branch": "main"}
        self.assertEqual(pa_phone.push_notice("d-p", c, "Push", None, 0, out, "")[0],
                         "card d-p answered Push; result: pushed  main none..none")

    def test_slack_watch_file_is_600_without_a_chmod(self):
        reset_registry()
        make_space()
        path = pa.slack_watch_path()
        if os.path.lexists(path):
            os.unlink(path)
        with mock.patch.object(pa.os, "chmod", lambda *a, **k: self.fail("chmod after the write")), \
                contextlib.redirect_stdout(io.StringIO()):
            pa.cmd_slack_watch(argparse.Namespace(action="add", space=SPACE, id="C0123ABCD", label="team", quote="the id"))
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        os.unlink(path)


class SameClassElsewhere(unittest.TestCase):
    """The same classes in the code this change relies on: every tool's id check, pa-decide's push test, the SSH
    login's process name, the invisible characters on the screen (H1, H8, A2, R1a, R11)."""

    def setUp(self):
        reset_registry()

    def test_pa_id_takes_no_trailing_white_space(self):
        for bad in ("abc\n", "abc\r\n", "abc\n\n", "abc "):
            self.assertIsNone(pa.ID.match(bad), repr(bad))
            with self.assertRaises(pa.Problem, msg=repr(bad)):
                pa.ident(bad, "space id")
        self.assertEqual(pa.ident("sp1-a_b", "space id"), "sp1-a_b")

    def decide(self, cid, answer="Alpha"):
        args = argparse.Namespace(space=SPACE, card=cid, withdraw=False, answer=answer, quote="the person's words", why=None)
        with contextlib.redirect_stdout(io.StringIO()):
            pa.cmd_decide(args)

    def test_pa_decide_push_test_is_the_panels(self):
        make_space(cards=[card("d-arr", push=[]), card("d-one", push=[1]), card("d-str", push="x"), card("d-nul", push=None)])
        for cid in ("d-arr", "d-one"):  # the panel's isPush: an array is a push card
            with self.assertRaisesRegex(pa.Problem, "push card", msg=cid):
                self.decide(cid)
            self.assertEqual(json.loads(text_of(cid))["status"], "open", cid)
        for cid in ("d-str", "d-nul"):  # not a push card for the panel: answered as any card
            self.decide(cid)
            self.assertEqual(json.loads(text_of(cid))["answer"], "Alpha", cid)

    def test_sshd_session_is_a_login(self):
        for comm in ("sshd-session", "/usr/libexec/sshd-session", "/usr/lib/openssh/sshd-session"):
            tree = [{"pid": 300, "comm": "-zsh", "args": "-zsh"}, {"pid": 299, "comm": comm, "args": "sshd-session: person@pts/3"},
                    {"pid": 200, "comm": "sshd", "args": "sshd: /usr/sbin/sshd -D"}, {"pid": 1, "comm": "systemd", "args": "/sbin/init"}]
            self.assertIsNone(phone(tree=tree), comm)
            self.assertIsNone(phone(tree=[t for t in tree if t["comm"] != "sshd"]), comm)
        self.assertIn("no sshd", phone(tree=[{"pid": 300, "comm": "-zsh"}, {"pid": 299, "comm": "sshd-sessions"},
                                             {"pid": 1, "comm": "systemd"}]) or "")

    @need_tool
    def test_invisible_format_characters_are_cleaned(self):
        for ch in ("\u200b", "\u200c", "\u200e", "\u200f", "\u2028", "\u2029", "\ufeff", "\u00ad", "\u2060", "\u2061",
                   "\u2064", "\u061c", "\u180e", "\u206a", "\u206f", "\U000e0001", "\U000e0041", "\ufff9", "\u202a"):
            self.assertEqual(pa_phone.clean("a" + ch + "b"), "a?b", repr(ch))
            self.assertIsNotNone(pa_phone.typed_refusal("a" + ch + "b"), repr(ch))
        family = "\U0001F468\u200d\U0001F469\u200d\U0001F467"  # ZWJ joins emoji: kept
        self.assertEqual(pa_phone.clean(family), family)
        self.assertIsNone(pa_phone.typed_refusal("hi " + family))


if __name__ == "__main__":
    unittest.main()

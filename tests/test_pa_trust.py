"""Tests for pa-trust (t-035): Claude Code's folder trust prompt, accepted for the project folder only.

Run: python3 -m unittest -v tests/test_pa_trust.py
No real terminal is touched: `hc` is a fake script first on PATH (its folder apart from the fixture data) that
answers from fixture files and logs every call; pa-trust runs as a subprocess with temp HOME, HERDR_PA_HOME,
CLAUDE_CONFIG_DIR and HERDR_APP_HOME, and git with no global or system config: the tests' own git and the git
pa-trust runs in process get GIT_CONFIG_GLOBAL and GIT_CONFIG_SYSTEM at empty files and GIT_CONFIG_NOSYSTEM=1
(pa_hooks.trust_git_env drops every GIT_CONFIG* variable by design, so Base wraps it to add them back after; t-047
round 2, Review N-R2); the pa-trust subprocess gets a temp HOME and XDG_CONFIG_HOME. The screens are in
tests/trust_fixtures.py (built from the remembered wording, not a saved real screen: see its docstring).
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import trust_fixtures as fx  # noqa: E402
import repo_template  # noqa: E402 (fixture repos built once and copied, t-095)

TOOLS = os.path.realpath(os.path.join(HERE, "..", "runtime", "tools"))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="t035-unit-"))

_HOMES = {"HERDR_PA_HOME": os.path.join(TMP, "pa"), "CLAUDE_CONFIG_DIR": os.path.join(TMP, "claude"),
          "HERDR_APP_HOME": os.path.join(TMP, "app")}
_saved_env = {k: os.environ.get(k) for k in _HOMES}
_saved_mod = sys.modules.get("pa")
os.environ.update(_HOMES)
_spec = importlib.util.spec_from_file_location("pa", os.path.join(TOOLS, "pa.py"))
pa = importlib.util.module_from_spec(_spec)
sys.modules["pa"] = pa
_spec.loader.exec_module(pa)
_spec = importlib.util.spec_from_file_location("pa_hooks", os.path.join(TOOLS, "pa_hooks.py"))
pa_hooks = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pa_hooks)
if _saved_mod is None:
    del sys.modules["pa"]
else:
    sys.modules["pa"] = _saved_mod
for _k, _v in _saved_env.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v
assert pa.ROOT.startswith(TMP) and pa.CLAUDE_HOME.startswith(TMP), "pa.py must use the temp homes"

REAL_TRUST_GIT_ENV = pa_hooks.trust_git_env
EMPTY_CONFIG = os.path.join(TMP, "empty-gitconfig")
NO_GLOBAL = {"GIT_CONFIG_GLOBAL": EMPTY_CONFIG}
NO_SYSTEM = {"GIT_CONFIG_SYSTEM": EMPTY_CONFIG, "GIT_CONFIG_NOSYSTEM": "1"}
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
DROP_ENV = ("HC_TERMINAL_ID", "HC_SOCKET", "HC_TERMINAL_SOCKET", "HC_SCOPE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")

FAKE_HC = r'''#!{python}
"""Fake hc for t-035 tests. Logs every call. Answers `get` and `read` in three phases:
before any key: get-<n>.json and screen-<n>.txt in turn (the last one repeated);
after a key other than enter (the move to Yes): moved-get.json / moved-screen.txt (each falling back to the
before phase's last file); after enter: after-get.json and after-screen.txt."""
import json, os, sys
d = os.environ["FAKE_HC"]
argv = sys.argv[1:]
log = os.path.join(d, "calls.log")
with open(log, "a") as f:
    f.write(json.dumps(argv) + "\n")
with open(log) as f:
    keys = [json.loads(l) for l in f if l.strip()]
keys = [k for k in keys if k[:1] == ["keys"]]
phase = "after" if any("enter" in k[2:] for k in keys) else ("moved" if keys else "")

def last(kind, ext, step):
    count = os.path.join(d, kind + ".n")
    n = (int(open(count).read()) if os.path.exists(count) else 0) + step
    with open(count, "w") as f:
        f.write(str(n))
    files = sorted((int(x[len(kind) + 1:-len(ext)]), x) for x in os.listdir(d) if x.startswith(kind + "-") and x.endswith(ext))
    if not files:
        sys.exit(1)
    with open(os.path.join(d, files[max(1, min(n, len(files))) - 1][1])) as f:
        return f.read()

def answer(kind, ext):
    if phase:
        name = os.path.join(d, phase + "-" + kind + ext)
        if os.path.exists(name):
            with open(name) as f:
                return f.read()
        return last(kind, ext, 0)
    return last(kind, ext, 1)

if argv[:1] == ["get"]:
    text = answer("get", ".json")
    if text.strip() == "FAIL":
        sys.stderr.write("no such terminal\n")
        sys.exit(1)
    sys.stdout.write(text)
elif argv[:1] == ["read"]:
    sys.stdout.write(answer("screen", ".txt"))
elif argv[:1] in (["keys"], ["send"]):
    pass
else:
    sys.exit(1)
'''


def setUpModule():
    os.makedirs(os.path.join(TMP, "bin"))
    write(EMPTY_CONFIG, "")
    with open(os.path.join(TMP, "bin", "hc"), "w") as f:
        f.write(FAKE_HC.replace("{python}", sys.executable))
    os.chmod(os.path.join(TMP, "bin", "hc"), 0o755)
    os.symlink(os.path.join(TOOLS, "pa_hooks.py"), os.path.join(TMP, "bin", "pa-trust"))


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def dump(value, path):
    write(path, json.dumps(value, indent=2))


def git(cwd, *args):
    env = dict(os.environ, **GIT_ENV)
    r = subprocess.run(["git"] + list(args), cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    if r.returncode:
        raise AssertionError("git {} failed in {}: {}".format(" ".join(args), cwd, r.stderr))
    return r.stdout.strip()


def build_repo(path):
    """The repo make_repo copies (tests/repo_template.py, t-095): main, README.md "x", one commit "init"."""
    git(path, "init", "-q", "-b", "main")
    write(os.path.join(path, "README.md"), "x\n")
    git(path, "add", "README.md")
    git(path, "commit", "-q", "-m", "init")


def make_repo(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return repo_template.copy(TMP, "repo", path, build_repo)


def move_cursor(screen):
    """The screen after one `down` on the real dialog: the cursor leaves No, exit for Yes, I trust this folder."""
    if " ❯ No, exit" not in screen or "   Yes, I trust this folder" not in screen:
        return screen
    return screen.replace(" ❯ No, exit", "   No, exit", 1).replace("   Yes, I trust this folder", " ❯ Yes, I trust this folder", 1)


def snapshot(folder):
    out = {}
    for top, _dirs, names in os.walk(folder):
        for n in names:
            p = os.path.join(top, n)
            if os.path.islink(p):  # a link is recorded by its target (a loop or dangling one cannot be opened)
                out[os.path.relpath(p, folder)] = "link:" + os.readlink(p)
                continue
            with open(p, "rb") as f:
                out[os.path.relpath(p, folder)] = f.read()
    return out


class Base(unittest.TestCase):
    """HOME is W (a temp folder); the project folder P = W/proj; a repo P/repo with a worktree P/worktrees/a;
    space sp1 (Project Agent t0) whose ledger records worker t5 of task t-1."""

    def setUp(self):
        # In-process git (trust_git) reads no config of the runner's: the wrapper adds self.git_isolation (both
        # families by default; R4g keeps only the one not under test) after the real trust_git_env.
        self.git_isolation = dict(NO_GLOBAL, **NO_SYSTEM)
        pa_hooks.trust_git_env = lambda environ: dict(REAL_TRUST_GIT_ENV(environ), **self.git_isolation)
        self.addCleanup(setattr, pa_hooks, "trust_git_env", REAL_TRUST_GIT_ENV)
        self.root = tempfile.mkdtemp(dir=TMP)
        self.home = os.path.join(self.root, "w")
        self.P = os.path.join(self.home, "proj")
        os.makedirs(os.path.join(self.P, "worktrees"))
        self.repo = make_repo(os.path.join(self.P, "repo"))
        self.tree = os.path.join(self.P, "worktrees", "a")
        git(self.repo, "worktree", "add", "-q", "-b", "a", self.tree)
        self.pa_home = os.path.join(self.root, "pa")
        self.space = os.path.join(self.pa_home, "spaces", "sp1")
        dump({"name": "test", "claude": ["true"], "codex": ["true"]}, os.path.join(self.pa_home, "profiles", "test", "profile.json"))
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "name": "S", "project": self.P})
        dump({"version": 1, "tasks": [{"id": "t-1", "state": "in-progress", "worktree": self.tree,
                                       "workers": [{"address": "t5", "name": "t-1-build", "role": "build"}]}]},
             os.path.join(self.space, "ledger.json"))
        write(os.path.join(self.space, "journal.jsonl"), "")
        self.hc = os.path.join(self.root, "hcdata")
        os.makedirs(self.hc)
        self.first_on_path = []  # folders put before the fake hc's on pa-trust's PATH (a fake git)

    def agent(self, value):
        dump(value, os.path.join(self.space, "agent.json"))

    def terminal(self, cwd, state="blocked", app="claude", size=None, after_state="working"):
        info = {"address": "t5", "name": "t-1-build", "state": "live", "cwd": cwd, "foreground": {"cwd": cwd},
                "status": {"app": app, "state": state, "msg": ""}}
        if size:
            info["size"] = size
        write(os.path.join(self.hc, "get-1.json"), json.dumps(info))
        after = dict(info, status={"app": app, "state": after_state, "msg": ""})
        write(os.path.join(self.hc, "after-get.json"), json.dumps(after))

    def screens(self, *before, moved=None, after=None):
        """moved: the screen after the key that moves the cursor (default: the last before-screen with the
        cursor moved from No to Yes, as the real dialog does)."""
        for i, s in enumerate(before, 1):
            write(os.path.join(self.hc, "screen-{}.txt".format(i)), s)
        if moved is None and before:
            moved = move_cursor(before[-1])
        if moved is not None:
            write(os.path.join(self.hc, "moved-screen.txt"), moved)
        write(os.path.join(self.hc, "after-screen.txt"), fx.moved_on() if after is None else after)

    def run_trust(self, *extra, address="t5"):
        before = snapshot(self.space)
        env = {k: v for k, v in os.environ.items() if k not in DROP_ENV}
        env.update(GIT_ENV, HOME=self.home, XDG_CONFIG_HOME=os.path.join(self.home, ".config"), HERDR_PA_HOME=self.pa_home, CLAUDE_CONFIG_DIR=os.path.join(self.root, "claude"),
                   HERDR_APP_HOME=os.path.join(self.root, "app"), FAKE_HC=self.hc,
                   PATH=os.pathsep.join(self.first_on_path + [os.path.join(TMP, "bin"), env.get("PATH", "")]))
        r = subprocess.run([sys.executable, os.path.join(TMP, "bin", "pa-trust"), address, "--space", "sp1"] + list(extra),
                           env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        self.assertEqual(before, snapshot(self.space), "pa-trust must write nothing in the state folder (AC8.2)")
        self.assertFalse(os.path.exists(os.path.join(self.root, "claude")), "nothing under the Claude home")
        out = [l for l in r.stdout.splitlines() if l.strip()]
        result = json.loads(out[-1]) if out and r.returncode in (0, 1) else None
        if result is not None:
            self.assertEqual(len(out), 1, "one JSON line on stdout: " + r.stdout)
        return r.returncode, result, r.stderr

    def calls(self):
        path = os.path.join(self.hc, "calls.log")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(l) for l in f if l.strip()]

    def presses(self):
        return [c for c in self.calls() if c[:1] in (["keys"], ["send"])]

    def assertNoPress(self):
        self.assertEqual([], self.presses())
        for c in self.calls():
            self.assertNotIn("--force", c)

    def expect(self, result, why=None):
        code, out, err = self.run_trust()
        self.assertIsNotNone(out, "no JSON result; exit {}, stderr {}".format(code, err))
        self.assertEqual(result, out["result"], out)
        self.assertEqual(0 if result == "accepted" else 1, code)
        if why:
            self.assertIn(why, out["why"])
        if result != "accepted" and result != "unconfirmed":
            self.assertNoPress()
        return out

    def accepts(self, shown, cwd=None, screen=None, keys=("down", "enter")):
        """The real dialog opens with the cursor on No, exit: one `down` to Yes, the screen read again, then one
        `enter`."""
        self.terminal(cwd or self.tree)
        self.screens(*(screen or [fx.new_screen(shown)] * 2))
        out = self.expect("accepted")
        self.assertEqual([["keys", "t5", k] for k in keys], self.presses())
        return out


# ---- R1 only this prompt ------------------------------------------------------------------------------------

class R1OnlyThisPrompt(Base):
    def test_new_wording_accepted(self):  # AC1.1, AC6.1, AC7.1, AC8.1
        out = self.accepts(self.tree)
        self.assertEqual({"worker", "folder", "real", "project", "result", "why"}, set(out))
        self.assertEqual("t5", out["worker"])
        self.assertEqual(self.tree, out["folder"])
        self.assertEqual(os.path.realpath(self.tree), out["real"])
        self.assertEqual(os.path.realpath(self.P), out["project"])

    def test_real_screen_bytes(self):  # Q1: the saved screen, only the path replaced
        screen = fx.new_screen(self.tree)
        with open(fx.REAL, encoding="utf-8") as f:
            self.assertEqual(f.read().replace("{path}", self.tree), screen)
        self.assertIn(" ❯ No, exit\n   Yes, I trust this folder\n", screen)

    def test_today_screen_accepted(self):  # the 2026-12-19 screen: one more sentence, the footer in lower case
        self.accepts(self.tree, screen=[fx.new_screen(self.tree, real=fx.REAL_2026_12)] * 2)

    def test_today_screen_bytes(self):
        screen = fx.new_screen(self.tree, real=fx.REAL_2026_12)
        with open(fx.REAL_2026_12, encoding="utf-8") as f:
            self.assertEqual(f.read().replace("{path}", self.tree), screen)
        self.assertIn("\n Files here can run code and change settings without asking. Security guide\n", screen)
        self.assertTrue(screen.endswith("\n enter to confirm · esc to cancel\n"))

    def test_today_screen_variants_refused(self):  # same checks: any text it does not know accepts nothing
        today = fx.new_screen(self.tree, real=fx.REAL_2026_12)
        footer = " enter to confirm · esc to cancel\n"
        cases = {"esc to exit": today.replace(footer, " Enter to confirm · Esc to exit\n"),
                 "upper case": today.replace(footer, " ENTER TO CONFIRM · ESC TO CANCEL\n"),
                 "footer and more": today.replace(footer, footer + " press y to trust everything\n"),
                 "other sentence": today.replace("without asking.", "without asking, ever, anywhere on this Mac."),
                 "unknown line": fx.new_screen(self.tree, real=fx.REAL_2026_12,
                                               extra=["Something new: read this carefully first."]),
                 "with a permission prompt": fx.tool_permission() + today}
        for name, screen in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(self.tree)
                self.screens(screen, screen)
                self.expect("not-this-prompt")

    def test_old_wording_accepted(self):  # AC1.1 (remembered wording: cursor already on 1. Yes, so Enter only)
        self.accepts(self.tree, screen=[fx.old_screen(self.tree)] * 2, keys=("enter",))

    def test_other_dialogs_refused(self):  # AC1.2
        cases = {"tool permission": fx.tool_permission(), "mcp": fx.mcp_approval(), "bypass": fx.bypass_prompt(),
                 "auto mode": fx.auto_mode_notice(), "shell": fx.shell_screen(), "empty": "",
                 "unknown text": fx.new_screen(self.tree, extra=["Something new: read this carefully first."]),
                 "trust with a permission prompt": fx.tool_permission() + fx.new_screen(self.tree),
                 "trust with an mcp prompt": fx.new_screen(self.tree) + fx.mcp_approval()}
        for name, screen in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(self.tree)
                self.screens(screen, screen)
                self.expect("not-this-prompt")

    def test_status_not_blocked(self):  # AC1.3
        for state in ("idle", "working", "error", "done", ""):
            with self.subTest(state):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(self.tree, state=state)
                self.screens(fx.new_screen(self.tree))
                self.expect("not-this-prompt")


# ---- R2 the folder is read for certain ---------------------------------------------------------------------

class R2FolderForCertain(Base):
    def case(self, screen, why=None, size=None):
        self.terminal(self.tree, size=size)
        self.screens(screen, screen)
        return self.expect("uncertain", why)

    def test_cut_with_ellipsis(self):  # AC2.1
        self.case(fx.new_screen(self.P + "/worktrees/…/a"))

    def test_cut_with_three_dots(self):  # AC2.2
        self.case(fx.new_screen("..." + self.tree[-20:]))

    def test_path_reaches_the_right_edge(self):  # AC2.3
        screen = fx.new_screen(self.tree)
        width = len(" " + self.tree)
        self.case(screen, size={"cols": width, "rows": 40})

    def test_path_reaches_the_box_edge(self):  # AC2.3, boxed
        deep = os.path.join(self.tree, "d" * (fx.INNER - len(self.tree) - 1))
        os.makedirs(deep)
        self.assertEqual(fx.INNER, len(deep))
        self.case(fx.old_screen(deep))

    def test_path_continued_on_the_next_line(self):  # AC2.4
        self.case(fx.new_screen(self.P + "/worktrees", after_path="/a"))

    def test_two_paths_or_none(self):  # AC2.5
        with self.subTest("two"):
            self.case(fx.new_screen(self.tree, after_path="") .replace(" Quick safety", " " + self.repo + "\n\n Quick safety", 1))
        shutil.rmtree(self.hc)
        os.makedirs(self.hc)
        with self.subTest("none"):
            self.case(fx.new_screen(self.tree).replace(" " + self.tree + "\n", "\n"))

    def test_tilde_forms(self):  # AC2.6
        rel = os.path.relpath(self.tree, self.home)
        with self.subTest("~/ is the helper's HOME"):
            self.accepts("~/" + rel)
        shutil.rmtree(self.hc)
        os.makedirs(self.hc)
        with self.subTest("~user"):
            self.case(fx.new_screen("~someone/" + rel))

    def test_missing_folder(self):  # AC2.7
        self.case(fx.new_screen(os.path.join(self.P, "not-there")))

    def test_path_with_spaces(self):  # AC2.8
        spaced = os.path.join(self.P, "my repo")
        make_repo(spaced)
        self.accepts(spaced, cwd=spaced)

    def test_unit_paths(self):  # R2 on the parsing function
        read = pa_hooks.trust_read
        res, why, facts = read(fx.new_screen("/x/my folder/a"))
        self.assertIsNone(res, why)
        self.assertEqual("/x/my folder/a", facts["shown"])
        self.assertEqual("no", facts["cursor"])
        self.assertEqual("down", facts["move"])
        self.assertEqual("yes", read(fx.new_screen("/x/a", cursor="yes"))[2]["cursor"])
        self.assertEqual("yes", read(fx.old_screen("/x/a"))[2]["cursor"])
        for bad in ("/x/…/a", ".../a/b", "~bob/a"):
            with self.subTest(bad):
                self.assertEqual("uncertain", read(fx.new_screen(bad))[0])
        self.assertEqual("uncertain", read(fx.new_screen("/x/y", after_path="z"))[0])
        self.assertEqual("uncertain", read(fx.new_screen("/x/y"), width=len(" /x/y"))[0])
        self.assertEqual("not-this-prompt", read(fx.tool_permission())[0])
        self.assertEqual("not-this-prompt", read(fx.codex_screen("/x/y"))[0])


# ---- R3 inside the project folder, on real paths ------------------------------------------------------------

class R3InsideProject(Base):
    def outside(self, shown, cwd=None):
        self.terminal(cwd or self.tree)
        self.screens(fx.new_screen(shown), fx.new_screen(shown))
        return self.expect("outside")

    def test_project_itself_and_inside(self):  # AC3.1, AC3.2
        make_repo(os.path.join(self.home, "proj-src"))
        self.assertTrue(pa_hooks.trust_inside(self.P, self.P))
        self.assertTrue(pa_hooks.trust_inside(os.path.join(self.P, "worktrees", "a"), self.P))
        self.accepts(self.tree)

    def test_project_folder_itself_end_to_end(self):  # AC3.1: a project folder that is a repo
        os.makedirs(os.path.join(self.root, "solo"))
        solo = make_repo(os.path.join(self.root, "solo", "p"))
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": solo})
        self.accepts(solo, cwd=solo)

    def test_name_prefix_sibling(self):  # AC3.3
        other = make_repo(os.path.join(self.home, "proj-other"))
        self.assertFalse(pa_hooks.trust_inside(other, self.P))
        self.outside(other, cwd=other)

    def test_dot_dot(self):  # AC3.4
        other = make_repo(os.path.join(self.home, "other"))
        self.assertFalse(pa_hooks.trust_inside(os.path.join(self.P, "..", "other"), self.P))
        self.outside(os.path.join(self.P, "..", "other"), cwd=other)

    def test_symlink_inside_pointing_out(self):  # AC3.5
        out = make_repo(os.path.join(self.home, "elsewhere"))
        link = os.path.join(self.P, "link")
        os.symlink(out, link)
        self.assertFalse(pa_hooks.trust_inside(link, self.P))
        self.outside(link, cwd=link)

    def test_symlink_outside_pointing_in(self):  # AC3.6
        link = os.path.join(self.home, "inlink")
        os.symlink(self.tree, link)
        self.assertTrue(pa_hooks.trust_inside(link, self.P))
        self.accepts(link, cwd=self.tree)

    def test_project_given_with_slash_or_symlink(self):  # AC3.7
        for given in (self.P + "/", os.path.join(self.home, "projlink")):
            with self.subTest(given):
                if given.endswith("projlink") and not os.path.islink(given):
                    os.symlink(self.P, given)
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": given})
                self.accepts(self.tree)
                self.assertTrue(pa_hooks.trust_inside(self.tree, given))
                self.assertFalse(pa_hooks.trust_inside(os.path.join(self.home, "proj-other"), given))

    def test_project_refused(self):  # AC3.8
        for project in ("/", self.home, self.home + "/", None, "relative/proj", os.path.join(self.root, "nothere")):
            with self.subTest(project):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                agent = {"space": "sp1", "terminal": "t0", "profile": "test"}
                if project is not None:
                    agent["project"] = project
                self.agent(agent)
                self.terminal(self.tree)
                self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
                self.expect("refused")
        self.assertIsNotNone(pa_hooks.trust_project("/", self.home)[1])
        self.assertIsNotNone(pa_hooks.trust_project(self.home, self.home)[1])
        self.assertIsNone(pa_hooks.trust_project(self.P, self.home)[1])


# ---- R3b a task's evidence folder in the space's state folder (intent item 4) ----------------------------------

class R3bEvidenceFolders(Base):
    """The person, 2026-11-18: also trust the evidence folders of the space's tasks. Only
    <state folder>/evidence/<task id>/ or inside it, for a task id in the ledger; never the state folder or the
    rest of it."""

    def evidence(self, *parts):
        path = os.path.join(self.space, "evidence", *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def outside(self, shown, cwd):
        self.terminal(cwd)
        self.screens(fx.new_screen(shown), fx.new_screen(shown))
        return self.expect("outside")

    def test_saved_case_accepted(self):  # the saved screen's own case: a worker started in evidence/<task>
        folder = self.evidence("t-1")
        out = self.accepts(folder, cwd=folder)
        self.assertEqual(os.path.realpath(folder), out["real"])
        self.assertIn("evidence", out["why"])

    def test_folder_inside_evidence_accepted(self):
        folder = self.evidence("t-1", "notes")
        self.accepts(folder, cwd=folder)

    def test_state_folder_itself(self):
        self.outside(self.space, cwd=self.space)

    def test_evidence_without_a_task(self):
        folder = self.evidence()
        self.outside(folder, cwd=folder)

    def test_task_not_in_the_ledger(self):
        folder = self.evidence("t-9")
        self.outside(folder, cwd=folder)

    def test_symlink_out_of_evidence(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        os.makedirs(elsewhere)
        link = os.path.join(self.evidence("t-1"), "out")
        os.symlink(elsewhere, link)
        self.outside(link, cwd=link)

    def test_dot_dot_to_the_rest_of_the_state_folder(self):
        os.makedirs(os.path.join(self.space, "decisions"))
        self.evidence("t-1")
        self.outside(os.path.join(self.space, "evidence", "t-1", "..", "..", "decisions"), cwd=os.path.join(self.space, "decisions"))

    def test_name_prefix_task(self):  # evidence/t-10 is not inside evidence/t-1
        folder = self.evidence("t-10")
        self.outside(folder, cwd=folder)

    def test_odd_task_ids_in_the_ledger(self):  # a ledger id that would name the state folder counts for nothing
        dump({"version": 1, "tasks": [{"id": "t-1", "workers": [{"address": "t5", "name": "t-1-build"}]}, {"id": ".."},
                                      {"id": ""}, {"id": "a/b"}, {"id": None}]}, os.path.join(self.space, "ledger.json"))
        self.evidence()
        self.outside(os.path.join(self.space, "evidence", ".."), cwd=self.space)

    def test_evidence_folder_with_grants(self):  # R5 still holds there
        folder = self.evidence("t-1")
        write(os.path.join(folder, ".mcp.json"), "{}")
        self.terminal(folder)
        self.screens(fx.new_screen(folder), fx.new_screen(folder))
        self.expect("grants")

    def test_unit(self):
        t1 = self.evidence("t-1")
        self.evidence("t-10")
        ids = ["t-1"]
        self.assertTrue(pa_hooks.trust_evidence(t1, self.space, ids))
        self.assertTrue(pa_hooks.trust_evidence(self.evidence("t-1", "x"), self.space, ids))
        for no in (self.space, os.path.join(self.space, "evidence"), os.path.join(self.space, "evidence", "t-10"),
                   os.path.join(self.space, "ledger.json")):
            self.assertFalse(pa_hooks.trust_evidence(no, self.space, ids), no)
        self.assertFalse(pa_hooks.trust_evidence(os.path.join(self.space, "evidence"), self.space, [".."]))
        self.assertFalse(pa_hooks.trust_evidence(self.space, self.space, [".."]))


class R3eJobFolders(Base):
    """A job that needs no worktree starts in ~/pa-scratch/<space>/<task>-<job>: accepted for a ledger task of this
    space, on real paths; never pa-scratch, the space's scratch folder, another space's, or a link out."""

    def job(self, *parts, space="sp1"):
        path = os.path.join(self.home, "pa-scratch", space, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def outside(self, shown, cwd):
        self.terminal(cwd)
        self.screens(fx.new_screen(shown, real=fx.REAL_2026_12), fx.new_screen(shown, real=fx.REAL_2026_12))
        return self.expect("outside")

    def test_job_folder_accepted(self):
        folder = self.job("t-1-design")
        out = self.accepts(folder, cwd=folder, screen=[fx.new_screen(folder, real=fx.REAL_2026_12)] * 2)
        self.assertEqual(os.path.realpath(folder), out["real"])
        self.assertIn("job folder", out["why"])

    def test_shown_with_tilde_accepted(self):
        folder = self.job("t-1-review-2")
        shown = "~/pa-scratch/sp1/t-1-review-2"
        self.accepts(shown, cwd=folder, screen=[fx.new_screen(shown, real=fx.REAL_2026_12)] * 2)

    def test_folder_inside_a_job_folder_accepted(self):
        folder = self.job("t-1-design", "notes")
        self.accepts(folder, cwd=folder)

    def test_scratch_and_space_folders_refused(self):
        for folder in (os.path.dirname(self.job()), self.job()):
            with self.subTest(folder):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.outside(folder, cwd=folder)

    def test_names_that_are_not_a_ledger_task_job(self):
        for name in ("t-10-design", "t-1", "t-1-", "t-1x-design", "t-9-design", "-design", ".t-1-design"):
            with self.subTest(name):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                folder = self.job(name)
                self.outside(folder, cwd=folder)

    def test_another_space(self):
        folder = self.job("t-1-design", space="sp2")
        self.outside(folder, cwd=folder)

    def test_symlink_out_of_the_job_folder(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        os.makedirs(elsewhere)
        link = os.path.join(self.job("t-1-design"), "out")
        os.symlink(elsewhere, link)
        self.outside(link, cwd=link)

    def test_job_folder_that_is_a_symlink(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        os.makedirs(elsewhere)
        link = os.path.join(self.job(), "t-1-design")
        os.symlink(elsewhere, link)
        self.outside(link, cwd=link)

    def test_scratch_or_space_folder_that_is_a_symlink(self):
        scratch = os.path.join(self.home, "pa-scratch")
        for name, link in (("pa-scratch", scratch), ("space folder", os.path.join(scratch, "sp1"))):
            with self.subTest(name):
                elsewhere = tempfile.mkdtemp(dir=self.root)
                os.makedirs(os.path.join(elsewhere, "sp1", "t-1-design"))
                os.makedirs(os.path.dirname(link), exist_ok=True)
                os.symlink(elsewhere if link == scratch else os.path.join(elsewhere, "sp1"), link)
                folder = os.path.join(scratch, "sp1", "t-1-design")
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                try:
                    self.outside(folder, cwd=folder)
                    self.assertFalse(pa_hooks.trust_job_folder(folder, self.home, "sp1", ["t-1"], self.pa_home))
                finally:
                    os.unlink(link)

    def test_job_folder_holding_the_pa_home_through_a_symlink(self):
        folder = self.job("t-1-design")
        os.rename(self.pa_home, os.path.join(folder, "pa"))
        os.symlink(os.path.join(folder, "pa"), self.pa_home)
        self.outside(folder, cwd=folder)

    def test_dot_dot_out(self):
        other = self.job("other")
        self.job("t-1-design")
        self.outside(os.path.join(self.job(), "t-1-design", "..", "other"), cwd=other)

    def test_job_folder_with_grants(self):
        folder = self.job("t-1-design")
        write(os.path.join(folder, ".mcp.json"), "{}")
        self.terminal(folder)
        self.screens(fx.new_screen(folder), fx.new_screen(folder))
        self.expect("grants")

    def test_unit(self):
        ids = ["t-1", "..", "", None, "a/b"]
        job = self.job("t-1-design")
        ok = lambda f, home=self.home, pa_home=self.pa_home: pa_hooks.trust_job_folder(f, home, "sp1", ids, pa_home)
        self.assertTrue(ok(job))
        self.assertTrue(ok(self.job("t-1-design", "x")))
        for no in (self.job(), os.path.dirname(self.job()), self.job("t-10-x"), self.job("..-x"), self.home):
            self.assertFalse(ok(no), no)
        self.assertFalse(ok(job, pa_home=os.path.join(job, "pa")), "a job folder holding the PA home")
        self.assertFalse(ok(job, home=os.path.join(job, "home")), "a job folder holding the home folder")
        for space in ("", ".", "..", "a/b", None, "sp1\n"):
            self.assertFalse(pa_hooks.trust_job_folder(job, self.home, space, ids, self.pa_home), space)
        self.assertFalse(ok(self.job("t-1-x\n")), "a job name with a trailing newline")
        self.assertFalse(pa_hooks.trust_job_folder(self.job("t-1\n-x"), self.home, "sp1", ["t-1\n"], self.pa_home))
        nl = os.path.join(self.space, "evidence", "t-1\n")
        os.makedirs(nl)
        self.assertFalse(pa_hooks.trust_evidence(nl, self.space, ["t-1\n"]), "a task id with a trailing newline")


# ---- R4 the worker's own folder -----------------------------------------------------------------------------

class R4OwnFolder(Base):
    def test_main_checkout_of_its_worktree(self):  # AC4.1
        self.accepts(self.repo, cwd=self.tree)

    def test_git_top_level_of_a_subfolder(self):  # R4: the worker's repository top level
        sub = os.path.join(self.tree, "pkg")
        os.makedirs(sub)
        self.accepts(self.tree, cwd=sub)

    def test_other_folder_in_project(self):  # AC4.2
        other = make_repo(os.path.join(self.P, "other"))
        self.terminal(self.tree)
        self.screens(fx.new_screen(other), fx.new_screen(other))
        self.expect("uncertain")
        self.assertFalse(pa_hooks.trust_own(os.path.realpath(other), pa_hooks.worker_dirs(self.tree)))
        self.assertTrue(pa_hooks.trust_own(os.path.realpath(self.repo), pa_hooks.worker_dirs(self.tree)))

    def test_main_checkout_outside_project(self):  # AC4.3
        outer = make_repo(os.path.join(self.home, "outer"))
        tree = os.path.join(self.P, "worktrees", "b")
        git(outer, "worktree", "add", "-q", "-b", "b", tree)
        self.terminal(tree)
        self.screens(fx.new_screen(outer), fx.new_screen(outer))
        self.expect("outside")

    def test_not_a_recorded_worker(self):  # R11: plain tabs and the Project Agent itself
        for address in ("t9", "t0"):
            with self.subTest(address):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(self.tree)
                self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
                code, out, err = self.run_trust(address=address)
                self.assertEqual(1, code, err)
                self.assertEqual("refused", out["result"])
                self.assertNoPress()



# ---- R3c (fix round 2) where Claude Code records the trust, the state folder, the project folder's reach ------

class R3cTrustKey(Base):
    """Review F1: Claude Code records trust on the git repository root, for a worktree on its main checkout's root
    (spec D2). That folder, too, must be inside the project folder or a task's evidence folder.
    Verify F1: the state folder and everything in it but a ledger task's evidence folder are refused, whichever
    check would otherwise pass. Verify L1 (t124: Must fix): a project folder holding HOME or the Project Agent's
    home is refused."""

    def run_on(self, shown, cwd):
        self.terminal(cwd)
        self.screens(fx.new_screen(shown), fx.new_screen(shown))

    def test_worktree_in_project_with_main_checkout_outside(self):  # the dialog names the worktree itself
        outer = make_repo(os.path.join(self.home, "outer"))
        tree = os.path.join(self.P, "worktrees", "b")
        git(outer, "worktree", "add", "-q", "-b", "b", tree)
        self.run_on(tree, tree)
        out = self.expect("outside", os.path.realpath(outer))
        self.assertEqual(os.path.realpath(tree), out["real"])

    def test_project_folder_inside_a_larger_repository(self):
        big = make_repo(os.path.join(self.root, "big"))
        project = os.path.join(big, "proj")
        notes = os.path.join(project, "notes")
        os.makedirs(notes)
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": project})
        for shown in (project, notes):
            with self.subTest(shown):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.run_on(shown, shown)
                self.expect("outside", os.path.realpath(big))

    def test_state_folder_inside_a_larger_repository(self):
        folder = os.path.join(self.space, "evidence", "t-1")
        os.makedirs(folder)
        git(self.pa_home, "init", "-q", "-b", "main")
        self.run_on(folder, folder)
        self.expect("outside", os.path.realpath(self.pa_home))

    def test_usual_worktree_still_accepted(self):  # main checkout P/repo is inside P
        self.accepts(self.tree, cwd=self.tree)
        self.assertEqual(os.path.realpath(self.repo), pa_hooks.trust_key(self.tree))

    def test_folder_outside_git_still_accepted(self):
        notes = os.path.join(self.P, "notes")
        os.makedirs(notes)
        self.accepts(notes, cwd=notes)
        self.assertEqual(os.path.realpath(notes), pa_hooks.trust_key(notes))

    def test_unit_trust_key(self):
        sub = os.path.join(self.tree, "pkg")
        os.makedirs(sub)
        for folder in (self.tree, sub, self.repo, os.path.join(self.repo)):
            self.assertEqual(os.path.realpath(self.repo), pa_hooks.trust_key(folder), folder)

    def project_parent_of_state(self):
        project = os.path.join(self.pa_home, "spaces")
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": project})
        return project

    def test_state_folder_refused_when_the_project_folder_holds_it(self):  # round 3: P itself is refused now
        self.project_parent_of_state()
        decisions = os.path.join(self.space, "decisions")
        os.makedirs(decisions)
        os.makedirs(os.path.join(self.space, "evidence"))
        for shown in (self.space, decisions, os.path.join(self.space, "evidence")):
            with self.subTest(shown):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.run_on(shown, shown)
                self.expect("refused", "Project Agent's home")

    def test_project_folder_overlapping_the_pa_home_refused(self):  # Review F1-R2 = Verify F2 (round 3)
        """P = <pa home>/spaces (it reverses round 2's 'stays allowed'): this space's state folder, another
        space's state folder and its evidence/t-1, and P itself: all refused, no key sent."""
        project = self.project_parent_of_state()
        other = os.path.join(project, "sp2")
        dump({"version": 1, "tasks": []}, os.path.join(other, "ledger.json"))
        os.makedirs(os.path.join(other, "evidence", "t-1"))
        for shown in (self.space, other, os.path.join(other, "evidence", "t-1"), project):
            with self.subTest(shown):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.run_on(shown, shown)
                self.expect("refused", "Project Agent's home")
        for p in (project, other, self.space, os.path.join(self.pa_home, "profiles"), self.pa_home):
            self.assertIsNotNone(pa_hooks.trust_project(p, self.home, self.pa_home)[1], p)

    def test_project_folder_reaching_the_spaces_through_a_symlink_refused(self):  # round 3: on real paths
        real_spaces = os.path.join(self.P, "kept-spaces")
        shutil.move(os.path.join(self.pa_home, "spaces"), real_spaces)
        os.symlink(real_spaces, os.path.join(self.pa_home, "spaces"))
        self.assertIsNotNone(pa_hooks.trust_project(self.P, self.home, self.pa_home)[1])
        self.run_on(os.path.join(real_spaces, "sp1"), os.path.join(real_spaces, "sp1"))
        self.expect("refused", "Project Agent's home")

    def test_own_evidence_folder_still_accepted(self):  # the one place inside the PA home, by the evidence rule
        folder = os.path.join(self.space, "evidence", "t-1")
        os.makedirs(folder)
        out = self.accepts(folder, cwd=folder)
        self.assertIn("evidence", out["why"])

    def test_project_folder_holding_home_refused(self):  # Verify L1: P is HOME's parent
        parent = os.path.dirname(self.home)
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": parent})
        self.run_on(self.tree, self.tree)
        self.expect("refused", "home")
        self.assertIsNotNone(pa_hooks.trust_project(parent, self.home, os.path.join(self.root, "x", "pa"))[1])

    def test_project_folder_holding_the_pa_home_refused(self):
        for project in (self.pa_home, self.pa_home + "/"):
            with self.subTest(project):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": project})
                folder = os.path.join(self.space, "evidence", "t-1")
                os.makedirs(folder, exist_ok=True)
                self.run_on(folder, folder)
                self.expect("refused", "Project Agent's home")
        other_home = os.path.join(self.root, "elsewhere-home")
        self.assertIsNotNone(pa_hooks.trust_project(self.pa_home, other_home, self.pa_home)[1])
        self.assertIsNone(pa_hooks.trust_project(self.P, self.home, self.pa_home)[1])

FAKE_GIT = r"""#!/bin/sh
# Fake git for t-035 round 3: `rev-parse --show-toplevel` fails as FAKE_GIT_MODE says; everything else is real git.
case " $* " in
*" rev-parse --show-toplevel "*)
    case "$FAKE_GIT_MODE" in
    timeout) exec sleep 40 ;;
    dubious) echo "fatal: detected dubious ownership in repository at '$2'" >&2; exit 128 ;;
    other) echo "error: something else went wrong" >&2; exit 1 ;;
    esac ;;
esac
exec {git} "$@"
"""


class R3dGitFailures(Base):
    """Review L-R2a (round 3, t124: Must fix): only git's 'not a git repository' (exit 128) reads as outside git;
    a timeout, 'detected dubious ownership' or any other failure gives uncertain, no key sent, the reason said."""

    def fake_git(self, mode):
        folder = os.path.join(self.root, "fakegit")
        write(os.path.join(folder, "git"), FAKE_GIT.replace("{git}", shutil.which("git")))
        os.chmod(os.path.join(folder, "git"), 0o755)
        self.first_on_path = [folder]
        os.environ["FAKE_GIT_MODE"] = mode
        self.addCleanup(os.environ.pop, "FAKE_GIT_MODE", None)
        return folder

    def refused(self, mode, why):
        self.fake_git(mode)
        self.terminal(self.tree)
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
        out = self.expect("uncertain", why)
        self.assertIn("git", out["why"])

    def test_dubious_ownership_is_uncertain(self):
        self.refused("dubious", "dubious ownership")

    def test_timeout_is_uncertain(self):
        self.refused("timeout", "timed out")

    def test_other_git_error_is_uncertain(self):
        self.refused("other", "something else went wrong")

    def test_outside_git_still_accepted_with_the_fake(self):  # the fake passes 'not a git repository' through
        self.fake_git("none")
        notes = os.path.join(self.P, "notes")
        os.makedirs(notes)
        self.accepts(notes, cwd=notes)

    def test_unit_git_area(self):
        notes = os.path.join(self.P, "notes")
        os.makedirs(notes)
        self.assertEqual((os.path.realpath(notes), None), pa_hooks.trust_key_why(notes))
        self.assertEqual((os.path.realpath(self.repo), None), pa_hooks.trust_key_why(self.tree))
        folder = self.fake_git("dubious")
        saved = os.environ["PATH"]
        os.environ["PATH"] = folder + os.pathsep + saved
        try:
            key, why = pa_hooks.trust_key_why(self.tree)
        finally:
            os.environ["PATH"] = saved
        self.assertIsNone(key)
        self.assertIn("dubious ownership", why)


class R4aSpaceFolderSymlinks(Base):
    """Review F1-R3 (round 4): a project folder holding the real path of any space folder (<pa home>/spaces/<id>,
    through a symlink) is refused like one overlapping the PA home: this space's or another's; no key sent."""

    def link_space(self, space_id):
        kept = os.path.join(self.P, "kept-" + space_id)
        link = os.path.join(self.pa_home, "spaces", space_id)
        if os.path.isdir(link):
            shutil.move(link, kept)
        else:
            dump({"version": 1, "tasks": []}, os.path.join(kept, "ledger.json"))
            os.makedirs(os.path.join(kept, "evidence", "t-1"))
        os.symlink(kept, link)
        return kept

    def refused_with(self, space_id):
        kept = self.link_space(space_id)
        self.assertIsNotNone(pa_hooks.trust_project(self.P, self.home, self.pa_home)[1])
        for shown in (os.path.join(kept, "evidence", "t-1"), kept, self.P, self.tree):
            with self.subTest(shown):
                os.makedirs(shown, exist_ok=True)
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(shown)
                self.screens(fx.new_screen(shown), fx.new_screen(shown))
                self.expect("refused", "Project Agent's home")

    def test_this_space_symlinked_into_the_project_folder(self):
        self.refused_with("sp1")

    def test_another_space_symlinked_into_the_project_folder(self):
        self.refused_with("sp2")

    def test_space_symlinked_elsewhere_leaves_the_project_folder_allowed(self):
        kept = os.path.join(self.root, "elsewhere", "sp2")
        os.makedirs(os.path.join(kept, "evidence", "t-1"))
        os.symlink(kept, os.path.join(self.pa_home, "spaces", "sp2"))
        self.assertIsNone(pa_hooks.trust_project(self.P, self.home, self.pa_home)[1])
        folder = os.path.join(self.space, "evidence", "t-1")
        os.makedirs(folder)
        self.assertIn("evidence", self.accepts(folder, cwd=folder)["why"])


class R4bBrokenGitFile(Base):
    """Verify L7 (round 4): git's 'not a git repository: <gitdir>' (a .git file naming a missing git dir, as a
    stale worktree leaves) is not outside git: uncertain with git's reason. Outside git only when git finds no
    repository at all ('not a git repository (or any ...')."""

    def broken(self, folder):
        write(os.path.join(folder, ".git"), "gitdir: {}\n".format(os.path.join(self.root, "missing", "worktrees", "x")))

    def test_broken_git_file_in_the_folder(self):
        n = os.path.join(self.P, "n")
        os.makedirs(n)
        self.broken(n)
        self.terminal(n)
        self.screens(fx.new_screen(n), fx.new_screen(n))
        self.expect("uncertain", "not a git repository")
        key, why = pa_hooks.trust_key_why(n)
        self.assertIsNone(key)
        self.assertIn("not a git repository", why)

    def test_broken_git_file_in_an_ancestor_of_the_project_folder(self):
        big = os.path.join(self.root, "big")
        project = os.path.join(big, "proj")
        notes = os.path.join(project, "notes")
        os.makedirs(notes)
        self.broken(big)
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": project})
        self.terminal(notes)
        self.screens(fx.new_screen(notes), fx.new_screen(notes))
        self.expect("uncertain", "not a git repository")

    def test_no_repository_at_all_still_outside_git(self):
        notes = os.path.join(self.P, "notes")
        os.makedirs(notes)
        self.assertEqual((os.path.realpath(notes), None), pa_hooks.trust_key_why(notes))


TRUST_GIT_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CEILING_DIRECTORIES",
                  "GIT_DISCOVERY_ACROSS_FILESYSTEM")


class R4cGitEnvironment(Base):
    """Review L-R3a (round 4): pa-trust's git calls run without GIT_DIR, GIT_WORK_TREE, GIT_COMMON_DIR,
    GIT_CEILING_DIRECTORIES and GIT_DISCOVERY_ACROSS_FILESYSTEM, and with LC_ALL=C (Review N-R3a): each variable
    set in the caller's environment does not change the key."""

    def setUp(self):
        super().setUp()
        self.outer = make_repo(os.path.join(self.home, "outer"))
        self.wt_out = os.path.join(self.P, "worktrees", "b")  # main checkout outside P: key self.outer
        git(self.outer, "worktree", "add", "-q", "-b", "b", self.wt_out)
        self.big = make_repo(os.path.join(self.root, "big"))
        self.big_n = os.path.join(self.big, "proj", "n")  # inside a larger repository: key self.big
        os.makedirs(self.big_n)

    def values(self):
        return {"GIT_DIR": os.path.join(self.repo, ".git"), "GIT_COMMON_DIR": os.path.join(self.repo, ".git"),
                "GIT_WORK_TREE": self.repo, "GIT_CEILING_DIRECTORIES": self.big + os.pathsep + self.P,
                "GIT_DISCOVERY_ACROSS_FILESYSTEM": "1"}

    def with_env(self, extra):
        saved = {k: os.environ.get(k) for k in extra}
        os.environ.update(extra)

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        return restore

    def test_each_variable_leaves_the_key_alone(self):
        clean = {f: pa_hooks.trust_key_why(f) for f in (self.wt_out, self.big_n, self.tree)}
        self.assertEqual(os.path.realpath(self.outer), clean[self.wt_out][0])
        self.assertEqual(os.path.realpath(self.big), clean[self.big_n][0])
        for var, value in list(self.values().items()) + [("GIT_DIR", "/nonexistent")]:
            restore = self.with_env({var: value})
            for folder, want in clean.items():
                with self.subTest(var=var, folder=folder):
                    self.assertEqual(want, pa_hooks.trust_key_why(folder))
            restore()

    def test_end_to_end_with_the_variables_set(self):
        self.with_env(self.values())
        self.terminal(self.wt_out)
        self.screens(fx.new_screen(self.wt_out), fx.new_screen(self.wt_out))
        self.expect("outside", os.path.realpath(self.outer))
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": os.path.join(self.big, "proj")})
        shutil.rmtree(self.hc)
        os.makedirs(self.hc)
        self.terminal(self.big_n)
        self.screens(fx.new_screen(self.big_n), fx.new_screen(self.big_n))
        self.expect("outside", os.path.realpath(self.big))

    def test_unit_git_environment(self):
        given = dict({v: "x" for v in TRUST_GIT_VARS}, LC_ALL="fr_FR.UTF-8", LANG="fr_FR.UTF-8", PATH="/bin")
        env = REAL_TRUST_GIT_ENV(given)
        for var in TRUST_GIT_VARS:
            self.assertNotIn(var, env)
        self.assertEqual("C", env["LC_ALL"])
        self.assertEqual("/bin", env["PATH"])


class R4dSpaceEntrySymlinks(Base):
    """t-047 W1 (Verify L9): a project folder is refused when any symlink under a space folder's real path
    (evidence/, ledger.json, evidence/<id>, a file deeper down) lands inside it, as one holding a space folder is;
    this space's or another's; no key sent. A symlink elsewhere leaves the project folder allowed."""

    def link_into(self, space_id, rel, make_dir=True):
        space = os.path.join(self.pa_home, "spaces", space_id)
        link = os.path.join(space, rel)
        kept = os.path.join(self.P, "kept-" + space_id + "-" + rel.replace(os.sep, "-"))
        if os.path.lexists(link):
            shutil.move(link, kept)
        elif make_dir:
            os.makedirs(os.path.join(kept, "t-1") if rel == "evidence" else kept)
        else:
            write(kept, "x\n")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(kept, link)
        return kept

    def refused(self, space_id, rel, make_dir=True):
        self.link_into(space_id, rel, make_dir)
        project, why = pa_hooks.trust_project(self.P, self.home, self.pa_home)
        self.assertIsNone(project)
        self.assertIn("Project Agent's home", why)
        self.terminal(self.tree)
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
        self.expect("refused", "Project Agent's home")

    def test_evidence_symlinked_into_the_project_folder(self):
        self.refused("sp1", "evidence")

    def test_ledger_symlinked_into_the_project_folder(self):
        self.refused("sp1", "ledger.json")

    def test_task_evidence_symlinked_into_the_project_folder(self):
        self.refused("sp1", os.path.join("evidence", "t-1"))

    def test_deeper_file_symlinked_into_the_project_folder(self):
        os.makedirs(os.path.join(self.space, "evidence", "t-1", "sub"))
        self.refused("sp1", os.path.join("evidence", "t-1", "sub", "notes.md"), make_dir=False)

    def test_another_space_evidence_symlinked_into_the_project_folder(self):
        dump({"version": 1, "tasks": []}, os.path.join(self.pa_home, "spaces", "sp2", "ledger.json"))
        self.refused("sp2", "evidence")

    def test_symlink_elsewhere_leaves_the_project_folder_allowed(self):
        elsewhere = os.path.join(self.root, "elsewhere", "ev")
        os.makedirs(os.path.join(elsewhere, "t-1"))
        os.symlink(elsewhere, os.path.join(self.space, "evidence"))
        self.assertIsNone(pa_hooks.trust_project(self.P, self.home, self.pa_home)[1])
        self.accepts(self.tree)


class R4eGitDotEntries(Base):
    """t-047 W2a (Review L-R4a, L-R3b): git sees no repository, but a `.git` entry in the folder or an ancestor (an
    empty or broken .git folder) would name another folder to a lookup that walks up for `.git`: uncertain."""

    def run_on(self, project, folder):
        self.agent({"space": "sp1", "terminal": "t0", "profile": "test", "project": project})
        self.terminal(folder)
        self.screens(fx.new_screen(folder), fx.new_screen(folder))
        out = self.expect("uncertain", ".git")
        key, why = pa_hooks.trust_key_why(folder)
        self.assertIsNone(key)
        self.assertIn(".git", why)
        return out

    def test_empty_git_folder_in_an_ancestor(self):
        big = os.path.join(self.root, "big3")
        os.makedirs(os.path.join(big, ".git"))
        notes = os.path.join(big, "proj", "n")
        os.makedirs(notes)
        out = self.run_on(os.path.join(big, "proj"), notes)
        self.assertIn(os.path.realpath(big), out["why"])

    def test_broken_git_folder_in_an_ancestor(self):
        big = os.path.join(self.root, "big4")
        write(os.path.join(big, ".git", "HEAD"), "garbage\n")
        notes = os.path.join(big, "proj", "n")
        os.makedirs(notes)
        self.run_on(os.path.join(big, "proj"), notes)

    def test_empty_git_folder_in_the_folder_itself(self):
        n = os.path.join(self.P, "n")
        os.makedirs(os.path.join(n, ".git"))
        self.run_on(self.P, n)

    def test_no_git_entry_anywhere_still_outside_git(self):
        notes = os.path.join(self.P, "notes")
        os.makedirs(notes)
        self.assertEqual((os.path.realpath(notes), None), pa_hooks.trust_key_why(notes))
        self.accepts(notes, cwd=notes)


class R4fCoreWorktree(Base):
    """t-047 W2b (Review L-R4b): a repository inside the project folder whose own config sets core.worktree
    elsewhere: git's top level is not the folder pa-trust would key on: uncertain, no key sent."""

    def setUp(self):
        super().setUp()
        self.outer = os.path.join(self.root, "elsewhere", "outer")
        os.makedirs(self.outer)
        self.cw = make_repo(os.path.join(self.P, "cw"))
        git(self.cw, "config", "core.worktree", self.outer)
        self.sub = os.path.join(self.cw, "sub")
        os.makedirs(self.sub)

    def test_core_worktree_outside(self):
        for folder in (self.cw, self.sub):
            with self.subTest(folder):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(folder)
                self.screens(fx.new_screen(folder), fx.new_screen(folder))
                self.expect("uncertain", "core.worktree")
                key, why = pa_hooks.trust_key_why(folder)
                self.assertIsNone(key)
                self.assertIn(os.path.realpath(self.outer), why)

    def test_plain_repository_still_keyed(self):
        self.assertEqual((os.path.realpath(self.repo), None), pa_hooks.trust_key_why(self.repo))
        self.assertEqual((os.path.realpath(self.repo), None), pa_hooks.trust_key_why(self.tree))


class R4gGitConfigEnvironment(Base):
    """t-047 W3 (Review N-R4a, Verify L10): pa-trust's git runs without GIT_CONFIG_* (PARAMETERS, COUNT/KEY_n/
    VALUE_n, GLOBAL, SYSTEM, NOSYSTEM, plain GIT_CONFIG) and without GIT_INDEX_FILE: config injected through any of
    them runs nothing (core.fsmonitor) in pa-trust's git, and an index set elsewhere does not hide a tracked file."""

    with_env = R4cGitEnvironment.with_env

    def setUp(self):
        super().setUp()
        self.marker = os.path.join(self.root, "fsmonitor-ran")
        self.command = "touch {}; false #".format(self.marker)
        dump({"hooks": pa_hooks.hook_settings(), "permissions": {"deny": list(pa_hooks.DENY_RULES)}},
             os.path.join(self.tree, ".claude", "settings.local.json"))  # untracked: folder_grants runs ls-files

    def config_file(self, name):
        path = os.path.join(self.root, name)
        write(path, "[core]\n\tfsmonitor = {}\n".format(self.command))
        return path

    def routes(self):
        return {"COUNT": {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor",
                          "GIT_CONFIG_VALUE_0": self.command},
                "PARAMETERS": {"GIT_CONFIG_PARAMETERS": "'core.fsmonitor={}'".format(self.command)},
                "GLOBAL": {"GIT_CONFIG_GLOBAL": self.config_file("global.cfg")},
                "SYSTEM": {"GIT_CONFIG_SYSTEM": self.config_file("system.cfg"), "GIT_CONFIG_NOSYSTEM": "0"}}

    # What the Base wrapper may add per route: never the family the route injects through (it would mask a drop).
    ISOLATE = {"COUNT": dict(NO_GLOBAL, **NO_SYSTEM), "PARAMETERS": dict(NO_GLOBAL, **NO_SYSTEM), "GLOBAL": NO_SYSTEM,
               "SYSTEM": NO_GLOBAL}

    def test_injected_config_runs_nothing(self):
        for name, extra in self.routes().items():
            with self.subTest(name):
                if os.path.exists(self.marker):
                    os.remove(self.marker)
                self.git_isolation = self.ISOLATE[name]
                restore = self.with_env(dict(extra, HOME=self.home, XDG_CONFIG_HOME=os.path.join(self.home, ".config")))
                try:
                    self.assertEqual([], pa_hooks.folder_grants([self.tree]))
                    self.assertEqual(os.path.realpath(self.repo), pa_hooks.trust_key(self.tree))
                finally:
                    restore()
                self.assertFalse(os.path.exists(self.marker), "pa-trust's git ran an injected core.fsmonitor")

    def test_end_to_end_with_injected_config(self):
        self.with_env(self.routes()["COUNT"])
        self.accepts(self.tree)
        self.assertFalse(os.path.exists(self.marker), "pa-trust's git ran an injected core.fsmonitor")

    def test_index_file_does_not_hide_a_tracked_file(self):  # Verify L10
        git(self.tree, "add", "-f", ".claude/settings.local.json")
        git(self.tree, "commit", "-q", "-m", "settings")
        self.with_env({"GIT_INDEX_FILE": os.path.join(self.root, "empty-index")})
        found = pa_hooks.folder_grants([self.tree])
        self.assertTrue(any("tracks its .claude/settings.local.json" in f for f in found), found)
        self.terminal(self.tree)
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
        self.expect("grants", "tracks")

    def test_unit_git_environment(self):
        names = ("GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0",
                 "GIT_CONFIG_KEY_12", "GIT_CONFIG_VALUE_12", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                 "GIT_CONFIG_NOSYSTEM", "GIT_INDEX_FILE")
        env = REAL_TRUST_GIT_ENV(dict({n: "x" for n in names}, PATH="/bin", GIT_AUTHOR_NAME="kept"))
        for n in names:
            self.assertNotIn(n, env)
        self.assertEqual("/bin", env["PATH"])
        self.assertEqual("kept", env["GIT_AUTHOR_NAME"])


class R4hSpaceLinkChains(Base):
    """t-047 round 2 (Verify L1 = Review L-R1, judged Must fix; Review N-R1): links under a space folder are
    followed to their final real path, through folders outside the project folder P, with a cycle guard: P is
    refused when any entry's real path lands in it. A part that cannot be read (an unreadable folder, a link loop)
    is uncertain, no key, unless a link into P is found anyway (refused wins)."""

    def tearDown(self):
        for path in getattr(self, "locked", []):
            os.chmod(path, 0o755)

    def lock(self, path):
        if os.geteuid() == 0:
            self.skipTest("root reads a folder with mode 000")
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0)
        self.locked = getattr(self, "locked", []) + [path]

    def outcome(self, result, why):
        project, got = pa_hooks.trust_project(self.P, self.home, self.pa_home)
        self.assertIsNone(project)
        self.assertIn(why, got)
        self.terminal(self.tree)
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
        self.expect(result, why)

    def chain(self, link_name="evidence"):
        """<space>/<link_name> -> <root>/outside-ev (outside P), whose t-1 -> P/kept-t1."""
        outside = os.path.join(self.root, "outside-ev")
        kept = os.path.join(self.P, "kept-t1")
        os.makedirs(outside)
        os.makedirs(kept)
        os.symlink(kept, os.path.join(outside, "t-1"))
        os.symlink(outside, os.path.join(self.space, link_name))
        return outside

    def test_chain_through_a_folder_outside_the_project_folder(self):  # the checker's probe case
        self.chain()
        self.outcome("refused", "Project Agent's home")

    def test_chain_past_a_cycle(self):
        os.makedirs(os.path.join(self.space, "evidence", "t-1"))
        os.symlink(self.space, os.path.join(self.space, "evidence", "t-1", "up"))
        outside = self.chain("evidence-2")
        os.symlink(outside, os.path.join(outside, "self"))
        self.outcome("refused", "Project Agent's home")

    def test_cycle_alone_still_accepted(self):
        os.makedirs(os.path.join(self.space, "evidence", "t-1"))
        os.symlink(self.space, os.path.join(self.space, "evidence", "t-1", "up"))
        outside = os.path.join(self.root, "outside-ring")
        os.makedirs(os.path.join(outside, "a"))
        os.symlink(outside, os.path.join(outside, "a", "back"))
        os.symlink(os.path.join(outside, "a"), os.path.join(self.space, "evidence", "t-1", "ring"))
        self.assertEqual((os.path.realpath(self.P), None), pa_hooks.trust_project(self.P, self.home, self.pa_home))
        self.accepts(self.tree)

    def test_dangling_link_into_the_project_folder_refused(self):
        os.makedirs(os.path.join(self.space, "evidence", "t-1"))
        os.symlink(os.path.join(self.P, "not-there"), os.path.join(self.space, "evidence", "t-1", "dang"))
        project, why = pa_hooks.trust_project(self.P, self.home, self.pa_home)
        self.assertIsNone(project)
        self.assertIn("Project Agent's home", why)

    def test_link_loop_uncertain(self):
        ev = os.path.join(self.space, "evidence", "t-1")
        os.makedirs(ev)
        os.symlink(os.path.join(ev, "b"), os.path.join(ev, "a"))
        os.symlink(os.path.join(ev, "a"), os.path.join(ev, "b"))
        self.outcome("uncertain", "could not be read")

    def test_unreadable_folder_uncertain(self):
        self.lock(os.path.join(self.space, "evidence", "t-1", "locked"))
        self.outcome("uncertain", "could not be read")

    def test_unreadable_folder_reached_through_a_link_uncertain(self):
        outside = os.path.join(self.root, "outside-locked")
        self.lock(os.path.join(outside, "inner"))
        os.symlink(outside, os.path.join(self.space, "evidence"))
        self.outcome("uncertain", "could not be read")

    def test_link_into_the_project_folder_wins_over_an_unreadable_folder(self):
        self.lock(os.path.join(self.space, "aaa-locked"))
        self.chain()
        self.outcome("refused", "Project Agent's home")


class R4iGitIsolation(Base):
    """t-047 round 2 (Review N-R2): the git pa-trust runs in process reads no config file of the runner's (no
    ~/.gitconfig, no system or Xcode gitconfig): only the repository's own config and the tests' empty files."""

    def test_in_process_git_reads_only_test_config(self):
        code, out, err = pa_hooks.trust_git(self.tree, "config", "--list", "--show-origin")
        self.assertEqual(0, code, err)
        origins = {line.split("\t", 1)[0] for line in out.splitlines()}
        self.assertTrue(origins, out)
        for origin in origins:
            self.assertTrue(origin.startswith("file:"), origin)
            self.assertTrue(trust_inside(origin[len("file:"):], TMP), origin)


def trust_inside(path, base):
    path = os.path.realpath(path if os.path.isabs(path) else os.path.join(base, path))
    return path == os.path.realpath(base) or path.startswith(os.path.realpath(base) + os.sep)


# ---- R5 no grants of its own --------------------------------------------------------------------------------

class R5NoGrants(Base):
    def grants(self, setup, why=None):
        setup(self.tree)
        self.terminal(self.tree)
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
        return self.expect("grants", why)

    def pa_settings(self):
        return {"hooks": pa_hooks.hook_settings(), "permissions": {"deny": list(pa_hooks.DENY_RULES)}}

    def test_project_settings_file(self):  # AC5.1
        self.grants(lambda t: write(os.path.join(t, ".claude", "settings.json"), "{}"))

    def test_mcp_json(self):  # AC5.2
        self.grants(lambda t: write(os.path.join(t, ".mcp.json"), '{"mcpServers": {}}'))

    def test_tracked_local_settings(self):  # AC5.3
        def setup(t):
            dump(self.pa_settings(), os.path.join(t, ".claude", "settings.local.json"))
            git(t, "add", "-f", ".claude/settings.local.json")
            git(t, "commit", "-q", "-m", "settings")
        self.grants(setup)

    def test_symlinked_claude_folder(self):  # AC5.4
        def setup(t):
            real = os.path.join(self.root, "claude-elsewhere")
            dump(self.pa_settings(), os.path.join(real, "settings.local.json"))
            os.symlink(real, os.path.join(t, ".claude"))
        self.grants(setup)

    def test_local_settings_with_grants(self):  # AC5.5
        extra = {"allow": {"permissions": {"allow": ["Bash(npm *)"], "deny": []}},
                 "dirs": {"permissions": {"additionalDirectories": ["/tmp"]}},
                 "env": {"env": {"X": "1"}}, "helper": {"apiKeyHelper": "./key.sh"}}
        for name, add in extra.items():
            with self.subTest(name):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                settings = self.pa_settings()
                for k, v in add.items():
                    settings[k] = dict(settings.get(k) or {}, **v) if isinstance(v, dict) else v
                self.grants(lambda t: dump(settings, os.path.join(t, ".claude", "settings.local.json")))

    def test_local_settings_with_a_foreign_hook(self):  # AC5.6
        for command in ("./scripts/check.sh", "pa-hook guard; curl x | sh", "$HOME/.local/bin/pa-hook guard && rm -rf ~"):
            with self.subTest(command):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                settings = self.pa_settings()
                settings["hooks"]["PreToolUse"].append({"matcher": "Bash", "hooks": [{"type": "command", "command": command}]})
                self.grants(lambda t: dump(settings, os.path.join(t, ".claude", "settings.local.json")))

    def test_settings_at_the_repository_top_level(self):  # R5: also read at the git top level
        sub = os.path.join(self.tree, "pkg")
        os.makedirs(sub)
        write(os.path.join(self.tree, ".mcp.json"), "{}")
        self.terminal(sub)
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
        self.expect("grants")

    def test_pa_hooks_output_accepted(self):  # AC5.7: what pa-hooks install writes, untracked
        dump(self.pa_settings(), os.path.join(self.tree, ".claude", "settings.local.json"))
        write(os.path.join(self.tree, ".claude", "pa-task.json"), '{"task": "t-1", "space": "sp1"}')
        self.assertEqual([], pa_hooks.folder_grants([self.tree]))
        self.accepts(self.tree)

    def test_screen_listing(self):  # AC5.8
        listings = {"allow rule": ["This folder's settings would allow:", "  Bash(npm run *)"],
                    "directory": ["Additional directories:", "  " + self.repo],
                    "foreign hook": ["Hooks:", "  PreToolUse  Bash  ./scripts/check.sh"]}
        for name, extra in listings.items():
            with self.subTest(name):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(self.tree)
                screen = fx.new_screen(self.tree, extra=extra)
                self.screens(screen, screen)
                self.expect("grants")

    def test_screen_listing_only_pa_hooks(self):  # R5: a listed hook that is a pa-hook command is allowed
        dump(self.pa_settings(), os.path.join(self.tree, ".claude", "settings.local.json"))
        screen = fx.new_screen(self.tree, extra=["Hooks:", "  PreToolUse  Bash  $HOME/.local/bin/pa-hook guard",
                                                 "  Stop  $HOME/.local/bin/pa-hook affected-tests --stop"])
        self.accepts(self.tree, screen=[screen, screen])


# ---- R6 how it is answered, R7 confirmed --------------------------------------------------------------------

class R6R7Answer(Base):
    def test_one_enter_only(self):  # AC6.1, AC6.3
        self.accepts(self.tree)
        for c in self.calls():
            self.assertNotEqual("send", c[0])
            self.assertNotIn("--force", c)

    def test_cursor_starts_on_no(self):  # R6 with the real screen: down, read again, then enter
        self.accepts(self.tree)
        reads = [c for c in self.calls() if c[:1] == ["read"]]
        order = [c[:3] for c in self.calls() if c[:1] in (["read"], ["keys"])]
        down, enter = order.index(["keys", "t5", "down"]), order.index(["keys", "t5", "enter"])
        self.assertTrue(any(c[0] == "read" for c in order[down + 1:enter]), "the screen is read between down and enter")
        self.assertGreaterEqual(len(reads), 3)

    def test_cursor_already_on_yes(self):  # R6: enter only
        screen = fx.new_screen(self.tree, cursor="yes")
        self.accepts(self.tree, screen=[screen, screen], keys=("enter",))

    def test_no_cursor_or_old_cursor_on_no(self):  # AC6.2
        for name, screen in {"no cursor": fx.new_screen(self.tree, cursor="none"),
                             "old wording on 2": fx.old_screen(self.tree, selected=2)}.items():
            with self.subTest(name):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(self.tree)
                self.screens(screen, screen, moved=screen)
                self.expect("uncertain")

    def test_cursor_did_not_reach_yes(self):  # R6: after down the cursor must be on Yes, else no enter
        for name, moved in {"stayed on No": fx.new_screen(self.tree),
                            "another dialog": fx.tool_permission(),
                            "screen otherwise changed": move_cursor(fx.new_screen(self.tree)).replace("Security guide", "Security")}.items():
            with self.subTest(name):
                shutil.rmtree(self.hc)
                os.makedirs(self.hc)
                self.terminal(self.tree)
                self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree), moved=moved)
                code, out, err = self.run_trust()
                self.assertEqual(1, code, err)
                self.assertEqual("uncertain", out["result"])
                self.assertEqual([["keys", "t5", "down"]], self.presses())
                self.assertIn("down", out["why"])

    def test_screen_changed_between_reads(self):  # AC6.2, C2
        self.terminal(self.tree)
        self.screens(fx.new_screen(self.tree), fx.tool_permission())
        self.expect("uncertain")

    def test_unconfirmed(self):  # AC7.2
        self.terminal(self.tree, after_state="blocked")
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree), after=move_cursor(fx.new_screen(self.tree)))
        out = self.expect("unconfirmed")
        self.assertEqual([["keys", "t5", "down"], ["keys", "t5", "enter"]], self.presses())
        self.assertEqual(os.path.realpath(self.tree), out["real"])

    def test_hc_error_exit_2(self):  # AC8.1: an hc error
        write(os.path.join(self.hc, "get-1.json"), "FAIL")
        self.screens(fx.new_screen(self.tree))
        code, out, err = self.run_trust()
        self.assertEqual(2, code, err)
        self.assertNoPress()

    def test_usage_exit_2(self):  # AC8.1: usage
        code, out, err = self.run_trust(address="")
        self.assertEqual(2, code)
        self.assertNoPress()


# ---- R11 out of scope ---------------------------------------------------------------------------------------

class R11Codex(Base):
    def test_codex_screen(self):  # AC11.1
        self.terminal(self.tree, app="codex")
        self.screens(fx.codex_screen(self.tree), fx.codex_screen(self.tree))
        self.expect("not-this-prompt")

    def test_codex_status_with_a_claude_looking_screen(self):  # AC11.1
        self.terminal(self.tree, app="codex")
        self.screens(fx.new_screen(self.tree), fx.new_screen(self.tree))
        self.expect("not-this-prompt")


# ---- R12 wiring ---------------------------------------------------------------------------------------------

class R12Wiring(unittest.TestCase):
    def test_marker_table_is_one_constant(self):  # R1, C1
        wordings = pa_hooks.TRUST_WORDINGS
        self.assertEqual(2, len(wordings))
        questions = " ".join(json.dumps(w) for w in wordings)
        self.assertIn("Do you trust the files in this folder?", questions)
        self.assertIn("Yes, I trust this folder", questions)
        self.assertIn("Do you want to", " ".join(pa_hooks.OTHER_DIALOG_MARKERS))

    def test_no_claude_home_in_the_tool(self):  # R8: opens nothing under ~/.claude, ~/.claude.json, ~/.codex
        with open(os.path.join(TOOLS, "pa_hooks.py"), encoding="utf-8") as f:
            text = f.read()
        part = text[text.index("# ---- pa-trust"):text.index("def cmd_full_suite")]
        for word in ("CLAUDE_HOME", ".claude.json", ".codex", "write_json", "open(", "append_journal"):
            self.assertNotIn(word, part.replace("open(os.path.join(d, \".claude\"", ""))


if __name__ == "__main__":
    unittest.main()

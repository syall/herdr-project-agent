"""pa-sync keeps each copied file's executable bit as it is on this machine: executable here, executable there;
not executable here, not executable there, whatever its name.

Run: python3 -m unittest -v tests/test_pa_sync_modes.py
Temp homes only: HERDR_PA_HOME, HERDR_APP_HOME and CLAUDE_CONFIG_DIR point at a temp folder before pa.py is loaded.
hc is a fake on PATH: the other machine is a folder (its home), `hc file write` writes there as a new file is written
(mode 0644), and `hc exec --on m -- argv` runs argv with that folder as HOME and cwd, so the remote script pa-sync
sends really runs under sh.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TMP = tempfile.mkdtemp(prefix="sync-modes-")
os.environ["HERDR_PA_HOME"] = os.path.join(TMP, "pa")
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(TMP, "claude")
os.environ["HERDR_APP_HOME"] = os.path.join(TMP, "app")
os.environ.pop("HC_TERMINAL_ID", None)
spec = importlib.util.spec_from_file_location("pa", os.path.join(REPO, "runtime", "tools", "pa.py"))
pa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pa)
assert pa.ROOT.startswith(TMP) and pa.APP.startswith(TMP), "pa.py must use the temp homes"

FAKE_HC = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
remote = os.environ["FAKE_HC_REMOTE"]
with open(os.environ["FAKE_HC_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
a = sys.argv[1:]
if a[:2] == ["file", "write"] and a[2] == "--on" and len(a) == 5:
    path = os.path.join(remote, a[4])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:  # a new file: 0666 less the umask, as any write makes it
        f.write(sys.stdin.buffer.read())
    sys.exit(0)
if a[:1] == ["exec"] and a[1] == "--on" and a[3] == "--":
    env = dict(os.environ, HOME=remote)
    r = subprocess.run(a[4:], cwd=remote, env=env, stdin=subprocess.DEVNULL)
    sys.exit(r.returncode)
sys.stderr.write("fake hc: not handled: " + " ".join(a) + "\n")
sys.exit(2)
'''

# chmod as BSD (macOS) parses it: options up to the first word that is not one (or up to `--`), then the mode;
# every later word is a file, `--` included. Each error is logged; modes other than +x are not needed here.
BSD_CHMOD = r'''#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
while a and a[0] != "--" and a[0].startswith("-") and len(a[0]) > 1 and a[0][1] in "RHLPfhv":
    a.pop(0)
if a and a[0] == "--":
    a.pop(0)
mode, files = (a[0], a[1:]) if a else (None, [])
rc = 0
for f in files if mode == "+x" else []:
    try:
        os.chmod(f, os.stat(f).st_mode | 0o111)
    except OSError:
        rc = 1
        sys.stderr.write("chmod: {}: No such file or directory\n".format(f))
if mode != "+x" or not files:
    rc = 1
if rc:
    with open(os.environ["FAKE_CHMOD_ERRORS"], "a") as log:
        log.write(repr(sys.argv[1:]) + "\n")
sys.exit(rc)
'''

PA_STUB = "#!/bin/sh\nexit 0\n"  # tools/pa.py there: the stamp script runs it


def write(path, text, mode):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


def quiet(fn, *a):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            fn(*a)
        except SystemExit as e:
            code = e.code or 0
        except pa.Problem as e:
            print(e, file=sys.stderr)
            code = 2
    return code, out.getvalue(), err.getvalue()


def executable(path):
    return bool(os.stat(path).st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))


# Files here: (path under ~/.config/herdr-pa, mode). Names hostile to a shell or to chmod's argv.
HOSTILE = [
    "tools/it's a tool",                  # a quote and spaces
    'tools/two  "quoted" words',          # double quotes, two spaces
    "tools/$(touch PWNED)",               # command substitution
    "tools/`touch PWNED2`",               # backticks
    "tools/a;touch PWNED3",               # a command separator
    "tools/-R",                           # option-like for chmod
    "tools/--",                           # the end of options
    "profiles/test/tools/*",              # a glob
]


class SyncModes(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(pa.ROOT, ignore_errors=True)
        shutil.rmtree(pa.APP, ignore_errors=True)
        self.remote = tempfile.mkdtemp(prefix="remote-home-", dir=TMP)
        self.local_home = tempfile.mkdtemp(prefix="local-home-", dir=TMP)
        os.makedirs(os.path.join(self.local_home, ".local", "bin"))
        bin_ = tempfile.mkdtemp(prefix="bin-", dir=TMP)
        write(os.path.join(bin_, "hc"), FAKE_HC, 0o755)
        write(os.path.join(bin_, "chmod"), BSD_CHMOD, 0o755)
        self.chmod_errors = os.path.join(TMP, "chmod-errors-" + os.path.basename(self.remote))
        self.log = os.path.join(TMP, "hc-log-" + os.path.basename(self.remote))
        self.saved_env = {k: os.environ.get(k) for k in ("PATH", "FAKE_HC_REMOTE", "FAKE_HC_LOG", "FAKE_CHMOD_ERRORS")}
        os.environ["PATH"] = bin_ + os.pathsep + os.environ.get("PATH", "")
        os.environ["FAKE_HC_REMOTE"] = self.remote
        os.environ["FAKE_HC_LOG"] = self.log
        os.environ["FAKE_CHMOD_ERRORS"] = self.chmod_errors
        self.saved_home = pa.HOME
        pa.HOME = self.local_home
        write(os.path.join(pa.ROOT, "config.json"), json.dumps({"version": 1, "defaultProfile": "test"}), 0o644)
        self.files = {
            "tools/pa.py": 0o755,
            "core/hooks/a.sh": 0o755,                      # still executable, as before
            "profiles/test/tools/pa-cr-read": 0o755,       # the bug: executable, no extension
            "tools/pa-plain": 0o700,                       # executable for the user only
            "tools/lib_not_run.py": 0o644,                 # a .py that is not executable here
            "core/hooks/sourced.sh": 0o644,                # a .sh that is not executable here
            "core/orchestrator.md": 0o644,
            "profiles/test/profile.json": 0o644,
        }
        for rel, mode in self.files.items():
            write(os.path.join(pa.ROOT, rel), PA_STUB if rel == "tools/pa.py" else "#!/bin/sh\necho ran\n", mode)

    def tearDown(self):
        pa.HOME = self.saved_home
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def there(self, rel):
        return os.path.join(self.remote, ".config", "herdr-pa", rel)

    def sync(self):
        code, out, err = quiet(pa.cmd_sync, argparse.Namespace(on="m", dry_run=False))
        self.assertEqual(code, 0, out + err)
        return out

    def assert_modes(self, files):
        wrong = []
        for rel, mode in sorted(files.items()):
            want = bool(mode & 0o111)
            path = self.there(rel)
            if not os.path.isfile(path):
                wrong.append("{}: not copied".format(rel))
            elif executable(path) != want:
                wrong.append("{}: executable there {}, here {}".format(rel, executable(path), want))
        self.assertEqual(wrong, [])

    def test_extensionless_executable_arrives_executable(self):
        self.sync()
        self.assertTrue(executable(self.there("profiles/test/tools/pa-cr-read")))
        self.assertTrue(executable(self.there("tools/pa-plain")))

    def test_not_executable_here_stays_not_executable_there(self):
        self.sync()
        self.assertFalse(executable(self.there("tools/lib_not_run.py")))
        self.assertFalse(executable(self.there("core/hooks/sourced.sh")))
        self.assertFalse(executable(self.there("core/orchestrator.md")))

    def test_every_file_has_the_mode_it_has_here(self):
        self.sync()
        self.assert_modes(self.files)
        self.assertTrue(os.path.isfile(os.path.join(self.remote, ".config", "herdr-pa", "config.json")))

    def test_hostile_names_are_not_run_and_keep_their_mode(self):
        files = dict(self.files)
        for i, rel in enumerate(HOSTILE):
            files[rel] = 0o755 if i % 2 == 0 else 0o644
            write(os.path.join(pa.ROOT, rel), "#!/bin/sh\ntouch \"$HOME/RAN\"\n", files[rel])
        self.sync()
        planted = [n for n in os.listdir(self.remote) if n.startswith("PWNED") or n == "RAN"]
        planted += [n for n in os.listdir(os.path.join(self.remote, ".config", "herdr-pa")) if n.startswith("PWNED")]
        self.assertEqual(planted, [])
        self.assert_modes(files)

    def chmod_errors_logged(self):
        if not os.path.isfile(self.chmod_errors):
            return ""
        with open(self.chmod_errors) as f:
            return f.read()

    def test_chmod_argv_works_on_bsd_chmod(self):
        files = dict(self.files)
        files["tools/--"] = 0o755
        write(os.path.join(pa.ROOT, "tools/--"), "#!/bin/sh\n", 0o755)
        self.sync()
        self.assertEqual(self.chmod_errors_logged(), "")
        self.assert_modes(files)

    def test_link_names_and_targets_never_enter_the_script(self):
        local_bin = os.path.join(self.local_home, ".local", "bin")
        links = {  # name in ~/.local/bin: basename of its target under tools/
            "pa-plain": "pa-plain",
            "pa-$(touch PWNED4)": "pa-plain",
            "pa-x": "x\"$(touch PWNED5)\"",
            "pa-`touch PWNED6`": "it's `touch PWNED7`",
            "pa-a;touch PWNED8": "--",
        }
        for name, target in links.items():
            path = os.path.join(pa.ROOT, "tools", target)
            if not os.path.exists(path):
                write(path, "#!/bin/sh\n", 0o755)
            os.symlink(path, os.path.join(local_bin, name))
        self.sync()
        planted = [n for n in os.listdir(self.remote) if n.startswith("PWNED")]
        planted += [n for n in os.listdir(os.path.join(self.remote, ".config", "herdr-pa")) if n.startswith("PWNED")]
        self.assertEqual(planted, [])
        there_bin = os.path.join(self.remote, ".local", "bin")
        got = {n: os.readlink(os.path.join(there_bin, n)) for n in os.listdir(there_bin)}
        want = {n: os.path.join(self.remote, ".config", "herdr-pa", "tools", t) for n, t in links.items()}
        self.assertEqual(got, want)

    def test_symlink_takes_its_targets_mode(self):
        target_x = os.path.join(TMP, "outside-x-" + os.path.basename(self.remote))
        target_r = os.path.join(TMP, "outside-r-" + os.path.basename(self.remote))
        write(target_x, "#!/bin/sh\necho x\n", 0o755)
        write(target_r, "data\n", 0o644)
        os.symlink(target_x, os.path.join(pa.ROOT, "tools", "pa-linked"))
        os.symlink(target_r, os.path.join(pa.ROOT, "tools", "linked.py"))
        self.sync()
        for rel in ("tools/pa-linked", "tools/linked.py"):
            self.assertFalse(os.path.islink(self.there(rel)), rel + " arrives as a file")
        self.assertTrue(executable(self.there("tools/pa-linked")))
        self.assertFalse(executable(self.there("tools/linked.py")))


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

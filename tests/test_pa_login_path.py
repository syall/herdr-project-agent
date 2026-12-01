"""t-207: local test runs put the login shell's PATH ahead of the caller's (d-313 A). The login shell is always a stub
here ($SHELL set per test; test_pa_suite's TEST_ENV sets a path that does not exist for every other test), so the
developer's own dotfiles never run. hc is tests/stub-hc (test_pa_suite_remote's fixture).

  l1 (R1) pa-full-suite's run on this Mac runs the login shell's python3, not the caller's old one
  l2 (R1) pa-run --local (and pa-run with no machine) the same
  l3 (R1) a remote pa-full-suite run's integration half on this Mac the same (the remote part is not touched)
  l4 (R2) no answer (SHELL missing, not executable, exit 1, no marker, empty, marker inside a line, timeout with a
          child holding stdout) keeps the caller's PATH and says so in one line; noise and foreign markers are not read
  l5 (R3) the test-runs.jsonl line names the python3 used (path, executable, version); null without one;
          local_python3 on a remote line
  l6 (R4) `restart Herdr on <host> to refresh its PATH` when the caller's PATH lacks login entries; not otherwise
  l7 merge_path (d-314 A): the login entries the caller lacks first (login order, empty entries dropped, duplicates
     collapsed, spaces kept), then the caller's PATH as it is
  l8 a login shell that reorders entries (macOS path_helper) never reorders the caller's PATH: caller holding every
     entry -> PATH unchanged, its python3 wins, no warning; caller lacking some -> only those go in front; through
     pa-full-suite local, pa-run --local and the remote run's integration half
"""
import json
import os
import re
import socket
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_pa_run as tpr  # noqa: E402 (its fixture: only names bound here are collected)
from test_pa_suite import pa, pa_suite, write, sh  # noqa: E402

setUpModule = tpr.setUpModule
tearDownModule = tpr.tearDownModule

HOST = socket.gethostname().split(".")[0] or "this machine"
WARNING = "restart Herdr on {} to refresh its PATH".format(HOST)
NOTE = "the login shell's PATH was not read"

# A python3 stub: with no argument it prints NAME (what a suite command sees); `-c <script naming executable and
# version_info>` (pa_suite's python3 question) prints its own path and VERSION; anything else runs the real python3
# (stub-hc is a python3 script found on PATH).
PY = """#!/bin/sh
[ $# = 0 ] && {{ echo {name}; exit 0; }}
if [ "$1" = -c ]; then case "$2" in *executable*version_info*) echo "$0"; echo {version}; exit 0 ;; esac; fi
exec "{real}" "$@"
"""

RUN_ALL = """#!/bin/sh
case "${1:-}" in
  --except-integration) echo "remote part"; echo "=== parts"; echo "  unit tests: test_a: ok (3s)"; exit 0 ;;
  --only-integration) echo "local part: $(python3)"; echo "  pa-session integration (private hc core): ok (5s)"; exit 0 ;;
  *) echo "whole run: $(python3)"; exit 0 ;;
esac
"""


class Login(tpr.Run):
    machines = None  # a local pa-full-suite run; pa-run with no machine runs here too

    def setUp(self):
        super().setUp()
        self.login_bin = os.path.join(self.tmp, "login", "bin")
        self.old_bin = os.path.join(self.tmp, "old", "bin")
        self.stub_py(self.login_bin, "login-python", "3.12.9")
        self.stub_py(self.old_bin, "old-python", "3.7.16")
        self.caller_path = self.old_bin + os.pathsep + os.environ["PATH"]
        self.setenv(PATH=self.caller_path, PA_LOGIN_PATH_TIMEOUT=None)
        write(os.path.join(self.wt, "py.sh"), "echo \"ran: $(python3)\"\n")
        write(os.path.join(self.wt, "tests", "run-all.sh"), RUN_ALL)
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "login fixture")
        self.set_command("sh tests/run-all.sh")
        self.shell("PATH='{}':\"$PATH\" exec /bin/sh -c \"$2\"\n".format(self.login_bin))

    def stub_py(self, folder, name, version):
        path = os.path.join(folder, "python3")
        write(path, PY.format(name=name, version=version, real=sys.executable))
        os.chmod(path, 0o755)
        return path

    def shell(self, body, mode=0o755):
        """$SHELL: a stub login shell (its first argument must be -lc, as the probe asks)."""
        path = os.path.join(self.tmp, "shells", "shell-{}".format(len(os.listdir(self.tmp))))
        write(path, "#!/bin/sh\n[ \"$1\" = -lc ] || exit 9\n" + body)
        os.chmod(path, mode)
        self.setenv(SHELL=path)
        return path

    def full(self):
        code, out = self.main("--local", "--again")
        self.assertEqual(code, 0, out)
        return out

    def local_run(self, *flags):
        code, out = self.pa_run(*(flags + ("--", "sh", "py.sh")))
        self.assertEqual(code, 0, out)
        return out


class L1FullSuiteLocal(Login):
    def test_l1_the_login_shells_python3_runs(self):
        out = self.full()
        self.assertIn("whole run: login-python", out)
        self.assertNotIn("old-python", out)
        self.assertNotIn(NOTE, out)


class L2PaRunLocal(Login):
    def test_l2a_pa_run_local(self):
        out = self.local_run("--local")
        self.assertIn("ran: login-python", out)
        self.assertNotIn("old-python", out)

    def test_l2b_pa_run_with_no_machine_runs_here_the_same(self):
        out = self.local_run()
        self.assertIn("ran: login-python", out)


class Remote(Login):
    """A remote pa-full-suite run on box-1 (stub hc); its integration half runs on this Mac."""
    machines = [{"machine": "box-1", "cap": 1}]

    def setUp(self):
        super().setUp()
        good = os.path.join(self.tmp, "good")  # the machine's probe finds a real python3 there (t-202)
        os.makedirs(good)
        os.symlink(sys.executable, os.path.join(good, "python3"))
        stub = os.path.join(self.tmp, "hc-login")
        write(stub, "#!/bin/sh\nPATH='{}' /bin/sh -c \"$2\"\n".format(good))
        os.chmod(stub, 0o755)
        self.setenv(STUB_HC_SHELL=stub)

    def remote_text(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = re.search(r"pa-full-suite: run ([0-9a-f]{12})", out)
        self.assertTrue(run, out)
        return out, self.output(run.group(1))


class L3IntegrationHalf(Remote):
    def test_l3_the_integration_half_on_this_mac_runs_the_login_python3(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = re.search(r"pa-full-suite: run ([0-9a-f]{12})", out)
        self.assertTrue(run, out)
        text = self.output(run.group(1))
        self.assertIn("remote part", text)
        self.assertIn("local part: login-python", text)
        self.assertNotIn("old-python", text)
        row = self.run_rows()[-1]
        self.assertEqual(row["machine"], "box-1", row)
        self.assertEqual(row["local_python3"]["path"], os.path.join(self.login_bin, "python3"), row)
        self.assertEqual(row["local_python3"]["version"], "3.12.9", row)


class L4Fallback(Login):
    def cases(self):
        child = os.path.join(self.tmp, "child-started")
        return (
            ("SHELL names no file", lambda: self.setenv(SHELL=os.path.join(self.tmp, "no-such-shell"))),
            ("SHELL is not executable", lambda: self.shell("exit 0\n", mode=0o644)),
            ("exits 1", lambda: self.shell("PATH='{}':\"$PATH\" /bin/sh -c \"$2\"; exit 1\n".format(self.login_bin))),
            ("prints nothing", lambda: self.shell("exit 0\n")),
            ("no marker", lambda: self.shell("echo hello; echo '{}'\n".format(self.login_bin))),
            ("empty PATH", lambda: self.shell("PATH= /bin/sh -c \"$2\"\n")),
            ("marker printed to stderr", lambda: self.shell(
                "PATH='{}':\"$PATH\" /bin/sh -c \"$2\" >&2\n".format(self.login_bin))),
            ("marker inside a line", lambda: self.shell(
                "printf 'noise'; PATH='{}':\"$PATH\" /bin/sh -c \"$2\" | tr -d '\\n'\n".format(self.login_bin))),
            ("sleeps past the timeout, a child holding stdout", lambda: self.shell(
                "(: > '{}'; sleep 30) & PATH='{}':\"$PATH\" /bin/sh -c \"$2\"; sleep 30\n".format(child, self.login_bin))),
        )

    def test_l4a_no_answer_keeps_the_callers_path_and_says_so(self):
        self.setenv(PA_LOGIN_PATH_TIMEOUT="1")
        for name, make in self.cases():
            for how in ("full", "pa-run"):
                with self.subTest(name, how=how):
                    make()
                    began = time.time()
                    out = self.full() if how == "full" else self.local_run("--local")
                    self.assertLess(time.time() - began, 20, out)  # never hangs on the login shell
                    self.assertIn("old-python", out)
                    self.assertNotIn("login-python", out)
                    lines = [l for l in out.splitlines() if NOTE in l]
                    self.assertEqual(len(lines), 1, out)
                    self.assertIn("the run keeps this process's PATH", lines[0])
                    self.assertNotIn(WARNING, out)

    def test_l4b_noise_and_foreign_markers_are_not_read(self):
        self.shell("echo 'pa-login-path:/evil'; echo 'pa-login-path-1:/evil'; printf 'no newline'\n"
                   "PATH='{}':\"$PATH\" /bin/sh -c \"$2\"\necho 'pa-login-path-{}:/evil2'\n".format(self.login_bin,
                                                                                              os.getpid()))
        out = self.full()
        self.assertIn("whole run: login-python", out)
        self.assertNotIn(NOTE, out)
        self.assertNotIn("/evil", out)

    def test_l4c_the_probe_is_once_per_run(self):
        count = os.path.join(self.tmp, "asked")
        self.shell("echo x >> '{}'\nPATH='{}':\"$PATH\" exec /bin/sh -c \"$2\"\n".format(count, self.login_bin))
        self.full()
        self.assertEqual(len(pa.read_text(count).splitlines()), 1)
        self.local_run("--local")
        self.assertEqual(len(pa.read_text(count).splitlines()), 2)


class L5Record(Login):
    def test_l5a_the_local_suite_line_names_its_python3(self):
        self.full()
        row = self.run_rows()[-1]
        self.assertEqual(row["place"], "local", row)
        self.assertEqual(row["python3"], {"path": os.path.join(self.login_bin, "python3"),
                                          "executable": os.path.join(self.login_bin, "python3"), "version": "3.12.9"})

    def test_l5b_the_pa_run_local_line_names_its_python3(self):
        self.local_run("--local")
        row = self.run_rows()[-1]
        self.assertEqual((row["place"], row["python3"]["path"], row["python3"]["version"]),
                         ("local", os.path.join(self.login_bin, "python3"), "3.12.9"), row)

    def test_l5c_the_fallback_names_the_callers_python3(self):
        self.setenv(SHELL=os.path.join(self.tmp, "no-such-shell"))
        self.full()
        self.assertEqual(self.run_rows()[-1]["python3"]["version"], "3.7.16")

    def test_l5d_null_with_no_python3(self):
        bare = os.path.join(self.tmp, "bare")
        os.makedirs(bare)
        for tool in ("sh", "git", "printf", "tr", "cat"):
            found = [os.path.join(d, tool) for d in ("/bin", "/usr/bin") if os.path.exists(os.path.join(d, tool))]
            if found:
                os.symlink(found[0], os.path.join(bare, tool))
        self.setenv(PATH=bare + os.pathsep + tpr.tpr.BIN, SHELL=os.path.join(self.tmp, "no-such-shell"))
        self.set_command("true")
        code, out = self.main("--local", "--again")
        self.assertEqual(code, 0, out)
        row = self.run_rows()[-1]
        self.assertIn("python3", row)
        self.assertIsNone(row["python3"], row)


class L6Warning(Login):
    def test_l6a_a_caller_path_without_the_login_entries_is_named(self):
        for how in ("full", "pa-run"):
            with self.subTest(how=how):
                out = self.full() if how == "full" else self.local_run("--local")
                lines = [l for l in out.splitlines() if WARNING in l]
                self.assertEqual(len(lines), 1, out)
                self.assertIn(self.login_bin, lines[0])

    def test_l6b_no_warning_when_nothing_is_missing(self):
        self.setenv(PATH=self.login_bin + os.pathsep + self.caller_path)
        for how in ("full", "pa-run"):
            with self.subTest(how=how):
                out = self.full() if how == "full" else self.local_run("--local")
                self.assertNotIn(WARNING, out)
                self.assertNotIn(NOTE, out)
                self.assertIn("login-python", out)

    def test_l6c_the_caller_holding_every_login_entry_keeps_its_order(self):
        """d-314 A: the caller's PATH holds every login entry, old first: the caller's order stays, and no warning."""
        self.setenv(PATH=self.caller_path + os.pathsep + self.login_bin)
        self.shell("PATH='{}':\"$PATH\" exec /bin/sh -c \"$2\"\n".format(self.login_bin))
        out = self.full()
        self.assertIn("whole run: old-python", out)
        self.assertNotIn(WARNING, out)


class L7Merge(unittest.TestCase):
    def test_l7_merge_path(self):
        merged, missing = pa_suite.merge_path("/l b:/x::/l b:/y", "/x:/c:/c::/d")
        self.assertEqual(merged, "/l b:/y:/x:/c:/c::/d")  # the caller's own duplicates and empty entry stay
        self.assertEqual(missing, ["/l b", "/y"])
        self.assertEqual(pa_suite.merge_path("/a", "/a:/b"), ("/a:/b", []))
        # path_helper: the login shell holds the caller's entries in another order -> the caller's PATH, unchanged
        self.assertEqual(pa_suite.merge_path("/usr/bin:/bin:/mise", "/mise:/usr/bin:/bin"), ("/mise:/usr/bin:/bin", []))
        # some missing and the rest reordered: only the missing ones go in front, in login order
        self.assertEqual(pa_suite.merge_path("/usr/bin:/new:/bin:/mise:/n2", "/mise:/bin:/usr/bin"),
                         ("/new:/n2:/mise:/bin:/usr/bin", ["/new", "/n2"]))
        # the same folder spelled another way (trailing slash, a doubled or ./ part) is not missing
        self.assertEqual(pa_suite.merge_path("/usr/bin/:/bin/./:/mise", "/mise:/usr/bin:/bin"),
                         ("/mise:/usr/bin:/bin", []))
        self.assertEqual(pa_suite.merge_path("/new/:/new", "/a"), ("/new/:/a", ["/new/"]))
        # an empty caller PATH gets no trailing empty entry (it would mean the current folder)
        self.assertEqual(pa_suite.merge_path("/a:/b", ""), ("/a:/b", ["/a", "/b"]))


class Reorder:
    """d-314 A, the path_helper class: the login shell puts system entries ahead of entries the caller already has."""

    def reorder_setup(self):
        self.sys_bin = os.path.join(self.tmp, "sys", "bin")
        self.mise_bin = os.path.join(self.tmp, "mise", "bin")
        self.new_bin = os.path.join(self.tmp, "new", "bin")
        self.stub_py(self.sys_bin, "system-python", "3.9.6")
        self.stub_py(self.mise_bin, "mise-python", "3.12.15")
        os.makedirs(self.new_bin)
        self.rest = os.environ["PATH"]
        self.caller = os.pathsep.join([self.mise_bin, self.sys_bin, self.rest])
        self.setenv(PATH=self.caller)
        write(os.path.join(self.wt, "path.sh"), "echo \"ran: $(python3) PATH=$PATH\"\n")
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "reorder fixture")

    def reordering_shell(self, *first):
        """A login shell that puts *first (the system entries, maybe one the caller lacks) ahead of what it got."""
        self.shell("PATH='{}':\"$PATH\" exec /bin/sh -c \"$2\"\n".format(os.pathsep.join(first)))

    def holds_every_entry(self):
        self.reordering_shell(self.sys_bin, self.mise_bin)

    def lacks_some(self):
        self.reordering_shell(self.sys_bin, self.new_bin, self.mise_bin)
        return os.pathsep.join([self.new_bin, self.caller])

    def pa_run_path(self):
        code, out = self.pa_run("--local", "--", "sh", "path.sh")
        self.assertEqual(code, 0, out)
        return out


class L8Reorder(Login, Reorder):
    def setUp(self):
        super().setUp()
        self.reorder_setup()

    def test_l8a_caller_holding_every_entry_keeps_its_path_and_python3(self):
        self.holds_every_entry()
        out = self.full()
        self.assertIn("whole run: mise-python", out)
        self.assertNotIn("system-python", out)
        self.assertNotIn(WARNING, out)
        self.assertNotIn(NOTE, out)
        self.assertEqual(self.run_rows()[-1]["python3"]["version"], "3.12.15")
        out = self.pa_run_path()
        self.assertIn("ran: mise-python PATH={}\n".format(self.caller), out)
        self.assertNotIn(WARNING, out)

    def test_l8b_caller_lacking_some_gets_only_those_in_front(self):
        merged = self.lacks_some()
        for how in ("full", "pa-run"):
            with self.subTest(how=how):
                out = self.full() if how == "full" else self.pa_run_path()
                self.assertIn("mise-python", out)
                self.assertNotIn("system-python", out)
                lines = [l for l in out.splitlines() if WARNING in l]
                self.assertEqual(len(lines), 1, out)
                self.assertIn("lacks 1 login-shell entry: {})".format(self.new_bin), lines[0])
                if how == "pa-run":
                    self.assertIn("ran: mise-python PATH={}\n".format(merged), out)


class L8RemoteReorder(Remote, Reorder):
    def setUp(self):
        super().setUp()
        self.reorder_setup()

    def check(self, warned):
        out, text = self.remote_text()
        self.assertIn("local part: mise-python", text)
        self.assertNotIn("system-python", text)
        self.assertEqual(WARNING in out, warned, out)
        self.assertEqual(self.run_rows()[-1]["local_python3"]["version"], "3.12.15")

    def test_l8c_integration_half_caller_holding_every_entry(self):
        self.holds_every_entry()
        self.check(warned=False)

    def test_l8d_integration_half_caller_lacking_some(self):
        self.lacks_some()
        self.check(warned=True)


if __name__ == "__main__":
    unittest.main()

"""pa-full-suite's remote mode (t-089 J2): the full suite on a configured machine, cloud first, Mac fallback.
Nothing leaves this Mac: hc is tests/stub-hc (a machine is a temp folder), the machine names are invented
(box-1, box-2), and the temp HERDR_PA_HOME, space and worktree come from test_pa_suite's fixture.

  x0  no suiteMachines: no hc call, today's lines and record          x10 --status on the machine, --wait's exit
  x1  bad entries named, cap 1..32 (more is used as 32)              x11 combined exit, places line, record keys
  x2  probe: unreachable reasons, first reachable, none -> Mac        x12 machine lost -> 124
  x3  busy machine -> waits, then the Mac after PREFER_WAIT          x13 TERM -> remote ended and cleaned, 143
  x4  cap per machine                                                x14 leftovers of earlier runs swept
  x5  --on M (no fallback, exit 2), --local                          x15 local part under the machine slot
  x6  dirty tree, another command, --module stay local               x16 part medians per place
  x7  only the pinned commit arrives                                 x17 --places
  x8  setup failures -> the Mac in the same call                     x18 docs and help
  x9  every remote argv a fixed form under /tmp/pa-suite-<run>      x19 the profile's hooks/tests.sh full (d-222)
                                                                     x20 each probed tool is the one that runs
                                                                     x21 the suite itself run on a suite machine
t-106 J1, a profile's step run (tests.remoteFull): x22 when it applies (R1), x23 the entry's H-cases (R2), x24 the
facts hook's H-cases (R3), x25 what is sent (R5), x26 probe and prepare, prepare's H-cases (R6, R7), x27 exit,
record and output (R13-R15), x28 cleanup (R16), x29 generic words and docs (R17), x30 no step: today's run.
t-103 J1 (its spec's R-numbers): x31 a run there that died without a code ends at once, 124 (R5); x32 the last copy
retried, else partial (R6); x33 a failed cleanup after a setup failure stays for the sweep (R7); x34 a killed
holder's running row is swept (R8); x35 PREFER_WAIT is waited out (R9); x36 a second TERM during cleanup (R10);
x37 machine names (R11); x38 merge_parts's types (R12); x39 python3 3.8 (R13); x40 the remote place's own seconds
(R15); x41 a tree whose run-all.sh has no place flags stays here (R16); x42 docs.
t-123 (earlier limits): x17d/x17e --json's own line and peek's lock (t-119), x25e facts.json counted, x25f a secret
in the history, x26a/x26g each refusal's reason, x26c the probe's missing lines, x27c a step run (t-106 J1).
Run in 2 shards by tests/run-all.sh (unit_shards).
t-165: x43 stub-hc's file read takes --offset and --limit after the path (the watcher's form).
t-180: x44 an unexpected error in the remote run: cleaned there, one record exit 1 (not two), the error raised.
t-202: x45 the probe asks the login shell (a stub: STUB_HC_SHELL, never the developer's) for its PATH, records each
tool's real executable and checks it under a moved home (V1-V5, the spec's H1-H8).
"""
import contextlib
import fcntl
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_pa_suite as tps  # noqa: E402 (its fixture: only names bound here are collected)
from test_pa_suite import pa, pa_hooks, pa_suite, dump, write, sh  # noqa: E402
from unit_shards import load_tests  # noqa: E402,F401 (tests/run-all.sh runs this module in shards, t-123)

REPO = os.path.realpath(os.path.join(HERE, ".."))
STUB = os.path.join(HERE, "stub-hc")
BIN = os.path.join(tps.TMP, "rbin")
PA_FULL_SUITE = os.path.join(BIN, "pa-full-suite")
RUN = re.compile(r"pa-full-suite: run ([0-9a-f]{12})")

FAKE_RUN_ALL = r"""#!/bin/sh
# A fake tests/run-all.sh for the remote cases: each place's part prints what it saw.
case "${1:-}" in
  --except-integration)
    echo "fake remote part in $(pwd)"
    echo "env HERDR_PA_HOME=$HERDR_PA_HOME TMPDIR=$TMPDIR HOME=$HOME XDG_CONFIG_HOME=${XDG_CONFIG_HOME:-} PCF=[${PA_CHANGED_FILES-unset}] PYC=${PYTHONDONTWRITEBYTECODE:-}"
    hc ls > ../hc-said 2>&1; echo "hc-exit $?: $(cat ../hc-said)"
    echo "heads: $(git bundle list-heads ../b.bundle)"
    echo "refs: $(git for-each-ref --format='%(refname)' | tr '\n' ' ')"
    echo "files: $(ls -A | tr '\n' ' ')"
    echo "status: [$(git status --porcelain | tr '\n' ' ')]"
    echo "python3 ran: $(python3 -c 'import os, sys; print(os.path.realpath(sys.executable))' 2>&1)"
    mkdir -p "$HERDR_PA_HOME/suite-runs"
    printf '{"run": "rr", "parts": {"total": 3, "done": 2, "running": [], "failed": [], "hung": []}}' > "$HERDR_PA_HOME/suite-runs/rr.json"
    if [ -n "${FAKE_GO:-}" ]; then while [ ! -f "$FAKE_GO" ]; do sleep 0.1; done; fi
    i=0; while [ "$i" -lt "${FAKE_LINES:-0}" ]; do echo "line $i"; i=$((i + 1)); done
    if [ -n "${FAKE_REMOTE_BODY:-}" ]; then  # t-203 R1: test_b's own body names its failing test
      echo "=== unit tests: test_b"; echo "FAIL: test_x (test_b.C.test_x)"; echo "FAILED (failures=1)"
      echo "--- unit tests: test_b: FAILED"
    fi
    echo "=== summary (each part's whole output: /tmp/x)"
    echo "  unit tests: test_a: ok (3s)"
    if [ "${FAKE_REMOTE_EXIT:-0}" = 0 ]; then echo "  unit tests: test_b: ok (4s)"; else echo "  unit tests: test_b: FAILED (4s)"; fi
    exit "${FAKE_REMOTE_EXIT:-0}" ;;
  --only-integration)
    echo "fake local part in $(pwd) slot=${PA_SUITE_SLOT:-}"
    if [ -n "${FAKE_LOCAL_STARTED:-}" ]; then : > "$FAKE_LOCAL_STARTED"; fi
    if [ -n "${FAKE_SLOT_PROBE:-}" ]; then "$FAKE_PY" "$FAKE_SLOT_PROBE" slot --for "tests/run-all.sh --only-integration" -- sh -c 'echo "hold: $PA_SUITE_HOLD"'; fi
    if [ -n "${FAKE_MAC_SLOT:-}" ]; then "$FAKE_PY" -c "import fcntl,sys
f=open(sys.argv[1],'a+')
try:
    fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB); print('mac slot free')
except OSError:
    print('mac slot locked')" "$FAKE_MAC_SLOT"; fi
    if [ -n "${FAKE_LOCAL_HOLD:-}" ]; then while [ ! -f "$FAKE_LOCAL_HOLD" ]; do sleep 0.1; done; fi
    if [ "${FAKE_LOCAL_EXIT:-0}" = 0 ]; then echo "  pa-session integration (private hc core): ok (5s)"; else echo "  pa-session integration (private hc core): FAILED (5s)"; fi
    exit "${FAKE_LOCAL_EXIT:-0}" ;;
  *)
    echo "fake whole run on this Mac"
    echo "  unit tests: test_a: ok (9s)"
    echo "  pa-session integration (private hc core): ok (6s)"
    exit "${FAKE_EXIT:-0}" ;;
esac
"""

HOLDER = tps.HOLDER


def setUpModule():
    tps.setUpModule()
    os.makedirs(BIN, exist_ok=True)
    for name, target in (("hc", STUB), ("pa-full-suite", os.path.join(REPO, "runtime", "tools", "pa_hooks.py"))):
        if not os.path.lexists(os.path.join(BIN, name)):
            os.symlink(target, os.path.join(BIN, name))
    # t-202: the probe asks node for its own executable (-p process.execPath), then its version
    write(os.path.join(BIN, "node"), '#!/bin/sh\nif [ "${1:-}" = -p ]; then echo "$0"; else echo v24.0.0; fi\n')
    os.chmod(os.path.join(BIN, "node"), 0o755)


tearDownModule = tps.tearDownModule


class Remote(tps.Base):
    machines = [{"machine": "box-1", "cap": 1}]

    def setUp(self):
        super().setUp()
        write(os.path.join(self.wt, "tests", "run-all.sh"), FAKE_RUN_ALL)
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "fake run-all")
        self.set_command("sh tests/run-all.sh")
        self.stub = os.path.join(self.tmp, "stub")
        os.makedirs(self.stub)
        self.log = os.path.join(self.tmp, "hc.log")
        self.saved = {}
        self.setenv(PATH=BIN + os.pathsep + os.environ.get("PATH", ""), STUB_HC_ROOT=self.stub, STUB_HC_LOG=self.log,
                    STUB_HC_MACHINES="box-1 box-2", PA_SUITE_REMOTE_POLL="0.2", PA_SUITE_PREFER_WAIT="1",
                    PA_SUITE_LOST_GRACE="1.5", PA_SUITE_HEARTBEAT="60", FAKE_PY=sys.executable)
        for k in ("STUB_HC_FAIL", "STUB_HC_SUB", "FAKE_GO", "FAKE_LINES", "FAKE_REMOTE_EXIT", "FAKE_LOCAL_EXIT", "FAKE_REMOTE_BODY",
                  "FAKE_LOCAL_HOLD", "FAKE_LOCAL_STARTED", "FAKE_EXIT", "FAKE_SLOT_PROBE", "FAKE_MAC_SLOT", "PA_SUITE_SLOT", "PA_SUITE_CAP",
                  "STUB_HC_SHELL"):
            self.setenv(**{k: None})
        if self.machines is not None:
            self.configure(self.machines)
        self.addCleanup(self.end_terminals)

    def setenv(self, **values):
        for k, v in values.items():
            self.saved.setdefault(k, os.environ.get(k))
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if not getattr(self, "_restoring", False):
            self._restoring = True
            self.addCleanup(self.restore)

    def restore(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.saved, self._restoring = {}, False

    def configure(self, machines):
        cfg = pa.read_json(os.path.join(pa.ROOT, "config.json"), {}) or {}
        cfg["suiteMachines"] = machines
        dump(cfg, os.path.join(pa.ROOT, "config.json"))

    def end_terminals(self):
        for k in ("FAKE_GO", "FAKE_LOCAL_HOLD"):
            if os.environ.get(k):
                write(os.environ[k], "")
        for root, _, files in os.walk(self.stub):
            for name in files:
                if root.endswith("terminals") and name.endswith(".json"):
                    try:
                        with open(os.path.join(root, name)) as f:
                            os.killpg(json.load(f)["pid"], signal.SIGKILL)
                    except (OSError, ValueError, KeyError):
                        pass

    def calls(self):
        try:
            with open(self.log) as f:
                return [json.loads(l) for l in f if l.strip()]
        except OSError:
            return []

    def run_id(self, out):
        m = RUN.search(out)
        self.assertTrue(m, out)
        return m.group(1)

    def output(self, run):
        return pa.read_text(os.path.join(self.dir, "evidence", "t-1", "full-suite-{}.out".format(run)))

    def build_log(self):
        return pa.read_text(os.path.join(self.dir, "evidence", "t-1", "build.log"))

    def remote_folder(self, run, machine="box-1"):
        return os.path.join(self.stub, machine, "tmp", "pa-suite-" + run)

    def progress(self, run):
        return pa_suite.read_progress(os.path.join(pa_suite.runs_dir(), run + ".json"))

    def hold(self, path):
        """Another process holding the slot file at path (an flock), until the test ends."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ready = os.path.join(self.tmp, "ready-" + os.path.basename(os.path.dirname(path)) + os.path.basename(path))
        script = os.path.join(self.tmp, "holder.py")
        write(script, HOLDER)
        p = subprocess.Popen([sys.executable, script, path, ready])
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait()))
        end = time.time() + 20
        while not os.path.exists(ready) and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(ready))
        return p

    def machine_slot(self, machine, i=0):
        return os.path.join(pa_suite.slot_dir(), machine, "slot-{}".format(i))

    def background(self, *args):
        log = os.path.join(self.tmp, "bg.out")
        with open(log, "w") as f:
            p = subprocess.Popen([sys.executable, PA_FULL_SUITE] + list(args), cwd=self.wt, stdin=subprocess.DEVNULL,
                                 stdout=f, stderr=subprocess.STDOUT)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait()))
        return p, log

    def until(self, test, limit=30):
        end = time.time() + limit
        while time.time() < end:
            got = test()
            if got:
                return got
            time.sleep(0.1)
        return None


class X0NoConfig(Remote):
    machines = None

    def test_x0a_no_key_no_hc_call_and_todays_lines(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.calls(), [])
        first = out.splitlines()[0]
        self.assertRegex(first, r"^pa-full-suite: run [0-9a-f]{12}: output in ")
        self.assertIn("fake whole run on this Mac", self.output(self.run_id(out)))
        line = self.lines()[-1]
        for key in ("machine", "os", "tools", "places", "note"):
            self.assertNotIn(key, line)
        self.assertNotIn(" on ", self.build_log().splitlines()[0])

    def test_x0b_an_empty_list_is_no_remote_mode(self):
        self.configure([])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.calls(), [])
        self.assertRegex(out.splitlines()[0], r"^pa-full-suite: run [0-9a-f]{12}: output in ")


class X1Config(Remote):
    def test_x1a_bad_entries_are_named_once_and_good_ones_used(self):
        self.configure([{"machine": "bad/name"}, {"machine": "box-2", "cap": 0}, {"machine": "box-2", "cap": "2"},
                        {"machine": "box-2", "cap": True}, "box-2", {"machine": "box-1"}])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        for bad in ("bad/name", "cap 0", "cap '2'", "cap True", "'box-2'"):
            self.assertEqual(out.count(bad), 1, (bad, out))
        self.assertIn("ignored", out)
        self.assertEqual(self.lines()[-1].get("machine"), "box-1")

    def test_x1b_cap_whole_number_1_to_32_more_used_as_32(self):
        good, bad = pa_suite.machines({"suiteMachines": [{"machine": "box-1", "cap": 12}, {"machine": "box-2", "cap": 40}]})
        self.assertEqual(good, [{"machine": "box-1", "cap": 12}, {"machine": "box-2", "cap": 32}])
        self.assertEqual(len(bad), 1)
        self.assertIn("used as 32", bad[0])
        good, bad = pa_suite.machines({"suiteMachines": [{"machine": "box-1"}]})
        self.assertEqual(good, [{"machine": "box-1", "cap": 1}])
        self.assertEqual(bad, [])
        self.assertEqual(pa_suite.machines({}), ([], []))


class X2Choice(Remote):
    machines = [{"machine": "box-1"}, {"machine": "box-2"}]

    def test_x2a_the_first_reachable_machine_is_chosen(self):
        self.setenv(STUB_HC_FAIL="down:box-1")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("needs_login", out)
        self.assertIn(" on box-2 (", out.splitlines()[[i for i, l in enumerate(out.splitlines()) if RUN.search(l)][0]])
        self.assertEqual(self.lines()[-1]["machine"], "box-2")

    def test_x2b_a_missing_tool_is_not_reachable(self):
        self.setenv(STUB_HC_FAIL="notool:box-1")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("node", out)
        self.assertEqual(self.lines()[-1]["machine"], "box-2")

    def test_x2c_none_reachable_runs_on_the_mac_at_once_and_says_why(self):
        self.setenv(STUB_HC_FAIL="down:box-1,down:box-2")
        began = time.time()
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertLess(time.time() - began, 20)
        run_line = [l for l in out.splitlines() if RUN.search(l)][0]
        self.assertIn("on this Mac (", run_line)
        self.assertIn("fake whole run on this Mac", self.output(self.run_id(out)))
        line = self.lines()[-1]
        self.assertNotIn("machine", line)
        self.assertIn("needs_login", line.get("note", ""))
        self.assertIn("needs_login", self.build_log())
        self.assertFalse([c for c in self.calls() if c[0] == "run"])


class X3Busy(Remote):
    def test_x3_a_busy_machine_is_waited_for_then_the_mac_is_taken(self):
        self.hold(self.machine_slot("box-1"))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("waiting", out)
        self.assertIn("now on this Mac", out)
        self.assertIn("fake whole run on this Mac", self.output(self.run_id(out)))
        self.assertIn("busy", self.lines()[-1].get("note", ""))
        self.assertFalse([c for c in self.calls() if c[0] == "run"])


class X4Cap(Remote):
    machines = [{"machine": "box-1", "cap": 2}]

    def test_x4_a_cap_of_two_lets_a_second_run_in_and_the_mac_slot_stays_free(self):
        self.hold(self.machine_slot("box-1", 0))
        self.setenv(FAKE_MAC_SLOT=os.path.join(pa_suite.slot_dir(), "slot-0"))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1]["machine"], "box-1")
        self.assertNotIn("now on this Mac", out)
        self.assertIn("mac slot free", self.output(self.run_id(out)))


class X5Forced(Remote):
    def test_x5a_on_an_unreachable_machine_is_exit_2_no_fallback(self):
        self.setenv(STUB_HC_FAIL="down:box-1")
        code, out = self.main("--on", "box-1")
        self.assertEqual(code, 2, out)
        self.assertIn("needs_login", out)
        self.assertEqual(self.lines(), [])

    def test_x5b_on_an_unconfigured_machine_is_exit_2(self):
        code, out = self.main("--on", "box-2")
        self.assertEqual(code, 2, out)
        self.assertIn("box-2", out)
        self.assertEqual(self.calls(), [])

    def test_x5c_on_with_a_setup_failure_is_exit_2(self):
        self.setenv(STUB_HC_FAIL="match:clone")
        code, out = self.main("--on", "box-1")
        self.assertEqual(code, 2, out)
        self.assertEqual(self.lines(), [])
        self.assertEqual(os.listdir(os.path.join(self.stub, "box-1", "tmp")), [])

    def test_x5d_local_makes_no_hc_call(self):
        code, out = self.main("--local")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.calls(), [])
        self.assertIn("fake whole run on this Mac", self.output(self.run_id(out)))

    def test_x5e_on_runs_there(self):
        code, out = self.main("--on", "box-1")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1]["machine"], "box-1")


class X6StaysLocal(Remote):
    def check_local(self, word, *args):
        code, out = self.main(*args)
        self.assertEqual(code, 0, out)
        self.assertFalse([c for c in self.calls() if c[0] in ("run", "file")], self.calls())
        reasons = [l for l in out.splitlines() if "on this Mac" in l]
        self.assertTrue(reasons and word in " ".join(reasons), out)
        return out

    def test_x6a_uncommitted_file(self):
        write(os.path.join(self.wt, "a.txt"), "changed\n")
        self.check_local("uncommitted")

    def test_x6b_untracked_file(self):
        write(os.path.join(self.wt, "new.txt"), "n\n")
        self.check_local("untracked")

    def test_x6c_another_command(self):
        self.set_command("sh tests/run-all.sh; true")
        self.check_local("command")

    def test_x6d_module(self):
        write(os.path.join(self.wt, "tests", "test_x.py"), "")
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "x")
        self.check_local("module", "--module", "test_x")


class X7Ship(Remote):
    def test_x7_only_the_pinned_commit_arrives(self):
        sh(self.wt, "git", "branch", "other")
        sh(self.wt, "git", "tag", "v1")
        head = sh(self.wt, "git", "rev-parse", "HEAD")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        text = self.output(self.run_id(out))
        self.assertIn("heads: {} HEAD\n".format(head), text)
        # A clone of a bundle holding HEAD alone has no ref at all (a detached HEAD): no branch, no tag travels.
        self.assertEqual(text.split("refs:", 1)[1].splitlines()[0].strip(), "")
        files = text.split("files: ", 1)[1].splitlines()[0].split()
        self.assertEqual(sorted(files), [".git", ".gitignore", "a.txt", "tests"])
        self.assertIn("status: []", text)
        self.assertNotIn("pa-task.json", text)

    def test_x7b_untracked_and_uncommitted_files_never_travel(self):
        # The run is refused remote (R6), so nothing is written there at all.
        write(os.path.join(self.wt, "secret.txt"), "s\n")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertFalse([c for c in self.calls() if c[0] == "file"])


class X8Setup(Remote):
    def test_x8a_a_tree_mismatch_falls_back_in_the_same_call(self):
        tree = sh(self.wt, "git", "rev-parse", "HEAD^{tree}")
        self.setenv(STUB_HC_SUB="{}={}".format(tree, "0" * 40))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        self.assertIn("now on this Mac", out)
        self.assertIn("fake whole run on this Mac", self.output(run))
        self.assertIn("tree", self.lines()[-1].get("note", ""))
        self.assertFalse(os.path.exists(self.remote_folder(run)))
        self.assertFalse([c for c in self.calls() if c[0] == "run"])

    def test_x8b_a_write_failure_falls_back(self):
        self.setenv(STUB_HC_FAIL="write")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        self.assertIn("now on this Mac", out)
        self.assertFalse(os.path.exists(self.remote_folder(run)))
        self.assertIn("now on this Mac", self.build_log())


class X9Argv(Remote):
    def test_x9_every_remote_argv_is_a_fixed_form_under_the_run_folder(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        folder = "/tmp/pa-suite-" + run
        calls = self.calls()
        self.assertTrue(calls)
        tools = set()
        for tool in self.lines()[-1]["tools"].values():
            tools.update([tool["path"], os.path.dirname(tool["path"])])
        tools = sorted(tools, key=len, reverse=True)
        kinds = set()
        for c in calls:
            text = " ".join(c)
            if c[0] == "exec":
                self.assertEqual(c[1:3], ["--on", "box-1"], c)
                if "uname" in text and "/tmp/" not in text:
                    kinds.add("probe")
                    continue
                kinds.add("exec")
            elif c[0] == "file":
                self.assertIn(c[1], ("read", "write"))
                kinds.add("file " + c[1])
            elif c[0] == "run":
                kinds.add("run")
                for flag in ("--bg", "--rm", "--no-notify"):
                    self.assertIn(flag, c)
                self.assertEqual(c[c.index("--on") + 1], "box-1")
                self.assertEqual(c[c.index("--name") + 1], "pa-suite-" + run)
                self.assertEqual(c[c.index("--cwd") + 1], folder + "/w")
                script = c[-1]
                self.assertIn("sh tests/run-all.sh --except-integration", script)
                for name in ("HERDR_PA_HOME=" + folder + "/home", "TMPDIR=" + folder + "/tmp", "XDG_CACHE_HOME=",
                             "XDG_CONFIG_HOME=", "XDG_DATA_HOME=", "XDG_STATE_HOME=", "PYTHONDONTWRITEBYTECODE=1",
                             "npm_config_cache=", "PA_CHANGED_FILES=", "NODE=", "HOME=" + folder + "/u"):
                    self.assertIn(name, script)
            elif c[0] in ("kill", "rm", "ls"):
                kinds.add(c[0])
            else:
                self.fail("unexpected hc call {}".format(c))
            for tool in tools:  # the probe's own answers (read there, never written)
                text = text.replace(tool, "")
            for path in re.findall(r"(?<![\w.$-])/[A-Za-z][^\s'\":;]*", text):
                self.assertTrue(path == folder or path.startswith(folder + "/") or path.startswith("/dev/null"),
                                "a remote argv names a path outside the run folder: {} in {}".format(path, c))
        self.assertTrue({"probe", "exec", "file write", "run", "file read"} <= kinds, kinds)
        rm = [c for c in calls if c[0] == "exec" and "rm" in c and "-rf" in c]
        self.assertTrue(rm and rm[-1][-1] == folder, calls)
        text = self.output(run)
        self.assertIn("hc-exit 2: hc is not available in a remote suite run", text)
        self.assertIn("PCF=[]", text)
        self.assertIn("PYC=1", text)
        self.assertFalse(os.path.exists(self.remote_folder(run)))


class X10Status(Remote):
    def test_x10_status_says_the_machine_and_the_remote_parts_and_wait_gives_the_exit(self):
        go = os.path.join(self.tmp, "go")
        self.setenv(FAKE_GO=go, FAKE_REMOTE_EXIT="3")
        p, log = self.background()
        got = self.until(lambda: "on box-1" in self.main("--status")[1] and "parts 2 of" in self.main("--status")[1])
        self.assertTrue(got, (self.main("--status"), pa.read_text(log)))
        run = self.run_id(pa.read_text(log))
        self.assertTrue(self.until(lambda: "fake remote part in" in (pa.read_text(
            os.path.join(self.dir, "evidence", "t-1", "full-suite-{}.out".format(run))) or "")))
        row = self.progress(run)
        self.assertEqual(row.get("machine"), "box-1")
        self.assertEqual(row.get("remote", {}).get("folder"), "/tmp/pa-suite-" + run)
        write(go, "")
        code, out = self.main("--wait", "--timeout", "60")
        self.assertEqual(code, 3, out)
        self.assertEqual(p.wait(timeout=60), 3, pa.read_text(log))


class X11Combined(Remote):
    def combined(self, remote, local):
        self.setenv(FAKE_REMOTE_EXIT=str(remote), FAKE_LOCAL_EXIT=str(local), FAKE_LINES="300")
        code, out = self.main("--again")
        return code, out, self.run_id(out)

    def test_x11a_remote_pass_local_fail_is_1(self):
        code, out, run = self.combined(0, 1)
        self.assertEqual(code, 1, out)
        text = self.output(run)
        self.assertIn("=== local part on this Mac", text)
        self.assertIn("=== places: box-1 (", text)
        self.assertIn("exit 0; local exit 1 -> exit 1", text)

    def test_x11b_remote_fail_local_pass_is_1(self):
        code, out, run = self.combined(1, 0)
        self.assertEqual(code, 1, out)
        self.assertIn("exit 1; local exit 0 -> exit 1", self.output(run))

    def test_x11b2_a_remote_failed_part_names_its_tests_in_the_record(self):  # t-203 R1, V1
        self.setenv(FAKE_REMOTE_BODY="1")
        code, out, run = self.combined(1, 0)
        self.assertEqual(code, 1, out)
        parts = {p["name"]: p for p in self.lines()[-1]["parts"]}
        self.assertEqual(parts["unit tests: test_b"], {"name": "unit tests: test_b", "ok": False, "seconds": 4, "place": "box-1",
                                                       "failed": ["test_b.C.test_x"], "counts": {"failures": 1, "errors": 0}})
        self.assertEqual(parts["unit tests: test_a"], {"name": "unit tests: test_a", "ok": True, "seconds": 3, "place": "box-1"})

    def test_x11c_both_pass_record_and_reuse(self):
        code, out, run = self.combined(0, 0)
        self.assertEqual(code, 0, out)
        text = self.output(run)
        self.assertIn("line 0\n", text)
        self.assertIn("line 299\n", text)
        self.assertEqual(text.count("line 299\n"), 1)
        line = self.lines()[-1]
        self.assertEqual(line["exit"], 0)
        self.assertEqual(line["machine"], "box-1")
        self.assertEqual(line["command"], "sh tests/run-all.sh")
        self.assertTrue(line["os"])
        self.assertIn("node", line["tools"])
        self.assertEqual([p["place"] for p in line["places"]], ["box-1", "local"])
        places = {p["name"]: p["place"] for p in line["parts"]}
        self.assertEqual(places, {"unit tests: test_a": "box-1", "unit tests: test_b": "box-1",
                                  "pa-session integration (private hc core)": "local"})
        self.assertIn(" on box-1 (", self.build_log())
        runs = pa_hooks.suite_runs(self.dir)
        self.assertEqual(runs[-1]["machine"], "box-1")
        self.assertTrue(runs[-1]["reusable"])
        before = len(self.calls())
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("already passed", out)
        self.assertEqual(len(self.calls()), before)
        self.assertEqual(self.progress(run).get("cleaned"), True)


class X12Lost(Remote):
    def test_x12_a_lost_machine_ends_with_124(self):
        self.setenv(STUB_HC_FAIL="lost:box-1", FAKE_GO=os.path.join(self.tmp, "go"),
                    FAKE_LOCAL_HOLD=os.path.join(self.tmp, "hold"))
        began = time.time()
        code, out = self.main()
        self.assertEqual(code, 124, out)
        self.assertLess(time.time() - began, 60)
        run = self.run_id(out)
        self.assertIn("machine box-1 lost after", self.output(run))
        self.assertIn("machine box-1 lost after", self.progress(run).get("note", ""))
        self.assertEqual(self.progress(run).get("exit"), 124)
        self.assertEqual(self.lines()[-1]["exit"], 124)
        rm = [c for c in self.calls() if c[0] == "exec" and "-rf" in c]
        self.assertTrue(rm, "the cleanup was not tried")


class X13Interrupt(Remote):
    def test_x13_term_ends_the_remote_terminal_and_cleans(self):
        self.setenv(FAKE_GO=os.path.join(self.tmp, "go"))
        p, log = self.background()
        self.assertTrue(self.until(lambda: RUN.search(pa.read_text(log) or "")), pa.read_text(log))
        run = self.run_id(pa.read_text(log))
        self.assertTrue(self.until(lambda: "fake remote part" in (self.output(run) or "")), pa.read_text(log))
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=60), 143, pa.read_text(log))
        self.assertFalse(os.path.exists(self.remote_folder(run)))
        terms = os.path.join(self.stub, "box-1", "terminals")
        self.assertEqual([n for n in os.listdir(terms) if n.endswith(".json")], [])
        self.assertTrue([c for c in self.calls() if c[0] == "kill"])
        self.assertEqual(self.progress(run).get("exit"), 143)
        self.assertEqual(self.lines(), [])


class X14Sweep(Remote):
    def test_x14_leftovers_of_this_macs_earlier_runs_are_swept(self):
        old = "aaaaaaaaaaaa"
        os.makedirs(self.remote_folder(old))
        other = os.path.join(self.stub, "box-1", "tmp", "other")
        os.makedirs(other)
        dump({"run": old, "kind": "pa-full-suite", "state": "done", "machine": "box-1", "place": "box-1",
              "remote": {"folder": "/tmp/pa-suite-" + old, "terminal": "box-1/t99"}, "pid": 1},
             os.path.join(pa_suite.runs_dir(), old + ".json"))
        dump({"run": "../x", "kind": "pa-full-suite", "state": "done", "machine": "box-1", "place": "box-1",
              "remote": {"folder": "/tmp/pa-suite-../x", "terminal": "box-1/t98"}, "pid": 1},
             os.path.join(pa_suite.runs_dir(), "bad.json"))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(self.remote_folder(old)))
        self.assertTrue(os.path.isdir(other))
        self.assertTrue(self.progress(old).get("cleaned"))
        for c in self.calls():
            self.assertNotIn("../x", " ".join(c))


class X15LocalPart(Remote):
    def test_x15_the_local_part_runs_under_the_machine_slot(self):
        self.setenv(FAKE_SLOT_PROBE=os.path.join(REPO, "runtime", "tools", "pa_suite.py"),
                    FAKE_MAC_SLOT=os.path.join(pa_suite.slot_dir(), "slot-0"))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        text = self.output(self.run_id(out))
        self.assertIn("slot=" + self.machine_slot("box-1"), text)
        self.assertIn("hold: held by the caller", text)
        self.assertIn("mac slot free", text)


class X16Medians(Remote):
    machines = None

    def test_x16_part_medians_per_place(self):
        rows = [{"run": "a", "parts": [{"name": "p", "ok": True, "seconds": 100}], "seconds": 500},
                {"run": "b", "machine": "box-1", "parts": [{"name": "p", "ok": True, "seconds": 20, "place": "box-1"},
                                                            {"name": "i", "ok": True, "seconds": 50, "place": "local"}],
                 "seconds": 90}]
        local = {p["name"]: p["median"] for p in pa_suite.report(rows, place="local")}
        self.assertEqual(local, {"p": 100, "i": 50})
        remote = {p["name"]: p["median"] for p in pa_suite.report(rows, place="box-1")}
        self.assertEqual(remote, {"p": 20})
        self.assertEqual(pa_suite.median_total(rows, full=True, place="local"), (500, 1))
        self.assertEqual(pa_suite.median_total(rows, full=True, place="box-1"), (90, 1))
        self.assertEqual(len(pa_suite.report(rows)), 2)  # no place: every record, as before


class X17Places(Remote):
    machines = [{"machine": "box-1", "cap": 2}, {"machine": "box-2"}]

    def test_x17_places_lists_each_machine_and_the_mac(self):
        self.setenv(STUB_HC_FAIL="down:box-2")
        self.hold(self.machine_slot("box-1", 1))
        code, out = self.main("--places")
        self.assertEqual(code, 0, out)
        box1 = [l for l in out.splitlines() if l.startswith("box-1")][0]
        self.assertIn("reachable", box1)
        self.assertIn("cap 2", box1)
        self.assertIn("t-holder", box1)
        box2 = [l for l in out.splitlines() if l.startswith("box-2")][0]
        self.assertIn("not reachable", box2)
        self.assertIn("needs_login", box2)
        self.assertTrue([l for l in out.splitlines() if l.startswith("this Mac")], out)

    def test_x17b_places_json(self):
        """t-119 R1: --places --json: the same machines, probe and holders as one JSON object; takes no slot."""
        self.setenv(STUB_HC_FAIL="down:box-2")
        self.hold(self.machine_slot("box-1", 1))
        self.hold(os.path.join(pa_suite.slot_dir(), "slot-0"))
        code, out = self.main("--places", "--json")
        self.assertEqual(code, 0, out)
        doc = json.loads(out)
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["notes"], [])
        self.assertEqual([m["machine"] for m in doc["machines"]], ["box-1", "box-2"])
        box1, box2 = doc["machines"]
        self.assertEqual((box1["cap"], box1["reachable"], box1["reason"]), (2, True, None))
        self.assertTrue(box1["os"])
        self.assertEqual([(h["task"], h["worker"], h["start"]) for h in box1["holders"]], [("t-holder", "t9", "now")])
        self.assertEqual(set(box1["holders"][0]), {"task", "worker", "pid", "start", "what", "dir", "space"})
        self.assertIsNone(box1["holders"][0]["space"])  # no dir: no space
        self.assertEqual((box2["cap"], box2["reachable"], box2["holders"]), (1, False, []))
        self.assertIn("needs_login", box2["reason"])
        self.assertEqual(doc["local"]["cap"], pa_suite.cap())
        self.assertEqual([h["task"] for h in doc["local"]["holders"]], ["t-holder"])
        self.assertFalse(os.path.exists(self.machine_slot("box-1", 0)))  # peeked, not taken: no slot file made

    def test_x17c_places_json_bad_entries_and_none(self):
        """t-119 R1: the bad entries are notes; no machines: an empty list and this Mac."""
        self.configure([{"machine": "box 1"}])
        code, out = self.main("--places", "--json")
        self.assertEqual(code, 0, out)
        doc = json.loads(out)
        self.assertEqual(doc["machines"], [])
        self.assertEqual(len(doc["notes"]), 1)
        self.assertIn("box 1", doc["notes"][0])
        self.assertEqual(doc["local"]["holders"], [])

    def test_x17d_json_needs_places(self):
        code, out = self.main("--json")
        self.assertEqual(code, 2, out)
        self.assertIn("pa-full-suite: --json goes with --places (pa-full-suite --places --json)", out)  # t-123 (t-119 V1)

    def test_x17e_peek_takes_no_lock_on_a_free_slot(self):
        """t-123 (t-119 REVIEW R2): a free slot (its file empty: release truncates it) is read without a flock, so a
        try_slot at that instant is never turned away; a held slot is a holder; a stale holder line on a free slot is
        not one (flock still decides a non-empty file)."""
        import fcntl
        folder = os.path.join(self.tmp, "peek")
        os.makedirs(folder)
        write(os.path.join(folder, "slot-0"), "")
        write(os.path.join(folder, "slot-2"), json.dumps({"task": "t-9", "pid": 1}))
        held = open(os.path.join(folder, "slot-1"), "a+")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held.write(json.dumps({"task": "t-8", "pid": os.getpid()}))
        held.flush()
        locked = []
        real = pa_suite.fcntl.flock

        def flock(f, op):
            locked.append((os.path.basename(f.name), op))
            return real(f, op)
        self.addCleanup(setattr, pa_suite.fcntl, "flock", real)
        pa_suite.fcntl.flock = flock
        holders = pa_suite.peek(folder, 4)
        pa_suite.fcntl.flock = real
        self.assertEqual([h.get("task") for h in holders], ["t-8"], holders)
        self.assertNotIn("slot-0", [name for name, _ in locked], locked)

    def test_x17f_places_json_space_name(self):
        """t-252: a holder's `space` is the display name of the space whose worktree holds its dir."""
        import fcntl
        path = os.path.join(pa_suite.slot_dir(), "slot-0")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        held = open(path, "a+")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held.seek(0)
        held.truncate()
        held.write(json.dumps({"task": "t-1", "worker": "t9", "pid": os.getpid(), "start": "now",
                               "dir": os.path.join(self.wt, "tests")}))
        held.flush()
        code, out = self.main("--places", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual([h["space"] for h in json.loads(out)["local"]["holders"]], ["S"], out)

    def test_x17g_space_name_hostile(self):
        """t-252: odd names come back as one plain line of at most 60 characters; anything unreadable is None."""
        agent = os.path.join(self.dir, "agent.json")
        base = pa.read_json(agent)
        for name, want in (("Herdr", "Herdr"), ("  <b>a</b>\n\tb\x01c\x7f ", "<b>a</b> b c"), ("x" * 80, "x" * 60),
                           ("", None), ("  \n ", None), (7, None), (None, None), (["a"], None)):
            dump(dict(base, name=name), agent)
            self.assertEqual(pa_suite.space_name(self.wt), want, repr(name))
            self.assertEqual(pa_suite.holder_json({"dir": self.wt})["space"], want, repr(name))
        dump(dict(base, name="S"), agent)
        self.assertEqual(pa_suite.space_name(os.path.join(self.wt, "a", "b")), "S")  # a folder inside, even a missing one
        for folder in (None, "", 5, "wt", "./wt", os.path.join(self.tmp, "nowhere"), "/a\x00b", "/a\udcffb",
                       "/" + "x" * 5000, "/x" * 5000):
            self.assertIsNone(pa_suite.space_name(folder), repr(folder[:12] if isinstance(folder, str) else folder))
            self.assertIsNone(pa_suite.holder_json({"dir": folder})["space"])
        marker = os.path.join(self.wt, ".claude", "pa-task.json")
        for space in ("..", "../sp1", "a/..", "-x", "", "sp 1", "sp1\n", 5, None, "nosuch"):
            write(marker, json.dumps({"task": "t-1", "space": space}))
            self.assertIsNone(pa_suite.space_name(self.wt), repr(space))
        write(marker, json.dumps({"task": "t-1", "space": "box-1/sp1"}))  # a machine/ prefix: the local id
        self.assertEqual(pa_suite.space_name(self.wt), "S")
        write(marker, json.dumps({"task": "t-1", "space": "sp1"}))
        for text in ("{", "[1]", "\"S\"", ""):
            write(agent, text)
            self.assertIsNone(pa_suite.space_name(self.wt), repr(text))
        os.remove(agent)
        self.assertIsNone(pa_suite.space_name(self.wt))
        dump(base, agent)
        write(marker, "[" * 100000 + "]" * 100000)  # too deep for json: no record, never an exception
        self.assertIsNone(pa_suite.space_name(self.wt))
        self.assertIsNone(pa_suite.holder_json({"dir": self.wt})["space"])
        write(marker, json.dumps({"task": "t-1", "space": "sp1"}))


class X18Docs(unittest.TestCase):
    def read(self, *path):
        with open(os.path.join(REPO, *path)) as f:
            return " ".join(f.read().split())

    def test_x18a_worker_and_sdlc_say_a_linux_pass_counts_and_local(self):
        for name in ("worker.md", "sdlc.md"):
            text = self.read("runtime", "core", name)
            self.assertIn("another machine", text, name)
            self.assertIn("pa-full-suite", text, name)  # its flags, --local too, are its --help (x18c)

    def test_x18b_readme_names_the_key_with_an_invented_machine(self):
        text = self.read("README.md")
        self.assertIn('"suiteMachines"', text)
        self.assertIn("box-1", text)

    def test_x18c_help_and_docstring(self):
        r = subprocess.run([sys.executable, PA_FULL_SUITE, "--help"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        for flag in ("--local", "--on", "--places", "--json"):
            self.assertIn(flag, r.stdout)
        for flag in ("--local", "--on", "--places", "--places --json", "suiteMachines"):
            self.assertIn(flag, pa_suite.__doc__)

    def test_x18d_no_machine_name_outside_tests_and_readme(self):
        r = subprocess.run(["git", "grep", "-l", "box-1"], cwd=REPO, stdout=subprocess.PIPE, universal_newlines=True)
        files = [f for f in r.stdout.split() if not f.startswith("tests/")]
        self.assertEqual(files, ["README.md"])


PROFILE_RUNNER = r"""#!/bin/sh
# A fake profile test runner: in a plain git repo it runs tests/run-all.sh from the top level (as the real one does).
cd "$(git rev-parse --show-toplevel)" || exit 1
exec tests/run-all.sh
"""


class X19ProfileRunner(Remote):
    """d-222 A: a profile whose tests.fullIsRunAll declares that its own full command runs tests/run-all.sh in a plain
    git repo (unless a named file is in the worktree root or above it) goes remote there; elsewhere it stays local."""
    declared = {"command": "hooks/tests.sh full", "unlessFound": ["ws.marker"]}

    def setUp(self):
        super().setUp()
        os.chmod(os.path.join(self.wt, "tests", "run-all.sh"), 0o755)  # the runner runs only an executable one
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "run-all executable")
        self.use_profile("hooks/tests.sh full")

    def use_profile(self, full, declared="default"):
        folder = os.path.join(pa.ROOT, "profiles", "test")
        write(os.path.join(folder, "hooks", "tests.sh"), PROFILE_RUNNER)
        os.chmod(os.path.join(folder, "hooks", "tests.sh"), 0o755)
        tests = {"full": full}
        declared = self.declared if declared == "default" else declared
        if declared is not None:
            tests["fullIsRunAll"] = declared
        dump({"name": "test", "claude": ["true"], "codex": ["true"], "tests": tests},
             os.path.join(folder, "profile.json"))
        agent = pa.read_json(os.path.join(self.dir, "agent.json"))
        agent.pop("commands", None)
        dump(agent, os.path.join(self.dir, "agent.json"))
        return os.path.join(folder, "hooks", "tests.sh")

    def check_local(self, word, *args):
        code, out = self.main(*args)
        self.assertEqual(code, 0, out)
        self.assertFalse([c for c in self.calls() if c[0] in ("run", "file")], self.calls())
        reasons = [l for l in out.splitlines() if "on this Mac" in l]
        self.assertTrue(reasons and word in " ".join(reasons), out)
        self.assertIn("fake whole run on this Mac", self.output(self.run_id(out)))
        return out

    def test_x19a_plain_git_repo_goes_to_the_machine(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        line = self.lines()[-1]
        self.assertEqual(line.get("machine"), "box-1", out)
        self.assertIn("fake remote part", self.output(self.run_id(out)))
        self.assertTrue([c for c in self.calls() if c[0] == "run"], self.calls())
        self.assertEqual(line.get("command"), os.path.join(pa.ROOT, "profiles", "test", "hooks", "tests.sh") + " full")

    def test_x19b_package_workspace_layout_stays_local(self):
        ws = os.path.join(self.tmp, "ws")
        write(os.path.join(ws, "ws.marker"), "a workspace\n")
        pkg = os.path.join(ws, "src", "Pkg")
        os.makedirs(os.path.dirname(pkg))
        shutil.move(self.wt, pkg)
        write(os.path.join(pkg, "Config"), "package.Pkg = {}\n")
        sh(pkg, "git", "add", "-A")
        sh(pkg, "git", "commit", "-q", "-m", "config")
        self.wt = pkg
        os.chdir(pkg)
        self.check_local("plain git repo")

    def test_x19c_another_profile_command_stays_local(self):
        runner = self.use_profile("hooks/tests.sh full")
        shutil.copy(runner, os.path.join(os.path.dirname(runner), "other.sh"))
        self.use_profile("hooks/other.sh full")
        self.check_local("command")

    def test_x19d_run_all_not_executable_stays_local(self):
        os.chmod(os.path.join(self.wt, "tests", "run-all.sh"), 0o644)
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "not executable")
        code, out = self.main()
        self.assertFalse([c for c in self.calls() if c[0] in ("run", "file")], self.calls())
        reasons = [l for l in out.splitlines() if "on this Mac" in l]
        self.assertTrue(reasons and "plain git repo" in " ".join(reasons), out)

    def test_x19e_affected_profile_command_stays_local(self):
        self.use_profile("hooks/tests.sh affected")
        self.check_local("command")

    def test_x19f_no_declaration_stays_local(self):
        self.use_profile("hooks/tests.sh full", declared=None)
        self.check_local("command")

    def test_x19g_a_bad_declaration_is_named_and_stays_local(self):
        c = "hooks/tests.sh full"
        for bad in ({"command": c, "unlessFound": [".."]}, {"command": c, "unlessFound": "ws.marker"}, ["ws.marker"],
                    {"unlessFound": ["ws.marker"]}, {"command": c, "unlessFound": ["a/b"]}):
            self.use_profile("hooks/tests.sh full", declared=bad)
            self.check_local("fullIsRunAll", "--again")  # the same tree each time

    def test_x19h_a_space_command_of_its_own_stays_local(self):
        self.set_command("sh tests/run-all.sh; true")
        self.check_local("command")

    def test_x19i_an_empty_list_means_any_plain_git_repo(self):
        self.use_profile("hooks/tests.sh full", declared={"command": "hooks/tests.sh full", "unlessFound": []})
        write(os.path.join(self.tmp, "ws.marker"), "")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1].get("machine"), "box-1", out)


class X20ProbedTools(Remote):
    """J2 round 3: a folder that holds git (or another probed tool) and also an older python3 must not shadow the
    python3 the probe found; the remote run uses each probed path and the record names it."""

    def test_x20_an_older_python3_beside_git_does_not_shadow_the_probed_one(self):
        good, gitdir = os.path.join(self.tmp, "goodpy"), os.path.join(self.tmp, "gitdir")
        os.makedirs(good)
        os.makedirs(gitdir)
        os.symlink(sys.executable, os.path.join(good, "python3"))
        os.symlink(shutil.which("git"), os.path.join(gitdir, "git"))
        write(os.path.join(gitdir, "python3"), "#!/bin/sh\necho old-python3-ran\n")
        os.chmod(os.path.join(gitdir, "python3"), 0o755)
        self.setenv(PATH=os.pathsep.join([good, gitdir, os.environ["PATH"]]))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        text = self.output(run)
        self.assertNotIn("old-python3-ran", text)
        ran = re.search(r"python3 ran: (\S+)", text)
        self.assertTrue(ran, text)
        self.assertEqual(os.path.realpath(ran.group(1)), os.path.realpath(sys.executable), text)
        line = self.lines()[-1]
        self.assertEqual(line.get("machine"), "box-1", out)
        self.assertEqual(line["tools"]["python3"]["path"], os.path.join(good, "python3"), line)
        self.assertEqual(line["tools"]["git"]["path"], os.path.join(gitdir, "git"), line)


class X21InsideARemoteRun(Remote):
    """J2 round 4: the suite itself running on a suite machine. There the PATH starts with the outer run's
    /tmp/pa-suite-<outer>/bin links, so the probe finds every tool under that real folder; stub-hc must not move those
    paths into its fake machine, or every fake setup fails and the run falls back to the Mac."""

    def test_x21_an_outer_runs_tool_links_are_not_mapped_into_the_fake_machine(self):
        outer = "/tmp/pa-suite-" + os.urandom(6).hex()
        self.assertFalse(os.path.lexists(outer), outer)
        os.makedirs(os.path.join(outer, "bin"))
        self.addCleanup(shutil.rmtree, outer, True)
        tools = {"python3": sys.executable}
        for tool in ("git", "sh", "node"):
            if shutil.which(tool):
                tools[tool] = shutil.which(tool)
        for tool, where in tools.items():
            os.symlink(where, os.path.join(outer, "bin", tool))
        self.setenv(PATH=os.pathsep.join([os.path.join(outer, "bin"), os.environ["PATH"]]))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        line = self.lines()[-1]
        self.assertEqual(line.get("machine"), "box-1", out)
        self.assertEqual(line["tools"]["python3"]["path"], os.path.join(outer, "bin", "python3"), line)
        text = self.output(self.run_id(out))
        ran = re.search(r"python3 ran: (\S+)", text)
        self.assertTrue(ran, text)
        self.assertEqual(os.path.realpath(ran.group(1)), os.path.realpath(sys.executable), text)
        self.assertTrue(os.path.isdir(os.path.join(outer, "bin")), "the outer run's folder is left alone")


# ---- t-106 J1: a profile's remote full command with a facts hook and a step (R1-R7, R13-R17) ----

STEP_TESTS_SH = r"""#!/bin/sh
# The stub profile's own full command (its local run): prints like a whole run on this Mac.
echo "fake whole run on this Mac ($1)"
echo "  unit tests: test_a: ok (9s)"
exit "${FAKE_EXIT:-0}"
"""

STEP_FACTS = r"""#!/bin/sh
# An invented facts hook: answers for the root it is given (or prints FAKE_FACTS_FILE as it is).
[ -n "${FAKE_FACTS_LOG:-}" ] && printf '%s|%s|%s|[%s]\n' "$#" "$1" "$(pwd)" "${PA_CHANGED_FILES-unset}" >> "$FAKE_FACTS_LOG"
if [ -n "${FAKE_FACTS_SLEEP:-}" ]; then sleep "$FAKE_FACTS_SLEEP"; echo late > "$FAKE_FACTS_LATE"; fi
if [ -n "${FAKE_FACTS_FILE:-}" ]; then cat "$FAKE_FACTS_FILE"; exit "${FAKE_FACTS_EXIT:-0}"; fi
echo '{"ok": true, "repoSubdir": "src/pkg", "key": {"flavour": "x1"}, "show": "Flavour x1", "extra": "never sent"}'
exit "${FAKE_FACTS_EXIT:-0}"
"""

STEP_SCRIPT = r"""#!/bin/sh
# An invented step: probe names its tools; prepare lays the clone out as box/src/pkg and keeps a folder under the
# real HOME; run runs a stub suite there.
action=$1 run=$2
[ -n "${FAKE_STEP_LOG:-}" ] && printf '%s|%s|%s|%s|%s|%s|%s\n' "$action" "$run" "$(pwd)" "$HOME" "${PA_STEP_FACTS:-}" "${PA_STEP_REAL_HOME:-}" "${PA_STEP_RUN:-}" >> "$FAKE_STEP_LOG"
layout() {
  keep="$PA_STEP_REAL_HOME/.cache/stub-keep"
  mkdir -p "$keep"; state=reused; [ -f "$keep/made" ] || { : > "$keep/made"; state=created; }
  echo "keep $keep"; echo "kept $state"
  mkdir -p box/src && mv w box/src/pkg || exit 5
  echo "laid out"
  echo "home stubtool"
}
case $action in
  probe)
    if [ -n "${FAKE_STEP_PROBE:-}" ]; then printf '%s\n' "$FAKE_STEP_PROBE"; else echo "tool stubtool /bin/sh 1.0"; echo "tool stub-hash - abc123"; fi
    exit "${FAKE_STEP_PROBE_EXIT:-0}" ;;
  prepare)
    if [ -n "${FAKE_PREPARE:-}" ]; then . "$FAKE_PREPARE"; exit "${FAKE_PREPARE_EXIT:-0}"; fi
    layout
    echo "cwd box/src/pkg"
    exit "${FAKE_PREPARE_EXIT:-0}" ;;
  run)
    echo "stub step run in $(pwd)"
    echo "facts: $(cat "$PA_STEP_FACTS")"
    echo "env HOME=$HOME HERDR_PA_HOME=$HERDR_PA_HOME PCF=[${PA_CHANGED_FILES-unset}]"
    hc ls > /dev/null 2>&1; echo "hc-exit $?"
    if [ -n "${FAKE_GO:-}" ]; then while [ ! -f "$FAKE_GO" ]; do sleep 0.1; done; fi
    echo "=== summary (each part's whole output: /tmp/x)"
    echo "  unit tests: test_s: ok (2s)"
    exit "${FAKE_STEP_EXIT:-0}" ;;
esac
exit 9
"""

STEP_ENTRY = {"command": "hooks/tests.sh full", "marker": "box.marker", "facts": "hooks/facts.sh", "step": "hooks/step.sh"}


class StepBase(Remote):
    """A stub profile whose tests.remoteFull names a facts hook and a step; the worktree has the marker above it."""

    def setUp(self):
        super().setUp()
        self.folder = os.path.join(pa.ROOT, "profiles", "test")
        for name, text in (("tests.sh", STEP_TESTS_SH), ("facts.sh", STEP_FACTS), ("step.sh", STEP_SCRIPT)):
            write(os.path.join(self.folder, "hooks", name), text)
            os.chmod(os.path.join(self.folder, "hooks", name), 0o755)
        self.use_entry(dict(STEP_ENTRY))
        agent = pa.read_json(os.path.join(self.dir, "agent.json"))
        agent.pop("commands", None)
        dump(agent, os.path.join(self.dir, "agent.json"))
        write(os.path.join(self.tmp, "box.marker"), "")
        self.step_log = os.path.join(self.tmp, "step.log")
        self.facts_log = os.path.join(self.tmp, "facts.log")
        self.keep_dir = os.path.join(os.environ["HOME"], ".cache", "stub-keep")
        shutil.rmtree(self.keep_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.keep_dir, True)
        for k in ("FAKE_FACTS_FILE", "FAKE_FACTS_EXIT", "FAKE_FACTS_SLEEP", "FAKE_FACTS_LATE", "FAKE_STEP_PROBE",
                  "FAKE_STEP_PROBE_EXIT", "FAKE_PREPARE", "FAKE_PREPARE_EXIT", "FAKE_STEP_EXIT", "STUB_HC_KEEP",
                  "PA_SUITE_FACTS_TIMEOUT"):
            self.setenv(**{k: None})
        self.setenv(FAKE_STEP_LOG=self.step_log, FAKE_FACTS_LOG=self.facts_log)

    def use_entry(self, entry, full="hooks/tests.sh full", extra=None):
        tests = {"full": full}
        if entry is not None:
            tests["remoteFull"] = entry
        tests.update(extra or {})
        profile = {"name": "test", "claude": ["true"], "codex": ["true"], "tests": tests}
        dump(profile, os.path.join(self.folder, "profile.json"))

    def command(self):
        return os.path.join(self.folder, "hooks", "tests.sh") + " full"

    def step_calls(self):
        return [l.split("|") for l in (pa.read_text(self.step_log) or "").splitlines()]

    def facts_calls(self):
        return (pa.read_text(self.facts_log) or "").splitlines()

    def check_local(self, word, *args):
        """The run stays on this Mac (no terminal, no file sent) and the output says word."""
        code, out = self.main("--again", *args)
        self.assertEqual(code, 0, out)
        self.assertFalse([c for c in self.calls() if c[0] in ("run", "file")], self.calls())
        self.assertIn(word, out)
        self.assertIn("fake whole run on this Mac", self.output(self.run_id(out)) or "", out)
        self.assertNotIn("step", self.lines()[-1])
        return out

    def check_refused_on(self, word):
        """With --on: exit 2, the word in the output, no record."""
        before = len(self.lines())
        code, out = self.main("--again", "--on", "box-1")
        self.assertEqual(code, 2, out)
        self.assertIn(word, out)
        self.assertEqual(len(self.lines()), before, out)
        return out

    def fresh_log(self):
        for p in (self.log, self.step_log, self.facts_log):
            if os.path.exists(p):
                os.remove(p)


class X22StepRun(StepBase):
    """R1: when a run is a step run."""

    def test_x22a_a_step_run_goes_to_the_machine_through_probe_prepare_run(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        line = self.lines()[-1]
        self.assertEqual(line.get("machine"), "box-1", out)
        self.assertEqual(line.get("command"), self.command())
        self.assertEqual([c[0] for c in self.step_calls()], ["probe", "prepare", "run"], self.step_calls())
        text = self.output(run)
        self.assertIn("stub step run in ", text)
        self.assertIn("/box/src/pkg", text)
        self.assertEqual(len(self.facts_calls()), 1)
        n, root, cwd, pcf = self.facts_calls()[0].split("|")
        self.assertEqual((n, os.path.realpath(root), os.path.realpath(cwd), pcf),
                         ("1", os.path.realpath(self.wt), os.path.realpath(self.wt), "[unset]"))

    def test_x22b_no_marker_above_the_root_stays_local(self):
        os.remove(os.path.join(self.tmp, "box.marker"))
        self.check_local("box.marker")
        self.assertEqual(self.facts_calls(), [])

    def test_x22c_the_marker_in_the_root_itself_does_not_count(self):
        os.remove(os.path.join(self.tmp, "box.marker"))
        write(os.path.join(self.wt, "box.marker"), "")
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "marker in root")
        self.check_local("box.marker")
        self.assertEqual(self.facts_calls(), [])

    def test_x22d_a_dirty_tree_stays_local_and_the_facts_hook_does_not_run(self):
        write(os.path.join(self.wt, "loose.txt"), "x\n")
        self.check_local("untracked")
        self.assertEqual(self.facts_calls(), [])

    def test_x22e_module_stays_local(self):
        self.main("--module", "test_x")
        self.assertFalse([c for c in self.calls() if c[0] in ("run", "file")], self.calls())
        self.assertEqual(self.facts_calls(), [])

    def test_x22f_a_space_command_of_its_own_stays_local(self):
        self.set_command(self.command())
        self.check_local("command")
        self.assertEqual(self.facts_calls(), [])

    def test_x22g_another_profile_full_command_ignores_the_entry(self):
        self.use_entry(dict(STEP_ENTRY), full="hooks/tests.sh full --x")
        self.check_local("remoteFull")
        self.assertEqual(self.facts_calls(), [])

    def test_x22h_full_is_run_all_is_checked_first(self):
        os.chmod(os.path.join(self.wt, "tests", "run-all.sh"), 0o755)
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "run-all executable")
        write(os.path.join(self.folder, "hooks", "tests.sh"), PROFILE_RUNNER)
        self.use_entry(dict(STEP_ENTRY), extra={"fullIsRunAll": {"command": "hooks/tests.sh full", "unlessFound": []}})
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("fake remote part", self.output(self.run_id(out)))
        self.assertEqual(self.step_calls(), [])
        self.assertEqual(self.facts_calls(), [])
        self.assertNotIn("step", self.lines()[-1])

    def test_x22i_no_machines_no_facts_hook_and_no_hc_call(self):
        self.configure([])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.facts_calls(), [])
        self.assertRegex(out.splitlines()[0], r"^pa-full-suite: run [0-9a-f]{12}: output in ")

    def test_x22j_local_flag_no_facts_hook(self):
        code, out = self.main("--local")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.facts_calls(), [])


class X23Entry(StepBase):
    """R2: each bad remoteFull is ignored (named once) and the run is today's (local here)."""

    def bad(self, entry, word="remoteFull", files=None):
        for name, kind in (files or {}).items():
            path = os.path.join(self.folder, "hooks", name)
            if os.path.lexists(path):
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            kind(path)
        self.use_entry(entry)
        self.fresh_log()
        out = self.check_local(word)
        self.assertEqual(out.count("remoteFull"), 1, out)
        self.assertEqual(self.facts_calls(), [])
        return out

    def test_x23a_command_spellings(self):
        for c in (" hooks/tests.sh full", "hooks/tests.sh  full", "sh hooks/tests.sh full",
                  "sh -c 'hooks/tests.sh full'", "env X=1 hooks/tests.sh full", self.command()):
            with self.subTest(command=c):
                self.bad(dict(STEP_ENTRY, command=c))

    def test_x23b_markers(self):
        for m in ("", ".", "..", "a/box.marker", "x\u0000y", "box.marker\n", 3, None, ["box.marker"]):
            with self.subTest(marker=m):
                self.bad(dict(STEP_ENTRY, marker=m))

    def test_x23c_a_dash_marker_is_accepted(self):
        os.remove(os.path.join(self.tmp, "box.marker"))
        write(os.path.join(self.tmp, "-x"), "")
        self.use_entry(dict(STEP_ENTRY, marker="-x"))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1].get("machine"), "box-1", out)

    def test_x23d_hook_paths(self):
        for key in ("facts", "step"):
            for p in ("", "/bin/sh", "../x", "hooks/../../x", "./hooks/x", "hooks//x", "hooks/sub/x", "-hooks/x",
                      "hooks/x\n", "hooks/..", "hooks/.", "hooks/missing.sh", ["hooks/step.sh"], 7):
                with self.subTest(key=key, path=p):
                    self.bad(dict(STEP_ENTRY, **{key: p}))

    def test_x23e_hook_files(self):
        def link_to(target):
            return lambda path: os.symlink(target, path)

        def fifo(path):
            os.mkfifo(path)

        def plain(path):
            write(path, "#!/bin/sh\n")

        def big(path):
            write(path, "#!/bin/sh\n" + "#" * (64 * 1024 + 1 - len("#!/bin/sh\n")))
            os.chmod(path, 0o755)

        def folder(path):
            os.makedirs(path)
        outside = os.path.join(self.tmp, "outside.sh")
        write(outside, STEP_SCRIPT)
        os.chmod(outside, 0o755)
        cases = (("passwd", link_to("/etc/passwd")), ("out", link_to(outside)), ("rel", link_to("../../outside")),
                 ("fifo", fifo), ("plain", plain), ("big", big), ("dir", folder))
        for key in ("facts", "step"):
            for name, kind in cases:
                with self.subTest(key=key, case=name):
                    self.bad(dict(STEP_ENTRY, **{key: "hooks/x-" + name}), files={"x-" + name: kind})

    def test_x23f_exactly_64_kb_is_accepted(self):
        path = os.path.join(self.folder, "hooks", "step.sh")
        write(path, STEP_SCRIPT + "#" * (64 * 1024 - len(STEP_SCRIPT.encode()) - 1) + "\n")
        self.assertEqual(os.path.getsize(path), 64 * 1024)
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1].get("machine"), "box-1", out)

    def test_x23g_keys(self):
        entry = dict(STEP_ENTRY)
        entry["Step"] = entry.pop("step")
        for e in (entry, dict(STEP_ENTRY, other="x"), {k: v for k, v in STEP_ENTRY.items() if k != "marker"},
                  ["hooks/step.sh"], "hooks/step.sh"):
            with self.subTest(entry=e):
                self.bad(e)


class X24Facts(StepBase):
    """R3: each bad facts answer: local with the reason (output, build.log, the record's note); --on: exit 2."""

    def answer(self, text, code=0):
        path = os.path.join(self.tmp, "facts-answer")
        with open(path, "w") as f:
            f.write(text)
        self.setenv(FAKE_FACTS_FILE=path, FAKE_FACTS_EXIT=str(code))

    def refused(self, text, code=0):
        self.answer(text, code)
        self.fresh_log()
        out = self.check_local("facts hook")
        self.assertIn("facts hook", self.lines()[-1].get("note") or "", self.lines()[-1])
        self.assertIn("facts hook", self.build_log().splitlines()[-1] if False else self.build_log())
        self.assertEqual(self.step_calls(), [])
        return out

    def good(self, **change):
        value = {"ok": True, "repoSubdir": "src/pkg", "key": {"flavour": "x1"}, "show": "Flavour x1"}
        value.update(change)
        return json.dumps(value)

    def test_x24a_exit_and_shape(self):
        for text, code in ((self.good(), 1), ("not json", 0), (self.good() + "\n" + self.good(), 0),
                           (json.dumps({"ok": True, "repoSubdir": "src/pkg", "key": {"flavour": "x1"},
                                        "show": "s", "pad": "x" * (16 * 1024)}), 0),
                           (json.dumps({"repoSubdir": "src/pkg", "key": {}, "show": "s"}), 0),
                           (self.good(ok="true"), 0), (self.good(ok=1), 0), (self.good(key=["flavour", "x1"]), 0),
                           ("[]", 0), ("", 0), (self.good(show="a\nb"), 0), (self.good(show=3), 0)):
            with self.subTest(text=text[:60], code=code):
                self.refused(text, code)

    def test_x24b_key_names(self):
        for name in ("Event-Id", "", "a" * 33, "1a", "a b"):
            with self.subTest(name=name):
                self.refused(self.good(key={name: "x1"}))

    def test_x24c_key_values(self):
        for value in ("", "-rf", "--root", "../x", "a/../b", "a//b", "/abs", "a b", "a;b", "$(x)", "`x`", "a\nb",
                      "x" * 129, 5, None, ["x"], "a/..", "a/b/"):
            with self.subTest(value=value):
                self.refused(self.good(key={"flavour": value}))

    def test_x24d_too_many_keys(self):
        self.refused(self.good(key={"k{}".format(i): "v" for i in range(9)}))

    def test_x24e_repo_subdir(self):
        for value in ("", ".", "/src/P", "src/../P", "src/P/", "src//P", "-P", "a/b/c/d/e", "src/-P", "src/./P",
                      None, 3, "src/P\n"):
            with self.subTest(value=value):
                self.refused(self.good(repoSubdir=value))

    def test_x24f_ok_false_names_its_reason(self):
        out = self.refused(json.dumps({"ok": False, "reason": "not a stub workspace"}))
        self.assertIn("not a stub workspace", out)

    def test_x24g_on_gives_exit_2(self):
        self.answer(json.dumps({"ok": False, "reason": "not a stub workspace"}))
        self.check_refused_on("not a stub workspace")
        self.assertFalse([c for c in self.calls() if c[0] in ("run", "file")], self.calls())

    def test_x24h_a_slow_hook_is_killed_and_the_run_is_local(self):
        late = os.path.join(self.tmp, "late")
        self.setenv(PA_SUITE_FACTS_TIMEOUT="1", FAKE_FACTS_SLEEP="4", FAKE_FACTS_LATE=late)
        began = time.time()
        self.check_local("facts hook")
        self.assertLess(time.time() - began, 20)
        time.sleep(4.5)
        self.assertFalse(os.path.exists(late), "the facts hook was not killed")

    def test_x24i_eight_keys_long_values_and_four_segments_are_accepted(self):
        key = {"k{}".format(i): "v" + "x" * 127 for i in range(8)}
        key["k0"] = "a.b_c@d/e+f-g"
        self.answer(self.good(key=key, repoSubdir="a/b/c/d"))
        path = os.path.join(self.tmp, "prepare.sh")
        write(path, "mkdir -p a/b/c && mv w a/b/c/d && echo 'cwd a/b/c/d'\n")
        self.setenv(FAKE_PREPARE=path)
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1]["step"]["facts"], key)


class X25Sent(StepBase):
    """R5: the bundle, the step and the facts file are sent; nothing else."""

    def test_x25a_only_the_bundle_the_step_and_the_facts_arrive(self):
        import base64
        import hashlib
        keep = os.path.join(self.tmp, "kept")
        self.setenv(STUB_HC_KEEP=keep)
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(os.listdir(keep)), ["b.b64", "facts.json", "step.b64"])
        with open(os.path.join(keep, "facts.json")) as f:
            self.assertEqual(json.load(f), {"key": {"flavour": "x1"}, "repoSubdir": "src/pkg"})
        with open(os.path.join(keep, "step.b64")) as f:
            sent = base64.b64decode(f.read())
        with open(os.path.join(self.folder, "hooks", "step.sh"), "rb") as f:
            self.assertEqual(sent, f.read())
        self.assertEqual(self.lines()[-1]["step"]["sha256"], hashlib.sha256(sent).hexdigest())
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["file", "write"]]), 3, self.calls())

    def test_x25b_the_step_argv_is_fixed_words(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        folder = "/tmp/pa-suite-" + run
        actions = []
        # The fixture's own temp roots are random (mkdtemp under TMPDIR) and may hold "x1" (t-158): blank them,
        # longest first, so the check below sees only words the run chose, never a path the fixture drew.
        roots = set()
        for root in (tps.TMP, os.environ.get("TMPDIR"), tempfile.gettempdir()):
            if root and root.rstrip("/"):
                roots.update((root.rstrip("/"), os.path.realpath(root)))
        roots = sorted(roots, key=len, reverse=True)
        for c in self.calls():
            text = c[-1] if c and c[0] in ("exec", "run") else ""
            for m in re.finditer(r"(\S+/step) (\w+) (\S+)", text):
                self.assertEqual((m.group(1), m.group(3)), (folder + "/step", folder), text)
                actions.append(m.group(2))
            sent = " ".join(c)
            for root in roots:
                sent = sent.replace(root, "<tmp>")
            self.assertNotIn("x1", sent)
            self.assertNotIn("Flavour", sent)
        self.assertEqual(actions, ["probe", "prepare", "run"])
        run_call = [c for c in self.calls() if c[0] == "run"][0]
        self.assertEqual(run_call[run_call.index("--cwd") + 1], folder)
        setup = [c for c in self.calls() if c[0] == "exec" and "clone" in c[-1]][0]
        self.assertIn("chmod 700 step", setup[-1])

    def test_x25c_a_committed_secret_is_never_sent(self):
        dot = "."
        for name in (dot + "env", "conf/" + dot + "env.local", dot + "ssh/id", "credent" + "ials",
                     dot + "claude/x.json"):
            with self.subTest(path=name):
                path = os.path.join(self.wt, name)
                write(path, "x\n")
                sh(self.wt, "git", "add", "-f", name)
                sh(self.wt, "git", "commit", "-q", "-m", "a secret")
                self.fresh_log()
                out = self.check_refused_on("never sent")
                self.assertIn(name, out)
                self.assertFalse([c for c in self.calls() if c[0] == "file"], self.calls())
                sh(self.wt, "git", "rm", "-q", "--cached", name)
                os.remove(path)
                sh(self.wt, "git", "commit", "-q", "-m", "dropped")

    def test_x25d_a_profile_secret_path_is_never_sent(self):
        profile = pa.read_json(os.path.join(self.folder, "profile.json"))
        profile["secretPaths"] = [r"(^|/)token\.txt$"]
        dump(profile, os.path.join(self.folder, "profile.json"))
        write(os.path.join(self.wt, "token.txt"), "x\n")
        sh(self.wt, "git", "add", "-A")
        sh(self.wt, "git", "commit", "-q", "-m", "token")
        self.check_refused_on("never sent")
        self.assertFalse([c for c in self.calls() if c[0] == "file"], self.calls())

    def test_x25e_the_step_counts_in_the_size_bound(self):
        """ship() itself (pa-full-suite loads its own copy of pa_suite, so BUNDLE_MAX is set on this one). The
        positive control measures what one ship sends (b.b64, step.b64, facts.json); the limit is then set between
        "the bundle and facts.json" and "all three", so only counting step.b64 refuses (VERIFY J1 Must fix 1)."""
        pa_suite.pa = pa
        entry, note = pa_suite.remote_full(pa.load_profile("test"))
        self.assertIsNone(note)
        step = {"entry": entry, "key": {"flavour": "x1"}, "repoSubdir": "src/pkg"}
        tools = pa_suite.probe("box-1")["tools"]
        pin = pa_suite.pins(pa_hooks, self.wt)[0]
        sent = {}
        real_hc = pa_suite.hc

        def hc(argv, timeout=120, stdin=None):
            if argv[:2] == ["file", "write"] and stdin is not None:
                sent[argv[-1].rsplit("/", 1)[-1]] = len(stdin)
            return real_hc(argv, timeout=timeout, stdin=stdin)
        self.addCleanup(setattr, pa_suite, "hc", real_hc)
        pa_suite.hc = hc
        saved = pa_suite.BUNDLE_MAX
        self.addCleanup(setattr, pa_suite, "BUNDLE_MAX", saved)
        pa_suite.ship(pa_hooks, "box-1", "a" * 12, pin, tools, self.wt, step=step)
        self.assertTrue(os.path.isfile(os.path.join(self.remote_folder("a" * 12), "step")))
        pa_suite.cleanup("box-1", "a" * 12)
        self.assertEqual(sorted(sent), ["b.b64", "facts.json", "step.b64"], sent)
        self.assertGreater(sent["step.b64"], 100, sent)  # room for the margin below
        pa_suite.BUNDLE_MAX = sent["b.b64"] + sent["facts.json"] + sent["step.b64"] // 2
        with self.assertRaises(pa_suite.SetupFailed) as e:
            pa_suite.ship(pa_hooks, "box-1", "b" * 12, pin, tools, self.wt, step=step)
        self.assertIn("too large", str(e.exception))
        self.assertFalse([c for c in self.calls() if c[:2] == ["file", "write"] and "b" * 12 in c[-1]])
        pa_suite.cleanup("box-1", "b" * 12)
        # t-123 (t-106 J1 R3): facts.json counts too: a limit one under all three refuses (M7 kills this).
        pa_suite.BUNDLE_MAX = sum(sent.values()) - 1
        with self.assertRaises(pa_suite.SetupFailed) as e:
            pa_suite.ship(pa_hooks, "box-1", "c" * 12, pin, tools, self.wt, step=step)
        self.assertIn("too large", str(e.exception))
        pa_suite.cleanup("box-1", "c" * 12)
        pa_suite.BUNDLE_MAX = sum(sent.values())  # the control: exactly all three ships
        pa_suite.ship(pa_hooks, "box-1", "d" * 12, pin, tools, self.wt, step=step)
        pa_suite.cleanup("box-1", "d" * 12)

    def test_x25f_a_secret_in_the_history_is_never_sent(self):
        """t-123 (t-106 J1 REVIEW RL1): the bundle carries HEAD's whole history, so a secret committed and deleted
        later is refused too, by its path."""
        dot = "."
        for name in (dot + "env", dot + "claude/y.json"):
            with self.subTest(path=name):
                path = os.path.join(self.wt, name)
                write(path, "x\n")
                sh(self.wt, "git", "add", "-f", name)
                sh(self.wt, "git", "commit", "-q", "-m", "a secret")
                sh(self.wt, "git", "rm", "-q", name)
                sh(self.wt, "git", "commit", "-q", "-m", "gone from HEAD")
                self.assertNotIn(name, sh(self.wt, "git", "ls-tree", "-r", "--name-only", "HEAD"))
                self.fresh_log()
                out = self.check_refused_on("never sent")
                self.assertIn(name, out)
                self.assertFalse([c for c in self.calls() if c[0] == "file"], self.calls())

    def test_x25g_a_replace_ref_hides_no_history(self):
        """t-123 round 2 (REVIEW Herdr R1): `git replace HEAD <parentless copy>` hides the history from a plain
        git log, while the bundle still ships it; never_sent reads the history without replace objects."""
        name = "." + "env"
        write(os.path.join(self.wt, name), "x\n")
        sh(self.wt, "git", "add", "-f", name)
        sh(self.wt, "git", "commit", "-q", "-m", "a secret")
        sh(self.wt, "git", "rm", "-q", name)
        sh(self.wt, "git", "commit", "-q", "-m", "gone from HEAD")
        tree = sh(self.wt, "git", "rev-parse", "HEAD^{tree}").strip()
        copy = sh(self.wt, "git", "commit-tree", tree, "-m", "a parentless copy").strip()
        sh(self.wt, "git", "replace", "HEAD", copy)
        self.assertNotIn(name, sh(self.wt, "git", "log", "--format=", "--name-only", "HEAD"))
        self.fresh_log()
        out = self.check_refused_on("never sent")
        self.assertIn(name, out)
        self.assertFalse([c for c in self.calls() if c[0] == "file"], self.calls())

    def test_x25g_log_showroot_false_hides_no_root_path(self):
        """t-123 round 3 (REVIEW Herdr H2-1): with log.showRoot=false a plain git log lists no path of the root
        commit, so a secret the root commit added and nothing changed since is in no log line; a replace ref on
        HEAD whose tree lacks it hides it from a plain ls-tree too. Both reads must still see it (log --root)."""
        name = "." + "env"
        write(os.path.join(self.wt, name), "x\n")
        sh(self.wt, "git", "add", "-f", name)
        root = sh(self.wt, "git", "commit-tree", sh(self.wt, "git", "write-tree").strip(), "-m", "root").strip()
        sh(self.wt, "git", "update-ref", "HEAD", root)
        sh(self.wt, "git", "rm", "-q", "--cached", name)
        os.remove(os.path.join(self.wt, name))
        copy = sh(self.wt, "git", "commit-tree", sh(self.wt, "git", "write-tree").strip(), "-m", "a copy").strip()
        sh(self.wt, "git", "replace", "HEAD", copy)
        sh(self.wt, "git", "config", "log.showRoot", "false")
        self.assertNotIn(name, sh(self.wt, "git", "--no-replace-objects", "log", "--format=", "--name-only", "HEAD"))
        self.assertNotIn(name, sh(self.wt, "git", "ls-tree", "-r", "--name-only", "HEAD"))
        self.assertEqual("", sh(self.wt, "git", "status", "--porcelain"))
        self.fresh_log()
        out = self.check_refused_on("never sent")
        self.assertIn(name, out)
        self.assertFalse([c for c in self.calls() if c[0] == "file"], self.calls())


class X26Prepare(StepBase):
    """R6: the step's probe and prepare; each bad prepare output is a setup failure."""

    def snippet(self, text):
        path = os.path.join(self.tmp, "prepare.sh")
        write(path, text)
        self.setenv(FAKE_PREPARE=path)

    def test_x26a_prepare_output_h_cases(self):
        """Each case is refused for its own reason (t-123, t-106 J1 R1: the reason text, not only "prepare"). The
        spec's "keep path with a newline" H-case cannot be given: a CR or LF ends the line before any check reads
        it (hc's text read turns a CR into a line break), so the rest is a progress line."""
        lay = "mkdir -p box/src && mv w box/src/pkg\n"
        cwd = "echo 'cwd box/src/pkg'\n"
        rel, plain = "is not a relative path of plain parts", "is not an absolute path of at least two plain parts"
        inside, home, run_ = "is not a folder inside the run folder", "is the machine user's HOME or a folder above it", \
            "is the run folder, in it or above it"
        cases = {
            "cwd /abs": (lay + "echo 'cwd /abs'\n", rel),
            "cwd ../x": (lay + "echo 'cwd ../x'\n", rel),
            "cwd w/../..": ("echo 'cwd w/../..'\n", rel),
            "cwd empty": (lay + "echo 'cwd '\n", rel),
            "no cwd": (lay, "no cwd line"),
            "two cwd": (lay + cwd + cwd, "two cwd lines"),
            "missing folder": (lay + "echo 'cwd nothere'\n", inside),
            "symlink out": ("ln -s / out\necho 'cwd out'\n", inside),
            "symlink up": ("ln -s .. up\necho 'cwd up'\n", inside),
            "keep relative": ("echo 'keep relative/path'\n" + lay + cwd, plain),
            "keep /": ("echo 'keep /'\n" + lay + cwd, plain),
            "keep /tmp": ("echo 'keep /tmp'\n" + lay + cwd, plain),
            "keep HOME": ("echo \"keep $PA_STEP_REAL_HOME\"\n" + lay + cwd, home),
            "keep above HOME": ("echo \"keep $(dirname \"$PA_STEP_REAL_HOME\")\"\n" + lay + cwd, home),
            "keep ..": ("echo \"keep $PA_STEP_REAL_HOME/a/../b\"\n" + lay + cwd, plain),
            "keep space": ("echo \"keep $PA_STEP_REAL_HOME/a b\"\n" + lay + cwd, plain),
            "keep tab": ("printf 'keep %s/a\\tb\\n' \"$PA_STEP_REAL_HOME\"\n" + lay + cwd, plain),
            "keep under run": ("echo \"keep $PA_STEP_RUN/k\"\n" + lay + cwd, run_),
            "keep the run": ("echo \"keep $PA_STEP_RUN\"\n" + lay + cwd, run_),
            "two keep": ("echo \"keep $PA_STEP_REAL_HOME/k\"; echo \"keep $PA_STEP_REAL_HOME/k2\"\n" + lay + cwd,
                         "a keep line that is not its first line"),
            "keep not first": ("echo progress\n" + lay + "echo \"keep $PA_STEP_REAL_HOME/k\"\n" + cwd,
                               "a keep line that is not its first line"),
            "bad kept": ("echo \"keep $PA_STEP_REAL_HOME/k\"; echo 'kept maybe'\n" + lay + cwd, "a kept line 'kept maybe'"),
            "kept, no keep": ("echo 'kept created'\n" + lay + cwd, "a kept line with no keep line"),
            "bad home": (lay + "echo 'home a b'\n" + cwd, "a home line 'home a b'"),
        }
        for name, (text, why) in cases.items():
            with self.subTest(case=name):
                self.snippet(text)
                self.fresh_log()
                out = self.check_refused_on("prepare")
                self.assertIn("the step's prepare: ", out)
                self.assertIn(why, out)
                self.assertEqual(os.listdir(os.path.join(self.stub, "box-1", "tmp")), [], out)

    def test_x26g_check_keep_each_rule_on_its_own(self):
        """t-123 (t-106 J1 R1): check_keep with a real machine's layout (HOME /home/users/u, the run folder under /tmp), so
        a keep above HOME is refused by that rule only (the stub's run folder is under HOME's parent: there the run
        folder rule refuses it too)."""
        run, home = "/tmp/pa-suite-aaaaaaaaaaaa", "/home/users/u"
        for keep, why in (("/home/users", "the machine user's HOME or a folder above it"),
                          ("/home/users/u", "the machine user's HOME or a folder above it"),
                          ("/home", "not an absolute path of at least two plain parts"),
                          ("/tmp", "not an absolute path of at least two plain parts"),
                          ("/tmp/pa-suite-aaaaaaaaaaaa/k", "the run folder, in it or above it"),
                          ("/tmp/x/../pa", "not an absolute path of at least two plain parts")):
            with self.subTest(keep=keep):
                self.assertIn(why, pa_suite.check_keep(keep, run, run, home) or "")
        for keep in ("/home/users/u/.cache/k", "/opt/keep/k", "/home/users/other", "/home/other"):
            with self.subTest(ok=keep):
                self.assertIsNone(pa_suite.check_keep(keep, run, run, home))

    def test_x26b_prepare_exit_is_a_setup_failure_and_falls_back(self):
        self.setenv(FAKE_PREPARE_EXIT="3")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("setup on box-1 failed", out)
        self.assertIn("prepare", out)
        line = self.lines()[-1]
        self.assertIsNone(line.get("machine"))
        self.assertIn("prepare", line.get("note"))
        self.assertIn("fake whole run on this Mac", self.output(self.run_id(out)))

    def test_x26c_probe_missing_tool_or_exit_is_a_setup_failure(self):
        for env, why in (({"FAKE_STEP_PROBE": "missing stubtool"}, "the step's probe: missing stubtool"),
                         ({"FAKE_STEP_PROBE_EXIT": "1"}, "the step's probe exited 1"),
                         ({"FAKE_STEP_PROBE": "tool stubtool relative/path 1"}, "a bad tool line"),
                         # t-123 (t-106 J1 N1): its missing lines are the reason, whatever its exit
                         ({"FAKE_STEP_PROBE": "tool stubtool /bin/sh 1.0\nmissing other", "FAKE_STEP_PROBE_EXIT": "1"},
                          "the step's probe: missing other")):
            with self.subTest(env=env):
                self.setenv(FAKE_STEP_PROBE=None, FAKE_STEP_PROBE_EXIT=None)
                self.setenv(**env)
                self.fresh_log()
                out = self.check_refused_on("probe")
                self.assertIn(why, out)
                self.assertNotIn("prepare", [c[0] for c in self.step_calls()])

    def test_x26d_each_action_has_the_scratch_home_and_the_step_variables(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        folder = os.path.realpath(self.remote_folder(run)) if os.path.exists(self.remote_folder(run)) else None
        rows = self.step_calls()
        self.assertEqual([r[0] for r in rows], ["probe", "prepare", "run"])
        want_folder = os.path.join(os.path.realpath(os.path.join(self.stub, "box-1", "tmp")), "pa-suite-" + run)
        self.assertIsNone(folder)  # cleaned
        for action, arg, cwd, home_, facts, real, step_run in rows:
            self.assertEqual(arg, want_folder, action)
            self.assertEqual(home_, want_folder + "/u", action)
            self.assertEqual(facts, want_folder + "/facts.json", action)
            self.assertEqual(real, os.environ["HOME"], action)
            self.assertEqual(step_run, want_folder, action)
            want = want_folder if action != "run" else want_folder + "/box/src/pkg"
            self.assertEqual(os.path.realpath(cwd), os.path.realpath(want) if os.path.exists(want) else want, action)
        text = self.output(run)
        self.assertIn("hc-exit 2", text)
        self.assertIn("PCF=[]", text)

    def test_x26e_a_cwd_symlink_inside_the_run_folder_is_accepted(self):
        self.snippet("mkdir -p box/src && mv w box/src/pkg && ln -s box/src/pkg here\necho 'cwd here'\n")
        code, out = self.main("--on", "box-1")
        self.assertEqual(code, 0, out)

    def test_x26f_a_relative_home_from_the_probe_is_a_setup_failure(self):
        self.setenv(HOME="relative/home")  # the stub machine's user HOME is this process's
        self.check_refused_on("HOME")
        self.assertEqual(self.step_calls(), [])


class X27Record(StepBase):
    """R13-R15: exit, record, output and build.log of a step run."""

    def test_x27a_record_and_output(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        self.assertRegex(out, r"pa-full-suite: run {} on box-1 \(\w+; Flavour x1; reachable in [0-9.]+s\)".format(run))
        line = self.lines()[-1]
        self.assertEqual(line["command"], self.command())
        self.assertEqual([p["place"] for p in line["places"]], ["box-1"])
        self.assertEqual(line["places"][0]["exit"], 0)
        self.assertIn("step:stubtool", line["tools"])
        self.assertEqual(line["tools"]["step:stub-hash"], {"path": "-", "version": "abc123"})
        self.assertEqual([(p.get("name"), p.get("place")) for p in line["parts"]], [("unit tests: test_s", "box-1")])
        step = line["step"]
        self.assertEqual(step["facts"], {"flavour": "x1"})
        self.assertEqual(step["keep"], "created")
        self.assertEqual(step["homeExceptions"], ["stubtool"])
        self.assertRegex(step["sha256"], r"^[0-9a-f]{64}$")
        text = self.output(run)
        self.assertNotIn("=== local part", text)
        self.assertIn("=== places: box-1 ({}) exit 0 -> exit 0".format(line["os"]), text)
        self.assertRegex(text, r"=== step: Flavour x1; workspace created in [0-9.]+s")
        self.assertIn("on box-1 (", self.build_log())
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evidence", "t-1", "full-suite-{}-local.out".format(run))))
        code, out = self.main("--again")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1]["step"]["keep"], "reused")
        self.assertIn("workspace reused", self.output(self.run_id(out)))

    def test_x27b_the_exit_is_the_step_runs(self):
        self.setenv(FAKE_STEP_EXIT="3")
        code, out = self.main()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.lines()[-1]["exit"], 3)
        self.assertIn("exit 3 -> exit 3", self.output(self.run_id(out)))

    def test_x27c_no_local_part_runs(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        text = self.output(run)
        self.assertIn("stub step run in ", text)  # t-123 (t-106 J1 N2): it is a step run
        self.assertNotIn("fake local part", text)
        self.assertNotIn("this Mac", out.splitlines()[-1])
        local = os.path.join(self.dir, "evidence", "t-1", "full-suite-{}-local.out".format(run))
        self.assertFalse(os.path.exists(local), pa.read_text(local))  # no --only-integration child ran

    def test_x27d_lost_machine_is_124(self):
        self.setenv(STUB_HC_FAIL="lost:box-1", FAKE_GO=os.path.join(self.tmp, "go"))
        code, out = self.main()
        self.assertEqual(code, 124, out)
        self.assertIn("machine box-1 lost after", self.output(self.run_id(out)))
        self.assertEqual(self.lines()[-1]["exit"], 124)

    def test_x27e_term_cleans_and_exits_143(self):
        self.setenv(FAKE_GO=os.path.join(self.tmp, "go"))
        p, log = self.background()
        self.assertTrue(self.until(lambda: RUN.search(pa.read_text(log) or "")), pa.read_text(log))
        run = self.run_id(pa.read_text(log))
        self.assertTrue(self.until(lambda: "stub step run" in (self.output(run) or "")), pa.read_text(log))
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=60), 143, pa.read_text(log))
        self.assertFalse(os.path.exists(self.remote_folder(run)))
        self.assertEqual(self.lines(), [])


class X28Cleanup(StepBase):
    """R16: the run folder (the step's layout inside it) is removed; the kept folder never is."""

    def test_x28_run_folder_removed_keep_left(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        self.assertFalse(os.path.exists(self.remote_folder(run)))
        self.assertTrue(os.path.isfile(os.path.join(self.keep_dir, "made")))
        rm = [c for c in self.calls() if c[0] == "exec" and "-rf" in c]
        self.assertEqual(rm[-1][-1], "/tmp/pa-suite-" + run)
        for c in self.calls():
            self.assertNotIn(self.keep_dir, " ".join(c))


class X29Generic(unittest.TestCase):
    """R17: no workspace tool's words in the public tool, its tests or docs; the docs name tests.remoteFull."""
    WORDS = ["bra" + "zil", "package" + "info", "version" + "set", "event" + "id", "tool" + "box"]

    def test_x29a_no_profile_terms(self):
        for rel in ("runtime/tools/pa_suite.py", "tests/test_pa_suite_remote.py", "tests/stub-hc", "README.md"):
            with open(os.path.join(REPO, rel)) as f:
                text = f.read().lower()
            for w in self.WORDS:
                self.assertNotIn(w, text, rel)

    def test_x29b_docs(self):
        with open(os.path.join(REPO, "README.md")) as f:
            readme = " ".join(f.read().split())
        self.assertIn("remoteFull", readme)
        for word in ("probe", "prepare", "PA_STEP_FACTS", "PA_STEP_REAL_HOME", "kept created"):
            self.assertIn(word, readme)
        doc = " ".join(pa_suite.__doc__.split())
        for word in ("remoteFull", "facts", "prepare", "kept"):
            self.assertIn(word, doc)


class X30NoStepUnchanged(Remote):
    """Today's remote runs, with no remoteFull: the probe argv byte-equal to PROBE (t-202 changed PROBE's text: the
    login shell's PATH, each tool's real executable), no step key."""

    def test_x30_probe_and_record_unchanged(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        probes = [c for c in self.calls() if c[0] == "exec" and "uname" in c[-1]]
        self.assertEqual(probes[0], ["exec", "--on", "box-1", "--timeout", "30", "--", "sh", "-c", pa_suite.PROBE])
        line = self.lines()[-1]
        self.assertNotIn("step", line)
        self.assertEqual([p["place"] for p in line["places"]], ["box-1", "local"])
        run_call = [c for c in self.calls() if c[0] == "run"][0]
        self.assertEqual(run_call[run_call.index("--cwd") + 1], "/tmp/pa-suite-{}/w".format(run))
        self.assertEqual(run_call[-1], pa_suite.run_script("/tmp/pa-suite-" + run, line["tools"]))


def dead_pid():
    """The pid of a process that has ended (reaped)."""
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def remote_sh(stub, machine="box-1"):
    """The pid of the run's sh in the fake machine's one running terminal (the supervisor's child), or None."""
    folder = os.path.join(stub, machine, "terminals")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        try:
            with open(os.path.join(folder, name)) as f:
                supervisor = json.load(f).get("pid")
        except (OSError, ValueError):
            continue
        if supervisor:
            out = subprocess.run(["pgrep", "-P", str(supervisor)], stdout=subprocess.PIPE,
                                 universal_newlines=True).stdout.split()
            if out:
                return int(out[0])
    return None


class X31Dead(Remote):
    """t-103 R5: the run's sh there killed without writing its code, while the machine answers: the run ends within a
    few polls with 124 and the note, not after REMOTE_TIMEOUT; a code written is still read (AC5.3)."""

    def test_x31a_a_killed_remote_run_ends_at_once_with_124(self):
        self.setenv(FAKE_GO=os.path.join(self.tmp, "go"))
        p, log = self.background()
        self.assertTrue(self.until(lambda: RUN.search(pa.read_text(log) or "")), pa.read_text(log))
        run = self.run_id(pa.read_text(log))
        self.assertTrue(self.until(lambda: "fake remote part" in (self.output(run) or "")), pa.read_text(log))
        pid = self.until(lambda: remote_sh(self.stub))
        self.assertTrue(pid, os.listdir(os.path.join(self.stub, "box-1")))
        os.kill(pid, signal.SIGKILL)
        began = time.time()
        try:
            code = p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.fail("still waiting {:.0f} s after the run there was killed: {}".format(time.time() - began,
                                                                                      pa.read_text(log)))
        self.assertEqual(code, 124, pa.read_text(log))
        self.assertIn("the run on box-1 ended without an exit code after", self.output(run))
        self.assertIn("ended without an exit code", self.progress(run).get("note") or "")
        self.assertEqual(self.progress(run).get("exit"), 124)
        line = self.lines()[-1]
        self.assertEqual((line["exit"], line["places"][0]["place"], line["places"][0]["exit"]), (124, "box-1", 124))
        self.assertFalse(os.path.exists(self.remote_folder(run)))
        self.assertTrue(self.progress(run).get("cleaned"))

    def watcher_on(self, pid, code=None):
        run = "abcdef012345"
        folder = self.remote_folder(run)
        os.makedirs(folder)
        write(os.path.join(folder, "out"), "a line\n")
        write(os.path.join(folder, "pid"), "{}\n".format(pid))
        if code is not None:
            write(os.path.join(folder, "code"), "{}\n".format(code))
        w = pa_suite.RemoteWatcher("box-1", "/tmp/pa-suite-" + run, os.path.join(self.tmp, "w.out"), None, None)
        w.tick()
        return w

    def test_x31b_a_run_that_wrote_its_code_and_ended_is_not_dead(self):
        w = self.watcher_on(dead_pid(), 0)
        self.assertEqual(w.code, 0)
        self.assertIsNone(getattr(w, "dead", None))

    def test_x31c_a_live_pid_without_a_code_is_still_running(self):
        w = self.watcher_on(os.getpid())
        self.assertIsNone(w.code)
        self.assertIsNone(getattr(w, "dead", None))

    def test_x31d_a_dead_pid_without_a_code_is_dead(self):
        w = self.watcher_on(dead_pid())
        self.assertIsNone(w.code)
        self.assertIsNotNone(getattr(w, "dead", None))


class X32Partial(Remote):
    """t-103 R6: the last copy is read again once when it fails or is short; still short: partial, no remote parts,
    the exit is the run's own."""

    def test_x32a_a_failed_last_read_is_retried(self):
        self.setenv(STUB_HC_FAIL="fullfail:1", FAKE_LINES="50")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        text = self.output(run)
        self.assertNotIn("the last read of the remote output failed", text)
        self.assertIn("line 49\n", text)
        line = self.lines()[-1]
        self.assertNotIn("partial", line)
        self.assertNotIn("note", line)
        self.assertEqual(sorted(p["name"] for p in line["parts"] if p["place"] == "box-1"),
                         ["unit tests: test_a", "unit tests: test_b"])

    def test_x32b_a_short_last_copy_twice_is_partial(self):
        self.setenv(STUB_HC_FAIL="fullshort", FAKE_LINES="50")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        line = self.lines()[-1]
        self.assertIs(line.get("partial"), True, line)
        self.assertIn("copied", line.get("note") or "")
        self.assertEqual([p for p in line["parts"] if p["place"] == "box-1"], [], line["parts"])
        self.assertEqual([p["name"] for p in line["parts"] if p["place"] == "local"],
                         ["pa-session integration (private hc core)"])
        self.assertEqual(line["places"][0]["exit"], 0)
        self.assertIn("copied", self.output(run))

    def test_x32c_a_short_copy_keeps_a_failing_runs_exit(self):
        self.setenv(STUB_HC_FAIL="fullshort", FAKE_REMOTE_EXIT="1")
        code, out = self.main()
        self.assertEqual(code, 1, out)
        line = self.lines()[-1]
        self.assertIs(line.get("partial"), True, line)
        self.assertEqual(line["exit"], 1)


class X33Leftover(Remote):
    """t-103 R7: setup fails and the folder's rm -rf fails too: the row keeps `leftover` (not `cleaned`), and the next
    run on that machine removes it; a cleanup that worked is `cleaned` as before."""

    def test_x33a_a_failed_cleanup_is_left_for_the_next_run(self):
        self.setenv(STUB_HC_FAIL="match:clone,match:rm -rf")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        self.assertIn("now on this Mac", out)
        row = self.progress(run)
        self.assertNotEqual(row.get("cleaned"), True, row)
        self.assertEqual(row.get("leftover"), {"machine": "box-1", "folder": "/tmp/pa-suite-" + run, "terminal": None})
        self.assertTrue(os.path.isdir(self.remote_folder(run)))
        self.setenv(STUB_HC_FAIL=None)
        code, out = self.main("--again")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1].get("machine"), "box-1")
        self.assertFalse(os.path.exists(self.remote_folder(run)))
        row = self.progress(run)
        self.assertIs(row.get("cleaned"), True, row)
        self.assertFalse(row.get("leftover"), row)

    def test_x33b_a_cleanup_that_worked_is_cleaned(self):
        self.setenv(STUB_HC_FAIL="match:clone")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        row = self.progress(self.run_id(out))
        self.assertIs(row.get("cleaned"), True, row)
        self.assertFalse(row.get("leftover"), row)

    def test_x33c_a_leftover_names_its_machine_and_its_own_folder_only(self):
        other = "bbbbbbbbbbbb"
        os.makedirs(self.remote_folder(other))
        os.makedirs(self.remote_folder(other, "box-2"))
        dump({"run": other, "kind": "pa-full-suite", "state": "done", "pid": 1, "machine": None, "remote": None,
              "leftover": {"machine": "box-2", "folder": "/tmp/pa-suite-" + other, "terminal": None}},
             os.path.join(pa_suite.runs_dir(), other + ".json"))
        bad = "cccccccccccc"
        os.makedirs(self.remote_folder(bad))
        dump({"run": bad, "kind": "pa-full-suite", "state": "done", "pid": 1,
              "leftover": {"machine": "box-1", "folder": "/tmp/elsewhere", "terminal": None}},
             os.path.join(pa_suite.runs_dir(), bad + ".json"))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.isdir(self.remote_folder(other)))  # box-2's leftover: not this machine's
        self.assertTrue(os.path.isdir(self.remote_folder(bad)))  # a folder that is not its run's: never touched
        for c in self.calls():
            self.assertNotIn("/tmp/elsewhere", " ".join(c))


class X34SweepRunning(Remote):
    """t-103 R8: a row left `running` by a holder killed with SIGKILL (its pid dead) is swept; a live one is not."""

    def test_x34_a_dead_holders_running_row_is_swept(self):
        rows = {"dddddddddddd": dead_pid(), "eeeeeeeeeeee": os.getpid()}
        for run, pid in rows.items():
            os.makedirs(self.remote_folder(run))
            dump({"run": run, "kind": "pa-full-suite", "state": "running", "pid": pid, "machine": "box-1",
                  "place": "box-1", "remote": {"folder": "/tmp/pa-suite-" + run, "terminal": None}},
                 os.path.join(pa_suite.runs_dir(), run + ".json"))
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(self.remote_folder("dddddddddddd")))
        self.assertIs(self.progress("dddddddddddd").get("cleaned"), True)
        self.assertTrue(os.path.isdir(self.remote_folder("eeeeeeeeeeee")))
        self.assertFalse(self.progress("eeeeeeeeeeee").get("cleaned"))


class X35PreferWait(Remote):
    """t-103 R9 (t-089 VERIFY J2 M1): a machine slot that frees before PA_SUITE_PREFER_WAIT takes the run; this Mac's
    slot is not taken before then."""

    def test_x35_a_slot_that_frees_before_prefer_wait_takes_the_run(self):
        self.setenv(PA_SUITE_PREFER_WAIT="30", FAKE_MAC_SLOT=os.path.join(pa_suite.slot_dir(), "slot-0"))
        holder = self.hold(self.machine_slot("box-1"))
        timer = threading.Timer(1.5, holder.kill)
        timer.start()
        self.addCleanup(timer.cancel)
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn("waiting for a slot on box-1", out)
        self.assertNotIn("now on this Mac", out)
        self.assertEqual(self.lines()[-1].get("machine"), "box-1")
        self.assertIn("mac slot free", self.output(self.run_id(out)))


class X36SecondSignal(Remote):
    """t-103 R10: a second TERM while the first one's cleanup runs: still 143, no traceback, the folder removed."""

    def test_x36_a_second_term_during_cleanup(self):
        self.setenv(FAKE_GO=os.path.join(self.tmp, "go"), STUB_HC_FAIL="slow:kill")
        p, log = self.background()
        self.assertTrue(self.until(lambda: RUN.search(pa.read_text(log) or "")), pa.read_text(log))
        run = self.run_id(pa.read_text(log))
        self.assertTrue(self.until(lambda: "fake remote part" in (self.output(run) or "")), pa.read_text(log))
        p.send_signal(signal.SIGTERM)
        self.assertTrue(self.until(lambda: [c for c in self.calls() if c[0] == "kill"]), pa.read_text(log))
        time.sleep(0.5)  # inside the stub's 3 s kill
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=60), 143, pa.read_text(log))
        self.assertNotIn("Traceback", pa.read_text(log))
        self.assertFalse(os.path.exists(self.remote_folder(run)), pa.read_text(log))
        self.assertEqual(self.progress(run).get("exit"), 143)


class X37MachineNames(Remote):
    """t-103 R11: a machine name starts with a letter or digit: `.`, `..` and `-x` are bad entries."""

    def test_x37a_dot_dotdot_and_a_dash_are_named_once(self):
        good, bad = pa_suite.machines({"suiteMachines": [{"machine": "."}, {"machine": ".."}, {"machine": "-x"},
                                                         {"machine": "box-1"}, {"machine": "a.b"}]})
        self.assertEqual([m["machine"] for m in good], ["box-1", "a.b"])
        self.assertEqual(len(bad), 3, bad)
        self.configure([{"machine": "."}, {"machine": ".."}, {"machine": "-x"}, {"machine": "box-1"}])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        for name in ("'.'", "'..'", "'-x'"):
            self.assertEqual(out.count("machine {} is not".format(name)), 1, (name, out))
        self.assertEqual(self.lines()[-1].get("machine"), "box-1")

    def test_x37b_the_slot_folder_of_a_bad_name_is_not_a_callers(self):
        for name in (".", "..", "-x"):
            self.assertIsNone(pa_suite.MACHINE.match(name), name)
        for name in ("box-1", "a.b", "A_1", "9" * 64):
            self.assertTrue(pa_suite.MACHINE.match(name), name)
        self.assertIsNone(pa_suite.MACHINE.match("9" * 65))
        self.assertEqual(pa_suite.cleanup("-x", "abcdef012345"), ["not cleaned: bad machine or run id"])


class X38MergeParts(unittest.TestCase):
    """t-103 R12: a remote progress row's parts of a wrong shape count as absent."""

    def test_x38_wrong_shapes_are_ignored(self):
        # total/done whole numbers (not bool); failed/hung lists of names; running a list of objects (the Watcher's)
        wrong = {"total": "3", "done": True, "running": "xy", "failed": {"a": 1}, "hung": None}
        mixed = {"total": 2.5, "done": None, "running": ["r", 3], "failed": [None], "hung": "h"}
        good = {"total": 4, "done": 1, "running": [{"name": "p"}], "failed": ["f"], "hung": ["h"]}
        self.assertEqual(pa_suite.merge_parts(wrong, mixed, None, "text", good),
                         {"total": 4, "done": 1, "running": [{"name": "p"}], "failed": ["f"], "hung": ["h"]})
        self.assertEqual(pa_suite.merge_parts({"total": False, "done": 0}, {"total": 3, "done": 2}),
                         {"total": 3, "done": 2, "running": [], "failed": [], "hung": []})

    def test_x38b_the_local_watchers_running_rows_still_merge(self):
        # the local part's own Watcher writes running as a list of dicts (name, since, ...): kept
        local = {"total": 3, "done": 1, "running": [{"name": "pa-session integration 1/3", "since": 1}],
                 "failed": [], "hung": []}
        self.assertEqual(pa_suite.merge_parts(None, local)["running"], local["running"])


FAKE_PYTHON3 = r"""#!{python}
# t-103 R13: a python3 that runs the probe's -c code with sys.version_info set to FAKE_PY_VERSION
import os, sys, types
if sys.argv[1:2] != ["-c"] or not ("version_info" in sys.argv[2] or "executable" in sys.argv[2]):  # stub-hc itself
    os.execv({python!r}, [{python!r}] + sys.argv[1:])
code = sys.argv[2]
version = tuple(int(x) for x in os.environ["FAKE_PY_VERSION"].split(".")) + ("final", 0)
# t-202: the probe asks for sys.executable first: this fake names itself
sys.modules["sys"] = types.SimpleNamespace(version_info=version, exit=sys.exit, argv=sys.argv,
                                           executable=os.path.abspath(__file__))
exec(code, {{"__name__": "__main__"}})
"""


class X39Python38(Remote):
    """t-103 R13: the probe needs python3 3.8 or later (the suite's tests parse with feature_version)."""

    def fake(self, version):
        folder = os.path.join(self.tmp, "py-" + version)
        write(os.path.join(folder, "python3"), FAKE_PYTHON3.format(python=sys.executable))
        os.chmod(os.path.join(folder, "python3"), 0o755)
        self.setenv(PATH=folder + os.pathsep + os.environ["PATH"], FAKE_PY_VERSION=version)
        return os.path.join(folder, "python3")

    def test_x39a_37_is_not_reachable(self):
        path = self.fake("3.7.9")
        found = pa_suite.probe("box-1")
        self.assertFalse(found["ok"], found)
        self.assertIn("missing python3 (3.8 or later; {} is 3.7.9)".format(path), found["reason"])

    def test_x39b_38_is_reachable(self):
        path = self.fake("3.8.0")
        found = pa_suite.probe("box-1")
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["tools"]["python3"], {"path": path, "version": "3.8.0"})


class X40PlaceSeconds(Remote):
    """t-103 R15: a remote place's seconds are its own run's (t1 - t0 there), not the wall until the local part ends."""

    def test_x40_a_short_remote_part_beside_a_long_local_part(self):
        # t-165: the hold's 4 s count from the local part's own start (its marker), not from before main(): its
        # seconds are its own run's, so setup time under load must not come out of the hold
        hold, started = os.path.join(self.tmp, "hold"), os.path.join(self.tmp, "local-started")
        self.setenv(FAKE_LOCAL_HOLD=hold, FAKE_LOCAL_STARTED=started)
        done = threading.Event()

        def release():
            end = time.time() + 120
            while not os.path.exists(started) and time.time() < end and not done.is_set():
                time.sleep(0.05)
            if not done.wait(4):
                write(hold, "")
        holder = threading.Thread(target=release, daemon=True)
        holder.start()
        self.addCleanup(holder.join, 10)
        self.addCleanup(done.set)
        code, out = self.main()
        self.assertEqual(code, 0, out)
        places = {p["place"]: p for p in self.lines()[-1]["places"]}
        self.assertLessEqual(places["box-1"]["seconds"], 2, places)
        self.assertGreaterEqual(places["local"]["seconds"], 3, places)

    def test_x40b_t1_is_written_before_the_code(self):
        tools = {t: {"path": "/bin/" + t} for t in pa_suite.TOOLS}
        for script in (pa_suite.run_script("/tmp/pa-suite-abcdef012345", tools),
                       pa_suite.run_script("/tmp/pa-suite-abcdef012345", tools, command="x", cwd="w")):
            lines = script.splitlines()
            t1 = [i for i, l in enumerate(lines) if "t1" in l]
            code = [i for i, l in enumerate(lines) if "code.new" in l]
            self.assertTrue(t1 and code and t1[0] < code[0], script)
            self.assertEqual(lines[0], "echo $$ > /tmp/pa-suite-abcdef012345/pid", script)  # R5: its pid first


OLD_RUN_ALL = """#!/bin/sh
# a tests/run-all.sh from before the remote mode: no place flags
echo "fake old whole run on this Mac"
echo "  unit tests: test_a: ok (9s)"
exit 0
"""


class X41OldRunAll(Remote):
    """t-103 R16: a commit whose tests/run-all.sh has no --except-integration stays on this Mac with the reason
    (exit 2 with --on); nothing is sent."""

    def setUp(self):
        super().setUp()
        write(os.path.join(self.wt, "tests", "run-all.sh"), OLD_RUN_ALL)
        sh(self.wt, "git", "commit", "-q", "-am", "old run-all")

    def test_x41a_it_runs_here_with_the_reason(self):
        code, out = self.main()
        self.assertEqual(code, 0, out)
        run = self.run_id(out)
        self.assertIn("has no --except-integration", out)
        self.assertIn("rebase onto main", out)
        self.assertIn("fake old whole run on this Mac", self.output(run))
        self.assertEqual(self.calls(), [])  # not even a probe
        self.assertIn("rebase onto main", self.lines()[-1].get("note") or "")
        self.assertIn("rebase onto main", self.build_log())

    def test_x41b_on_is_exit_2(self):
        code, out = self.main("--on", "box-1")
        self.assertEqual(code, 2, out)
        self.assertIn("has no --except-integration", out)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.lines(), [])

    def test_x41c_a_commit_that_has_both_flags_still_goes(self):
        write(os.path.join(self.wt, "tests", "run-all.sh"), FAKE_RUN_ALL)
        sh(self.wt, "git", "commit", "-q", "-am", "new run-all")
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines()[-1].get("machine"), "box-1")


class X42Docs(unittest.TestCase):
    """t-103: README and the docstrings say what J1 changed."""

    def read(self, *path):
        with open(os.path.join(REPO, *path)) as f:
            return " ".join(f.read().split())

    def test_x42a_readme(self):
        readme = self.read("README.md")
        for words in ("ended without an exit code", "partial: true", "leftover", "python3 3.8", "=== parts",
                      "rebase onto main", "starts with a letter or digit"):
            self.assertIn(words, readme)

    def test_x42b_docstrings_and_the_exit_comment(self):
        doc = " ".join(pa_suite.__doc__.split())
        self.assertIn("python3 >= 3.8", doc)
        self.assertIn("ended without an exit code", doc)
        run = self.read("runtime", "tools", "pa_run.py")
        self.assertIn("ended without an exit code", run[run.index("Exit:"):run.index('"""', run.index("Exit:"))])
        text = self.read("tests", "run-all.sh")
        self.assertIn("ended without an exit code", text[text.index("# Exit:"):text.index("# Node:")])


class X43StubFileRead(unittest.TestCase):
    """t-165 (VERIFY L2): stub-hc's `file read --on M <path> --offset N [--limit K]`, options after the path as the
    watcher gives them, reads from line N (not the whole file from line 1) and is not counted as a whole read."""

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="t165-stub-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        path = os.path.join(self.root, "box-1", "tmp", "pa-suite-t165x", "out.log")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("".join("line {}\n".format(n) for n in range(1, 6)))

    def read(self, *args):
        env = dict(os.environ, STUB_HC_ROOT=self.root, STUB_HC_MACHINES="box-1")
        env.pop("STUB_HC_FAIL", None)
        r = subprocess.run([sys.executable, STUB, "file", "read"] + list(args), env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_x43a_offset_and_limit_after_the_path(self):
        log = "/tmp/pa-suite-t165x/out.log"
        self.assertEqual(self.read("--on", "box-1", log, "--offset", "3"), "line 3\nline 4\nline 5\n")
        self.assertEqual(self.read("--on", "box-1", log, "--offset", "2", "--limit", "2"), "line 2\nline 3\n")
        self.assertEqual(self.read("--on", "box-1", "--offset", "4", log), "line 4\nline 5\n")  # before it too
        self.assertFalse(os.path.exists(os.path.join(self.root, "box-1", "fullreads")), "an offset read is not whole")
        self.assertEqual(self.read("--on", "box-1", log), "".join("line {}\n".format(n) for n in range(1, 6)))
        self.assertTrue(os.path.exists(os.path.join(self.root, "box-1", "fullreads")), "a read without --offset is")


class X44Unexpected(Remote):
    """t-180 (t-152 RL-1): run_remote's catch-all, as pa-run's (t-117 R5): an error there that is neither SetupFailed
    nor Interrupted ends and cleans the run on the machine (folder and terminal), writes one record and one build.log
    line with exit 1 (never 0) unless the record was already written, releases the machine slot, and the first error
    is the one raised."""

    def broken_main(self, start=None, record=None):
        """pa-full-suite in this process with the RemoteWatcher's Thread.start replaced by start(real, thread) and
        pa_hooks.suite_record by record(real, ...) when given: (the error raised, the output)."""
        real_start, real_record = threading.Thread.start, pa_hooks.suite_record

        def patched(thread):
            if type(thread).__name__ == "RemoteWatcher" and start:
                return start(real_start, thread)
            return real_start(thread)
        out, saved, sys.argv = io.StringIO(), sys.argv, ["pa-full-suite"]
        threading.Thread.start = patched
        try:
            with mock.patch.object(pa_hooks, "suite_record", (lambda *a, **k: record(real_record, *a, **k)) if record
                                   else real_record), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                with self.assertRaises(RuntimeError) as caught:
                    pa_hooks.main()
        finally:
            threading.Thread.start = real_start
            sys.argv = saved
        return caught.exception, out.getvalue()

    def check_cleaned(self, run, out):
        self.assertTrue([c for c in self.calls() if c[0] == "exec" and "-rf" in c], out)  # the cleanup was tried
        self.assertFalse(os.path.exists(self.remote_folder(run)), out)
        terms = os.path.join(self.stub, "box-1", "terminals")
        self.assertEqual([n for n in os.listdir(terms) if n.endswith(".json")], [], out)
        with open(self.machine_slot("box-1"), "a+") as f:  # released: free to lock
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)

    def check_failed(self, run, out, error):
        self.check_cleaned(run, out)
        rows = self.lines()
        self.assertEqual([(r.get("run"), r["exit"], r.get("machine")) for r in rows], [(run, 1, "box-1")], rows)
        self.assertIn("pa-full-suite failed: RuntimeError: " + error, rows[0].get("note") or "", rows)
        log = [l for l in (self.build_log() or "").splitlines() if l.startswith("=== ") and " full suite: `" in l]
        self.assertEqual(len(log), 1, self.build_log())
        self.assertIn("-> exit 1 ", log[0])
        self.assertEqual((self.progress(run).get("state"), self.progress(run).get("exit")), ("done", 1))

    def test_x44a_a_watcher_start_that_raises_after_the_terminal_started(self):
        def start(real, thread):
            raise RuntimeError("can't start new thread")
        error, out = self.broken_main(start=start)
        self.assertEqual(str(error), "can't start new thread", out)
        run = self.run_id(out)
        self.check_failed(run, out, "can't start new thread")

    def test_x44b_the_last_read_that_raises_after_the_run_ended_there(self):
        def broken_final():
            raise RuntimeError("the last read broke")

        def start(real, thread):
            thread.final = broken_final
            return real(thread)
        error, out = self.broken_main(start=start)
        self.assertEqual(str(error), "the last read broke", out)
        run = self.run_id(out)
        self.check_failed(run, out, "the last read broke")

    def test_x44c_an_error_after_the_record_writes_no_second_one(self):
        def record(real, *args, **kwargs):
            real(*args, **kwargs)
            raise RuntimeError("after the record")
        error, out = self.broken_main(record=record)
        self.assertEqual(str(error), "after the record", out)
        run = self.run_id(out)
        self.check_cleaned(run, out)
        rows = self.lines()
        self.assertEqual([(r.get("run"), r["exit"]) for r in rows], [(run, 0)], rows)
        log = [l for l in (self.build_log() or "").splitlines() if l.startswith("=== ") and " full suite: `" in l]
        self.assertEqual(len(log), 1, self.build_log())
        self.assertIn("-> exit 0 ", log[0])
        self.assertEqual((self.progress(run).get("state"), self.progress(run).get("exit")), ("done", 0))


class X45LoginPath(Remote):
    """t-202: PROBE reads the machine user's login PATH (after a pid marker) ahead of the exec's, records python3's
    sys.executable and node's process.execPath, and runs every check with HOME and XDG_* at /nonexistent. The login
    shell is always a stub here (STUB_HC_SHELL; stub-hc's default is a path that does not exist)."""

    def tool(self, folder, name, body):
        path = os.path.join(self.tmp, folder, name)
        write(path, "#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def login(self, path=None, before="", after="", body=None):
        """A login shell stub: prints `before`, runs the probe's command string with PATH=path, prints `after`."""
        if body is None:
            body = before + "PATH='{}' /bin/sh -c \"$2\"\n".format(path) + after
        stub = self.tool("login", "shell-" + str(len(os.listdir(self.tmp))), body)
        self.setenv(STUB_HC_SHELL=stub)
        return stub

    def real_python(self, folder="good"):
        os.makedirs(os.path.join(self.tmp, folder), exist_ok=True)
        path = os.path.join(self.tmp, folder, "python3")
        os.symlink(sys.executable, path)
        return path

    def real_node(self, folder="good"):
        return self.tool(folder, "node", 'if [ "${1:-}" = -p ]; then echo "$0"; else echo v26.1.0; fi\n')

    def old_python(self):
        """A python3 3.7 first on the exec's PATH (the stale holder's /usr/bin/python3)."""
        path = self.tool("old", "python3", 'case "$2" in *version_info*) echo 3.7.16; exit 3 ;; '
                                           '*executable*) echo "$0"; exit 0 ;; esac\nexec "{}" "$@"\n'.format(sys.executable))
        self.setenv(PATH=os.path.dirname(path) + os.pathsep + os.environ["PATH"])
        return path

    def without(self, found):
        return {k: v for k, v in found.items() if k != "seconds"}

    def test_x45a_v1_login_path_python3_and_node_ahead_of_an_old_exec_python3(self):
        self.old_python()
        py, node = self.real_python(), self.real_node()
        self.login(os.path.dirname(py))
        found = pa_suite.probe("box-1")
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["tools"]["python3"]["path"], py, found)
        self.assertEqual(found["tools"]["python3"]["version"], "%d.%d.%d" % sys.version_info[:3], found)
        self.assertEqual(found["tools"]["node"], {"path": node, "version": "v26.1.0"}, found)
        self.assertEqual(found["tools"]["git"]["path"], shutil.which("git"), found)  # the exec's PATH as a fallback

    def test_x45b_v2_a_shim_naming_a_real_executable_records_and_runs_the_real_one(self):
        py, node = self.real_python("real"), self.real_node("real")
        self.tool("shim", "python3", 'case "$2" in *executable*) echo "{}"; exit 0 ;; esac\n'
                                     'echo shim-ran; exit 1\n'.format(py))
        self.tool("shim", "node", 'if [ "$1" = -p ]; then echo "{}"; exit 0; fi\necho shim-ran; exit 1\n'.format(node))
        self.login(os.path.join(self.tmp, "shim"))
        found = pa_suite.probe("box-1")
        self.assertTrue(found["ok"], found)
        self.assertEqual((found["tools"]["python3"]["path"], found["tools"]["node"]["path"]), (py, node), found)
        code, out = self.main()
        self.assertEqual(code, 0, out)
        text = self.output(self.run_id(out))
        self.assertNotIn("shim-ran", text)
        ran = re.search(r"python3 ran: (\S+)", text)
        self.assertTrue(ran, text)
        self.assertEqual(os.path.realpath(ran.group(1)), os.path.realpath(sys.executable), text)
        line = self.lines()[-1]
        self.assertEqual(line.get("machine"), "box-1", out)
        self.assertEqual((line["tools"]["python3"]["path"], line["tools"]["node"]["path"]), (py, node), line)

    def mise_like(self, home):
        """A mise-like shim folder (hermetic: its config is under `home`, never the developer's own): each shim reads
        ${XDG_CONFIG_HOME:-$HOME/.config}/fakemise/<tool> for the install it runs; without it python3 falls through
        to a system 3.7 and node fails, as mise's shims do (FINDINGS §2)."""
        old = self.tool("sys", "python3", 'case "$2" in *version_info*) echo 3.7.16; exit 3 ;; '
                                          '*executable*) echo "$0"; exit 0 ;; esac\nexit 1\n')
        cfg = '${XDG_CONFIG_HOME:-$HOME/.config}/fakemise/'
        self.tool("shims", "python3", 'c="{}python3"; if [ -r "$c" ]; then exec "$(cat "$c")" "$@"; fi\n'
                                      'exec "{}" "$@"\n'.format(cfg, old))
        self.tool("shims", "node", 'c="{}node"; if [ -r "$c" ]; then exec "$(cat "$c")" "$@"; fi\n'
                                   'echo "mise ERROR node is not a valid shim" >&2; exit 1\n'.format(cfg))
        py = self.real_python("installs/python/3.12/bin")
        node = self.real_node("installs/node/26.1.0/bin")
        for tool, path in (("python3", py), ("node", node)):
            write(os.path.join(home, ".config", "fakemise", tool), path + "\n")
        self.setenv(HOME=home, XDG_CONFIG_HOME=None, XDG_DATA_HOME=None, XDG_CACHE_HOME=None, XDG_STATE_HOME=None)
        return os.path.join(self.tmp, "shims"), py, node, old

    def test_x45c_v3_a_shim_that_needs_the_users_home_to_name_its_executable_resolves_to_the_install(self):
        """M1 (round 2, F2): the executable question runs with the exec's own HOME, so a mise-like shim names its
        install; only the version checks run under the moved home, on the install."""
        shims, py, node, old = self.mise_like(os.path.join(self.tmp, "user-home"))
        self.login(shims)
        found = pa_suite.probe("box-1")
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["tools"]["python3"], {"path": py, "version": "%d.%d.%d" % sys.version_info[:3]}, found)
        self.assertEqual(found["tools"]["node"], {"path": node, "version": "v26.1.0"}, found)
        self.assertNotIn(old, json.dumps(found))
        self.assertNotIn(shims, json.dumps(found))
        with self.subTest("the user's home holds no config: the fall-through is refused, never recorded"):
            self.setenv(HOME=os.path.join(self.tmp, "empty-home"))
            found = pa_suite.probe("box-1")
            self.assertFalse(found["ok"], found)
            self.assertIn("missing python3 (3.8 or later; {} is 3.7.16)".format(old), found["reason"])
            self.assertIn("node ({}/node failed: mise ERROR node is not a valid shim)".format(shims), found["reason"])

    def test_x45h_v3_a_real_executable_whose_version_check_needs_the_home_is_missing(self):
        """F3: a real executable (named by the shim, or git's command -v) that itself needs the user's home on its
        version check is missing (needs the user's home); one that fails both ways is missing (failed)."""
        needs = 'if [ "$HOME" = /nonexistent ]; then echo "error: no home for {t}" >&2; exit 1; fi\n'
        real_py = needs.format(t="python3") + 'exec "{}" "$@"\n'.format(sys.executable)
        real_node = needs.format(t="node") + 'echo v26.1.0\n'
        cases = (
            ("python3", real_py, "missing python3 ({real} needs the user's home: error: no home for python3)"),
            ("node", real_node, "missing node ({real} needs the user's home: error: no home for node)"),
            ("python3", 'echo "python3 is broken" >&2; exit 1\n', "missing python3 ({real} failed: python3 is broken)"),
            ("node", 'echo "node is broken" >&2; exit 1\n', "missing node ({real} failed: node is broken)"),
            ("python3", 'case "$2" in *version_info*) echo 3.7.16; exit 3 ;; esac\nexit 1\n',
             "missing python3 (3.8 or later; {real} is 3.7.16)"),
            ("git", needs.format(t="git") + 'echo "git version 9.9"\n',
             "missing git ({shim} needs the user's home: error: no home for git)"),
        )
        for n, (tool, body, why) in enumerate(cases):
            with self.subTest(tool=tool, n=n):
                folder = "case{}".format(n)
                real = self.tool(folder + "/real", tool, body)
                if tool == "git":
                    shim = real
                else:  # the shim names `real` (with the user's home) and runs nothing else
                    ask = "-c" if tool == "python3" else "-p"
                    shim = self.tool(folder, tool, 'if [ "$1" = {} ]; then echo "{}"; exit 0; fi\n'
                                                   'echo shim-ran; exit 1\n'.format(ask, real))
                self.login(os.path.dirname(shim))
                found = pa_suite.probe("box-1")
                self.assertFalse(found["ok"], found)
                self.assertIn(why.format(real=real, shim=shim), found["reason"])
                self.assertNotIn(tool, found["tools"], found)

    def test_x45i_l1_a_stderr_line_is_not_the_answer(self):
        """L1 (round 3): PROBE reads a tool's answer (the executable question, the version checks) from stdout only;
        a python3, node or git that writes a stderr line on every run is recorded with its stdout's path and version.
        A failing check's reason still carries its stderr (x45c, x45h)."""
        warn = 'echo "warning: {t} says something" >&2\n'
        py = self.tool("warn", "python3", warn.format(t="python3") + 'case "$2" in *executable*) echo "$0"; exit 0 ;; esac\n'
                                          'exec "{}" "$@"\n'.format(sys.executable))
        node = self.tool("warn", "node", warn.format(t="node") + 'if [ "$1" = -p ]; then echo "$0"; else echo v26.1.0; fi\n')
        git = self.tool("warn", "git", warn.format(t="git") + 'echo "git version 9.9"\n')
        self.login(os.path.join(self.tmp, "warn"))
        found = pa_suite.probe("box-1")
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["tools"]["python3"], {"path": py, "version": "%d.%d.%d" % sys.version_info[:3]}, found)
        self.assertEqual(found["tools"]["node"], {"path": node, "version": "v26.1.0"}, found)
        self.assertEqual(found["tools"]["git"], {"path": git, "version": "git version 9.9"}, found)
        self.assertNotIn("warning", json.dumps(found))
        with self.subTest("python3 3.7 that warns: the floor reason names its version, not the warning"):
            self.tool("warn", "python3", warn.format(t="python3") + 'case "$2" in *version_info*) echo 3.7.16; exit 3 ;; '
                                         '*executable*) echo "$0"; exit 0 ;; esac\nexit 1\n')
            found = pa_suite.probe("box-1")
            self.assertFalse(found["ok"], found)
            self.assertIn("missing python3 (3.8 or later; {} is 3.7.16)".format(py), found["reason"])

    def test_x45d_v4_dotfile_noise_and_fake_markers_are_not_read(self):
        py, node = self.real_python(), self.real_node()
        self.login(os.path.dirname(py),
                   before="echo Darwin-junk; echo 'tool git /x 1'; echo 'missing node'; echo 'pa-login-path:/evil'\n"
                          "echo 'pa-login-path-1:/evil'; printf 'no newline at the end'\n",
                   after="echo 'pa-login-path:/evil2'; echo 'tool python3 /evil 9'\n")
        found = pa_suite.probe("box-1")
        self.assertTrue(found["ok"], found)
        self.assertEqual((found["os"], found["arch"]), (os.uname().sysname, os.uname().machine), found)
        self.assertEqual(found["tools"]["git"]["path"], shutil.which("git"), found)
        self.assertEqual((found["tools"]["python3"]["path"], found["tools"]["node"]["path"]), (py, node), found)
        self.assertNotIn("/evil", json.dumps(found))

    def test_x45e_v5_no_login_answer_is_todays_probe(self):
        self.old_python()
        base = self.without(pa_suite.probe("box-1"))  # stub-hc's default SHELL: a path that does not exist
        self.assertFalse(base["ok"], base)
        self.assertIn("missing python3 (3.8 or later;", base["reason"])
        good = os.path.dirname(self.real_python())
        for name, body in (("exits 1", "exit 1\n"), ("no marker", "echo hello; PATH='{}' /bin/sh -c 'echo $PATH'\n".format(good)),
                           ("empty PATH", "PATH= /bin/sh -c \"$2\"\n"),
                           ("marker printed to stderr", "PATH='{}' /bin/sh -c \"$2\" >&2\n".format(good))):
            with self.subTest(name):
                self.login(body=body)
                self.assertEqual(self.without(pa_suite.probe("box-1")), base)
        with self.subTest("a missing file"):
            self.setenv(STUB_HC_SHELL=os.path.join(self.tmp, "no-such-shell"))
            self.assertEqual(self.without(pa_suite.probe("box-1")), base)
        self.assertIn('"${SHELL:-/bin/sh}" -lc', pa_suite.PROBE)  # no SHELL: /bin/sh -l (not run here: ~/.profile)

    def test_x45f_h7_an_answer_that_names_no_executable_is_missing(self):
        for n, (tool, answer) in enumerate((("python3", ""), ("python3", "relative/python3"),
                                            ("python3", "{}\n{}".format(sys.executable, sys.executable)),
                                            ("python3", "/a b/python3"), ("node", ""), ("node", "v26.1.0"))):
            with self.subTest(tool=tool, answer=answer):
                folder = "named{}".format(n)
                os.makedirs(os.path.join(self.tmp, folder))
                if tool == "node":
                    self.real_python(folder)
                p = self.tool(folder, tool, "printf '%s\\n' '{}'\n".format(answer.replace("\n", "' '")))
                self.login(os.path.join(self.tmp, folder))
                found = pa_suite.probe("box-1")
                self.assertFalse(found["ok"], found)
                self.assertIn("missing {} ({} did not name its executable)".format(tool, p), found["reason"])
                self.assertNotIn(tool, found["tools"], found)

    def test_x45g_r6_r8_home_is_the_execs_and_the_login_shell_is_never_the_developers(self):
        py = self.real_python()
        self.real_node()
        self.login(os.path.dirname(py), before="HOME=/elsewhere; export HOME\n")
        found = pa_suite.probe("box-1", home=True)
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["home"], os.environ["HOME"], found)
        self.setenv(STUB_HC_SHELL=None)
        code, out, _ = pa_suite.hc(["exec", "--on", "box-1", "--", "sh", "-c", 'printf "%s\\n" "$SHELL"'], timeout=60)
        self.assertEqual((code, out.strip()), (0, os.path.join(self.stub, "box-1", "no-login-shell")))
        self.assertNotEqual(out.strip(), os.environ.get("SHELL"))


if __name__ == "__main__":
    unittest.main()

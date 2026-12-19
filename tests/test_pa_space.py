"""pa-space: the person's list of this machine's spaces, and close/open, the mark that keeps a space off Slack's Home tab.

No hc calls and no real homes: HOME, HERDR_PA_HOME, CLAUDE_CONFIG_DIR and HERDR_APP_HOME point at a temp folder; the
registry and space folders are written by the tests, and pa.launcher_alive is replaced (which terminals are live).
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.realpath(os.path.join(HERE, "..")), "runtime", "tools")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="pa-space-"))
_HOMES = {"HERDR_PA_HOME": os.path.join(TMP, "pa"), "CLAUDE_CONFIG_DIR": os.path.join(TMP, "claude"),
          "HERDR_APP_HOME": os.path.join(TMP, "app"), "HOME": os.path.join(TMP, "home")}
_saved_env = {k: os.environ.get(k) for k in _HOMES}
_saved_mod = sys.modules.get("pa")
os.environ.update(_HOMES)
spec = importlib.util.spec_from_file_location("pa", os.path.join(TOOLS, "pa.py"))
pa = importlib.util.module_from_spec(spec)
sys.modules["pa"] = pa
spec.loader.exec_module(pa)
if _saved_mod is None:
    sys.modules.pop("pa", None)
else:
    sys.modules["pa"] = _saved_mod
for _k, _v in _saved_env.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v
assert pa.ROOT.startswith(TMP), "pa.py must use the temp homes"

HERDR = "sp" + "1" * 16
TLA = "sp" + "2" * 16
TWIN_A = "sp" + "3" * 16
TWIN_B = "sp" + "4" * 16


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class Space(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(pa.ROOT, ignore_errors=True)
        agents = [{"space": HERDR, "name": "Herdr", "terminal": "t1", "project": "/p/herdr"},
                  {"space": TLA, "name": "Learning Plan 2026", "terminal": "t2"},
                  {"space": TWIN_A, "name": "Twin", "terminal": "t3"},
                  {"space": TWIN_B, "name": "Twin", "terminal": "t4"},
                  "not an entry", {"space": "../x", "name": "Bad"}]
        for a in agents:
            if isinstance(a, dict) and pa.ID.match(a["space"]):
                os.makedirs(os.path.join(pa.ROOT, "spaces", a["space"]))
                with open(os.path.join(pa.ROOT, "spaces", a["space"], "ledger.json"), "w") as f:
                    f.write("{}")
        pa.write_json(os.path.join(pa.ROOT, "registry.json"), {"version": 1, "agents": agents})
        live = mock.patch.object(pa, "launcher_alive", lambda d, address, **kw: address in ("t1", "t3"))
        live.start()
        self.addCleanup(live.stop)

    def run_space(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        args = types.SimpleNamespace(action=argv[0], target=list(argv[1:]), json=False)
        if "--json" in argv:
            args.json, args.target = True, [w for w in argv[1:] if w != "--json"]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = pa.cmd_space(args)
            except pa.Problem as e:
                return 1, str(e)
        return code, out.getvalue()

    def registry(self):
        with open(os.path.join(pa.ROOT, "registry.json")) as f:
            return json.load(f)

    def entry(self, space):
        return next(a for a in self.registry()["agents"] if isinstance(a, dict) and a["space"] == space)

    def test_list_names_ids_state_and_agent(self):
        code, out = self.run_space("list")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "Herdr  {}  open  running".format(HERDR),
            "Learning Plan 2026  {}  open  stopped".format(TLA),
            "Twin  {}  open  running".format(TWIN_A), "Twin  {}  open  stopped".format(TWIN_B)])
        code, out = self.run_space("list", "--json")
        self.assertEqual(json.loads(out)[1], {"name": "Learning Plan 2026", "space": TLA,
                                              "state": "open", "agent": "stopped"})

    def test_close_and_open_by_name_with_spaces_by_id_and_in_any_case(self):
        before = self.registry()
        code, out = self.run_space("close", "Learning", "Plan", "2026")
        self.assertEqual(code, 0)
        self.assertIn("closed Learning Plan 2026: " + TLA, out)
        self.assertIsInstance(self.entry(TLA)["closed"], str)
        self.assertIn("{}  closed  stopped".format(TLA), self.run_space("list")[1])
        others = [a for a in self.registry()["agents"] if not (isinstance(a, dict) and a["space"] == TLA)]
        self.assertEqual(others, [a for a in before["agents"] if not (isinstance(a, dict) and a["space"] == TLA)])
        self.assertTrue(os.path.isfile(os.path.join(pa.ROOT, "spaces", TLA, "ledger.json")))  # the folder untouched
        self.assertEqual(self.run_space("open", TLA)[0], 0)
        self.assertNotIn("closed", self.entry(TLA))
        reopened = self.entry(TLA)
        self.assertIsNotNone(pa.parse_time(reopened.pop("opened")))  # a close in the app older than this is not applied
        self.assertEqual(reopened, next(a for a in before["agents"] if isinstance(a, dict) and a["space"] == TLA))
        self.assertEqual(self.run_space("close", "herdr")[0], 0)
        self.assertIn("closed", self.entry(HERDR))
        self.assertEqual(self.run_space("close", "herdr")[0], 0)  # again: still closed

    def test_an_ambiguous_or_unknown_name_is_refused(self):
        code, why = self.run_space("close", "Twin")
        self.assertEqual(code, 1)
        self.assertEqual(why, "Twin names 2 spaces: Twin ({}); Twin ({}); give its id".format(TWIN_A, TWIN_B))
        self.assertNotIn("closed", self.entry(TWIN_A))
        self.assertEqual(self.run_space("close", TWIN_B)[0], 0)  # its id is one
        self.assertIn("closed", self.entry(TWIN_B))
        self.assertNotIn("closed", self.entry(TWIN_A))
        for target in (["Nobody"], ["../x"], ["Bad"], ["-x"], ["--json"], ["sp1"], ["Herdr", "x"], ["*"]):
            with self.subTest(target=target):
                code, why = self.run_space("open", *target)
                self.assertEqual(code, 1)
        self.assertEqual(self.run_space("close")[1], "write: pa-space close <name or id>")

    def test_the_write_is_atomic_under_the_registry_lock(self):
        writes = []
        real = pa.write_json
        with mock.patch.object(pa, "write_json", lambda p, v: writes.append(p) or real(p, v)):
            self.run_space("close", "Herdr")
        self.assertEqual(writes, [os.path.join(pa.ROOT, "registry.json")])
        self.assertTrue(os.path.isfile(os.path.join(pa.ROOT, ".registry.lock")))
        self.assertFalse([n for n in os.listdir(pa.ROOT) if n.startswith("registry.json.")])

    def test_starting_a_project_agent_writes_its_entry_open_again(self):
        self.run_space("close", "Herdr")
        entry = {"space": HERDR, "name": "Herdr", "terminal": "t9"}
        pa.registry_update(lambda agents: [a for a in agents if not (isinstance(a, dict) and a.get("space") == HERDR)] +
                           [entry])  # as init_state writes it
        self.assertNotIn("closed", self.entry(HERDR))
        with open(os.path.join(TOOLS, "pa.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('entry = {k: agent.get(k) for k in ("space", "name", "project", "profile", "terminal", "tab", '
                      '"updated")}', src)  # init_state's entry carries no closed mark

    def test_init_state_records_when_its_space_opened(self):
        self.run_space("close", "Herdr")
        pa.write_json(os.path.join(pa.ROOT, "registry.json"), {"version": 1, "agents": [self.entry(HERDR)]})
        os.makedirs(os.path.join(TMP, "profile"), exist_ok=True)
        pa.init_state(HERDR, "/p/herdr", {"name": "test", "_folder": os.path.join(TMP, "profile")}, adopt=False)
        self.assertNotIn("closed", self.entry(HERDR))
        self.assertIsNotNone(pa.parse_time(self.entry(HERDR)["opened"]))


if __name__ == "__main__":
    unittest.main()

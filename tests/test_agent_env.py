"""t-201 round 2 (V-M1): tests/agent_env.py covers every agent-shell marker the person-only refusals read, so a test
that clears it runs as the person from any agent's shell. Reads the tools' constants from their source (no import)."""
import ast
import os
import unittest
from unittest import mock

import agent_env

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "runtime", "tools")
# (tool, constant): the exact names, and pa_push's prefixes
NAME_CONSTANTS = (("pa.py", "AGENT_VARS"), ("pa.py", "AGENT_ENV"), ("pa_push.py", "AGENT_VARS"),
                  ("pa_costs.py", "AGENT_MARKERS"))
PREFIX_CONSTANTS = (("pa_push.py", "AGENT_PREFIXES"),)


def constant(tool, name):
    with open(os.path.join(TOOLS, tool)) as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("{} has no {}".format(tool, name))


class AgentEnv(unittest.TestCase):
    def test_a1_every_marker_name_is_cleared(self):
        for tool, name in NAME_CONSTANTS:
            for key in constant(tool, name):
                self.assertTrue(agent_env.is_agent_key(key), (tool, name, key))

    def test_a2_every_prefix_is_cleared(self):
        for tool, name in PREFIX_CONSTANTS:
            for prefix in constant(tool, name):
                self.assertIn(prefix, agent_env.PREFIXES, (tool, name))
                for key in (prefix + "CHILD_SESSION", prefix.lower() + "x"):
                    self.assertTrue(agent_env.is_agent_key(key), key)

    def test_a3_pa_hooks_by_an_agent_names(self):
        with open(os.path.join(TOOLS, "pa_hooks.py")) as f:
            tree = ast.parse(f.read())
        fn = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "by_an_agent"][0]
        names = [ast.literal_eval(n) for n in ast.walk(fn) if isinstance(n, ast.Tuple)]
        self.assertTrue(names)
        for tup in names:
            for key in tup:
                self.assertTrue(agent_env.is_agent_key(key), key)

    def test_a4_drop_and_without(self):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_CHILD_NOTES_DIR": "/x", "codex_thread_id": "y", "CODEX_HOME": "/h",
               "CLAUDE_CONFIG_DIR": "/c", "HOME": "/u"}
        self.assertEqual(agent_env.without_agent(env), {"CLAUDE_CONFIG_DIR": "/c", "HOME": "/u"})
        self.assertEqual(agent_env.without_agent(env, keep=("CODEX_HOME",)),
                         {"CODEX_HOME": "/h", "CLAUDE_CONFIG_DIR": "/c", "HOME": "/u"})
        self.assertEqual(agent_env.agent_keys(env), ["CLAUDECODE", "CLAUDE_CODE_CHILD_NOTES_DIR", "CODEX_HOME",
                                                     "codex_thread_id"])

    def test_a5_shared_module_setups_clear_an_agents_shell(self):
        """V-M1: a module setup the person-only tests run under clears every agent-shell variable, so
        test_pa_worktree_batch's AllowFile and Caller tests (pa-worktree-allow, pa-worktree remove --standing as the
        person) pass from a Claude or Codex shell; tearDownModule gives them back."""
        import test_pa_worker
        planted = {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_CHILD_SESSION": "1",
                   "CLAUDE_CODE_CHILD_NOTES_DIR": "/nowhere", "CODEX_SANDBOX": "seatbelt", "CODEX_THREAD_ID": "x",
                   "codex_lower": "y"}
        for module in (test_pa_worker,):
            with mock.patch.dict(os.environ, planted):
                module.setUpModule()
                try:
                    self.assertEqual(agent_env.agent_keys(), [], module.__name__)
                finally:
                    module.tearDownModule()
                for k, v in planted.items():
                    self.assertEqual(os.environ.get(k), v, (module.__name__, k))


if __name__ == "__main__":
    unittest.main()

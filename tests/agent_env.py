"""The agent-shell variables a test clears before it acts as the person (t-201 round 2, V-M1).

The person-only commands (pa-worktree-allow, pa-push-allow, pa-push-main, pa-worktree remove --standing and the
refusals of pa.py, pa_hooks.py and pa_costs.py) refuse an agent's shell by its variables: the names in NAMES, and in
pa_push.caller_refusal any name starting with one of PREFIXES (case-insensitive). A test that runs one of them as the
person, with an environment taken from its own, must clear all of these, or it fails when the suite itself runs in an
agent's shell (Claude Code sets CLAUDE_CODE_CHILD_SESSION, CLAUDE_CODE_CHILD_NOTES_DIR and more; Codex sets CODEX_*).
tests/test_agent_env.py checks that NAMES and PREFIXES cover every marker the tools read.
"""
import os

NAMES = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX", "CODEX_HOME_SESSION")
PREFIXES = ("CLAUDE_CODE_", "CODEX_")


def is_agent_key(key, keep=()):
    """True for a variable an agent's shell carries (and the person's commands refuse), unless it is in keep."""
    return key not in keep and (key in NAMES or key.upper().startswith(PREFIXES))


def agent_keys(env=None, keep=()):
    """The agent-shell variables set in env (default os.environ), sorted."""
    env = os.environ if env is None else env
    return sorted(k for k in env if is_agent_key(k, keep))


def without_agent(env, keep=()):
    """A copy of env without its agent-shell variables."""
    return {k: v for k, v in env.items() if not is_agent_key(k, keep)}


def drop(saved, keep=()):
    """Pops every agent-shell variable from os.environ, recording its value in saved (for restore)."""
    for k in agent_keys(keep=keep):
        saved.setdefault(k, os.environ.get(k))
        os.environ.pop(k, None)

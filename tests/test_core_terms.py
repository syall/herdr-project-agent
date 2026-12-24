"""The generic layer (runtime/core, runtime/tools, mods/project-agent, every tracked file of the repo) names no
profile's terms.

Runs the real pa-core-check (pa.py cmd_core_check) against temp homes: the core and tools folders and the app's
mods/project-agent are links to this repo's, --repo adds every file git tracks in this repo, and the profiles are the
repo's sample profiles plus a fixture profile whose coreCheck lists terms a real profile keeps out of the generic
layer. Never reads the real ~/.config.

Run: python3 -m unittest -v tests/test_core_terms.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
PA = os.path.join(REPO, "runtime", "tools", "pa.py")

# A term a fixture profile lists, like an installed work profile does (made up, nothing of a real one). Built,
# never spelled whole, so this file passes the scan of the repo.
FIXTURE_TERM = "quux" + " meter"
FIXTURE_TERMS = [FIXTURE_TERM]


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def git(repo, *args):
    subprocess.run(["git", "-C", repo] + list(args), check=True, capture_output=True, timeout=60)


class CoreTerms(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pa-core-terms-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "pa")
        self.app = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(self.root, "profiles"))
        os.makedirs(os.path.join(self.app, "mods"))
        os.symlink(os.path.join(REPO, "runtime", "core"), os.path.join(self.root, "core"))
        os.symlink(os.path.join(REPO, "runtime", "tools"), os.path.join(self.root, "tools"))
        os.symlink(os.path.join(REPO, "mods", "project-agent"), os.path.join(self.app, "mods", "project-agent"))
        samples = os.path.join(REPO, "runtime", "profiles")
        for name in sorted(os.listdir(samples)):
            src = os.path.join(samples, name, "profile.json")
            if os.path.isfile(src):
                with open(src, encoding="utf-8") as f:
                    write_json(os.path.join(self.root, "profiles", name, "profile.json"), json.load(f))
        write_json(os.path.join(self.root, "profiles", "fixture-work", "profile.json"),
                   {"name": "fixture-work", "coreCheck": FIXTURE_TERMS})

    def core_check(self, root=None, repo=None):
        env = dict(os.environ, HERDR_PA_HOME=root or self.root, HERDR_APP_HOME=self.app,
                   CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "claude"))
        extra = ["--repo", repo] if repo is not None else []
        return subprocess.run([sys.executable, PA, "core-check"] + extra, env=env, capture_output=True, text=True,
                              timeout=120)

    def planted_root(self, name):
        root = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(root, "core"))
        os.makedirs(os.path.join(root, "tools"))
        write_json(os.path.join(root, "profiles", "fixture-work", "profile.json"), {"coreCheck": FIXTURE_TERMS})
        return root

    def checkout(self, name, files, untracked=()):
        """A git checkout holding files ({path: text}, added to the index) and untracked ones."""
        repo = os.path.join(self.tmp, name)
        os.makedirs(repo)
        git(repo, "init", "-q")
        for rel, text in files.items():
            write(os.path.join(repo, rel), text)
        git(repo, "add", "--", *files)
        for rel in untracked:
            write(os.path.join(repo, rel), "the {}\n".format(FIXTURE_TERM))
        return repo

    def test_generic_layer_has_no_profile_terms(self):
        r = self.core_check(repo=REPO)
        self.assertEqual(r.returncode, 0, "pa-core-check found profile terms:\n" + r.stderr + r.stdout)
        self.assertIn("0 profile-specific terms", r.stdout)
        self.assertIn("in 3 folders and ", r.stdout)  # core, tools and the mod were all scanned
        self.assertIn(" tracked files of " + REPO, r.stdout)

    def test_without_repo_scans_the_installed_folders_only(self):
        r = self.core_check()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("in 3 folders, 0 profile-specific terms", r.stdout)

    def test_check_finds_a_term_in_any_tracked_file(self):
        term = FIXTURE_TERM.upper()
        files = {"tests/run.mjs": "// sign in with the {}\n", "tests/stub-x": "#!/bin/sh\n# {}\n",
                 "docs/notes.md": "# Notes\nthe {} again\n", "README.md": "# Read me\n\nsee the {}\n",
                 ".hidden-config": "{}\n", "examples/deep/sample.svg": "<svg>{}</svg>\n",
                 "notes.txt.bak-x": "{}\n"}
        repo = self.checkout("checkout", {k: v.format(term) for k, v in files.items()},
                             untracked=("loose.md", "examples/loose.txt"))
        r = self.core_check(self.planted_root("planted-repo"), repo)
        self.assertNotEqual(r.returncode, 0)
        for rel, line in (("tests/run.mjs", 1), ("tests/stub-x", 2), ("docs/notes.md", 2), ("README.md", 3),
                          (".hidden-config", 1), ("examples/deep/sample.svg", 1), ("notes.txt.bak-x", 1)):
            self.assertIn("{}:{}: '{}'".format(os.path.join(repo, rel), line, term), r.stderr)
        self.assertNotIn("loose", r.stderr)  # files git does not track are not scanned
        self.assertIn("7 profile-specific term(s)", r.stderr)

    def test_repo_that_is_not_a_git_checkout_fails(self):
        repo = os.path.join(self.tmp, "not-a-checkout")
        os.makedirs(repo)
        r = self.core_check(self.planted_root("planted-empty"), repo)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(repo, r.stderr)
        self.assertIn("not a git checkout", r.stderr)

    def test_repo_that_is_empty_or_missing_fails(self):  # never falls back to the check without --repo
        for repo in ("", os.path.join(self.tmp, "no-such-folder")):
            with self.subTest(repo=repo):
                r = self.core_check(self.planted_root("planted-bad-" + str(len(repo))), repo)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn("not a git checkout", r.stderr)
                self.assertNotIn("0 profile-specific terms", r.stdout)

    def test_check_finds_a_term_in_a_tracked_file_whose_name_is_not_utf8(self):
        repo = self.checkout("checkout-bytes", {})
        name = b"notes-\xff.md"
        try:
            with open(os.path.join(os.fsencode(repo), name), "wb") as f:
                f.write("the {}\n".format(FIXTURE_TERM).encode())
        except OSError:
            self.skipTest("this file system refuses a file name that is not UTF-8")
        subprocess.run([b"git", b"-C", os.fsencode(repo), b"add", b"--", name], check=True, capture_output=True,
                       timeout=60)
        r = self.core_check(self.planted_root("planted-bytes"), repo)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(":1: '{}'".format(FIXTURE_TERM), r.stderr)
        self.assertIn("1 profile-specific term(s)", r.stderr)

    def install(self, git_checkout):
        """install.sh from a copy of this checkout into a temp home that already has the fixture profile."""
        repo, home = os.path.join(self.tmp, "repo"), os.path.join(self.tmp, "home")
        skip = shutil.ignore_patterns("__pycache__", "*.pyc", "*.bak-*", ".DS_Store", "gpui-kit.d.ts", "jsconfig.json")
        for top in ("runtime", "mods"):
            shutil.copytree(os.path.join(REPO, top), os.path.join(repo, top), ignore=skip)
        shutil.copy2(os.path.join(REPO, "install.sh"), os.path.join(repo, "install.sh"))
        if git_checkout:
            write(os.path.join(repo, "examples", "run.mjs"), "// sign in with the {}\n".format(FIXTURE_TERM))
            git(repo, "init", "-q")
            git(repo, "add", "-A")
        env = dict(os.environ, HOME=home, HERDR_PA_HOME=os.path.join(home, ".config", "herdr-pa"),
                   HERDR_APP_HOME=os.path.join(home, ".config", "herdr-app"), CLAUDE_CONFIG_DIR=os.path.join(home, "claude"))
        os.makedirs(os.path.join(env["HERDR_APP_HOME"], "mods"))
        write_json(os.path.join(env["HERDR_PA_HOME"], "profiles", "fixture-work", "profile.json"),
                   {"name": "fixture-work", "coreCheck": FIXTURE_TERMS})
        return subprocess.run(["sh", os.path.join(repo, "install.sh")], env=env, cwd=repo, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=300)

    def test_install_scans_every_tracked_file_of_the_checkout(self):
        r = self.install(git_checkout=True)
        self.assertNotEqual(r.returncode, 0, r.stdout[-2000:])
        self.assertIn("examples/run.mjs:1: '{}'".format(FIXTURE_TERM), r.stdout)

    def test_install_from_a_copy_that_is_not_a_git_checkout_still_checks_the_core(self):
        r = self.install(git_checkout=False)
        self.assertEqual(r.returncode, 0, r.stdout[-2000:])
        self.assertIn("in 3 folders, 0 profile-specific terms", r.stdout)

    def test_check_finds_a_planted_term(self):  # guard: the scan is real, so the test above cannot pass by scanning nothing
        root = self.planted_root("planted")
        with open(os.path.join(root, "tools", "x.py"), "w", encoding="utf-8") as f:
            f.write("# rows with a {}\n".format(FIXTURE_TERM.title()))
        r = self.core_check(root)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("x.py:1: '{}'".format(FIXTURE_TERM.title()), r.stderr)

    def test_check_scans_the_reference_folder(self):  # core/reference/ is walked like the rest of the core
        root = self.planted_root("planted-ref")
        os.makedirs(os.path.join(root, "core", "reference"))
        with open(os.path.join(root, "core", "reference", "push.md"), "w", encoding="utf-8") as f:
            f.write("# Push\nread the {} first\n".format(FIXTURE_TERM))
        r = self.core_check(root)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("push.md:2: '{}'".format(FIXTURE_TERM), r.stderr)


if __name__ == "__main__":
    unittest.main()

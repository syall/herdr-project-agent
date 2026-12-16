"""Unit tests for pa-reviews (t-213 C1): which change requests (CRs) and PRs belong to a space (R1), the refresh
command (R2) and reviews.json (R3).

Run: python3 -m unittest -v tests/test_pa_reviews.py
Every case runs in a mkdtemp folder: HOME and HERDR_PA_HOME point there, PATH holds only a folder of fake tools (one
script, FAKE below): `gh`, and `rv-read`, the CR reader a profile names (profile.json "reviewReader"). Each fake appends
one line per call to log.jsonl beside the folder (its argv and its environment) and answers from scenario.json. The
space's profile is profiles/p1/profile.json with the sample reviewLinks of tests/samples/review-refs.json. The tool runs
in this process (main(argv), timeouts shortened) or as a subprocess for exit codes and the usage line.
"""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.realpath(os.path.join(HERE, ".."))
TOOL = os.path.join(REPO, "runtime", "tools", "pa_reviews.py")
REFS = os.path.join(HERE, "samples", "review-refs.json")
MACHINE = socket.gethostname()
LINKS = {"id": "^RV-[0-9]{6,10}$", "url": "^https://reviews\\.example\\.com/r/(RV-[0-9]{6,10})(/rev/[0-9]{1,4})?/?$",
         "link": "https://reviews.example.com/r/{0}"}
READER = {"argv": ["rv-read", "--json"], "signIn": {"match": "(?i)sign-?in expired|run rv-login",
                                                     "line": "Review sign-in needed on {machine}: run rv-login"},
          "notFound": "(?i)not ?found|access denied"}

FAKE = r'''#!PYTHON
import json, os, sys, time
here = os.path.dirname(os.path.realpath(__file__))
root = os.path.dirname(here)
tool = os.path.basename(sys.argv[0])
scen = json.load(open(os.path.join(root, "scenario.json")))
with open(os.path.join(root, "log.jsonl"), "a") as f:
    f.write(json.dumps({"tool": tool, "argv": sys.argv[1:], "env": dict(os.environ)}) + "\n")
if tool == "gh":
    vals = {}
    for i, w in enumerate(sys.argv):
        if w in ("-f", "-F") and i + 1 < len(sys.argv) and "=" in sys.argv[i + 1]:
            k, v = sys.argv[i + 1].split("=", 1)
            vals[k] = v
    key = "%s/%s#%s" % (vals.get("owner", "").lower(), vals.get("name", "").lower(), vals.get("number"))
else:
    key = sys.argv[-1]
a = scen.get(tool, {}).get(key) or scen.get(tool, {}).get("*") or {"code": 1, "stderr": "no scenario"}
if a.get("sleep"):
    time.sleep(a["sleep"])
out = a.get("stdout", "")
sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
sys.stderr.write(a.get("stderr", ""))
sys.exit(a.get("code", 0))
'''

CR_ROW = {"title": "Add the reviews tool", "state": "open", "approvals": {"given": 1, "needed": 2}, "unresolved": 3,
          "checks": {"state": "failing", "failed": ["Analyzer X"]}, "updated": "2026-12-12T14:40:00Z"}


def reader(**kw):
    row = dict(CR_ROW)
    row.update(kw)
    return {"code": 0, "stdout": row}


def pr_answer(**kw):
    pr = {"title": "Fix it", "state": "OPEN", "isDraft": False, "merged": False, "updatedAt": "2026-12-15T10:00:00Z",
          "reviewDecision": "CHANGES_REQUESTED",
          "latestReviews": {"nodes": [{"state": "APPROVED"}, {"state": "CHANGES_REQUESTED"}, {"state": "APPROVED"}]},
          "reviewThreads": {"nodes": [{"isResolved": False}, {"isResolved": True}, {"isResolved": False}]},
          "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE", "contexts": {"nodes": [
              {"__typename": "CheckRun", "name": "unit", "status": "COMPLETED", "conclusion": "FAILURE"},
              {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
              {"__typename": "StatusContext", "context": "ci/legacy", "state": "ERROR"}]}}}}]}}
    pr.update(kw)
    return {"code": 0, "stdout": {"data": {"repository": {"pullRequest": pr}}}}


def default_scenario():
    return {"rv-read": {"*": reader()}, "gh": {"*": pr_answer()}}


def load_tool():
    spec = importlib.util.spec_from_file_location("pa_reviews", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="t213-reviews-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.pa_home = os.path.join(self.tmp, "pa")
        self.state = os.path.join(self.pa_home, "spaces", "sp1")
        self.fakes = os.path.join(self.tmp, "fakes")
        self.bin = os.path.join(self.fakes, "bin")
        for d in (self.home, self.state, self.bin, os.path.join(self.pa_home, "profiles", "p1")):
            os.makedirs(d)
        self.write(os.path.join(self.state, "agent.json"), {"space": "sp1", "profile": "p1"})
        self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": READER})
        text = FAKE.replace("PYTHON", sys.executable)
        for name in ("gh", "rv-read"):
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write(text)
            os.chmod(p, 0o755)
        self.scenario(default_scenario())
        self.env = {"HOME": self.home, "HERDR_PA_HOME": self.pa_home, "PATH": self.bin, "LANG": "C.UTF-8",
                    "T213_MARKER": "kept"}
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        self.tool = load_tool()
        self.tool.CALL_TIMEOUT = 3
        self.tool.RUN_TIMEOUT = 20

    def write(self, path, value):
        with open(path, "w") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))

    def profile(self, value):
        self.write(os.path.join(self.pa_home, "profiles", "p1", "profile.json"), value)

    def scenario(self, value):
        self.write(os.path.join(self.fakes, "scenario.json"), value)

    def ledger(self, tasks, archive=None):
        self.write(os.path.join(self.state, "ledger.json"), {"version": 1, "tasks": tasks})
        if archive is not None:
            self.write(os.path.join(self.state, "ledger-archive.json"), {"version": 1, "tasks": archive})

    def log(self):
        try:
            with open(os.path.join(self.fakes, "log.jsonl")) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def clear_log(self):
        p = os.path.join(self.fakes, "log.jsonl")
        if os.path.exists(p):
            os.remove(p)

    def run_main(self, *argv):
        return self.tool.main(list(argv) or ["refresh", self.state])

    def doc(self):
        with open(os.path.join(self.state, "reviews.json")) as f:
            return json.load(f)

    def items(self):
        return {i["key"]: i for i in self.doc()["items"]}

    def drop_reviews(self):
        p = os.path.join(self.state, "reviews.json")
        if os.path.exists(p):
            os.remove(p)

    def sub(self, *argv, env=None):
        p = subprocess.run([sys.executable, TOOL] + list(argv), env=env or self.env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        return p.returncode, p.stdout, p.stderr


def task(tid, updated="2026-12-15T00:00:00Z", cr=None, links=()):
    t = {"id": tid, "updated": updated, "links": [{"label": "x", "url": u} for u in links]}
    if cr is not None:
        t["changeRequest"] = cr
    return t


class R1Parse(Base):
    def test_r1_table_shared_with_the_panel(self):
        with open(REFS) as f:
            table = json.load(f)
        self.assertGreater(len(table["cases"]), 60)
        for part in (table, table["loose"]):
            links = self.tool.review_links({"reviewLinks": part["reviewLinks"]})
            for case in part["cases"]:
                got = self.tool.parse(case["in"], links)
                if case["key"] is None:
                    self.assertIsNone(got, repr(case["in"]))
                    continue
                self.assertIsNotNone(got, repr(case["in"]))
                self.assertEqual(got[:2], (case["key"], case["kind"]), repr(case["in"]))
                if "url" in case:
                    self.assertEqual(got[2], case["url"], repr(case["in"]))

    def test_r1_parse_refuses_non_strings(self):
        links = self.tool.review_links({"reviewLinks": LINKS})
        for v in (None, 123456, ["RV-123456"], {"url": "RV-123456"}, b"RV-123456", True):
            self.assertIsNone(self.tool.parse(v, links), repr(v))

    def test_r1_no_profile_field_means_prs_only(self):
        for prof in ({}, {"reviewLinks": None}, {"reviewLinks": "x"}, {"reviewLinks": {"id": 5}},
                     {"reviewLinks": {"id": "(", "url": "(", "link": "x"}}, None, []):
            links = self.tool.review_links(prof)
            self.assertIsNone(self.tool.parse("RV-123456", links), prof)
            self.assertIsNone(self.tool.parse("https://reviews.example.com/r/RV-123456", links), prof)
            self.assertEqual(self.tool.parse("https://github.com/a/b/pull/1", links)[0], "a/b#1")

    def test_r1_profile_pattern_cannot_yield_an_option_or_unsafe_key(self):
        loose = {"reviewLinks": {"id": "^.*$", "url": "^https://h\\.example/(.*)$", "link": "https://h.example/{0}"}}
        links = self.tool.review_links(loose)
        for bad in ("-x", "--publish", "a b", "a/b", "../x", "x\n", "%41", "", "a" * 65):
            self.assertIsNone(self.tool.parse(bad, links), repr(bad))
            self.assertIsNone(self.tool.parse("https://h.example/" + bad, links), repr(bad))
        self.assertEqual(self.tool.parse("Ab-1.2_3", links)[0], "Ab-1.2_3")

    def test_r1_url_of_a_cr_named_by_id(self):
        links = self.tool.review_links({"reviewLinks": LINKS})
        self.assertEqual(self.tool.parse("RV-123456", links), ("RV-123456", "cr", "https://reviews.example.com/r/RV-123456"))
        nolink = self.tool.review_links({"reviewLinks": {"id": LINKS["id"], "url": LINKS["url"]}})
        self.assertEqual(self.tool.parse("RV-123456", nolink), ("RV-123456", "cr", None))
        self.assertEqual(self.tool.parse("https://reviews.example.com/r/RV-123456/rev/3/", nolink),
                         ("RV-123456", "cr", "https://reviews.example.com/r/RV-123456/rev/3"))
        rows, _ = self.tool.collect([task("t-2", "2026-12-02T00:00:00Z", cr={"id": "RV-123456"}),
                                     task("t-1", "2026-12-01T00:00:00Z", links=["https://reviews.example.com/r/RV-123456"])], nolink)
        self.assertEqual(rows[0]["url"], "https://reviews.example.com/r/RV-123456")

    def test_r1_url_pattern_needs_a_host_anchor_and_links_its_host(self):
        # PA update (round 2): as the panel (t-213-panel 3b54e2e), reviewLinks.url starts with a literal
        # ^https://<host>/ and a CR link is on that host; a pattern without the anchor recognises nothing.
        for url in ("^https?://reviews\\.example\\.com/r/(RV-[0-9]{6,10})$", "https://reviews\\.example\\.com/r/(RV-[0-9]{6,10})$",
                    "^https://(?:reviews|evil)\\.example\\.com/r/(RV-[0-9]{6,10})$",
                    "^https://reviews\\.example\\.com(?:/x)?/r/(RV-[0-9]{6,10})$", "^https://reviews.example.com/r/(RV-[0-9]{6,10})$",
                    "^.*(RV-[0-9]{6,10})$", "^https://reviews\\.example\\.com:8443/r/(RV-[0-9]{6,10})$"):
            links = self.tool.review_links({"reviewLinks": {"id": LINKS["id"], "url": url}})
            self.assertIsNone(self.tool.parse("https://reviews.example.com/r/RV-123456", links), url)
            self.assertIsNone(self.tool.parse("RV-123456", links), url)
        alt = {"id": LINKS["id"], "url": "^https://reviews\\.example\\.com/|^https://evil\\.example/r/(RV-[0-9]{6,10})$"}
        self.assertIsNone(self.tool.parse("https://evil.example/r/RV-123456", self.tool.review_links({"reviewLinks": alt})))
        slash = {"id": LINKS["id"], "url": "^https://reviews\\.example\\.com\\/r\\/(RV-[0-9]{6,10})$"}
        self.assertEqual(self.tool.parse("https://reviews.example.com/r/RV-123456", self.tool.review_links({"reviewLinks": slash}))[0],
                         "RV-123456")
        other = self.tool.review_links({"reviewLinks": dict(LINKS, link="https://evil.example/r/{0}")})
        self.assertEqual(self.tool.parse("RV-123456", other), ("RV-123456", "cr", None))
        self.assertEqual(self.tool.parse("https://reviews.example.com/r/RV-123456/", other),
                         ("RV-123456", "cr", "https://reviews.example.com/r/RV-123456"))

    def test_r1_a_url_key_must_match_the_id_pattern(self):
        links = self.tool.review_links({"reviewLinks": dict(LINKS, url="^https://reviews\\.example\\.com/r/([A-Z]+-[0-9]+)$")})
        self.assertIsNone(self.tool.parse("https://reviews.example.com/r/XX-123456", links))
        self.assertEqual(self.tool.parse("https://reviews.example.com/r/RV-123456", links)[0], "RV-123456")

    def test_r1_collect_reads_change_request_and_links_and_merges_keys(self):
        tasks = [
            task("t-1", "2026-12-01T00:00:00Z", cr={"id": "RV-123456", "url": "https://reviews.example.com/r/RV-123456"}),
            task("t-2", "2026-12-02T00:00:00Z", links=["https://reviews.example.com/r/RV-123456/rev/3",
                                                       "https://github.com/Owner1/Proj/pull/7",
                                                       "https://example.com/wiki"]),
            task("t-3", "2026-12-03T00:00:00Z", links=["https://github.com/owner1/proj/pull/7/"]),
        ]
        rows, more = self.tool.collect(tasks, self.tool.review_links({"reviewLinks": LINKS}))
        self.assertEqual(more, 0)
        by = {r["key"]: r for r in rows}
        self.assertEqual(set(by), {"RV-123456", "owner1/proj#7"})
        self.assertEqual(by["RV-123456"]["tasks"], ["t-2", "t-1"])
        self.assertEqual(by["owner1/proj#7"]["tasks"], ["t-3", "t-2"])
        self.assertEqual(by["RV-123456"]["kind"], "cr")
        self.assertEqual(by["RV-123456"]["url"], "https://reviews.example.com/r/RV-123456")

    def test_r1_collect_wrong_types_are_skipped(self):
        links = self.tool.review_links({"reviewLinks": LINKS})
        bad = [
            "not a task", None, 7, ["t"],
            {"id": "t-a", "changeRequest": "RV-123456"},
            {"id": "t-b", "changeRequest": ["RV-123457"]},
            {"id": "t-c", "changeRequest": None},
            {"id": "t-d", "changeRequest": {"id": 123458, "url": {"x": 1}}},
            {"id": "t-e", "links": "https://github.com/a/b/pull/1"},
            {"id": "t-f", "links": ["https://github.com/a/b/pull/2", None, 3]},
            {"id": "t-g", "links": [{"url": 5}, {"url": None}, {"label": "no url"}]},
            {"id": 5, "changeRequest": {"id": "RV-123460"}},
            {"id": "t-h", "changeRequest": {"id": "RV-123459"}},
        ]
        rows, more = self.tool.collect(bad, links)
        self.assertEqual([r["key"] for r in rows], ["RV-123459"])
        for not_list in ("tasks", None, {"t": 1}, 5):
            self.assertEqual(self.tool.collect(not_list, links), ([], 0))

    def test_r1_at_most_50_newest_tasks_first(self):
        tasks = [task("t-%d" % i, "2026-12-%02dT%02d:00:00Z" % (1 + i // 24, i % 24), cr={"id": "RV-%d" % (100000 + i)})
                 for i in range(60)]
        rows, more = self.tool.collect(tasks, self.tool.review_links({"reviewLinks": LINKS}))
        self.assertEqual(len(rows), 50)
        self.assertEqual(more, 10)
        self.assertEqual(rows[0]["key"], "RV-100059")
        self.assertNotIn("RV-100000", [r["key"] for r in rows])


class R2Argv(Base):
    def test_r2_refused_arguments_exit_64_and_write_nothing(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        self.write(os.path.join(outside, "agent.json"), {})
        link = os.path.join(self.pa_home, "spaces", "sp-link")
        os.symlink(outside, link)
        noagent = os.path.join(self.pa_home, "spaces", "sp2")
        os.makedirs(noagent)
        afile = os.path.join(self.pa_home, "spaces", "file")
        self.write(afile, "x")
        nested = os.path.join(self.state, "inner")
        os.makedirs(nested)
        self.write(os.path.join(nested, "agent.json"), {})
        cases = [[], ["refresh"], ["refresh", ""], ["refresh", "-x"], ["refresh", "--help"], ["--help"],
                 ["show", self.state], ["refresh", "spaces/sp1"], ["refresh", self.state + "/../sp1"],
                 ["refresh", link], ["refresh", noagent], ["refresh", afile], ["refresh", nested],
                 ["refresh", self.state, "extra"], ["refresh", "--", self.state], ["refresh", outside],
                 ["refresh", self.pa_home + "/spaces"], ["refresh", self.state + "\n"]]
        for argv in cases:
            code, out, err = self.sub(*argv)
            self.assertEqual(code, 64, argv)
            self.assertEqual(len(err.strip().splitlines()), 1, (argv, err))
            self.assertEqual(out, "", argv)
        for d in (self.state, outside, noagent, nested):
            self.assertFalse(os.path.exists(os.path.join(d, "reviews.json")), d)
        self.assertEqual(self.log(), [])

    def test_r2_symlink_inside_spaces_to_a_space_is_accepted(self):
        self.ledger([])
        link = os.path.join(self.pa_home, "spaces", "sp1-link")
        os.symlink(self.state, link)
        code, out, err = self.sub("refresh", link)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.doc()["items"], [])

    def test_r2_exit_0_writes_version_1(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        code, out, err = self.sub("refresh", self.state)
        self.assertEqual(code, 0, err)
        doc = self.doc()
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["machine"], MACHINE)
        self.assertRegex(doc["written"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIsNone(doc["error"])
        self.assertIsNone(doc["warning"])
        self.assertEqual(doc["more"], 0)
        self.assertFalse(os.path.exists(os.path.join(self.state, "reviews.lock")))

    def test_r2_exit_1_when_it_cannot_write(self):
        self.ledger([])
        os.chmod(self.state, 0o555)
        self.addCleanup(os.chmod, self.state, 0o755)
        if os.access(self.state, os.W_OK):
            self.skipTest("running as a user who can write anyway")
        code, out, err = self.sub("refresh", self.state)
        self.assertEqual(code, 1)


class R2Lock(Base):
    def lock(self, pid, start):
        self.write(os.path.join(self.state, "reviews.lock"), {"pid": pid, "start": start})

    def test_r2_live_lock_runs_nothing(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.lock(os.getpid(), time.time())
        code, out, err = self.sub("refresh", self.state)
        self.assertEqual(code, 0)
        self.assertIn("already running", out + err)
        self.assertFalse(os.path.exists(os.path.join(self.state, "reviews.json")))
        self.assertEqual(self.log(), [])
        self.assertTrue(os.path.exists(os.path.join(self.state, "reviews.lock")))

    def test_r2_dead_pid_lock_is_taken_over(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.lock(p.pid, time.time())
        code, out, err = self.sub("refresh", self.state)
        self.assertEqual(code, 0, err)
        self.assertIn("RV-123456", self.items())
        self.assertFalse(os.path.exists(os.path.join(self.state, "reviews.lock")))

    def test_r2_old_lock_is_taken_over(self):
        self.ledger([])
        self.lock(os.getpid(), time.time() - 301)
        code, out, err = self.sub("refresh", self.state)
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.exists(os.path.join(self.state, "reviews.json")))

    def test_r2_broken_lock_is_taken_over_when_old(self):
        self.ledger([])
        self.write(os.path.join(self.state, "reviews.lock"), "not json")
        old = time.time() - 301
        os.utime(os.path.join(self.state, "reviews.lock"), (old, old))
        code, out, err = self.sub("refresh", self.state)
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.exists(os.path.join(self.state, "reviews.json")))


class R2Ledger(Base):
    def test_r2_missing_ledger_sets_error_and_keeps_items(self):
        prev = {"version": 1, "items": [{"key": "RV-123456", "kind": "cr", "title": "kept"}]}
        self.write(os.path.join(self.state, "reviews.json"), prev)
        self.assertEqual(self.run_main(), 0)
        doc = self.doc()
        self.assertEqual(doc["error"], "ledger.json is not readable")
        # Round 3 (REVIEW r2 F1): kept items are checked by kept(), so they are no longer written verbatim.
        self.assertEqual([(i["key"], i["kind"], i["title"]) for i in doc["items"]], [("RV-123456", "cr", "kept")])
        self.assertEqual(self.log(), [])

    def test_r2_broken_ledger_sets_error(self):
        for text in ("{", "[]", '{"tasks": 5}', "null"):
            self.write(os.path.join(self.state, "ledger.json"), text)
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.doc()["error"], "ledger.json is not readable", text)
            self.assertEqual(self.doc()["items"], [], text)

    def test_r2_missing_archive_is_no_tasks(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.assertEqual(self.run_main(), 0)
        self.assertIsNone(self.doc()["warning"])
        self.assertEqual(list(self.items()), ["RV-123456"])

    def test_r2_archive_tasks_are_read(self):
        self.ledger([], archive=[task("t-0", links=["https://github.com/a/b/pull/3"])])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["a/b#3"]["tasks"], ["t-0"])

    def test_r2_broken_archive_sets_warning(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.write(os.path.join(self.state, "ledger-archive.json"), "{broken")
        self.assertEqual(self.run_main(), 0)
        doc = self.doc()
        self.assertIsNone(doc["error"])
        self.assertIn("ledger-archive.json", doc["warning"])
        self.assertEqual(list(self.items()), ["RV-123456"])

    def test_r2_more_count(self):
        self.ledger([task("t-%d" % i, cr={"id": "RV-%d" % (200000 + i)}) for i in range(52)])
        self.scenario({"rv-read": {"*": reader(state="merged")}, "gh": {}})
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.doc()["more"], 2)
        self.assertEqual(len(self.doc()["items"]), 50)

    def test_r2_no_profile_reads_prs_only(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"}, links=["https://github.com/a/b/pull/1"])])
        for agent in ({"space": "sp1"}, {"space": "sp1", "profile": "../p1"}, {"space": "sp1", "profile": "nope"}):
            self.write(os.path.join(self.state, "agent.json"), agent)
            self.clear_log()
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(list(self.items()), ["a/b#1"], agent)
            self.assertEqual({e["tool"] for e in self.log()}, {"gh"}, agent)

    def test_r2_links_without_a_reader_list_crs_unread(self):
        self.profile({"name": "p1", "reviewLinks": LINKS})
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["error"], "no CR reader in this space's profile")
        self.assertEqual(self.log(), [])


class R2Write(Base):
    def test_r2_symlinked_reviews_json_is_replaced_as_a_link(self):
        self.ledger([])
        target = os.path.join(self.tmp, "outside.json")
        self.write(target, '{"version": 1, "items": [{"key": "RV-999999", "title": "secret"}]}')
        path = os.path.join(self.state, "reviews.json")
        os.symlink(target, path)
        self.assertEqual(self.run_main(), 0)
        self.assertFalse(os.path.islink(path))
        with open(target) as f:
            self.assertIn("secret", f.read())
        self.assertEqual(self.doc()["items"], [])
        self.assertEqual([n for n in os.listdir(self.state) if n.startswith(".reviews")], [])


class R2ReadOnly(Base):
    def test_r2_only_the_read_shapes_run_and_env_passes_through(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"}, links=["https://github.com/Own-er/re.po/pull/12"])])
        self.assertEqual(self.run_main(), 0)
        entries = self.log()
        self.assertEqual({e["tool"] for e in entries}, {"gh", "rv-read"})
        query = self.tool.PR_QUERY
        self.assertNotIn("mutation", query.lower())
        for e in entries:
            if e["tool"] == "gh":
                self.assertEqual(e["argv"], ["api", "graphql", "-f", "query=" + query, "-f", "owner=Own-er",
                                             "-f", "name=re.po", "-F", "number=12"])
            else:
                self.assertEqual(e["argv"], ["--json", "RV-123456"])
            env = {k: v for k, v in e["env"].items() if k not in ("__CF_USER_TEXT_ENCODING", "PWD", "SHLVL", "_")}
            self.assertEqual(env, self.env, e["tool"])

    def test_r2_reader_argv_tilde(self):
        tb = os.path.join(self.home, "tools")
        other = os.path.join(self.fakes, "other")
        os.makedirs(tb)
        os.makedirs(other)
        shutil.move(os.path.join(self.bin, "rv-read"), os.path.join(other, "rv-read"))
        os.symlink(os.path.join(other, "rv-read"), os.path.join(tb, "rv-read"))
        self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": dict(READER, argv=["~/tools/rv-read"])})
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.assertEqual(self.run_main(), 0)
        self.assertIsNone(self.items()["RV-123456"]["error"])
        self.assertEqual(self.log()[0]["argv"], ["RV-123456"])

    def test_r2_bad_reader_argv_reads_no_cr(self):
        for argv in ([], "rv-read", [5], ["rv-read", None], ["", "x"]):
            self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": dict(READER, argv=argv)})
            self.ledger([task("t-1", cr={"id": "RV-123456"})])
            self.drop_reviews()
            self.clear_log()
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.items()["RV-123456"]["error"], "no CR reader in this space's profile", argv)
            self.assertEqual(self.log(), [])

    def test_r2_calls_per_run(self):
        tasks = [task("t-%d" % i, cr={"id": "RV-%d" % (300000 + i)}) for i in range(3)]
        tasks += [task("t-p%d" % i, links=["https://github.com/a/b/pull/%d" % (i + 1)]) for i in range(2)]
        self.ledger(tasks)
        self.assertEqual(self.run_main(), 0)
        entries = self.log()
        self.assertEqual(len([e for e in entries if e["tool"] == "rv-read"]), 3)
        self.assertEqual(len([e for e in entries if e["tool"] == "gh"]), 2)

    def test_r2_final_rows_are_not_read_again(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"}), task("t-2", links=["https://github.com/a/b/pull/1"])])
        self.scenario({"rv-read": {"*": reader(state="merged")}, "gh": {"*": pr_answer(state="CLOSED")}})
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["RV-123456"]["state"], "merged")
        self.assertEqual(self.items()["a/b#1"]["state"], "closed")
        n = len(self.log())
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.log()), n)
        self.assertEqual(self.items()["RV-123456"]["state"], "merged")
        self.assertEqual(self.items()["a/b#1"]["tasks"], ["t-2"])

    def test_r2_no_reviews_starts_no_tool(self):
        self.ledger([task("t-1", links=["https://example.com/x"])])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.log(), [])
        self.assertEqual(self.doc()["items"], [])


class R3Rows(Base):
    def test_r3_cr_row(self):
        self.ledger([task("t-213", cr={"id": "RV-123456", "url": "https://reviews.example.com/r/RV-123456"})])
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["kind"], "cr")
        self.assertEqual(row["url"], "https://reviews.example.com/r/RV-123456")
        self.assertEqual(row["tasks"], ["t-213"])
        self.assertEqual(row["title"], "Add the reviews tool")
        self.assertEqual(row["state"], "open")
        self.assertEqual(row["approvals"], {"given": 1, "needed": 2})
        self.assertIsNone(row["decision"])
        self.assertEqual(row["unresolved"], 3)
        self.assertEqual(row["checks"], {"state": "failing", "failed": ["Analyzer X"]})
        self.assertEqual(row["updated"], "2026-12-12T14:40:00Z")
        self.assertRegex(row["fetched"], r"Z$")
        self.assertIsNone(row["error"])

    def test_r3_cr_reader_fields_with_wrong_types_are_absent(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.scenario({"rv-read": {"*": {"code": 0, "stdout": {
            "state": "draft", "title": ["x"], "approvals": "1/2", "unresolved": "3", "checks": {"state": "weird"},
            "updated": "yesterday", "extra": 1}}}})
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["state"], "draft")
        for k in ("title", "approvals", "unresolved", "checks", "updated", "error"):
            self.assertIsNone(row[k], k)
        self.assertNotIn("extra", row)
        self.scenario({"rv-read": {"*": {"code": 0, "stdout": {
            "state": "open", "approvals": {"given": True, "needed": 2}, "unresolved": -1,
            "checks": {"state": "failing", "failed": ["a", 5, "b\x1b[1m"]}}}}})
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertIsNone(row["approvals"])
        self.assertIsNone(row["unresolved"])
        self.assertEqual(row["checks"], {"state": "failing", "failed": ["a", "b[1m"]})

    def test_r3_pr_row(self):
        self.ledger([task("t-9", links=["https://github.com/Owner1/Proj/pull/12"])])
        self.assertEqual(self.run_main(), 0)
        row = self.items()["owner1/proj#12"]
        self.assertEqual(row["kind"], "pr")
        self.assertEqual(row["url"], "https://github.com/Owner1/Proj/pull/12")
        self.assertEqual(row["title"], "Fix it")
        self.assertEqual(row["state"], "open")
        self.assertEqual(row["approvals"], {"given": 2, "needed": None})
        self.assertEqual(row["decision"], "CHANGES_REQUESTED")
        self.assertEqual(row["unresolved"], 2)
        self.assertEqual(row["checks"], {"state": "failing", "failed": ["unit", "ci/legacy"]})
        self.assertEqual(row["updated"], "2026-12-15T10:00:00Z")
        self.assertIsNone(row["error"])

    def test_r3_pr_states_and_checks(self):
        self.ledger([task("t-9", links=["https://github.com/a/b/pull/1"])])
        for kw, state, checks in [
                ({"isDraft": True}, "draft", None), ({"state": "MERGED", "merged": True}, "merged", None),
                ({"state": "CLOSED"}, "closed", None),
                ({"commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]}}, "open", {"state": "none", "failed": []}),
                ({"commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS", "contexts": {"nodes": []}}}}]}},
                 "open", {"state": "passing", "failed": []}),
                ({"commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "PENDING", "contexts": {"nodes": []}}}}]}},
                 "open", {"state": "pending", "failed": []}),
                ({"reviewDecision": "SOMETHING_NEW"}, "open", None)]:
            self.drop_reviews()
            sc = default_scenario()
            sc["gh"]["*"] = pr_answer(**kw)
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0)
            row = self.items()["a/b#1"]
            self.assertEqual(row["state"], state, kw)
            if checks:
                self.assertEqual(row["checks"], checks, kw)
            if "reviewDecision" in kw:
                self.assertIsNone(row["decision"])


class R3Errors(Base):
    """Each cause: the row's line, its last good fields kept, and the other rows still read."""

    def first_run(self, tasks):
        self.ledger(tasks)
        self.assertEqual(self.run_main(), 0)
        return self.items()

    def two(self):
        return [task("t-1", cr={"id": "RV-123456"}), task("t-2", cr={"id": "RV-654321"}),
                task("t-3", links=["https://github.com/a/b/pull/1"]), task("t-4", links=["https://github.com/c/d/pull/2"])]

    def test_r3_cr_sign_in_line_from_the_profile(self):
        before = self.first_run(self.two())
        sc = default_scenario()
        sc["rv-read"]["RV-123456"] = {"code": 1, "stderr": "error: sign-in expired, run rv-login\n"}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["RV-123456"]["error"], "Review sign-in needed on %s: run rv-login" % MACHINE)
        self.assertEqual(rows["RV-123456"]["title"], before["RV-123456"]["title"])
        self.assertEqual(rows["RV-123456"]["fetched"], before["RV-123456"]["fetched"])
        self.assertIsNone(rows["RV-654321"]["error"])
        self.assertIsNone(rows["a/b#1"]["error"])

    def test_r3_gh_not_signed_in(self):
        self.first_run(self.two())
        sc = default_scenario()
        sc["gh"]["a/b#1"] = {"code": 4, "stderr": "To get started with GitHub CLI, please run:  gh auth login\n"}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["a/b#1"]["error"], "GitHub sign-in needed on %s: run gh auth login" % MACHINE)
        self.assertEqual(rows["a/b#1"]["title"], "Fix it")
        self.assertIsNone(rows["c/d#2"]["error"])
        self.assertIsNone(rows["RV-123456"]["error"])

    def test_r3_tool_missing(self):
        keep = os.path.join(self.fakes, "keep")
        for name, keys in (("gh", ("a/b#1", "c/d#2")), ("rv-read", ("RV-123456", "RV-654321"))):
            shutil.copy(os.path.join(self.bin, name), keep)
            os.remove(os.path.join(self.bin, name))
            self.ledger(self.two())
            self.assertEqual(self.run_main(), 0)
            rows = self.items()
            for k in keys:
                self.assertEqual(rows[k]["error"], "%s is not installed on %s" % (name, MACHINE), (name, k))
            for k in [k for k in rows if k not in keys]:
                self.assertIsNone(rows[k]["error"], (name, k))
            shutil.copy(keep, os.path.join(self.bin, name))
            os.chmod(os.path.join(self.bin, name), 0o755)

    def test_r3_cr_not_found(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"}), task("t-2", cr={"id": "RV-654321"})])
        sc = default_scenario()
        sc["rv-read"]["RV-123456"] = {"code": 1, "stderr": "lookup returned HTTP 400: RevisionNotFoundException\n"}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["RV-123456"]["error"], "RV-123456 not found or not visible to you")
        self.assertEqual(rows["RV-123456"]["state"], "unknown")
        self.assertIsNone(rows["RV-123456"]["fetched"])
        self.assertEqual(rows["RV-654321"]["state"], "open")

    def test_r3_cr_not_found_keeps_last_state(self):
        self.first_run([task("t-1", cr={"id": "RV-123456"})])
        sc = default_scenario()
        sc["rv-read"]["*"] = {"code": 1, "stderr": "Access denied to RV-123456\n"}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["error"], "RV-123456 not found or not visible to you")
        self.assertEqual(row["state"], "open")

    def test_r3_cr_other_failure_is_its_cleaned_line(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        sc = default_scenario()
        sc["rv-read"]["*"] = {"code": 3, "stderr": "\n  service \x1b[31munavailable\x07 now\nmore\n"}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["RV-123456"]["error"], "service [31munavailable now")
        sc["rv-read"]["*"] = {"code": 3}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["RV-123456"]["error"], "rv-read failed (exit 3)")

    def test_r3_pr_not_found(self):
        self.ledger(self.two())
        sc = default_scenario()
        sc["gh"]["a/b#1"] = {"code": 1, "stderr": "gh: Could not resolve to a Repository with the name 'a/b'.\n",
                             "stdout": '{"data":{"repository":null},"errors":[{"type":"NOT_FOUND"}]}'}
        sc["gh"]["c/d#2"] = {"code": 0, "stdout": '{"data":{"repository":{"pullRequest":null}}}'}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["a/b#1"]["error"], "a/b#1 not found or not visible to you")
        self.assertEqual(rows["c/d#2"]["error"], "c/d#2 not found or not visible to you")
        self.assertEqual(rows["a/b#1"]["state"], "unknown")
        self.assertIsNone(rows["RV-123456"]["error"])

    def test_r3_gh_rate_limit_stops_gh_for_the_run(self):
        for stderr in ("gh: API rate limit exceeded for user ID 1. (HTTP 403)\n",
                       "HTTP 429: Too Many Requests\n",
                       "HTTP 403\nX-RateLimit-Remaining: 0\n",
                       "gh: You have exceeded a secondary rate limit.\n"):
            self.clear_log()
            self.ledger(self.two())
            sc = default_scenario()
            sc["gh"] = {"*": {"code": 1, "stderr": stderr}}
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0)
            rows = self.items()
            line = "GitHub rate limit; the next refresh tries again"
            self.assertEqual(rows["a/b#1"]["error"], line, stderr)
            self.assertEqual(rows["c/d#2"]["error"], line, stderr)
            self.assertEqual(len([e for e in self.log() if e["tool"] == "gh"]), 1, stderr)
            self.assertIsNone(rows["RV-123456"]["error"])
            self.assertIsNone(rows["RV-654321"]["error"])

    def test_r3_timeouts(self):
        self.tool.CALL_TIMEOUT = 1
        line = "timed out after 1 s"  # "timed out after 30 s" at the real CALL_TIMEOUT
        self.ledger(self.two())
        sc = default_scenario()
        sc["gh"]["a/b#1"] = {"sleep": 5, "code": 0}
        sc["rv-read"]["RV-123456"] = {"sleep": 5, "code": 0}
        self.scenario(sc)
        t = time.time()
        self.assertEqual(self.run_main(), 0)
        self.assertLess(time.time() - t, 12)
        rows = self.items()
        self.assertEqual(rows["a/b#1"]["error"], line)
        self.assertEqual(rows["RV-123456"]["error"], line)
        self.assertEqual(self.tool.CALL_TIMEOUT, 1)
        self.assertIsNone(rows["RV-654321"]["error"])
        self.assertIsNone(rows["c/d#2"]["error"])

    def test_r3_timeout_stops_a_reader_whose_child_holds_the_pipe(self):
        self.tool.CALL_TIMEOUT = 1
        script = os.path.join(self.bin, "rv-read")
        with open(script, "w") as f:
            f.write("#!/bin/sh\n/bin/sleep 30 &\n/bin/sleep 30\n")
        os.chmod(script, 0o755)
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        t = time.time()
        self.assertEqual(self.run_main(), 0)
        self.assertLess(time.time() - t, 10)
        self.assertEqual(self.items()["RV-123456"]["error"], "timed out after 1 s")

    def test_r3_run_limit_leaves_the_rest_not_refreshed(self):
        before = self.first_run(self.two())
        self.tool.RUN_TIMEOUT = 2
        self.tool.CALL_TIMEOUT = 10
        sc = default_scenario()
        sc["gh"]["a/b#1"] = dict(pr_answer(title="late"), sleep=3)
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["c/d#2"]["error"], "not refreshed this run")
        self.assertEqual(rows["c/d#2"]["title"], before["c/d#2"]["title"])
        self.assertEqual(rows["c/d#2"]["fetched"], before["c/d#2"]["fetched"])

    def test_r3_cr_answer_not_understood(self):
        before = self.first_run([task("t-1", cr={"id": "RV-123456"}), task("t-2", cr={"id": "RV-654321"})])
        for out in ("not json", "[]", '{"state": "weird"}', '{"title": "no state"}', "null"):
            sc = default_scenario()
            sc["rv-read"]["RV-123456"] = {"code": 0, "stdout": out}
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0)
            rows = self.items()
            self.assertEqual(rows["RV-123456"]["error"], "CR answer not understood", out)
            self.assertIsNone(rows["RV-123456"]["approvals"], out)
            self.assertEqual(rows["RV-123456"]["title"], before["RV-123456"]["title"], out)
            self.assertIsNone(rows["RV-654321"]["error"])

    def test_r3_pr_answer_not_understood(self):
        self.ledger([task("t-1", links=["https://github.com/a/b/pull/1"])])
        for out in ("not json", '{"data": 5}', '{"data": {"repository": {"pullRequest": {"state": 5}}}}'):
            sc = default_scenario()
            sc["gh"]["*"] = {"code": 0, "stdout": out}
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.items()["a/b#1"]["error"], "GitHub answer not understood", out)

    def test_r3_error_line_is_cleaned(self):
        self.ledger([task("t-1", links=["https://github.com/a/b/pull/1"])])
        sc = default_scenario()
        sc["gh"]["*"] = {"code": 1, "stderr": "boom \x1b[31mred\x07 " + "x" * 400 + "\nsecond line\n"}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        err = self.items()["a/b#1"]["error"]
        self.assertLessEqual(len(err), 160)
        self.assertNotIn("\x1b", err)
        self.assertNotIn("\x07", err)
        self.assertNotIn("second line", err)
        self.assertTrue(err.startswith("boom"))

    def test_r3_title_is_cleaned(self):
        self.ledger([task("t-1", links=["https://github.com/a/b/pull/1"])])
        sc = default_scenario()
        sc["gh"]["*"] = pr_answer(title="a\x1b[2Jb\nc" + "y" * 500)
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        title = self.items()["a/b#1"]["title"]
        self.assertNotIn("\x1b", title)
        self.assertNotIn("\n", title)
        self.assertLessEqual(len(title), 200)


class R2Forged(Base):
    """Round 2 (REVIEW M1, L2 and the class): a wrong-typed value read from reviews.json, ledger.json,
    ledger-archive.json or reviews.lock is skipped (or the row reads 'not read'); the run never crashes."""

    WRONG = ([1], {"a": 1}, 5, 1.5, None, True, "")

    def prev(self, items):
        self.write(os.path.join(self.state, "reviews.json"), {"version": 1, "items": items})

    def test_r2_wrong_typed_previous_keys_are_skipped(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.prev([{"key": k, "kind": "cr", "state": "merged", "fetched": "2026-12-01T00:00:00Z"} for k in self.WRONG]
                  + ["row", None, [1]])
        for _ in range(2):
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.items()["RV-123456"]["state"], "open")

    def test_r2_wrong_typed_task_ids_are_skipped(self):
        bad = [dict(task("t-x", cr={"id": "RV-111111"}), id=i) for i in self.WRONG]
        self.ledger(bad + [task("t-1", cr={"id": "RV-123456"})],
                    archive=bad + [task("t-1", cr={"id": "RV-222222"}), task("t-0", cr={"id": "RV-654321"})])
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(sorted(rows), ["RV-123456", "RV-654321"])
        self.assertEqual(rows["RV-654321"]["tasks"], ["t-0"])

    def test_r2_deeply_nested_files_are_not_read(self):
        deep = "[" * 100000 + "]" * 100000
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.write(os.path.join(self.state, "reviews.json"), deep)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["RV-123456"]["state"], "open")
        self.write(os.path.join(self.state, "ledger-archive.json"), deep)
        self.assertEqual(self.run_main(), 0)
        self.assertIn("ledger-archive.json", self.doc()["warning"])
        self.write(os.path.join(self.state, "ledger.json"), deep)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.doc()["error"], "ledger.json is not readable")
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        sc = default_scenario()
        sc["rv-read"]["*"] = {"code": 0, "stdout": deep}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["RV-123456"]["error"], "CR answer not understood")

    def test_r2_final_row_with_a_wrong_fetched_is_read_again(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        for fetched in ({"x": 1}, [1], 1, True, "yes", "2026-12-01"):
            self.prev([{"key": "RV-123456", "kind": "cr", "state": "merged", "fetched": fetched}])
            self.clear_log()
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(len(self.log()), 1, fetched)
            self.assertEqual(self.items()["RV-123456"]["state"], "open", fetched)

    def test_r2_kept_fields_with_wrong_types_are_absent(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        sc = default_scenario()
        sc["rv-read"]["*"] = {"code": 3, "stderr": "down\n"}
        self.scenario(sc)
        self.prev([{"key": "RV-123456", "kind": "cr", "state": ["open"], "title": {"x": 1},
                    "approvals": {"given": "2", "needed": [1]}, "decision": ["APPROVED"], "unresolved": -1,
                    "checks": {"state": "passing", "failed": "x"}, "updated": 5, "fetched": {"t": 1},
                    "error": ["e"]}])
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["state"], "unknown")
        for k in ("title", "approvals", "decision", "unresolved", "updated", "fetched"):
            self.assertIsNone(row[k], k)
        self.assertEqual(row["checks"], {"state": "passing", "failed": []})
        self.assertEqual(row["error"], "down")
        self.prev([{"key": "RV-123456", "kind": "cr", "state": "open", "title": "t\x1b[2J" + "y" * 500,
                    "error": "e" * 500}])
        sc["rv-read"]["*"] = {"code": 0, "stdout": "not json"}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertNotIn("\x1b", row["title"])
        self.assertLessEqual(len(row["title"]), 200)

    def test_r2_missing_ledger_keeps_only_well_formed_items(self):
        good = {"key": "RV-123456", "kind": "cr", "title": "kept"}
        self.prev([good, {"key": [1]}, "x"])
        self.assertEqual(self.run_main(), 0)
        # Round 3 (REVIEW r2 F1): the kept item goes through kept() like any kept row, so it is no longer verbatim.
        self.assertEqual([(i["key"], i["title"]) for i in self.doc()["items"]], [("RV-123456", "kept")])

    def test_r2_wrong_typed_lock_values_do_not_crash_or_hold(self):
        self.ledger([])
        lock = os.path.join(self.state, "reviews.lock")
        for held in ({"pid": 10 ** 30, "start": time.time()}, {"pid": -(10 ** 30), "start": time.time()},
                     {"pid": True, "start": time.time()}, {"pid": [1], "start": time.time()},
                     {"pid": os.getpid(), "start": 10 ** 400}, {"pid": 1, "start": time.time() - 301},
                     '{"pid": 1, "start": 1e400}', {"pid": 1, "start": time.time() + 10 ** 6},
                     {"pid": 1, "start": True}):
            self.write(lock, held)
            old = time.time() - 301
            os.utime(lock, (old, old))
            self.drop_reviews()
            self.assertEqual(self.run_main(), 0, held)
            self.assertTrue(os.path.exists(os.path.join(self.state, "reviews.json")), held)


class R3Round2(Base):
    """Round 2: REVIEW L3 (stdout cap while reading), N1 (deadline-cut timeout line), N2 (relative reader path),
    N3 (non-ASCII state path), N4 (rate limit read from stderr only)."""

    def test_r3_reader_past_the_output_cap_is_stopped(self):
        script = os.path.join(self.bin, "rv-read")
        with open(script, "w") as f:
            f.write("#!%s\nimport sys, time\nsys.stdout.write('x' * (3 << 20))\nsys.stdout.flush()\ntime.sleep(30)\n"
                    % sys.executable)
        os.chmod(script, 0o755)
        self.tool.CALL_TIMEOUT = 10
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        t = time.time()
        self.assertEqual(self.run_main(), 0)
        self.assertLess(time.time() - t, 6)
        self.assertEqual(self.items()["RV-123456"]["error"], "CR answer not understood")

    def test_r3_long_stderr_is_cut_not_waited_on(self):
        script = os.path.join(self.bin, "rv-read")
        with open(script, "w") as f:
            f.write("#!%s\nimport sys\nsys.stderr.write('boom\\n' + 'e' * (3 << 20))\nsys.exit(2)\n" % sys.executable)
        os.chmod(script, 0o755)
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["RV-123456"]["error"], "boom")

    def test_r3_deadline_cut_timeout_says_its_real_limit(self):
        self.ledger([task("t-1", links=["https://github.com/a/b/pull/1"])])
        self.tool.RUN_TIMEOUT = 2
        self.tool.CALL_TIMEOUT = 10
        sc = default_scenario()
        sc["gh"]["*"] = dict(pr_answer(), sleep=5)
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["a/b#1"]["error"], "timed out after 2 s")

    def test_r3_relative_reader_path_is_refused(self):
        for argv0 in ("tools/rv-read", "./rv-read", "../bin/rv-read"):
            self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": dict(READER, argv=[argv0])})
            self.ledger([task("t-1", cr={"id": "RV-123456"})])
            self.clear_log()
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.items()["RV-123456"]["error"], "no CR reader in this space's profile", argv0)
            self.assertEqual(self.log(), [])
        self.profile({"name": "p1", "reviewLinks": LINKS,
                      "reviewReader": dict(READER, argv=[os.path.join(self.bin, "rv-read")])})
        self.assertEqual(self.run_main(), 0)
        self.assertIsNone(self.items()["RV-123456"]["error"])

    def test_r3_non_ascii_state_folder_is_accepted(self):
        folder = os.path.join(self.pa_home, "spaces", "sp-été x")
        os.makedirs(folder)
        self.write(os.path.join(folder, "agent.json"), {"space": "sp", "profile": "p1"})
        self.write(os.path.join(folder, "ledger.json"), {"version": 1, "tasks": [task("t-1", cr={"id": "RV-123456"})]})
        self.assertEqual(self.tool.main(["refresh", folder]), 0)
        with open(os.path.join(folder, "reviews.json")) as f:
            self.assertEqual([i["key"] for i in json.load(f)["items"]], ["RV-123456"])
        for bad in (folder + "\t", folder + "‮"):
            self.assertEqual(self.tool.main(["refresh", bad]), 64, bad)

    def test_r3_rate_limit_words_in_stdout_do_not_stop_gh(self):
        self.ledger([task("t-1", links=["https://github.com/a/b/pull/1"]),
                     task("t-2", links=["https://github.com/c/d/pull/2"])])
        sc = default_scenario()
        sc["gh"]["a/b#1"] = {"code": 1, "stderr": "gh: Something went wrong\n",
                             "stdout": '{"data":{"repository":{"pullRequest":{"title":"Fix the rate limit"}}}}'}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["a/b#1"]["error"], "gh: Something went wrong")
        self.assertIsNone(rows["c/d#2"]["error"])


class R3Round3(Base):
    """Round 3: REVIEW r2 F1 (items kept when ledger.json is unreadable are checked like any kept row), F2 (a deep
    profile.json), F3 (gh sign-in and not-found read from stderr only), VERIFY r2 F2 (HOST_ANCHOR host shape)."""

    def prev(self, items):
        self.write(os.path.join(self.state, "reviews.json"), {"version": 1, "items": items})

    def no_ledger(self):
        self.write(os.path.join(self.state, "ledger.json"), "not json")

    def test_r2_unreadable_ledger_checks_each_kept_item(self):
        self.no_ledger()
        self.prev([{"key": "RV-123456", "kind": "cr", "url": "javascript:alert(1)", "title": {"x": 1}, "state": "pwned",
                    "tasks": "t-1", "approvals": {"given": "1"}, "error": {"a": 1}, "decision": ["APPROVED"]},
                   {"key": "a/b#1", "kind": "pr", "url": "https://github.com/A/B/pull/1", "title": "PR\nsecond",
                    "state": "merged", "fetched": "2026-12-01T00:00:00Z", "tasks": ["t-2", 5, "", "t-3"]},
                   {"key": "a/b#2", "kind": "pr", "url": "https://github.com/c/d/pull/2", "state": "open"},
                   {"key": "a/b#3", "kind": "pr", "url": None, "state": "open"},
                   {"key": "evil", "kind": "cr", "state": "open"},
                   {"key": "RV-654321", "kind": "x", "state": "open"},
                   {"key": "RV-111111", "kind": "pr", "state": "open"}])
        self.assertEqual(self.run_main(), 0)
        doc = self.doc()
        self.assertEqual(doc["error"], "ledger.json is not readable")
        rows = {i["key"]: i for i in doc["items"]}
        self.assertEqual(sorted(rows), ["RV-123456", "a/b#1"])
        cr = rows["RV-123456"]
        self.assertEqual(cr["url"], "https://reviews.example.com/r/RV-123456")
        self.assertEqual((cr["kind"], cr["title"], cr["state"], cr["tasks"], cr["approvals"], cr["error"], cr["decision"]),
                         ("cr", None, "unknown", [], None, None, None))
        pr = rows["a/b#1"]
        self.assertEqual((pr["url"], pr["title"], pr["state"], pr["fetched"], pr["tasks"]),
                         ("https://github.com/A/B/pull/1", "PR", "merged", "2026-12-01T00:00:00Z", ["t-2", "t-3"]))
        self.assertEqual(self.log(), [])

    def test_r2_unreadable_ledger_keeps_one_item_per_key(self):
        self.no_ledger()
        self.prev([{"key": "RV-123456", "kind": "cr", "title": "first"}, {"key": "RV-123456", "kind": "cr", "title": "second"}])
        self.assertEqual(self.run_main(), 0)
        # Round 4 (VERIFY r3 F1): the normal path keeps the last row per key, so this path does too.
        self.assertEqual([(i["key"], i["title"]) for i in self.doc()["items"]], [("RV-123456", "second")])

    def test_r2_deep_profile_reads_as_no_profile(self):
        self.ledger([task("t-1", links=["https://github.com/a/b/pull/1"], cr={"id": "RV-123456"})])
        self.profile("[" * 100000 + "]" * 100000)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(sorted(self.items()), ["a/b#1"])
        self.assertIsNone(self.items()["a/b#1"]["error"])

    def test_r3_gh_sign_in_and_not_found_words_in_stdout_are_not_matched(self):
        self.ledger([task("t-1", links=["https://github.com/a/b/pull/1"]),
                     task("t-2", links=["https://github.com/a/b/pull/2"])])
        sc = default_scenario()
        sc["gh"]["a/b#1"] = {"code": 1, "stderr": "gh: Something went wrong\n",
                             "stdout": '{"data":{"repository":{"pullRequest":{"title":"Say not logged in"}}}}'}
        sc["gh"]["a/b#2"] = {"code": 1, "stderr": "gh: Something else\n",
                             "stdout": '{"data":{"repository":{"pullRequest":{"title":"Handle HTTP 404"}}}}'}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["a/b#1"]["error"], "gh: Something went wrong")
        self.assertEqual(rows["a/b#2"]["error"], "gh: Something else")

    def test_r3_reader_sign_in_and_not_found_words_in_stdout_are_not_matched(self):
        # PA follow-up (r-fix-the-class, same class as REVIEW r2 F3): a reader writes its reason on stderr.
        self.ledger([task("t-1", cr={"id": "RV-123456"}), task("t-2", cr={"id": "RV-654321"})])
        sc = default_scenario()
        sc["rv-read"]["RV-123456"] = {"code": 1, "stderr": "rv: lookup failed\n",
                                      "stdout": '{"title": "Fix: run rv-login when the sign-in expired"}'}
        sc["rv-read"]["RV-654321"] = {"code": 1, "stderr": "rv: other failure\n",
                                      "stdout": '{"title": "Page not found handling"}'}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(rows["RV-123456"]["error"], "rv: lookup failed")
        self.assertEqual(rows["RV-654321"]["error"], "rv: other failure")

    def test_r1_host_anchor_needs_a_well_formed_host(self):
        for host in ("\\.x", "x\\.", "-x\\.com", "x-\\.com", "a\\.\\.b", "a\\.-b\\.com", "a-\\.b\\.com"):
            url = "^https://%s/r/(RV-[0-9]{6,10})$" % host
            self.assertEqual(self.tool.review_links({"reviewLinks": {"id": LINKS["id"], "url": url}}), self.tool.NO_LINKS, url)
        for host in ("x", "a-b\\.c0\\.com", "1\\.2"):
            url = "^https://%s/r/(RV-[0-9]{6,10})$" % host
            self.assertNotEqual(self.tool.review_links({"reviewLinks": {"id": LINKS["id"], "url": url}}), self.tool.NO_LINKS, url)


class R2Round4(Base):
    """Round 4: the ledger-unreadable path keeps what the normal path keeps. VERIFY r3 F1 (a duplicate key keeps the
    last row, as the normal path's `previous` does), VERIFY r3 F2 (the same MAX_REVIEWS cap and `more` count), REVIEW
    r3 F1 (a CR row is dropped when the profile has no usable reviewLinks, as the normal path lists no CR then)."""

    def prev(self, items):
        self.write(os.path.join(self.state, "reviews.json"), {"version": 1, "items": items})

    def no_ledger(self):
        self.write(os.path.join(self.state, "ledger.json"), "not json")

    def dups(self):
        final = {"key": "RV-123456", "kind": "cr", "state": "merged", "fetched": "2026-12-01T00:00:00Z"}
        self.prev([dict(final, title="first"), {"key": "a/b#1", "kind": "pr", "url": "https://github.com/a/b/pull/1", "state": "open"},
                   dict(final, title="second")])

    def test_r2_duplicate_key_keeps_the_same_row_on_both_paths(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.dups()
        self.assertEqual(self.run_main(), 0)
        normal = self.items()["RV-123456"]["title"]
        self.assertEqual(normal, "second")
        self.assertEqual(self.log(), [])
        self.no_ledger()
        self.dups()
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.items()["RV-123456"]["title"], normal)

    def test_r2_duplicate_key_whose_last_row_does_not_parse_is_dropped(self):
        # The normal path takes the last row and drops its fields when its kind differs; with no ledger row to
        # list it from, the kept row is dropped (not replaced by the earlier one).
        self.no_ledger()
        self.prev([{"key": "RV-123456", "kind": "cr", "title": "first"}, {"key": "RV-123456", "kind": "pr"}])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.doc()["items"], [])

    def test_r2_unreadable_ledger_caps_items_and_counts_more(self):
        self.no_ledger()
        n = self.tool.MAX_REVIEWS + 5
        self.prev([{"key": "a/b#%d" % k, "kind": "pr", "url": "https://github.com/a/b/pull/%d" % k, "state": "open"}
                   for k in range(1, n + 1)]
                  + [{"key": "bad", "kind": "pr"}])
        self.assertEqual(self.run_main(), 0)
        doc = self.doc()
        self.assertEqual([i["key"] for i in doc["items"]], ["a/b#%d" % k for k in range(1, self.tool.MAX_REVIEWS + 1)])
        self.assertEqual(doc["more"], 5)

    def test_r2_cap_and_more_match_on_both_paths(self):
        n = self.tool.MAX_REVIEWS + 3
        self.ledger([task("t-%d" % k, updated="2026-12-%02dT00:00:00Z" % (k % 28 + 1),
                          links=["https://github.com/a/b/pull/%d" % k]) for k in range(1, n + 1)])
        self.assertEqual(self.run_main(), 0)
        normal = self.doc()
        self.assertEqual((len(normal["items"]), normal["more"]), (self.tool.MAX_REVIEWS, 3))
        self.no_ledger()
        self.assertEqual(self.run_main(), 0)
        doc = self.doc()
        self.assertEqual([i["key"] for i in doc["items"]], [i["key"] for i in normal["items"]])
        self.assertEqual(doc["more"], 0)  # the file held 50 rows: none past the cap

    def test_r2_unreadable_ledger_drops_cr_rows_without_review_links(self):
        self.no_ledger()
        self.prev([{"key": "RV-123456", "kind": "cr", "url": "https://reviews.example.com/r/RV-123456", "state": "open"},
                   {"key": "a/b#1", "kind": "pr", "url": "https://github.com/a/b/pull/1", "state": "open"}])
        for prof in ({"name": "p1"}, {"name": "p1", "reviewLinks": {"id": "("}}):
            self.profile(prof)
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(sorted(self.items()), ["a/b#1"], prof)
            self.prev([{"key": "RV-123456", "kind": "cr", "url": "https://reviews.example.com/r/RV-123456"},
                       {"key": "a/b#1", "kind": "pr", "url": "https://github.com/a/b/pull/1", "state": "open"}])

    def test_r2_normal_path_lists_no_cr_without_review_links(self):
        self.profile({"name": "p1"})
        self.ledger([task("t-1", cr={"id": "RV-123456"}, links=["https://github.com/a/b/pull/1"])])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(sorted(self.items()), ["a/b#1"])


if __name__ == "__main__":
    unittest.main()

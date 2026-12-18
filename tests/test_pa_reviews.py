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
if isinstance(a.get("seq"), list):  # the n-th call of this tool with this last word answers seq[n], the last one after
    with open(os.path.join(root, "log.jsonl")) as f:
        n = sum(1 for line in f if json.loads(line)["tool"] == tool and json.loads(line)["argv"][-1:] == sys.argv[-1:])
    a = a["seq"][min(n, len(a["seq"])) - 1]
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


THROTTLED = "(?i)rate exceeded|throttl"
THROTTLE = {"code": 1, "stderr": "pa-cr-read: Could not read RV-123456: Rate exceeded\n"}
STOP_LINE = "CR rate limit; the next refresh tries again"
OLD_FETCHED = "2026-12-01T00:00:00Z"


class ShiftClock:
    """A clock that runs with real time; sleep moves it forward without waiting and records the wait."""

    def __init__(self):
        self.offset = 0.0
        self.slept = []

    def clock(self):
        return time.time() + self.offset

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.offset += seconds


class FakeClock:
    """A clock that moves only when told: sleep and each stubbed read."""

    def __init__(self, t=1000.0):
        self.t = t
        self.slept = []

    def clock(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


class R4Throttle(Base):
    """A throttled CR read is retried after BACKOFF waits; one still throttled stops the CR reads of the run (R4, R5,
    R7). The clock and sleep are stubbed: no real wait."""

    def setUp(self):
        super().setUp()
        self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": dict(READER, throttled=THROTTLED)})
        self.clk = ShiftClock()
        self.tool.clock = self.clk.clock
        self.tool.sleep = self.clk.sleep
        self.tool.RUN_TIMEOUT = 180

    def reads(self, key):
        return len([e for e in self.log() if e["tool"] == "rv-read" and e["argv"][-1:] == [key]])

    def test_r4_two_throttles_then_an_answer(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        sc = default_scenario()
        sc["rv-read"]["RV-123456"] = {"seq": [THROTTLE, THROTTLE, reader(title="third time")]}
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(self.reads("RV-123456"), 3)
        self.assertEqual(self.clk.slept, [5, 15])
        self.assertIsNone(row["error"])
        self.assertEqual(row["title"], "third time")
        self.assertIsNotNone(row["fetched"])

    def test_r5_still_throttled_stops_the_cr_reads_and_keeps_old_fields(self):
        tasks = [task("t-1", "2026-12-15T03:00:00Z", cr={"id": "RV-123456"}),
                 task("t-2", "2026-12-15T02:00:00Z", cr={"id": "RV-654321"}),
                 task("t-3", "2026-12-15T01:00:00Z", links=["https://github.com/a/b/pull/1"])]
        self.ledger(tasks)
        self.assertEqual(self.run_main(), 0)
        before = self.items()
        self.clear_log()
        self.clk.slept = []
        sc = default_scenario()
        sc["rv-read"]["RV-123456"] = THROTTLE
        sc["gh"]["*"] = pr_answer(title="PR read again")
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        rows = self.items()
        self.assertEqual(self.reads("RV-123456"), 3)
        self.assertEqual(self.reads("RV-654321"), 0)
        self.assertEqual(self.clk.slept, [5, 15])
        for k in ("RV-123456", "RV-654321"):
            self.assertEqual(rows[k]["error"], STOP_LINE, k)
            for f in ("title", "state", "approvals", "unresolved", "checks", "updated", "fetched"):
                self.assertEqual(rows[k][f], before[k][f], (k, f))
        self.assertEqual(len([e for e in self.log() if e["tool"] == "gh"]), 1)
        self.assertIsNone(rows["a/b#1"]["error"])
        self.assertEqual(rows["a/b#1"]["title"], "PR read again")

    def test_r4_throttle_texts_are_retried(self):
        for stderr in ("pa-cr-read: Could not read RV-123456: Rate exceeded\n",
                       "pa-cr-read: Could not read the revision (1 failed read(s)): Rate exceeded\n",
                       "error: ThrottlingException from the service\n", "RATE EXCEEDED\n"):
            self.clear_log()
            self.drop_reviews()
            self.clk.slept = []
            self.ledger([task("t-1", cr={"id": "RV-123456"})])
            sc = default_scenario()
            sc["rv-read"]["RV-123456"] = {"code": 1, "stderr": stderr}
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.reads("RV-123456"), 3, stderr)
            self.assertEqual(self.clk.slept, [5, 15], stderr)
            self.assertEqual(self.items()["RV-123456"]["error"], STOP_LINE, stderr)

    def test_r4_not_retried(self):
        self.tool.CALL_TIMEOUT = 1
        cases = [({"code": 1, "stderr": "error: sign-in expired, run rv-login: Rate exceeded\n"},
                  "Review sign-in needed on %s: run rv-login" % MACHINE),
                 ({"code": 1, "stderr": "lookup failed: RevisionNotFoundException\n"},
                  "RV-123456 not found or not visible to you"),
                 ({"code": 2, "stderr": "service unavailable\n"}, "service unavailable"),
                 ({"code": 1, "sleep": 3, "stderr": "Rate exceeded\n"}, "timed out after 1 s"),
                 ({"code": 0, "stdout": "x" * ((1 << 20) + 10), "stderr": "Rate exceeded\n"}, "CR answer not understood"),
                 (reader(title="Rate exceeded"), None),
                 ({"code": 0, "stdout": dict(CR_ROW, title="ok"), "stderr": "Rate exceeded\n"}, None)]
        for answer, line in cases:
            self.clear_log()
            self.drop_reviews()
            self.clk.slept = []
            self.ledger([task("t-1", cr={"id": "RV-123456"})])
            sc = default_scenario()
            sc["rv-read"]["RV-123456"] = answer
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.reads("RV-123456"), 1, answer.get("stderr"))
            self.assertEqual(self.clk.slept, [], answer.get("stderr"))
            self.assertEqual(self.items()["RV-123456"]["error"], line, answer.get("stderr"))

    def test_r4_missing_reader_is_not_retried(self):
        os.remove(os.path.join(self.bin, "rv-read"))
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.clk.slept, [])
        self.assertEqual(self.items()["RV-123456"]["error"], "rv-read is not installed on %s" % MACHINE)

    def test_r4_no_usable_throttled_regex_no_retry(self):
        for value in (None, "", 1, "(", ["x"]):
            spec = dict(READER)
            if value is not None:
                spec["throttled"] = value
            self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": spec})
            self.clear_log()
            self.clk.slept = []
            self.ledger([task("t-1", cr={"id": "RV-123456"}), task("t-2", cr={"id": "RV-654321"})])
            sc = default_scenario()
            sc["rv-read"]["RV-123456"] = THROTTLE
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0, value)
            rows = self.items()
            self.assertEqual(self.reads("RV-123456"), 1, value)
            self.assertEqual(self.clk.slept, [], value)
            self.assertEqual(rows["RV-123456"]["error"], "pa-cr-read: Could not read RV-123456: Rate exceeded", value)
            self.assertIsNone(rows["RV-654321"]["error"], value)


class R4ReaderOf(Base):
    def spec(self, **kw):
        return {"reviewReader": dict(READER, **kw)}

    def test_r4_throttled_key(self):
        self.assertIsNone(self.tool.reader_of({"reviewReader": READER})["throttled"])
        for bad in ("", 1, "(", None, ["x"], True):
            self.assertIsNone(self.tool.reader_of(self.spec(throttled=bad))["throttled"], bad)
        rx = self.tool.reader_of(self.spec(throttled=THROTTLED))["throttled"]
        for text in ("Could not read CR-1: Rate exceeded", "RATE EXCEEDED", "ThrottlingException"):
            self.assertTrue(rx.search(text), text)

    def test_r6_pace_seconds_key(self):
        self.assertEqual(self.tool.reader_of({"reviewReader": READER})["pace"], 0)
        for good in (1, 0.5, 0, 10):
            self.assertEqual(self.tool.reader_of(self.spec(paceSeconds=good))["pace"], good, good)
        for bad in (10.5, -1, True, False, "1", None, float("nan"), float("inf"), [1], {}):
            self.assertEqual(self.tool.reader_of(self.spec(paceSeconds=bad))["pace"], 0, bad)

    def test_r6_pace_from_profile_json_nan_and_infinity(self):
        for text in ("NaN", "Infinity", "-Infinity", "1e400"):
            self.write(os.path.join(self.pa_home, "profiles", "p1", "profile.json"),
                       '{"name": "p1", "reviewReader": {"argv": ["rv-read"], "paceSeconds": %s}}' % text)
            self.assertEqual(self.tool.reader_of(self.tool.space_profile(self.state))["pace"], 0, text)


class R8DeadlineAndPace(Base):
    """build_items with read_cr and read_pr stubbed and a clock that moves only by sleep and the stubbed reads."""

    def setUp(self):
        super().setUp()
        self.clk = FakeClock()
        self.tool.clock = self.clk.clock
        self.tool.sleep = self.clk.sleep
        self.tool.CALL_TIMEOUT = 3
        self.calls = []  # (kind, key, start, end)
        self.answers = {}  # key -> list of read_cr results, the last repeated

    def stub(self, took=0.3):
        def read_cr(run, reader, key):
            start = self.clk.t
            self.clk.t += took
            self.calls.append(("cr", key, start, self.clk.t))
            seq = self.answers.get(key) or [(dict(CR_ROW), None, True, None)]
            n = len([c for c in self.calls if c[1] == key])
            fields, error, keep, why = seq[min(n, len(seq)) - 1]
            return (dict(fields) if fields else None), error, keep, why

        def read_pr(run, key, url):
            start = self.clk.t
            self.clk.t += 0.4
            self.calls.append(("pr", key, start, self.clk.t))
            return {"state": "open", "title": "pr"}, None, True
        self.tool.read_cr = read_cr
        self.tool.read_pr = read_pr

    def reader(self, pace=0):
        return {"argv": ["rv-read"], "signIn": None, "notFound": None, "throttled": None, "pace": pace}

    def found(self, *keys):
        out = []
        for k in keys:
            if "#" in k:
                out.append({"key": k, "kind": "pr", "url": "https://github.com/a/b/pull/1", "tasks": ["t-1"]})
            else:
                out.append({"key": k, "kind": "cr", "url": None, "tasks": ["t-1"]})
        return out

    def run_for(self, seconds):
        run = self.tool.Run("m")
        run.deadline = self.clk.t + seconds
        return run

    def throttled(self):
        return (None, "pa-cr-read: Rate exceeded", True, "throttled")

    def test_r8_throttle_with_3_s_left_does_not_wait(self):
        self.stub(took=0)
        self.answers["RV-1"] = [self.throttled()]
        old = {"RV-2": dict(CR_ROW, key="RV-2", kind="cr", fetched=OLD_FETCHED, title="old two")}
        items = self.tool.build_items(self.found("RV-1", "RV-2", "a/b#1"), old, self.run_for(3), self.reader())
        self.assertEqual(self.clk.slept, [])
        self.assertEqual([c[1] for c in self.calls], ["RV-1", "a/b#1"])
        self.assertEqual(items[0]["error"], "pa-cr-read: Rate exceeded")
        self.assertEqual(items[1]["error"], "not refreshed this run")
        self.assertEqual((items[1]["title"], items[1]["fetched"]), ("old two", OLD_FETCHED))
        self.assertIsNone(items[2]["error"])

    def test_r8_a_wait_past_the_deadline_is_not_taken(self):
        self.stub(took=0)
        self.answers["RV-1"] = [self.throttled()]
        items = self.tool.build_items(self.found("RV-1", "RV-2"), {}, self.run_for(10), self.reader())
        self.assertEqual(self.clk.slept, [5])  # 10 > 5 + 3; then 5 left, not > 15 + 3
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(items[0]["error"], "pa-cr-read: Rate exceeded")
        self.assertEqual(items[1]["error"], "not refreshed this run")

    def test_r5_retries_used_up_still_stop_with_the_stop_line(self):
        self.stub(took=0)
        self.answers["RV-1"] = [self.throttled()]
        items = self.tool.build_items(self.found("RV-1", "RV-2"), {}, self.run_for(100), self.reader())
        self.assertEqual(self.clk.slept, [5, 15])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual([i["error"] for i in items], [STOP_LINE, STOP_LINE])

    def test_r8_pace_with_0_2_s_left_is_not_refreshed(self):
        self.stub(took=1.0)
        old = {"RV-2": dict(CR_ROW, key="RV-2", kind="cr", fetched=OLD_FETCHED, title="old two")}
        items = self.tool.build_items(self.found("RV-1", "RV-2"), old, self.run_for(1.2), self.reader(pace=1))
        self.assertEqual([c[1] for c in self.calls], ["RV-1"])
        self.assertEqual(self.clk.slept, [])
        self.assertEqual(items[1]["error"], "not refreshed this run")
        self.assertEqual(items[1]["title"], "old two")
        self.assertEqual(items[1]["fetched"], OLD_FETCHED)

    def test_r6_pace_one_second_between_cr_reads_not_prs(self):
        self.stub(took=0.3)
        self.tool.build_items(self.found("RV-1", "a/b#1", "RV-2", "RV-3"), {}, self.run_for(100), self.reader(pace=1))
        crs = [c for c in self.calls if c[0] == "cr"]
        self.assertEqual(len(crs), 3)
        for prev, nxt in zip(crs, crs[1:]):
            self.assertGreaterEqual(nxt[2] - prev[3], 1 - 1e-9, (prev, nxt))
        pr = [c for c in self.calls if c[0] == "pr"][0]
        self.assertAlmostEqual(pr[2], crs[0][3])  # the PR read is not paced
        self.assertEqual(len(self.clk.slept), 2)
        self.assertAlmostEqual(self.clk.slept[0], 0.6)  # the PR's 0.4 s count toward the pace

    def test_r6_pace_counts_each_try(self):
        self.stub(took=0.3)
        self.answers["RV-1"] = [self.throttled(), (dict(CR_ROW), None, True, None)]
        self.tool.build_items(self.found("RV-1", "RV-2"), {}, self.run_for(100), self.reader(pace=1))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.clk.slept, [5, 1])  # back-off past the pace; then the pace after the second try

    def test_r6_pace_zero_never_sleeps(self):
        self.stub(took=0.3)
        self.tool.build_items(self.found("RV-1", "a/b#1", "RV-2"), {}, self.run_for(100), self.reader(pace=0))
        self.assertEqual(self.clk.slept, [])
        self.assertEqual(len(self.calls), 3)

    def test_r6_no_reader_never_sleeps(self):
        self.tool.build_items(self.found("RV-1", "RV-2"), {}, self.run_for(100), None)
        self.assertEqual(self.clk.slept, [])


class R11Discarded(Base):
    """A CR last read draft that now reads not found is a discarded draft: closed, no error (R11c)."""

    def prev(self, state, **kw):
        row = dict(CR_ROW, key="RV-123456", kind="cr", url="https://reviews.example.com/r/RV-123456", tasks=["t-1"],
                   state=state, fetched=OLD_FETCHED, error=None, **kw)
        self.write(os.path.join(self.state, "reviews.json"), {"version": 1, "items": [row]})

    def not_found(self):
        sc = default_scenario()
        sc["rv-read"]["*"] = {"code": 1, "stderr": "lookup returned HTTP 400: RevisionNotFoundException\n"}
        self.scenario(sc)

    def test_r11c_kept_draft_not_found_is_closed(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.prev("draft")
        self.not_found()
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["state"], "closed")
        self.assertIsNone(row["error"])
        self.assertNotEqual(row["fetched"], OLD_FETCHED)
        self.assertEqual(row["title"], CR_ROW["title"])
        self.assertEqual(row["approvals"], CR_ROW["approvals"])
        self.clear_log()
        self.assertEqual(self.run_main(), 0)  # a closed row is final: not read again
        self.assertEqual(self.log(), [])
        self.assertEqual(self.items()["RV-123456"]["state"], "closed")

    def test_r11c_kept_open_not_found_is_an_error(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.prev("open")
        self.not_found()
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["state"], "open")
        self.assertEqual(row["error"], "RV-123456 not found or not visible to you")
        self.assertEqual(row["fetched"], OLD_FETCHED)

    def test_r11c_no_kept_row_not_found_is_unknown(self):
        self.ledger([task("t-1", cr={"id": "RV-123456"})])
        self.not_found()
        self.assertEqual(self.run_main(), 0)
        row = self.items()["RV-123456"]
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["error"], "RV-123456 not found or not visible to you")

    def test_r11c_kept_draft_other_errors_stay_draft(self):
        self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": dict(READER, throttled=THROTTLED)})
        self.tool.clock = ShiftClock().clock
        self.tool.sleep = lambda s: None
        self.tool.CALL_TIMEOUT = 1
        for answer in ({"code": 1, "stderr": "error: sign-in expired, run rv-login\n"}, THROTTLE,
                       {"code": 0, "sleep": 3}, {"code": 3, "stderr": "service unavailable\n"}):
            self.ledger([task("t-1", cr={"id": "RV-123456"})])
            self.prev("draft")
            sc = default_scenario()
            sc["rv-read"]["*"] = answer
            self.scenario(sc)
            self.assertEqual(self.run_main(), 0)
            row = self.items()["RV-123456"]
            self.assertEqual(row["state"], "draft", answer)
            self.assertTrue(row["error"], answer)
            self.assertEqual(row["fetched"], OLD_FETCHED, answer)

    def test_r11c_hand_edited_draft_state_is_not_draft(self):
        for state in ("draft ", ["draft"], "DRAFT"):
            self.ledger([task("t-1", cr={"id": "RV-123456"})])
            self.prev(state)
            self.not_found()
            self.assertEqual(self.run_main(), 0)
            row = self.items()["RV-123456"]
            self.assertEqual(row["state"], "unknown", state)
            self.assertEqual(row["error"], "RV-123456 not found or not visible to you", state)


class RowRefresh(Base):
    """refresh <state> --key <key>: reads only that review and replaces only its row, under the same lock, pace and
    retry as a full refresh."""

    def tasks(self):
        return [task("t-1", "2026-12-15T03:00:00Z", cr={"id": "RV-123456"}),
                task("t-2", "2026-12-15T02:00:00Z", cr={"id": "RV-654321"}),
                task("t-3", "2026-12-15T01:00:00Z", links=["https://github.com/a/b/pull/1"])]

    def full_first(self):
        self.ledger(self.tasks())
        self.assertEqual(self.run_main(), 0)
        self.clear_log()
        sc = default_scenario()
        sc["rv-read"]["*"] = reader(title="read again")
        sc["gh"]["*"] = pr_answer(title="PR read again")
        self.scenario(sc)
        return self.doc()

    def raw(self):
        with open(os.path.join(self.state, "reviews.json"), "rb") as f:
            return f.read()

    def test_key_reads_only_its_cr_and_replaces_only_its_row(self):
        before = self.full_first()
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-654321"), 0)
        after = self.doc()
        self.assertEqual([(e["tool"], e["argv"][-1]) for e in self.log()], [("rv-read", "RV-654321")])
        self.assertEqual([i["key"] for i in after["items"]], [i["key"] for i in before["items"]])
        for old, new in zip(before["items"], after["items"]):
            if old["key"] == "RV-654321":
                self.assertEqual(new["title"], "read again")
                self.assertIsNone(new["error"])
            else:
                self.assertEqual(new, old)
        for k in ("machine", "error", "warning", "more"):
            self.assertEqual(after[k], before[k], k)
        self.assertRegex(after["written"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def edit_doc(self, **fields):
        doc = self.doc()
        doc.update(fields)
        self.write(os.path.join(self.state, "reviews.json"), doc)

    def test_key_clears_a_stale_ledger_error(self):
        with open(os.path.join(self.state, "ledger.json"), "w") as f:
            f.write("{not json")
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.doc()["error"], "ledger.json is not readable")
        self.ledger(self.tasks())
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        self.assertIsNone(self.doc()["error"])

    def test_key_clears_a_stale_archive_warning(self):
        self.ledger(self.tasks())
        self.write(os.path.join(self.state, "ledger-archive.json"), "{not json")
        self.assertEqual(self.run_main(), 0)
        self.assertIn("ledger-archive.json", self.doc()["warning"])
        self.ledger(self.tasks(), archive=[])
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        self.assertIsNone(self.doc()["warning"])

    def test_key_sets_a_new_archive_warning(self):
        self.full_first()
        self.write(os.path.join(self.state, "ledger-archive.json"), "{not json")
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        self.assertIn("ledger-archive.json", self.doc()["warning"])

    def test_key_writes_its_own_written_machine_and_more(self):
        self.full_first()
        self.edit_doc(written="2020-01-01T00:00:00Z", machine="another-host", more=7, error="old", warning="old")
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        doc = self.doc()
        self.assertNotEqual(doc["written"], "2020-01-01T00:00:00Z")
        self.assertRegex(doc["written"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(doc["machine"], MACHINE)
        self.assertEqual(doc["more"], 0)
        self.assertIsNone(doc["error"])
        self.assertIsNone(doc["warning"])
        self.assertEqual(len(doc["items"]), 3)

    def test_key_refused_leaves_the_file_as_it_was(self):
        self.full_first()
        self.edit_doc(written="2020-01-01T00:00:00Z", error="old")
        raw = self.raw()
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-999999"), 1)
        with open(os.path.join(self.state, "ledger.json"), "w") as f:
            f.write("{not json")
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 1)
        self.assertEqual(self.raw(), raw)

    def test_key_reads_only_its_pr(self):
        self.full_first()
        self.assertEqual(self.run_main("refresh", self.state, "--key", "a/b#1"), 0)
        self.assertEqual([e["tool"] for e in self.log()], ["gh"])
        rows = self.items()
        self.assertEqual(rows["a/b#1"]["title"], "PR read again")
        self.assertEqual(rows["RV-123456"]["title"], CR_ROW["title"])

    def test_key_without_reviews_json_writes_that_row_only(self):
        self.ledger(self.tasks())
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        doc = self.doc()
        self.assertEqual(doc["version"], 1)
        self.assertEqual([i["key"] for i in doc["items"]], ["RV-123456"])
        self.assertIsNotNone(doc["written"])

    def test_key_not_of_the_tasks_exits_1_and_writes_nothing(self):
        self.full_first()
        raw = self.raw()
        for key in ("RV-999999", "rv-123456", "A/B#1", "a/b#2", "RV-123456/", "../RV-123456", "RV-123456 ",
                    "https://reviews.example.com/r/RV-123456"):
            code, out, err = self.sub("refresh", self.state, "--key", key)
            self.assertEqual(code, 1, key)
            self.assertEqual(len(err.strip().splitlines()), 1, (key, err))
            self.assertIn("not a review of this space's tasks", err, key)
            self.assertEqual(self.raw(), raw, key)
        self.assertEqual(self.log(), [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "reviews.lock")))

    def test_malformed_key_arguments_exit_64(self):
        self.full_first()
        raw = self.raw()
        for argv in (["refresh", self.state, "--key"], ["refresh", self.state, "--key", ""],
                     ["refresh", self.state, "--key", "-x"], ["refresh", self.state, "--key", "--key"],
                     ["refresh", self.state, "--key", "RV-123456\n"], ["refresh", self.state, "--key", "RV-1\x1b[31m"],
                     ["refresh", self.state, "--kee", "RV-123456"], ["refresh", self.state, "-k", "RV-123456"],
                     ["refresh", self.state, "--key=RV-123456"], ["refresh", self.state, "--key", "RV-123456", "x"],
                     ["refresh", "--key", "RV-123456", self.state], ["refresh", self.state, "--key", "R" * 300]):
            code, out, err = self.sub(*argv)
            self.assertEqual(code, 64, argv)
            self.assertEqual(len(err.strip().splitlines()), 1, (argv, err))
            self.assertEqual(self.raw(), raw, argv)
        self.assertEqual(self.log(), [])

    def test_key_while_a_full_refresh_runs_reads_nothing(self):
        self.full_first()
        raw = self.raw()
        self.write(os.path.join(self.state, "reviews.lock"), {"pid": os.getpid(), "start": time.time()})
        code, out, err = self.sub("refresh", self.state, "--key", "RV-123456")
        self.assertEqual(code, 0)
        self.assertIn("already running", out + err)
        self.assertEqual(self.raw(), raw)
        self.assertEqual(self.log(), [])
        self.assertTrue(os.path.exists(os.path.join(self.state, "reviews.lock")))

    def test_key_takes_and_drops_the_lock(self):
        self.full_first()
        held = []
        real = self.tool.build_items

        def spy(*a):
            held.append(self.tool.read_json(os.path.join(self.state, "reviews.lock")))
            return real(*a)
        self.tool.build_items = spy
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        self.assertEqual(held[0]["pid"], os.getpid())
        self.assertFalse(os.path.exists(os.path.join(self.state, "reviews.lock")))

    def test_key_with_unreadable_ledger_exits_1(self):
        self.full_first()
        raw = self.raw()
        self.write(os.path.join(self.state, "ledger.json"), "{")
        code, out, err = self.sub("refresh", self.state, "--key", "RV-123456")
        self.assertEqual(code, 1)
        self.assertIn("ledger.json is not readable", err)
        self.assertEqual(self.raw(), raw)
        self.assertEqual(self.log(), [])

    def test_key_of_a_final_row_is_not_read_again(self):
        self.ledger(self.tasks())
        sc = default_scenario()
        sc["rv-read"]["RV-123456"] = reader(state="merged")
        self.scenario(sc)
        self.assertEqual(self.run_main(), 0)
        self.clear_log()
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        self.assertEqual(self.log(), [])
        self.assertEqual(self.items()["RV-123456"]["state"], "merged")

    def test_key_read_is_retried_when_throttled(self):
        self.profile({"name": "p1", "reviewLinks": LINKS, "reviewReader": dict(READER, throttled=THROTTLED)})
        clk = ShiftClock()
        self.tool.clock, self.tool.sleep, self.tool.RUN_TIMEOUT = clk.clock, clk.sleep, 180
        self.full_first()
        sc = default_scenario()
        sc["rv-read"]["RV-123456"] = {"seq": [THROTTLE, THROTTLE, THROTTLE, reader(title="fourth")]}
        self.scenario(sc)
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        self.assertEqual(clk.slept, [5, 15])
        self.assertEqual(self.items()["RV-123456"]["error"], STOP_LINE)
        self.clear_log()
        clk.slept = []
        sc["rv-read"]["RV-123456"] = {"seq": [THROTTLE, reader(title="second")]}
        self.scenario(sc)
        self.assertEqual(self.run_main("refresh", self.state, "--key", "RV-123456"), 0)
        self.assertEqual(clk.slept, [5])
        self.assertEqual(self.items()["RV-123456"]["title"], "second")


if __name__ == "__main__":
    unittest.main()

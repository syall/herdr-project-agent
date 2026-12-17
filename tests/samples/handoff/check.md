# t-1 check (check role, low tier, round 1, check: full)

Fresh context; you are not an author of t-1. Task t-1: Widget: one thing. This file holds the diff and the plan's verification points. Open intent.md, plan.md or a source file (evidence in <EV>) only where you need more.
Worktree <WT>, branch t-1-widget, HEAD <C2> (tests <C1>; base main <C0>). Full check: the whole diff <C0>..<C2>.
You report; you never fix. The verifier's and reviewer's job in one:
1. pa-full-suite once at HEAD (never under a timeout), output to full-suite-check.out. Known flakes: test_a test_x1; test_b test_y (a race). If only those fail, rerun each failing one alone and say so.
2. Failing-first: the tests of <C1> fail at <C0> with the tests overlay and pass at HEAD (pa-run, --local only where a test needs this Mac; say where each ran) -> check-failing-first.out.
3. No mutations: this handoff names none (the default). A test gap you find is a Recorded limit, never a Must fix, unless the spec or plan names it.
4. Review against each intent item; flag needless complexity and comments that restate the code, narrate a fix or carry task context (worker.md reviewer role). Judge D2 (the cache).
Must-fix bar: breaks an intent item, a verification point, or safety or security within the `Done when` threat model. Else Recorded limit or Nit: the fix that follows fixes every finding.
Append a section headed exactly '## Round 1 check' to VERIFY.md and REVIEW.md (REVIEW.md has 'Reviewer:' your own address (echo $HC_TERMINAL_ID)); end each file with 'Checked: <full HEAD id>' and 'Verdict: pass' or 'Verdict: must fix (<n>)'. No other heading starts a round (subsections use '###'); each finding is one line '- F<n> [Must fix|Recorded limit|Nit] <text>'.
Evidence folder: <EV>.

## Diff stat
```
 tests/test_w.py | 1 +
 widget.py       | 1 +
 2 files changed, 2 insertions(+)
```

## Diff
```
diff --git a/tests/test_w.py b/tests/test_w.py
new file mode 100644
index 0000000..7d4290a
--- /dev/null
+++ b/tests/test_w.py
@@ -0,0 +1 @@
+x = 1
diff --git a/widget.py b/widget.py
new file mode 100644
index 0000000..a003ef7
--- /dev/null
+++ b/widget.py
@@ -0,0 +1 @@
+y = 1
```

## Verification points
plan.md has no verification section; read plan.md.

Space rules for this job (<SP>/rules.json, active, highest order first; last change unknown):
- r-test-runs: Where test runs go
- r-few-mutations: Few mutations
Read each one's text in rules.json before you start and follow it; where this handoff disagrees with an active rule, follow the rule and say so in your report.
Rules: public repo; no tool against the real ~/.config/herdr-pa or a real space other than pa-full-suite's own run; open no file under ~/.claude, ~/.codex or ~/.config/herdr-app; start no Claude session; do not reload Herdr; no push, merge or install; edit and commit nothing (mutations reverted, worktree clean at the end); git commands as plain separate commands. Scripts in a file under $T, run with sh "$T"/x.sh. No rm of a path built by command substitution. Leave no background process. Save each probe you run in the evidence folder as `probe-r1-<name>.sh` (or `.py`); each finding names its `file:line`, the probe file and the failing command with the tail of its output. Report with `hc send t9pa` when done or stuck, in one line: "t-1 check r1: Verdict <pass|must fix (n)>; Must fix <m>, limits <l>, nits <k>; <EV>/REVIEW.md" when done, the blocker when stuck.

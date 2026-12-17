# t-1 recheck (check role, low tier, round 2, check: diff)

Fresh context; you are not an author of t-1. Task t-1: Widget: one thing. The round 1 check at <C2> found 1 Must fix; round 2 fixed it: read FINDINGS.md, DECISIONS.md, build.log 'Round 2'. This file holds the diff, the plan's verification points and the previous findings. Open intent.md, plan.md or a source file (evidence in <EV>) only where you need more.
Worktree <WT>, branch t-1-widget, HEAD <C4> (tests <C3>). Diff check: <C2>..<C4>.
You report; you never fix.
1. pa-full-suite once at HEAD (never under a timeout), output to full-suite-check-r2.out. Known flakes: test_a test_x1; test_b test_y (a race). If only those fail, rerun each failing one alone and say so.
2. Failing-first: the tests of <C3> fail at <C2> and pass at HEAD (pa-run, --local only where a test needs this Mac; say where each ran) -> check-failing-first-r2.out.
3. No mutations: this handoff names none (the default).
4. Review: say whether each finding of round 1 is closed. M1: the lock is read first.
Must-fix bar: breaks a requirement, the plan, a verification point, safety or security. A later check lists only a Must fix (a named finding not closed, or a new one in the lines the fix changed, and a safety or security break anywhere, even one this handoff names as accepted), no Nit, no Recorded limit (a flake, a test gap) and no other finding this handoff names as accepted.
Append a section headed exactly '## Round 2 check' to VERIFY.md and REVIEW.md (REVIEW.md's has 'Reviewer:' your own address (echo $HC_TERMINAL_ID)); end each file with 'Checked: <full HEAD id>' and 'Verdict: pass' or 'Verdict: must fix (<n>)'. No other heading starts a round (subsections use '###'); each finding is one line '- F<n> [Must fix|Recorded limit|Nit] <text>'.
Evidence folder: <EV>.

## Diff stat
```
 tests/test_w.py | 2 +-
 widget.py       | 2 +-
 2 files changed, 2 insertions(+), 2 deletions(-)
```

## Diff
```
diff --git a/tests/test_w.py b/tests/test_w.py
index 7d4290a..407de30 100644
--- a/tests/test_w.py
+++ b/tests/test_w.py
@@ -1 +1 @@
-x = 1
+x = 2
diff --git a/widget.py b/widget.py
index a003ef7..47643d4 100644
--- a/widget.py
+++ b/widget.py
@@ -1 +1 @@
-y = 1
+y = 2
```

## Verification points
plan.md has no verification section; read plan.md.

## Previous findings
From <EV>/REVIEW.md, the whole file:
```
# Review

## Must fix

M1 the lock.

Checked: <C2>89e3894f071340a2d389639d58c2d3883
Verdict: must fix (1)
```

From <EV>/VERIFY.md, the whole file:
```
# Verify

Checked: <C2>89e3894f071340a2d389639d58c2d3883
Verdict: pass
```

Space rules for this job (<SP>/rules.json, active, highest order first; last change unknown):
- r-test-runs: Where test runs go
- r-few-mutations: Few mutations
Read each one's text in rules.json before you start and follow it; where this handoff disagrees with an active rule, follow the rule and say so in your report.
Rules: public repo; no tool against the real ~/.config/herdr-pa or a real space other than pa-full-suite's own run; open no file under ~/.claude, ~/.codex or ~/.config/herdr-app; start no Claude session; do not reload Herdr; no push, merge or install; edit and commit nothing (mutations reverted, worktree clean at the end); git commands as plain separate commands. Scripts in a file under $T, run with sh "$T"/x.sh. No rm of a path built by command substitution. Leave no background process. Save each probe you run in the evidence folder as `probe-r2-<name>.sh` (or `.py`); each finding names its `file:line`, the probe file and the failing command with the tail of its output. Report with `hc send t9pa` when done or stuck, in one line: "t-1 check r2: Verdict <pass|must fix (n)>; Must fix <m>, limits <l>, nits <k>; <EV>/REVIEW.md" when done, the blocker when stuck.

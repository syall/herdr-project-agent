# t-2 j2 reviewer (reviewer role, normal tier, round 1, check: full)

Fresh context; you are not an author of t-2 j2. Task t-2 j2: Gadget: two things. This file holds the diff and the plan's verification points. Open spec.md, plan.md or a source file (evidence in <EV>) only where you need more.
Worktree <WT>, branch t-1-widget, HEAD <C2> (base main <C0>). Review the whole diff <C0>..<C2> against the plan. The guard is not weakened.
Run no suite (the verifier runs it); single tests only if you need them. Also flag needless complexity and comments that restate the code, narrate a fix or carry task context (worker.md reviewer role).
Must-fix bar: breaks a requirement, the plan, a verification point, or safety or security within the `Done when` threat model. Else Recorded limit or Nit: the fix that follows fixes every finding.
Append a section headed exactly '## Round 1 review j2' to REVIEW.md with 'Reviewer:' your own address (echo $HC_TERMINAL_ID); end each file with 'Checked: <full HEAD id>' and 'Verdict: pass' or 'Verdict: must fix (<n>)'. No other heading starts a round (subsections use '###'); each finding is one line '- F<n> [Must fix|Recorded limit|Nit] <text>'.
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
Rules: no tool against the real ~/.config/herdr-pa or a real space other than pa-full-suite's own run; open no file under ~/.claude, ~/.codex or ~/.config/herdr-app; start no Claude session; do not reload Herdr; no push, merge or install; edit and commit nothing (worktree clean at the end); git commands as plain separate commands. Scripts in a file under $T, run with sh "$T"/x.sh. No rm of a path built by command substitution. Leave no background process. Save each probe you run in the evidence folder as `probe-r1-<name>.sh` (or `.py`); each finding names its `file:line`, the probe file and the failing command with the tail of its output. Report with `hc send t9pa` when done or stuck, in one line: "t-2 reviewer r1: Verdict <pass|must fix (n)>; Must fix <m>, limits <l>, nits <k>; <EV>/REVIEW.md" when done, the blocker when stuck.

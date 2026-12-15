# t-1 fix (build role, low tier, round 2)

Task t-1: Widget: one thing. The check at <C2> found 1 Must fix: read <EV>/REVIEW.md (and VERIFY.md). Also read plan.md, FINDINGS.md, DECISIONS.md.
Worktree <WT>, branch t-1-widget, HEAD <C2>. Hooks installed.
Fix every finding listed below: Must fix, Recorded limits and Nits. M1 only, in widget.py.
1. A test first that fails at <C2>: commit it while failing. 2. The fix. 3. Affected tests (pa-run, --local only where a test needs this Mac; say where each ran). No pa-full-suite. 4. Self-check (worker.md build role) before the report. 5. Append a 'Round 2' section to FINDINGS.md, DECISIONS.md and build.log with real output. Commit; report commit ids and files touched.
Evidence folder: <EV>.

## Findings to fix
From <EV>/REVIEW.md, the whole file:
```
## Must fix

M1

Checked: <C2>89e3894f071340a2d389639d58c2d3883
Verdict: must fix (1)
```

Probe files of round 1: none in <EV>.

Space rules for this job (<SP>/rules.json, active, highest order first; last change unknown):
- r-test-runs: Where test runs go
- r-few-mutations: Few mutations
Read each one's text in rules.json before you start and follow it; where this handoff disagrees with an active rule, follow the rule and say so in your report.
Rules: public repo, nothing work-specific; no tool against the real ~/.config/herdr-pa or a real space; open no file under ~/.claude, ~/.codex or ~/.config/herdr-app; start no Claude session; do not reload Herdr; no push, merge or install; git commands as plain separate commands. Multi-line scripts in a file under $T, run with sh "$T"/x.sh. No rm of a path built by command substitution. Leave no background process; commit your work; worktree clean at the end. Report with `hc send t9pa` when done or stuck, in one line: "t-1 main r2: done, commits <ids>; <EV>/FINDINGS.md" when done, the blocker when stuck.

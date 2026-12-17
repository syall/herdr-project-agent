# Phases, gates and risk tiers

Governing principle: the agent may act up to the production gate and cannot pass it.
The person starts the first task and reviews what comes out. Each phase leaves a file
in `evidence/<task-id>/` that the next phase reads; the chain is the audit trail.
These files stay in the evidence folder, not the repo; the change request describes the change.

| Phase | What happens | Who | Artifact | Gate to leave it |
|---|---|---|---|---|
| intent | Make the idea concrete and write it down | The person; the orchestrator drafts and asks questions | `intent.md`: problem, outcome, affected users and systems, constraints, open questions | The person accepts it (decision card) |
| design | Numbered requirements and a design, concerns flagged with owners | A design worker | `spec.md`, ending in `## Done when` | The person accepts it (decision card); high tier also needs a technical lead |
| plan | No edits. Files that change, order, risks, proof, citing R-numbers | A build worker, planning only | `plan.md` (low tier: with `## Done when`) | The person for high tier (or by rule); otherwise the orchestrator |
| build | Implement in an isolated worktree, usually one pass | Build workers | Code and tests, `FINDINGS.md`, `DECISIONS.md` | Hooks pass and the build is clean |
| test | Affected tests until green; the full suite once per round (the verifier's run; high tier, the builder's too) | Build workers, then a verifier, or for low tier a `check` worker; from the second round, at any tier, one `check` worker on the fix's diff unless Rounds asks for a full check | `build.log`, test output, `VERIFY.md` | All verification points pass, full suite passed once, verifier finds no mismatch with `plan.md` |
| review | A different worker reviews; then the change request's CI checks | A reviewer, never the author | `REVIEW.md`, the draft change request link and its check results | Every Must fix fixed or a Recorded limit (see Rounds), checks green, then the person approves publishing (decision card: it lists the Recorded limits) |
| release | Merge and deploy through the release pipeline | The person | Change request, merge and pipeline links | Always the person's. Agents prepare it and stop. For a repository on the person's push allowlist, the person's Push answer on a push card performs the push (`pa-push-main`), or, under the person's standing permission to merge and push in `push-allow.json`, the Project Agent through the push tool's `--standing` run |
| maintain | (Later) a detector watches the metrics the intent named | A script, then the orchestrator | A new `intent.md` | The person triages |

## Risk tiers (set at intake; the person can change it on a decision card)

| Tier | Example | Plan approval | Human reviewers before publishing | Agent checks |
|---|---|---|---|---|
| low | Docs, copy, comments | Orchestrator | None beyond green checks; still a publish decision card | One `check` worker; rechecks on the diff unless Rounds asks for a full check |
| normal | Ordinary product change | Orchestrator, or the person by rule | One | A verifier and a reviewer; rechecks: one `check` worker on the diff unless Rounds asks for a full check |
| high | Auth, data, infrastructure, migrations, anything hard to undo | The person | Two | A verifier and two reviewers; rechecks: one `check` worker on the diff; the check before the first card that asks to publish or merge is full |

Low-tier tasks skip design and the person's plan approval. Any other skip needs a rule.

## Evidence the gate checks (`pa-gate <task-id>`)

Before `review`: the phase artifacts the tier requires (`intent.md`, `plan.md`, `VERIFY.md`;
`spec.md` unless low tier), `FINDINGS.md`, `DECISIONS.md`, `REVIEW.md` by a worker other than the
author (for low tier, a `check` worker counts), and `build.log` when the task changed code. Rules
can add more. Files must exist and not be empty. At `review` the gate also compares content: the
commit on the last `Checked:` line of `VERIFY.md` must make the same change as HEAD (the same
content on the base and the tip for every file it touches, and the same commits), or the gate fails
and names the files that differ. With several jobs, `pa-gate <task-id> --job <job>` pins that job's
worktree and reads `VERIFY-<job>.md` and `REVIEW-<job>.md`.

## Practices

- Skills advise, hooks enforce: a policy that must always hold gets a hook.
- A space's active rules bind every phase and outrank these defaults (never the Safety rules): each handoff carries the ones for its job.
- If a mistake cannot be taken back, it is a deny rule, not a prompt.
- Separation of duties: the worker that wrote the code never reviews or approves it.
- An agent fixing code cannot weaken the test for it.
- Quality and the person's intent are the bar, speed to it comes next: high effort up front, right the first time, then small fixes. Simplest build that meets the spec (KISS, YAGNI); comments only where the code cannot say it; the why goes, briefly, in the commit and the change request.
- Every worker's output ends as a change request with the same CI checks.
- Add workers only while review keeps up.
- Worker places and their limits are the space's settings (`space.json`); the person's start order only says which ready job starts first.
- The full suite may run on another machine the person configured; a pass there counts, and `pa-full-suite --local` runs it on this Mac (for a macOS-only check).
- Other test commands run as `pa-run -- <command>` (failing-first: `pa-run --commit <base> --overlay <test file> -- <command>`), on such a machine with the worktree's changes; `pa-run --local` runs on this Mac only when a test needs this Mac (say why).

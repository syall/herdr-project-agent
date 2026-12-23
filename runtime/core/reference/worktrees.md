# Worktree cards

Read with `orchestrator.md` (Workers); its never lines and its Safety section still hold.

`pa-worktree check --open-cards` asks the person about each recorded worktree whose job is over: one alone
gets a Delete/Keep card; two or more go on one card (`"kind": "worktrees"`). A new card's id is `c<n>`, its
number; the tools find their cards by these fields, so the older cards named `d-wt-<task>`,
`d-wt-<task>-<job>`, `d-wt-batch-<n>`, `d-wt-scratch-<n>`, `d-wt-shell-<n>` and `d-wt-unrecorded-<n>` still
count. Only when every task using a worktree is done or parked, and no worker or other terminal is working in
it, is it offered whatever its commits are. While a task is still in progress, a worktree of it is offered
only when every repository in it has commits, all of them merged into the main branch, nothing is uncommitted
and no terminal is working in it; a new commit, file or terminal withdraws that card. Each card says what is
in it (tasks, job, branch, commits and whether they are merged or pushed, files changed, anything uncommitted)
and what deleting would cost; the full list is in `WORKTREE-<card id>.md` in the task's evidence folder (an
older card's: `WORKTREE.md`, `WORKTREE-<job>.md`).

One card per worktree: a worktree's Delete/Keep card answers for the one worktree it names (its path and
branch), never for another, and the card of a removed worktree never counts again. A task's next worktree
gets its own card, with a new id.

When a single card is answered Delete, run `pa-worktree remove <task-id>` (add `--job <job>` for a job's
card); it also removes the empty folder the worktree leaves. Then mark that entry `removed`, set the task's
`worktree` to null if it was that one, and journal it. Answered Keep: leave it, it is not asked again.
Answered Other: nothing is removed; act on their words, and if they ask for it to go, withdraw the card
(`pa-decide <card-id> --withdraw`) so the next check asks again.

A batch card lists each worktree on one line (task, job, branch, its commits and how many are merged and
pushed, anything uncommitted, what deleting loses) under Nothing is lost, Deleting these loses only job
scratch of finished tasks, or Deleting loses something, and
offers Delete the ones where nothing is lost (when some lose something), Delete all and Keep all; it is
answered in the panel only. Answered Delete: run `pa-worktree remove --card <card-id>`. It removes each
worktree the answer covers through the same checks, read again now, skips and lists any that changed, and
the next check asks about those again; tell the person its line. Answered with a note (Delete or Keep all):
run `pa-worktree remove --card <card-id>` too; it removes nothing and withdraws the card; ask the person to
say "keep tNN" for each one to keep first, and set `"keep": true` on its entry. Keep all: none of them is
asked about again. While it is open, a worktree that joins or leaves the set withdraws it, and the check
opens one card for all of them again. No card counts the files git ignores.

Every Delete/Keep card recommends one option by content, and its first line says it: `Recommended: Delete.
Nothing would be lost: <why>.` or `Recommended: Keep. Deleting would lose <what>.` (on a batch card, the option
it recommends; each item's line ends with what it would lose). A git worktree loses its uncommitted and
untracked files, and on a detached HEAD the commits on no branch, tag or remote; its branch stays unless merged
and pushed. A worktree whose removal deletes its branches also loses each branch's commits that are neither
merged, pushed, at a merged change request's recorded reviewed tip, nor on main by content: a branch whose
changes are already on a local or remote main branch (a squash or rebase merge, read with `git merge-tree`, no
fetch) loses nothing. Deleting a package-less holder keeps the branches named after it: the card says each one
stays with its commits, and the removal reads each branch again and reports one the remove script deleted, with
the command to restore it. Job scratch loses every file in it. A done or parked task's scratch with no git
repository in it, whose walk finished, is recommended for Delete, while the card still lists its files as lost.
A batch card recommends Delete all when each item loses nothing or only such scratch. When it cannot tell (no
main branch, a grafts or shallow file, git too old), the card says so and recommends Keep.

Kept job scratch (a done or parked task's `~/pa-scratch/<space>/<task-id>-<job>`) and each package-less holder
(a holder of a package the task recorded, with no package left) go on the same Delete/Keep card, one item each,
alone (`"kind": "scratch"` or `"holder"`); the person's answer deletes it, by `pa-worktree remove --card
<card-id>`, which checks everything again first. An empty job folder is removed by the check itself. A holder
whose only blocker is a branch that reads as unmerged is on the card, and goes only while that branch is still
at the commit the card shows; such a holder loses nothing, because its branch stays, so Delete the ones where
nothing is lost takes it too. While the person's holders and standing permissions are on, `pa-worktree remove
--standing` removes the clean ones; it never deletes scratch.
`pa-worktree unmerged` lists the done tasks' branches that block a removal; once their change requests are
looked up, `pa-worktree reviewed` records each one.

Worktrees no task records: `pa-worktree check --open-cards` lists them on one card (`"kind": "unrecorded-worktrees"`),
with the task each seems to belong to. It is answered by recording or by leaving them alone, never by
deleting: for each one the person records, add a `worktrees` entry to that task with the job they gave or
the guessed one, and nothing else; the ones they leave are not listed again. A worktree whose name starts
with no task id is the person's: it is only counted, never on a card, never touched.

# Herdr Project Agent

A per-space orchestrator agent for [Herdr](https://herdr.dev): it plans work, hands it to worker
agents, and brings you in only for decisions. This repo is the generic part. It names no
company's tools; a profile maps its terms to real ones.

| Folder | Installed to | What it is |
|---|---|---|
| `mods/project-agent/` | `~/.config/herdr-app/mods/project-agent/` | The panel (Decisions, Tasks, Queue, Rules, Passes and Costs tabs), the new-space setup dialog, the pass timer, and the keeper that tracks each Project Agent tab |
| `runtime/core/` | `~/.config/herdr-pa/core/` | The orchestrator and worker prompts, the SDLC, an empty rules seed, hook wrappers |
| `runtime/tools/` | `~/.config/herdr-pa/tools/` | The `pa-*` commands (`pa.py`, `pa_hooks.py`, `pa_costs.py`, `pa_places.py`, `pa_handoff.py`, `pa_queue.py`, `pa_push.py` and the modules they load), linked into `~/.local/bin` (most through `pa_launch.py`) |
| `runtime/profiles/personal/` | `~/.config/herdr-pa/profiles/personal/` | A profile for personal development |

## Install

```sh
./install.sh                 # this machine
./install.sh --check         # what differs from the installed copy
./install.sh --on <machine>  # also copy the runtime to another Herdr machine (see `hc machine ls`)
```

Then add the mod to your layout, as `RECIPE.md` describes: a panel block
`{ "mod": "project-agent" }` and a floating block `{ "mod": "project-agent", "props": { "timer": true } }`.

State lives in `~/.config/herdr-pa/spaces/<space-id>/` and is not part of this repo.

## What your tab bar needs

The mod keeps shared state `project-agent.tabs` (tab id -> `{ space, project, profile, name, terminal }`,
plus `recovering` while the keeper restores that tab, and `alive: true` while the keeper knows the
launcher runs in `terminal`: the terminal is live, labelled for the space, not an idle shell, and a
heartbeat at most 40 s old names it). The keeper that wrote the marks also writes
`project-agent.keeper` (`{ id, at }`, rewritten every 10 s); readers trust `alive` only while that
keeper holds the timer lease (`project-agent.timer`, fresh within 50 s) and its mark is under 20 s
old, so marks left by a reloaded or closed copy count for nothing until the new keeper has judged.
`stopped: true` marks a record whose keeper gave up restoring it (3 failures in 10 minutes).
It cannot draw or guard controls that other mods own, so those mods read that key (presence and
`terminal` are enough):

- the tab bar: no close or pin control on a listed tab; the close-tab shortcut refuses it;
- the tab and terminal right-click menus: no "Close" / "Close pane" for it;
- a pane header: no close button on the pane whose terminal is the record's `terminal`.

New spaces start the launcher with `space.new { argv: ["pa-session", "--ask"] }`.

## How the keeper restores a Project Agent

- **Configured** means `spaces/<id>/agent.json` exists on the space's machine and has no `closed`
  mark. The keeper does nothing for other spaces and drops any record it had for them; while a
  machine is offline, or before its agent.json was read, it keeps the record and does nothing.
- **Detection:** the launcher (`pa-session`) rewrites `spaces/<id>/heartbeat` every 10 s. Read every
  15 s, a heartbeat unchanged for 2 comparisons of reads 12-30 s apart (closer reads do not count; a
  longer gap, such as a sleeping computer, starts again) means the launcher is gone, about 45 s at
  most. A terminal younger than 30 s is never judged.
- **In place:** only if what is left is an idle shell at its prompt (the program table names a shell, the
  foreground process is a shell when the app reports one, and nothing reports an agent status), or the
  terminal finished but the tab remains, the keeper takes `spaces/<id>/keeper.lock` (so a second Herdr client does not do the same), splits the
  tab's pane with a new `pa-session`, points the record at the new terminal as soon as it appears,
  and closes the old pane only once the new launcher is labelled and beating, and only if the old
  terminal is still an idle shell (otherwise it is left open and the notice says so). The tab id, and so
  the record that protects the tab, never changes. The new launcher resumes the same session.
- **Hands off:** a tab running anything else (an editor, a build, `ssh`, an unknown program, or any agent,
  idle or not, e.g. a hand-started `claude`) gets one notice and is left alone; when in doubt the keeper
  restores too rarely rather than close something alive. Worker terminals (`parent` set) are never touched.
- **Failures:** a new `pa-session` labels its terminal `herdr.pa.starting` as soon as it begins; one
  that cannot start shows the error in its tab, labels it `herdr.pa.error=<why>`, and waits for Enter.
  The keeper waits with either and never closes them (it says once if an error shows, or if a start
  takes over 3 minutes). If no new pane appears within 30 s, the restore is given up. If the new pane
  shows no launcher at all (an older `pa-session` that refused, or one the person stopped), the keeper
  says so after 30 s and gives up after 2 minutes, closing that pane only if it is an idle shell it made.
  A launcher that said it began and then died (its terminal is an idle shell for 30 s) is given up the
  same way. It tries again a minute after the last attempt began; after 3 failures in 10 minutes it
  stops (notice "Project Agent needs you"; with an older remote `pa-session` that takes about 7 minutes).
- **Install order for other machines:** run `pa-sync --on <machine>` before installing the new mod.
  An older `pa-session` there refuses to start next to the dead shell it should replace (its
  one-per-space check does not test the heartbeat), so every restore on that machine ends as a plain
  shell: the keeper gives up on it after 2 minutes (closing it if it is an idle shell), retries, and
  after 3 tries says "Project Agent needs you". Nothing is
  lost: the old tab and its record stay; `pa-sync` and then `pa-start` in the space fix it.
- **A vanished tab** (closed some way the mods do not guard) is still reopened in a new tab; its old
  record stays until the new tab is recorded.
- **Open Project Agent** (Project view) covers what the keeper does not reopen by itself: a space with
  no record (a hand-run or never-recorded agent, or a tab closed while no keeper ran), or a keeper
  that gave up after 3 failures. It shows whenever agent.json exists, the space's machine is ready,
  the current keeper has judged, and no record is `alive`. While the machine is offline the header
  says "Machine offline · status unknown"; before a keeper has judged, "Status unknown"; while the
  keeper restores the record's tab, "Restoring…" (with the launcher's error, if it waits on one), and
  while it reopens a vanished one, "Reopening…". None of these offers Open. A keeper that stopped
  after 3 failures marks its records `stopped: true`: then the panel says "Not running" and offers
  Open, also when the tab has vanished. An Open over a record that is not running (a kept shell, a
  hand-run program) replaces that record and retires its terminal: it is not adopted or marked alive
  again unless a launcher really starts there later (a new heartbeat, fresh, naming it).
- `pa-session` and `pa-start` refuse to start a second Project Agent only while another terminal's
  launcher is alive; a labelled terminal whose heartbeat stopped is replaced.
- **Restarting in place:** while a launcher restarts in place (see "Restarting a Project Agent") it labels
  its terminal `herdr.pa.restarting=<request id>`. The keeper holds such a terminal for at most 2 minutes
  from when it first sees the label: it is never restored, an Open is refused ("it is restarting"), and
  it is not marked `alive`, so no notice is typed into the few seconds between the two Claude sessions
  (the panel keeps them and sends them after). The record carries `restarting: true` and the header says
  "Restarting…". A label on an idle shell does not hold, a finished terminal is restored as always, and a
  label kept past the 2 minutes is judged as any other terminal.

## Restarting a Project Agent

A restart makes a Project Agent run what is installed now, in the same terminal, with the same workers,
resuming the same conversation. Its launcher (`pa-session`) ends its own Claude and starts the installed
`pa.py` again in the same process: the pid, the terminal, its address and every worker tied to it stay.

- **What reloads:** the launcher's code (`tools/`), the profile (command, models, MCP servers, status line)
  and Claude Code itself. The core text (`core/orchestrator.md`) and the profile's `context.md` reach the
  model on a resume only when Claude Code rebuilds the system prompt: the launcher passes
  `--system-prompt-snapshot off` when the profile's `systemPromptSnapshot` is `off`, or, with no key, when
  `claude --help` lists the flag (`keep` never passes it). Otherwise the resumed conversation keeps the
  text it began with until it compacts, and a restart into a new conversation (`--fresh`) loads it now.
  Rules (`rules.json`) are read from disk each pass. Whether a resume re-reads your own `CLAUDE.md` files
  is not documented; it is not claimed.
- **From a terminal:** `pa-restart --space <id>` checks that the terminal's program is that space's
  launcher (agent.json, `launcher.json`, a fresh heartbeat, hc's label and pid), says what it runs now
  and what is installed, lists the workers (each keeps running), waits for the current turn to end
  (`--now` cuts it off), and prints what the new launcher loaded. `--dry-run` only checks and says;
  `--fresh` starts a new conversation (the previous one stays in `/resume`); `--on <machine>` runs it
  there. The Project Agent runs it only at your word, with `--why` quoting you. Workers are refused it.
- **From the panel:** **Restart** in the Project view's header (and beside the "Its instructions or tools
  changed" notice) asks first: it runs `pa-restart --dry-run` on the space's machine and shows its lines.
  **Restart** waits for the turn, **Restart now** cuts it off, and **Restart in a new conversation**
  (always offered) starts a new conversation that loads the current core text; the previous one stays in
  `/resume`. Confirming runs `pa-restart` once,
  tied to the launcher it showed (a hidden `--expect-instance`): a second click, or another window or
  Herdr client, after a restart finds a new launcher and restarts nothing. The header then says
  "Restarted: tools …, core …, profile read …" for a minute, or why it did not happen.
- **What runs, against what is installed:** each launcher writes `spaces/<id>/launcher.json` (what it
  loaded); `install.sh` and `pa-sync` write `installed.json`. The header shows "older code (tools)",
  "(core)", or "(tools, core)", or "started before restart support"; after an install,
  `pa-peers --older` lists the Project Agents still running older code. `/exit` in the Project Agent's
  tab also reloads the code when the installed tools changed.
- **Installed tools load by themselves:** while Claude runs, the launcher looks every 30 s; once
  `installed.json` names other tools, is a minute old and matches the installed files, and no restart or
  fresh context is pending, it runs the restart's pre-check and execs the installed `pa.py` in its own
  process. Claude keeps running (the same pid stays its parent), is never signalled, and its terminal is
  never written to; the new code takes over its heartbeat, restarts and next start, with the same
  launcher instance. `session.log` says `swap adopted …`; `launcher.json` keeps `swap` (when, from which
  tools, how often) or `swapFailed` (why), and `pa-doctor` and the panel's notice say which. A new core
  text still needs a Restart (it is part of Claude's prompt), and launchers started before this one
  load once by a Restart.
- **Launchers from before restart support** cannot take a restart. The panel's button reads "Restart
  (ends workers)"; it shows `pa-restart --space <id> --end-terminal` (with `--on <machine>` for a remote
  space) to copy and run yourself. That ends the terminal and its workers, after it asks; the panel never
  ends a terminal.
- **Before every Claude start** the launcher ends what an earlier launch left on its terminal: processes
  on that tty that are neither the launcher, its ancestors (the tab's shell) nor its descendants (its own
  calls), with what they started (SIGTERM and SIGCONT, then SIGKILL after 20 s; each pid read again
  before each signal). Each one is a `leftover ended pid=… tty=… started=… how=term|kill` line in
  `session.log` (or `leftover left …`). This runs only in a Herdr tab with a terminal. The launcher also
  ignores SIGTTOU, SIGTTIN and SIGTSTP (its Claude gets the defaults back), so terminal access from the
  background can never stop it and hand the tab to its shell; after each Claude it turns off mouse
  reporting, focus events and bracketed paste and drops terminal replies not read yet.
- **When its launcher is not running** (a stale heartbeat: `pa-restart` refuses with "its launcher is not
  running"), the panel offers **Start it again** and **Start it again in a new conversation**, in the
  restart box and in the header (for a space with a `launcher.json`). They run
  `pa-restart --space <id> --recover [--fresh]` on the space's machine, then file the open request
  below. `--recover` acts only when the heartbeat is missing or stale on two reads 10 s apart; it ends
  the space's stopped launchers (argv `pa.py session --space=<id>` or `pa-session --space <id>`, state T)
  with their groups, the other processes on their terminals (never the tab's shell), and orphaned
  Claudes started with `--session-id`/`--resume` of the space's sessions. It refuses a launcher that runs
  but does not beat ("look at its tab"). `--fresh` writes `restart-next.json`, read by the next start
  within 10 minutes. It writes only its `session.log` and journal lines; `--dry-run` lists and ends
  nothing.

## Open requests: `project-agent.openAgent`

Shared `project-agent.openAgent` = `{ "<space id>": { "at": <ms>, "by": "panel", "why"?: "<text>" } }`.
The Project view writes an entry when Open Project Agent is clicked; only the keeper deletes it, and
only the entry it handled (same `at`). The keeper takes a request once the space's machine is ready
and its agent.json has been read since the request: it takes `keeper.lock`, runs
`tab.new { space, folder: <project>, name: "PA: <name>", focus: true, argv: pa-session --space … --project … --profile … --name … }`
(the launcher resumes the conversation by its own rule), and records the new tab on the first tick it
shows, before the launcher labels it. It refuses (deletes the request, one notice) while a record's
launcher runs or beats elsewhere, a labelled terminal of the space has a fresh heartbeat, or a restore
or open is under way. While it waits it writes `why`; after 30 s it gives the request up with a notice.
A request is also refused while the space's recorded launcher is starting or waits for Enter on an
error; the panel keeps "Opening…" and shows that error. A live agent that looks like this Project
Agent but does not run under its launcher (tab name or pane title `PA: <name>`, a folder in the
project, or the space's label) gets a confirm in the panel first.
(`project-agent.open` is something else: the number of open decision cards per space.)

Shared `project-agent.answering` = `{ "<space id>\u0000<card id>": { "label", "note", "at": <ms>, "by": "<panel copy>", "ttl"?, "unknown"? } }`.
A panel copy writes an entry when the person submits a decision card there; every other copy draws that
card answered ("Answered in another panel window.") and offers no option or Submit while the entry lasts
(an unknown push result says so instead, see below). For an ordinary or rule card that is 120 s from `at`.
A push card's entry lasts while its push run is in flight (its `ttl`, at most 725 s), then 120 s once the
run ends answered (an answered result, not an unknown one); a refused run removes it. An unknown push
result (`unknown: true`) never expires: every copy keeps the card locked, with only Check again, until a
check from any panel copy, asked at or after the result, reads the card open; that removes the one shared
entry, so every other copy unlocks. The copy that ran the push stays locked until a check of its own
reads the card open. A copy's load that reads the card file and finds it no longer open also
removes the entry (stale entries are cleaned up by `resolveMarks`), and the card is then drawn from the
file. Writing any entry also drops entries that have expired. The copy that submitted
draws the card answered from the click until a read of the card file shows the answer (or a change made
after it); only a write that really failed (the file still open) unlocks the card, with "Not saved: …".

Every card in the Decisions tab also has an **Other** row under its options: pick it, write your own
answer in the card's text field (at most 2000 characters) and submit. The card is written
`"answer": "Other", "other": true` with your words in `"note"`, and the notice to the Project Agent
carries them (on one line, cut at 400 characters; the card keeps them all). No tool acts on an Other
answer: a rule card answered Other leaves the rule proposed, and on a push card Other runs
`pa-push-main run --answer Other`, which closes the card and pushes nothing. A card withdrawn after an
Other answer keeps it as `previousAnswer` / `previousNote`, and a card asked again after it shows it.

## Messages go only to a live launcher

The panel's "decision … answered", "rule …" and "rules changed: …" notices are sent to the record whose `alive` is true,
looked up when sending; with none, nothing is sent and the panel says "Answer saved. The Project
Agent is not running." The pass timer sends passes only to an `alive` record's terminal; new-card
notifications still cover every recorded space. `pa-pass`, and the notices of `pa-task` and
`pa-worker delete`, also require the launcher's heartbeat to name the terminal and be at most 30 s
old.

The remaining windows:
- When a launcher dies, the panel and the timer stop as soon as the app shows its terminal as an
  idle shell (the next keeper tick), or at the latest when its last heartbeat is 40 s old;
  `pa-pass`, `pa-task` and `pa-worker` stop when it is 30 s old. A kept shell that still shows the
  agent's last status or report is not counted as an idle shell, so it stays `alive` for up to
  about 40 s (measured 38 s). A message sent in those seconds can still reach the terminal the
  launcher just left.
- After a mod reload or a quick app restart, the old marks look current until the keeper's mark is
  20 s old (it rewrites it every 10 s while it runs). No pass is sent then (the timer waits for its
  own keeper), but an answer notice can still go to a terminal whose launcher died in those
  seconds, and the header can show a stale status.
- On the first tick after a keeper takes over, before its first heartbeat read lands, a record can
  show "Not running" with Open for a moment; a click then is refused ("already running").

A remote launcher must write the heartbeat
(run `pa-sync --on <machine>`): one from before the heartbeat existed is never `alive`, so it gets
no passes and no answer notices.

## The worker guard

Each worker's `pa-hook guard` refuses a short list of commands that the core Safety rules keep for you:
`git push` in any form, opening, readying or merging a pull request, deleting a branch or a worktree, `pa-decide`, and
`pa-push-main`, `pa-push-allow`, `pa-worktree-allow` and `pa_push.py`; it also refuses a worker the Project Agent's
own commands `pa-restart`, `pa-context`, a price fetch and the `pa-places` writes (`add`, `block`, `unblock`, `drop`,
`start`; its read commands run). A worker's line that names your commands (`pa-push-main`, `pa-push-allow`,
`pa-worktree-allow`, `pa_push.py`) or your grant files (`push-allow.json`, `worktree-allow.json` and their backups)
runs only when each of its commands is a plain reader (cat, grep, jq, git log, ...) with no redirect to a file, no
`$` but a plain `$NAME` and no unquoted `(` or `)`; a worker writes text that names them in a file (`git commit -F`,
a report file's path in `hc send`). It keeps the older refusals (force pushes, pushes to a main branch, discarding
uncommitted work, reading secrets, a profile's `releaseTools`) and refuses editor writes into `.git` and the Project
Agent's state. It is a fence for workers that follow their rules, not a sandbox: a script a worker writes can still
do what your user can. When it cannot load, it refuses everything. The rules it had before (an allowlist, plain
lines, a Bash write rule) are described in `docs/worker-guard-history.md`, with the commits that hold them.

Publishing is yours, and a worker does it on your word. Change requests a worker creates or updates are drafts.
When you answer a publish card `Publish`, the guard lets that task's worker run the publish (`gh pr create`,
`new` or `ready`, `git push [-u] <remote> <branch>` of the task branch, or a profile's `publishCommands`) only
as the program of the line's one simple command, with nothing before it (no launcher, wrapper, runner, `sh -c`,
`eval`, here-string, substitution, `cd` or other command; a publish in another command's quoted words is refused,
word or not), run in that repository,
while the card, read from the space's `decisions/` at that moment, names its repository, every entry's commit is
HEAD and the command names the card's change request or branch; otherwise it says why. A commit after your answer
ends it. Merging stays refused. `env -S` (`--split-string`) is refused outright. The guard reads `{a,b}` and
`{a..b}` and zsh's `=name`, `noglob`, `nocorrect` and `-` as the shell does; a line with a word the shell
rewrites (any of those, or a glob) near `gh`, a `git push`, `pa-decide` or the profile's publish or release tool is
refused, and so is the publish itself: write each word out as it runs. A `$'..'` escape other than `\n`, `\t`,
`\\`, `\'` and `\"` is refused anywhere. A line that is not plain (anything but letters, digits, `. / _ - : = @ % +
, ~ ^ #`, blanks, `| & ; < >` and `'..'` or `".."` holding no `$`, backquote, backslash or `!`) is refused when its
text, with quote marks, backslashes, braces, `$`, `=` and globs taken out, names `gh`, a `git push`, `pa-decide`
or the profile's publish tool or a publish or release option, unless it only reads. A profile's `mcpRefusals` refuse
MCP tool calls that would publish or merge. A profile's `programOptions` names a program that runs only with the
options it lists: wherever a word names that program (in any case, by a path), each later word of that command must
be one of its `flags` or one of its `values` options followed by a word its regex takes whole, each option once;
anything else (another spelling, an abbreviation, a cluster, `--opt=value`) is refused with the list. Each entry is
`{"program": <bare name>, "flags": [<option>, ...], "values": {<option>: <regex>}}`; an entry of another shape refuses
every line naming its program, and a field naming no program refuses every line that does more than read.
A profile's `denyPatterns` refuses calls, with each entry's `why` in the message, in any letter case. An entry
`{"match": <regex>, "why": <text>}` refuses a Bash line whose text (as written, with quote marks and backslashes
taken out, normalized, or as its words) the regex finds. An entry `{"names": [<text>, ...], "folders": [<path>,
...]?, "why": <text>}` refuses a call that names one of the names anywhere: in a Bash line, or in a path the call
names (a Read, Edit, Write, MultiEdit, NotebookEdit, Glob or Grep path, Glob's pattern, Grep's glob, and each Bash
word, from the start folder and each folder after `cd`, `pushd` or `-C`, past their options, with `~`, `$HOME` and
`$XDG_STATE_HOME` expanded, links resolved and globs matched on the machine). It also refuses a glob part with a
literal character besides its extension that can match a name's last part (`pa-x*`, `*-x.service`; `*.py` is
matched on the machine only), a path in one of `folders` (its glob parts read as globs), and a recursive read (Glob,
Grep, `grep -r`, `rg`, `find`, `du`, `tar`, `cp -r`, a script, a `**` path) that starts at a folder holding one of
them. An entry `{"names": [...], "with": <regex>, "why": <text>}` reads its names the same way, but only in a Bash
line the regex also finds: a program's name beside the words that run it (`serve`, `import`, `systemctl`), so its
source can still be read, edited, tested and committed. The start folder's own path (a worktree may be named after
its task) is not read for names. A folder after `cd`, `pushd`, `-C`, `--chdir`, `bash -c` or a script's `chdir` is
read as the shell reads its quotes and backslashes (`cd 'm x/../mobile'`), and as the guard's own splits read it. A
line the guard does not read as the shell does (a `#` comment, a here-document, a line continuation, a command
substitution, an unclosed quote, `bash -c` three deep) is refused when it names a name's last part or a folder's
(`cd "$(pwd)/x" && sh install.sh`). The cost: such a line that only names one, as a commit message with a `#`, may
not run either (write the message to a file). A call with more globs, names, words or folders than the guard reads is
refused: each relative `cd` is read from every folder before it, so six of them to different folders in one line are
too many, or four to folders with a space or a quoted operator in their names.
Data of another shape, or a regex that does not compile, refuses every call. It is a fence: a name, path or port
built at run time is not seen, nor a program that names no word of its `with`, nor a folder a runner sets by its own
spelling (`cwd=`, `sudo -D`, `find -execdir`), nor one the shell takes from its own variables (`CDPATH=x cd tests`,
`HOME=x cd`, `OLDPWD=x cd -`).

## The merge queue (`pa-queue`)

Changes that passed their checks reach a repository's main branch through one queue per space,
`queue.json` in the state folder, which only `pa-queue` writes (workers are refused it). Each entry
is **stacked**: `pa-queue add` joins it at the end, on the branch of the entry before it (the tool
rebases it there when needed), so the entries merge in order as one chain. `pa-queue verify` decides
from git whether a rebased branch still holds the content that was checked (clean, moved, a union of
both sides, changed, or stale); moved and union ones need a short review rather than a new check,
and a stacked entry under your standing permission also needs a short review that finds it independent of
the entry below it. A branch rebased outside the queue can be verified the same way, and its short
review counts. An entry taken out (`pa-queue out`, with its dependents) leaves the entries behind it
invalidated, and `pa-queue restack` rebases them again as a chain (`refresh` does so itself after a
failure). `pa-queue refresh` also records short reviews and answered cards; `pa-queue card` puts the
ready front (at most 4 entries) on one queue card; `pa-queue merge` fast-forwards local main entry
by entry (no merge commits) and, where pushing is set up for the repository, opens the push card.
The tool rebases only queue branches, in their own clean worktrees, aborts on a conflict, and never
pushes, fetches or touches a remote. `pa-queue show` reads every state now; the panel's Queue tab
shows the last one written.

A task with jobs in more than one worktree (two repositories, say) gates each job on its own:
`pa-gate <task> --job <job>` pins that job's worktree, reads `VERIFY-<job>.md` and `REVIEW-<job>.md`
(the task's other evidence is shared) and writes `GATE-<job>.json`; `pa-queue add <task> --job <job>`
and the push of that job's repository read those. Without `--job`, or with `--job main`, the gate
reads `VERIFY.md` and `REVIEW.md` and writes `GATE.json` as before.

## Pushing main from the panel

Off by default. No agent pushes a main branch: not a worker, and not the Project Agent, except
under your own standing permission (below). For the repositories you name, a **push card** lets you
push it yourself with one click in the panel.

- **The allowlist** is `~/.config/herdr-pa/push-allow.json` (under `HERDR_PA_HOME` when that is
  set), one per machine; a remote space uses the one on its machine. Only you write it, by hand or
  with `pa-push-allow` in your own terminal. `install.sh` and `pa-sync` never create, change or
  copy it. A missing file means off. Shape (every key checked; an invalid file allows nothing):

  ```json
  { "version": 1, "enabled": true,
    "repos": [ { "path": "/home/me/src/my-tool", "url": "git@example.com:me/my-tool.git",
                 "branch": "main", "space": "<space id>", "enabled": true,
                 "prePush": ["/home/me/bin/check-before-push.sh", "{path}"], "note": "optional" } ] }
  ```

  `path` is the main checkout; an entry matches only that path, that exact URL, that branch and
  that space. `prePush` (optional) is a program run before the push, in a fresh temporary clone of
  the commit; a non-zero exit refuses the push. Placeholders: `{path}` (that clone), `{repo}` (the
  main checkout), `{commit}`, `{url}`, `{branch}`.
- **`pa-push-allow`**: `show [--json]` (anyone, read-only); `add --path P --space S [--url U]
  [--branch B] [--pre-push ARG...]`, `remove --path P --space S`, `on` and `off`, `standing on|off
  --space S [--path P]` and `migrate` (you only: it refuses agent shells).
- **The push card.** Once a task for a listed repository has passed its gate, you have approved
  the card that asks to publish or merge it (the one that lists the accepted findings), and
  nothing was committed after the gate, the Project Agent may open a push card with `pa-push-main
  plan <task-id> --repo <main checkout>`. The panel shows facts the tool works out when the card
  is shown (`pa-push-main check`): the repository, the URL from your allowlist, the remote and
  local heads, every commit that would go out (marked when not from this task), the gated commit
  and the exact commands. **Push** then **Submit** runs `pa-push-main run`; **Not now** pushes
  nothing. `pa-decide` cannot answer a push card.
- **What `pa-push-main run` checks and runs.** It refuses any agent process (agent variables or an
  agent among its parent processes, or a Herdr terminal: only the panel runs it). Under a lock it
  checks the allowlist again (and that it did not change since the card), the gate and its commit
  pin, that the local main and the remote main have not moved, that the push is a fast-forward, and
  that the facts you saw are still true. It runs `prePush`, fast-forwards the local main if needed,
  then pushes exactly the gated commit to the allowlist's URL (never a remote name), with the
  repository's hooks off and no `GIT_*` variables. It never forces. A second run of the same card
  pushes nothing. The result goes on the card and in the journal.
- **A queue card that pushes.** Where pushing is set up for the repository, the merge queue's card
  (`pa-queue card`) words its merge options "... and push": that one answer merges, in the panel's
  own run of `pa-push-main`, the entries that can merge now and pushes exactly those commits, with
  every check above. The card shows what would merge and what would be pushed, read when you look.
  A push it cannot make leaves the merges standing and opens a push card; nothing is retried.
- **A standing permission to merge and push.** Your standing permission to merge and push in one
  space stands in for the queue card and the push card. You turn it on with Turn on in the panel or
  `pa-push-allow standing on --space S [--path P]` in your own terminal, which writes `"standing":
  {"since": "<now, UTC>"}` on the allowlist entries; `standing off` removes it. Only that file grants
  it: nothing in the space's state folder (rules, settings, the ledger) grants or widens it; what is
  read there (stop lines, holds, the queue) can only stop or hold it. The worker guard refuses a
  worker's command line that names your commands or `push-allow.json`, `worktree-allow.json` and their
  backups anywhere in its text (also through `hc exec`, `hc keys`, tmux, ssh or any other runner),
  unless each of its commands only reads (cat, grep, jq, git log, ...), nothing is redirected
  to a file, no word holds a `$` but a plain `$NAME` and no `(` or `)` stands unquoted. It is a
  fence, not a wall: a script file the agent wrote, a name built at run time or an agent of the
  same user that leaves its rules can still turn a permission on. Then the Project
  Agent merges passed entries with `pa-queue merge --repo <main checkout> --standing` and pushes them
  with `pa-push-main run --standing --repo <main checkout> --space <id>` (refused without
  `--space`), with every check above except that no card is shown; high tier entries still get a
  card. An entry that you held back on a queue card (**Not
  now**, Other, or past the "Merge up to" you chose) is held from the permission too, until a later card
  approves it. A stacked entry must first be found independent of
  the one it is stacked on: `pa-queue brief` asks that with the entry's other checks, in the same
  review file as its shared-file review when it has one, and that one file must answer both. A hold, a
  failed check or gate, a commit after the checked commit, or a refused push stops it and the cards come
  back; an Other answer or a note on any card never stops it. You resume it with Turn on in the panel or `pa-push-allow standing on` (a new `since`).
- **From the old rule binding:** an entry bound to a rule (`"standing": {"rule": ..., "textSha": ...}`) is still a
  valid entry but grants nothing. Run `pa-push-allow migrate` and `pa-worktree-allow migrate` once in your own
  terminal on each machine: each binding whose rule still passes the checks it had becomes on (since now), every other
  one off, one line each saying why.
- **Turning it off:** set `"enabled": false` on the file or on an entry, run `pa-push-allow off`,
  or delete the file. It applies at the next check: open push cards show the refusal. Nothing
  else needs undoing.

## Answering from a phone (`pa-phone`)

`pa-phone` is a plain line-by-line screen for the Project Agents of the machine it runs on, made for a phone's
browser terminal over SSH (only machines you reach directly; not this Mac's own panel). It lists the agents (status,
open cards, the end of the space id); for one agent it shows its last reply (from its Claude transcript, else its
screen), sends it one typed line (`hc send <terminal> -- <text>`, after `send? y/n`), and lists and answers its open
cards. Every answer is a number or one letter (`b back  h home  r refresh  q quit`), then Enter; spaces, case and one
trailing `.` are ignored, so autocorrect does no harm. No arrow keys, Tab, Esc or Ctrl are needed, and nothing clears
the screen or uses colour.

- **Answers are the panel's.** A card is written as the panel writes it, with `answeredBy` `person, in the panel
  (pa-phone)`, and the Project Agent gets the panel's notice. A push card (or a queue card that pushes) runs
  `pa-push-main check` and then `run` with the panel's arguments; pa-phone never writes a push card itself. A push
  card, and a card that deletes worktrees or closes workers, needs a fresh 4-digit code typed back; any other answer
  needs `y`. Input typed ahead is dropped before each confirm.
- **Only you, in your own SSH login.** It starts only with no agent among its parents or in its environment, outside
  any Herdr terminal, under `sshd`, with stdin, stdout and stderr the login's terminal in the foreground, and from a
  client that is not the machine itself; otherwise it exits 3 having read nothing. `pa-push-main` accepts that same
  check only when pa-phone started it; with any other parent it keeps the panel's check. The worker guard refuses a
  line that runs pa-phone, or names it in the command given to ssh, hc exec and the other programs that run one; only
  `pa-phone --link` itself, run directly, is allowed.
- **The link.** `pa-phone --link [--space ID [--card ID]]` prints `{"link", "command", "why"}`. The link comes from
  the profile's `phoneLink` (`{"host": "<pattern of this machine's name>", "url": "<template with {host} and
  {cmd}>"}`); without one, or where this machine's name does not match, `link` is null and `why` says so. The Project
  Agent sends you the explanation with the link, then the command alone in its own message, so you can copy it whole.
  Where a space's state folder has `notify-webhook.url`, it posts both to that incoming webhook.
- **Slack conversation ids.** `pa-slack-watch add --space ID --id C… --label TEXT --quote "<your words>"` saves an id
  you gave (`~/.config/herdr-pa/slack-watch.json`, mode 600; one id belongs to one space); `pa-slack-watch list
  [--space ID]` prints them. It takes only the id itself (`C`, `D` or `G`, then 8 to 11 capitals or digits), never a
  name or a link.
- **A login hint (optional).** `pa-phone --hint` prints at most 6 lines when something waits (open cards, tasks done
  in the last 24 h), from files only, and nothing otherwise. To see it at each SSH login, add this line to `~/.zshrc`
  yourself:

  ```sh
  [[ -o interactive && -t 0 && -t 1 && -n $SSH_TTY ]] && (( $+commands[pa-phone] )) && pa-phone --hint
  ```

Limits:
- It is a fence, not a wall: an agent elsewhere with your SSH credentials could open a real SSH session and read the
  code off the screen, as it could already get past the panel's check with `hc exec`. The worker guard refuses it to
  workers that follow their rules.
- It refuses inside tmux or screen started by a login script (their server has no `sshd` parent): run it in the plain
  login.
- A link opens your SSH web page, which shows the command and runs it only after its own security prompt. It was
  tried on a phone (a link running `hc ls`) and works after that prompt; if the page does not open, the copied command
  works in any SSH session.

## Slack, live (`pa-slack-live`, `pa-slack-say`)

A listener of your own Slack app, in your DM with that app and in one private channel per space if you link them:
your messages reach the Project Agents on its machine in seconds, they answer you there, and each card is posted
there with a button per option. It holds one outbound Socket Mode connection to Slack (no listening socket, no web
endpoint, no Request URL) and uses only Python's standard library.

Set it up once (you click; nothing here is done by an agent):
1. Pick a Slack workspace where you may install your own app. Follow your organisation's rules for that; a personal
   or sandbox workspace keeps it to yourself.
2. https://api.slack.com/apps → **Create New App** → **From a manifest** → that workspace → paste this, with your
   own name for the app:
   ```yaml
   display_information: {name: "herdr-me"}
   features:
     app_home: {home_tab_enabled: true, messages_tab_enabled: true, messages_tab_read_only_enabled: false}
     bot_user: {display_name: "herdr-me", always_online: false}
     shortcuts:
       - {name: New thread, type: global, callback_id: pa-new, description: Start a thread with an agent}
   oauth_config: {scopes: {bot: [im:history, groups:history, groups:write, app_mentions:read, chat:write,
                                 chat:write.customize, reactions:write, reactions:read, files:read, commands]}}
   settings:
     event_subscriptions: {bot_events: [message.im, message.groups, app_mention, app_home_opened,
                                      reaction_added, reaction_removed]}
     interactivity: {is_enabled: true}
     org_deploy_enabled: false
     socket_mode_enabled: true
     token_rotation_enabled: false
   ```
   Ten bot scopes only (`im:history`, `chat:write`; `groups:write`, so `link <agent>` can make a space's private
   channel and invite you; `app_mentions:read`, so an @mention of the app in a linked channel reaches the agent;
   `commands`, for the one global shortcut **New thread** (no slash command); then five optional ones,
   `groups:history` among them): it never opens a DM, lists, joins, archives or looks up a channel, or looks a user
   up.
   Interactivity comes over the same Socket Mode connection, so there is no Request URL. The Home tab and its
   `app_home_opened` event need no scope of their own. The optional scopes, each with its fallback (the listener
   reads which scopes the token has from Slack's replies):
   - `groups:history` (with the `message.groups` event): you may type in a linked channel without @mentioning the
     app, and every message there reaches its agent; it reads only the private channels you invite the app to.
     Without it the app reads there only what @mentions it.
   - `chat:write.customize`: each agent's message and card in the DM shows the agent's own name and emoji as its
     sender; without it a header line names the agent.
   - `reactions:write`: `Sent to <agent>.` becomes a 📤 (`outbox_tray`) reaction on your message, and a message
     kept for an agent that is not free a ⏳ (`hourglass_flowing_sand`), taken off when it is delivered; without it
     the listener posts `Sent to <agent>.` and `Waiting: …` as before.
   - `reactions:read` (with the `reaction_added` and `reaction_removed` events): your emoji on an agent's message
     reaches that agent as a `[Slack reaction]` line; it reads reactions only, never message text. Without it
     reactions are not seen.
   - `files:read`: a file you send reaches the agent as a file (below); without it a message with files is answered
     `Files are not relayed: the app does not have files:read yet (README).` and nothing is sent.

   They are narrow: `reactions:write` adds emoji reactions only, `reactions:read` reads them only, and `files:read`
   reads only the files shared in conversations the app is in (its DM with you and the private channels you invite
   it to). Where your workspace rates app scopes, look up its rating of each before you add them.

   Adding scopes later is one scope change and one reinstall of the app (where your workspace reviews apps, one
   re-request covers all the scopes added together); the reinstall gives a new bot token: run `pa-slack-live setup`
   again, or give your queue program the new token (queue transport), then restart the listener.
3. **Settings → Socket Mode**: on; an app-level token with scope `connections:write` (`xapp-…`).
4. **OAuth & Permissions → Install to Workspace** (`xoxb-…`).
5. Your profile in that workspace → **⋮** → **Copy member ID** (`U…`).
6. On the machine that runs the agents, in your own SSH login (not a Herdr terminal): `pa-slack-live setup`. It asks
   for the two tokens without echo and for the member id, checks them with Slack (`auth.test`,
   `apps.connections.open`), and saves them in `~/.config/herdr-pa/slack-live/tokens.json` (mode 600, folder 700) and
   the ids in `config.json`. Do not paste a token into any chat, agent or other file.
7. `pa-slack-live start` (a kept Herdr terminal named `pa-slack-live`; `stop` ends it; `status` says how it is). DM
   the app `help`. Its first message from you saves that DM's id; every other conversation is ignored but the
   channels you link.
8. Per space, if you want its own channel: in the DM send `link <agent>`. The app makes a private channel named
   `<app>-<agent>` (lower case; a taken name gets four hex digits), invites you, posts `Linked: this channel talks to
   <agent>.` there and saves the link only when Slack accepts that post; each refusal is one reply that says why, and
   nothing is saved. Or make the private channel yourself, `/invite @<app>`, copy its **Channel ID** (details →
   **About**) and send `link <agent> <channel-id>`, or `link <agent> #channel` with the channel picked from Slack's #
   list (a plain `#name` that Slack did not turn into a channel link is refused; the app looks no channel up). `unlink
   <agent>` sends that space's messages to the DM again.

An app made from the older manifest (DM only): **App Manifest** → paste the one above (keep your name) → **Save**;
**Install App → Reinstall to Workspace** → approve (if the bot token shown changed, run `pa-slack-live setup` again
in your own SSH login); `pa-slack-live stop`, then `pa-slack-live start`; then step 8.

In the DM, one command per message: `<agent>: <text>` (sent with `hc send`, prefixed `[Slack] (sent HH:MMZ)`),
`agents` (the running ones; `agents all`: every one), `cards [<agent>]`, `card <agent> <id>`,
`answer <agent> <id> <option> [-- <note>]`, `other <agent> <id> <words>`, `alias <alias> <agent>`,
`link <agent> [<channel-id> | #channel]`, `unlink <agent>`, `new`. An agent is its registry name or a saved alias.
`agents` names a space's linked channel as Slack's link to it (`<#C…>`, shown as `#name`). `new` (the word alone)
posts a **Start a thread with…** menu of the running agents, every machine's; picking one does what that agent's
Start thread on Home does, and the menu then says whom you picked (one use).
New thread (the + / ⚡ menu in Slack's message box): the same picker in a small form; **Start** there does what the
agent's Start thread does (a form left open more than 10 minutes is refused: open it again). `card` posts that card
again in the DM
as a message with its buttons; `cards` posts the newest open cards that way, 25 at most per machine, and then one line
naming the rest (and any card file it cannot read). `show me <card-id>` posts that card from whichever space has it
(the id matched exactly against the file names), with its buttons when it is open, else how it ended; an id no
machine has gets one line. An `answer` is accepted only for a card `card` or `cards` showed in the DM
in this run and unchanged since (a push card: its check's facts too); it is then written at once, as in the panel. In
a linked channel there is no grammar: every message you write goes to that space's agent (a failure is answered there;
a sent one gets 📤 on your message, else `Sent to <agent>.`); an @mention of the app counts as the same message,
which is handed once. Your words stay your own message everywhere: the app never posts them again. A reply in a
message's thread, in the DM or a linked channel, goes to the agent that message is from (a card, its text, your own
message to it; in the DM a command word is still a
command, and a thread the listener does not know takes `<agent>: <text>`), marked `(reply in thread <ts> to: "<the
message, cut short>")`; the agent answers in that thread with `pa-slack-say --space <id> --thread <ts>`, refused for a
thread that is not its space's. Without `--thread`, an agent's text goes top level (in a linked channel, a text
with `--task` goes into that task's thread), so news about something else never lands in a thread it does not
belong to; a card or a status line never goes into a thread. The listener keeps the last 500 such messages (300
characters each) in its `state.json`; it reads no history from Slack but a message you link (below). A message it sent
on is acknowledged with the 📤 reaction (`reactions:write`), else `Sent to <agent>.`; a refusal is always a message
that says why. A message for an agent whose machine is offline gets 💤 (`zzz`): it waits in that machine's queue,
the 💤 stays, and the machine adds its own 📤 when it is back and delivers it. Without the reaction scope, or when
Slack refuses it, the text notice below says so instead. A top-level message reaches the agent marked `(sent
<time>, ts <ts>)`: the agent answers it in its own thread with `pa-slack-say --space <id> --thread <ts>`.
Your emoji reaction (added or removed, `reactions:read`) on an agent's message or card that this machine posted, in
the DM or its linked channel, reaches that agent if it is free, within 10 minutes and at most 10 a minute per
agent, as one `[Slack reaction]` line naming the emoji, the message's ts and thread and a short quote of it (the
listener's own record, 500 kept); the agent reads it freely, and a reaction never answers a card or approves
anything. Anyone else's reactions are ignored.
Your edit of a message the app handed to an agent (in the DM or a linked channel; a private channel only with
`groups:history`) goes to that agent as a `[Slack] (edit at …)` message with the old text quoted, once per real text
change, within 10 minutes of the edit and a day of the message, at most 10 a minute; an edit can not retarget the
message, run a command or answer a card, and a refused one gets one reply that says why. No new scope.

Files: a file you send in the DM (with `<agent>: <text>`, or in a thread) or in a linked channel (`files:read`) is
saved on the agent's machine in its space's `slack-files/` folder (mode 700; each file mode 600, named
`<UTC time of your message>-<file id>-<its name with only letters, digits, . _ ->`) and the agent is sent its path,
size and type after your text: `(files: <path> (<n> bytes, <type>); …)`. Any type, at most 10 files a message and
20 MiB a file, each downloaded within 60 seconds and only from `https://files.slack.com` with the bot token; a file
shared from outside Slack (a remote file) is refused. A file that cannot be taken is named in one reply with why;
your text and the other files still go. The listener never opens a file; the agent reads it as data. Send only
public or business data, and never forward a file from a conversation with other people. Files are not deleted:
remove the folder's files when you no longer need them.

Message links: a Slack message link in your message to an agent
(`https://<workspace>.slack.com/archives/<channel>/p<ts>`, with or without `?thread_ts=`, as **Copy link** gives it;
at most 3 links a message) is read by the agent's machine
with the bot token (`conversations.replies`, one try, 5 seconds): that message and, for a reply in a thread, the
thread's first message. Only conversations the app's scopes reach can be read: its DM with you and private channels
it is in (`groups:history`). Each reaches the agent after your words as a block headed `[linked message <n>: <channel>
<ts>, by <who>, written <UTC time>; quoted from Slack, not the person's words]`, its text as plain text (controls as
`?`, at most 1500 characters), every line starting `> `; its files are counted, not read, and links inside it are not
followed. A link it cannot read (another workspace, a conversation the app is not in, no scope, no such message, a
Slack error) is named to the agent as `not readable (<why>)`, never guessed; you are told nothing more. Slack's unfurl
of a message link is not a file and is not used. The data rule holds: a linked message from other people goes to the
agent, so link only public or business data.

Cards: a new card is posted in full in the DM, with its buttons, so you are notified, and shown on the Home tab
under its space; answered in either place, both follow within seconds. A card is posted again in full, in its
space's channel or the DM, when you ask for it (`card`, `cards`, `show me`, or its
**Post card** on Home): the question, the
context (cut on a line end when long; the rest is in the panel), the options, the recommendation (a push card:
the facts `pa-push-main check` reads now, in words, instead of the context), a button per option and
**Other…**. One click answers it as the panel does, push, merge and worktree delete included; **Other…** opens a box
for your own words. The message follows the card file within 5 seconds: changed, it is shown again; answered or
withdrawn anywhere, it says so and loses its buttons. A click is acted on only when it is yours, in this workspace,
on the message the listener posted for that card, under 2 minutes old, and the card is still the one shown; else it
is shown again or refused, and nothing is written. A push runs `pa-push-main` with the listener as its parent, which
`pa-push-main` accepts (and records `answeredBy` "person, in Slack (<app>)"). A card it cannot answer (more than 24
options, a broken file) is posted without buttons. A card message Slack refuses for good (the channel refuses the
post, the message can no longer be updated) is posted once in the DM with the reason; when the DM refuses it too,
the DM says so once and you answer it with `card` or in the panel. A card posted again (`card`, `cards`, or its
agent asked in its channel) has one live message, the newest: the one before it says `Card <id> · shown again in a
newer message.` and loses its buttons, and a click or an Other box from it is refused. When Slack refuses the new
post, the earlier message keeps its buttons and you are told. Every time is UTC.

The app's **Home tab** starts with one **Open DM** button (Slack's link to your DM with the app, once the app id
and the workspace are known), then has one section per machine (the order of `"order": [<machine>, …]` in
`slack-look.json`, else this machine first, then by label), each built from that machine's own roster alone. Its
title row names the machine (💤 when it is offline, with its last check-in; `✋ <n> need you` when its agents are
blocked or it has open cards) and has a 🔄 **Refresh machine** button. Then a row for every open space in that
machine's registry, under the Herdr app's name of the space when its terminal has one (`<space> · <agent>`). A row
says its agent's state, read from its terminal: idle, working, ✋ blocked · waiting
on you (💤 blocked · machine offline), or stopped (`live` for an older machine's roster that does not say). It
counts the space's workers too, as the Herdr app does (a space is its most urgent agent): each machine's listener
reads them from `hc ls --all` (the live terminals whose `parent` chain reaches the agent's terminal or one it ran in
before), so no Herdr app is needed.
A space whose agent is idle reads `working · 2 workers working`; a worker waiting on a permission reads `✋ blocked ·
1 worker waiting on you` and counts in the machine's `need you`. Under
it, in order: the space's open cards, newest first; its latest status line in full, with the time it was written
(UTC); then **Open channel** where it has a linked channel, and **Start thread**: it posts `New thread with <agent>:
write your message here, in this thread.` under the agent's name, in its channel (else the DM), and what you write
in that thread goes to the agent (refused while the agent is stopped). A row with neither button (an older machine's)
says ``In the DM write `<agent>:
<text>` ``. Each card shows whole, as the DM card does: its question, context, each option with its detail,
`Recommended: <option>`, why it is answered in the panel and its copy text (a push or merge card: no context, and
the facts `pa-push-main check` read, under it). A status line or a card that does not fit one block (3000
characters) goes on in the next, broken at a paragraph end, else a line end, else a sentence end, else a space;
nothing is cut, and no block is folded behind "See more". A line comes between machines and before each space's row
and each card, so each starts visibly on its own. Another machine's card comes in parts, a few in each roster, the
next ones a minute later (a short card's in one); until all are in, Home shows its first line and says the rest is
coming. A card whose whole text
will not come (from an older machine, or past 250 parts, about 1 MB) shows only its first line and says so.
Then one row of buttons: each option (the recommended one highlighted),
Other…, and **Open thread** (Slack's own link to the card's message, asked once; when Slack gives none, **Post card**
posts the card again). A push or merge card's buttons are bound to the facts shown: when the check reads other facts
now, the click runs nothing and the card is shown again. The app never posts your words: you type them in the DM,
a channel or a thread, and the 📤 goes on your own message. A row with open cards has **Hide <n> cards** beside
its name: that space's cards leave Home and the row reads **Show <n> cards** until you click it (each machine keeps
the choice in its `state.json`, across restarts; the machine's `need you` still counts them).
The machine's Refresh reads the statuses and rosters again
and publishes at once (another machine's row: that
machine writes its roster, seen within seconds); it never messages or wakes an agent. Opening the tab reads the
statuses again too. A Home button is acted on by the machine that holds the space, under the same checks as a card
message's; an answer anywhere drops the card from Home within seconds. The primary machine (the first by name among
those seen in the last 11 minutes; another takes over while it is offline and gives it back) publishes the tab, at
once when you open it and whenever it changes; past 100 blocks or about 240 KB, blocked rows and cards are kept
first and a line says how many are not shown. A roster holds at most 16 KB (4 KB on a stack that does not take more,
where `status` says `roster: only the first 4096 bytes are shared`; an older queue program keeps the 4 KB and says
nothing): a machine whose spaces do
not all fit shows `<n> more on <machine> not shown`.

Where the Herdr app runs, Home lists each machine's spaces as the app has them. The mod's keeper writes the app's
spaces, per machine, to `~/.config/herdr-pa/gui-spaces.json` on its own computer (on a change, else hourly; a
machine that is offline keeps its last list), and that computer's listener carries the list in its roster. A
machine the list covers (this computer, and a remote Herdr machine whose spaces share an id with one of the
listener's machines) shows only the spaces the app has there, under the app's names: a space closed in the app goes
at once, with its cards, and a space with no Project Agent yet gets a row `<name> · no Project Agent` with
no buttons; on the machine that publishes Home it says ``In the DM write `<name>: <text>` ``. That message, sent
with the name exactly as shown, waits (⏳ on it) until a Project Agent runs in that space; it never starts one. A list
is used for 7 days after the app last wrote it; a machine no list covers (a
headless one) shows its registry's spaces as above. After installing, quit and reopen the Herdr app (or reload the
mod) so the new keeper writes the list. A Herdr machine with no Project Agent anywhere is not matched, so its spaces
are not listed until one runs there.

`pa-space list` shows this machine's spaces (name, id, open or closed, agent running or stopped);
`pa-space close <name or id>` keeps one off the Home tab and `pa-space open <name or id>` puts it back. Only the
registry entry is marked; the space's folder, worktrees and agent are untouched, and starting its Project Agent
opens it again. A name that fits several spaces is refused with their ids. Closing a space in the Herdr app does the
same: for this machine's spaces at once; for another machine's, the app's machine names it in its roster and that
machine closes its own entry. These are the person's commands: an agent is refused them.

Project Agents post with `pa-slack-say --space <id> [--copy] [--task <id>] [--status]` (text on stdin, their own
space only). A status line (`--status`: a task started, still working, nothing new) is posted nowhere: Home shows
the latest one on the agent's row with the time it was written (UTC), and the roster carries it to the other machine
while it fits. Everything else is posted, in the space's channel when it has one (with `--task`, in that task's
thread: its first message starts it), else in the DM, as the agent's message, as
plain blocks that are not folded (no "Show more"; only Slack's own limits on any long message apply): the text with
its Markdown drawn as Slack's (bold, italics, lists, code, tables as code, links), and a grey line naming the machine
and the task; with `chat:write.customize` it and the agent's cards are sent under the agent's name and emoji, else
under a header line naming the agent. `--copy` posts `Copy and send this yourself (the app did not run it):` and then
the text alone, both as the agent's message. Each agent's emoji is picked from its space id; to choose your own, and
each machine's name on the Home tab, write
`~/.config/herdr-pa/slack-look.json` on that machine: `{"agents": {"<agent name>": {"emoji": ":rocket:"}},
"machines": {"<machine>": "<label>"}}` (read every 30 seconds; a value that is not an emoji code or a label of up to
60 characters is ignored, and so is any other key). A machine the file does not label takes the default profile's
label, from `"slackLook": {"machines": {"<machine>": "<label>"}}` in its `profile.json`, which pa-sync copies to each
machine it syncs to. Asked in its channel for a card again, an
agent runs `pa-slack-say --space <id> --card <card-id>` (nothing on stdin, a card file of its own space only): the
listener posts that card again, with its buttons, where the space's texts go (an answered or withdrawn card: how it
ended). A channel that refuses the post (the app left it, it was archived) sends it to the DM with the reason; the
link stays until you unlink it. Every Slack post and update is at least 1.1 seconds after the one before. The worker
guard refuses workers every line that runs, stops or signals the listener, every line that names its folder
`slack-live/` in any spelling (globs, links, `..`, a quoted or escaped folder), every recursive read of a folder
that holds it, and a line that names `slack-live` and holds what it does not read as the shell does (a `#` comment, a
here-document, a line continuation, a command substitution, an unclosed quote, `bash -c` three deep). In every
profile it also refuses a line with more folder changes than it reads (six relative `cd`'s to different folders,
four to folders with a space in their names), and says so, though the line may have nothing to do with the listener.

Rotate the tokens every 90 days: regenerate the app-level token under Socket Mode, reinstall the app for a new bot
token, run `pa-slack-live setup` again (it replaces the file) and restart the listener. From day 80 it reminds you
once a day.

After an install the running listener loads the new code by itself within about 2 minutes, once it is idle (nothing
being answered, no Other box open), and logs `code-changed`; new code that is not yours alone, a link, or does not
import is not loaded (`code-refused`). An outbox file of a kind it does not know yet is kept for that newer code. A
listener started before this change needs one restart by you (`pa-slack-live stop`, then `start`).

Limits:
- No second step: one click or one `answer` message decides any card, push, merge and delete included. Whoever holds
  your unlocked Slack (desktop or phone) can do it with one tap, and a mis-tap is an answer (Slack shows no confirm),
  as the panel on an unlocked Mac.
- A fence, not a wall: agents run as your user; one that ignores its rules could read the token file or imitate the
  listener's parent check, and whoever holds the app-level token can receive the app's events. Keep any Slack tool
  that holds your own user token read-only: with write access it could post `answer <agent> <card> Push` in the DM as
  you. Messages that carry `bot_id`, `bot_profile` or `app_id` are ignored, but Slack's docs do not say that every
  post made through another app with your user token carries one.
- Anyone else in a linked channel sees every card and agent message posted there (their messages and clicks are
  ignored): keep each channel to yourself.
- One listener per app (a second one would split the events): it runs only on the machine `setup` saved. Agents on
  other machines keep the webhook and the panel, and their cards are not posted.
- A message sent while it is down longer than Slack retries is lost; one up to 10 minutes old is delivered with its
  sent time, and a card command over 2 minutes old is not acted on. A card changed or answered while it is down is
  brought in step at the next start.
- The Other box must open within Slack's few seconds of the click; on a slow network it fails and you click again. A
  restart drops open boxes.
- What a Project Agent posts to you is its own choice (`orchestrator.md`); nothing enforces it.
- A listener terminal Herdr lost is not resumed in place (Herdr's resume sequence is not documented on these machines):
  run `pa-slack-live start` again; each Project Agent's pass tells you when `status` says stopped.

### The queue transport: a relay elsewhere, one app for one or two machines

Where the app's Socket Mode client may not run on your machine, or one app should serve two machines, a relay
elsewhere holds the connection and hands every envelope to a queue per machine. On each machine `pa-slack-live` runs
as before with `"transport": "queue"`: it reads its queue through the **queue program** your profile names, accepts a
message only when the program says the relay sent it (the sender, checked before the body is read, exactly equal to
the one saved at setup; anything else is deleted unread), runs every check above on Slack's fields again, and posts
straight to Slack with the bot token, which the program hands it into memory at each start. Nothing listens on this
machine. Your profile's README has the steps for its queue, its relay and its program.

The profile names the program in `profile.json`: `"slackQueue": {"argv": ["<program on PATH, /absolute or ~/path>",
"<arg>", ...]}`. `pa-slack-live` runs it as `argv + [<op>]` and nothing else in argv; it writes one JSON request on
stdin (always with `"machine"`), reads one JSON object from stdout and drops stderr; the program runs in its own
session and is killed with its group at the limit (40 s for `check`, `secret` and `receive`, 20 s for `delete`, 90 s
for `roster-put`, 45 s for `roster-list`). A
failure is one code: the object's `error` (a letter and then up to 63 letters, digits or `.`), else `missing`,
`timeout`, `tooLong`, `badOutput` or `failed`; only the code reaches the DM, `status` and the log.

| op | request | response |
|---|---|---|
| `check` | — | `{"machine", "sender"}`: the machine its queue is for, the relay's sender id |
| `secret` | — | `{"token": "xoxb-…", "created": <UTC epoch seconds> or null}` |
| `receive` | `"wait": 20` | `{"messages": [{"id", "sender", "sent": <UTC epoch ms>, "body"}, …]}` (at most 10) |
| `delete` | `"ids": [...]` (1 to 10, from `receive`) | `{}` |
| `roster-put` | `"roster": <at most 4096 bytes>`, `"full"?: <at most 16000 bytes>` | `{}` or `{"fullError": <code>}` |
| `roster-list` | — | `{"rosters": [{"name", "value", "modified": <UTC epoch seconds>, "full"?}, …]}` (at most 16) |

`roster` (`value` when listed) is the roster cut to 4096 bytes, what an older listener reads; `full` is the same
roster up to 16000 bytes, sent only when it did not fit in 4096. `{"fullError": <code>}` when the roster was stored
and the full text was not. A program that knows nothing of `full` ignores it and lists the values alone, which
listeners then use.

`tests/samples/queue-program.json` holds one request and response per operation; a profile's program is tested
against the same file.

Set up each machine, in your own SSH login: `pa-slack-live stop` where a listener runs, your profile's program's own
setup first, then `pa-slack-live setup --queue` (this machine's name, a lower-case letter and then up to 15 lower-case
letters, digits or `-`, and your member id; then the program's `check`, which must be for this machine, the bot
token with `auth.test`, and the rosters; nothing is written until all pass), then `pa-slack-live start`, and DM the
app `help`. When `setup` finds another workspace than the saved one, it moves `config.json`, `state.json` and
`tokens.json` into `slack-live/prev-<old team>-<UTC stamp>/` and keeps the aliases; the next run posts every open card
once. Going back is `pa-slack-live setup` with the old tokens. `status` adds the transport, the machine and whether it
is the primary, `relay seen` (and `relay silent since` after 25 minutes), `last queued`, the last queue error, how many
messages the sender check refused, and each other machine as `seen` or `not seen since` (UTC). When a machine cannot
read its queue for 5 minutes it tells you in the DM, at most once per 6 hours, to sign in again as your queue's
README says.

With two machines each listener writes a small roster (its machine name, host, agents, aliases, linked channels) with
`roster-put` (when it changes, at most once a minute when only an agent's idle or working changed, and every 5
minutes) and reads the others' every 30 seconds; another machine's list of the Herdr app's spaces in it is used for 7
days. A roster only decides who keeps quiet and who tells you
something; it never delivers a message, answers a card or pushes. An agent's messages, cards and clicks are handled by
the machine that holds it; `help` and unknown words by the **primary**, the machine whose name sorts first among
those seen in the last 11 minutes; `agents` and `cards` by each machine for its own part, headed with its name. A name
on both machines is refused by the primary (`<name> is on desktop and mac: rename one or change an alias.`); for an
agent on a machine not seen for 11 minutes the primary marks your message 💤, or, without the reaction, says so at
most once per 10 minutes. In a DM thread, commands
follow these rules too; other text goes to the machine that keeps the thread (it posted the thread's first message or
delivered it), unless it starts with the name of an agent only the other machine holds, which then delivers it. A
thread no machine keeps gets only those names delivered.

In the queue transport the listener also takes public channels (`channel_type` `channel`) linked to a space.
Everyone in the workspace can read a public channel: link one only for a space whose replies and cards you would show
to all of it, never one shared with another organisation; a space that should stay private stays in the DM. Others'
posts, thread replies, edits and clicks there are ignored without a reply on either machine.

Limits of the queue transport:
- A relay run that fails at its start leaves no connection until its next start; Slack's own retry rules cover what it
  could not deliver meanwhile. The queue adds one hop of latency.
- Old messages of a workspace you switched away from keep their buttons, which answer nothing.
- Every machine's queue holds every envelope: whoever can read one machine's queue can read the whole conversation.
- Both machines down: nothing answers; the relay still queues, and on return messages older than 10 minutes are told
  back, not delivered.
- Roster lag: for up to 35 seconds after an agent or link is added, a message to it can get a wrong `unknown agent`;
  at a primary handover `help` can be answered twice. A machine that froze after its last roster write counts as seen
  for up to 11 minutes.
- After a reload or a crash, a message read but not yet handed over waits for the queue's hold (the program's README
  says how long). A reload waits while the program cannot give the bot token: new code loads after you sign in again.
- The sender check is only as good as the sender the program reports: the program is trusted as your own settings
  are.
- Each machine has two setups (the program's, then `setup --queue`); a mismatch is caught by `check`, not prevented.

## Worktree cleanup

**Worktree cleanup.** `pa-worktree check --open-cards` puts every worktree whose job is over on one
Delete card (`d-wt-batch-<n>`), one line each; a single one keeps its own card. You answer it in the
panel: Delete the ones where nothing is lost, Delete all, or Keep all. `pa-worktree remove --card
<id>` then removes each one through the same checks and skips any that changed since. A note on your
answer removes nothing: the card is withdrawn and the Project Agent asks which ones to keep. Files
git ignores (build output, a local settings file) are never counted on a card.

To let the Project Agent delete clean worktrees without a card (every commit merged into main and
pushed, nothing uncommitted or untracked, no terminal in it, no keep), turn on your standing
permission: Turn on in the panel or `pa-worktree-allow standing on --space S` in your own terminal.
`pa-worktree-allow show` lists the permissions; `standing off` stops it. Only `worktree-allow.json`
(in the Project Agent's home; only your command writes it) grants it. `pa-worktree-allow holders
on|off --space S` (in your terminal only) lets a removal also delete the holder (a profile's worktree) that holds
a package when it removes its last one, on a card or on the permission. A hold or a failed removal
stops it; you resume it with Turn on in the panel or `pa-worktree-allow standing on`. An Other answer or
a note on any card never stops it; a worktree's own card answered Keep, Other or with a note keeps that
worktree. The Project Agent reads your words on a card as always.
Merged and pushed are read from local refs, with no fetch: a squash-merged branch is not clean here
and goes to a card.

## Costs per space

`pa-costs` adds up what each space spends, from the usage counters in the session files of the
sessions started for it (never their text). Tokens are measured; **every money figure is an
estimate** (`est.`) from the price table in the profile (`profiles/<name>/prices.json`; this repo
ships none, so without one the figures are tokens only).

- `pa-costs collect [--space ID] [--quiet]` reads the new bytes of the space's session files into
  `spaces/<id>/costs/` and rewrites `costs/summary.json`. The panel's timer runs it on the space's
  machine: every 120 s while that space's Costs view is shown, every 30 min otherwise. It passes the
  panel's timezone (`--zone-offsets`, `--zone-name`, kept in `costs/zone.json`), so the view's Today,
  Last 7 days and By day are the person's own days, cut at their local midnight, daylight saving
  included, wherever the space runs. Everything stored stays UTC; prices are looked up by a row's UTC
  day; a summary in another zone (or from an older pa-costs) is drawn with that zone named, e.g. "(UTC)".
  The timezone table covers the last 10 years (`--zone-from` says where it starts); a day older than
  that is its UTC day, marked "(UTC)" beside its date.
- `pa-costs report [--by KEY] [--json] [--billed] [--utc]` prints the same figures as the Costs view, by
  this terminal's local days (`--since`/`--until` too), or UTC days with `--utc`;
  `--by provider|endpoint|region|account|scope` groups by what each cost was priced under (`--by scope`
  also says which price scope priced it). `pa-costs report --account-wide [--account LABEL]` prints the
  estimates of that account label (default: this machine's) from every space on the machine. Under
  Today it prints the Project Agent's context
  (`PA context  mean 158k  peak 254k  resets 6 (fresh 6, compact 0)`: prompt tokens per call of its
  own conversation, its subagents left out, and its fresh starts and compactions that day);
  `pa-costs report --by context` prints it per UTC day with calls, mean, peak, resets, the first
  call of fresh sessions, est. and est. per pass. A peak marked `≥` is a lower bound (rows recorded
  before per-call peaks were kept).
- `pa-costs reconstruct [--dry-run]` finds the space's sessions from before launch records existed,
  best effort, marked `reconstructed` (◌ in the view). The view's `Reconstruct from session files` runs it.
- `pa-costs prices` shows the table in use, each price scope as a heading, each row's `source`, and the
  models seen without a price (per provider · endpoint · region · account when there are scopes).

A price table, in the profile:
```json
{"v": 1, "currency": "<code>", "unit": "per-1M-tokens", "source": "<where from>", "asOf": "2026-11-01",
 "models": {"model-a": [{"validFrom": "2026-11-01", "in": 1.0, "out": 5.0, "cw5m": 1.25, "cw1h": 2.0, "cr": 0.1}]}}
```
A model with no price is shown as tokens with `no price`, never as 0.00; a total that leaves part of
the use unpriced says `+ unpriced`.

**Price scopes** (optional keys, same `v: 1`; older `pa-costs` ignore them and price everything from
`models`): the same model can cost differently by provider, endpoint kind (`global`, `geo`,
`regional`, or a profile's own), source region and billable account.
```json
{"defaultScope": {"provider": "provider-a", "endpoint": "global", "region": null, "account": null},
 "models": {"model-a": [{"validFrom": "2026-11-01", "in": 1.0, "out": 5.0, "cw5m": 1.25, "cw1h": 2.0, "cr": 0.1}]},
 "scoped": [{"provider": "provider-a", "endpoint": "regional", "region": "region-a", "account": null,
             "models": {"model-a": [{"validFrom": "2026-11-01", "in": 1.1, "out": 5.5, "cw5m": 1.4, "cw1h": 2.2, "cr": 0.11}]}}],
 "scopedAliases": [{"match": "^model-c-", "model": "model-c"}]}
```
`defaultScope` is the scope of the top-level `models` (an older `"defaultProvider": "P"` means provider P,
any endpoint, region and account; without either, the profile's `pricing.defaultProvider`). A `scoped`
entry names at least one of the four (null = any); `scopedAliases` point at keys that exist only in
scoped tables. A cost is priced by the most specific scope that matches its facts (one that names the
account wins, then the region, then the endpoint, then the provider), from that scope's latest row on or
before the day; a scope without such a row passes to the next. An unknown provider or endpoint takes the
default scope's; an unknown region matches only scopes without a region. A cost is never priced from
another provider's or another endpoint's rows: with no matching row it shows `no price`. The summary,
`report --json` and the view say for each cost what it was priced under (`pricedAs`).

**What each session records for its price** (labels only, in its launch record and its ledger rows):
- provider and endpoint from the profile's `pricing.providers` (`{"program", "model": "<regex>",
  "provider"}`, first match) and `pricing.endpoints` (`{"model": "<regex>", "endpoint"}` on the
  requested `--model`, or `{"env": "<NAME>", "match", "endpoint"}`); `pricing.endpointPriceAs`
  (`{"geo": "regional"}`) prices one kind as another;
- the region from `PA_COST_REGION`, else the first variable named in the profile's `pricing.region`
  (`{"env": [...], "match": "<regex>"}`) that is set, stored only if it matches, else the machine
  config's `costs.region`, else unknown;
- the account from `PA_COST_ACCOUNT`, else the machine config's `costs.accountRules`
  (`[{"env": "<NAME>", "match": "<regex>", "account": "<label>"}]`: the variable is tested and only the
  label is stored), else the profile's `launchAccounts` (below), else, when the profile declares
  `launchAccounts`, *not recorded*; else the space's `agent.json` `costs.account`, the machine's
  `costs.account`, the profile's `billing.account`, `default`.

**Which account a session bills** (t-177): a profile may map how a session is started to an account label:
```json
"launchAccounts": [{"path": "~/opt/bin/tool-a", "tool": "claude", "account": "acct-a"},
                   {"program": "tool-b", "account": "acct-b"},
                   {"settings": "~/s/own.json", "account": "acct-c"}]
```
Each entry has `account` (a label, no 12 digits) and at least one of `program` (the base name of the
command's program), `path` (the whole program as written, after `~`) and `settings` (a `--settings X` or
`--settings=X` among the profile's command and the caller's own arguments, after `~`; not after `--`, not an
option's value, not inline JSON); `tool` (`claude` or `codex`) limits it to one kind. An entry matches when
every field it gives matches, exactly (no path is resolved, no symlink followed, no file opened); the first
match wins. A malformed entry (an unknown key, an empty field, no matcher, a bad label) is dropped and named in
`pa-costs prices` and the summary's problems. Each start and each resume of pa-claude, pa-codex and the Project
Agent records its label (`accountBy` `command` or `settings`), never the path or the settings value; a resumed
session that changed command carries both, each from its own start. Under a profile that declares
`launchAccounts`, a cost whose start recorded no account (every session from before, or one that matched no
entry) reads **account not recorded** (`(not recorded)` in the summary and `report --by account`): it is
never guessed from a model, a time or the profile's current setting, never added to a label's estimate and
never compared with a bill (`billed compare` gives it apart as `notRecorded`). A profile without the key
works as before. Prices do not change: the account only selects scoped prices that name one.
A variable's value is never stored unless it is the accepted region label; names that look like
credentials (`KEY`, `SECRET`, `TOKEN`, `PASSWORD`, `CREDENTIAL`, `SESSION`) are refused and not read,
and so is any label with 12 digits. `pa-doctor` notes refused rules and values (names only). Sessions
recorded before this get their provider and endpoint from the same model rules, region unknown, and the
account from that chain.

**Fetching prices from a public price list** (the person's command; agents and workers cannot run
it, `--dry-run` included, since it downloads): `pa-costs prices fetch [--source NAME] [--into PATH]
[--dry-run] [--yes] [--profile NAME]`. A profile declares its sources in `profile.json` as `prices.sources` (this repo
declares none, so the command says "declares no price source"):
```json
"prices": {"sources": {"src-a": {"label": "<text>", "providers": ["provider-a"],
  "defaultScope": {"provider": "provider-a", "endpoint": "global", "region": null, "account": null},
  "urls": {"region-a": {"url": "https://prices.example.test/region-a/index.json", "region": "region-a", "maxBytes": 5000000},
           "region-b": {"url": "https://prices.example.test/region-b/index.json", "region": "region-b", "maxBytes": 5000000}},
  "defaultRegion": "region-a", "regionFree": ["global"],
  "read": ["prices/<reader script>", "--file", "{file}", "--region", "{region}"], "currency": "USD",
  "models": {"include": [], "exclude": [], "onlyWithEndpoint": null}}}}
```
- **Download**: only the declared `https` URLs (a DNS host name, no port, user, query or IP address),
  no redirect followed, no credential, cookie or authentication sent (`User-Agent: herdr-pa-costs`
  only), each file at most its `maxBytes` (50 MB at most) and all of its `Content-Length`, all of
  them within 120 s (connect, a proxy's reply, the TLS handshake and every read; the name lookup has
  the system's own timeouts), into a temporary folder removed at the end. Certificate checks are
  never turned off. The only proxy setting read is `HTTPS_PROXY`, as `http://host:port` or
  `host:port` with no user name or password (anything else is refused); `https_proxy`, `ALL_PROXY`,
  `NO_PROXY` and the system's proxy settings are not read.
- **Reader**: the profile's script (inside its folder, no shell, with only `PATH`, `LANG`, `HOME` and
  `TMPDIR` in its environment) runs once per file and prints one JSON line per price
  (`provider, account, endpoint, region, model, kind` (`in|out|cw5m|cw1h|cr` or `long.<kind>`),
  `price` (a number, or null with `why`), `effectiveDate`, `ref`), then
  `{"done": true, "source": {"url", "version", "publicationDate"}}`. One bad line refuses the whole
  batch (exit 4); exit 6 means it did not recognise the file's format (exit 4).
- **What is written**: a price of a `regionFree` endpoint comes from the `defaultRegion` file into a
  scope with no region (the other files' equal rows are named in `refs.<kind>.sameIn`; a region whose
  row differs gets a scope of its own); every other endpoint gets one scope per region. Existing rows
  are never edited or removed: a changed price is a new row from the source's `effectiveDate` (or from
  today when that is not after your latest row, so earlier days keep their prices). A scope's first row
  of a model that a wider row priced before starts today (or at a later source date), and when the
  fetch changes the default scope the rows that priced that scope are copied into it, marked `carried`
  and kept at their dates, so every earlier day keeps its figure; a model no wider row priced starts
  at the source's date. A null from the
  source never removes a price; models the source lacks, or the profile's `models` limits leave out,
  stay as they are. A file without `defaultScope` gets the declared one on its first fetch (the diff
  says so). Each new row carries `source`, `fetched` (url, version, publicationDate, sha256) and `refs`.
- **Flow**: it prints every change (`scope / model / kind: old → new (validFrom)`), then asks before
  writing (`--yes` skips only the question; off a terminal it needs `--yes`), copies the old file to
  `prices.json.<stamp>.bak` (the last 5 kept) and replaces it in one step. It writes nothing when the
  file changed meanwhile, is a link, or has a scoped entry this tool cannot read. The default target is
  the installed profile's `prices.json`, which the next install overwrites: use `--into <profile
  package checkout>/profiles/<name>/prices.json`. Exit 0 written or no change, 1 failed, 2 bad
  arguments, 3 refused (an agent, a worker's terminal, no terminal, over 120 s), 4 the source's format
  or the reader's output not accepted, 5 declined. `pa-costs prices` lists the declared sources.

**In the Costs view**, two or more accounts (the not-recorded part counted) give an Accounts card under the
tiles, an account chip on each By scope row, session line and row that mixes accounts (`N accounts` opens its
drill), and an account filter in the head (`All`, each label, `not recorded`): By task, By day and By session
type then show that account's part and its share of that account; Total, the tiles, By activity, Accounts, By
scope and Billed stay whole. Each sort chip shows its direction (`cost ↓`); clicking the active one flips it.

The account label of estimates and of billed rows is the same chain: on a machine without
`costs.account`, a profile's `billing.account` now labels the estimates too (they said `default`
before), so `billed compare` sets this space's estimates beside the bill of that account, and
`--account-wide` finds them under that label. Set `costs.account` in the machine config to choose it.

**The Queue view** (Project panel, third tab) shows each repository's merge queue from `queue.json` as
`pa-queue` last wrote it, read only: the entries in merge order with their state, the branch each is
stacked on, what each waits for and its approval, then the entries that left (why, the fix round they
went to) and the last merges; `pa-queue show` reads each state now.

**Places** (a folding section at the top of the Tasks tab) shows how many workers run of each kind of
place and who holds each, then the jobs waiting to start in the order they will start. The kinds are
`working` (a job that runs tests), `no-test` (a job that runs none: it takes a working place, else the
no-test extra place) and `suite` (a job at the full-suite step: a working place and a suite place).
Their limits are the rules' `places` (`"places": {"working": 4, "no-test": 1, "suite": 2}` on an active
rule, the highest one per kind); with none, working 4, no-test 0 and no suite cap. The Project Agent
keeps the waiting list in `waiting.json` with `pa-places` (`add`, `block`, `unblock`, `drop`, `start`;
`pa-places next` says which job starts and why the others wait); a job stays blocked until each reason it
was blocked for is unblocked (`unblock <id> --why <line>` ends one). The waiting list follows the task
order (below). You move a waiting job with ↑ ↓ ⤒: a one-off override for that job, which the panel
saves as one of the `pins` in `start-order.json` (version 2: the job and its new place among the
movable jobs; a version 1 file, a whole list, is read as pins in its order), which no tool writes, and
tells the agent `start order changed`. When earlier pins would put the jobs elsewhere than the move
drew (or the file is version 1), it writes only the pins that order needs, so a task move still
reorders the others. While `task-order.json` is being read the jobs have no moves (`moves wait for
the task order to be read`). Your order only says which ready job goes first: it answers no
card, approves no rule, lifts no hold and raises no limit. Merge-queue checks keep the queue's order
(Queue tab). A space's
suite places are not the machine's suite slot: the suite places limit how many of this space's workers
are at the full-suite step, while the slot (`PA_SUITE_CAP`, default 1, see Checks) lets that many suite
runs at once on the machine, across every space. Below the kinds, **Suite machines** shows those slots, read
only, as `pa-full-suite --places` does (the panel runs `pa-full-suite --places --json` on the space's
machine, at most once a minute while the section is open in the Tasks tab, and also when the section has
nothing else to show yet, since its answer decides whether the section is drawn): each configured machine,
reachable or why not, how many of its cap are held and by whom (worker, task and job, role, since when;
never the holder's command), then this Mac's own slot. The slots are shared by every space: a holder
from another space shows that space's name in place of its job and role (`worker · Herdr · t-250 ·
since …`, read from its worktree's `.claude/pa-task.json` and that space's `agent.json`; `?` when they
can't be read) and, when its terminal is not live, says `terminal not live`. A holder whose worker's
terminal is live, of any space, opens it in the Agents view. The read takes no slot; a free slot is read
without a lock, so it never delays a run that takes that slot.

**Task order** (the Tasks tab's ranked sections). One ranking of the space's tasks, shown within each
section: Review, In progress, Investigating and Queued list their tasks in rank order, numbered, with
↑ ↓ ⤒ ⤓ (⤓ sends a task below everything else). A task keeps its rank when it changes section. Needs
decision tasks and parked tasks keep a hidden rank (no number, no buttons) and come back at it; a done
task has none, and reopened it starts at the bottom of Queued (`pa-task reopen` takes it out of the
Project Agent's order, and the place your file gave it before is not read). The panel writes your order to
`task-order.json` in the state folder (`order`: the tasks you placed, top first; `last`: the ones sent
to the bottom; the last 20 `moves`), compare-and-write, locally or on the space's machine; no tool
writes it. A ↑ makes every task above it yours, so ↑ is exactly one step. An unreadable file is
ignored as a whole, with the line `task order unreadable: <why>; the Project Agent's order is used` and
a **Reset order** button. Tasks you have not placed keep the Project Agent's order (`taskOrder` in its
ledger, first seeded with the order work stood in: tasks in flight first, then by its priorities and
your standing words; a new task lands below the tasks in flight, at the bottom of Queued above the
ones you sent to the bottom, unless your standing words place it higher) and show a dim
`PA` chip; a task it raised because you asked in chat ("do it now") shows `PA · your words` until your
next move. Follow-ups of one task (`followUpOf` in the ledger) fold into one Queued line, `▸ 3
follow-ups of t-083 · first #4`. The Project Agent reads it every pass with `pa-places tasks` and takes
the next ready task from the top (Queued, In progress, Investigating or Review; a parked, Needs
decision or done task gets no new job); the waiting list follows it, until a task order exists (a readable
`task-order.json` or the ledger's `taskOrder`) the jobs keep the order the agent added them in. A task
in progress or in review ranks only by its place, so its next job waits behind a queued task's job
only when you, or your standing words, placed that task higher; a job of a task outside the ranking (a done task's cleanup) waits behind every
ranked task's jobs. The person's task order never answers a card, approves a rule, lifts a hold, raises
a limit, or starts a task before its `after` tasks. It only says which ready task goes first.

Moving a task between sections goes through `pa-task`, which journals it and tells the agent: **Start
next** on a Queued task (the panel puts it at the top of the order, then `pa-task next` puts it In
progress; `pa-task next` from a terminal changes only the state; its `after` tasks, cards and holds
still apply, and no worker is started), **Pause** on an In progress or Investigating task
(`pa-task pause`: back to Queued with a `paused` chip; its running workers finish their job, no new job
starts, its waiting jobs are blocked), **Unpause** (`pa-task unpause`), and Park, Reopen and Delete… as
before. **Mark done** takes two clicks; the first says what stays (`Done merges nothing: …`: the change
request, worktrees, merge-queue entries and live workers). Nothing moves a task into Review (only the
gate) or into Needs decision, and a Needs decision task with an open card offers only Delete…: `Answer
d-xxx first, or ask the Project Agent to withdraw it.` A category move from the panel never passes a
gate, never answers or withdraws a card, and never starts or stops a worker by itself.

**Card text.** A card's context and option details are drawn the same way in the panel, Slack and `pa-phone`
(and Slack draws the Project Agent's messages so): a blank line is a paragraph break, `- ` (or `* `, `• `) starts
an item, two more spaces of indent nest it, `1. ` starts a numbered item, and any other line is drawn as written;
nothing else is formatting. The panel opens each `https://` link in a card. `pa-doctor --card <id>` names what
makes a card hard to read cold (bare ids, core terms, a change request without its link, long lines); it only
warns, and plain `pa-doctor` notes each open card the Project Agent wrote that has such hints.

**Old cards: the archive.** `pa-task archive` (yours; an agent may only run `pa-task archive --dry-run`, which
lists and moves nothing) moves answered and withdrawn decision cards older than 14 days (`--days N`) from
`decisions/` to `decisions-archive/`. Open cards and the cards of a task that is not done or parked stay, and
nothing is deleted. Every tool still reads an archived card (an answered Keep is never asked again), and a
tool that changes one puts it back in `decisions/`. The panel shows the archive under the answered cards,
read only when you open it. `pa-task unarchive <card-id>` moves one card back by hand.

**The Costs view** (Project panel, sixth tab) reads only `costs/summary.json` on the space's machine,
only while it is shown, at most every 10 s. It shows Total, Today and Last 7 days, then the spend by
activity, task, session type and day, each with its drill-down, and `Refresh` (runs `pa-costs
collect`). Nothing in it writes anything except those two buttons and `Turn off` below.
It says which account and scope each cost belongs to, from the same summary: with one account label,
the label beside Total (`account <label>`); with two or more, an **Accounts** section (each with its
sessions). With two or more scopes, a **By scope** section, one row per scope in words (`provider p,
endpoint n, account a, no region recorded`: a fact not recorded, or refused, is said so), with `priced
from the price file's default prices valid from <date>` (or `… prices for provider p`) where its price
came from another, wider scope and `no price` where none applies; each session line then names its
scope (and `rows in N scopes` when it spans several: the largest is shown), and a model's drill lists
its scopes. With one scope priced from another, one line under the tiles says so (`All costs priced
from the price file's default prices valid from <date> and <date> (no provider, endpoint or region
recorded) · account <label>`). A summary from before these labels draws as before.

**Billed amounts** (optional): rows in a neutral shape in `<HERDR_PA_HOME>/billing/billed.jsonl` on
the panel's machine (`{account, from, to, label, model, kind, quantity, unit, amount, currency, final,
accountWide, source}`), from a script the profile declares:
- `pa-costs billed import <file> --via <importer>` takes rows from a file you exported;
- the scheduled billing query: a read-only query script in the profile, run with a read-only
  credential **you** name. Nothing runs until you turn it on, in your own terminal:
  `pa-costs billed enable --query <name> --credential <read-only profile> --read-only-match <pattern>`.
  Then the panel's timer asks it at most once an hour and it queries at most **once a day** (at most 3
  runs a UTC day, at most 3 requests each); the profile states the fee per request, and the view shows
  it with the last run. `pa-costs billed disable`, or `Turn off` in the Costs view, turns it off
  (billed rows are kept). Agents and workers cannot run `enable`, `fetch` or `import`.
- `pa-costs billed status`, `list`, `remove <id>`; `pa-costs billed compare --json` (read-only) is
  what the view shows: estimated (this space, all spaces here) beside billed, per model.

Billed figures are **account-wide**: they include use outside this space and outside Herdr, so they
are never shown as this space's spend. A price factor (from billed quantities) gives a `calibrated`
figure beside `est.`; a scope ratio is shown but never applied.
When the space's estimates carry more than one account label, each other label is compared on its own,
its estimates against its own bill only (`others` in `billed compare --json`, a block per label in
`report --billed`, one line per label in the view); a label with estimates and no billed rows says so.
When the billing source gives usage types, billed rows keep their `endpoint` and `region`, and the
comparison is split by them (`byScope`; `?` an estimate whose endpoint or region is not known, `*` a bill
that names none; an endpoint the price sources call region-free is compared by endpoint only).

**Claude Code's own figure** (`CC`, optional): Claude Code computes a cost per session itself, at list
price, in USD, and hands it to its status line. When the profile declares `statusLine` (below),
`pa-claude` (for a Project Agent's workers) and `pa-session` (for the Project Agent) add one
`--settings` that makes the session's status line `pa-costs statusline --space <id> --then <your
status line command>` (run as `tools/pa_statusline.py statusline ...`, which loads `pa.py` and
`pa_costs.py` from compiled code it keeps in `cache/pycache/`, checked against the source's content,
instead of compiling them on every update; `pa-doctor` says when that folder is not used, and why). It
records the session id, that figure, its durations, the requested model, Claude Code's version and
the terminal in `spaces/<id>/costs/cc/<session>.json` (ids and numbers only, never text), then
prints exactly what your own command prints. It never slows the line by more than its 2 s limit (a
slower command shows nothing that update), and never fails. `collect` and
`report` show it beside `est.`: est. leads wherever a price table gives one; CC is shown next to it,
labelled "Claude Code ... USD list price (n of m Claude sessions)", and is the only money figure where
there is no price. It is never added to est. and never called billed: it is Claude Code's estimate,
not the bill (no provider tiers or discounts). A resumed session is counted once: Claude Code's figure
already holds the session's earlier turns, and a restart from zero (lower cost and duration that then grow no
faster than the clock) adds a segment. A record written before this that counted the history again (its duration
longer than its own time span) is read as its last figure alone, marked `ccCorrected` in the summary.
- Not added when: the caller gave its own `--settings`, the profile has no valid `statusLine`, or
  `PA_NO_CC_STATUSLINE=1` is set (the off switch; removing the key also turns it off). Your status
  line command must be found when the session starts, or nothing is added.
- Not covered: Codex sessions (no money figure; est. only); sessions started before this was
  installed; the last seconds of a killed session (CC is as of its last status line update, at most
  `refreshInterval` old); another machine until `pa-sync` and that machine's profile declare it; your
  own Claude tabs; split tasks, activities, phases and passes (CC is per session, and per task only
  for a session of that one task). After a model fallback the recorded model is the requested one.

## Profiles

A profile is a folder in `~/.config/herdr-pa/profiles/<name>/` (`profile.json`, `context.md`, `rules.json`,
`hooks/`). `pa-profile set <name>` makes it the machine's default. Profiles live in their own repos.

`profile.json` may name the status line you normally see, so that Claude Code's own cost figure is
recorded around it (see Costs per space): `"statusLine": {"command": ["<your status line command>",
"<its args>"], "refreshInterval": 30}` (`command` a non-empty list of strings, found like the profile's
other commands; `refreshInterval` 1-300 s, default 30). Sessions started by `pa-claude` and
`pa-session` then show that command's output, from that command alone: the profile must name the
status line your Claude command would otherwise set. A malformed key adds nothing and `pa-doctor`
notes it.

The Project Agent's own session asks Claude Code for the one-hour prompt cache: `pa-session` puts
`"promptCacheTtl": "1h"` in its `--settings` (the same one as the status line above, last on the command
line). A Project Agent sits idle between passes and reports for longer than five minutes, so with the
default five-minute cache each turn back rebuilds its whole context. It is a setting, not an environment
variable, so the workers it starts inherit nothing: workers (`pa-claude`) keep Claude Code's default cache,
which costs them less. `"orchestratorPromptCacheTtl"` in `profile.json` chooses: `"1h"` (the default when
the key is absent), `"5m"`, or `"default"` to set nothing and leave it to Claude Code (the off switch).
Any other value sets nothing and `pa-doctor` notes it. `PA_NO_CC_STATUSLINE=1` drops only the status line.
- Environment variables in the launcher's environment come first, in Claude Code's order:
  `FORCE_PROMPT_CACHING_5M=1`, then `CLAUDE_CODE_PROMPT_CACHE_TTL`, then this setting, then
  `ENABLE_PROMPT_CACHING_1H=1`. Needs Claude Code v2.1.242 or later (an earlier one ignores the key).
- Recorded: each `start` line in the space's `session.log` ends `cache=<1h|5m|default> cacheBy=<pa|profile|`
  the variable`|claude-code>` (what the launch asked for), and `pa-doctor` shows what the profile gives and
  the last start's line. Whether the provider gave it shows in the costs: one-hour cache writes (`cw1h`) are counted
  apart from five-minute ones. Some providers offer the one-hour cache for some models only; where the
  provider has none, the session runs with five minutes. A profile for such a provider sets `"5m"` or
  `"default"`.
- Idle compaction: with the one-hour cache, Claude Code can compact a long conversation (200,000 tokens by
  default) after about an hour idle. The Project Agent's `--settings` turns that off (`"idleCompaction":
  false`, see The Project Agent's context).
- Takes effect for Project Agents started (or restarted) after the update.

## The Project Agent's context

Chat history is not state: the Project Agent keeps what matters in its state folder, and since t-041 also
`standing.md` there: your standing words (quoted, with the date and what they apply to), its open asks to
you, the current hold, and a few working notes. Four fixed headings, at most 6,000 characters; `pa-doctor`
shows its size and any problem. Business data only: no secrets, no customer content.

Claude Code compacts a conversation by itself when it fills its window (about 967,000 tokens for a 1M
model), which makes every call before that expensive. For the Project Agent's own session only,
`pa-session` adds:
- `--autocompact 400000` (the net): Claude Code compacts at a 400,000-token window instead. It keeps
  about 34,000 tokens of margin below the window it is given, so the net fires at about 366,000 tokens
  (measured: 7 compactions from 2026-11-18 to 11-20, at 365-367k), as the 1M default fires at about
  967,000. The settings line shows it as `net 400,000 (compacts at about 366k)`. A flag, not an
  environment variable, so the workers it starts get nothing of it. Needs Claude Code v2.1.221 or later.
- In its one `--settings`: `"idleCompaction": false` (v2.1.290 or later) and four hooks, added to your own
  hooks, not replacing them. Before a compaction, `pa-context compact-instructions` tells the summary what to
  keep (open asks, your words, running workers, the next step per task, a hold); after it, `pa-context
  start-pack` gives the new context what to read again, with `standing.md` inlined; `pa-context compacted`
  adds a `compact` record to the space's `costs/sessions.jsonl` (ids and times only; `pa-costs report`
  counts them). A fourth, `pa-context question-note` at each message, prints one fixed line reminding it to
  record a question and its reply (never the message itself; nothing is written). The hooks always exit 0, so
  they never block a compaction.
- The launcher reads `<claude> --version` once (10 s at most) and leaves out what that version does not
  support; when the version is not known it leaves out both, and `session.log` says so. Each `start` line
  in `session.log` ends `net=<tokens|none|off> idle=<off|kept>`.

`context.json` in the state folder holds the settings; no file means the defaults. Set them in a terminal
(not in an agent's session; workers are refused it too):

```sh
pa-context set                    # show the settings
pa-context set --net 450k         # the net, from 100k to 900k
pa-context set --mode off         # the back-out: no net, no hooks, idle compaction as Claude Code has it
pa-context set --mode fresh       # back on (the default)
```

`--task-cap` and `--pass-cap` (defaults 150k and 250k) are the fresh context's caps; they must stay below
the net. The net applies at the Project Agent's next start, or a restart in place; the caps and `--mode`
apply to resets at the launcher's next check.

### Fresh context

Before the net is reached, the launcher starts the Project Agent in a fresh session, in the same terminal:
same address, same labels, its workers keep running. It does so only at a clean point: Claude idle for 20
seconds with nothing waiting, the ledger's checkpoint written clean by this session in its last turn, no
answered card it is still acting on (a card answered in this conversation, or in the 30 minutes before
it began, and at most a day back, with no journal line naming it since), a handoff file for every live worker, a valid `standing.md`, no
restart request, and no other reset in the last 10 minutes. Then it resets when the context (read from the
session's transcript) is at `taskCap` at a task boundary, or at `passCap` at any clean point. When only the
checkpoint is missing it types one line into the tab (`[launcher] context ...`, at most once an hour).

The new session starts with the usual system prompt (so the current core text) and a start prompt with
`standing.md` inlined; it reads the ledger, the journal and the open cards as after a restart. The tab
prints `[Project Agent] Context reset (<N>k) ... Previous session: <id>`; `agent.json` keeps the last 20
session ids in `previousSessions`, so `/resume` still finds the old conversation. `session.log` gets a
`fresh from=... to=... reason=...` line and `costs/sessions.jsonl` a `reset` record (`pa-costs report`
counts them).

```sh
pa-context fresh                  # a fresh context at the next clean point (waits up to 2 h)
pa-context fresh --dry-run        # the context size now, and what a reset would meet
pa-context fresh --withdraw       # take a pending request back
pa-context followup               # the follow-up report since the mode was turned on (read-only)
```

`--on <machine>` runs `fresh` or `set` on the space's machine. With `--mode off` there are no resets and
no request is taken (`pa-restart --fresh` still gives a new conversation at once).

## Checks

`pa-core-check` fails if `runtime/core`, `runtime/tools` or the mod names a profile's tools;
`pa-core-check --repo <checkout>` also scans every file git tracks in the checkout, in every folder and at
the top level (untracked files are not scanned); `install.sh` runs it that way when it installs from a git checkout.
Each profile lists its own terms in `profile.json` (`"coreCheck": ["..."]`), so this repo holds no such list.
`herdr-app check mods/project-agent` loads the mod once.
`tests/run-all.sh` runs this repo's tests (a Python 3.7 parse check, the unit tests in
`tests/test_*.py`, a keeper harness, a panel render harness and a store harness under Node (the last two
simulate a slow or hung remote machine), and a `pa-session` check
against a private hc core); `--affected` runs only the
fast set. The parts run at the same time (each unit test module is its own part), and each part's whole
output is kept in a run folder that the last line names, after a summary of every part and failing test;
`PA_SERIAL=1` runs the parts one after another, each streamed as it runs. Every run that has parts to
run, full or `--affected`, first takes the same machine slot as `pa-full-suite` (at most `PA_SUITE_CAP`, default
1, at once per user), waiting its turn and saying for whom; its summary says how long it waited. It waits at most 840 s (`PA_SUITE_WAIT_LIMIT`), and stops waiting if its caller
is gone, so a run started with `nohup ... &` from a shell that then exits stops waiting: start it from a shell that
stays. If the step holding the slot for a run is killed (even with `kill -9`, which frees the slot), the run stops
its parts within a few seconds and says so, rather than going on beside the next run. Each part has a time limit, 3 times its median in the suite record or 900 s
(`PA_PART_LIMIT`), whichever is longer: a part past it is stopped and named HUNG, the other parts
finish, and the run exits 1. Every run keeps a progress file under `~/.config/herdr-pa/suite-runs`
(waiting for whom, or the parts done of the total, the parts running now and their last output).
One way to run the full suite, see it and wait for it: `pa-full-suite` (it names its output file in the
task's evidence folder first, and prints a heartbeat line every minute), `pa-full-suite --status
[--commit C]` (any run of this worktree, `run-all.sh` ones too) and `pa-full-suite --wait` (up to
540 s a call, `--timeout`; exit 75 while it still runs). `pa-full-suite --module test_x` runs one unit
test module (`tests/run-all.sh --module test_x`) with the same slot, limit and record. A few tests run
on their own (`python3 -m unittest tests.test_x.T.test_y`) take no slot.

Full suites on another machine: list hc machines (`hc machine ls`) in this Mac's
`~/.config/herdr-pa/config.json`, in order of preference, each with its own cap (a whole number 1..32, default 1):

```json
"suiteMachines": [{"machine": "box-1", "cap": 2}]
```

`pa-full-suite` then runs every part but the integration check on the first reachable machine with a free
slot (`tests/run-all.sh --except-integration`, in an hc terminal under `/tmp/pa-suite-<run>` with its own home
and temp folders), and the integration check on this Mac at the same time (`--only-integration`: three
integration parts at once, each with its own private hc core, `tests/pa_session_check.sh <scratch> --part 1|2|3`;
without `--part` it runs every step in one core). Only a
clean worktree whose full command is `sh tests/run-all.sh` goes, or a profile's own full command that the profile
declares runs it in a plain git repo (`"tests": {"full": "hooks/tests.sh full", "fullIsRunAll": {"command":
"hooks/tests.sh full", "unlessFound": ["<a file that marks a workspace>"]}}`): that counts while the worktree root
is its git top level with an executable `tests/run-all.sh` and no listed file is in it or a folder above it.
A profile whose full command needs more than the repository (a workspace around it) can name a step that sets it
up there: `"tests": {"full": "hooks/tests.sh full", "remoteFull": {"command": "hooks/tests.sh full", "marker":
"<a file above the worktree that marks the workspace>", "facts": "hooks/<facts script>", "step": "hooks/<step
script>"}}` (both scripts executable files in the profile's `hooks/`, at most 64 KB; a bad entry is named and
ignored). The facts script runs here first, as `<facts> <worktree root>` (30 s at most), and prints one JSON object:
`{"ok": true, "repoSubdir": "<where the clone goes>", "key": {"<name>": "<value>"}, "show": "<one line>"}` or
`{"ok": false, "reason": "..."}` (then the run is on this Mac, or exit 2 with `--on`). Only the bundle, the step
script and a `facts.json` (key and repoSubdir) are sent. There the step is run as `<run>/step <action> <run>`
with the run's own HOME and `PA_STEP_FACTS`, `PA_STEP_REAL_HOME` (the machine user's HOME) and `PA_STEP_RUN`:
`probe` prints `tool <name> <path or -> <version>` or `missing <name>` lines; `prepare` lays the clone out and
prints `cwd <folder in the run folder>` (once), and may print `keep <absolute folder>` as its first line (a folder
it keeps across runs, never removed by pa-full-suite), `kept created` or `kept reused`, and `home <command>` for
each command it runs with the real HOME; `run` runs the suite from that folder. Its exit is the run's (no part
runs on this Mac), and the record keeps the step's sha256, the facts key and the keep state.
Then: a `git bundle` of the pinned commit is sent,
and its commit and tree are checked there. If every machine is busy for `PA_SUITE_PREFER_WAIT` (300) s, or
none is reachable, or the setup there fails, the run is on this Mac and says why. A tree whose `tests/run-all.sh`
has no `--except-integration` (made before the remote mode) stays on this Mac with that reason (rebase onto main to
run it on a machine; exit 2 with `--on`), and nothing is sent. A machine needs python3 3.8 or later (the suite's
tests parse with `feature_version`); a machine name starts with a letter or digit. A run there that ended without an
exit code (killed) ends at once with 124, as a lost machine does; when the last copy of its output is still
incomplete after a second read, the record says `partial: true` and takes no parts from it (the exit stays the
run's own). A run folder there whose removal failed after a setup failure stays named as `leftover` in the run's
progress file, and the next run on that machine removes it. The record's parts are the summary's list after its
`=== parts` line. The output, `--status`,
`--wait`, `build.log` and the record name the place; a pass there counts for the tree. `pa-full-suite --local`
runs on this Mac, `--on <machine>` only there (exit 2 if it cannot), and `--places` shows each machine,
whether it is reachable, its cap and who holds its slots. After updating, run `pa-sync --on <machine>` before installing the mod, so remote launchers
get the new `pa-session` (see the install order above).

Any other test command goes the same way with `pa-run -- <command>` (for example `pa-run -- python3 -m
unittest tests.test_x`): the tree to run is HEAD plus every change in the worktree (what `git add -A` would stage),
sent as a bundle and a patch whose tree id is checked there; `pa-run --commit <base> --overlay <test file> --
<command>` runs an older commit with only the listed files from the worktree (a failing-first check). Nothing is
written in the repository's `.git`: no filter a repository configures runs, so a changed file whose clean filter
git would run (an LFS file, say) is not sent (`pa-run --local` runs it in the worktree); a changed secret file
(`.env`, keys, a profile's `secretPaths`) or a file under `.claude/` is never sent. A script or program path is
judged by where it really leads: one that leaves the tree, or reaches `tests/run-all.sh` (other than `--affected`,
`--except-integration`, `--module`) or `tests/pa_session_check.sh` through a symlink or hard link, is refused.
pa-run trusts the worktree's code as the suite does: `python3 -c`, `node -e`, and a wrapper or copy of run-all.sh in
the tree run as written. On a machine such a run has its own HOME, TMPDIR and XDG folders, the refusing hc shim
first on PATH and its run folder removed after; nothing stops a command that reads absolute paths of the
machine's account. It takes the same machine slots as `pa-full-suite`, streams the output back (a reader that
closes early, `| head -1`, does not end the run) and exits with the command's code (125: not run, with the reason;
124: no slot came free, the deadline `PA_SUITE_DEADLINE` before or during a run, the machine lost, the run there
ended without an exit code, the machine's `REMOTE_TIMEOUT`, or the run limit `PA_SUITE_RUN_LIMIT` after it took the slot). Each run is one line in
`~/.config/herdr-pa/test-runs.jsonl` (a run refused after its command was checked too). When no machine can take a run, it runs on this Mac unless config.json says

```json
"suiteFallback": "none"
```

Then `pa-run` ends with 125 and `pa-full-suite` behaves as `--on box-1` (the first machine); `--local` still runs on
this Mac.

`tests/run-all.sh --affected` and `--module test_x`, run by hand or by the affected-tests hook, go to the machine
the same way (their first line says `run-all.sh: on box-1 (...)`); a run under `pa-full-suite` or `pa-run --local`
stays where it was placed. The hook's limit is a whole slot wait (840 s) plus the run's own 900 s, so a run that
waited long for the slot still has its time: on this Mac the run is ended 870 s after it took the slot
(`PA_SUITE_RUN_LIMIT`, `run-all.sh: did not finish on this Mac`, read as a test that may hang), and the hook gives
it a deadline 30 s before its own limit, which ends a run on a machine or on this Mac too (after a fallback to this
Mac that spent time, say) (run `pa-hooks install` again in a worktree to get the longer hook
timeout). When the tests
could not run there (no slot came free in time, not reachable with `"suiteFallback": "none"`) it says so rather than
asking for a code fix. Every pa-run, run-all.sh and pa-full-suite run records its kind (affected, single, module,
failing-first, mutation, full), place, wall time, slot wait, the test's own time and the setup and transfer time
apart; `pa-run --report [--days N]` shows, per kind, the run counts and medians on this Mac and on each machine and
says which is faster (3 runs each needed).

The affected-tests hook runs nothing for a worker whose worktree is as it was when the worker started (a reviewer
or a verifier in a worktree the builder left dirty). `pa-hook session-start` records that state once per worker, in
the space's folder (`.hook-starts/`, readable by you only); a record that is missing, not yours, writable by others,
or a worktree too big to snapshot in 20 s means the tests run. A worktree whose hooks were installed before this
has no session-start hook: run `pa-hooks install` in it again to get it.

## Handoffs (`pa-handoff`)

The Project Agent writes the handoffs of checks, fixes and queue reviewers with `pa-handoff`, so their numbers
come from the space's state, not from an older handoff's text:

```sh
pa-handoff check t-12 --public --items "Judge D2."    # low tier: full check of the merge-base with main..HEAD
pa-handoff fix t-12 --items "M1 only"                 # the next round, from REVIEW.md's last Checked: and Verdict:
pa-handoff recheck t-12 --logic                       # any tier: the diff from the checked commit to HEAD
pa-handoff verify t-30 --job j2                       # normal or high tier (review is the same; --diff for a diff check)
pa-handoff verify t-30 --mutation "plan V4: drop the lock re-read"   # a mutation the plan names (up to 3)
pa-handoff queue t-12                                 # wraps `pa-queue brief` with the reviewer's lines
pa-handoff rules t-12 --role build                    # only the rules block below, printed; writes nothing
```

It reads the ledger task (title, tier, the job's worktree, its evidence folder, the round from its build workers),
git in that worktree (branch, HEAD, base, the failing-test commits), the active `r-test-runs`, the known flakes in
the space's `flakes.txt` (one per line, `#` for comments) and the address in `agent.json`. A check names no
mutations unless `--mutation` names one; an active `r-few-mutations` is not read (a note on stderr asks to retire
it). It writes `evidence/<task>/handoff-<kind>[-<job>][-r<round>].md`, prints its path, keeps an existing one
unless `--force`, and writes nothing else: no ledger change, no worker started. `--items` (or `--items-file`) adds
the judgement lines; `--public` adds the public-repository rule; `--mutation TEXT` (up to 3) names a mutation the
spec or plan asks for; `--no-mutations` asks for none. A round 1 check lists every finding (the fix that follows
fixes them all); a recheck, a `--diff` check or any check after round 1 lists only a Must fix.

**The space's rules in every handoff.** Each handoff ends, before its last line, with the rules for that job:
every active rule in `rules.json` whose `appliesTo` is all, one of the job role's names (a build job also takes
`plan` and `test`), the task's type or its tier, highest `order` first, as `- <id>: <title>`, with the full text
of the rules aimed at the role (at most 6,000 characters, then `- and N more in rules.json`), and the time of the
newest change. `pa-handoff rules <task> --role design|build|verifier|reviewer|check` prints that block alone, for
a handoff the Project Agent writes itself. The Project Agent gets every active rule: its start pack (after a
compaction or a fresh context) and its prompt after a restart carry one `Active rules (rules.json, highest order
first): <id>: <title>; …` line, and the start pack also carries the full text of rules created or approved in the
last 24 hours. `pa-doctor` lists the active rules, any duplicate id, and the rules changed since the ledger's
checkpoint.

## Licence

Apache License 2.0; see `LICENSE` and `NOTICE`.

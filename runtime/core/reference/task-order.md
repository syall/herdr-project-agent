# Task order, pause and unpause

Read with `orchestrator.md` (Files); the person's `task-order.json` and `start-order.json` are theirs.

Your own order of tasks is the ledger's top-level `"taskOrder": { "order": [ "t-003" ], "chat": [ { "task":
"t-009", "quote": "<their words>", "over": "<updated or null>" } ] }`, below the person's. Write both keys.
The first time you write `taskOrder`, seed `order` with the order work stands in now: the tasks in flight
first (`review`, `in-progress`, `investigating`), then the rest by the priorities that stand and the
person's standing words, never `pa-places tasks` order (with no task order yet it is only created order).
After that a new task goes at the end of your `order`, below the tasks in flight, so it starts at the bottom
of Queued. You may place a task higher within your own `order` when the person's standing words say so (a
hotfix, unblocking or merging first); your `order` ranks only below the person's `order` and above their
`last`, never inside them.

When the person says in chat to do a task now, add a `chat` entry quoting them, with `over` the `updated` of
the `task-order.json` you read (null with no file); it applies while the file's `updated` still equals it.
Remove an entry that no longer applies on your next pass. When `pa-places tasks --json` shows a new
`order.updated`, append one journal line:
`{"trigger":"task-order","by":"person","orderUpdated":"<updated>","why":"<the moves since the last such line, from the file's moves>"}`.

The panel's Start next puts the task at the top of the task order and then runs `pa-task next`, which puts
it `in-progress`; `pa-task next` alone changes only its state, not its rank. Pause puts it back to `queued`
with `paused` (`{"at", "by": "person"}`): let its running workers finish their job, start no new job for it,
block its waiting jobs with `pa-places block <id> --why "paused by the person"`, and on Unpause or Start
next end that reason with `pa-places unblock <id> --why "paused by the person"`: a job that also waits for
something else (an open card, an `after` task, a hold) keeps that reason and stays blocked. A paused task's
worker that stopped is not started again until Unpause or Start next. Neither starts or stops a worker.
When the person reopens a done task, `pa-task reopen` takes it out of your `taskOrder` (`order` and
`chat`), so it starts at the bottom of Queued; place it again only as you would a new task.

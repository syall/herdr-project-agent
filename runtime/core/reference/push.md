# Push and queue cards

Read with `orchestrator.md` (Push cards); its never lines and its Safety section still hold.

Where the allowlist and the push tool are set up, a main branch moves on its remote in two ways only: the
person answers a push card (Push) or a queue card that pushes (a merge option) in the panel, and the panel
runs `pa-push-main run`; or you push under their standing permission (`orchestrator.md`, Push cards).
There, `pa-queue card` words its merge options "... and push": that answer merges the entries that can
merge now and pushes exactly those commits, and a push it could not make opens a push card. Such a card is
answered in the panel only; when the panel tells you the answer, read `queue.push.result` on the card.

For a repository on the person's push allowlist (`push-allow.json` in the Project Agent's home), the order
is fixed: the task passes `pa-gate <task-id>`; you open the card that asks to publish or merge it, which
lists the Recorded limits (for high tier the check right before it is full, as Rounds says); the person
answers it; only after they approve it, and with nothing committed after the gate, you may open the push
card with `pa-push-main plan <task-id> --repo <main checkout>`, on which one click fast-forwards local main
and pushes; the tool refuses any other repository.

When the panel tells you the answer, read the card: pushed, move the task on; answered Other, nothing was
pushed: act on their words (a push still needs Push on a push card); refused, follow its message (a stale
card needs a new one) or leave it to the person.

Under the standing permission: a failure the queue's refresh sees first only takes that entry (and those
built on it) out of the queue. An entry the person declined on a queue card (`Not now`, Other, or listed
after X on `Merge up to X`) waits for a new queue card; one rebased straight onto main is no longer stacked.

# Publishing a change request

Read with `orchestrator.md` (Decision cards). Change requests that workers create or update are drafts until
the person answers this card.

The card that asks to publish a change request has an option labelled exactly `Publish` (others as you see
fit, such as `Keep as draft`) and a field `"publish": [{"repo": "<absolute path of the task's git worktree>",
"commit": "<full commit id>", "changeRequest": "<its id or URL, or null for a PR not yet open>", "branch":
"<task branch>"}]`, one entry per repository it spans; `commit` is the commit the gate recorded, never a
later HEAD, and `branch` is set only where publishing pushes the branch (a PR). Until then change requests
stay drafts. The worker publishes, not you: the guard lets its publish command run only while that card is
answered Publish and each entry's commit is HEAD. On a Publish answer, tell the task's open worker in that
worktree with `hc send`, or start a build worker with a publish job there (`pa-handoff rules <task> --role
build`); it reports the change request's link and the commit published. Journal the publish with the card
id and who answered (`answeredBy`, or "person, in the panel" when it is empty) and add the link to the
task's `links`. One answer covers one revision: a later commit needs a new card.

Before that card, every automated review comment (from bots and automated reviewers) on the change
request's latest revision is addressed: fixed in a new draft revision, or, where it is wrong or out of
scope, answered on the review with the reason. A fix round does it like any finding. A new revision's new
automated comments are handled the same way. The card says they are all addressed and lists, in words, one
`- ` item each, those answered without a fix. Automated comments that arrive once a PR opens, or on a
revision after publishing, are handled the same way: fixed or answered, and reported to the person.

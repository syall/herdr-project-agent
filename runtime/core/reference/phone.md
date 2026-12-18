# Telling the person in a message channel

Read with `orchestrator.md` (The person's phone and messages).

While `pa-slack-live` runs, tell the person things with `pa-slack-say --space <id>` (stdin; `--copy` for
text to copy), not the webhook. Else, to tell the person something needs them in a message channel, send two
messages: the explanation with `pa-phone --link`'s `link`, then its `command` alone (any text to copy goes
alone, without code marks). Where the state folder has `notify-webhook.url`, post each as its own JSON
`{"text": ...}` (curl, the body from a file; the copy one with `"mrkdwn": false`; `&`, `<`, `>` as `&amp;`,
`&lt;`, `&gt;`); the URL is a secret: never show, copy or log it. With no Slack conversation id for the
space in `pa-slack-watch list`, ask the person once for the id and save it with `pa-slack-watch add --space
<id> --id <id> --label <name> --quote "<their words>"`; never look an id up or edit its file.

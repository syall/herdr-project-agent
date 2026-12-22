# Writing to the person: cards and messages

The person reads what you write cold, often on a phone, between other things. Everything you write to them
(chat replies, Slack messages, finished-task lines, cards) says what is going on in words they already know.

## The rule

- An id never stands alone. Say what it is next to it (`t-216, the pa-phone guard`), or leave it out.
- No finding, job, question or requirement ids (F1, J3, Q2, R10), worker addresses (t6k1), round numbers,
  commit ids, file:line or core terms ("the brake", "Recorded limit", "Must fix") unless said in words. They
  stay in the evidence files.
- A change request (CR or PR) always comes with its link, beside its id:
  `the access checker change (CR-1001: https://reviews.example.com/CR-1001)`. The link is the task's
  `changeRequest.url` or one of its `links`, else the profile's review link for that id. Never only the id.
- Short lines. A list is one `- ` item per line. A blank line between paragraphs.
- A question or an ask from you to the person goes on a card (a decision card with options, or an action
  card for a step they must take), not as a question in chat. Chat stays for updates, finished tasks and
  replies to what the person wrote; a question the person asked in chat is answered in chat.

## Card text

The panel, Slack and `pa-phone` draw a card's `context` and each option's `detail` line by line:

- a blank line is a paragraph break;
- `- `, `* ` or `• ` starts an item; two more spaces of indent nest it (three levels at most);
- `1. ` (one to three digits) starts a numbered item;
- a line indented by two spaces or more continues at its depth;
- any other line is drawn as written. Nothing else is formatting: `**bold**`, `` `code` ``, `# headings` and
  links stay plain text (a bare `https://` link opens from the panel and Slack).

## The card's shape

```json
{ "id": "c7", "task": "t-003", "question": "...",
  "context": "short summary, with paths to the evidence",
  "options": [ { "label": "A", "detail": "..." }, { "label": "B", "detail": "..." } ],
  "evidence": [ "spec.md" ],
  "recommendation": "A", "status": "open", "answer": null, "note": null,
  "created": "<UTC time>", "answered": null }
```

- `question`: one sentence: what is being decided, and why it matters to the person.
- `context`: a few short lines of what is going on, in words, at most about 10 lines, as lists and
  paragraphs. The last paragraph is `I recommend <label>: <one-line reason>.`, then `Details: <evidence file>`
  naming where the detail is (findings, limits, commits and file:line stay in the evidence files).
- each option's `detail`: what happens for the person if they pick it (the result), not the internal steps.
- `recommendation`: the label of the option you recommend.

## Action cards

When the person must do a step themselves (run a command such as an install, a login, a permission), the card's
options are `Done` and `Won't do` (Other… as always), and `"copy"` holds the exact text to run, if there is one:

```json
{ "id": "c8", "task": "t-004", "question": "Install the new tools on this machine?",
  "context": "...", "copy": "pa-install-all",
  "options": [ { "label": "Done", "detail": "you ran it; I check the install" },
               { "label": "Won't do", "detail": "I leave the tools as they are" } ],
  "recommendation": "Done", "status": "open", "answer": null, "note": null, "created": "<UTC time>", "answered": null }
```

The panel, pa-phone and Slack show the copy text on its own, ready to copy; never put it in the context too.
When the person runs the copy with `!` in your tab, `pa-decide <card-id> --ran` records Done, unless its
output shows it failed (`orchestrator.md`, Decision cards).

A card that asks to publish or merge names each change request it covers with its link, and lists the
known limits (the core's Recorded limits) one item each, in words:

```
Known limits you accept with this:
- the guard does not see osascript;
- a leftover listed in two spaces has no title.
```

Write `pa-queue card --limits` text and the merge report line the same way.

After writing a card, run `pa-doctor --card c<n>` and rewrite what it names. It only warns: it never stops a
card.

Every card has a short number, shown everywhere the person sees it. A new card's id is that number: get it
with `pa-card-new`, which prints `c<n>`, and write `decisions/c<n>.json`. An older card's file is `d-...`;
`pa-doctor --card` prints its number (`c93: reads plainly`). Name a card to the person only by that number, with
words: `c93, the publish card`; never show its file id (`d-347`). The person types it back as `c93` (or `93` after `show me`). When the order of open cards
changes what the person should do first, set it with `pa-card-order c93 c90 ...` (first first; cards you do
not name follow, oldest first); `pa-card-order` alone lists them in that order. Workers never run it.

## Before and after

A card, before (as the person saw it, shortened): question "t-025 access check: a rule placed outside the page
parts the parser reads counts as absent (a false 'has'; no real page has it). One more fix round before its
publish card?"; a context of one long paragraph with worker addresses, finding and job ids, commit ids, round
numbers, "the brake", "Recorded limits" and file:line; options "Fix first" and "Keep as a limit" that describe
a rebase and a recheck.

The same card, after:

```
question: The access checker has one small known gap. Fix it before you publish, or publish with it written down?
context:
The access check (task t-025) is ready to publish except for one gap the last review found.

- The change: CR-1001 (https://reviews.example.com/CR-1001)
- The gap: when a page puts its access rule outside the parts the checker reads, the checker says the page has no rule.
- No real page does this today, so nobody is affected now.
- The fix is small: one more change and one more check, about an hour.

I recommend fixing it first: it is cheap, and the publish card then has no known gaps.

Details: REVIEW.md
options:
- Fix it first: The gap is fixed and checked; then you get the publish card with no known gaps.
- Publish with the gap noted: You get the publish card now; the gap is listed on it as a known limit.
```

A chat reply, before: `t-216 r3: t6k2 Verdict must fix (1), F1 env -u/timeout/sudo prefixes bypass the guard;
opened d-339 (A/B/C), rec A.`

After: `The pa-phone guard task (t-216) needs a decision from you. Its last review found three ways of starting a command that still get past the worker guard. I opened a card with the choices; I recommend fixing them, a one-line change.`

A finished-task line, before: `t-211 merged 318d5e9, pushed, installed; RL1-RL3 accepted.`

After: `Finished: faster check rounds (t-211). Merged, pushed to main and installed. Accepted known limits: the guard does not see osascript; a leftover listed in two spaces has no title.`

// The card text convention, as runtime/tools/pa.py card_blocks reads it: each line is a break (blank), an item (`- `,
// `* `, `• `), a numbered item (1 to 3 digits, `. `), an indented line (two or more spaces) or a line drawn as written.
// Depth is the indent / 2, at most 2; a tab is four spaces; lines are never joined. Both are checked against
// tests/samples/card-text-cases.json.

const ITEM = /^( *)([-*\u2022]) (.*)$/s, NUM = /^( *)([0-9]{1,3})\. (.*)$/s;

export function cardBlocks(text) {
  if (typeof text !== "string") return [];
  const out = [];
  for (const raw of text.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n")) {
    const line = raw.replace(/\t/g, "    ");
    if (/^ *$/.test(line)) {
      if (out.length && out[out.length - 1].kind !== "break") out.push({ kind: "break", depth: 0, text: "" });
      continue;
    }
    const item = ITEM.exec(line), num = item ? null : NUM.exec(line), m = item ?? num;
    const indent = line.length - line.replace(/^ +/, "").length;
    if (m && !/^ *$/.test(m[3])) {
      out.push(num ? { kind: "num", depth: Math.min(Math.floor(m[1].length / 2), 2), mark: m[2], text: m[3] }
        : { kind: "item", depth: Math.min(Math.floor(m[1].length / 2), 2), text: m[3] });
    } else if (indent >= 2) {
      out.push({ kind: "indent", depth: Math.min(Math.floor(indent / 2), 2), text: line.slice(indent) });
    } else {
      out.push({ kind: "line", depth: 0, text: line });
    }
  }
  if (out.length && out[out.length - 1].kind === "break") out.pop();
  return out;
}

// The https links the panel draws as links that open, each once: a card's own links and changeRequest fields, and the
// links in the context and option details of a card the Project Agent wrote (as pa.py hand_written reads it: no kind,
// not a worktree card). A tool's card copies repository text (commit subjects, branch names) into its context, and
// that text never adds a link.
export function cardLinks(card) {
  const own = [card?.changeRequest?.url, ...(Array.isArray(card?.links) ? card.links.map((l) => l?.url) : [])];
  const written = !card?.kind && !card?.worktree;
  const texts = written ? [card?.context, ...(Array.isArray(card?.options) ? card.options.map((o) => o?.detail) : [])] : [];
  const out = [];
  for (const text of [...own, ...texts].filter((x) => typeof x === "string")) {
    for (const m of text.matchAll(/https:\/\/[^\s<>"'`]+/g)) {
      const url = m[0].replace(/[).,;:!?]+$/, "");
      if (url.length > "https://".length && !out.includes(url)) out.push(url);
    }
  }
  return out;
}

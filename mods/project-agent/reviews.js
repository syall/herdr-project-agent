// The Reviews section: the change requests and pull requests the space's tasks name, as `pa-reviews refresh`
// last wrote them to the state folder's reviews.json (pa-reviews is its only writer; the panel only reads it and starts
// the tool). Drawn first in the Queue view (queue.js renderQueue's o.top) and, per task, as one line on the task card.
// Pull requests are github.com links; change requests are recognised only by the profile's "reviewLinks"
// ({ "id": "<regex>", "url": "<regex whose group 1 is the id>" }, the url one starting with a literal ^https://<host>/);
// without it there are none. Every link drawn is a url that parses again to its row's key, so a hand-edited reviews.json
// cannot plant another link. The panel starts pa-reviews only on the Refresh button (the person: manual only).

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { read, run } from "./host.js";
import { capped, gaveUp, TIMED_OUT, GRACE, stateDir, paHome, localId, missingTool, firstLine as lineOf, unformat, cardLabel } from "./store.js";
import { at, slotBox, taskLink } from "./queue.js";
import { stateChip } from "./tasks.js";

export const REVIEWS_LIMIT = 200000; // ms: one pa-reviews run
export const ROWS_MAX = 50, CLOSED_SHOWN = 5, TITLE_MAX = 120, ERROR_MAX = 160;
export const RUN_SCRIPT = 'exec pa-reviews refresh "$HOME/$1"';
export const RUN_KEY_SCRIPT = 'exec pa-reviews refresh "$HOME/$1" --key "$2"';
// Said under the header when a Refresh is clicked while a run goes (one pa-reviews at a time per space).
export const REVIEWS_BUSY = "A refresh is running; nothing else starts until it ends.";

const obj = (x) => Boolean(x) && typeof x === "object" && !Array.isArray(x);
const list = (x) => (Array.isArray(x) ? x : []);
// The first n code units, less a high surrogate left at the end, so no character is cut in half.
const cut = (s, n) => s.slice(0, n).replace(/[\ud800-\udbff]$/, "");
// Shown text: store.js unformat, cut to n.
const clean = (s, n) => cut(unformat(s), n);
const count = (x) => (Number.isInteger(x) && x >= 0 ? x : null);
const when = (s) => (typeof s === "string" && Number.isFinite(Date.parse(s)) ? s : null);

const PR = /^https:\/\/github\.com\/([A-Za-z0-9][A-Za-z0-9-]{0,38})\/([A-Za-z0-9._-]{1,100})\/pull\/([1-9][0-9]{0,8})\/?$/;
// Every link: https, a plain host (no user, no port), a path of printable ASCII without ? # % @ \ and no . or .. segment.
const SAFE_URL = /^https:\/\/[A-Za-z0-9.-]+(\/[\x21-\x7e]*)?$/;
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const safeUrl = (u) => SAFE_URL.test(u) && !/[?#%@\\]/.test(u) && !u.slice(8).split("/").some((p) => p === "." || p === "..");

// The url pattern's host: it must start with ^https://<host>/ (letters, digits, - and \. only), so a loose or
// alternated pattern cannot accept another host; a link is a change request only on that host. The host is
// dot-separated labels that start and end with a letter or digit (HOST), as pa-reviews' HOST_ANCHOR and HOST.
const HOST_ANCHOR = /^\^https:\/\/((?:[A-Za-z0-9-]|\\\.)+)(?:\/|\\\/)/;
const HOST = /^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*$/;

// The profile's change-request matcher { id, url (RegExps), host, link }, or null: none recognised. link (optional,
// pa-reviews' contract): an https url template with {0} for the key, the url of a CR named only by id.
export function reviewMatcher(profile) {
  const l = obj(profile) && obj(profile.reviewLinks) ? profile.reviewLinks : null;
  if (!l || typeof l.id !== "string" || typeof l.url !== "string") return null;
  const h = HOST_ANCHOR.exec(l.url), host = h ? h[1].replace(/\\\./g, ".") : null;
  if (!host || !HOST.test(host)) return null;
  try { return { id: new RegExp(l.id), url: new RegExp(l.url), host,
    link: typeof l.link === "string" && l.link.startsWith("https://") && l.link.includes("{0}") ? l.link : null }; } catch { return null; }
}

// One link or id -> { key, kind: "pr" | "cr", url (null for a bare id) }, or null. PR keys are lower case.
export function parseReview(value, cr = null) {
  if (typeof value !== "string" || !value) return null;
  const p = PR.exec(value);
  if (p) return p[2] === "." || p[2] === ".." ? null : { key: `${p[1].toLowerCase()}/${p[2].toLowerCase()}#${p[3]}`, kind: "pr", url: value };
  if (!cr) return null;
  const isId = (k) => typeof k === "string" && SAFE_ID.test(k) && cr.id.test(k);
  const crUrl = (u) => { const m = safeUrl(u) && u.startsWith(`https://${cr.host}/`) ? cr.url.exec(u) : null; return m && isId(m[1]) ? m[1] : null; };
  if (safeUrl(value)) { const key = crUrl(value); return key ? { key, kind: "cr", url: value } : null; }
  if (!isId(value)) return null;
  const url = cr.link ? cr.link.split("{0}").join(value) : null; // a bare id: the profile's link, when it parses back to the id
  return { key: value, kind: "cr", url: url && crUrl(url) === value ? url : null };
}

// A task's review keys, each once: changeRequest.url, changeRequest.id, each links[].url; wrong types read as none.
export function taskReviewKeys(task, cr = null) {
  if (!obj(task)) return [];
  const c = obj(task.changeRequest) ? task.changeRequest : {};
  const keys = [c.url, c.id, ...list(task.links).map((l) => (obj(l) ? l.url : null))].map((v) => parseReview(v, cr)?.key).filter(Boolean);
  return [...new Set(keys)];
}

// reviews.json on the space's machine: one keyed, capped read. TIMED_OUT on a give-up; { missing }, { error } or { doc }.
export async function loadReviews(space, cx) {
  const on = space.machine ?? null, path = `${stateDir(space)}/reviews.json`;
  const text = await capped(cx, () => read(path, { on }), { key: `read:${on ?? ""}:${path}`, what: "the reviews.json read" });
  if (gaveUp(text)) return TIMED_OUT;
  if (text === null) return { missing: true };
  let v;
  try { v = JSON.parse(text); } catch { return { error: "reviews.json is not valid JSON" }; }
  if (!obj(v)) return { error: "reviews.json is not a JSON object" };
  if (v.version !== 1) return { error: `reviews.json is version ${clean(JSON.stringify(v.version ?? null), 20)}; this panel reads version 1` };
  if (!Array.isArray(v.items)) return { error: 'reviews.json needs an "items" list' };
  return { doc: v };
}

const DECISION = { APPROVED: "approved", CHANGES_REQUESTED: "changes requested", REVIEW_REQUIRED: "review required" };
const STATES = ["draft", "open", "merged", "closed", "unknown"];
const final = (s) => s === "merged" || s === "closed";

// A row's facts line: approvals (cr) or approved + decision (pr), unresolved, checks, updated; null when none.
function facts(it, kind) {
  const out = [], a = obj(it.approvals) ? it.approvals : null, given = count(a?.given), needed = count(a?.needed);
  if (given !== null) out.push(kind === "cr" ? `approvals ${given}${needed !== null ? `/${needed}` : ""}` : `approved ${given}`);
  if (kind === "pr" && DECISION[it.decision]) out.push(DECISION[it.decision]);
  const u = count(it.unresolved);
  if (u) out.push(`unresolved ${u}`);
  const c = obj(it.checks) ? it.checks : null;
  if (c?.state === "passing" || c?.state === "pending") out.push(`checks ${c.state}`);
  if (c?.state === "failing") {
    const names = list(c.failed).filter((x) => typeof x === "string" && x).map((x) => clean(x, 80));
    out.push(names.length ? `checks failing: ${names.slice(0, 3).join(", ")}${names.length > 3 ? ` +${names.length - 3}` : ""}` : "checks failing");
  }
  if (when(it.updated)) out.push(`updated ${at(it.updated)}`);
  return out.length ? out.join(" · ") : null;
}

// What the section and the task cards draw, from loadReviews' result (null or a give-up: loading), every task of the
// ledger and the archive and the profile's matcher. Pure.
// { state: loading | missing | error | ok, error, open, closed, closedMore, count, more, readLine, fileError,
//   warning, all (key -> row), byTask (task id -> keys) }
export function reviewRows(r, tasks, cr = null) {
  const byTask = new Map(), named = new Map(), known = new Set();
  for (const t of list(tasks)) {
    if (!obj(t) || typeof t.id !== "string" || !t.id) continue;
    known.add(t.id);
    const keys = taskReviewKeys(t, cr);
    if (keys.length && !byTask.has(t.id)) byTask.set(t.id, keys);
    for (const k of keys) { const ids = named.get(k) ?? []; if (!ids.includes(t.id)) ids.push(t.id); named.set(k, ids); }
  }
  const base = { error: null, open: [], closed: [], closedMore: 0, count: null, more: 0, readLine: null, fileError: null, warning: null, all: new Map(), byTask };
  if (!r || gaveUp(r)) return { ...base, state: "loading" };
  if (r.missing) return { ...base, state: "missing" };
  if (r.error || !obj(r.doc)) return { ...base, state: "error", error: clean(r.error ?? "reviews.json is not readable", 200) };
  const doc = r.doc, written = when(doc.written) ? Date.parse(doc.written) : null;
  const machine = typeof doc.machine === "string" && doc.machine ? clean(doc.machine, 80) : null;
  const all = new Map();
  for (const it of list(doc.items)) {
    if (all.size >= ROWS_MAX) break;
    const p = obj(it) && typeof it.url === "string" ? parseReview(it.url, cr) : null;
    if (!p || !p.url || p.key !== it.key || all.has(p.key)) continue;
    const linked = named.get(p.key) ?? [];
    if (!linked.length) continue; // no task of today names it
    const plain = [...new Set(list(it.tasks).filter((x) => typeof x === "string" && x && !known.has(x)).map((x) => clean(x, 40)))].slice(0, 10);
    const fetched = when(it.fetched);
    all.set(p.key, { key: p.key, kind: p.kind, url: p.url, title: typeof it.title === "string" ? clean(it.title, TITLE_MAX) : null,
      state: STATES.includes(it.state) ? it.state : "unknown", facts: facts(it, p.kind),
      error: typeof it.error === "string" && it.error ? clean(it.error, ERROR_MAX) : null, asOf: fetched ? `as of ${at(fetched)}` : "never read",
      tasks: [...linked.map((id) => ({ id, linked: true })), ...plain.map((id) => ({ id, linked: false }))],
      updatedMs: when(it.updated) ? Date.parse(it.updated) : null });
  }
  const newest = (a, b) => (b.updatedMs ?? -Infinity) - (a.updatedMs ?? -Infinity);
  const rows = [...all.values()], open = rows.filter((x) => !final(x.state)).sort(newest), closedAll = rows.filter((x) => final(x.state)).sort(newest);
  return { ...base, state: "ok", open, closed: closedAll.slice(0, CLOSED_SHOWN), closedMore: Math.max(0, closedAll.length - CLOSED_SHOWN), count: open.length,
    more: count(doc.more) ?? 0, readLine: `Read by pa-reviews at ${written === null ? "an unknown time" : at(doc.written)}${machine ? ` on ${machine}` : ""}`,
    fileError: typeof doc.error === "string" && doc.error ? clean(doc.error, ERROR_MAX) : null,
    warning: typeof doc.warning === "string" && doc.warning ? clean(doc.warning, ERROR_MAX) : null, all };
}

// The reviews of one task, for its card: [{ key, row }] (row null: not read yet). Pure.
export const reviewsOf = (rows, taskId) => (rows?.byTask?.get(taskId) ?? []).map((key) => ({ key, row: rows.all.get(key) ?? null }));

export const CARDS_SHOWN = 5;
// The open decision cards of a row's linked tasks (reviews.json-only task ids bring none), from the panel's open,
// unanswered card entries [{ id, card }]: { items: [{ id, text }] (at most CARDS_SHOWN, in input order), more }. Pure.
export function cardsOfRow(row, cards, index = null) {
  const ids = new Set(list(row?.tasks).filter((x) => x?.linked).map((x) => x.id));
  const named = (c) => [c.task, ...list(c.tasks), ...(c.kind === "queue" && obj(c.queue) ? list(c.queue.entries).map((x) => (obj(x) ? x.task : null)) : [])]
    .some((x) => typeof x === "string" && ids.has(x));
  const hits = list(cards).filter((e) => obj(e?.card) && e.card.status === "open" && named(e.card));
  // NEL and U+001C-U+001F part lines or fields (as store.js firstLine) but are not \s; collapsing again after unformat
  // keeps one space where a dropped character sat between two.
  const words = (q) => unformat(q.replace(/[\s\u0085\x1c-\x1f]+/g, " ")).replace(/\s+/g, " ").trim();
  const text = (e) => {
    const q = typeof e.card.question === "string" ? cut(words(e.card.question), TITLE_MAX).trimEnd() : "";
    return `Needs your decision: ${q || `a card with no question (${clean(cardLabel(e, index), 64)})`} →`;
  };
  return { items: hits.slice(0, CARDS_SHOWN).map((e) => ({ id: e.id, text: text(e) })), more: Math.max(0, hits.length - CARDS_SHOWN) };
}

export const reviewsNotInstalled = (machine) => (machine ? `pa-reviews is not installed on ${machine}; run pa-sync --on ${machine}.` : "pa-reviews is not installed here; run ./install.sh.");
// The first line that is not blank once cleaned, trimmed and cut to ERROR_MAX (store.js firstLine splits and cleans the lines).
export const firstLine = (s) => cut(lineOf(s), ERROR_MAX).trimEnd();

// `pa-reviews refresh <state folder>` (with a row's key: `--key <key>`, only that row) on the space's machine (the
// folder given relative to that machine's home), capped with key reviews:<machine>:<space>. { ok } | { error, missing }:
// every give-up says so.
export async function runReviews(space, cx, key = null) {
  const on = space.machine ?? null, rel = `${paHome("home")}/spaces/${localId(space.id)}`; // paHome of a machine: relative to its home
  const argv = key === null ? ["-c", RUN_SCRIPT, "sh", rel] : ["-c", RUN_KEY_SCRIPT, "sh", rel, key];
  let r;
  try {
    r = await capped(cx, () => run("sh", argv, { on, timeout: REVIEWS_LIMIT - GRACE }), { key: `reviews:${on ?? ""}:${localId(space.id)}`, limit: REVIEWS_LIMIT, what: "pa-reviews refresh" });
  } catch (e) {
    const why = String(e?.message ?? e);
    return missingTool(why, "pa-reviews") ? { error: reviewsNotInstalled(on), missing: true } : { error: `refresh failed: ${firstLine(why) || "no message"}` };
  }
  if (r === TIMED_OUT) return { error: `refresh failed: no answer in ${REVIEWS_LIMIT / 1000} s` };
  if (gaveUp(r)) return { error: r.busy ? "refresh failed: a run started earlier is still going; Refresh again later" : "refresh failed: not started (the panel is at its limit); Refresh again" };
  if (r.code === 127 || /pa-reviews: (command )?not found/.test(String(r.stderr ?? ""))) return { error: reviewsNotInstalled(on), missing: true };
  if (r.code !== 0) return { error: `refresh failed: ${firstLine(r.stderr) || firstLine(r.stdout) || `exit ${r.code}`}` };
  return { ok: true };
}

const TONE = { open: "working", draft: "dim", merged: "done", closed: "dim", unknown: "muted" };
// The word drawn for a state; closed is a review cancelled or closed unmerged.
const LABEL = { closed: "cancelled" };
const chip = (t, state) => stateChip(t, LABEL[state] ?? state, t[TONE[state]] ?? t.muted);

// One review's line on a task card: key, state chip, facts (or "not read yet"); its error below.
export function reviewLine(t, id, key, row) {
  return v_flex().id(id).flex_none().gap(1)
    .child(h_flex().gap(6).items_center()
      .child(div().flex_none().text_size(11.5).font_semibold().text_color(t.foreground).child(key))
      .when(Boolean(row), (b) => b.child(chip(t, row?.state ?? "unknown")))
      .child(div().flex_1().min_w(0).text_size(11.5).text_color(t.muted).child(row ? row.facts ?? "" : "not read yet")))
    .when(Boolean(row?.error), (b) => b.child(div().text_size(11).text_color(t.blocked).child(`${row?.error ?? ""} (${row?.asOf ?? ""})`)));
}

// Draws the section. o: { run: { busy, key, error, note } (this space's last pa-reviews run; key: the row it reads,
// null: all), onRefresh(cx, key), onOpen(url, cx), onTask(task, cx), platform, cards (cardsOfRow's input; null: not
// read yet, no card drawn), onCard(id, cx) }. A row not yet final has its own Refresh. While a run goes every Refresh
// reads busy, dimmed; a click on one still reaches onRefresh, which says why nothing starts. A click opens a link, a
// task, a card, or starts a run; nothing else.
export function renderReviews(t, rows, o = {}) {
  const line = (text, color) => div().text_size(11.5).text_color(color ?? t.muted).child(text);
  const button = (id, label, fn, dim = false) => div().id(id).flex_none().px(8).h(22).flex().items_center().rounded(6).border(1).border_color(t.border)
    .text_size(11.5).text_color(dim ? t.dim : t.foreground).cursor_pointer().when(!dim, (b) => b.hover((s) => s.bg(t.hover))).on_click((_e, cx) => { cx?.stop_propagation?.(); fn(cx); }).child(label);
  const running = Boolean(o.run?.busy), all = running && (o.run?.key ?? null) === null;
  const rowLabel = (key) => !running ? "Refresh" : all || o.run?.key === key ? "Reading…" : "Busy…";
  const box = v_flex().id("pa-reviews").flex_none().p(10).gap(4).rounded(7).border(1).border_color(t.border).bg(t.surface)
    .child(h_flex().gap(8).items_center()
      .child(div().flex_1().min_w(0).text_size(12.5).font_semibold().child(rows.state === "ok" ? `Reviews · ${rows.count}` : "Reviews"))
      .child(button("reviews-refresh", all ? "Refreshing…" : running ? "Busy…" : "Refresh", (cx) => o.onRefresh?.(cx), running)));
  if (rows.state === "loading") box.child(line("Loading reviews…", t.dim));
  if (rows.state === "missing") box.child(line("Not read yet.", t.dim));
  if (rows.state === "error") box.child(line(rows.error, t.blocked));
  if (rows.state === "ok") {
    box.child(line(rows.readLine, t.dim));
    if (rows.fileError) box.child(line(rows.fileError, t.blocked));
    if (rows.warning) box.child(line(rows.warning));
  }
  if (o.run?.error) box.child(line(o.run.error, t.blocked));
  if (o.run?.note) box.child(line(o.run.note, t.dim));
  if (rows.state !== "ok") return box;
  if (!rows.open.length && !rows.closed.length) return box.child(line("No CRs or PRs recorded on this space's tasks.", t.dim));
  const row = (r) => slotBox(t, `reviews-row-${r.key}`)
    .child(h_flex().gap(8).items_center()
      .child(div().flex_none().text_size(12).font_semibold().child(r.key))
      .child(div().flex_1().min_w(0).truncate().text_size(12).text_color(t.foreground).child(r.title ?? ""))
      .child(chip(t, r.state))
      .when(!final(r.state), (b) => b.child(button(`reviews-refresh-${r.key}`, rowLabel(r.key), (cx) => o.onRefresh?.(cx, r.key), running)))
      .when(o.platform !== "windows", (b) => b.child(button(`reviews-open-${r.key}`, "Open ↗", (cx) => o.onOpen?.(r.url, cx)))))
    .child(h_flex().gap(6).flex_wrap().items_center().children(r.tasks.map((x, k) => taskLink(t, { id: `reviews-task-${r.key}-${k}`, task: x.id, linked: x.linked, onTask: o.onTask }))))
    .when(Boolean(r.facts), (b) => b.child(line(r.facts ?? "")))
    .when(Boolean(r.error), (b) => b.child(line(r.error ?? "", t.blocked)).child(line(r.asOf, t.dim)))
    .when(Array.isArray(o.cards), (b) => { const c = cardsOfRow(r, o.cards, o.cardIndex); return b
      .children(c.items.map((x, k) => div().id(`reviews-card-${r.key}-${k}`).min_w(0).truncate().text_size(11.5).text_color(t.foreground).cursor_pointer()
        .px(8).py(2).rounded(6).border(1).border_color(t.blocked).hover((s) => s.bg(t.hover)).on_click((_e, cx) => { cx?.stop_propagation?.(); o.onCard?.(x.id, cx); }).child(x.text)))
      .when(c.more > 0, (e) => e.child(line(`and ${c.more} more open decisions`, t.dim))); });
  return box.children(rows.open.map(row)).children(rows.closed.map(row))
    .when(rows.closedMore > 0, (b) => b.child(line(`and ${rows.closedMore} earlier`, t.dim)))
    .when(rows.more > 0, (b) => b.child(line(`and ${rows.more} more not read`, t.dim)));
}

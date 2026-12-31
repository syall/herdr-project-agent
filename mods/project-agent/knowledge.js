// The Knowledge view. With no search shown: this space's questions as cards, newest asked first, from
// `pa-know recent --json` run on the space's machine, each with the person's Delete, Update, Re-check and Follow up. A search:
// one over every space's questions and answers, answered cards, tasks and evidence files, on this Mac and on every
// connected machine: `pa-know search --json --machines -- <words>` run here, one at a time.
// The only write is the person's Delete (`pa-know delete`); Update, Re-check and Follow up are notices to the Project Agent,
// which records the answer itself. Times are shown in this panel's zone, with the date.

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, Textarea } from "gpui-base";
import { run } from "./host.js";
import { zone } from "./zone.js";
import { taskLinks, localId, ownWords, quoteWords } from "./store.js";
import { arm, armHolds, fieldState } from "./rules.js";
import { Copier, sel } from "./copy.js";

export const SEARCH_TIMEOUT = 60000;
export const RECENT_TIMEOUT = 30000, RECENT_FRESH = 60000, RECENT_STEP = 10, RECENT_MAX = 200;
export const ANSWER_SHOWN = 300, PREVIEW_LINES = 6, UPDATE_MAX = 2000;
export const ASK_GROW = [2, 10]; // an Update or Follow up box: rows while empty, rows before it scrolls
export const NO_QUESTIONS = "No questions recorded yet. Ask the Project Agent; each question and its answer is kept here.";
const GROUPS = [["questions", "Questions"], ["cards", "Cards"], ["tasks", "Tasks"], ["files", "Evidence files"]];
const QID = /^q-[1-9][0-9]{0,6}$/;

// The command's words for what was typed (split on white space), or null when nothing was typed.
export function searchArgs(text) {
  const words = String(text ?? "").split(/\s+/).filter(Boolean);
  return words.length ? ["search", "--json", "--machines", "--", ...words] : null;
}

export const recentArgs = (space, n) => ["recent", "--json", "--space", localId(space.id), "--days", "3650", "--limit", String(n)];

// A stored UTC time as this panel's local date and time (YYYY-MM-DD HH:MM).
export function localTime(iso) {
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "?";
  const d = new Date(ms + zone.offsetAt(ms) * 60000).toISOString();
  return `${d.slice(0, 10)} ${d.slice(11, 16)}`;
}

// The search's answer when it is one ({ groups, machines }), else null.
export function parseResult(stdout) {
  let doc;
  try { doc = JSON.parse(String(stdout ?? "")); } catch { return null; }
  if (!doc || typeof doc !== "object" || !doc.groups || typeof doc.groups !== "object") return null;
  if (!GROUPS.every(([k]) => Array.isArray(doc.groups[k]?.hits))) return null;
  return { groups: doc.groups, machines: Array.isArray(doc.machines) ? doc.machines : [], spaces: Array.isArray(doc.spaces) ? doc.spaces : [] };
}

// recent --json's answer ({ questions, total }) when it is one, else null. An entry that is not an object is kept as
// an empty one, so it is drawn with `?` rather than dropped.
export function parseRecent(stdout) {
  let doc;
  try { doc = JSON.parse(String(stdout ?? "")); } catch { return null; }
  if (!doc || typeof doc !== "object" || !Array.isArray(doc.questions)) return null;
  const questions = doc.questions.map((q) => (q && typeof q === "object" && !Array.isArray(q) ? q : {}));
  return { questions, total: Number.isInteger(doc.total) && doc.total >= questions.length ? doc.total : questions.length };
}

// The person's words for an update or a question (ownWords: their lines kept), never cut: { words } or { error }
// (nothing is sent).
export function updateWords(value, empty = "Type what you know first; nothing was sent.") {
  const words = ownWords(value);
  if (!words) return { error: empty };
  const n = Array.from(words).length;
  if (n > UPDATE_MAX) return { error: `Your words are ${n} characters, over ${UPDATE_MAX.toLocaleString("en-US")}; shorten them. Nothing was sent.` };
  return { words };
}

// A collapsed answer: its first ANSWER_SHOWN characters, and of those its first PREVIEW_LINES lines of text; the
// whole answer when that is all of it. Line breaks and blank lines as cardtext.js cardBlocks reads them.
export function preview(answer) {
  const cut = Array.from(answer).slice(0, ANSWER_SHOWN).join("");
  let lines = 0, end = cut.length;
  for (const m of cut.matchAll(/[^\r\n]*(?:\r\n|\r|\n|$)/g)) {
    if (/[^ \t\r\n]/.test(m[0]) && ++lines > PREVIEW_LINES) { end = m.index; break; }
    if (!m[0]) break;
  }
  const shown = cut.slice(0, end);
  return shown === answer ? answer : `${shown.replace(/\s+$/, "")}…`;
}

export const deleteNotice = (q) => `question ${q} deleted by the person`;
export const updateNotice = (q, words) => `question ${q}: the person updates its answer, in their own words: ${quoteWords(words)}`;
export const recheckNotice = (q) => `question ${q}: the person asks to re-check it`;
export const followNotice = (q, words) => `question ${q}: the person asks a follow-up, in their own words: ${quoteWords(words)}`;
export const deleteText = (q) => `Delete ${q}? Its question and every version of its answer leave the Knowledge page, search and the Project Agent's memory of it. A copy stays in this space's trash until the trash is emptied (pa-task purge). Evidence files from an investigation stay.`;

const text = (v) => (typeof v === "string" ? v : "");
const list = (v) => (Array.isArray(v) ? v : []);
const qkey = (h) => `${text(h.space?.id)}@${h.machine ?? ""}/${text(h.id)}`;

// The card's line for the question a hit follows (pa-know's follows: { id, title }), or null for any other value.
export function followLine(f) {
  if (!f || typeof f !== "object" || !QID.test(text(f.id))) return null;
  const title = text(f.title).split(/\r\n|\r|\n/).map((l) => l.trim()).find(Boolean);
  if (!title) return `Follow-up to ${f.id} (no longer recorded)`;
  const chars = Array.from(title);
  return `Follow-up to ${f.id}: “${chars.length > 160 ? `${chars.slice(0, 160).join("")}…` : title}”`;
}

export class KnowledgePane {
  // field(options, grow): the panel's text fields (main.js: focus in one drops an armed Delete)
  constructor(field = (options, grow) => fieldState(options, () => {}, grow)) {
    this.field = field;
    this.input = field({ placeholder: "Search questions, answers, cards, tasks and evidence", value: "" });
    this.input.on?.("submit", (_e, cx) => this.search(cx)); // an older Herdr field has no events: the Search button still works
    this.busy = false;
    this.result = null; // parseResult of the last search; null: the cards are shown
    this.error = null;
    this.asked = null; // the words of the last search
    this.recent = {}; // space id -> { at, n, doc, error, busy, again }: its last recent load (at: Date.now() when it ended)
    this.open = new Set(); // qkey: answers shown whole
    this.editing = {}; // qkey -> { input, error }: an open Update field
    this.following = {}; // qkey -> { input, error }: an open Follow up field
    this.sent = {}; // qkey -> the line shown after a notice was queued
    this.failed = {}; // qkey -> why its Delete failed
    this.armed = null; // the armed Delete: arm(qkey, space id)
    this.copier = new Copier(); // each card's Copy: its head line and its whole answer
  }

  search(cx) {
    if (this.busy) return;
    const args = searchArgs(this.input.value());
    if (!args) { this.result = null; this.error = null; cx.notify(); return; } // an empty Search: back to the cards
    this.busy = true; this.error = null; this.asked = args.slice(4).join(" ");
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const r = await run("pa-know", args, { timeout: SEARCH_TIMEOUT });
        const doc = r.code === 0 ? parseResult(r.stdout) : null;
        if (doc) this.result = doc;
        else this.error = `The search failed: ${text(r.stderr).trim().split("\n").pop() || `exit ${r.code}`}`;
      } catch (e) {
        this.error = `The search did not run: ${String(e?.message ?? e)}`;
      }
      this.busy = false;
      cx.notify();
    });
  }

  // The cards of the space, read when none was read for it or the last read is over RECENT_FRESH old, or (force)
  // after the person's action. One load in flight per space: a forced one asked meanwhile runs when it ends.
  want(space, cx, force = false) {
    const r = this.recent[space.id];
    if (r?.busy) { if (force) r.again = true; return; }
    if (!force && r && Date.now() - r.at < RECENT_FRESH) return;
    this.load(space, r?.n ?? RECENT_STEP, cx);
  }

  load(space, n, cx) {
    const prev = this.recent[space.id];
    if (prev?.busy) return;
    const mine = this.recent[space.id] = { at: prev?.at ?? 0, n, doc: prev?.doc ?? null, error: null, busy: true, again: false };
    cx.spawn(async (cx) => {
      let doc = null, error = null;
      try {
        const r = await run("pa-know", recentArgs(space, n), { on: space.machine ?? null, timeout: RECENT_TIMEOUT });
        doc = r.code === 0 ? parseRecent(r.stdout) : null;
        if (!doc) error = r.code === 0 ? "its answer is not a list of questions" : text(r.stderr).trim().split("\n").pop() || `exit ${r.code}`;
      } catch (e) { error = String(e?.message ?? e); }
      for (const q of doc?.questions ?? []) q.machine = space.machine ?? null; // pa-know there names no machine: the hit is this space's
      this.recent[space.id] = { at: Date.now(), n, doc, error, busy: false, again: false };
      if (mine.again) this.want(space, cx, true);
      cx.notify();
    });
  }

  remove(space, q, k, cx) {
    this.armed = null; delete this.failed[k];
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const r = await run("pa-know", ["delete", q, "--space", localId(space.id)], { on: space.machine ?? null, timeout: RECENT_TIMEOUT });
        if (r.code === 0) this.ctx?.onNotify(space, deleteNotice(q), cx);
        else this.failed[k] = (text(r.stderr) || text(r.stdout) || `pa-know exited with ${r.code}`).trim().slice(0, 300);
      } catch (e) { this.failed[k] = String(e?.message ?? e); }
      this.want(space, cx, true);
      cx.notify();
    });
  }

  notify(space, k, message, cx) {
    this.ctx?.onNotify(space, message, cx);
    this.sent[k] = "Sent to the Project Agent.";
    this.want(space, cx, true);
    cx.notify();
  }

  sendUpdate(space, q, k, cx) {
    const e = this.editing[k];
    const u = updateWords(e?.input.value());
    if (u.error) { if (e) e.error = u.error; cx.notify(); return; }
    e.input.release?.();
    delete this.editing[k];
    this.notify(space, k, updateNotice(q, u.words), cx);
  }

  sendFollow(space, q, k, cx) {
    const f = this.following[k];
    const u = updateWords(f?.input.value(), "Type your question first; nothing was sent.");
    if (u.error) { if (f) f.error = u.error; cx.notify(); return; }
    f.input.release?.();
    delete this.following[k];
    this.notify(space, k, followNotice(q, u.words), cx);
  }

  // ctx: { profile, space (the panel's), spaceOf(hit) -> the panel's space or null, onFile(space, task, file),
  // onTask(space, task, cx), onOpen(url, cx), onNotify(space, message, cx), blocks(t, text, selId) -> card text rows }
  render(t, ctx) {
    this.ctx = ctx;
    const box = v_flex().id("pa-knowledge").flex_1().min_h(0).p(8).gap(8).overflow_y_scrollbar();
    const bar = h_flex().gap(6).items_center()
      .child(div().flex_1().min_w(0).child(Input.new(this.input).h(28).px(8).rounded(7).border_1().border_color(t.input).bg(t.background).text_size(12.5).text_color(t.foreground)))
      .child(div().id("know-search").flex_none().px(10).h(28).flex().items_center().rounded(7).border(1).border_color(t.accent).text_size(12)
        .text_color(this.busy ? t.dim : t.foreground).cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => this.search(cx))
        .child(this.busy ? "Searching…" : "Search"));
    const note = (s, color = t.dim) => div().px(4).text_size(11.5).text_color(color).child(s);
    const link = (id, label, onClick) => div().id(id).px(4).text_size(11.5).text_color(t.accent).cursor_pointer().hover((x) => x.text_color(t.foreground)).on_click(onClick).child(label);
    box.child(bar);
    if (this.error) box.child(note(this.error, t.blocked));
    if (!this.result) {
      if (this.busy) box.child(note("Searching every space…"));
      return this.cards(t, box, ctx, note, link);
    }
    box.child(link("know-back", "Back to recent", (_e, cx) => { this.result = null; this.error = null; cx.notify(); }));
    const total = GROUPS.reduce((n, [k]) => n + list(this.result.groups[k].hits).length, 0);
    if (!total) box.child(note(`Nothing found for ${this.asked}.`));
    for (const [key, label] of GROUPS) {
      const g = this.result.groups[key], hits = list(g.hits);
      if (!hits.length) continue;
      box.child(div().px(4).text_size(11.5).font_semibold().text_color(t.muted).child(`${label} · ${hits.length}${g.more > 0 ? ` (${g.more} more)` : ""}`));
      hits.forEach((h, i) => box.child(this.hit(t, h, `${key}-${i}`, ctx, false, key)));
    }
    for (const m of list(this.result.machines).filter((m) => m && m.searched === false)) {
      box.child(note(`Not searched: ${text(m.name) || "other machines"}: ${text(m.why)}`, t.working));
    }
    for (const sp of list(this.result.spaces).filter((sp) => sp && text(sp.id))) box.child(note(`Not searched: space ${text(sp.id)}: ${text(sp.why)}`, t.working));
    return box;
  }

  cards(t, box, ctx, note, link) {
    const space = ctx.space, r = space ? this.recent[space.id] : null;
    if (!r || (!r.doc && !r.error)) return box.child(note("Loading the recent questions…"));
    if (r.error) return box.child(note(`The recent questions could not be read: ${r.error}`, t.blocked));
    const qs = r.doc.questions;
    if (!qs.length) return box.child(note(NO_QUESTIONS));
    box.child(div().px(4).text_size(11.5).font_semibold().text_color(t.muted).child(`Recent questions · ${qs.length}${r.doc.total > qs.length ? ` of ${r.doc.total}` : ""}`));
    qs.forEach((h, i) => box.child(this.hit(t, h, `recent-${i}`, ctx, true, "recent")));
    if (r.doc.total > qs.length) {
      if (r.n < RECENT_MAX) box.child(link("know-more", "Show 10 more", (_e, cx) => this.load(space, Math.min(RECENT_MAX, r.n + RECENT_STEP), cx)));
      else box.child(note("Older questions: search for them."));
    }
    return box;
  }

  hit(t, h, key, ctx, own, group) {
    const space = ctx.spaceOf(h), links = h.links && typeof h.links === "object" ? h.links : {};
    const where = `${text(h.space?.name) || text(h.space?.id)}${h.machine ? ` on ${h.machine}` : ""}`;
    const question = h.kind === "question" || own;
    const head = question ? text(h.title) || "?" : `${h.kind === "card" && h.number ? `c${h.number}` : text(h.id)} · ${text(h.title)}`;
    const versions = Number.isInteger(h.versions) ? `${h.versions} version${h.versions === 1 ? "" : "s"}` : "? versions";
    const dates = question
      ? `${text(h.id) || "?"} · asked ${localTime(h.asked)}${h.checked || own ? ` · checked ${h.checked ? localTime(h.checked) : "never"}` : ""} · ${text(h.state) || "?"} · ${versions} · ${where || "?"}`
      : `${localTime(h.date)} · ${where}`;
    const k = qkey(h), answer = text(h.text), short = preview(answer), whole = short === answer || this.open.has(k);
    // Head and answer are selectable (copy.js sel): the card has no click handler. Their ids and Copy's name the hit,
    // not its place in the list, so a reload that shifts the list leaves text and "Copied" with their own card.
    // Search hits come from every space and machine, so their ids carry both (qkey).
    const tid = `know-${group}-${own ? text(h.id) : k}`;
    const card = v_flex().id(`know-${key}`).gap(3).px(9).py(7).rounded(8).border(1).border_color(t.border).bg(t.background).text_size(12)
      .child(h_flex().gap(6).items_start().child(div().flex_1().min_w(0).text_color(t.foreground).child(sel(`${tid}-q`, head)))
        .child(this.copier.button(t, `${tid}-copy`, () => (answer ? `${head}\n${answer}` : head))))
      .child(div().text_size(11).text_color(t.dim).child(dates));
    const follows = followLine(h.follows);
    if (follows) card.child(div().text_size(11).text_color(t.muted).child(follows));
    const shown = whole ? answer : short; // several lines: drawn as a decision card's context (ctx.blocks)
    if (/[\r\n]/.test(shown)) card.child(ctx.blocks(t, shown, `${tid}-a`, t.foreground));
    else if (answer) card.child(div().text_color(t.foreground).child(sel(`${tid}-a`, shown)));
    if (short !== answer) {
      card.child(div().id(`know-${key}-all`).text_size(11.5).text_color(t.accent).cursor_pointer().hover((x) => x.text_color(t.foreground))
        .on_click((_e, cx) => { if (this.open.has(k)) this.open.delete(k); else this.open.add(k); cx.notify(); }).child(this.open.has(k) ? "Show less" : "Show all"));
    }
    if (text(h.line)) card.child(div().text_size(11.5).text_color(t.muted).child(`“${text(h.line)}”`));
    for (const f of list(h.flags)) card.child(div().text_size(11.5).text_color(/^(out of date|may be)/.test(f) ? t.blocked : t.dim).child(String(f)));
    const row = h_flex().gap(8).flex_wrap().text_size(11.5);
    let n = 0;
    const link = (label, onClick) => row.child(div().id(`know-${key}-l${n++}`).text_color(t.accent).cursor_pointer().hover((x) => x.text_color(t.foreground)).on_click(onClick).child(label));
    const plain = (label) => { n++; row.child(div().text_color(t.dim).child(label)); };
    for (const rel of list(links.evidence).map(text).filter(Boolean)) {
      const [, task, ...rest] = rel.split("/");
      if (space && task) link(rest.length ? `${task}/${rest.join("/")}` : `evidence ${task}`, () => ctx.onFile(space, task, rest.join("/") || null));
      else plain(rel);
    }
    for (const task of list(links.tasks).map(text).filter(Boolean)) {
      if (space) link(task, (_e, cx) => ctx.onTask(space, task, cx));
      else plain(task);
    }
    for (const c of list(links.cards).map(text).filter(Boolean)) plain(c);
    const urls = [...list(links.changeRequests), ...list(links.urls).map((l) => ({ id: text(l?.label), url: text(l?.url) })), ...list(links.pages).map((u) => ({ id: text(u), url: text(u) }))];
    const made = taskLinks(ctx.profile, { title: h.kind === "task" ? text(h.title) : "", goal: text(h.goal), changeRequest: null,
      links: urls.filter((u) => u && /^https:\/\//.test(text(u.url))).map((u) => ({ label: text(u.id) || text(u.url), url: text(u.url) })) });
    for (const u of urls.filter((u) => u && text(u.id) && !text(u.url))) {
      const viaTemplate = taskLinks(ctx.profile, { title: text(u.id) })[0];
      if (viaTemplate) made.push(viaTemplate); else plain(text(u.id));
    }
    for (const l of made) link(l.label, (_e, cx) => ctx.onOpen(l.url, cx));
    for (const u of urls.filter((u) => u && text(u.url) && !/^https:\/\//.test(text(u.url)))) plain(text(u.id) && text(u.id) !== text(u.url) ? `${text(u.id)} ${text(u.url)}` : text(u.url)); // shown, never opened
    if (n) card.child(row);
    const mine = Boolean(own && space && ctx.space && space.id === ctx.space.id);
    if (space && QID.test(text(h.id)) && (mine || (!own && group === "questions"))) this.actions(t, card, h, key, k, space, mine);
    return card;
  }

  // The person's buttons on a question card: Follow up (a field and Send); on a recent card of this panel's space
  // (mine) also Delete (two clicks), Update (a field and Send) and Re-check.
  actions(t, card, h, key, k, space, mine) {
    const q = text(h.id), armed = mine && armHolds(this.armed, space.id, true) && this.armed.id === k;
    const editing = mine && this.editing[k], following = this.following[k];
    // A press on the armed Delete or its Cancel stops here: a press anywhere else in the panel disarms (main.js's root).
    const keep = (el) => el.on_mouse_down("left", (_e, cx) => cx.stop_propagation());
    const button = (id, label, onClick, color = t.muted) => div().id(id).flex_none().px(8).h(24).flex().items_center().rounded(6).border(1)
      .border_color(color === t.blocked ? t.blocked : t.border).text_size(11.5).text_color(color).cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onClick).child(label);
    const row = h_flex().gap(6).flex_wrap().pt(2)
      .when(mine, (e) => e.child(keep(button(`know-${key}-delete`, armed ? `Delete ${q}` : "Delete…", (_e, cx) => {
        cx.stop_propagation();
        // The arm is asked again at the click: one that ran out since this was drawn only arms again.
        if (armHolds(this.armed, space.id, true) && this.armed.id === k) this.remove(space, q, k, cx);
        else { this.armed = arm(k, space.id); cx.notify(); }
      }, armed ? t.blocked : t.muted)))
        .when(armed, (e) => e.child(keep(button(`know-${key}-delete-cancel`, "Cancel", (_e, cx) => { cx.stop_propagation(); this.armed = null; cx.notify(); }))))
        .when(!editing, (e) => e.child(button(`know-${key}-update`, "Update…", (_e, cx) => {
          this.editing[k] = { input: this.field({ placeholder: "What you know, in your own words", value: "" }, ASK_GROW), error: null }; cx.notify();
        })))
        .child(h.state === "investigating"
          ? div().id(`know-${key}-recheck`).flex_none().px(8).h(24).flex().items_center().text_size(11.5).text_color(t.dim).child("Re-check under way")
          : button(`know-${key}-recheck`, "Re-check", (_e, cx) => this.notify(space, k, recheckNotice(q), cx))))
      .when(!following, (e) => e.child(button(`know-${key}-follow`, "Follow up…", (_e, cx) => {
        this.following[k] = { input: this.field({ placeholder: "Your follow-up question", value: "" }, ASK_GROW), error: null }; cx.notify();
      })));
    card.child(row);
    if (armed) card.child(div().text_size(11.5).text_color(t.blocked).child(deleteText(q)));
    const entry = (f, send, cancel, onSend, onCancel) => {
      card.child(Textarea.new(f.input).w_full().px(8).py(6).rounded(6).border_1().border_color(t.input).bg(t.background).text_size(12).text_color(t.foreground))
        .child(h_flex().gap(6).items_center()
          .child(button(send, "Send", onSend, t.foreground))
          .child(button(cancel, "Cancel", onCancel)));
      if (f.error) card.child(div().text_size(11.5).text_color(t.blocked).child(f.error));
    };
    if (editing) entry(editing, `know-${key}-send`, `know-${key}-update-cancel`, (_e, cx) => this.sendUpdate(space, q, k, cx), (_e, cx) => { editing.input.release?.(); delete this.editing[k]; cx.notify(); });
    if (following) entry(following, `know-${key}-follow-send`, `know-${key}-follow-cancel`, (_e, cx) => this.sendFollow(space, q, k, cx), (_e, cx) => { following.input.release?.(); delete this.following[k]; cx.notify(); });
    if (this.sent[k]) card.child(div().text_size(11.5).text_color(t.dim).child(this.sent[k]));
    if (this.failed[k]) card.child(div().text_size(11.5).text_color(t.blocked).child(this.failed[k]));
  }
}

// The panel's space for a hit: a space of this panel on the hit's machine with the hit's space id, else null.
export function spaceFor(all, hit) {
  const id = text(hit?.space?.id), machine = hit?.machine ?? null;
  return list(all).find((s) => localId(s.id) === id && (s.machine ?? null) === machine) ?? null;
}

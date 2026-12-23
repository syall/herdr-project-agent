// The Knowledge view: one search over every space's questions and answers, answered cards, tasks and evidence files,
// on this Mac and on every connected machine: `pa-know search --json --machines -- <words>` run here, one at a time.
// It reads only: it writes nothing and runs nothing else. A re-check or an out-of-date mark is asked of the Project
// Agent in words. Times are shown in this panel's zone, with the date.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input } from "gpui-base";
import { run } from "./host.js";
import { zone } from "./zone.js";
import { taskLinks, localId } from "./store.js";

export const SEARCH_TIMEOUT = 60000;
const GROUPS = [["questions", "Questions"], ["cards", "Cards"], ["tasks", "Tasks"], ["files", "Evidence files"]];

// The command's words for what was typed (split on white space), or null when nothing was typed.
export function searchArgs(text) {
  const words = String(text ?? "").split(/\s+/).filter(Boolean);
  return words.length ? ["search", "--json", "--machines", "--", ...words] : null;
}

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

const text = (v) => (typeof v === "string" ? v : "");
const list = (v) => (Array.isArray(v) ? v : []);

export class KnowledgePane {
  constructor() {
    this.input = InputState.new({ placeholder: "Search questions, answers, cards, tasks and evidence", value: "" });
    this.input.on?.("submit", (_e, cx) => this.search(cx)); // an older Herdr field has no events: the Search button still works
    this.busy = false;
    this.result = null; // parseResult of the last search
    this.error = null;
    this.asked = null; // the words of the last search
  }

  search(cx) {
    if (this.busy) return;
    const args = searchArgs(this.input.value());
    if (!args) { this.error = "Type the words to search for."; cx.notify(); return; }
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

  // ctx: { profile, spaceOf(hit) -> the panel's space or null, onFile(space, task, file), onTask(space, task, cx), onOpen(url, cx) }
  render(t, ctx) {
    const box = v_flex().id("pa-knowledge").flex_1().min_h(0).p(8).gap(8).overflow_y_scrollbar();
    const bar = h_flex().gap(6).items_center()
      .child(div().flex_1().min_w(0).child(Input.new(this.input).h(28).px(8).rounded(7).border_1().border_color(t.input).bg(t.background).text_size(12.5).text_color(t.foreground)))
      .child(div().id("know-search").flex_none().px(10).h(28).flex().items_center().rounded(7).border(1).border_color(t.accent).text_size(12)
        .text_color(this.busy ? t.dim : t.foreground).cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => this.search(cx))
        .child(this.busy ? "Searching…" : "Search"));
    const note = (s, color = t.dim) => div().px(4).text_size(11.5).text_color(color).child(s);
    box.child(bar);
    if (this.error) box.child(note(this.error, t.blocked));
    if (!this.result) return box.child(note(this.busy ? "Searching every space…" : "Search what was asked, answered and decided, in every space and on every connected machine."));
    const total = GROUPS.reduce((n, [k]) => n + list(this.result.groups[k].hits).length, 0);
    if (!total) box.child(note(`Nothing found for ${this.asked}.`));
    for (const [key, label] of GROUPS) {
      const g = this.result.groups[key], hits = list(g.hits);
      if (!hits.length) continue;
      box.child(div().px(4).text_size(11.5).font_semibold().text_color(t.muted).child(`${label} · ${hits.length}${g.more > 0 ? ` (${g.more} more)` : ""}`));
      hits.forEach((h, i) => box.child(this.hit(t, h, `${key}-${i}`, ctx)));
    }
    for (const m of list(this.result.machines).filter((m) => m && m.searched === false)) {
      box.child(note(`Not searched: ${text(m.name) || "other machines"}: ${text(m.why)}`, t.working));
    }
    for (const sp of list(this.result.spaces).filter((sp) => sp && text(sp.id))) box.child(note(`Not searched: space ${text(sp.id)}: ${text(sp.why)}`, t.working));
    return box;
  }

  hit(t, h, key, ctx) {
    const space = ctx.spaceOf(h), links = h.links && typeof h.links === "object" ? h.links : {};
    const where = `${text(h.space?.name) || text(h.space?.id)}${h.machine ? ` on ${h.machine}` : ""}`;
    const head = h.kind === "question" ? `${text(h.title)}` : `${h.kind === "card" && h.number ? `c${h.number}` : text(h.id)} · ${text(h.title)}`;
    const dates = h.kind === "question"
      ? `${text(h.id)} · asked ${localTime(h.asked)}${h.checked ? ` · checked ${localTime(h.checked)}` : ""} · ${h.versions ?? 0} version${h.versions === 1 ? "" : "s"} · ${where}`
      : `${localTime(h.date)} · ${where}`;
    const card = v_flex().id(`know-${key}`).gap(3).px(9).py(7).rounded(8).border(1).border_color(t.border).bg(t.background).text_size(12)
      .child(div().text_color(t.foreground).child(head))
      .child(div().text_size(11).text_color(t.dim).child(dates));
    if (text(h.text)) card.child(div().text_color(t.foreground).child(text(h.text)));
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
    return card;
  }
}

// The panel's space for a hit: a space of this panel on the hit's machine with the hit's space id, else null.
export function spaceFor(all, hit) {
  const id = text(hit?.space?.id), machine = hit?.machine ?? null;
  return list(all).find((s) => localId(s.id) === id && (s.machine ?? null) === machine) ?? null;
}

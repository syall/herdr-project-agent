// The Rules view: the person's rules for one space (spec section 8). They can add, edit, turn
// off, reorder and delete rules, and approve or decline the orchestrator's proposals. The file
// stays theirs: every change is applied to what is on disk at that moment, and an invalid file
// is flagged, never written over. Below them, a read-only view of the person's push allowlist
// (t-007b), from `pa-push-allow show --json`: read when the view opens, on its Refresh, and on
// reloads while it is shown, at most once per ALLOW_EVERY; never written here. Below it, the
// Permissions box: the person's standing permissions (merge and push, worktree delete) from the
// same read and `pa-worktree-allow show --json`, with since and at shown as stored (UTC, Z); its
// Turn on / Turn off buttons run the person's own command (`... standing on|off --space S`) on the
// space's machine and read both again. Holders are shown only: changed in the person's terminal.

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input, TextareaState, Textarea, ScrollHandle } from "gpui-base";
import { home } from "herdr";
import { loadRules, changeRules, touched, reorder, newRuleId, exportRules, importRules, oneLine, ownWords } from "./store.js";
import { readAllow, readWorktreeAllow, runPermission } from "./push.js";
import { Copier, sel } from "./copy.js";

export const ALLOW_EVERY = 30000; // the push allowlist is read at most this often, but for Refresh

// t-101: every change the person makes here (add, edit, delete, on/off, reorder, import) tells the Project Agent,
// once the file is written: "rules changed: <ids>" (main.js rulesChanged: one per space while unsent, later ids
// joined to it). Approving or declining a proposal keeps its own notice (main.js ruleDecided) and sends no second.
export const NOTICE = "rules changed", NOTICE_MAX = 10;
// Each id on one line (t-085: an imported id can hold anything), at most NOTICE_ID characters, cut with "…" (t-134:
// not oneLine's card tail; a rules notice has no card, the agent re-reads rules.json).
export const NOTICE_ID = 80;
const noticeId = (id) => { const s = oneLine(id, Infinity); return s.length > NOTICE_ID ? `${s.slice(0, NOTICE_ID - 1)}…` : s; };
export function noticeText(ids) {
  const shown = ids.slice(0, NOTICE_MAX), more = ids.length - shown.length;
  return `${NOTICE}: ${shown.map(noticeId).join(", ")}${more > 0 ? ` and ${more} more` : ""}`;
}
// t-085 (t-101 RL2): a space's rules notices become one, the first (a kept one keeps its place and its why), each id
// named once. Two arise when a change is made while the space's notice is being sent, and that send fails.
// The kept item is a copy (t-134): the items given are not changed.
export function mergeNotices(items) {
  const first = new Map(), out = [];
  for (const u of items) {
    const into = Array.isArray(u.rules) ? first.get(u.spaceId) : null;
    if (!Array.isArray(u.rules)) out.push(u);
    else if (!into) { const kept = { ...u, rules: [...u.rules] }; first.set(u.spaceId, kept); out.push(kept); }
    else { for (const id of u.rules) if (!into.rules.includes(id)) into.rules.push(id); into.message = noticeText(into.rules); }
  }
  return out;
}

// t-085: a rule id the person names for a new rule: r- and lowercase words of letters and digits, joined by single
// hyphens, at most RULE_ID_MAX long, and no rule in the file (of any status) has it. ruleIdProblem: why not, or null.
export const RULE_ID = /^r-[a-z0-9]+(?:-[a-z0-9]+)*$/, RULE_ID_MAX = 60;
export function ruleIdProblem(id, rules) {
  if (id.length > RULE_ID_MAX || !RULE_ID.test(id)) return `An id starts with r- and has only lowercase letters, digits and single hyphens (at most ${RULE_ID_MAX} characters), like r-tests-first.`;
  if ((rules ?? []).some((r) => r.id === id)) return `${id} is already a rule's id; choose another, or leave Id empty to make one from the title.`;
  return null;
}

// A two-click Delete (a task's in main.js, a rule's here): the first click arms it, { id, space, at }.
// The arm holds while its space is shown, its item is expanded and it is under ARM_WAIT old; a
// press anywhere else in the panel, a Cancel beside it, or another view or space drops it (main.js).
export const ARM_WAIT = 10000;
export const arm = (id, spaceId) => ({ id, space: spaceId, at: Date.now() });
export const armHolds = (a, spaceId, shown) => Boolean(a && a.space === spaceId && shown && Date.now() - a.at < ARM_WAIT);
// A text field whose focus calls onFocus(event, cx). With grow ([min rows, max rows]) a multi-line one: Enter adds a
// line, long lines wrap, it grows with its words between the two row counts and scrolls inside past the last.
export function fieldState(options, onFocus, grow) {
  const s = grow ? TextareaState.new(options) : InputState.new(options);
  if (grow) { s.set_auto_grow(...grow); s.set_soft_wrap(true); }
  s.on?.("focus", onFocus);
  return s;
}

const FIELDS = [["title", "Title"], ["text", "The rule, in plain language"], ["why", "Why (so later edits keep the intent)"], ["appliesTo", "Applies to: all, a phase, a task type or a worker role"]];
const RULE_GROW = { text: [3, 12], why: [3, 12] }; // the multi-line fields; the title, applies-to and id stay one line

export class RulesPane {
  constructor(field = (options, grow) => fieldState(options, () => {}, grow)) {
    this.field = field; // field(options, grow): makes the view's text fields (main.js: focus in one drops an armed Delete)
    this.blocks = null; // (t, text, selId, color): text with line breaks as rows (main.js blocks)
    this.data = null; // loadRules() result
    this.open = new Set(); // expanded rule ids
    this.form = null; // { id | null, approve, space, inputs: { title, text, why, appliesTo, and id for a new rule (t-085) } }
    this.armed = null; // arm(): the rule whose Delete was clicked once (a second click deletes); see armedRule()
    this.pressed = null; // rule id being dragged
    this.declined = false; // declined rules shown
    this.copier = new Copier(); // each open rule's Copy (copy.js, t-026)
    this.message = null; this.error = null;
    this.importPath = null; // InputState, made on first use (never in render)
    this.allow = {}; // space id -> { data, asked, busy }: the last pa-push-allow show --json (data: its report, or { error })
    this.changed = null; // (space, ids, cx): the person changed these rules (main.js: the "rules changed" notice)
    this.at = null; // () => { space, view }: the space id and view the panel shows (main.js); unset: the caller's space
    this.scroll = ScrollHandle.new(); // t-160: the list (#pa-rules), to bring one rule into view
    this.revealing = null; // t-160: { space, id }: the rule to bring into view at the next render that lists it
  }

  // t-160 (t-156 RL2): bring rule id of space into view once it is drawn (the Places rule link).
  reveal(spaceId, id) { this.revealing = { space: spaceId, id }; }

  // t-160: the index of rule id among #pa-rules's children, as render draws them (keep in step with render), or -1.
  // A declined rule is drawn only while the declined list is open: opening it is the caller's.
  rowIndex(space, d, proposed, live, declined, id) {
    let at = (d.error ? 1 : 0) + (this.error ? 1 : 0) + (this.message ? 1 : 0);
    if (d.error) return -1;
    at += 1 + (this.importPath ? 1 : 0) + (this.form?.space === space.id ? 1 : 0); // the buttons row, the import field, the form
    const p = proposed.findIndex((r) => r.id === id);
    if (proposed.length) { if (p >= 0) return at + 1 + p; at += 1 + proposed.length; }
    const l = live.findIndex((r) => r.id === id);
    if (l >= 0) return at + 1 + l;
    at += 1 + live.length;
    const k = declined.findIndex((r) => r.id === id);
    return k >= 0 && this.declined ? at + 1 + k : -1; // after the declined toggle
  }

  // t-134 round 2: one pane serves every space, so a form keeps the space it was opened for (form.space). shows(id):
  // the panel shows space id (any view); viewing(id): it shows that space's Rules view.
  shows(spaceId) { const a = this.at?.(); return !a || a.space === spaceId; }
  viewing(spaceId) { const a = this.at?.(); return !a || (a.space === spaceId && a.view === "rules"); }

  // Reads the push allowlist for the view (main.js: the view opening, a reload while it is shown;
  // force: its Refresh link). At most once per ALLOW_EVERY unless forced; one read at a time.
  wantAllow(space, cx, force = false) {
    const a = (this.allow[space.id] ??= { data: null, asked: 0, busy: false });
    if (a.busy || (!force && a.asked && Date.now() - a.asked < ALLOW_EVERY)) return;
    a.busy = true; a.asked = Date.now();
    cx.spawn(async (cx) => {
      try { const got = await readAllow(space, cx, this.host, force); if (!got?.busy) a.data = got; } catch (e) { a.data = { error: String(e.message ?? e) }; } // busy (t-053): the last read still pending; keep what is shown
      try { const got = await readWorktreeAllow(space, cx, this.host, force); if (!got?.busy) a.wt = got; } catch (e) { a.wt = { error: String(e.message ?? e) }; }
      a.busy = false;
      cx.notify();
    });
  }

  // Turn on / Turn off: the person's command for one permission, then both files read again. Its output is shown.
  turn(space, which, on, cx) {
    const a = (this.allow[space.id] ??= { data: null, asked: 0, busy: false });
    if (a.running) return;
    a.running = which; a.said = null;
    cx.spawn(async (cx) => {
      try { a.said = await runPermission(space, which, on, cx, this.host); } catch (e) { a.said = { ok: false, text: String(e.message ?? e) }; }
      a.running = null; a.asked = 0;
      this.wantAllow(space, cx, true);
      cx.notify();
    });
  }

  permissionsView(t, space) {
    const a = this.allow[space.id], d = a?.data, w = a?.wt, id = String(space.id).split("/").pop();
    const line = (s, color) => div().px(4).text_size(11.5).text_color(color ?? t.muted).child(s);
    const words = (p) => (!p ? "off" : p.state === "on" ? `on since ${p.since}` : p.state === "stopped" ? `stopped at ${p.at}`
      : p.state === "old" ? `bound to rule ${p.rule} (old form): run migrate in your terminal` : p.state === "not valid" || p.why ? `off: ${p.why}` : "off");
    const fileState = (r) => (!r ? "not read yet" : r.error ? `could not read it (${r.error})` : !r.exists ? null : !r.valid ? `off: the file is not valid: ${r.problem}` : !r.enabled ? "off (enabled: false)" : null);
    const mine = (w?.spaces ?? []).find((e) => e?.thisSpace) ?? null;
    const rows = [["merge-push", "Merge and push", fileState(d) ?? (d?.exists ? words(d?.permission) : "off (no push allowlist)")],
      ["worktree", "Worktree delete", fileState(w) ?? (w?.exists ? (mine && !mine.enabled ? "off (this space is turned off)" : words(mine?.permission)) : "off (no worktree-allow.json)")]];
    const box = v_flex().id("permissions").flex_none().mt(8).p(10).gap(4).rounded(7).border(1).border_color(t.border).bg(t.surface)
      .child(div().px(4).text_size(12).font_semibold().text_color(t.foreground).child("Permissions"));
    for (const [which, label, state] of rows) {
      const on = state.startsWith("on since");
      box.child(h_flex().gap(8).items_center()
        .child(div().flex_1().min_w(0).px(4).text_size(12).text_color(on ? t.foreground : t.muted).child(`${label}: ${state}`))
        .child(div().id(`permission-${which}`).flex_none().text_size(11.5).text_color(t.accent).cursor_pointer()
          .on_click((_e, cx) => { this.turn(space, which, !on, cx); cx.notify(); })
          .child(a?.running === which ? "Running…" : on ? "Turn off" : "Turn on")));
    }
    box.child(line(`Holders: ${mine?.holders ? "on" : "off"} (change it in your terminal: pa-worktree-allow holders on|off --space ${id})`, t.dim));
    if (a?.said) box.child(line(a.said.text || (a.said.ok ? "Done." : "It failed."), a.said.ok ? t.dim : t.blocked));
    return box;
  }

  allowView(t, space) {
    const a = this.allow[space.id], d = a?.data;
    const line = (s, color) => div().px(4).text_size(11.5).text_color(color ?? t.muted).child(s);
    const str = (v) => (v === null || v === undefined ? "" : String(v));
    const box = v_flex().id("push-allow").flex_none().mt(8).p(10).gap(4).rounded(7).border(1).border_color(t.border).bg(t.surface)
      .child(h_flex().gap(8).items_center()
        .child(div().flex_1().min_w(0).text_size(12).font_semibold().text_color(t.foreground).child("Push allowlist"))
        .child(div().id("push-allow-refresh").flex_none().text_size(11.5).text_color(t.accent).cursor_pointer().on_click((_e, cx) => { this.wantAllow(space, cx, true); cx.notify(); }).child(a?.busy ? "Reading…" : "Refresh")));
    if (!d) box.child(line(a?.busy ? "Push allowlist: reading…" : "Push allowlist: not read yet."));
    else if (d.error) box.child(line(`Push allowlist: could not read it (${str(d.error)})`, t.blocked));
    else if (!d.exists) box.child(line("Push allowlist: off (the default): main-branch pushes are not possible.")).child(line(str(d.file).replace(home(), "~"), t.dim));
    else if (!d.valid) box.child(line(`Push allowlist: not valid, so nothing is allowed: ${str(d.problem)}. Fix it by hand.`, t.blocked)).child(line(str(d.file).replace(home(), "~"), t.dim));
    else {
      box.child(line(`Push allowlist: ${d.enabled ? "on" : "off (enabled: false)"}`, d.enabled ? t.foreground : t.muted))
        .child(line(`${str(d.file)} · changed ${str(d.mtime)}`, t.dim));
      if (!(d.repos ?? []).length) box.child(line("No entries."));
      for (const e of d.repos ?? []) {
        box.child(div().px(4).pt(2).text_size(12).text_color(e?.enabled ? t.foreground : t.muted).child(`${str(e?.path)} → ${str(e?.url)} ${str(e?.branch)}`))
          .child(div().px(4).pl(16).text_size(11).text_color(t.dim).child([e?.thisSpace ? "this space" : `space ${str(e?.space)}`, e?.enabled ? "on" : "off",
            Array.isArray(e?.prePush) && e.prePush.length ? `prePush: ${e.prePush.map(str).join(" ")}` : null, e?.note ? str(e.note) : null].filter(Boolean).join(" · ")));
      }
    }
    return box.child(line("Read only: change it in your own terminal with pa-push-allow, or by hand.", t.dim));
  }

  // The rule id whose Delete is armed, if the arm still holds (armHolds); one that does not is dropped.
  armedRule(spaceId) {
    if (armHolds(this.armed, spaceId, this.armed && this.open.has(this.armed.id))) return this.armed.id;
    this.armed = null;
    return null;
  }

  async load(space) { this.data = await loadRules(space); }

  // Applies a change, then reloads. `after(cx)` runs once the file is written (telling the orchestrator, say),
  // with this task's live cx: the click's is gone by then. `ids` (a list, or a function giving it once the change
  // ran): the rules the person changed, for the "rules changed" notice; none for a proposal's approve or decline.
  // Only ids in the file before or after the change are named (t-085: a rule deleted meanwhile is not).
  // `failed()`: runs when the write itself was refused (nothing written; not when `after` fails), t-134.
  save(space, cx, change, after, ids, failed) {
    this.error = null; this.message = null;
    const there = new Set();
    let written = false;
    cx.spawn(async (cx) => {
      try {
        await changeRules(space, (rules) => {
          there.clear();
          for (const r of rules) there.add(r.id);
          const next = change(rules);
          for (const r of next) there.add(r.id);
          return next;
        });
        written = true;
        const named = (typeof ids === "function" ? ids() : ids)?.filter((id) => there.has(id));
        if (named?.length) this.changed?.(space, named, cx);
        if (after) await after(cx);
      }
      catch (e) { this.error = String(e.message ?? e); if (!written) failed?.(); }
      if (this.shows(space.id)) try { await this.load(space); } catch {} // t-134: not into another space's view
      cx.notify();
    });
  }

  // `typed` (t-134): what the person typed in a form whose write was refused ({ title, text, why, appliesTo, id }),
  // shown instead of the rule's own values. `spaceId`: the space the form is for; it is drawn and saved only there.
  edit(rule, approve, typed, spaceId) {
    for (const s of Object.values(this.form?.inputs ?? {})) s.release?.();
    const inputs = {};
    for (const [key, placeholder] of FIELDS) inputs[key] = this.field({ placeholder, value: String(typed?.[key] ?? rule?.[key] ?? (key === "appliesTo" ? "all" : "")) }, RULE_GROW[key]);
    if (!rule) inputs.id = this.field({ placeholder: "Id (optional): r-lowercase-words; empty makes one from the title", ...(typed?.id ? { value: typed.id } : {}) }); // t-085: fixed once made
    this.form = { id: rule?.id ?? null, approve: Boolean(approve), space: spaceId ?? null, inputs };
  }

  closeForm() { for (const s of Object.values(this.form?.inputs ?? {})) s.release?.(); this.form = null; }

  submit(space, cx, onDecided) {
    const f = this.form;
    if (!f || f.space !== space.id) { this.closeForm(); cx.notify(); return; } // t-134: a form opened for another space never writes this one
    const v = Object.fromEntries(FIELDS.map(([k]) => [k, RULE_GROW[k] ? ownWords(f.inputs[k].value()) : f.inputs[k].value().trim()]));
    if (!v.title || !v.text) { this.error = "A rule needs a title and its text."; cx.notify(); return; }
    v.appliesTo ||= "all";
    const id = f.id, approve = f.approve, named = f.id ? "" : (f.inputs.id?.value() ?? "").trim();
    const problem = named && ruleIdProblem(named, this.data?.rules); // checked again against the file when written
    if (problem) { this.error = problem; cx.notify(); return; }
    let made = id; // the new rule's id, chosen against the file as it is when written
    // t-085 RL1 (t-134): a refused write brings the form back as typed, unless another form was opened meanwhile,
    // and only while the panel shows this space's Rules view (round 2: never into another space's view).
    const refill = () => { if (!this.form && this.viewing(space.id)) this.edit(id ? { id } : null, approve, { ...v, id: named }, space.id); };
    this.closeForm();
    this.save(space, cx, (rules) => {
      if (!id) {
        const top = Math.max(0, ...rules.map((r) => r.order ?? 0));
        if (named) { const late = ruleIdProblem(named, rules); if (late) throw new Error(late); } // taken meanwhile: nothing written
        made = named || newRuleId(rules, v.title);
        return [touched({ id: made, ...v, status: "active", order: top + 10, source: "person" }, "created"), ...rules];
      }
      return rules.map((r) => (r.id === id ? touched({ ...r, ...v, ...(approve ? { status: "active" } : {}) }, approve ? "edited and approved" : "edited") : r));
    }, approve ? (cx) => onDecided(id, "approved", cx) : null, approve ? null : () => [made], refill);
  }

  setStatus(space, cx, id, status, what, onDecided) {
    this.save(space, cx, (rules) => rules.map((r) => (r.id === id ? touched({ ...r, status }, what) : r)), onDecided ? (cx) => onDecided(id, what, cx) : null, onDecided ? null : [id]);
  }

  // These buttons stop the press (so it never reaches the panel's root), so each one but the armed
  // Delete and its Cancel (keepArm) drops the arm itself.
  button(t, id, label, onClick, tone, keepArm) {
    return div().id(id).flex_none().px(8).h(24).flex().items_center().rounded(6).border(1).border_color(t.border).text_size(11.5)
      .text_color(tone ?? t.foreground).cursor_pointer().hover((s) => s.bg(t.hover))
      .on_mouse_down("left", (_e, cx) => { cx.stop_propagation(); if (!keepArm) this.drop(cx); })
      .on_click((e, cx) => { if (!keepArm) this.drop(cx); onClick(e, cx); }).child(label);
  }

  // Drops an armed Delete: on the press of a control that stops it (and on its click, for a click alone).
  drop(cx) {
    if (this.armed) { this.armed = null; cx.notify(); }
  }

  chip(t, text, color) {
    return div().flex_none().px(6).h(18).flex().items_center().rounded(5).bg(color + "26").text_size(10.5).font_semibold().text_color(color).child(text);
  }

  formView(t, space, onDecided) {
    const f = this.form;
    return v_flex().id("rule-form").flex_none().p(10).gap(6).rounded(7).border(1).border_color(t.accent).bg(t.surface)
      .child(div().text_size(12).font_semibold().child(f.id ? (f.approve ? `Edit, then approve ${f.id}` : `Edit ${f.id}`) : "New rule"))
      .when(Boolean(f.id), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(`Id: ${f.id} (can't be changed)`)))
      .children([...FIELDS.map(([key]) => key), ...(f.inputs.id ? ["id"] : [])].map((key) => (RULE_GROW[key] ? Textarea.new(f.inputs[key]).w_full().py(6) : Input.new(f.inputs[key]).h(30)).px(8).rounded(6).border_1().border_color(t.input).bg(t.background).text_size(12).text_color(t.foreground)))
      .child(h_flex().gap(6)
        .child(this.button(t, "rule-save", f.approve ? "Save and approve" : f.id ? "Save" : "Add rule", (_e, cx) => this.submit(space, cx, onDecided)))
        .child(this.button(t, "rule-cancel", "Cancel", (_e, cx) => { this.closeForm(); cx.notify(); }, t.muted)));
  }

  // An open rule's text or why: as rows when it holds a line break (the person's own lines), else one row.
  lines(t, selId, text, color) {
    return text.includes("\n") && this.blocks ? this.blocks(t, text, selId, color) : div().text_color(color).child(sel(selId, text));
  }

  // A rule as plain text lines (its Copy, t-026): what its open row shows.
  ruleText(rule) {
    return [
      `${rule.title ?? rule.id} · ${rule.status} · ${rule.appliesTo ?? "all"}`,
      String(rule.text ?? ""),
      ...(rule.why ? [`Why: ${rule.why}`] : []),
      ...(rule.needsAttention ? [`The Project Agent can't follow this: ${rule.needsAttention}`] : []),
      `${rule.id} · from ${rule.source ?? "?"} · order ${rule.order ?? 0} · ${(rule.history ?? []).length} changes`,
    ].join("\n");
  }

  row(t, space, rule, onDecided, movable) {
    const armed = this.armedRule(space.id) === rule.id;
    const open = this.open.has(rule.id), proposed = rule.status === "proposed", on = rule.status === "active";
    const tone = { proposed: t.blocked, active: t.done, off: t.dim, declined: t.dim }[rule.status];
    return v_flex().id(`rule-${rule.id}`).flex_none().rounded(7).border(1).border_color(proposed ? t.input : t.border).bg(t.surface)
      .when(this.pressed === rule.id, (el) => el.opacity(0.5))
      .when(movable, (el) => el.on_mouse_up("left", (_e, cx) => {
        const from = this.pressed; this.pressed = null;
        if (from && from !== rule.id) this.save(space, cx, (rules) => reorder(rules, from, rule.id), null, [from]); else cx.notify();
      }))
      .child(h_flex().id(`rule-head-${rule.id}`).h(32).px(8).gap(7).items_center().cursor_pointer().hover((s) => s.bg(t.hover))
        .on_click((_e, cx) => { open ? this.open.delete(rule.id) : this.open.add(rule.id); this.armed = null; cx.notify(); })
        .when(movable, (el) => el.child(div().id(`rule-grip-${rule.id}`).flex_none().w(14).text_size(11).text_color(t.dim).tooltip("Drag onto another rule to place this one above it")
          .on_mouse_down("left", (_e, cx) => { cx.stop_propagation(); this.pressed = rule.id; this.armed = null; cx.notify(); }).child("⋮⋮")))
        .child(div().flex_none().text_size(11).text_color(t.dim).child(open ? "▾" : "▸"))
        .child(div().flex_1().min_w(0).truncate().text_size(12.5).text_color(rule.status === "off" || rule.status === "declined" ? t.muted : t.foreground).child(String(rule.title ?? rule.id)))
        .when(Boolean(rule.needsAttention), (el) => el.child(this.chip(t, "needs attention", t.blocked)))
        .child(div().flex_none().text_size(10.5).text_color(t.dim).child(String(rule.appliesTo ?? "all")))
        .when(on || rule.status === "off", (el) => el.child(div().id(`rule-toggle-${rule.id}`).flex_none().px(7).h(20).flex().items_center().rounded(10).text_size(10.5).font_semibold().cursor_pointer()
          .bg(on ? t.done + "33" : t.raised).text_color(on ? t.done : t.dim).on_mouse_down("left", (_e, cx) => { cx.stop_propagation(); this.drop(cx); })
          .on_click((_e, cx) => { cx.stop_propagation(); this.armed = null; this.setStatus(space, cx, rule.id, on ? "off" : "active", on ? "turned off" : "turned on"); }).child(on ? "On" : "Off")))
        .when(!on && rule.status !== "off", (el) => el.child(this.chip(t, rule.status, tone))))
      .when(open, (el) => el.child(v_flex().px(10).pb(9).gap(6).text_size(12).text_color(t.muted)
        // Selectable (t-026): the open rule's text rows; never its head (it folds the rule).
        .child(this.lines(t, `sel-rule-${rule.id}`, String(rule.text ?? ""), t.foreground))
        .when(Boolean(rule.why), (e) => e.child(this.lines(t, `sel-rule-why-${rule.id}`, `Why: ${rule.why}`, t.muted)))
        .when(Boolean(rule.needsAttention), (e) => e.child(div().text_color(t.blocked).child(sel(`sel-rule-att-${rule.id}`, `The Project Agent can't follow this: ${rule.needsAttention}`))))
        .child(div().text_size(11).text_color(t.dim).child(sel(`sel-rule-meta-${rule.id}`, `${rule.id} · from ${rule.source ?? "?"} · order ${rule.order ?? 0} · ${(rule.history ?? []).length} changes`)))
        .child(h_flex().gap(6).flex_wrap()
          .child(this.copier.button(t, `rule-copy-${rule.id}`, () => this.ruleText(rule)))
          .when(proposed, (e) => e
            .child(this.button(t, `rule-approve-${rule.id}`, "Approve", (_e, cx) => this.setStatus(space, cx, rule.id, "active", "approved", onDecided)))
            .child(this.button(t, `rule-editapprove-${rule.id}`, "Edit, then approve", (_e, cx) => { this.edit(rule, true, null, space.id); cx.notify(); }))
            .child(this.button(t, `rule-decline-${rule.id}`, "Decline", (_e, cx) => this.setStatus(space, cx, rule.id, "declined", "declined", onDecided), t.muted)))
          .when(!proposed, (e) => e.child(this.button(t, `rule-edit-${rule.id}`, "Edit", (_e, cx) => { this.edit(rule, false, null, space.id); cx.notify(); })))
          // Two clicks on the same button (ARM_WAIT; Cancel, a press elsewhere, another view or space disarm).
          .child(this.button(t, `rule-delete-${rule.id}`, armed ? "Delete for good?" : "Delete", (_e, cx) => {
            // The arm is asked again at the click (t-028): one that ran out since this was drawn only arms again.
            if (this.armedRule(space.id) !== rule.id) { this.armed = arm(rule.id, space.id); cx.notify(); return; }
            this.armed = null;
            this.save(space, cx, (rules) => rules.filter((r) => r.id !== rule.id), null, [rule.id]);
          }, armed ? t.blocked : t.muted, true))
          .when(armed, (e) => e.child(this.button(t, `rule-delete-cancel-${rule.id}`, "Cancel", (_e, cx) => { this.armed = null; cx.notify(); }, t.muted, true))))));
  }

  render(t, space, onDecided) {
    const d = this.data;
    const note = (text, color) => div().px(4).py(4).text_size(12).text_color(color ?? t.dim).child(text);
    if (!d) return v_flex().p(8).child(note("Loading…")).child(this.allowView(t, space)).child(this.permissionsView(t, space));
    const proposed = d.rules.filter((r) => r.status === "proposed"), live = d.rules.filter((r) => r.status === "active" || r.status === "off"), declined = d.rules.filter((r) => r.status === "declined");
    if (this.revealing?.space === space.id) { // t-160: once, with this render's rows
      const id = this.revealing.id; this.revealing = null;
      if (declined.some((r) => r.id === id)) this.declined = true;
      const at = this.rowIndex(space, d, proposed, live, declined, id);
      if (at >= 0) this.scroll.scroll_to_item(at);
    }
    return v_flex().id("pa-rules").flex_1().min_h(0).p(8).gap(6).overflow_y_scrollbar().track_scroll(this.scroll)
      .on_mouse_up("left", (_e, cx) => { if (this.pressed) { this.pressed = null; cx.notify(); } })
      .when(Boolean(d.error), (el) => el.child(v_flex().p(10).gap(4).rounded(7).border(1).border_color(t.blocked).bg(t.surface)
        .child(div().text_size(12).text_color(t.blocked).child(d.error))
        .child(div().text_size(11.5).text_color(t.muted).child(`Fix it by hand; this view won't write over it. ${String(d.path).replace(home(), "~")}`))))
      .when(Boolean(this.error), (el) => el.child(note(this.error, t.blocked)))
      .when(Boolean(this.message), (el) => el.child(note(this.message, t.muted)))
      .when(!d.error, (el) => el
        .child(h_flex().gap(6).flex_wrap()
          .child(this.button(t, "rule-add", "+ Add rule", (_e, cx) => { this.edit(null, false, null, space.id); cx.notify(); }))
          .child(this.button(t, "rule-export", "Export", (_e, cx) => cx.spawn(async (cx) => {
            try { this.message = `Exported to ${(await exportRules(space, d.rules)).replace(home(), "~")}`; } catch (e) { this.error = String(e.message ?? e); }
            cx.notify();
          }), t.muted))
          .child(this.button(t, "rule-import", this.importPath ? "Import this file" : "Import…", (_e, cx) => {
            if (!this.importPath) { this.importPath = this.field({ placeholder: "Path to an exported rules file" }); cx.notify(); return; }
            const path = this.importPath.value().trim();
            if (!path) { this.importPath.release?.(); this.importPath = null; cx.notify(); return; }
            cx.spawn(async (cx) => {
              const added = [];
              try {
                this.message = `Imported ${await importRules(space, path, added)} new rules.`; this.importPath.release?.(); this.importPath = null;
                if (added.length) this.changed?.(space, added, cx);
                if (this.shows(space.id)) await this.load(space); // t-134 round 3: not into another space's view
              }
              catch (e) { this.error = String(e.message ?? e); }
              cx.notify();
            });
          }, t.muted)))
        .when(Boolean(this.importPath), (e) => e.child(Input.new(this.importPath).h(30).px(8).rounded(6).border_1().border_color(t.input).bg(t.background).text_size(12).text_color(t.foreground)))
        .when(this.form?.space === space.id, (e) => e.child(this.formView(t, space, onDecided))) // t-134: only the space it is for
        .when(proposed.length > 0, (e) => e.child(note(`Proposed by the Project Agent · ${proposed.length}`)).children(proposed.map((r) => this.row(t, space, r, onDecided, false))))
        .child(note(live.length ? "Your rules, highest precedence first" : "No rules yet."))
        .children(live.map((r) => this.row(t, space, r, onDecided, true)))
        .when(declined.length > 0, (e) => e.child(div().id("rules-declined").px(4).py(4).text_size(11.5).text_color(t.dim).cursor_pointer().hover((s) => s.text_color(t.foreground))
          .on_click((_e, cx) => { this.declined = !this.declined; cx.notify(); }).child(`${this.declined ? "▾" : "▸"} ${declined.length} declined (kept so they aren't proposed again)`)))
        .when(this.declined, (e) => e.children(declined.map((r) => this.row(t, space, r, onDecided, false)))))
      .child(this.allowView(t, space)).child(this.permissionsView(t, space));
  }
}

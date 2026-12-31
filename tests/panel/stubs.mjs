// Stand-ins for "herdr", "gpui-kit" and "gpui-base", for rendering mods/project-agent/main.js
// under Node (tests/panel/run.mjs). The "herdr" part is tests/keeper/stubs.mjs (copied next to
// this file as keeper-stubs.mjs) plus what the panel also uses:
//   __agents   agents()          __props   props()
// Elements are plain objects; render() returns a tree that run.mjs walks for its text and for
// the click handlers of elements with an id.
//   __layout      layout()            (default {}: the panel is not in it, so it counts as shown)
// A slow remote (t-012), on the same __now clock as __delay:
//   __remoteDelay  ms                every readTextFile and exec on another machine settles once __now has moved on by ms
//   __execHang     ["<machine>:<kind>"]  exec of that kind settles only once it leaves the list (kind: batch, evidence, stale, ls, or the command)
//   __batchFail    { "<machine>": { code, stdout } }  what the batched card read returns instead
//   __issued       [{ at, on, kind, path? }]  every readTextFile and exec, when it was called
//   __execOut      { "<machine>:<kind>": { code?, stdout } }  what an exec of that kind (evidence, stale) prints
//   __sleepHang    true: cx.sleep never settles (a read that ignores its 10 s limit)
//   __execFail     ["<machine>:<kind>"]  exec of that kind throws (a failed call)
//   __execFn       (command, args, on, options) => reply | undefined  a case's own answer for an exec (t-007b: the
//                  pa-push-main and pa-push-allow stand-ins; a reply may be a promise); recorded in __execs with its options
// The three listing scripts (`python3 -c <script> ...`, told apart by their marker: "# pa-cards" batch, "# pa-evidence"
// evidence, "# pa-archive" archive) are recorded in __issued with their kind (the evidence and archive ones with their
// path: the first argv word after the script). The batch (`<dir> <known>`) answers from __ls and __files: each listed name the card-name filter takes that
// has a file, in byte order, as "name\0key\0=\0" when <known> holds that key (fileKey of its text), else
// "name\0key\0+text\0". No __ls entry: exit 3 (no folder). The evidence listing answers __execOut, else nothing (an
// empty map). The archive (`<path> <known key>`) answers from __files (archiveReply) unless __execOut names it.
// cx / makeCx(): the keeper stubs' spawn (flush() awaits it) plus sleep(ms) on the __now clock and a timer that
// records every(ms, fn) in __timers ([{ ms, fn }]) and after(ms, fn) in __afters, so a case can fire them;
// write_to_clipboard(text) appends text to __clipboard (t-026); notify() counts into __notifies (t-028).
// t-053 (each opt-in; unset, the stubs behave as before):
//   __pool     { limit?: 1024, full?: bool }  the runtime's host-task pool: a slot per pending spawn, sleep, after, live
//              every, readTextFile, exec, hc and watchFolder; past `limit` (or while `full`) the call throws the runtime's
//              RangeError synchronously. The stubs fill in live, peak, kinds { kind: live }, refused, refusedKinds.
//   __watchers []                      each watchFolder call pushes { path, resolve }; resolve(paths) ends it (a batch);
//              its cancel() resolves []. Unset: a watch never ends (as before).
//   __hangOn   ["<machine>"]           every readTextFile and exec there waits until the machine leaves the list, then
//              answers as usual (a hung machine that comes back)
//   __delayOn  { "<machine>": ms }    every readTextFile and exec there settles once __now has moved on by ms
//   __als      an AsyncLocalStorage   props() answers its store's `props` (several copies, each its own props)
//   __cardReads { live, peak }         pending readTextFile calls under decisions/ (always kept)
export * from "./keeper-stubs.mjs";
import { readTextFile as baseRead, exec as baseExec, cx as baseCx, hc as baseHc } from "./keeper-stubs.mjs";
const g = globalThis;

const waitFor = async (ms) => {
  const until = g.__now + ms, gen = g.__gen;
  while (g.__now < until) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); }
};
export const execKind = (command, args = []) => {
  const script = String(args[1] ?? "");
  if (command === "python3" && args[0] === "-c") return /# pa-cards\b/.test(script) ? "batch" : /# pa-evidence\b/.test(script) ? "evidence" : /# pa-archive\b/.test(script) ? "archive" : "python3";
  if (command !== "sh") return command === "ls" ? "ls" : command;
  return /session\.log/.test(script) ? "stale" : "sh";
};
// The key the stubs give a file: derived from its text, so the same text keeps its key and any change makes a new one.
export const fileKey = (text) => { let h = 2166136261; for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619) >>> 0; return `1:${h}:0:0:${text.length}`; };
// __draining: set between cases; every call fails at once, so work left over from a case ends there.
const drained = () => { if (g.__draining) throw new Error("an old world"); };
// t-053: the pool. hold(kind) takes a slot (or throws the runtime's RangeError) and returns its release.
const LIMIT_TEXT = (kind) => (["read", "exec", "hc", "watch"].includes(kind) ? "a HostModule's async function exceeded the per-runtime outstanding host task limit of 1024"
  : `cx.${kind === "spawn" ? "spawn(fn)" : kind === "sleep" ? "sleep(ms)" : `timer.${kind}(ms, fn)`} exceeded the per-runtime outstanding host task limit of 1024`);
export function hold(kind) {
  const P = g.__pool;
  if (!P) return () => {};
  P.live ??= 0; P.peak ??= 0; P.kinds ??= {};
  if (P.full || P.live >= (P.limit ?? 1024)) {
    P.refused = (P.refused ?? 0) + 1; (P.refusedKinds ??= {})[kind] = (P.refusedKinds[kind] ?? 0) + 1;
    throw new RangeError(LIMIT_TEXT(kind));
  }
  P.live += 1; P.kinds[kind] = (P.kinds[kind] ?? 0) + 1; P.peak = Math.max(P.peak, P.live);
  let done = false;
  return () => { if (!done) { done = true; P.live -= 1; P.kinds[kind] -= 1; } };
}
const pooled = (kind, f) => (...a) => {
  const end = hold(kind);
  let p;
  try { p = f(...a); } catch (e) { end(); throw e; }
  Promise.resolve(p).then(end, end);
  return p;
};
// A machine in __hangOn: wait until it leaves the list (an old world: fail). One in __delayOn: its delay.
const waits = (on) => Boolean(on && ((g.__hangOn ?? []).includes(on) || (g.__delayOn ?? {})[on]));
async function machineWait(on) {
  const gen = g.__gen;
  while ((g.__hangOn ?? []).includes(on)) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); }
  const ms = (g.__delayOn ?? {})[on];
  if (ms) await waitFor(ms);
}
export const readTextFile = pooled("read", async (path, options = {}) => {
  drained();
  const on = options?.on ?? null, card = String(path).includes("/decisions/");
  (g.__issued ??= []).push({ at: g.__now, on, kind: "read", path });
  const C = (g.__cardReads ??= { live: 0, peak: 0 });
  if (!card) {
    if (waits(on)) await machineWait(on);
    if (on && g.__remoteDelay && !(g.__offline ?? []).includes(on)) await waitFor(g.__remoteDelay);
    return baseRead(path, options);
  }
  C.live += 1; C.peak = Math.max(C.peak, C.live);
  try {
    if (waits(on)) await machineWait(on);
    if (on && g.__remoteDelay && !(g.__offline ?? []).includes(on)) await waitFor(g.__remoteDelay);
    return await baseRead(path, options);
  } finally { C.live -= 1; }
});
export const exec = pooled("exec", async (command, args = [], options = {}) => {
  drained();
  const on = options?.on ?? null, kind = execKind(command, args);
  if (kind !== "python3") (g.__issued ??= []).push({ at: g.__now, on, kind, ...(kind === "evidence" || kind === "archive" ? { path: args[2] } : {}) });
  if (waits(on)) await machineWait(on);
  if ((g.__execFail ?? []).includes(`${on ?? ""}:${kind}`)) throw new Error("exec failed");
  if ((g.__execHang ?? []).includes(`${on ?? ""}:${kind}`)) { // settles only once the case takes it off the list (t-053), then as usual
    (g.__execs ??= []).push([command, args, on]);
    const gen = g.__gen;
    while ((g.__execHang ?? []).includes(`${on ?? ""}:${kind}`)) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); }
  }
  if (on && g.__remoteDelay && !(g.__offline ?? []).includes(on)) await waitFor(g.__remoteDelay);
  const own = g.__execFn ? g.__execFn(command, args, on, options) : undefined;
  if (own !== undefined) { (g.__execs ??= []).push([command, args, on, options]); return own; }
  const canned = (g.__execOut ?? {})[`${on ?? ""}:${kind}`];
  if (canned && kind !== "batch") { if ((g.__offline ?? []).includes(on)) throw new Error(`machine ${on} is unreachable`); return { code: 0, stderr: "", ...canned }; }
  if (kind === "archive") return archiveReply(on, args[2], args[3]);
  if (kind !== "batch") return baseExec(command, args, options);
  if ((g.__offline ?? []).includes(on)) throw new Error(`machine ${on} is unreachable`);
  (g.__execs ??= []).push([command, args, on]);
  const forced = (g.__batchFail ?? {})[on ?? ""];
  if (forced) return { code: forced.code ?? 1, stdout: forced.stdout ?? "", stderr: forced.stderr ?? "" };
  const dir = args[2], names = (g.__ls ?? {})[`${on ?? ""}:${dir}`];
  if (!names) return { code: 3, stdout: "", stderr: "" };
  const known = new Map(String(args[3] ?? "").split("\n").filter(Boolean).map((l) => [l.slice(0, l.indexOf(":")), l.slice(l.indexOf(":") + 1)]));
  let out = "";
  for (const n of [...names].filter((n) => /^[A-Za-z0-9_.-]+\.json$/.test(n) && !n.startsWith(".")).sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)))) {
    const text = (g.__files ?? {})[`${on ?? ""}:${dir}/${n}`];
    if (text === undefined || text === null) continue; // gone between the listing and the read
    const k = fileKey(text);
    out += known.get(n) === k ? `${n}\0${k}\0=\0` : `${n}\0${k}\0+${text}\0`;
  }
  return { code: 0, stdout: out, stderr: "" };
});
// The archive script from __files: "none", "same", "invalid <key>", or "ok <key> 0" and the compact JSON. A path in
// __fail fails the run (exit 1); one in __hang answers once it leaves the list.
async function archiveReply(on, path, known) {
  const at = `${on ?? ""}:${path}`;
  if ((g.__offline ?? []).includes(on)) throw new Error(`machine ${on} is unreachable`);
  const gen = g.__gen;
  while ((g.__hang ?? []).includes(at)) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); }
  if ((g.__fail ?? []).includes(at)) return { code: 1, stdout: "", stderr: "read failed" };
  const text = (g.__files ?? {})[at];
  if (text === undefined || text === null) return { code: 0, stdout: "none\n", stderr: "" };
  const k = fileKey(text);
  if (k === known) return { code: 0, stdout: "same\n", stderr: "" };
  let value;
  try { value = JSON.parse(text); } catch { return { code: 0, stdout: `invalid ${k}\n`, stderr: "" }; }
  return { code: 0, stdout: `ok ${k} 0\n${JSON.stringify(value)}`, stderr: "" };
}
// makeCx(): a cx for one world. Its spawns run only while that world lasts (__gen unchanged), so a
// view mounted by an earlier case cannot start work in a later one.
export function makeCx(extra = {}) {
  const gen = g.__gen;
  const c = {
    spawn(f) {
      if (gen !== undefined && g.__gen !== gen) return Promise.resolve();
      const end = hold("spawn"), p = baseCx.spawn(() => f(c));
      Promise.resolve(p).then(end, end);
      return p;
    },
    // sleep(0): one turn (t-053: the runtime's executor runs what is ready first), on the clock otherwise.
    sleep: (ms) => { const end = hold("sleep"); if (g.__sleepHang) return new Promise(() => {}); const p = ms ? waitFor(ms) : new Promise((r) => setTimeout(r, 1)); p.then(end, end); return p; },
    timer: {
      every(ms, fn) { if (gen === undefined || g.__gen === gen) { hold("every"); (g.__timers ??= []).push({ ms, fn, store: g.__als?.getStore() }); } },
      after(ms, fn) { if (gen === undefined || g.__gen === gen) { const end = hold("after"); (g.__afters ??= []).push({ ms, fn, end, store: g.__als?.getStore() }); } },
    },
    notify() { g.__notifies = (g.__notifies ?? 0) + 1; }, // counted (t-028 A4): a redraw asked for
    write_to_clipboard(text) { (g.__clipboard ??= []).push(text); },
    // t-142: a focus handle; focus() makes it the one focused handle (__focus), is_focused() answers for it.
    focus_handle() { const h = { focus() { g.__focus = h; }, is_focused: () => g.__focus === h, release: () => true }; return h; },
    ...extra,
  };
  return c;
}
export const cx = makeCx();

export const agents = () => g.__agents ?? [];
export const props = () => g.__als?.getStore()?.props ?? g.__props ?? {};
// __themeNames (t-142): each color is "#<its name>" (so a case can tell t.working from t.blocked); an unknown status key
// (t[null]) is undefined, as in the app. Unset: every color is "#808080", as before.
export const theme = () => new Proxy({}, { get: (_t, k) => (!g.__themeNames ? "#808080" : typeof k !== "string" || k === "null" || k === "undefined" ? undefined : `#${k}`) });
export const window = () => ({ platform: g.__platform ?? "macos" }); // __platform (t-060): "linux" | "windows" for a case
export const layout = () => g.__layout ?? {};
// Never changes, unless a case keeps __watchers (t-053): then each call waits for a batch the case gives it.
// __watchRefuse n (t-116): the next n watchFolder calls throw the runtime's RangeError (a refused watch), counted in __watchRefused.
export const watchFolder = (path) => {
  if (g.__watchRefuse > 0) { g.__watchRefuse -= 1; g.__watchRefused = (g.__watchRefused ?? 0) + 1; throw new RangeError(LIMIT_TEXT("watch")); }
  const end = hold("watch");
  let resolve;
  const p = new Promise((r) => { resolve = r; });
  p.cancel = () => resolve([]);
  p.then(end, end);
  if (g.__watchers) g.__watchers.push({ path, resolve });
  return p;
};
export const closeOverlay = (o) => { (g.__closed ??= []).push(o); return null; };
export const pickFolder = async () => null;

// __hcHang ["<address>"]: an hc send to these is recorded and settles (code 0) only once the address leaves the list (t-028 D1: a hung send);
// if the address is in __hcFail by then, it settles refused (code 1; t-085: a send that fails after a change was made meanwhile).
export const hc = pooled("hc", (args = []) => {
  if (args[0] === "send" && (g.__hcHang ?? []).includes(args[1])) { // answers 0 only once the case takes the address off the list (t-053)
    (g.__hcs ??= []).push(args);
    const gen = g.__gen;
    return (async () => { while ((g.__hcHang ?? []).includes(args[1])) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); } return (g.__hcFail ?? []).includes(args[1]) ? { code: 1, stdout: "", stderr: "refused" } : { code: 0, stdout: "", stderr: "" }; })(); // t-085: in __hcFail too once let go: refused
  }
  return baseHc(args);
});

// ---- gpui-kit / gpui-base ----
class El {
  constructor(kind) { this.kind = kind; this.kids = []; this.key = null; this.click = null; }
  id(x) { this.key = x; return this; }
  on_click(fn) { this.click = fn; return this; }
  child(x) { if (x !== undefined && x !== null && x !== false) this.kids.push(x); return this; }
  children(list) { for (const x of list ?? []) this.child(x); return this; }
  when(cond, fn) { return cond ? fn(this) ?? this : this; }
}
// Any other builder method (styling, hover, scroll, ...) returns the element itself; its last
// arguments are kept in `style` (for example style.pl is [12] after .pl(12)).
const make = (kind) => new Proxy(new El(kind), {
  get(target, name, recv) {
    if (name in target) return Reflect.get(target, name, recv);
    if (typeof name === "symbol") return undefined;
    return (...args) => { (target.style ??= {})[name] = args; return recv; };
  },
});

export class View {}
export const div = () => make("div");
export const svg = () => make("svg");
export const image = () => make("image");
export const v_flex = () => make("v_flex");
export const h_flex = () => make("h_flex");
// on(event, fn) keeps the handler; fire(event) calls them as the host would, with a cx (t-028 A2: "focus").
export const InputState = { new: (o = {}) => {
  let v = o.value ?? ""; const on = {};
  return { value: () => v, set: (x) => { v = x; }, release() {}, on(event, fn) { (on[event] ??= []).push(fn); return true; },
    fire(event) { for (const fn of on[event] ?? []) fn({}, cx); }, handlers: (event) => (on[event] ?? []).length };
} };
export const Input = { new: () => make("input") };
// A multi-line field: an InputState's calls, and fire(event, payload) for a submit's modifiers ({ secondary: true });
// set_auto_grow / set_soft_wrap / set_rows are kept (grow, wrap, rows), release() counts its calls (released).
// Textarea.new keeps the state it draws (el.state), so a case can find the box on screen.
export const TextareaState = { new: (o = {}) => {
  let v = o.value ?? ""; const on = {};
  const s = { textarea: true, options: o, grow: null, wrap: null, rows: o.rows ?? null, released: 0,
    value: () => v, set: (x) => { v = x; }, set_value: (x) => { v = x; }, release() { s.released += 1; return true; },
    on(event, fn) { (on[event] ??= []).push(fn); return true; },
    fire(event, payload = {}) { for (const fn of on[event] ?? []) fn(payload, cx); }, handlers: (event) => (on[event] ?? []).length,
    set_auto_grow(min, max) { s.grow = [min, max]; }, set_soft_wrap(w) { s.wrap = w; }, set_rows(n) { s.rows = n; }, focus() {}, blur() {} };
  return s;
} };
export const Textarea = { new: (state) => { const el = make("textarea"); el.state = state; return el; } };
// t-160: a handle keeps the indexes it was asked to scroll to (calls), in order.
export const ScrollHandle = { new: () => { const calls = []; return { calls, scroll_to_item(i) { calls.push(i); } }; } };
// TextView (t-026): selectable text. Its html is kept, its text is the html without the one <span> and with
// & < > " decoded, and .selectable(v) is recorded as style.selectable. inspect() and findText() read its
// text as its wrapper's own: a row found by its text is still the styled div around it.
const unhtml = (h) => String(h).replace(/^<span>/, "").replace(/<\/span>$/, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
const textView = (id, html) => { const el = make("textview"); el.key = id; el.html = html; el.text = unhtml(html); return el; };
export const TextView = { html: textView, markdown: textView };

// Every element whose own children include the string `text`, depth first.
export function findText(root, text) {
  const found = [];
  const walk = (x) => {
    if (x === null || typeof x !== "object") return;
    if ((x.kids ?? []).some((k) => (typeof k !== "object" && String(k) === text) || (k?.kind === "textview" && k.text === text))) found.push(x);
    for (const k of x.kids ?? []) walk(k);
  };
  walk(root);
  return found;
}

// The rendered tree: its text (each element's strings, depth first) and its click targets.
export function inspect(root) {
  const text = [], clicks = {};
  const walk = (x) => {
    if (x === null || x === undefined) return;
    if (typeof x !== "object") { text.push(String(x)); return; }
    if (x.kind === "textview") text.push(x.text);
    if (x.key !== null && x.click) clicks[x.key] = x.click;
    for (const k of x.kids ?? []) walk(k);
  };
  walk(root);
  return { text: text.join(" | "), clicks };
}

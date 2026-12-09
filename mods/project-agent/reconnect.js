// The reconnect step (t-208 A): asks this Mac's core to dial a machine again now instead of at its next slow retry.
// Ticked every EVERY ms by the copy holding the timer lease (main.js), like the keeper. Each tick reads the core's
// machine list (`hc machine ls --json`). A machine that is not `temporary` and not `connected` is dialed with the core's
// `machine.connect` (its own BatchMode dial: it never prompts), and every non-temporary machine is dialed once after a
// wake (the gap since the previous tick > WAKE_GAP: the Mac slept). At most one call per machine per RATE; after
// FAILS failed calls in a row, one per BACKOFF; a success resets that.
// It never runs `hc machine login`, an ssh client or a sign-in tool, and never prompts: the call is one JSON-RPC line
// to `hc connect` (no hello needed), through `sh -c <SCRIPT> sh <json>`, the machine's name only inside the JSON.
// Each call is bounded (its exec timeout, the Host's limit, and this step's own clock) and keyed per machine.
// A machine seen `needs_login` for over LOGIN_NOTICE gets one notice (the default profile's `machineLoginNotice`, {0}
// the machine's name, else a plain default), not again until it was seen connected.
// `hc` not found on the app's PATH (the dial's sh exits 127 or says so; the list read cannot start it): one notice per
// episode (NO_HC), not again until a call found hc.
// Every call goes through host.js (counted, keyed, capped, the budget).

import { notify, home, machines } from "herdr";
import { run as hostRun, hcRun, read as hostRead, gaveUp } from "./host.js";

export const EVERY = 10000; // main.js ticks it this often
export const WAKE_GAP = 30000; // a gap between ticks longer than this: the Mac slept (or the app stalled): dial all
export const RATE = 30000; // at most one call per machine this often
export const FAILS = 5; // failed calls in a row, then
export const BACKOFF = 120000; // one call per machine this often
export const LOGIN_NOTICE = 120000; // needs_login this long: one notice
export const MAX_DIALS = 4; // calls started per tick (many machines: the rest on the next ticks)
export const DIAL_TIMEOUT = 20000; // the exec's own timeout (ms)
export const LIST_TIMEOUT = 10000;
const GRACE = 5000; // a call still unsettled this long after its timeout is given up here
export const DEFAULT_NOTICE = "{0} needs a login: log in to it again; Herdr reconnects by itself after";
// $1: one JSON-RPC request line. `hc connect` reads it, answers one line, and ends at the end of its input.
// `hc` from the user's PATH, as the mod's other tools (pa-task, pa-costs) are found.
export const SCRIPT = 'printf \'%s\\n\' "$1" | hc connect';
const PROFILE_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
export const NO_HC = "Herdr cannot reconnect {0}: hc not found on the app's PATH";
// A call that could not find hc: sh's 127, or a not-found text naming hc (not about a machine, not an unreachable core).
const HC_WORD = /(?:^|[^\w.-])hc\b(?![.-])/, NOT_FOUND = /not found|no such file|ENOENT|cannot (start|find)/i;
export const hcMissing = (r) => {
  if (r instanceof Error || typeof r === "string") { const t = String(r?.message ?? r); return HC_WORD.test(t) && NOT_FOUND.test(t) && !/\bmachine\b|unreachable/i.test(t); }
  if (!r || typeof r !== "object" || gaveUp(r)) return false;
  return r.code === 127 || (r.code !== 0 && hcMissing(String(r.stderr || r.stdout || "")));
};

// The request line for one machine (its name only as a JSON string).
export const request = (name) => JSON.stringify({ jsonrpc: "2.0", id: 1, method: "machine.connect", params: { machine: name } });

// The machines in `hc machine ls --json`'s output, or null when it is not that (unreadable, garbled).
export function parseList(stdout) {
  let v;
  try { v = JSON.parse(String(stdout ?? "")); } catch { return null; }
  if (!v || typeof v !== "object" || !Array.isArray(v.machines)) return null;
  return v.machines.filter((m) => m && typeof m === "object" && typeof m.name === "string" && m.name !== "" && typeof m.state === "string");
}

// A dial's answer line: the state it reports, or null (an error, no answer).
export function dialState(stdout) {
  for (const line of String(stdout ?? "").split("\n").reverse()) {
    if (!line.trim().startsWith("{")) continue;
    try { const v = JSON.parse(line); if (v && v.id === 1) return typeof v.result?.state === "string" ? v.result.state : null; } catch { /* not this line */ }
  }
  return null;
}

export class Reconnect {
  constructor(host) {
    this.host = host; // the copy's Host (host.js)
    this.last = null; // when the previous tick ran (null: none yet, or the lease was elsewhere)
    this.woke = false; // a wake not yet acted on (kept until a list was read)
    this.reading = false; // one list read at a time
    this.state = {}; // machine name -> { last, fails, inflight, since, loginAt, told, noHc }
    this.noHcList = false; // the list read could not find hc, and that was told (until a read works)
  }

  // This copy does not hold the lease: its next tick as the holder is not a wake.
  idle() { this.last = null; }

  tick(cx) {
    const now = Date.now();
    if (this.last !== null && now - this.last > WAKE_GAP) this.woke = true; // a negative gap (the clock went back): not a wake
    this.last = now;
    if (this.reading) return;
    this.reading = true;
    const ok = this.host.spawn(cx, async (c) => {
      try {
        let list = null;
        try {
          const r = await this.host.call(c, "reconnect:list", () => hcRun(["machine", "ls", "--json"], null), { limit: LIST_TIMEOUT + GRACE, what: "the machine list" });
          if (hcMissing(r)) this.listMissing();
          else if (!gaveUp(r) && r && r.code === 0) { list = parseList(r.stdout); this.noHcList = false; }
        } catch (e) { if (hcMissing(e)) this.listMissing(); /* else unreadable: nothing this tick */ }
        if (list) this.act(c, list, Date.now());
      } finally { this.reading = false; }
    }, { what: "the reconnect step" });
    if (!ok) this.reading = false;
  }

  act(cx, list, now) {
    const woke = this.woke;
    this.woke = false;
    const names = new Set(), due = [];
    for (const m of list) {
      if (m.temporary === true) continue;
      const name = m.name;
      names.add(name);
      const s = (this.state[name] ??= { last: null, fails: 0, inflight: false, since: 0, loginAt: null, told: false });
      if (m.state === "connected") { s.fails = 0; s.loginAt = null; s.told = false; }
      else if (m.state === "needs_login") {
        if (s.loginAt === null || now < s.loginAt) s.loginAt = now; // first read in this state (or the clock went back)
        if (!s.told && now - s.loginAt > LOGIN_NOTICE) { s.told = true; this.tell(cx, name); }
      } else s.loginAt = null;
      // A call given up by this step's own clock (its exec or the Host may still hold it): one failure.
      if (s.inflight && now - s.since > DIAL_TIMEOUT + GRACE) { s.inflight = false; s.fails += 1; s.gaveUp = true; }
      if (m.state === "connected" && !woke) continue;
      if (s.inflight || s.gaveUp && this.host.busy(`reconnect:${name}`)) continue; // never a second call beside a hung one
      s.gaveUp = false;
      if (s.last !== null && now < s.last) s.last = now; // the clock went back: wait again from now
      const wait = s.fails >= FAILS ? BACKOFF : RATE;
      if (s.last !== null && now - s.last < wait) continue;
      due.push([name, s]);
    }
    for (const name of Object.keys(this.state)) if (!names.has(name)) delete this.state[name];
    // Many machines: the ones never dialed first, then the longest waiting; MAX_DIALS per tick.
    due.sort((a, b) => (a[1].last ?? -Infinity) - (b[1].last ?? -Infinity));
    for (const [name, s] of due.slice(0, MAX_DIALS)) this.dial(cx, name, s, now);
  }

  dial(cx, name, s, now) {
    s.last = now; s.inflight = true; s.since = now;
    const ok = this.host.spawn(cx, async (c) => {
      let state = null, answered = false;
      try {
        const r = await this.host.call(c, `reconnect:${name}`, () => hostRun("sh", ["-c", SCRIPT, "sh", request(name)], { timeout: DIAL_TIMEOUT }, null), { limit: DIAL_TIMEOUT + GRACE, what: "the reconnect call" });
        if (gaveUp(r)) { answered = !r.busy && !r.skipped && !r.refused; } // a timeout counts; nothing started does not
        else { answered = true; state = r && r.code === 0 ? dialState(r.stdout) : null; }
        if (hcMissing(r)) this.dialMissing(s, name); else if (!gaveUp(r)) s.noHc = false; // hc found: a later miss is a new episode
      } catch (e) { answered = true; if (hcMissing(e)) this.dialMissing(s, name); }
      if (this.state[name] !== s || !s.inflight) return; // forgotten, or already counted as given up
      s.inflight = false;
      if (!answered) { s.last = null; return; } // nothing was started: try on a later tick
      if (state === "connected") s.fails = 0; else s.fails += 1;
    }, { what: "the reconnect call" });
    if (!ok) { s.inflight = false; s.last = null; }
  }

  // hc not found: one notice per episode. The list read names the app's remote machines (it has no list to name).
  dialMissing(s, name) { if (!s.noHc) { s.noHc = true; this.say(name, NO_HC.split("{0}").join(name)); } }
  listMissing() {
    if (this.noHcList) return;
    this.noHcList = true;
    let names = [];
    try { names = (machines() ?? []).map((m) => m?.name).filter((n) => typeof n === "string" && n !== ""); } catch { /* none known */ }
    const who = names.length ? names.join(", ") : "its machines";
    this.say(who, NO_HC.split("{0}").join(who));
  }
  say(name, body) { notify({ title: `${name} is not connected`, body, level: "warning" }); }

  // One notice: the default profile's text, else the plain one.
  tell(cx, name) {
    const say = (text) => notify({ title: `${name} is not connected`, body: text.split("{0}").join(name), level: "warning" });
    const ok = this.host.spawn(cx, async (c) => {
      let text = DEFAULT_NOTICE;
      try { text = (await this.notice(c)) ?? DEFAULT_NOTICE; } catch { /* the default */ }
      say(text);
    }, { what: "the login notice", background: false });
    if (!ok) say(DEFAULT_NOTICE);
  }

  async notice(cx) {
    const root = `${home()}/.config/herdr-pa`;
    const readJson = async (path) => {
      const t = await this.host.call(cx, `reconnect:read:${path}`, () => hostRead(path, {}, null), { limit: LIST_TIMEOUT, what: `the ${path.split("/").pop()} read` });
      if (gaveUp(t) || typeof t !== "string") return null;
      try { return JSON.parse(t); } catch { return null; }
    };
    const config = await readJson(`${root}/config.json`);
    const name = config?.defaultProfile;
    if (typeof name !== "string" || !PROFILE_NAME.test(name) || name.includes("..")) return null;
    const text = (await readJson(`${root}/profiles/${name}/profile.json`))?.machineLoginNotice;
    return typeof text === "string" && text.includes("{0}") && text.length <= 300 ? text : null;
  }
}

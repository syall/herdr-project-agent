// Keeper harness (t-001, spec §4.2): runs mods/project-agent/keeper.js against stubbed Herdr
// data and checks what it does. Usage: node tests/keeper/run.mjs [case ...]
// Prints one line per case; exits non-zero when any case fails.
import fs from "fs";
import os from "os";
import path from "path";

const here = path.dirname(new URL(import.meta.url).pathname);
const src = path.join(here, "..", "..", "mods", "project-agent");
const dst = fs.mkdtempSync(path.join(os.tmpdir(), "t001-keeper-"));
fs.copyFileSync(path.join(here, "stubs.mjs"), path.join(dst, "stubs.mjs"));
for (const f of ["keeper.js", "store.js", "timer.js", "zone.js", "host.js", "reconnect.js"].filter((n) => fs.existsSync(path.join(src, n)))) fs.writeFileSync(path.join(dst, f), fs.readFileSync(path.join(src, f), "utf8").replace(/from "herdr"/g, 'from "./stubs.mjs"'));
const stubs = await import(path.join(dst, "stubs.mjs"));
const { Keeper } = await import(path.join(dst, "keeper.js"));
const { Host } = await import(path.join(dst, "host.js"));
const timer = await import(path.join(dst, "timer.js"));
const { cx, flush } = stubs;
// t-208: reconnect.js (R1-R3); when it is missing or does not load, every RC case fails by name.
const RCM = await import(path.join(dst, "reconnect.js")).catch((e) => ({ loadError: String(e?.message ?? e).split("\n")[0] }));
const g = globalThis;

const T0 = 1_800_000_000_000; // ms
const S = "sp1";
const ARGV = (space = S) => ["pa-session", "--space", space, "--project", "/proj", "--profile", "test", "--name", "proj"];
const shell = { key: "zsh", name: "zsh", shell: true, agent: false };
const claude = { key: "claude", name: "Claude Code", shell: false, agent: true };
const launcher = { key: "program", name: "Python", shell: false, agent: false };

class Failed extends Error {}
const check = (ok, what) => { if (!ok) throw new Failed(what); };
const records = () => g.__shared["project-agent.tabs"] ?? {};
const runsOf = (...names) => g.__runs.filter(([n]) => names.includes(n));

// One space (local unless `machine`), its PA tab tb1 with pane p1 / terminal t1 running a shell
// that is still labelled as the space's PA, a record for it, agent.json, and a heartbeat.
function world({ machine = null, tabPresent = true, termLive = true, program = shell, status = null, config = "open", record = true, extraPanes = [], extraTerms = [],
  argv = ["pa-session"], title = "zsh", created = undefined, report = undefined, app = undefined, foreground = undefined } = {}) {
  const q = (id) => (machine ? `${machine}/${id}` : id);
  const tb = q("tb1"); // remote tab ids carry the machine prefix, like terminals and panes
  const dir = machine ? `.config/herdr-pa/spaces/${S}` : `/home/u/.config/herdr-pa/spaces/${S}`;
  const sid = machine ? `${machine}/${S}` : S;
  g.__now = T0; g.__gen = (g.__gen ?? 0) + 1; g.__delay = {};
  g.__runs = []; g.__notes = []; g.__reads = []; g.__writes = []; g.__overlays = []; g.__offline = [];
  g.__machines = [{ name: null, layout: "ready" }, ...(machine ? [{ name: machine, layout: "ready" }] : [])];
  const tabs = [...(tabPresent ? [{ id: tb, index: 1, name: "PA: proj", named: true }] : []), { id: q("tb9"), index: tabPresent ? 2 : 1, name: "2", named: false }];
  g.__spaces = [{ id: sid, name: "proj", machine, folder: "/proj", active: true, tabs }];
  g.__panes = [...(tabPresent && termLive ? [{ pane: q("p1"), terminal: q("t1"), tab: tb, title, status, program, app: app ?? null }] : []), ...extraPanes,
    { pane: q("p9"), terminal: q("t9"), tab: q("tb9"), title: "zsh", status: null, program: shell }];
  g.__terminals = [...(termLive ? [{ address: q("t1"), state: "live", argv, ...(created === undefined ? {} : { created_ms: created }), ...(report === undefined ? {} : { report }), ...(foreground === undefined ? {} : { foreground }), labels: { "herdr.pa": S, "herdr.pa.name": "proj", "herdr.pa.project": "/proj", "herdr.pa.profile": "test" }, status, program }] : []),
    ...extraTerms, { address: q("t9"), state: "live", argv: ["zsh"], labels: {}, status: null, program: shell }];
  g.__shared = { "project-agent.tabs": record ? { [tb]: { space: sid, project: "/proj", profile: "test", name: "proj", terminal: q("t1") } } : {} };
  g.__files = {}; g.__fail = []; g.__hang = []; g.__hangWrite = []; g.__writeCalls = [];
  g.__execs = []; g.__hcs = []; g.__execFn = undefined; g.__hcFn = undefined; // t-208
  const f = (name) => `${machine ?? ""}:${dir}/${name}`;
  if (config === "open") g.__files[f("agent.json")] = JSON.stringify({ space: S, project: "/proj", profile: "test", name: "proj", terminal: "t1" });
  if (config === "closed") g.__files[f("agent.json")] = JSON.stringify({ space: S, project: "/proj", profile: "test", name: "proj", closed: { at: "x", by: "person" } });
  g.__files[f("heartbeat")] = `${T0 / 1000 - 5} t1\n`;
  return { q, f, sid, dir, tb };
}

// Drives the keeper the way main.js does: a heartbeat/config read when the lease is taken and
// every 15 s, syncPA every 1.5 s, and every 250 ms while the keeper says it is busy.
async function start(host = null) {
  const k = new Keeper("me", host);
  k.readBeats(cx); await flush();
  return k;
}
async function sim(k, ms, each = () => {}) {
  for (let t = 0; t < ms; t += 250) {
    g.__now += 250;
    const at = g.__now - T0;
    if (at % 15000 === 0) { k.readBeats(cx); await flush(); }
    if (at % 1500 === 0 || k.busy?.()) { k.syncPA(cx); await flush(); each(); }
  }
}
const until = async (k, ms, cond, each) => { for (let t = 0; t < ms; t += 250) { if (cond()) return true; await sim(k, 250, each); } return cond(); };

const cases = {};

cases["K-1"] = async () => { // machine offline: nothing, record kept
  const w = world({ machine: "m" });
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  const before = JSON.stringify(records());
  const k = await start();
  await sim(k, 90000);
  check(g.__runs.length === 0, `no run calls (got ${JSON.stringify(g.__runs)})`);
  check(JSON.stringify(records()) === before, "record unchanged");
  void w;
};

cases["K-2"] = async () => { // agent.json not read yet: nothing, a read requested
  world({ tabPresent: false, termLive: false });
  const k = new Keeper("me");
  k.syncPA(cx); await flush();
  check(g.__runs.length === 0, `no run calls before agent.json is read (got ${JSON.stringify(g.__runs)})`);
  check(Boolean(records().tb1), "record kept");
  check(g.__reads.some((r) => r.endsWith("/agent.json")), "agent.json read requested");
};

cases["K-3"] = async () => { // no agent.json: no adoption, record dropped
  world({ config: "absent" });
  const k = await start();
  await sim(k, 60000);
  check(g.__runs.length === 0, `no run calls (got ${JSON.stringify(g.__runs)})`);
  check(!records().tb1, "record dropped");
  world({ config: "absent", record: false });
  const k2 = await start();
  await sim(k2, 6000);
  check(Object.keys(records()).length === 0 && g.__runs.length === 0, "labelled terminal not adopted, no rename/pin");
};

cases["K-4"] = async () => { // agent.json closed, tab gone: record dropped, no reopen
  world({ config: "closed", tabPresent: false, termLive: false });
  const k = await start();
  await sim(k, 90000);
  check(runsOf("tab.new", "pane.split").length === 0, `no tab.new / pane.split (got ${JSON.stringify(g.__runs)})`);
  check(!records().tb1, "record dropped");
};

cases["K-5"] = async () => { // healthy: only tab.move when not first
  const w = world({ program: claude, status: "idle" });
  g.__spaces[0].tabs[0].index = 2; g.__spaces[0].tabs[1].index = 1;
  const k = await start();
  let n = 0;
  await sim(k, 90000, () => { g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000)} t1\n`; n++; });
  check(g.__runs.length > 0 && g.__runs.every(([name, a]) => name === "tab.move" && a.id === "tb1" && a.index === 1), `only tab.move tb1 (got ${JSON.stringify(g.__runs.slice(0, 3))})`);
  check(Boolean(records().tb1), "record kept");
};

// A space closed in the app: its registry entry is marked closed (pa-space close here; another machine's: named in
// gui-closed.json for this machine's roster), once.
const forgets = () => (g.__execs ?? []).filter(([c, a]) => c === "pa-space" && a[0] === "close");
cases["KF-1"] = async () => { // a local space closed: one forget for its id, here; the other space untouched
  world();
  g.__spaces.push({ id: "sp2", name: "two", machine: null, folder: "/two", active: false, tabs: [{ id: "tb7", index: 1, name: "x", named: false }] });
  const k = new Keeper("me");
  k.syncPA(cx); await flush();
  check(forgets().length === 0, `nothing on the first tick (got ${JSON.stringify(forgets())})`);
  g.__spaces = g.__spaces.filter((s) => s.id !== "sp2");
  k.syncPA(cx); await flush();
  k.syncPA(cx); await flush();
  check(JSON.stringify(forgets()) === JSON.stringify([["pa-space", ["close", "sp2"], undefined]]), `one close of sp2, here (got ${JSON.stringify(forgets())})`);
};
cases["KF-2"] = async () => { // a remote space closed: named in gui-closed.json here, nothing run or written on m
  world({ machine: "m" });
  const k = new Keeper("me");
  k.syncPA(cx); await flush();
  g.__spaces = [];
  k.syncPA(cx); await flush(); await k.closing; await flush();
  check(forgets().length === 0, `nothing run (got ${JSON.stringify(forgets())})`);
  check((g.__execs ?? []).every(([, , on]) => !on), `nothing on m (got ${JSON.stringify(g.__execs)})`);
  const text = g.__files[":/home/u/.config/herdr-pa/gui-closed.json"];
  const list = JSON.parse(text ?? "{}").closed ?? [];
  check(list.length === 1 && list[0].id === S && list[0].at === g.__now, `gui-closed.json names ${S} (got ${text})`);
  check((g.__writes ?? []).every((w) => w.startsWith(":")), `only files here written (got ${JSON.stringify(g.__writes)})`);
};
cases["KF-3"] = async () => { // spaces that vanish because their machine went offline or this one is loading: no forget
  world({ machine: "m" });
  const k = new Keeper("me");
  k.syncPA(cx); await flush();
  g.__machines[1].layout = "unavailable"; g.__spaces = [];
  k.syncPA(cx); await flush();
  g.__machines[1].layout = "ready"; k.syncPA(cx); await flush();
  world();
  const k2 = new Keeper("me");
  k2.syncPA(cx); await flush();
  g.__machines[0].layout = "loading"; g.__spaces = [];
  k2.syncPA(cx); await flush();
  g.__machines[0].layout = "ready"; k2.syncPA(cx); await flush();
  check(forgets().length === 0, `no forget (got ${JSON.stringify(forgets())})`);
};

// gui-spaces.json: the app's spaces per machine, written here for this computer's Slack listener.
const GUI = ":/home/u/.config/herdr-pa/gui-spaces.json";
const guiList = () => JSON.parse(g.__files[GUI] ?? "null");
const guiWrites = () => (g.__writes ?? []).filter((w) => w === GUI).length;
const tick = async (k) => { k.syncPA(cx); await flush(); await k.listing; await flush(); };
cases["KG-1"] = async () => { // each ready machine's spaces by local id and name, at the instant read
  world({ machine: "m" });
  g.__spaces.push({ id: "sp2", name: "two", machine: null, folder: "/two", active: false, tabs: [] });
  const k = new Keeper("me");
  await tick(k);
  const v = guiList();
  check(v?.v === 1, `v 1 (got ${g.__files[GUI]})`);
  check(JSON.stringify(v.machines[""]) === JSON.stringify({ at: g.__now, spaces: [{ id: "sp2", name: "two" }] }), `this computer's (got ${JSON.stringify(v.machines[""])})`);
  check(JSON.stringify(v.machines.m) === JSON.stringify({ at: g.__now, spaces: [{ id: S, name: "proj" }] }), `m's by local id (got ${JSON.stringify(v.machines.m)})`);
};
cases["KG-2"] = async () => { // a machine not ready keeps its last entry; a machine gone is dropped
  world({ machine: "m" });
  const k = new Keeper("me");
  await tick(k);
  const at = g.__now;
  g.__now += 5000; g.__machines[1].layout = "unavailable"; g.__spaces = [];
  await tick(k);
  check(guiList().machines.m?.at === at && guiList().machines.m.spaces.length === 1, `m kept (got ${g.__files[GUI]})`);
  g.__machines = g.__machines.slice(0, 1);
  await tick(k);
  check(!("m" in guiList().machines) && "" in guiList().machines, `m dropped, this computer kept (got ${g.__files[GUI]})`);
};
cases["KG-3"] = async () => { // unchanged spaces: no write within the hour, one after it
  world();
  const k = new Keeper("me");
  await tick(k);
  const n = guiWrites();
  for (let i = 0; i < 5; i++) { g.__now += 60000; await tick(k); }
  check(guiWrites() === n, `no write within the hour (got ${guiWrites() - n})`);
  g.__now += 3600000; await tick(k);
  check(guiWrites() === n + 1 && guiList().machines[""].at === g.__now, `written after the hour (got ${guiWrites() - n})`);
  g.__spaces[0].name = "renamed"; await tick(k);
  check(guiWrites() === n + 2 && guiList().machines[""].spaces[0].name === "renamed", "written when a name changes");
};
cases["KG-4"] = async () => { // over 64 spaces or 16 machines: nothing written or changed
  world();
  for (let i = 0; i < 64; i++) g.__spaces.push({ id: `sx${i}`, name: `s${i}`, machine: null, folder: "/x", active: false, tabs: [] });
  g.__files[GUI] = "{\"v\": 1, \"machines\": {}}\n";
  const k = new Keeper("me");
  await tick(k);
  check(g.__files[GUI] === "{\"v\": 1, \"machines\": {}}\n" && guiWrites() === 0, `65 spaces: unchanged (got ${guiWrites()} writes)`);
  world();
  for (let i = 0; i < 16; i++) g.__machines.push({ name: `m${i}`, layout: "ready" });
  const k2 = new Keeper("me");
  await tick(k2);
  check(g.__files[GUI] === undefined, "17 machines: none written");
};
cases["KG-5"] = async () => { // a write that lost a race is tried again on the next tick
  world();
  g.__hangWrite = [GUI];
  const k = new Keeper("me");
  k.syncPA(cx); await flush();
  g.__files[GUI] = "{\"v\": 1, \"machines\": {}}\n"; // changed under it
  g.__hangWrite = [];
  await k.listing; await flush();
  check(g.__files[GUI] === "{\"v\": 1, \"machines\": {}}\n", "the stale write refused");
  await tick(k);
  check(guiList().machines[""]?.spaces?.[0]?.id === S, `written on the next tick (got ${g.__files[GUI]})`);
};

cases["K-sleep"] = async () => { // reads 5 min apart (the computer slept): never stale
  world();
  const k = new Keeper("me");
  for (let i = 0; i < 4; i++) { g.__now = T0 + i * 300000; k.readBeats(cx); await flush(); k.syncPA(cx); await flush(); }
  g.__now += 1500; k.syncPA(cx); await flush();
  check(runsOf("pane.split", "tab.new", "tab.close", "pane.close").length === 0, `no recovery (got ${JSON.stringify(g.__runs)})`);
};

// The in-place recovery: split beside the shell, adopt the new pane at once, close the shell's
// pane only once the new launcher is labelled and beating. Used by K-6, K-worker, K-remote.
async function recovery({ machine = null, worker = false } = {}) {
  const extraPanes = worker ? [{ pane: "p4", terminal: "t4", tab: "tb1", title: "worker", status: "working", program: claude }] : [];
  const extraTerms = worker ? [{ address: "t4", state: "live", argv: ["claude"], parent: "t1", labels: {}, status: "working", program: claude }] : [];
  const w = world({ machine, extraPanes, extraTerms });
  const keyKept = () => check(Boolean(records()[w.tb]) && Object.keys(records()).length === 1, `record ${w.tb} kept on every tick (got ${JSON.stringify(Object.keys(records()))})`);
  const k = await start();
  const began = g.__now;
  check(await until(k, 50000, () => runsOf("pane.split").length > 0, keyKept), `pane.split within 45 s (runs: ${JSON.stringify(g.__runs)})`);
  check(g.__now - began <= 45000, `detected within 45 s (took ${(g.__now - began) / 1000} s)`);
  const [, split] = runsOf("pane.split")[0];
  check(split.pane === w.q("p1") && split.direction === "right", `split p1 right (got ${JSON.stringify(split)})`);
  check(JSON.stringify(split.argv) === JSON.stringify(ARGV()), `argv pa-session --space ${S} … (got ${JSON.stringify(split.argv)})`);
  check(runsOf("tab.new", "tab.close").length === 0, "no tab.new / tab.close");
  if (machine) check(g.__reads.some((r) => r === `${machine}:${w.dir}/heartbeat`) && g.__reads.some((r) => r === `${machine}:${w.dir}/agent.json`), "remote reads use on: machine and relative paths");
  check(Boolean(records()[w.tb].recovering), "record.recovering set");
  // The new pane appears (not labelled yet).
  g.__panes.push({ pane: w.q("p2"), terminal: w.q("t2"), tab: w.tb, title: "pa-session", status: null, program: launcher });
  const t2 = { address: w.q("t2"), state: "live", argv: ARGV(), labels: {}, status: null, program: launcher };
  g.__terminals.push(t2);
  await sim(k, 250, keyKept);
  check(records()[w.tb].terminal === w.q("t2"), `record.terminal = new terminal on the next fast tick (got ${records()[w.tb].terminal})`);
  check(runsOf("pane.close").length === 0, "old pane not closed before the new launcher beats");
  // It labels itself and beats.
  t2.labels = { "herdr.pa": S, "herdr.pa.name": "proj", "herdr.pa.project": "/proj", "herdr.pa.profile": "test" };
  t2.program = claude; t2.status = "idle";
  g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000)} t2\n`;
  check(await until(k, 15000, () => runsOf("pane.close").length > 0, keyKept), "old pane closed after the new launcher beats");
  const closes = runsOf("pane.close");
  check(closes.length === 1 && closes[0][1].pane === w.q("p1"), `pane.close only the old PA pane (got ${JSON.stringify(closes)})`);
  check(!records()[w.tb].recovering && records()[w.tb].terminal === w.q("t2"), "recovering cleared, record on the new terminal");
  check(g.__notes.some((n) => /restored/i.test(n.title ?? "")), "notice: Project Agent restored");
  // The old pane goes; nothing more happens (no second recovery, no adoption flip-flop).
  g.__panes = g.__panes.filter((p) => p.pane !== w.q("p1"));
  g.__terminals = g.__terminals.filter((t) => t.address !== w.q("t1"));
  const n = g.__runs.length;
  await sim(k, 90000, () => { keyKept(); g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000)} t2\n`; });
  check(g.__runs.slice(n).every(([name]) => name === "tab.move" || name === "terminal.pin"), `quiet afterwards (got ${JSON.stringify(g.__runs.slice(n))})`);
  check(records()[w.tb].terminal === w.q("t2"), "record stays on the new terminal");
  const lock = Object.entries(g.__files).find(([key]) => key.endsWith("/keeper.lock"));
  check(lock && lock[0] === `${machine ?? ""}:${w.dir}/keeper.lock` && JSON.parse(lock[1]).released === true, `keeper.lock taken and released (got ${JSON.stringify(lock)})`);
}
cases["K-6"] = () => recovery();
cases["K-worker"] = () => recovery({ worker: true });
cases["K-remote"] = () => recovery({ machine: "m" });

cases["K-6b"] = async () => { // the PA terminal finished; another pane remains in the tab
  const w = world({ termLive: false, extraPanes: [{ pane: "p3", terminal: "t3", tab: "tb1", title: "zsh", status: null, program: shell }],
    extraTerms: [{ address: "t3", state: "live", argv: ["zsh"], labels: {}, status: null, program: shell }] });
  const k = await start();
  check(await until(k, 20000, () => runsOf("pane.split").length > 0, () => check(Boolean(records().tb1), "record kept")), `pane.split (runs: ${JSON.stringify(g.__runs)})`);
  const [, split] = runsOf("pane.split")[0];
  check(split.pane === "p3" && JSON.stringify(split.argv) === JSON.stringify(ARGV()), `split the remaining pane with pa-session (got ${JSON.stringify(split)})`);
  check(runsOf("tab.new", "tab.close").length === 0, "no tab.new / tab.close");
  g.__panes.push({ pane: "p2", terminal: "t2", tab: "tb1", title: "", status: null, program: launcher });
  const t2 = { address: "t2", state: "live", argv: ARGV(), labels: {}, status: null, program: launcher };
  g.__terminals.push(t2);
  await sim(k, 250);
  check(records().tb1.terminal === "t2", "record.terminal = new terminal");
  t2.labels = { "herdr.pa": S };
  g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000)} t2\n`;
  await until(k, 15000, () => !records().tb1.recovering);
  check(!records().tb1.recovering, "recovery finished");
  check(runsOf("pane.close").length === 0, `no pane.close (p3 is not the PA's) (got ${JSON.stringify(runsOf("pane.close"))})`);
};

cases["K-7"] = async () => { // a hand-started agent in the PA tab, launcher gone: hands off, one notice
  world({ program: claude, status: "idle" });
  const k = await start();
  await sim(k, 120000);
  check(runsOf("pane.split", "pane.close", "tab.new", "tab.close").length === 0, `no pane.* / tab.* (got ${JSON.stringify(g.__runs)})`);
  check(g.__notes.length === 1, `one notice (got ${g.__notes.length}: ${JSON.stringify(g.__notes)})`);
  check(Boolean(records().tb1), "record kept");
};

cases["K-8"] = async () => { // the PA tab vanished: reopened, protected throughout
  const w = world({ tabPresent: false, termLive: false });
  const k = await start();
  check(await until(k, 10000, () => runsOf("tab.new").length > 0, () => check(Boolean(records().tb1), "old record kept until a new tab exists")), `tab.new (runs: ${JSON.stringify(g.__runs)})`);
  const [, made] = runsOf("tab.new")[0];
  check(made.space === w.sid && JSON.stringify(made.argv) === JSON.stringify(ARGV()), `tab.new with pa-session (got ${JSON.stringify(made)})`);
  await sim(k, 1000);
  check(Boolean(records().tb1), "old record kept while the new tab is not there yet");
  g.__spaces[0].tabs.push({ id: "tb2", index: 2, name: "PA: proj", named: true });
  g.__panes.push({ pane: "p2", terminal: "t2", tab: "tb2", title: "", status: null, program: launcher });
  g.__terminals.push({ address: "t2", state: "live", argv: ARGV(), labels: {}, status: null, program: launcher });
  await sim(k, 250);
  check(records().tb2?.terminal === "t2", `new tab recorded within one fast tick (got ${JSON.stringify(records())})`);
  check(!records().tb1, "old record removed once the new one exists");
  check(!Object.values(g.__files).some((t) => /"closed"/.test(t)), "no closed written");
  check(runsOf("tab.close", "pane.close").length === 0, "nothing closed");
};

cases["K-11"] = async () => { // the split never yields a pane: abort, back off, stop after 3
  world();
  const k = await start();
  check(await until(k, 50000, () => runsOf("pane.split").length === 1), "first pane.split");
  await sim(k, 31000, () => check(Boolean(records().tb1), "record kept"));
  check(!records().tb1.recovering, "recovering cleared after 30 s with no new pane");
  check(records().tb1.terminal === "t1", "record back on the old terminal");
  await sim(k, 600000, () => check(Boolean(records().tb1), "record kept"));
  const splits = runsOf("pane.split").length;
  check(splits === 3, `3 attempts in 10 min, no 4th (got ${splits})`);
  check(g.__notes.some((n) => /needs you/i.test(`${n.title} ${n.body}`)), "notice: needs you");
  check(runsOf("tab.new", "tab.close", "pane.close").length === 0, "nothing else touched");
};

cases["K-lock"] = async () => { // another Herdr client holds the lock
  const w = world();
  g.__files[`:${w.dir}/keeper.lock`] = JSON.stringify({ client: "other", at: new Date(T0 + 30000).toISOString(), tab: "tb1" });
  const k = await start();
  await sim(k, 45000);
  check(runsOf("pane.split").length === 0, `no action while another client's lock is fresh (got ${JSON.stringify(g.__runs)})`);
  // Lock written at T0+30 s; at T0+100 s it is 70 s old.
  check(await until(k, 60000, () => runsOf("pane.split").length > 0), "proceeds once the lock is older than 60 s");
  check(g.__now - (T0 + 30000) >= 60000, `not before the lock is 60 s old (at ${(g.__now - T0 - 30000) / 1000} s)`);
  check(JSON.parse(g.__files[`:${w.dir}/keeper.lock`]).client === "me", "lock taken over by this keeper");
};

// ---- review round (REVIEW.md I2, I3, M1-M4, N1; VERIFY.md test gaps) ----
const splits = () => runsOf("pane.split");
const waitSplit = (k, n, ms = 120000) => until(k, ms, () => splits().length >= n);
const newPane = (id, term) => { g.__panes.push({ pane: id, terminal: term.address, tab: "tb1", title: "", status: null, program: term.program }); g.__terminals.push(term); return term; };
const wrapped = (space = S) => ["/bin/sh", "-c", `pa-session --space ${space} --project /proj --profile test --name proj; exec "$shell" -li`];
const noteText = () => g.__notes.map((n) => `${n.title} | ${n.body}`);

cases["K-2b"] = async () => { // agent.json unreadable for many ticks: still nothing
  const w = world({ tabPresent: false, termLive: false });
  g.__fail = [w.f("agent.json")];
  const k = await start();
  await sim(k, 20000);
  check(g.__runs.length === 0, `no run calls over 20 s while agent.json cannot be read (got ${JSON.stringify(g.__runs)})`);
  check(Boolean(records().tb1), "record kept");
  check(g.__reads.filter((r) => r.endsWith("/agent.json")).length >= 2, "agent.json read retried");
  g.__fail = [];
  check(await until(k, 20000, () => runsOf("tab.new").length > 0), "acts once agent.json is read");
};

cases["K-rate"] = async () => { // at most one restore a minute per space
  world();
  const k = await start();
  check(await waitSplit(k, 1, 50000), "first split");
  const first = g.__now;
  const t = newPane("p2", { address: "t2", state: "live", argv: ARGV(), labels: {}, status: null, program: launcher });
  await sim(k, 500);
  t.state = "finished"; g.__panes = g.__panes.filter((p) => p.pane !== "p2");
  check(await waitSplit(k, 2, 120000), "second split");
  check(g.__now - first >= 60000, `second attempt not within a minute of the first (after ${(g.__now - first) / 1000} s)`);
};

cases["K-wait"] = async () => { // the new launcher shows an error and waits for Enter
  world();
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  const t2 = newPane("p2", { address: "t2", state: "live", argv: ARGV(), labels: { "herdr.pa.error": "project folder does not exist: /proj" }, status: null, program: launcher });
  await sim(k, 35000);
  check(records().tb1.terminal === "t2" && records().tb1.recovering?.waiting, `waiting on the new terminal (got ${JSON.stringify(records().tb1)})`);
  const notes = noteText().filter((n) => /project folder does not exist/.test(n));
  check(notes.length === 1, `one notice naming the error (got ${JSON.stringify(noteText())})`);
  check(!/tries again/i.test(notes[0]) && /Enter/.test(notes[0]), `notice says to press Enter, not that it retries (got ${notes[0]})`);
  await sim(k, 300000);
  check(splits().length === 1 && runsOf("pane.close").length === 0, `no other split or close while it waits (got ${JSON.stringify(g.__runs.filter(([n]) => n !== "tab.move"))})`);
  t2.labels = { "herdr.pa": S }; t2.program = claude;
  g.__files[`:/home/u/.config/herdr-pa/spaces/${S}/heartbeat`] = `${Math.floor(g.__now / 1000)} t2\n`;
  check(await until(k, 15000, () => runsOf("pane.close").length > 0), "completes once it runs");
  check(runsOf("pane.close")[0][1].pane === "p1", "closes the old pane");
};

cases["K-wait-labelled"] = async () => { // labelled and beating, but showing an error: not "restored"
  world();
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  const t2 = newPane("p2", { address: "t2", state: "live", argv: ARGV(), labels: { "herdr.pa": S, "herdr.pa.error": "profile command not found: claude" }, status: null, program: launcher });
  g.__files[`:/home/u/.config/herdr-pa/spaces/${S}/heartbeat`] = `${Math.floor(g.__now / 1000)} t2\n`;
  await sim(k, 40000);
  check(!g.__notes.some((n) => /restored/i.test(n.title ?? "")), `no "restored" while herdr.pa.error is set (got ${JSON.stringify(noteText())})`);
  check(runsOf("pane.close").length === 0, "old pane kept while the new one shows an error");
  delete t2.labels["herdr.pa.error"]; t2.program = claude;
  g.__files[`:/home/u/.config/herdr-pa/spaces/${S}/heartbeat`] = `${Math.floor(g.__now / 1000)} t2\n`;
  check(await until(k, 15000, () => runsOf("pane.close").length > 0), "completes when the error clears");
  check(g.__notes.some((n) => /restored/i.test(n.title ?? "")), "then: restored");
};

cases["K-noshell"] = async () => { // the new pane is a plain shell (old pa-session refused, or Ctrl-C): give up, close it, retry
  world();
  const k = await start();
  for (let i = 1; i <= 3; i++) {
    check(await waitSplit(k, i, 150000), `split ${i}`);
    newPane(`p2${i}`, { address: `t2${i}`, state: "live", argv: wrapped(), labels: {}, status: null, program: shell });
    const at = g.__now;
    await sim(k, 35000);
    check(runsOf("pane.close").length === i - 1, `attempt ${i}: a plain shell with no launcher signal is not closed after 35 s (a slow login shell, R2-M3)`);
    check(await until(k, 100000, () => runsOf("pane.close").length >= i), `attempt ${i}: its own plain-shell pane closed (runs ${JSON.stringify(g.__runs.filter(([n]) => n !== "tab.move"))})`);
    check(g.__now - at <= 125000, `attempt ${i}: given up within about 2 minutes (after ${(g.__now - at) / 1000} s)`);
    const close = runsOf("pane.close")[i - 1][1];
    check(close.pane === `p2${i}`, `closes only the pane it made (got ${JSON.stringify(close)})`);
    g.__panes = g.__panes.filter((p) => p.pane !== `p2${i}`); g.__terminals = g.__terminals.filter((t) => t.address !== `t2${i}`);
    check(records().tb1.terminal === "t1" && !records().tb1.recovering, "record back on the old terminal");
  }
  const failNotes = noteText().filter((n) => /not restored/i.test(n));
  check(failNotes.length === 2 && failNotes.every((n) => /plain shell/i.test(n) && /pa-sync/.test(n) && /again in a minute/i.test(n)), `failure notices say why and that it retries (got ${JSON.stringify(noteText())})`);
  check(noteText().some((n) => /needs you/i.test(n)), "third failure: needs you");
  await sim(k, 600000);
  check(splits().length === 3, `no 4th attempt (got ${splits().length})`);
  check(!runsOf("pane.close").some(([, a]) => a.pane === "p1"), "old PA pane never closed");
};

const restores = async (opts, what) => { world(opts); const k = await start(); check(await waitSplit(k, 1, 50000), `${what}: restored (runs ${JSON.stringify(g.__runs)}, notes ${JSON.stringify(noteText())})`); };
const leftAlone = async (opts, what) => {
  world(opts); const k = await start(); await sim(k, 90000);
  check(runsOf("pane.split", "pane.close", "tab.new", "tab.close").length === 0, `${what}: no pane.* / tab.* (got ${JSON.stringify(g.__runs)})`);
  check(g.__notes.length === 1, `${what}: one notice (got ${JSON.stringify(noteText())})`);
};
// R2-I1: restore only on positive evidence of an idle shell; any agent report, or a foreground that is not a shell, is left alone.
cases["K-kept-stale"] = () => leftAlone({ argv: ["/bin/zsh"], program: shell, status: "idle", title: "PA: proj" }, "kept shell with an agent status still set (it may be a live agent: R2-I1)");
cases["K-kept-prompt"] = () => restores({ argv: ["/bin/zsh"], program: shell, status: null, title: "PA: proj", foreground: { name: "zsh", argv: ["-zsh"] } }, "kept shell at its prompt (foreground zsh), dead agent's title");
cases["K-kept-argv"] = () => restores({ argv: ["/bin/zsh"], program: { key: "program", name: "zsh", shell: false, agent: false }, status: null, title: "PA: proj" }, "kept shell whose program table entry only names zsh, no status");
cases["K-wrapper"] = () => restores({ argv: wrapped(), program: shell, status: null, title: "PA: proj" }, "wrapper shell after pa-session exited");
cases["K-nvim-kept"] = () => leftAlone({ argv: ["/bin/zsh"], program: { key: "nvim", name: "Neovim", shell: false, agent: false }, status: null, title: "nvim agent.json" }, "nvim in a kept shell");
cases["K-make-kept"] = () => leftAlone({ argv: ["/bin/zsh"], program: { key: "program", name: "make", shell: false, agent: false }, status: null, title: "make" }, "make (an unlisted program) in a kept shell");
cases["K-idle-agent-kept"] = () => leftAlone({ argv: ["/bin/zsh"], program: shell, status: "done", report: { app: "claude-code", state: "done" }, app: "claude-code", title: "PA: proj" },
  "an idle agent in a kept shell (status done with app set, 'PA: ' title; terminal-shapes.md item 1), even if the program table says zsh");
// Each agent signal alone is enough (the shape is not known per field: terminal-shapes.md).
const leftAloneW = async (change, what) => {
  world({ argv: ["/bin/zsh"], program: shell, status: null, title: "PA: proj" });
  change(g.__terminals.find((t) => t.address === "t1"), g.__panes.find((p) => p.pane === "p1"));
  const k = await start(); await sim(k, 90000);
  check(runsOf("pane.split", "pane.close", "tab.new", "tab.close").length === 0, `${what}: no pane.* / tab.* (got ${JSON.stringify(g.__runs)})`);
};
cases["K-signal-status"] = () => leftAloneW((t) => { t.status = "done"; }, "terminal status only");
cases["K-signal-report"] = () => leftAloneW((t) => { t.report = { app: "claude-code", state: "done" }; }, "agent report only");
cases["K-signal-app"] = () => leftAloneW((t, p) => { p.app = "claude-code"; }, "pane app only");
cases["K-foreground-nvim"] = () => leftAlone({ argv: ["/bin/zsh"], program: shell, status: null, foreground: { name: "nvim", argv: ["nvim", "agent.json"] } }, "the program table says zsh but the foreground process is nvim");
cases["K-close-recheck"] = async () => { // the old pane is closed only if it is still an idle shell when the new launcher beats
  world({ argv: ["/bin/zsh"], program: shell, status: null });
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  const t2 = newPane("p2", { address: "t2", state: "live", argv: ARGV(), labels: {}, status: null, program: launcher });
  await sim(k, 250);
  const old = g.__terminals.find((t) => t.address === "t1");
  old.program = { key: "nvim", name: "Neovim", shell: false, agent: false }; // the person opened an editor in it meanwhile
  g.__panes.find((p) => p.pane === "p1").program = old.program;
  t2.labels = { "herdr.pa": S }; t2.program = claude;
  g.__files[`:/home/u/.config/herdr-pa/spaces/${S}/heartbeat`] = `${Math.floor(g.__now / 1000)} t2\n`;
  await sim(k, 15000);
  check(runsOf("pane.close").length === 0, `old pane not closed while something runs in it (got ${JSON.stringify(runsOf("pane.close"))})`);
  check(!records().tb1.recovering && records().tb1.terminal === "t2", "restore completed onto the new terminal");
  check(g.__notes.some((n) => /left open/i.test(`${n.title} ${n.body}`)), `notice that the old pane was left open (got ${JSON.stringify(noteText())})`);
};
cases["K-slow-start"] = async () => { // a slow start: shell (rc files) for 40 s, then the launcher says it is starting; never closed
  world();
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  const t2 = newPane("p2", { address: "t2", state: "live", argv: wrapped(), labels: {}, status: null, program: shell });
  await sim(k, 40000);
  t2.labels = { "herdr.pa.starting": S }; t2.program = launcher; // pa-session began (hc calls, lock, another launcher's heartbeat)
  await sim(k, 150000);
  check(runsOf("pane.close").length === 0 && splits().length === 1, `a launcher that said it is starting is not closed or replaced (got ${JSON.stringify(g.__runs.filter(([n]) => n !== "tab.move"))})`);
  t2.labels = { "herdr.pa": S }; t2.program = claude;
  g.__files[`:/home/u/.config/herdr-pa/spaces/${S}/heartbeat`] = `${Math.floor(g.__now / 1000)} t2\n`;
  check(await until(k, 15000, () => runsOf("pane.close").length > 0), "completes once it runs");
  check(runsOf("pane.close").every(([, a]) => a.pane === "p1"), "only the old pane closed");
};
cases["K-agent-in-kept"] = () => leftAlone({ argv: ["/bin/zsh"], program: { key: "claude", name: "Claude Code", shell: false, agent: true }, status: "idle", title: "PA: proj" }, "hand-started agent in a kept shell");
cases["K-agent-shell"] = () => leftAlone({ argv: ["/bin/zsh"], program: { key: "claude", name: "Claude Code", shell: true, agent: true }, status: null }, "program.shell true but program.agent true");
cases["K-shell-working"] = () => leftAlone({ argv: wrapped(), program: shell, status: "working" }, "program.shell true but an agent status of working");

cases["K-busy"] = async () => { // the fast tick stops when the machine goes away mid-restore
  world({ machine: "m" });
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  check(k.busy(), "busy during the restore");
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  await sim(k, 2000);
  check(!k.busy(), "not busy while its machine is offline");
};

cases["K-spacing"] = async () => { // heartbeat reads closer than 12 s do not count as comparisons
  const w = world({ created: T0 - 3600000 });
  const k = new Keeper("me");
  for (let t = 0; t < 20000; t += 250) {
    g.__now += 250;
    if (t % 1000 === 0) { k.readBeats(cx); await flush(); }
    k.syncPA(cx); await flush();
  }
  check(splits().length === 0, `no restore from reads 1 s apart within 20 s (got ${JSON.stringify(g.__runs)})`);
  check(await until(k, 45000, () => splits().length > 0), "restored with normal spacing");
  void w;
};

cases["K-8-offline"] = async () => { // a reopen waiting while its machine is offline: no failure, record kept
  const w = world({ machine: "m", tabPresent: false, termLive: false });
  const k = await start();
  check(await until(k, 10000, () => runsOf("tab.new").length > 0), "tab.new");
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  await sim(k, 60000);
  check(Boolean(records()[w.tb]), `old record kept while offline (got ${JSON.stringify(records())})`);
  check(!g.__notes.some((n) => /not restored|needs you/i.test(`${n.title} ${n.body}`)), `no failure while offline (got ${JSON.stringify(noteText())})`);
  g.__machines[1].layout = "ready"; g.__offline = [];
  g.__spaces[0].tabs.push({ id: "m/tb2", index: 2, name: "PA: proj", named: true });
  g.__panes.push({ pane: "m/p2", terminal: "m/t2", tab: "m/tb2", title: "", status: null, program: launcher });
  g.__terminals.push({ address: "m/t2", state: "live", argv: ARGV(), labels: {}, status: null, program: launcher });
  await sim(k, 2000);
  check(records()["m/tb2"]?.terminal === "m/t2" && !records()[w.tb], `new tab recorded once back (got ${JSON.stringify(records())})`);
};

cases["K-foreign-again"] = async () => { // a second "runs something else" episode is told again
  const w = world({ program: claude, status: "idle" });
  const k = await start();
  await sim(k, 60000);
  check(g.__notes.length === 1, "first notice");
  await sim(k, 30000, () => { g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000)} t1\n`; }); // its launcher beats again
  await sim(k, 60000);
  check(g.__notes.length === 2, `told again for the second episode (got ${g.__notes.length})`);
};

// VERIFY round 2 survivors: the fast-tick caps (N8b, N8d).
cases["K-cap-restore"] = async () => { // a launcher that says it is starting, forever: the 250 ms tick stops after ~2 min
  world();
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  newPane("p2", { address: "t2", state: "live", argv: ARGV(), labels: { "herdr.pa.starting": S }, status: null, program: launcher });
  await sim(k, 30000);
  check(k.busy(), "busy early in the restore");
  await sim(k, 100000);
  check(!k.busy() && Boolean(records().tb1.recovering), `not busy after the cap, restore still waiting (busy ${k.busy()})`);
  check(runsOf("pane.close").length === 0, "nothing closed");
};
cases["K-cap-lock"] = async () => { // a lock read that never settles: the fast tick stops, the take is retried
  const w = world();
  g.__hang = [`:${w.dir}/keeper.lock`];
  const k = await start();
  check(await until(k, 50000, () => k.busy()), "busy while taking the lock");
  const n = g.__reads.filter((r) => r.endsWith("/keeper.lock")).length;
  await sim(k, 12000);
  check(!k.busy(), "not busy 10 s into a lock take that never ends");
  await sim(k, 20000);
  check(g.__reads.filter((r) => r.endsWith("/keeper.lock")).length > n, "the lock take is retried");
  check(splits().length === 0, "no restore without the lock");
};

// Round 4: REVIEW round 3 (R3-M1, R3-M2) and VERIFY round 3 (G1).
cases["K-script-kept"] = () => leftAlone({ argv: ["/bin/bash"], program: { key: "shell", name: "bash", shell: true, agent: false }, status: null,
  foreground: { name: "bash", argv: ["bash", "./deploy.sh"] } }, "a shell script (bash ./deploy.sh) running in a kept shell");
cases["K-kept-prompt-flags"] = () => restores({ argv: ["/bin/zsh"], program: shell, status: null, foreground: { name: "zsh", argv: ["-zsh", "-l", "-i"] } }, "kept shell at its prompt, login/interactive flags only");
const deadLauncher = async (labels, what) => { // a launcher that said it began, then died: its terminal is an idle shell again
  world();
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  newPane("p2", { address: "t2", state: "live", argv: wrapped(), labels, status: null, program: shell });
  const at = g.__now;
  check(await until(k, 90000, () => runsOf("pane.close").length > 0), `${what}: given up (runs ${JSON.stringify(g.__runs.filter(([n]) => n !== "tab.move"))}, notes ${JSON.stringify(noteText())})`);
  check(g.__now - at >= 30000 && g.__now - at <= 45000, `${what}: after it has been an idle shell for 30 s (after ${(g.__now - at) / 1000} s)`);
  check(runsOf("pane.close")[0][1].pane === "p2", "closes only its own pane");
  check(records().tb1.terminal === "t1" && !records().tb1.recovering, "record back on the old terminal");
  const note = noteText().find((n) => /not restored/i.test(n)) ?? "";
  check(/stopped/i.test(note) && /again in a minute/i.test(note) && /pa-start/.test(note), `notice says what happened and what to do (got ${note})`);
  g.__panes = g.__panes.filter((p) => p.pane !== "p2"); g.__terminals = g.__terminals.filter((t) => t.address !== "t2");
  check(await waitSplit(k, 2, 120000), `${what}: retried`);
};
cases["K-starting-dead"] = () => deadLauncher({ "herdr.pa.starting": S }, "launcher died after 'starting'");
cases["K-labelled-dead"] = () => deadLauncher({ "herdr.pa": S }, "launcher died after labelling itself");
cases["K-g1"] = async () => { // the 2-minute give-up never closes a new pane that is not an idle shell
  world();
  const k = await start();
  check(await waitSplit(k, 1, 50000), "split");
  newPane("p2", { address: "t2", state: "live", argv: wrapped(), labels: {}, status: null, program: { key: "nvim", name: "Neovim", shell: false, agent: false } });
  check(await until(k, 140000, () => !records().tb1.recovering), "given up after about 2 minutes");
  check(runsOf("pane.close").length === 0, `the new pane is not closed when something runs in it (got ${JSON.stringify(runsOf("pane.close"))})`);
  check(noteText().some((n) => /left open/i.test(n)), `notice says it was left open (got ${JSON.stringify(noteText())})`);
};

// ---- t-003: Open Project Agent requests (shared "project-agent.openAgent"), record-less adoption, alive ----
const REQ = "project-agent.openAgent";
const request = (sid = S, at = g.__now) => { g.__shared[REQ] = { ...(g.__shared[REQ] ?? {}), [sid]: { at, by: "panel" } }; };
const requests = () => g.__shared[REQ] ?? {};
const tabNews = () => runsOf("tab.new");
const beating = (w, address = "t1") => () => { g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000)} ${address}\n`; };
const appear = (machine, tab, pane, term, labels = {}) => {
  const q = (id) => (machine ? `${machine}/${id}` : id);
  g.__spaces[0].tabs.push({ id: q(tab), index: g.__spaces[0].tabs.length + 1, name: "PA: proj", named: true });
  g.__panes.push({ pane: q(pane), terminal: q(term), tab: q(tab), title: "", status: null, program: launcher });
  g.__terminals.push({ address: q(term), state: "live", argv: ARGV(), labels, status: null, program: launcher });
};

async function openFromRequest({ machine = null } = {}) {
  const w = world({ machine, tabPresent: false, termLive: false, record: false });
  request(w.sid);
  const k = await start();
  check(await until(k, 10000, () => tabNews().length > 0), `tab.new after the request (runs ${JSON.stringify(g.__runs)}, reads ${JSON.stringify(g.__reads)})`);
  const [, made] = tabNews()[0];
  check(made.space === w.sid && made.folder === "/proj" && made.name === "PA: proj" && made.focus === true, `tab.new space/folder/name/focus (got ${JSON.stringify(made)})`);
  check(JSON.stringify(made.argv) === JSON.stringify(ARGV()), `argv is the keeper's own pa-session line (got ${JSON.stringify(made.argv)})`);
  check(Boolean(k.pending[w.sid]), "a pending entry for the space");
  check(!requests()[w.sid], `request removed once started (got ${JSON.stringify(requests())})`);
  return { w, k };
}

cases["K-open"] = async () => { await openFromRequest(); };

cases["K-open-norecord"] = async () => { // empty project-agent.tabs: the new tab is recorded on the first fast tick, before it labels
  const { k } = await openFromRequest();
  check(Object.keys(records()).length === 0, "no record before the tab appears");
  await sim(k, 500);
  appear(null, "tb2", "p2", "t2");
  await sim(k, 250);
  check(records().tb2?.terminal === "t2" && records().tb2.space === S && records().tb2.project === "/proj" && records().tb2.profile === "test" && records().tb2.name === "proj",
    `new tab recorded within one fast tick from the request's agent.json (got ${JSON.stringify(records())})`);
  check(!k.pending[S], "pending cleared");
  check(tabNews().length === 1 && runsOf("tab.close", "pane.close", "pane.split").length === 0, `nothing else run (got ${JSON.stringify(g.__runs)})`);
};

cases["K-open-remote"] = async () => { // qualified ids, agent.json read on the machine with a relative path
  const { w, k } = await openFromRequest({ machine: "m" });
  check(g.__reads.includes(`m:.config/herdr-pa/spaces/${S}/agent.json`), `agent.json read on m with a relative path (reads ${JSON.stringify(g.__reads)})`);
  appear("m", "tb2", "p2", "t2");
  await sim(k, 250);
  check(records()["m/tb2"]?.terminal === "m/t2" && records()["m/tb2"].space === w.sid, `remote tab recorded (got ${JSON.stringify(records())})`);
};

cases["K-open-offline"] = async () => { // the space's machine is offline: nothing, request kept (until it expires)
  const w = world({ machine: "m", tabPresent: false, termLive: false, record: false });
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  request(w.sid);
  const k = await start();
  await sim(k, 20000);
  check(tabNews().length === 0, `no tab.new while offline (got ${JSON.stringify(g.__runs)})`);
  check(Boolean(requests()[w.sid]), "request kept while offline");
  await sim(k, 15000);
  check(!requests()[w.sid], "request given up after 30 s");
  check(noteText().some((n) => /offline|not reachable|unreachable/i.test(n)), `a notice says the machine is offline (got ${JSON.stringify(noteText())})`);
  check(tabNews().length === 0, "still no tab.new");
};

const refused = async (w, k, what) => {
  request(w.sid);
  await sim(k, 6000, beating(w));
  check(tabNews().length === 0, `${what}: no tab.new (got ${JSON.stringify(tabNews())})`);
  check(!requests()[w.sid], `${what}: request removed (got ${JSON.stringify(requests())})`);
  check(noteText().some((n) => /already running/i.test(n)), `${what}: notice "already running" (got ${JSON.stringify(noteText())})`);
};

cases["K-open-alive"] = async () => { // a record whose launcher beats in its terminal: refused
  const w = world({ program: claude, status: "idle", created: T0 - 600000 });
  const k = await start();
  await sim(k, 3000, beating(w));
  await refused(w, k, "alive record");
};

cases["K-open-labelled"] = async () => { // no record, a live labelled terminal whose fresh heartbeat names it: refused
  const w = world({ program: claude, status: "idle", record: false, created: T0 - 600000 });
  const k = new Keeper("me");
  await refused(w, k, "labelled terminal");
};

cases["K-open-pending"] = async () => { // a Change-1 reopen (or an in-place restore) under way: no second tab
  const w = world({ tabPresent: false, termLive: false });
  const k = await start();
  check(await until(k, 10000, () => tabNews().length === 1), "the keeper's own reopen");
  request(w.sid);
  await sim(k, 5000);
  check(tabNews().length === 1, `no second tab.new (got ${JSON.stringify(tabNews())})`);
  check(!requests()[w.sid], "request removed");
  const w2 = world();
  const k2 = await start();
  check(await waitSplit(k2, 1, 50000), "an in-place restore starts");
  newPane("p2", { address: "t2", state: "live", argv: ARGV(), labels: {}, status: null, program: launcher });
  await sim(k2, 500);
  check(Boolean(records().tb1.recovering), "restoring");
  request(w2.sid);
  await sim(k2, 5000);
  check(tabNews().length === 0, `no tab.new during a restore (got ${JSON.stringify(tabNews())})`);
  check(!requests()[w2.sid], "request removed");
};

cases["K-open-lock"] = async () => { // another client holds keeper.lock: waits; after 30 s the request goes, with a notice
  const w = world({ tabPresent: false, termLive: false, record: false });
  g.__files[`:${w.dir}/keeper.lock`] = JSON.stringify({ client: "other", at: new Date(T0).toISOString(), tab: "tbX" });
  request(w.sid);
  const k = await start();
  await sim(k, 20000);
  check(tabNews().length === 0, `no tab.new while another client's lock is fresh (got ${JSON.stringify(g.__runs)})`);
  check(Boolean(requests()[w.sid]), "request still waiting");
  await sim(k, 15000);
  check(!requests()[w.sid], "request removed after 30 s");
  check(noteText().some((n) => /lock|another Herdr/i.test(n)), `notice names the lock (got ${JSON.stringify(noteText())})`);
  await sim(k, 60000);
  check(tabNews().length === 0, `nothing opened later (got ${JSON.stringify(tabNews())})`);
};

cases["K-open-absent"] = async () => { // no agent.json: request removed, nothing done
  const w = world({ config: "absent", tabPresent: false, termLive: false, record: false });
  request(w.sid);
  const k = await start();
  await sim(k, 5000);
  check(g.__runs.length === 0, `no run calls (got ${JSON.stringify(g.__runs)})`);
  check(!requests()[w.sid], "request removed");
};

cases["K-open-twice"] = async () => { // a second request right after the first: one tab
  const { w, k } = await openFromRequest();
  g.__now += 10; request(w.sid);
  await sim(k, 5000);
  check(tabNews().length === 1, `one tab.new (got ${JSON.stringify(tabNews())})`);
  check(!requests()[w.sid], "second request removed");
};

cases["K-open-stopped"] = async () => { // the keeper gave up restoring (3 failures): a request still opens a new tab
  world();
  const k = await start();
  check(await until(k, 700000, () => splits().length === 3 && k.stopped[S]), "stopped after 3 failed restores");
  request(S);
  check(await until(k, 10000, () => tabNews().length === 1), `tab.new after the request (runs ${JSON.stringify(g.__runs.filter(([n]) => n !== "tab.move").slice(-3))})`);
  appear(null, "tb2", "p2", "t2");
  await sim(k, 250);
  check(records().tb2?.terminal === "t2" && !records().tb1, `the new tab is the record now (got ${JSON.stringify(records())})`);
};

cases["K-reopen-unchanged"] = async () => { // option A: a vanished recorded tab is still reopened after 4 s, without a request
  const w = world({ tabPresent: false, termLive: false });
  const k = await start();
  const t0 = g.__now;
  check(await until(k, 10000, () => tabNews().length > 0), "tab.new");
  check(g.__now - t0 >= 4000, `not before 4 s (after ${(g.__now - t0) / 1000} s)`);
  check(JSON.stringify(tabNews()[0][1].argv) === JSON.stringify(ARGV()), "pa-session argv");
  check(!Object.values(g.__files).some((t) => /"closed"/.test(t)) && !g.__writes.some((x) => /agent\.json$/.test(x)), "agent.json not written");
  check(g.__shared["project-agent.features"] === undefined, "no project-agent.features");
  void w;
};

cases["K-alive"] = async () => { // alive: true only for a beating record terminal
  let w = world({ program: claude, status: "idle", created: T0 - 600000 });
  let k = await start();
  await sim(k, 20000, beating(w));
  check(records().tb1.alive === true, `alive when its launcher beats in it (got ${JSON.stringify(records().tb1)})`);
  await sim(k, 40000, beating(w, "t7"));
  check(!records().tb1.alive, `not alive when the heartbeat names another terminal (got ${JSON.stringify(records().tb1)})`);
  // During a restore: never alive.
  w = world({ created: T0 - 600000 });
  k = await start();
  let seen = false;
  await sim(k, 60000, () => { const r = records().tb1; if (r?.recovering) { seen = true; check(!r.alive, `not alive while recovering (got ${JSON.stringify(r)})`); } });
  check(seen, "a restore ran");
  // Offline: not alive.
  w = world({ machine: "m", program: claude, status: "idle", created: T0 - 600000 });
  g.__files[w.f("heartbeat")] = `${T0 / 1000 - 5} t1\n`;
  k = await start();
  await sim(k, 20000, beating(w));
  check(records()["m/tb1"].alive === true, `remote record alive (got ${JSON.stringify(records())})`);
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  await sim(k, 3000);
  check(!records()["m/tb1"].alive, `not alive while its machine is offline (got ${JSON.stringify(records())})`);
};

// ---- t-003 R9: passes only to a live launcher terminal (timer.js) ----
const isoAt = (ms) => new Date(ms).toISOString().replace(/\.\d+Z$/, "Z");
const SDIR = `/home/u/.config/herdr-pa/spaces/${S}`;
function timerWorld({ alive = true, schedule = { everyMinutes: 5, lastPass: isoAt(T0 - 600000), onlyWhileActive: false }, request = null, extraTerms = [], extraPanes = [], terminal = "t1" } = {}) {
  const w = world({ argv: ARGV(), program: shell, status: null, extraTerms, extraPanes });
  g.__hcs = []; g.__ls = {}; g.__hcFail = [];
  if (terminal !== "t1") g.__shared["project-agent.tabs"].tb1.terminal = terminal;
  if (alive) g.__shared["project-agent.tabs"].tb1.alive = true;
  g.__shared["project-agent.keeper"] = { id: "me", at: T0 }; // this copy's keeper has judged the records
  g.__files[`:${SDIR}/schedule.json`] = JSON.stringify(schedule);
  g.__files[`:${SDIR}/ledger.json`] = JSON.stringify({ tasks: [] });
  if (request) g.__files[`:${SDIR}/pass-request.json`] = JSON.stringify(request);
  return w;
}
const passes = () => g.__hcs.filter((a) => a[0] === "send");

cases["T-alive"] = async () => { // alive record, pass due: sent to the record's terminal
  timerWorld();
  await timer.tick("me");
  check(JSON.stringify(passes()) === JSON.stringify([["send", "t1", "scheduled pass"]]), `scheduled pass to t1 (got ${JSON.stringify(g.__hcs)})`);
};

cases["T-kept-shell"] = async () => { // a labelled kept shell, record not alive: no pass; new-card toasts still come
  timerWorld({ alive: false });
  g.__shared["project-agent.cards"] = { [SDIR]: [] };
  g.__ls[`:${SDIR}/decisions`] = ["d-1.json"];
  g.__files[`:${SDIR}/decisions/d-1.json`] = JSON.stringify({ id: "d-1", status: "open", question: "Which?", options: [{ label: "A" }] });
  await timer.tick("me");
  check(passes().length === 0, `nothing sent into the shell (got ${JSON.stringify(g.__hcs)})`);
  check(g.__notes.some((n) => /Decision needed/.test(n.title)), `card toast posted (got ${JSON.stringify(g.__notes)})`);
};

cases["T-two-labelled"] = async () => { // old and new terminal both labelled during a restore: only the alive record's
  timerWorld({ terminal: "t2", extraPanes: [{ pane: "p2", terminal: "t2", tab: "tb1", title: "", status: "idle", program: claude }],
    extraTerms: [{ address: "t2", state: "live", argv: ARGV(), labels: { "herdr.pa": S, "herdr.pa.name": "proj" }, status: "idle", program: claude }] });
  await timer.tick("me");
  check(JSON.stringify(passes()) === JSON.stringify([["send", "t2", "scheduled pass"]]), `one pass, to t2 (got ${JSON.stringify(g.__hcs)})`);
};

cases["T-manual"] = async () => { // a queued on-demand pass with no alive record: nothing sent, still pending
  timerWorld({ alive: false, request: { pending: true, retro: false, at: isoAt(T0), by: "pa-pass" } });
  await timer.tick("me");
  check(passes().length === 0, `nothing sent (got ${JSON.stringify(g.__hcs)})`);
  check(JSON.parse(g.__files[`:${SDIR}/pass-request.json`]).pending === true, "request still pending");
};

// ---- t-003 review round (REVIEW.md I1, M1-M4) ----
// After an Open replaced a record that was not running: for `ms`, the new tab stays the record,
// the old terminal t1 is never alive and never pinned, and no record points at it again.
async function staysNew(k, ms, what, each = () => {}) {
  const at = g.__now;
  await sim(k, ms, () => {
    each();
    const r = records();
    check(r.tb2?.terminal === "t2", `${what}: tb2 is the record at +${(g.__now - at) / 1000} s (got ${JSON.stringify(r)})`);
    check(!Object.values(r).some((x) => x.terminal === "t1"), `${what}: no record on the old terminal t1 at +${(g.__now - at) / 1000} s (got ${JSON.stringify(r)})`);
  });
  check(!runsOf("terminal.pin").some(([, a]) => a.terminal === "t1" && g.__runs.indexOf(runsOf("tab.new")[0]) < g.__runs.findIndex((x) => x[0] === "terminal.pin" && x[1].terminal === "t1")),
    `${what}: t1 not pinned after the Open (runs ${JSON.stringify(runsOf("terminal.pin"))})`);
}
const pinsAfterOpen = (address) => { const from = g.__runs.indexOf(tabNews()[0]); return g.__runs.slice(from).filter(([n, a]) => n === "terminal.pin" && a.terminal === address); };
const launcherBeats = (w) => () => { const t2 = g.__terminals.find((t) => t.address === "t2"); if (t2) { t2.labels = { "herdr.pa": S }; t2.program = claude; t2.status = "idle"; } g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000)} t2\n`; };

cases["K-open-retire-shell"] = async () => { // I1: Open over a stopped keeper's kept shell; the new launcher labels itself and beats
  const w = world();
  const k = await start();
  check(await until(k, 700000, () => splits().length === 3 && k.stopped[S]), "stopped after 3 failed restores");
  request(S);
  check(await until(k, 10000, () => tabNews().length === 1), "tab.new after the request");
  appear(null, "tb2", "p2", "t2");
  await sim(k, 250);
  await staysNew(k, 25000, "kept shell, launcher beats", launcherBeats(w));
  check(pinsAfterOpen("t1").length === 0, `t1 never pinned (got ${JSON.stringify(pinsAfterOpen("t1"))})`);
  check(records().tb2.alive === true, `the new launcher is alive at the end (got ${JSON.stringify(records())})`);
};

cases["K-open-retire-nolabel"] = async () => { // I1: the new launcher never labels itself (waits on an error, or refused)
  world();
  const k = await start();
  check(await until(k, 700000, () => splits().length === 3 && k.stopped[S]), "stopped after 3 failed restores");
  request(S);
  check(await until(k, 10000, () => tabNews().length === 1), "tab.new after the request");
  appear(null, "tb2", "p2", "t2");
  await sim(k, 250);
  await staysNew(k, 25000, "new launcher unlabelled");
  check(pinsAfterOpen("t1").length === 0, "t1 never pinned");
};

cases["K-open-retire-foreign"] = async () => { // I1: a hand-run agent with the stale label in the old tab, confirmed past in the panel
  const w = world({ program: claude, status: "idle", created: T0 - 600000 });
  const k = await start();
  check(await until(k, 90000, () => noteText().some((n) => /runs something else/.test(n))), "the old tab is judged foreign");
  request(S);
  check(await until(k, 10000, () => tabNews().length === 1), "tab.new after the request");
  appear(null, "tb2", "p2", "t2");
  await sim(k, 250);
  await staysNew(k, 25000, "hand-run agent with a stale label", launcherBeats(w));
  check(pinsAfterOpen("t1").length === 0, "t1 never pinned");
};

cases["K-alive-shell"] = async () => { // M1: a launcher that died leaves an idle shell: not alive from the first tick that shows it
  const w = world({ program: claude, status: "idle", created: T0 - 600000 });
  const k = await start();
  await sim(k, 20000, beating(w));
  check(records().tb1.alive === true, "alive while it runs");
  const t1 = g.__terminals.find((t) => t.address === "t1"), p1 = g.__panes.find((p) => p.pane === "p1");
  t1.program = shell; t1.status = null; p1.program = shell; p1.status = null;
  await sim(k, 1500);
  check(!records().tb1.alive, `not alive once its terminal is an idle shell (got ${JSON.stringify(records().tb1)})`);
};

cases["K-alive-old-beat"] = async () => { // M1: a heartbeat that names the terminal but is old is not "alive"
  const w = world({ program: claude, status: "idle", created: T0 - 600000 });
  g.__files[w.f("heartbeat")] = `${T0 / 1000 - 60} t1\n`;
  const k = await start();
  await sim(k, 3000);
  check(!records().tb1.alive, `not alive on a 60-s-old heartbeat (got ${JSON.stringify(records().tb1)})`);
};

cases["K-lock-leak"] = async () => { // M3: a lock that lands after its request was given up is released, not kept
  const w = world({ tabPresent: false, termLive: false, record: false });
  g.__delay[`:${w.dir}/keeper.lock`] = 35000;
  request(S);
  const k = await start();
  await sim(k, 33000);
  check(!requests()[S], "request given up after 30 s");
  check(tabNews().length === 0, "nothing opened");
  await sim(k, 10000);
  const text = g.__files[`:${w.dir}/keeper.lock`];
  check(!text || JSON.parse(text).released === true, `keeper.lock released once it landed (got ${text})`);
  check(k.locks[S]?.state !== "held", `the keeper does not think it holds the lock (got ${JSON.stringify(k.locks[S])})`);
};

cases["K-lock-stale-held"] = async () => { // M3: a lock this keeper took long ago and never refreshed is not "held" any more
  const w = world();
  const k = await start();
  k.locks[S] = { state: "held", text: JSON.stringify({ client: "me", at: new Date(T0).toISOString(), tab: null }), at: T0 };
  g.__files[`:${w.dir}/keeper.lock`] = JSON.stringify({ client: "other", at: new Date(T0 + 70000).toISOString(), tab: "tb1" });
  g.__now = T0 + 80000;
  check(k.lock(cx, g.__spaces[0], "tb1", g.__now) === false, "an unrefreshed held lock past its TTL is taken again, not trusted");
  await flush();
  check(k.locks[S]?.state === "busy", `another client's fresh lock wins (got ${JSON.stringify(k.locks[S])})`);
};

cases["K-open-starting"] = async () => { // M4: a second Open while the opened tab's launcher waits on an error: refused
  const { w, k } = await openFromRequest();
  appear(null, "tb2", "p2", "t2", { "herdr.pa.error": "project folder does not exist: /proj" });
  await sim(k, 60000);
  check(records().tb2?.terminal === "t2", `the new tab is recorded (got ${JSON.stringify(records())})`);
  request(w.sid);
  await sim(k, 5000);
  check(tabNews().length === 1, `no second tab (got ${JSON.stringify(tabNews())})`);
  check(!requests()[w.sid] && noteText().some((n) => /already opening|starting/i.test(n)), `refused with a notice (got ${JSON.stringify(noteText())})`);
};

cases["T-stale-keeper"] = async () => { // M2: an "alive" written by a keeper that is not this copy's: no pass until this keeper has judged
  timerWorld();
  g.__shared["project-agent.keeper"] = { id: "old-copy", at: T0 - 3600000 };
  await timer.tick("me");
  check(passes().length === 0, `nothing sent on a stale alive mark (got ${JSON.stringify(g.__hcs)})`);
};

// ---- t-003 verifier round (VERIFY.md §4 surviving mutations) ----
cases["K-open-labelled-norecord"] = async () => { // M1c: a labelled terminal with a fresh beat and no record (before any adoption): refused
  const w = world({ program: claude, status: "idle", record: false, created: T0 - 600000 });
  const k = new Keeper("me");
  k.config[S] = { state: "open", at: T0, info: { project: "/proj", profile: "test", name: "proj" } };
  k.hb[S] = `${T0 / 1000 - 2} t1\n`;
  request(S, T0 - 1000);
  k.openRequests(cx, {}, g.__spaces, g.__terminals, g.__panes, T0);
  check(tabNews().length === 0 && !requests()[S], `refused, request removed (runs ${JSON.stringify(g.__runs)}, requests ${JSON.stringify(requests())})`);
  check(noteText().some((n) => /already running/i.test(n)), "notice: already running");
  void w;
};

cases["K-alive-nolabel"] = async () => { // M5 (D4): a beating terminal that no longer carries the launcher's label is not alive
  const w = world({ program: claude, status: "idle", created: T0 - 600000 });
  const k = await start();
  await sim(k, 20000, beating(w));
  check(records().tb1.alive === true, "alive while labelled");
  delete g.__terminals.find((t) => t.address === "t1").labels["herdr.pa"];
  await sim(k, 1500, beating(w));
  check(!records().tb1.alive, `not alive without the label (got ${JSON.stringify(records().tb1)})`);
};

cases["K-drop-newer"] = async () => { // M9: the keeper deletes only the request it handled, not a newer one
  world();
  const k = new Keeper("me");
  request(S, T0 + 5);
  k.dropRequest(S, { at: T0, by: "panel" });
  check(requests()[S]?.at === T0 + 5, `newer request kept (got ${JSON.stringify(requests())})`);
  k.dropRequest(S, { at: T0 + 5, by: "panel" });
  check(!requests()[S], "the handled one is deleted");
};

cases["K-open-fresh-read"] = async () => { // M14 (D6): agent.json is read again for a request; its current profile is used
  const w = world({ tabPresent: false, termLive: false, record: false });
  const k = await start();
  k.config[S] = { state: "open", at: T0, info: { project: "/proj", profile: "test", name: "proj" } }; // read earlier, as "test"
  g.__files[w.f("agent.json")] = JSON.stringify({ space: S, project: "/proj2", profile: "other", name: "proj" });
  g.__now += 1000; request(S);
  check(await until(k, 10000, () => tabNews().length > 0), "tab.new");
  const argv = tabNews()[0][1].argv;
  check(argv.includes("other") && argv.includes("/proj2"), `argv from agent.json as it is now (got ${JSON.stringify(argv)})`);
};

// ---- t-003 review round 2 (REVIEW.md R2-I2, R2-M1, R2-N2) ----
cases["K-stopped-vanish"] = async () => { // R2-I2: stopped, then the tab vanishes: the record says stopped; Open works
  const w = world();
  const k = await start();
  check(await until(k, 700000, () => k.stopped[S]), "stopped after 3 failed restores");
  await sim(k, 1500);
  check(records().tb1?.stopped === true, `the record says stopped (got ${JSON.stringify(records())})`);
  g.__spaces[0].tabs = g.__spaces[0].tabs.filter((x) => x.id !== "tb1"); g.__panes = g.__panes.filter((p) => p.tab !== "tb1"); g.__terminals = g.__terminals.filter((t) => t.address !== "t1");
  await sim(k, 300000);
  check(tabNews().length === 0 && records().tb1?.stopped === true, `no reopen while stopped, the record still says so (runs ${JSON.stringify(tabNews())}, records ${JSON.stringify(records())})`);
  request(S);
  check(await until(k, 10000, () => tabNews().length === 1), "Open: one tab.new");
  appear(null, "tb2", "p2", "t2");
  await sim(k, 20000, launcherBeats(w));
  check(records().tb2?.terminal === "t2" && !records().tb2.stopped && !records().tb1 && records().tb2.alive === true, `the new tab is the record, alive, not stopped (got ${JSON.stringify(records())})`);
  check(tabNews().length === 1, "one tab.new");
};

cases["K-retired-relaunch"] = async () => { // R2-M1: a launcher really started again in a retired terminal is adopted
  const w = world();
  const k = await start();
  check(await until(k, 700000, () => k.stopped[S]), "stopped");
  request(S);
  check(await until(k, 10000, () => tabNews().length === 1), "Open: tab.new");
  appear(null, "tb2", "p2", "t2");
  await sim(k, 20000); // its launcher never starts (t2 stays unlabelled)
  check(records().tb2?.terminal === "t2", "the new tab is the record");
  const t1 = g.__terminals.find((t) => t.address === "t1"), p1 = g.__panes.find((p) => p.pane === "p1");
  t1.program = claude; t1.status = "idle"; p1.program = claude; p1.status = "idle"; t1.labels = { ...t1.labels, "herdr.pa": S }; // the person runs the launcher in the old tab
  check(await until(k, 60000, () => records().tb1?.terminal === "t1" && records().tb1.alive === true, beating(w)), `t1 adopted and alive (got ${JSON.stringify(records())})`);
  check(!records().tb2, "the failed tab's record is replaced");
};

cases["K-mark-refresh"] = async () => { // R2-N2: the keeper keeps its mark fresh (readers ignore one older than 20 s)
  world();
  const k = await start();
  await sim(k, 60000);
  const m = g.__shared["project-agent.keeper"];
  check(m?.id === "me" && g.__now - m.at <= 12000, `mark refreshed (got ${JSON.stringify(m)} at +${(g.__now - T0) / 1000} s)`);
};

// ---- t-003 verifier round 2 (VERIFY.md round 2 §4: N4d, N2c) ----
cases["K-e2e-pass"] = async () => { // N4d: the keeper itself writes (and refreshes) project-agent.keeper; with no hand-written mark, a pass goes out
  const w = world({ program: claude, status: "idle", created: T0 - 600000 });
  g.__hcs = []; g.__ls = {};
  delete g.__shared["project-agent.keeper"];
  g.__files[`:${SDIR}/schedule.json`] = JSON.stringify({ everyMinutes: 5, lastPass: isoAt(T0 - 600000), onlyWhileActive: false });
  g.__files[`:${SDIR}/ledger.json`] = JSON.stringify({ tasks: [] });
  await timer.tick("me"); // the timer takes the lease as "me"; no keeper has judged yet
  check(passes().length === 0, `no pass before this copy's keeper has judged (got ${JSON.stringify(g.__hcs)})`);
  const k = await start();
  await sim(k, 3000, beating(w));
  const m1 = g.__shared["project-agent.keeper"];
  check(m1?.id === "me", `the keeper wrote its mark (got ${JSON.stringify(m1)})`);
  await sim(k, 30000, beating(w));
  const m2 = g.__shared["project-agent.keeper"];
  check(m2.at > m1.at && g.__now - m2.at <= 12000, `and refreshed it (got ${JSON.stringify(m1)} then ${JSON.stringify(m2)})`);
  await timer.tick("me");
  check(JSON.stringify(passes()) === JSON.stringify([["send", "t1", "scheduled pass"]]), `the pass goes out on the keeper's own marks (got ${JSON.stringify(g.__hcs)})`);
};

cases["K-alive-steady"] = async () => { // N2c (D16): a healthy launcher (beat every 10 s, read every 15 s) never flaps out of alive
  const w = world({ program: claude, status: "idle", created: T0 - 600000 });
  const k = await start();
  let n = 0, lost = [];
  await sim(k, 120000, () => {
    g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 10000) * 10} t1\n`; // the launcher writes every 10 s
    if (g.__now - T0 > 20000) { n++; if (!records().tb1.alive) lost.push((g.__now - T0) / 1000); }
  });
  check(n > 50 && lost.length === 0, `alive on every tick after the first read (lost at ${JSON.stringify(lost.slice(0, 5))} s)`);
};

// ---- t-003 review round 3 (REVIEW.md R3-M1) ----
async function staleLabelOpen(labels, what) { // a launcher killed while starting left its label on what is now an idle shell
  world();
  Object.assign(g.__terminals.find((t) => t.address === "t1").labels, labels);
  const k = await start();
  check(await until(k, 700000, () => k.stopped[S]), `${what}: stopped after 3 failed restores`);
  request(S);
  check(await until(k, 10000, () => tabNews().length === 1), `${what}: Open gives a tab.new (notes ${JSON.stringify(noteText().slice(-2))})`);
  await sim(k, 5000);
  check(tabNews().length === 1, `${what}: one tab.new`);
}
cases["K-stale-starting"] = () => staleLabelOpen({ "herdr.pa.starting": S }, "stale herdr.pa.starting on an idle shell");
cases["K-stale-error"] = () => staleLabelOpen({ "herdr.pa.error": "profile test is missing" }, "stale herdr.pa.error on an idle shell");

// ---- t-053 ----
cases["K53-beats-single-flight"] = async () => { // R5: a heartbeat read that hangs: readBeats starts no second read of it
  const { f } = world({ machine: "m1" });
  g.__hang = [f("heartbeat")];
  const k = new Keeper("me");
  for (let i = 0; i < 50; i++) { g.__now += 15000; k.readBeats(cx); await flush(); }
  const beats = g.__reads.filter((r) => r === f("heartbeat")).length;
  check(beats === 1, `one heartbeat read in flight (got ${beats})`);
};

// ---- t-116 (t-053 RL-1): the keeper's lock writes keyed and capped through the copy's Host ----
cases["K116-lock-write-hung"] = async () => { // a lock write that never answers: one pending write per lock, however many take windows pass; the lock reads busy
  const w = world();
  const lock = `:${w.dir}/keeper.lock`;
  g.__hangWrite = [lock];
  const k = new Keeper("me", new Host());
  k.readBeats(cx); await flush();
  let busy = 0;
  await sim(k, 120000, () => { if (k.locks[S]?.state === "busy") busy++; });
  const writes = g.__writeCalls.filter((x) => x === lock).length;
  check(writes === 1, `one lock write in flight over 120 s of 20 s take windows (got ${writes})`);
  check(busy > 0, "the lock reads busy while its write is still pending");
  check(splits().length === 0, "no restore without the lock");
  g.__hangWrite = [];
};

// ---- t-037 J4 (R15, AC15.1): a launcher restarting in place (herdr.pa.restarting) is a launcher at work ----
// pa.py labels its terminal herdr.pa.restarting=<request id> while it ends its Claude and execs, and clears it by
// setting it empty. The keeper never restores it, never opens a second one, and does not mark it alive (no notice is
// typed into the gap), for at most RESTART_HOLD (120 s) from when it first saw the label; an idle shell never holds.
function restartingWorld({ program = launcher, status = null, beatAge = 25 } = {}) {
  const w = world({ program, status, argv: ARGV() });
  g.__terminals.find((t) => t.address === "t1").labels["herdr.pa.restarting"] = "r1";
  g.__files[w.f("heartbeat")] = `${T0 / 1000 - beatAge} t1\n`;
  return w;
}
const lifeRuns = () => runsOf("pane.split", "pane.close", "tab.new", "tab.close");

cases["K37-restarting-not-restored"] = async () => { // AC15.1: label on, heartbeat 25 s old and not moving: left alone
  restartingWorld();
  const k = await start();
  let alive = false, marked = 0;
  await sim(k, 100000, () => { if (records().tb1?.alive) alive = true; if (records().tb1?.restarting) marked++; });
  check(lifeRuns().length === 0, `no restore (got ${JSON.stringify(g.__runs)})`);
  check(g.__notes.length === 0, `no notice (got ${JSON.stringify(noteText())})`);
  check(!alive, "never marked alive while restarting (no notice is sent into the gap)");
  check(marked > 50 && Boolean(records().tb1), `the record says restarting (marked on ${marked} ticks)`);
};

cases["K37-restarting-no-open"] = async () => { // AC15.1: an Open request meanwhile is refused: it is restarting
  restartingWorld();
  const k = await start();
  await sim(k, 3000);
  request(S);
  await sim(k, 5000);
  check(tabNews().length === 0, `no tab.new (got ${JSON.stringify(g.__runs)})`);
  check(!requests()[S], "the request was handled");
  check(noteText().some((n) => /restarting/i.test(n)), `told it is restarting (got ${JSON.stringify(noteText())})`);
};

cases["K37-alive-again"] = async () => { // AC15.1: label cleared ("") and a fresh heartbeat naming the same address: alive
  const w = restartingWorld({ program: claude, status: "idle" });
  const k = await start();
  await sim(k, 20000);
  check(!records().tb1.alive && records().tb1.restarting, "restarting first");
  g.__terminals.find((t) => t.address === "t1").labels["herdr.pa.restarting"] = "";
  await sim(k, 40000, () => { g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 10000) * 10} t1\n`; });
  check(records().tb1.alive === true && !records().tb1.restarting, `alive again (got ${JSON.stringify(records().tb1)})`);
  check(records().tb1.terminal === "t1" && lifeRuns().length === 0, `same terminal, nothing restored (got ${JSON.stringify(g.__runs)})`);
};

cases["K37-hold-ends"] = async () => { // the hold is bounded: a label kept past 120 s on a stale launcher is judged as today
  restartingWorld();
  const k = await start();
  await sim(k, 110000);
  check(g.__notes.length === 0 && records().tb1.restarting, "held for the first 110 s");
  await sim(k, 90000);
  check(!records().tb1.restarting, "no longer held after the hold");
  check(lifeRuns().length === 0, `a non-shell is still never restored (got ${JSON.stringify(g.__runs)})`);
  check(noteText().some((n) => /runs something else/i.test(n)), `judged as today: the foreign notice (got ${JSON.stringify(noteText())})`);
};

cases["K37-shell-label-ignored"] = async () => { // a label left on an idle shell does not hold: restored as today
  restartingWorld({ program: shell, beatAge: 5 });
  const k = await start();
  check(await waitSplit(k, 1, 60000), `restored (runs ${JSON.stringify(g.__runs)}, notes ${JSON.stringify(noteText())})`);
};

cases["K37-ended-not-held"] = async () => { // an ended terminal (the exec failed and the launcher died) is restored as today
  restartingWorld();
  const k = await start();
  await sim(k, 3000);
  g.__terminals.find((t) => t.address === "t1").state = "finished";
  check(await waitSplit(k, 1, 30000), `restored (runs ${JSON.stringify(g.__runs)})`);
};

// ---- t-208 A (R1-R3): reconnect.js, with a stubbed hc runner and clock ---------------------------------------------
// The machine list is `hc machine ls --json` (__hcFn); machine.connect is one JSON-RPC line to `hc connect` through
// `sh -c <script> sh <json>` (__execFn). g.__dialFn(name) answers a dial: { state } | { error } | a Promise.
const mach = (name, state, extra = {}) => ({ name, state, temporary: false, host: "h", id: `id-${name}`, target: "t", version: "0.1.22", via: false, ...extra });
function rcWorld(list, dial = () => ({ state: "connected" })) {
  g.__now = T0; g.__notes = []; g.__hcs = []; g.__execs = []; g.__runs = []; g.__dials = []; g.__rcList = list; g.__dialFn = dial; g.__lsFn = undefined; g.__files = {}; g.__offline = []; g.__fail = []; g.__hang = []; g.__delay = {};
  g.__hcFn = (args) => {
    if (args[0] !== "machine" || args[1] !== "ls") return undefined;
    if (g.__lsFn) return g.__lsFn();
    return { code: 0, stdout: JSON.stringify({ machines: g.__rcList }) + "\n", stderr: "" };
  };
  g.__execFn = (command, args, on, options) => {
    if (command !== "sh" || args[0] !== "-c") return undefined;
    const req = JSON.parse(args[args.length - 1]);
    g.__dials.push({ at: g.__now, req, options, on, args });
    const a = g.__dialFn(req.params?.machine);
    const reply = (v) => ({ code: 0, stdout: JSON.stringify(v.error ? { id: req.id, jsonrpc: "2.0", error: v.error } : { id: req.id, jsonrpc: "2.0", result: mach(req.params.machine, v.state) }) + "\n", stderr: "" });
    return a instanceof Promise ? a.then(reply) : reply(a);
  };
}
function rcNew() {
  if (!RCM.Reconnect) throw new Failed(`mods/project-agent/reconnect.js did not load: ${RCM.loadError ?? "no Reconnect export"}`);
  return new RCM.Reconnect(new Host());
}
const rcTick = async (r, adv = 0) => { g.__now += adv; r.tick(cx); await flush(); await flush(); };
const rcTicks = async (r, ms, every = 10000) => { for (let t = 0; t < ms; t += every) await rcTick(r, every); };
const dials = (name) => (g.__dials ?? []).filter((d) => name === undefined || d.req.params?.machine === name);
const WORDS = /(^|[^A-Za-z])(login|ssh|wssh|authinit)([^A-Za-z]|$)/i;

cases["RC-1"] = async () => { // needs_login since 40 s: exactly one machine.connect for it on the tick
  rcWorld([mach("m", "needs_login", { since_ms: T0 - 40000 })], () => ({ state: "needs_login" }));
  const r = rcNew();
  await rcTick(r);
  check(dials().length === 1, `one call (got ${JSON.stringify(dials().map((d) => d.req))})`);
  const req = dials()[0].req;
  check(req.method === "machine.connect" && req.params.machine === "m" && req.jsonrpc === "2.0", `machine.connect {machine: m} (got ${JSON.stringify(req)})`);
  check(dials()[0].on === null || dials()[0].on === undefined, "run on this Mac (the core here dials)");
};

cases["RC-2"] = async () => { // connected: no call
  rcWorld([mach("m", "connected")]);
  const r = rcNew();
  await rcTick(r); await rcTicks(r, 60000);
  check(dials().length === 0, `no call (got ${dials().length})`);
  check(g.__hcs.some((a) => a.join(" ") === "machine ls --json"), `the list is read (got ${JSON.stringify(g.__hcs)})`);
};

cases["RC-3"] = async () => { // unreachable, two ticks 10 s apart: one call; again after 30 s
  rcWorld([mach("m", "unreachable")], () => ({ state: "unreachable" }));
  const r = rcNew();
  await rcTick(r); await rcTick(r, 10000);
  check(dials().length === 1, `one call in 10 s (got ${dials().length})`);
  await rcTick(r, 10000);
  check(dials().length === 1, `still one at 20 s (got ${dials().length})`);
  await rcTick(r, 10000);
  check(dials().length === 2, `a second at 30 s (got ${dials().length})`);
};

cases["RC-4"] = async () => { // a 5 min tick gap (wake) while the core still says connected: a call at once
  rcWorld([mach("m", "connected")]);
  const r = rcNew();
  await rcTick(r); await rcTick(r, 10000);
  check(dials().length === 0, "no call before the wake");
  await rcTick(r, 300000);
  check(dials().length === 1, `one call on the wake tick (got ${dials().length})`);
  await rcTick(r, 10000); await rcTick(r, 10000);
  check(dials().length === 1, `no more after it while connected (got ${dials().length})`);
};

cases["RC-5"] = async () => { // 5 failed calls: the next waits >= 2 min; a success resets
  rcWorld([mach("m", "unreachable")], () => ({ state: "unreachable" }));
  const r = rcNew();
  await rcTick(r); await rcTicks(r, 400000);
  const at = dials().map((d) => d.at);
  check(at.length >= 6, `at least 6 calls in 400 s (got ${at.length})`);
  for (let i = 1; i < 5; i++) check(at[i] - at[i - 1] >= 30000 && at[i] - at[i - 1] < 45000, `calls 1-5 about 30 s apart (got ${JSON.stringify(at.map((t) => t - T0))})`);
  check(at[5] - at[4] >= 120000 && at[5] - at[4] < 135000, `the 6th waits 2 min (got ${at[5] - at[4]} ms)`);
  g.__dialFn = () => ({ state: "connected" }); // the next call succeeds; the list still says unreachable
  const n = dials().length;
  for (let t = 0; t < 130000 && dials().length === n; t += 10000) await rcTick(r, 10000); // within the 2 min back-off
  check(dials().length === n + 1, `one call that succeeds within 2 min (got ${dials().length - n})`);
  g.__dialFn = () => ({ state: "unreachable" });
  const t = dials().at(-1).at;
  await rcTicks(r, 40000);
  check(dials().length === n + 2 && dials().at(-1).at - t < 45000, `after the success, back to 30 s (got ${JSON.stringify(dials().map((d) => d.at - T0))})`);
};

// The notice's text is the default profile's `machineLoginNotice` ({0}: the machine), else a plain default.
const PA = "/home/u/.config/herdr-pa";
const rcProfile = (notice) => {
  g.__files = { [`:${PA}/config.json`]: JSON.stringify({ version: 1, defaultProfile: "p" }), [`:${PA}/profiles/p/profile.json`]: JSON.stringify({ name: "p", ...(notice === undefined ? {} : { machineLoginNotice: notice }) }) };
};

cases["RC-6"] = async () => { // needs_login > 2 min: one notice naming it and the profile's login step; again only after connected
  rcWorld([mach("cd", "needs_login", { since_ms: T0 - 1000 })], () => ({ state: "needs_login" }));
  rcProfile("{0} needs its sign-in: run kinit; Herdr reconnects by itself after");
  const r = rcNew();
  await rcTick(r); await rcTicks(r, 110000);
  check(g.__notes.length === 0, `no notice before 2 min (got ${JSON.stringify(g.__notes)})`);
  await rcTicks(r, 20000);
  const told = () => g.__notes.filter((n) => /kinit/.test(`${n.title} ${n.body}`) && /\bcd\b/.test(`${n.title} ${n.body}`));
  check(told().length === 1, `one notice naming cd and kinit (got ${JSON.stringify(g.__notes)})`);
  check(told()[0].body === "cd needs its sign-in: run kinit; Herdr reconnects by itself after", `the profile's text (got ${told()[0].body})`);
  g.__rcList = [mach("cd", "unreachable")]; await rcTicks(r, 30000);
  g.__rcList = [mach("cd", "needs_login")]; await rcTicks(r, 300000);
  check(told().length === 1, `not repeated while it is not connected (got ${told().length})`);
  g.__rcList = [mach("cd", "connected")]; await rcTicks(r, 20000);
  g.__rcList = [mach("cd", "needs_login")]; await rcTicks(r, 100000);
  check(told().length === 1, `the new episode waits its 2 min (got ${told().length})`);
  await rcTicks(r, 40000);
  check(told().length === 2, `a new notice after it was connected again (got ${told().length})`);
};

cases["RC-6b"] = async () => { // no profile text (none, unreadable, not a string, no {0}): the plain default, naming the machine
  for (const notice of [undefined, 5, "", "no placeholder here", null]) {
    rcWorld([mach("box", "needs_login")], () => ({ state: "needs_login" }));
    if (notice !== null) rcProfile(notice); else g.__files = {};
    const r = rcNew();
    await rcTick(r); await rcTicks(r, 130000);
    check(g.__notes.length === 1, `one notice for ${JSON.stringify(notice)} (got ${JSON.stringify(g.__notes)})`);
    check(g.__notes[0].body === "box needs a login: log in to it again; Herdr reconnects by itself after", `the default (got ${g.__notes[0].body})`);
  }
};

cases["RC-7"] = async () => { // a temporary machine is never dialed or noticed
  rcWorld([mach("sandbox", "needs_login", { temporary: true }), mach("tmp2", "unreachable", { temporary: true })], () => ({ state: "unreachable" }));
  const r = rcNew();
  await rcTick(r); await rcTick(r, 300000); await rcTicks(r, 200000);
  check(dials().length === 0 && g.__notes.length === 0, `nothing (got ${dials().length} calls, ${JSON.stringify(g.__notes)})`);
};

cases["RC-8"] = async () => { // the argv never has login, ssh, wssh or authinit; the name only inside the JSON argument
  const odd = "a'b; rm -rf ~ $(x) `y`\n login ssh authinit", dash = "-x";
  rcWorld([mach("m", "needs_login"), mach(odd, "unreachable"), mach(dash, "unreachable")], () => ({ state: "needs_login" }));
  const r = rcNew();
  await rcTick(r); await rcTick(r, 300000); await rcTicks(r, 200000);
  check(dials(odd).length >= 1 && dials(dash).length >= 1 && dials("m").length >= 1, `each dialed (got ${JSON.stringify(dials().map((d) => d.req.params))})`);
  const scripts = new Set(dials().map((d) => d.args[1]));
  check(scripts.size === 1, "one fixed script text for every machine");
  for (const d of dials()) {
    check(d.args.length === 4 && d.args[0] === "-c" && d.args[2] === "sh", `sh -c <script> sh <json> (got ${JSON.stringify(d.args)})`);
    check(!d.args.slice(0, 3).some((a) => WORDS.test(a) || a.includes(d.req.params.machine)), `no login/ssh/authinit word, no name outside the JSON (got ${JSON.stringify(d.args.slice(0, 3))})`);
    check(JSON.parse(d.args[3]).method === "machine.connect", "only machine.connect");
  }
  for (const [command] of g.__execs) check(!WORDS.test(command) && !["ssh", "wssh", "authinit"].includes(String(command).split("/").pop()), `exec command ${command}`);
  for (const a of g.__hcs) check(!a.includes("login") && !a.some((x) => WORDS.test(x)), `hc argv ${JSON.stringify(a)}`);
};

cases["RC-9"] = async () => { // the list unreadable or garbled: nothing thrown, no call; a wake is kept until a read
  rcWorld([mach("m", "connected")]);
  const r = rcNew();
  await rcTick(r);
  const bad = [() => ({ code: 1, stdout: "", stderr: "no core" }), () => new Error("hc missing"), () => ({ code: 0, stdout: "not json", stderr: "" }),
    () => ({ code: 0, stdout: JSON.stringify({ machines: "x" }), stderr: "" }), () => ({ code: 0, stdout: "[]", stderr: "" }),
    () => ({ code: 0, stdout: JSON.stringify({ machines: [null, 5, "m", { name: "" }, { name: 7, state: "unreachable" }, { state: "unreachable" }] }), stderr: "" })];
  for (const f of bad) { g.__lsFn = f; await rcTick(r, 10000); }
  check(dials().length === 0, `no call from a bad list (got ${JSON.stringify(dials().map((d) => d.req.params))})`);
  g.__lsFn = bad[0];
  await rcTick(r, 300000); // the wake, with an unreadable list
  check(dials().length === 0, "no call while the list cannot be read");
  g.__lsFn = undefined;
  await rcTick(r, 10000);
  check(dials().length === 1, `the wake's call once the list is read (got ${dials().length})`);
};

cases["RC-10"] = async () => { // a connect call that hangs: bounded, no second call while it hangs, counted as failed
  let release;
  rcWorld([mach("m", "unreachable")], () => new Promise((res) => { release = () => res({ state: "unreachable" }); }));
  const r = rcNew();
  await rcTick(r);
  check(dials().length === 1, "the first call");
  const t = dials()[0].options?.timeout;
  check(typeof t === "number" && t > 0 && t <= 20000, `the exec has its own timeout <= 20 s (got ${t})`);
  await rcTicks(r, 90000);
  check(dials().length === 1, `no second call while the first hangs (got ${dials().length})`);
  check((r.state?.m?.fails ?? 0) >= 1, `the hung call counts as a failure (got ${JSON.stringify(r.state?.m)})`);
  release(); await flush();
  await rcTicks(r, 40000);
  check(dials().length === 2, `a new call once the hung one ended (got ${dials().length})`);
};

cases["RC-11"] = async () => { // the clock jumps back an hour: not a wake, no burst, not stuck
  rcWorld([mach("m", "unreachable"), mach("c", "connected")], () => ({ state: "unreachable" }));
  const r = rcNew();
  await rcTick(r);
  check(dials("m").length === 1 && dials("c").length === 0, "the first call");
  await rcTick(r, -3600000);
  check(dials("c").length === 0 && dials("m").length === 1, `no wake call, no burst (got ${JSON.stringify(dials().map((d) => d.req.params.machine))})`);
  await rcTicks(r, 40000);
  check(dials("m").length === 2, `not stuck: a call within 40 s of the jump (got ${dials("m").length})`);
};

cases["RC-12"] = async () => { // many machines: at most 4 dials start per tick, every one dialed within 10 ticks
  const names = Array.from({ length: 40 }, (_, i) => `m${i}`);
  rcWorld(names.map((n) => mach(n, "unreachable")), () => ({ state: "unreachable" }));
  const r = rcNew();
  await rcTick(r);
  check(dials().length === 4, `4 on the first tick (got ${dials().length})`);
  await rcTicks(r, 90000);
  check(new Set(dials().map((d) => d.req.params.machine)).size === 40, `all 40 within 10 ticks (got ${new Set(dials().map((d) => d.req.params.machine)).size})`);
};

// t-208 round 2 (VERIFY L3): hc not found on the app's PATH. One notice per episode, naming the machine; not silent.
const NO_HC = (name) => `Herdr cannot reconnect ${name}: hc not found on the app's PATH`;
const noHcNotes = () => g.__notes.filter((n) => /hc not found on the app's PATH/.test(`${n.title} ${n.body}`));
cases["RC-13"] = async () => { // the dial's sh cannot find hc (exit 127, or a not-found text): one notice per episode
  for (const missing of [{ code: 127, stdout: "", stderr: "sh: hc: command not found\n" }, { code: 127, stdout: "", stderr: "" }, { code: 1, stdout: "", stderr: "sh: 1: hc: not found\n" }, new Error("spawn hc ENOENT")]) {
    rcWorld([mach("m", "unreachable")]);
    let gone = true;
    const real = g.__execFn;
    g.__execFn = (command, args, on, options) => { if (gone && command === "sh") { g.__dials.push({ at: g.__now, req: JSON.parse(args[3]), options, on, args }); return missing; } return real(command, args, on, options); };
    const r = rcNew();
    await rcTick(r); await rcTicks(r, 200000);
    check(dials().length >= 3, `still dialed (got ${dials().length})`);
    check(noHcNotes().length === 1 && noHcNotes()[0].body === NO_HC("m"), `one notice for ${JSON.stringify(missing.stderr ?? String(missing))} (got ${JSON.stringify(g.__notes)})`);
    gone = false; await rcTicks(r, 130000); // hc found again: a dial answers
    gone = true; await rcTicks(r, 130000);
    check(noHcNotes().length === 2, `a new episode, a new notice (got ${noHcNotes().length})`);
  }
};

cases["RC-14"] = async () => { // the list read itself cannot find hc: one notice naming the app's remote machines; again only after a read worked
  rcWorld([mach("m", "unreachable")]);
  g.__machines = [{ name: null, layout: "ready" }, { name: "m1", layout: "unavailable" }, { name: "m2", layout: "ready" }];
  g.__lsFn = () => new Error("spawn hc ENOENT");
  const r = rcNew();
  await rcTick(r); await rcTicks(r, 60000);
  check(noHcNotes().length === 1 && noHcNotes()[0].body === NO_HC("m1, m2"), `one notice naming m1, m2 (got ${JSON.stringify(g.__notes)})`);
  g.__lsFn = () => ({ code: 127, stdout: "", stderr: "hc: command not found" }); await rcTicks(r, 60000);
  check(noHcNotes().length === 1, `not repeated (got ${noHcNotes().length})`);
  g.__lsFn = undefined; await rcTicks(r, 20000);
  g.__lsFn = () => new Error("spawn hc ENOENT"); await rcTicks(r, 20000);
  check(noHcNotes().length === 2, `again after a read worked (got ${noHcNotes().length})`);
  // Not a missing hc: an unreachable core, a machine not found, a plain failure: no such notice.
  for (const f of [() => ({ code: 1, stdout: "", stderr: "no core" }), () => new Error("machine m not found"), () => ({ code: 2, stdout: "", stderr: "hc: unreachable" })]) {
    rcWorld([mach("m", "connected")]); g.__lsFn = f;
    const r2 = rcNew(); await rcTick(r2); await rcTicks(r2, 30000);
    check(noHcNotes().length === 0, `no hc notice for ${String(f().stderr ?? f())} (got ${JSON.stringify(g.__notes)})`);
  }
  g.__machines = [{ name: null, layout: "ready" }];
};

// ---- t-208 C (R4): the keeper restores a remote PA at once when its machine returns after its core restarted ------
// The remote PA tab's terminal is an idle shell still labelled herdr.pa (the kept terminal), the heartbeat is older
// than the return, and the restart tool's recover (stubbed: __execFn) answers.
const TOOL = "pa-" + "restart";
const recoverRuns = () => (g.__execs ?? []).filter(([c, a]) => c === TOOL && a.includes("--recover"));
const RECOVER_OUT = (outcome, code = 0) => ({ code, stdout: `Recover ${outcome}: x\n${JSON.stringify({ outcome, ended: [], left: [], why: "x" })}\n`, stderr: "" });
async function returnWorld({ program = shell, answer = RECOVER_OUT("nothing"), freshAtReturn = false, away = 600000, host = null } = {}) {
  const w = world({ machine: "m", program, status: program === claude ? "idle" : null, created: T0 - 600000 });
  g.__execFn = (command, args) => (command === TOOL ? (typeof answer === "function" ? answer(args) : answer) : undefined);
  const k = await start(host);
  await sim(k, 20000, () => { g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000) - 3} t1\n`; });
  check(!splits().length && !recoverRuns().length, `nothing before the outage (got ${JSON.stringify(g.__runs)})`);
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  await sim(k, 3000);
  g.__now += away; // the machine reboots; its core and the launcher end
  await sim(k, 3000);
  // It returns: the remote core restarted, the kept terminal is a new idle shell (young), the heartbeat stale.
  g.__terminals.find((t) => t.address === "m/t1").created_ms = g.__now;
  if (freshAtReturn) g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000) - 2} t1\n`;
  g.__machines[1].layout = "ready"; g.__offline = [];
  const back = g.__now;
  return { w, k, back };
}

cases["KC-1"] = async () => { // the return after a core restart: recover by=keeper at once, then an in-place restore
  const { w, k, back } = await returnWorld();
  let recAt = null, splitAt = null;
  await until(k, 6000, () => splitAt !== null, () => { if (recAt === null && recoverRuns().length) recAt = g.__now; if (splitAt === null && splits().length) splitAt = g.__now; });
  check(recAt !== null && recAt - back <= 2000, `the recover within 2 s of the return (got ${recAt === null ? "none" : recAt - back} ms; execs ${JSON.stringify(g.__execs)})`);
  const [, args, on] = recoverRuns()[0];
  check(on === "m", `run on the machine (got ${on})`);
  const by = args.indexOf("--by");
  check(by >= 0 && args[by + 1] === "keeper" && args.includes("--json") && args[args.indexOf("--space") + 1] === S, `--space sp1 --recover --json --by keeper (got ${JSON.stringify(args)})`);
  check(splitAt !== null && splitAt - back <= 4000, `restored in its tab at once, not after RETRY or 2 stale reads (got ${splitAt === null ? "none" : splitAt - back} ms; runs ${JSON.stringify(g.__runs)})`);
  const sp = splits()[0][1];
  check(sp.pane === "m/p1" && JSON.stringify(sp.argv) === JSON.stringify(ARGV()), `split beside the old pane with pa-session (got ${JSON.stringify(sp)})`);
  check(Boolean(records()[w.tb]?.recovering), "the record is restoring");
};

cases["KC-2"] = async () => { // a fresh heartbeat after the return (its launcher runs): no recover, no restore
  const { k, w } = await returnWorld({ freshAtReturn: true });
  await sim(k, 8000, () => { g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000) - 2} t1\n`; });
  check(recoverRuns().length === 0 && splits().length === 0, `nothing (got ${JSON.stringify(g.__execs)} ${JSON.stringify(g.__runs)})`);
};

cases["KC-3"] = async () => { // a foreign program in the PA tab: untouched
  const { k } = await returnWorld({ program: claude });
  await sim(k, 8000);
  check(recoverRuns().length === 0 && splits().length === 0, `nothing (got ${JSON.stringify(g.__execs)} ${JSON.stringify(g.__runs)})`);
};

cases["KC-4"] = async () => { // recover refused: no restore by the return path, no failure
  const { k } = await returnWorld({ answer: RECOVER_OUT("refused", 2) });
  await sim(k, 8000);
  check(recoverRuns().length === 1, `one recover (got ${recoverRuns().length})`);
  check(splits().length === 0, `no restore (got ${JSON.stringify(g.__runs)})`);
  check(!g.__notes.some((n) => /not restored|needs you/i.test(`${n.title} ${n.body}`)), `no failure notice (got ${JSON.stringify(noteText())})`);
};

cases["KC-5"] = async () => { // the recover fails: one failed restore, counted toward MAX_FAILS
  const { k, w } = await returnWorld({ answer: { code: 1, stdout: "", stderr: "boom" } });
  await sim(k, 8000);
  check(recoverRuns().length === 1, `one recover (got ${recoverRuns().length})`);
  check((k.fails[w.sid] ?? []).length === 1, `one failure counted (got ${JSON.stringify(k.fails)})`);
  check(g.__notes.some((n) => /not restored/i.test(`${n.title} ${n.body}`)), `a failure notice (got ${JSON.stringify(noteText())})`);
};

cases["KC-6"] = async () => { // once per return; a new return, a new one
  const { k } = await returnWorld({ answer: RECOVER_OUT("refused", 2) });
  await sim(k, 20000);
  check(recoverRuns().length === 1, `one recover in this return (got ${recoverRuns().length})`);
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  await sim(k, 3000);
  g.__machines[1].layout = "ready"; g.__offline = [];
  await sim(k, 6000);
  check(recoverRuns().length === 2, `a second return, a second recover (got ${recoverRuns().length})`);
};

// ---- t-208 round 2 (REVIEW N1-N3) --------------------------------------------------------------------------------
cases["KC-7"] = async () => { // N1: the return's recover did not start (one of its key is pending: busy): keeper.lock is released
  const host = new Host();
  const { k, w } = await returnWorld({ host });
  let held = false;
  await until(k, 6000, () => held, () => { if (k.locks[w.sid]?.state === "held") held = true; });
  check(held, `keeper.lock taken for the return (got ${JSON.stringify(k.locks)})`);
  host.call(cx, `keeper:restart:m:${S}`, () => new Promise(() => {}), {}); // a recover of this space's key still pending
  await sim(k, 3000);
  check(recoverRuns().length === 0, `none started beside it (got ${JSON.stringify(recoverRuns())})`);
  check(k.back[w.sid]?.state === "done", `the return's path ended (got ${JSON.stringify(k.back[w.sid])})`);
  check(k.locks[w.sid] === undefined, `keeper.lock released (got ${JSON.stringify(k.locks[w.sid])})`);
  check(/released/.test(g.__files[w.f("keeper.lock")] ?? ""), `the lock file says released (got ${g.__files[w.f("keeper.lock")]})`);
};

cases["KC-7b"] = async () => { // N1's class: a newer return whose recover finds the older one still running: one release, by the older, after it ends
  let release;
  const { k, w } = await returnWorld({ host: new Host(), answer: () => new Promise((res) => { release = () => res(RECOVER_OUT("refused", 2)); }) });
  await until(k, 6000, () => recoverRuns().length === 1);
  check(recoverRuns().length === 1, "the first return's recover runs");
  g.__machines[1].layout = "unavailable"; g.__offline = ["m"];
  await sim(k, 3000);
  g.__machines[1].layout = "ready"; g.__offline = [];
  await sim(k, 6000);
  check(recoverRuns().length === 1, `no second recover beside the first (got ${recoverRuns().length})`);
  check(k.locks[w.sid]?.state === "held", `the lock stays held while the first recover runs (got ${JSON.stringify(k.locks[w.sid])})`);
  release(); await flush();
  await sim(k, 3000);
  check(k.locks[w.sid] === undefined && /released/.test(g.__files[w.f("keeper.lock")] ?? ""), `released once it ended (got ${JSON.stringify(k.locks[w.sid])} ${g.__files[w.f("keeper.lock")]})`);
};

cases["KC-8"] = async () => { // N2: a recover that answers 59 s after it started (near its RECOVER_TIMEOUT) still gets the at-once restore
  let startAt = null;
  const slow = () => { startAt = g.__now; return new Promise((res) => { const t = setInterval(() => { if (g.__now - startAt >= 59000) { clearInterval(t); res(RECOVER_OUT("nothing")); } }, 1); }); };
  const { k } = await returnWorld({ answer: slow });
  const forced = [];
  const orig = k.restore.bind(k);
  k.restore = (...a) => { forced.push({ at: g.__now, force: a[7] === true }); return orig(...a); };
  let splitAt = null;
  await until(k, 75000, () => splitAt !== null, () => { if (splitAt === null && splits().length) splitAt = g.__now; });
  check(startAt !== null && recoverRuns().length === 1, `one recover (got ${recoverRuns().length})`);
  check(splitAt !== null && splitAt - (startAt + 59000) <= 3000, `restored within 3 s of its answer (got ${splitAt === null ? "none" : splitAt - startAt - 59000} ms)`);
  check(forced.length >= 1 && forced.find((f) => f.at === splitAt)?.force === true, `by the return's at-once restore, not today's path (got ${JSON.stringify(forced.map((f) => ({ at: f.at - startAt, force: f.force })))})`);
};

cases["KC-9"] = async () => { // N3: while the return's path waits on its recover, a launcher that beats in the record's terminal is marked alive
  let release;
  const { k, w } = await returnWorld({ answer: () => new Promise((res) => { release = () => res(RECOVER_OUT("refused", 2)); }) });
  await until(k, 6000, () => recoverRuns().length === 1);
  check(k.back[w.sid]?.state === "recover", `its recover runs (got ${JSON.stringify(k.back[w.sid])})`);
  // The person started the launcher there meanwhile: it beats, labelled for the space, not an idle shell.
  const t = g.__terminals.find((x) => x.address === "m/t1"); t.program = launcher;
  g.__panes.find((p) => p.terminal === "m/t1").program = launcher;
  await sim(k, 16000, () => { g.__files[w.f("heartbeat")] = `${Math.floor(g.__now / 1000) - 2} t1\n`; });
  check(k.back[w.sid]?.state === "recover", "still waiting on the recover");
  check(records()[w.tb]?.alive === true, `marked alive while the recover runs (got ${JSON.stringify(records()[w.tb])})`);
  release(); await flush(); await sim(k, 3000);
};

const pick = process.argv.slice(2);
let failed = 0;
for (const [name, fn] of Object.entries(cases)) {
  if (pick.length && !pick.includes(name)) continue;
  try { await fn(); console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}: ${e instanceof Failed ? e.message : e.stack}`); }
}
fs.rmSync(dst, { recursive: true, force: true });
console.log(failed ? `${failed} case(s) failed` : "all keeper cases passed");
process.exit(failed ? 1 : 0);

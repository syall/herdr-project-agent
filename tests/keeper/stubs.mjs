// Stand-ins for the "herdr" module, for running keeper.js under Node (tests/keeper/run.mjs).
// Everything reads and records through globalThis, so a case sets up a world and checks what
// the keeper did:
//   __spaces, __panes, __terminals, __machines, __focused   what the app shows
//   __shared                                                shared state (setShared writes here)
//   __files   { "<machine or ''>:<path>": text }            files readTextFile sees (null/absent: none)
//   __offline [machine names]                               readTextFile/exec on them throw
//   __fail    ["<machine>:<path>"]                          readTextFile of these throws (a failed read)
//   __hang    ["<machine>:<path>"]                          readTextFile of these settles only once the path leaves the list
//   __delay   { "<machine>:<path>": ms }                    readTextFile of these settles once __now has moved on by ms
//   __gen                                                   bumped by each new world: a delayed read of an old world fails
//   __runs    [[name, args]]                                every run() call
//   __notes   [notification]                                every notify() call
//   __reads   ["<machine>:<path>"]                          every readTextFile() call
//   __writes  ["<machine>:<path>"]                          every file write
//   __writeCalls ["<machine>:<path>"]                       every writeTextFile call, written or not (t-116)
//   __hangWrite ["<machine>:<path>"]                        writeTextFile of these settles only once the path leaves the list (t-116)
//   __hcs     [[args]]                                      every hc() call (hc send ... included)
//   __hcFail  ["<address>"]                                 hc send to these exits 1
//   __onHc    fn(args)                                      called inside each hc() call, before it settles
//   __ls      { "<machine or ''>:<dir>": ["name", ...] }    what `ls -1 <dir>` lists
//   __now                                                   Date.now()
//   __hcFn    fn(args) -> reply | undefined                 t-208: a case's own answer for an hc() call (undefined: as below)
//   __execFn  fn(command, args, on, options) -> reply | undefined   t-208: a case's own answer for an exec (after __execs)
const g = globalThis;
const realNow = Date.now.bind(Date);
Date.now = () => (typeof g.__now === "number" ? g.__now : realNow());

export const spaces = () => g.__spaces ?? [];
export const panes = () => g.__panes ?? [];
export const terminals = () => g.__terminals ?? [];
export const machines = () => g.__machines ?? [{ name: null, layout: "ready" }];
export const focused = () => g.__focused ?? null;
export const home = () => "/home/u";
export const shared = (k) => (g.__shared ?? {})[k];
export const setShared = (k, v) => { (g.__shared ??= {})[k] = JSON.parse(JSON.stringify(v)); return null; };
export const run = (name, args) => { (g.__runs ??= []).push([name, args ?? {}]); return null; };
export const notify = (n) => { (g.__notes ??= []).push(n); return "n"; };
export const openOverlay = (o) => { (g.__overlays ??= []).push(o); return "o"; };

const key = (path, on) => `${on ?? ""}:${path}`;
const offline = (on) => on && (g.__offline ?? []).includes(on);

export const readTextFile = async (path, options = {}) => {
  const on = options?.on ?? null;
  (g.__reads ??= []).push(key(path, on));
  if (offline(on)) throw new Error(`machine ${on} is unreachable`);
  if ((g.__fail ?? []).includes(key(path, on))) throw new Error("read failed");
  if ((g.__hang ?? []).includes(key(path, on))) { // hangs until the case takes it off the list (t-053: a hung read that ends), or the world ends
    const gen = g.__gen;
    while ((g.__hang ?? []).includes(key(path, on))) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); }
  }
  const wait = (g.__delay ?? {})[key(path, on)];
  if (wait) {
    const until = g.__now + wait, gen = g.__gen;
    while (g.__now < until) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); }
  }
  const v = (g.__files ?? {})[key(path, on)];
  return v === undefined ? null : v;
};

export const writeTextFile = async (path, text, expected) => {
  const k = key(path, null);
  (g.__writeCalls ??= []).push(k);
  if ((g.__hangWrite ?? []).includes(k)) { // t-116: a hung write (as a hung read): settles once the case takes it off the list, or the world ends
    const gen = g.__gen;
    while ((g.__hangWrite ?? []).includes(k)) { if (g.__gen !== gen) throw new Error("an old world"); await new Promise((r) => setTimeout(r, 1)); }
  }
  const files = (g.__files ??= {}), current = files[k] ?? null;
  if (current !== expected) throw new Error("stale snapshot: the file changed");
  files[k] = text;
  (g.__writes ??= []).push(k);
  return null;
};

// store.js writes remote files with `exec("python3", ["-c", script, path, expected, text], { on })`.
export const exec = async (command, args = [], options = {}) => {
  const on = options?.on ?? null;
  if (offline(on)) throw new Error(`machine ${on} is unreachable`);
  if (command === "python3" && args[0] === "-c" && args.length === 5) {
    const [, , path, expected, text] = args, files = (g.__files ??= {}), k = key(path, on);
    if ((files[k] ?? "") !== expected) return { code: 3, stdout: "", stderr: "" };
    files[k] = text;
    (g.__writes ??= []).push(k);
    return { code: 0, stdout: "", stderr: "" };
  }
  (g.__execs ??= []).push([command, args, on]);
  const own = g.__execFn ? await g.__execFn(command, args, on, options) : undefined;
  if (own !== undefined) { if (own instanceof Error) throw own; return own; }
  if (command === "ls" && args[0] === "-1") { const names = (g.__ls ?? {})[key(args[1], on)]; return names ? { code: 0, stdout: names.join("\n") + "\n", stderr: "" } : { code: 1, stdout: "", stderr: "no such folder" }; }
  return { code: 0, stdout: "", stderr: "" };
};
// host.js (t-053) imports it; the keeper never watches a folder.
export const watchFolder = () => { const p = new Promise(() => {}); p.cancel = () => {}; return p; };
export const hc = async (args = []) => {
  (g.__hcs ??= []).push(args);
  await Promise.resolve();
  g.__onHc?.(args);
  const own = g.__hcFn ? await g.__hcFn(args) : undefined;
  if (own !== undefined) { if (own instanceof Error) throw own; return own; }
  if (args[0] === "send" && (g.__hcFail ?? []).includes(args[1])) return { code: 1, stdout: "", stderr: "refused" };
  return { code: 0, stdout: "", stderr: "" };
};

// A cx whose spawned work can be awaited: flush() settles everything spawned so far.
const pending = [];
export const cx = {
  spawn(f) { const p = Promise.resolve().then(() => f(cx)); pending.push(p); return p; },
  timer: { every() {}, after() {} },
  notify() {},
};
export async function flush() {
  for (let i = 0; i < 20; i++) {
    const batch = pending.splice(0);
    if (!batch.length) { await new Promise((r) => setTimeout(r, 0)); if (!pending.length) return; continue; }
    await Promise.race([Promise.allSettled(batch), new Promise((r) => setTimeout(r, 5))]); // a never-settling read (__hang) must not stop the clock
  }
}

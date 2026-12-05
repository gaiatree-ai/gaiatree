// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 GaiaMP Holdings LLC
// Checks the page's real save, switch and request functions (taken from index.html) in an isolated context. usage: node page_check.js <index.html>
const fs = require("fs"), vm = require("vm");
const html = fs.readFileSync(process.argv[2], "utf8");
const src = html.match(/<script>([\s\S]*?)<\/script>/g).pop().replace(/^<script>|<\/script>$/g, "");
function grab(name) {
  const i = src.indexOf("function " + name + "(");
  if (i < 0) throw new Error("no function " + name);
  let d = 0, k = src.indexOf("{", i);
  for (let p = k; p < src.length; p++) { if (src[p] === "{") d++; else if (src[p] === "}") { d--; if (d === 0) return src.slice(i, p + 1); } }
}
const names = ["jpath", "api", "japi", "jbind", "setSave", "doSave", "flushSave", "openJob", "reloadTree", "editLock", "touch", "active", "offerRejected", "restoreRejected"];
let code = names.map(grab).join("\n");
const results = [];
function check(n, ok, d) { results.push([n, !!ok, d || ""]); }
const pending = [];   // fetches the test settles by hand
const ctx = {
  console, TOKEN: "t", saveTimer: null, fitDone: null,
  $: () => ({ textContent: "", className: "" }), arr: (x) => x || [], note: (t) => { ctx.NOTE = t; }, renderAll() {}, renderSide() {}, renderPane() {}, renderChat() {}, renderCenter() {}, refreshCards() { return Promise.resolve(); },
  loadRuns() { return Promise.resolve(); }, loadClaude() { return Promise.resolve(); }, openRun() { return Promise.resolve(); }, NOTE: "",
  S: { job: "A", gen: 0, failed: {}, savePromise: null, dirty: false, saving: false, tree: { blocks: [], rev: 1 }, cl: { working: false }, measuring: false, run: null, runs: [], repById: {}, runTree: null, check: null, tests: null, selStep: null, sel: null },
  fetch(path, opt) {
    return new Promise((res) => pending.push({ path, opt, ok: (v) => res({ ok: true, status: 200, json: () => Promise.resolve(v) }), fail: (code, msg) => res({ ok: false, status: code, statusText: msg, json: () => Promise.resolve({ error: msg }) }) }));
  },
  setTimeout, clearTimeout, JSON, Promise, encodeURIComponent,
};
vm.createContext(ctx); vm.runInContext(code, ctx);
const tick = () => new Promise((r) => setImmediate(r));
process.on("exit", () => { if (!results.length || !global.__done) console.log(JSON.stringify(results.concat([["exited early (a promise never settled)", false, "after " + results.length + " checks"]]))); });
(async () => {
  const S = ctx.S;
  // 1. a save of job A is going; the user switches to B: the switch waits, and when the save fails the page stays on A with the edit kept (it is not lost)
  S.tree = { blocks: [{ id: "x" }], rev: 1 }; S.dirty = true;
  const saving = ctx.doSave(); await tick();
  check("a save is in flight", pending.length === 1 && S.saving, pending.length);
  let switched = false; const sw = ctx.openJob("B").then(() => { switched = true; }, () => {}); await tick(); await tick();
  check("switching jobs waits for the save that is going", S.job === "A" && !switched);
  pending.shift().fail(500, "disk full"); await sw;
  check("the save failed: the page stays on job A, the edit is still marked unsaved and kept", S.job === "A" && S.dirty === true && S.failed["A"] && S.failed["A"].msg === "disk full" && S.gen === 0, JSON.stringify([S.job, S.dirty, S.failed]));
  // 2. the failed edit is kept per job even when the user has already moved on (forced selection change during the save)
  S.dirty = true; S.savePromise = null; S.saving = false; pending.length = 0;
  const p2 = ctx.doSave(); await tick();
  S.job = "B"; S.gen++; pending.shift().fail(500, "offline"); await p2;
  check("a save that fails after the selection changed keeps its edit for that job (with a retry)", S.failed["A"] && S.failed["A"].msg === "offline" && S.dirty !== undefined && JSON.parse(S.failed["A"].tree).blocks[0].id === "x");
  // 3. A, then B, then A again: an answer to the first A request is dropped though the id matches
  S.job = "A"; S.gen = 1; const R1 = ctx.japi("runs"); await tick(); S.job = "B"; S.gen = 2; S.job = "A"; S.gen = 3;
  pending.shift().ok([1]); let stale = false; await R1.catch((e) => { stale = !!e.stale; });
  check("an answer from an earlier selection of the same job is dropped (generation counter)", stale);
  // 4. a deferred action is bound to the job it started on
  S.job = "A"; S.gen = 4; const J = ctx.jbind(); S.job = "B"; S.gen = 5; const r4 = J("check"); await tick();
  check("a bound action asks for the job it started on, not the job selected later", pending.length && pending[pending.length - 1].path.indexOf("/api/job/A/check") === 0, pending.map((p) => p.path).join(","));
  pending.shift().ok({}); let s4 = false; await r4.catch((e) => { s4 = !!e.stale; }); check("...and its answer is dropped when the user has moved on", s4);
  // 5. flushSave waits for an outstanding save
  S.job = "A"; S.gen = 6; S.dirty = true; S.savePromise = null; S.saving = false; pending.length = 0;
  ctx.doSave(); await tick(); let flushed = false; const fl = ctx.flushSave().then(() => { flushed = true; }, () => { flushed = "failed"; }); await tick(); await tick();
  check("flushSave waits for the save in flight", flushed === false); pending.shift().ok({ rev: 2 }); await fl;
  check("...and finishes when it succeeds", flushed === true && S.dirty === false);
  // 6. HTTP 409 on a save: the server's cards come back, the rejected edit is kept, and one click puts it back on top of the new revision and saves it
  S.job = "A"; S.gen = 7; S.tree = { blocks: [{ id: "mine" }], rev: 1 }; S.dirty = true; S.savePromise = null; S.saving = false; S.saveBad = false; pending.length = 0; S.failed = {};
  const p6 = ctx.doSave(); await tick(); pending.shift().fail(409, "These cards were changed elsewhere"); await p6; await tick();
  check("a 409 asks the server for its cards again", pending.length === 1 && pending[0].path.indexOf("/tree") > 0, pending.map((p) => p.path).join(","));
  pending.shift().ok({ blocks: [{ id: "theirs" }], rev: 2 }); await tick(); await tick(); await tick();
  check("a 409 keeps the rejected edit (not lost on reload) and shows it with a retry", S.rej && S.rej["A"] && JSON.parse(S.rej["A"].tree).blocks[0].id === "mine" && S.saveBad === true && S.tree.blocks[0].id === "theirs" && S.dirty === false, JSON.stringify([S.rej, S.saveBad, S.tree]));
  pending.length = 0; ctx.restoreRejected(); await tick();
  const put = pending[0];
  check("the retry puts the kept edit on top of the new revision and saves it", put && put.opt && put.opt.method === "PUT" && JSON.parse(put.opt.body).blocks[0].id === "mine" && JSON.parse(put.opt.body).rev === 2 && !S.rej["A"], JSON.stringify([put && put.opt, S.rej]));
  if (put) put.ok({ rev: 3 }); await tick(); await tick();
  global.__done = 1; console.log(JSON.stringify(results));
})().catch((e) => { console.log(JSON.stringify([["page check crashed", false, String(e && e.stack || e)]])); });

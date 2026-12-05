// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 GaiaMP Holdings LLC
// Checks of the page's first minute (taken from index.html, run on a plain stand-in for the page): the run list's dates, the tab a job opens on, the note for a job a Claude Code chat builds.
// usage: node page_check_f.js <index.html>   prints a JSON list of [name, ok, detail]
const fs = require("fs"), vm = require("vm");
const html = fs.readFileSync(process.argv[2], "utf8");
const src = html.match(/<script>([\s\S]*?)<\/script>/g).pop().replace(/^<script>|<\/script>$/g, "");
function grab(name) {
  const i = src.indexOf("function " + name + "(");
  if (i < 0) throw new Error("no function " + name);
  let d = 0, k = src.indexOf("{", i);
  for (let p = k; p < src.length; p++) { if (src[p] === "{") d++; else if (src[p] === "}") { d--; if (d === 0) return src.slice(i, p + 1); } }
}
const results = [];
function check(n, ok, d) { results.push([n, !!ok, d === undefined ? "" : String(d).slice(0, 300)]); }
function h(tag, props) {
  const e = { tag, props: props || {}, kids: [], get text() { return this.props.text || ""; } };
  e.appendChild = (c) => { e.kids.push(c); return c; };
  for (let i = 2; i < arguments.length; i++) { const c = arguments[i]; if (c == null) continue; e.kids.push(typeof c === "string" ? { tag: "#text", props: { text: c }, kids: [], text: c } : c); }
  return e;
}
function all(e, out = []) { out.push(e); (e.kids || []).forEach((k) => all(k, out)); return out; }
function texts(e) { return all(e).map((x) => (x.props && x.props.text) || "").filter(Boolean).join(" "); }
const pending = [];
const ctx = {
  console, h, arr: (x) => (Array.isArray(x) ? x : []), note() {}, renderAll() {}, renderSide() {}, renderPane() {}, renderChat() {}, renderCenter() {}, refreshCards() { return Promise.resolve(); }, loadRuns() { return Promise.resolve(); },
  openRun() { return Promise.resolve(); }, offerRejected() {}, setSave() {}, flushSave() { return Promise.resolve(); }, fitDone: null, ENTERED: 0, TREE: null, DATA: null,
  japi(p) { return Promise.resolve(p === "tree" ? ctx.TREE : {}); },
  loadClaude() { ctx.S.cl.data = ctx.DATA; return Promise.resolve(); },
  enterBuild() { ctx.ENTERED++; ctx.S.mode = "build"; },
  S: { job: "A", gen: 0, failed: {}, savePromise: null, dirty: false, saving: false, tree: null, cl: { working: false, data: null }, measuring: false, run: null, runs: [], repById: {}, runTree: null, check: null, tests: null, selStep: null, sel: null, mode: "run", screen: "chat", runId: null },
  setTimeout, clearTimeout, JSON, Promise, Date, document: { hidden: false }, ASKED: [], PANES: 0, CHATS: [],
  jbind() { const job = ctx.S.job; return (p) => { ctx.ASKED.push([job, p]); return ctx.ANSWER(job, p); }; }, ANSWER() { return Promise.resolve(null); },
};
vm.createContext(ctx); vm.runInContext(["niceTime", "listCount", "nothingToRunNode", "compilerNode", "openJob", "grantsText", "compilerTick"].map(grab).join("\n"), ctx);
const S = ctx.S;
const plan = (n) => ({ plan: { things: Array.from({ length: n }, (_, i) => ({ id: "t" + i, name: "Thing " + i })) } });

check("f1 a missing or unreadable time shows no date (never Dec 31 or 1970)", ["", null, undefined, "garbage", "1969-12-31T19:00:00", "1970-01-01T00:00:00"].every((t) => ctx.niceTime(t) === ""), JSON.stringify(["", null, "garbage", "1969-12-31T19:00:00"].map(ctx.niceTime)));
check("f1 a real time still shows its date", /Dec/.test(ctx.niceTime("2026-12-05T16:52:24")), ctx.niceTime("2026-12-05T16:52:24"));

check("f2 a job a Claude Code chat builds gets a note: that chat is building it, its progress shows here, the box starts a separate Claude pass",
  (() => { const t = texts(ctx.compilerNode({ compiler: true })); return /A Claude Code chat on this computer is building this job/.test(t) && /progress shows here/.test(t) && /separate Claude pass/.test(t); })(), texts(ctx.compilerNode({ compiler: true })));
check("f2 an older job (no field) or one made on the page gets no note", ctx.compilerNode({}) === null && ctx.compilerNode({ compiler: false }) === null && ctx.compilerNode(null) === null && ctx.compilerNode({ compiler: "yes" }) === null);

S.cl.data = plan(9);
const n9 = ctx.nothingToRunNode(), link = all(n9).filter((e) => e.tag === "a")[0];
check("f3 'nothing to run yet' says the saved list (9 things) is on the Build with Claude tab and links to it", /saved list of 9 things/.test(texts(n9)) && link && link.props.text === "Build with Claude" && link.props.onclick === ctx.enterBuild, texts(n9));
S.cl.data = plan(0);
check("f3 with no saved list it keeps the old words (switch to Build with Claude and ask Claude to build it)", /Switch to Build with Claude and ask Claude to build it/.test(texts(ctx.nothingToRunNode())) && all(ctx.nothingToRunNode()).every((e) => e.tag !== "a"));

const g5 = ctx.grantsText("GRANTS: write only in C:/j/work, C:/out | programs: none | network: no | browser: none (only the engine's own model calls)");
check("f5 the page names every granted folder besides the work folder (the line lists each folder once)", /and in C:\/out/.test(g5), g5);
check("f5 with only the work folder it names no other", !/and in/.test(ctx.grantsText("GRANTS: write only in C:/j/work | programs: none | network: no | browser: none (x)")));
(async () => {
  const open = async (tree, data, runId, mode) => { ctx.TREE = tree; ctx.DATA = data; ctx.ENTERED = 0; S.mode = mode || "run"; S.runId = null; S.tree = null; S.cl.data = null; await ctx.openJob("A", runId); return ctx.ENTERED; };
  check("f4 a job with a saved list and no cards opens on Build with Claude", (await open({ blocks: [], rev: 1 }, plan(9))) === 1 && S.mode === "build", S.mode);
  check("f4 a job with no saved list stays on Run on your model", (await open({ blocks: [], rev: 1 }, plan(0))) === 0 && S.mode === "run");
  check("f4 a job with cards stays on Run on your model, whatever its list", (await open({ blocks: [{ id: "a" }], rev: 1 }, plan(9))) === 0 && S.mode === "run");
  // the refresh for a job a Claude Code chat builds (compilerTick, every 3 seconds)
  check("f6 the page reads a chat-built job again every 3 seconds", /setInterval\(compilerTick,\s*3000\)/.test(src));
  const tick = async (d, answer, before, mid) => { S.job = "A"; S.gen = 1; S.dirty = false; S.saving = false; S.cl = { working: false, loading: false, data: d }; S.tree = { rev: 1, blocks: [] }; ctx.ASKED = []; ctx.CHATS = [];
    ctx.renderPane = () => {}; ctx.renderChat = (f) => ctx.CHATS.push(f); ctx.loadClaude = () => { if (mid) mid(); return Promise.resolve(); }; ctx.ANSWER = (job, p) => Promise.resolve(answer); if (before) before();
    ctx.compilerTick(); await new Promise((r) => setTimeout(r, 20)); return S.tree.rev; };
  check("f6 a job made on the page is not read again", (await tick({ compiler: false }, { rev: 5, blocks: [] })) === 1 && ctx.ASKED.length === 0, JSON.stringify(ctx.ASKED));
  check("f6 a chat-built job takes the newer cards and redraws the Run tab in full", (await tick({ compiler: true }, { rev: 5, blocks: [{ id: "a" }] })) === 5 && ctx.CHATS.indexOf(true) >= 0, JSON.stringify([S.tree.rev, ctx.CHATS]));
  check("f6 an older answer never replaces newer cards", (await tick({ compiler: true }, { rev: 1, blocks: [] }, () => { S.tree = { rev: 3, blocks: [] }; })) === 3);
  check("f6 an answer that arrives after a switch to another job is dropped", (await tick({ compiler: true }, { rev: 9, blocks: [] }, null, () => { S.job = "B"; })) === 1 && ctx.ASKED.every((x) => x[0] === "A"), JSON.stringify(ctx.ASKED));
  check("f6 nothing is read while an edit is unsaved or saving", (await tick({ compiler: true }, { rev: 9, blocks: [] }, () => { S.dirty = true; })) === 1 && (await tick({ compiler: true }, { rev: 9, blocks: [] }, () => { S.saving = true; })) === 1 && ctx.ASKED.length === 0);
  check("f6 a save that starts during the read keeps its cards", (await tick({ compiler: true }, { rev: 9, blocks: [] }, null, () => { S.saving = true; })) === 1);
  const late = async (change) => { S.job = "A"; S.gen = 1; S.dirty = false; S.saving = false; S.cl = { working: false, loading: false, data: { compiler: true } }; S.tree = { rev: 1, blocks: [] };
    ctx.loadClaude = () => Promise.resolve(); ctx.ANSWER = () => { change(); return Promise.resolve({ rev: 9, blocks: [] }); }; ctx.compilerTick(); await new Promise((r) => setTimeout(r, 20)); return S.tree.rev; };
  check("f6 cards that arrive after a switch to another job are dropped", (await late(() => { S.job = "B"; })) === 1);
  check("f6 cards that arrive while a save is running or an edit is unsaved are dropped", (await late(() => { S.saving = true; })) === 1 && (await late(() => { S.dirty = true; })) === 1);
  global.__done = 1; console.log(JSON.stringify(results));
})().catch((e) => { console.log(JSON.stringify(results.concat([["page check crashed", false, String(e && e.stack || e)]]))); });

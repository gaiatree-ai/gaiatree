// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 GaiaMP Holdings LLC
// Checks of the page's own functions for the notes, the waiting disputes, the loop screen, the test marks and the field labels (taken from index.html, run on a plain stand-in for the page).
// usage: node page_check_e.js <index.html>   prints a JSON list of [name, ok, detail]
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
// a stand-in for h(): a plain tree
function h(tag, props) {
  const e = { tag, props: props || {}, kids: [], get text() { return this.props.text || ""; } };
  e.appendChild = (c) => { e.kids.push(c); return c; };
  for (let i = 2; i < arguments.length; i++) { const c = arguments[i]; if (c == null) continue; e.kids.push(typeof c === "string" ? { tag: "#text", props: { text: c }, kids: [], text: c } : c); }
  return e;
}
function all(e, out = []) { out.push(e); (e.kids || []).forEach((k) => all(k, out)); return out; }
function texts(e) { return all(e).map((x) => x.props && x.props.text ? x.props.text : "").filter(Boolean); }
const names = ["roomText", "resultsChanged", "openLoop", "loopById", "notesBlock", "settleNote", "resolveDispute", "loopNodes", "arr", "fmt"];
const calls = [];
const ctx = {
  h, arr: (x) => (Array.isArray(x) ? x : []), fmt: (n) => (n == null ? "" : String(n)), NL: "\n", console,
  S: { job: "A", jobs: [{ id: "A" }, { id: "B" }], lp: { loops: [{ id: "l1", job: "B" }, { id: "l2", job: "A" }, { id: "l3", job: "GONE" }] }, screen: "chat", cl: { open: {} } },
  renderCenter() {}, loopsNow() {}, renderAll() { calls.push("renderAll"); }, openJob(id, run, keep) { calls.push(["openJob", id, run, keep]); return Promise.resolve(); }, refreshCards() { calls.push("refreshCards"); return Promise.resolve(); },
  japi(p, b) { calls.push(["japi", p, b]); return Promise.resolve({}); }, loadTests() { return Promise.resolve(); }, loadClaude() { return Promise.resolve(); }, note() {}, niceTime: (t) => "at " + t,
  foldNode: (k, t, rows) => ({ tag: "fold", props: { text: t }, kids: rows || [] }), workingNode: (t) => ({ tag: "working", props: { text: t }, kids: [] }), replyNode: (t) => ({ tag: "reply", props: { text: t }, kids: [] }), money: (c) => "$" + Number(c || 0).toFixed(2),
};
vm.createContext(ctx); vm.runInContext(names.map(grab).join("\n"), ctx);
const S = ctx.S;

// 3d the field label
check("3d roomText: a cap of 40 tokens reads as about 27 words and says longer text is cut", ctx.roomText(40) === "up to about 27 words; longer text is cut", ctx.roomText(40));
check("3d roomText: no cap says nothing; a tiny cap says one word", ctx.roomText(0) === "" && ctx.roomText(1) === "up to about 1 word; longer text is cut", [ctx.roomText(0), ctx.roomText(1)]);
check("3d the page no longer shows 'room for N' on a field label", !/\(room for " \+ (f|s)\.cap/.test(src) && src.includes("roomText(f.cap)") && src.includes("roomText(s.cap)"));

// 3a a loop in the left list
S.job = "A"; ctx.openLoop("l1");
check("3a a loop of another job opens that job on the right, and the loop screen stays", calls.some((c) => Array.isArray(c) && c[0] === "openJob" && c[1] === "B" && c[3] === "loop") && S.screen === "loop", JSON.stringify(calls));
calls.length = 0; S.job = "A"; ctx.openLoop("l2"); check("3a a loop of the job already open does not reopen it", !calls.some((c) => Array.isArray(c) && c[0] === "openJob"), JSON.stringify(calls));
calls.length = 0; S.job = "A"; S.tree = { blocks: [1] }; S.rep = {}; S.validity = { label: "x" }; ctx.openLoop("l3");
check("3a a loop whose job is gone clears the right side: never another job's cards or validity line", S.job === null && S.tree === null && S.validity === null && S.rep === null, JSON.stringify([S.job, S.tree, S.validity]));
check("3a openJob can keep the loop screen (source)", /function openJob\(id, runId, keepScreen\)/.test(src) && src.includes('S.screen = keepScreen || "chat"'));

// 3c the marks on the cards
calls.length = 0; S.sigX = undefined; ctx.resultsChanged("sigX", "a"); check("3c the first sight of the results fetches nothing", !calls.includes("refreshCards"));
ctx.resultsChanged("sigX", "a"); check("3c the same results fetch nothing", !calls.includes("refreshCards"));
ctx.resultsChanged("sigX", "b"); check("3c changed results fetch the cards report again, so the marks are not left at 'tests ?/14'", calls.includes("refreshCards"), JSON.stringify(calls));
check("3c the Tests tab and the Claude poll both watch the results (source)", src.includes('resultsChanged("resSig"') && src.includes('resultsChanged("valSig"'));

// 1b and 3b the top of the Tests tab
function view(extra) { return Object.assign({ tests: [], unsure: [] }, extra); }
const rows = [{ id: "t1", card: "c1", card_name: "Read the saved list", name: "counts rows", status: "disputed", expected: "status ok", dispute: { why: "the description never says that" } }, { id: "t2", card: "c1", card_name: "x", name: "fine", status: "pass" }];
const notes = [{ id: "n1", card: "c1", card_name: "Read the saved list", reason: "What happens when the list is empty?", settled: false }, { id: "n2", card: "c2", card_name: "Add a row", reason: "One row or many?", settled: true, settled_at: "2026-12-04T10:00:00" }];
const box = h("div"); ctx.notesBlock(box, view({ tests: rows, unsure: notes }));
const T = texts(box), btn = (t) => all(box).filter((x) => x.tag === "button" && x.props.text === t);
check("3b a dispute waiting for the user is at the top of the Tests tab, with its reason and Accept and Reject", T.some((x) => x.includes("waiting for your decision")) && T.some((x) => x.includes("the description never says that")) && btn("Accept (drop the test)").length === 1 && btn("Reject (it counts again)").length === 1, T.join(" | "));
check("3b ...and the buttons use the existing accept and reject action", (() => { calls.length = 0; btn("Accept (drop the test)")[0].props.onclick(); return calls.some((c) => c[0] === "japi" && c[1] === "tests/dispute/resolve" && c[2].id === "t1" && c[2].action === "accept"); })(), JSON.stringify(calls));
check("1b the open notes come after the disputes and before the settled ones, under a heading that says they block validation", (() => { const i1 = T.findIndex((x) => x.includes("waiting for your decision")), i2 = T.findIndex((x) => x.includes("could not be decided")), i3 = T.findIndex((x) => x.includes("Left untested by you")); return i1 >= 0 && i2 > i1 && i3 > i2; })() && T.filter((x) => x === "they block validation").length === 2, T.join(" | "));
check("1b each open note shows the card's name (not its id), the reason and a button 'Leave untested'", T.includes("Read the saved list") && T.includes("What happens when the list is empty?") && btn("Leave untested").length === 1 && !T.includes("c1"), T.join(" | "));
check("1b 'Leave untested' settles that note through the new route", (() => { calls.length = 0; btn("Leave untested")[0].props.onclick(); return calls.some((c) => c[0] === "japi" && c[1] === "tests/note/settle" && c[2].id === "n1" && c[2].settled === true); })(), JSON.stringify(calls));
check("1b settled notes are listed below with Reopen, which opens that note again", T.includes("Add a row") && btn("Reopen").length === 1 && (() => { calls.length = 0; btn("Reopen")[0].props.onclick(); return calls.some((c) => c[1] === "tests/note/settle" && c[2].id === "n2" && c[2].settled === false); })(), T.join(" | "));
const empty = h("div"); ctx.notesBlock(empty, view()); check("1b with no notes and no disputes the block adds nothing", empty.kids.length === 0);
check("1b the old 'Could not be tested' list at the bottom is gone (source)", !src.includes('"Could not be tested"'));

// the loop's list: the notes stage
const L = { state: "running", after_turn: "t", stages: [{ kind: "notes", notes: 2, changed: ["Read the saved list", "Add a row"], reply: "done", steps: [{ text: "Saved the card", detail: "" }] }], stage: { name: "answering", notes: 2 }, round: 0, fix_rounds: 3, passes: 2, cost: 0.1 };
const nodes = ctx.loopNodes(L), nt = nodes.map((x) => x.props.text);
check("1a the loop's list shows the notes pass as its own line in plain words", nt.some((x) => x === "Claude made 2 cards say what the tests could not tell: Read the saved list, Add a row"), nt.join(" | "));
check("1a ...and while it runs it says what it is doing", nt.some((x) => x.startsWith("Claude is making cards say what the tests could not tell - 2 notes")), nt.join(" | "));
const n0 = ctx.loopNodes({ state: "running", after_turn: "t", stages: [{ kind: "notes", notes: 1, changed: [] }], round: 0, fix_rounds: 3 }).map((x) => x.props.text);
check("1a a notes pass that changed nothing says so", n0.some((x) => x === "Claude read 1 note the tests could not decide and changed no cards"), n0.join(" | "));
global.__done = true; console.log(JSON.stringify(results));

// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 GaiaMP Holdings LLC
// Checks of the page's fill-in stop and the Tests tab refresh (taken from index.html, run on a plain stand-in for the page).
// usage: node page_check_i.js <index.html>   prints a JSON list of [name, ok, detail]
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
const els = {}; const elOf = (id) => els[id] || (els[id] = { id, value: "", hidden: false, disabled: false, placeholder: "", scrollTop: 0 });
const sent = []; const loads = { renders: 0 };
const names = ["roomText", "fillBox", "renderComposer", "scrollParent", "loadTests", "arr", "readyNode"];
const ctx = {
  h, arr: (x) => (Array.isArray(x) ? x : []), console, NL: "\n", JSON, Promise,
  $: elOf, clear() {}, stopButtons: () => [], sendAnswer(word, text, label, values) { sent.push({ word, text, label, values }); },
  renderValidity() {}, resultsChanged() {}, note() {}, fmt: (x) => String(x),
  S: { job: "A", mode: "run", screen: "chat", fill: {}, runId: "r1", replay: false, run: null, cl: { info: null, working: false } },
  active() { return !!(ctx.S.run && !ctx.S.replay && (ctx.S.run.alive || ctx.S.run.status === "running")); },
  waiting() { return !!(ctx.S.run && !ctx.S.replay && ctx.S.run.waiting); },
  document: { body: {} }, getComputedStyle: () => ({ overflowY: "auto" }),
  renderTests() { loads.renders++; }, japi: () => Promise.resolve(ctx.REPLY),
  REPLY: null,
};
let code = names.map(grab).join("\n");
vm.createContext(ctx); vm.runInContext(code, ctx);
const tick = () => new Promise((r) => setImmediate(r));
(async () => {
  const S = ctx.S;
  // ---- the fill-in box
  const fields = [{ name: "Pick", ask: "Which item number do you want?", optional: false }, { name: "Note", ask: "Anything to add?", optional: true }, { name: "Raw", cap: 40 }];
  S.run = { waiting: { gate_kind: "fill", occurrence: 3, fields } };
  const box = ctx.fillBox({ fields });
  const nodes = all(box);
  const askq = nodes.filter((n) => n.props && n.props["class"] === "askq"), lbl = nodes.filter((n) => n.props && n.props["class"] === "lbl");
  check("a field's question is shown in the plain question style (not the small capitals label)", askq.length === 2 && askq[0].props.text === "Which item number do you want?", askq.map((n) => n.props.text).join(" | "));
  check("an optional field's question carries '(optional)'", askq[1].props.text === "Anything to add? (optional)", askq[1].props.text);
  check("a bare slot name keeps the label style, with its room text", lbl.length === 1 && /^Raw \(up to about/.test(lbl[0].props.text), lbl.map((n) => n.props.text).join(" | "));
  check("the page css gives the question normal case, not capitals", /\.askq \{[^}]*text-transform: none/.test(html) && /\.lbl \{[^}]*text-transform: uppercase/.test(html), "");
  const go = nodes.filter((n) => n.tag === "button" && n.props.text === "Continue")[0]; const tas = nodes.filter((n) => n.tag === "textarea");
  check("Continue is off while a required field is empty", go.disabled === true, go.disabled);
  tas[0].value = "2"; tas[0].oninput(); check("Continue is off while the other required field (no optional mark) is empty", go.disabled === true, go.disabled);
  tas[2].value = "x"; tas[2].oninput();
  check("Continue works with the optional field empty once every required field has text", go.disabled === false, go.disabled);
  go.onclick();
  check("the answer is sent with the empty optional field as an empty text, and the chat line lists slot names only", sent.length === 1 && sent[0].word === "fill" && sent[0].values.Note === "" && sent[0].values.Pick === "2" && sent[0].label === "Filled in: Pick, Note, Raw", JSON.stringify(sent[0]));
  S.fill = {}; S.run = { waiting: { gate_kind: "fill", occurrence: 4, fields: [{ name: "A", ask: "Q?", optional: true }] } }; const box2 = ctx.fillBox({}); const go2 = all(box2).filter((n) => n.tag === "button")[0];
  check("a stop whose only field is optional can be continued at once", go2.disabled === false, go2.disabled);
  // ---- the message box under the stop
  S.run = { waiting: { gate_kind: "fill", occurrence: 3, fields }, alive: false, status: "waiting" };
  ctx.renderComposer();
  check("at a fill-in stop the message box says to use the fields and is switched off, as is Send", elOf("msg").placeholder === "Fill in the fields above" && elOf("msg").disabled === true && elOf("sendBtn").disabled === true, JSON.stringify([elOf("msg").placeholder, elOf("msg").disabled, elOf("sendBtn").disabled]));
  S.run = { waiting: { gate_kind: "gate", occurrence: 1 }, alive: false, status: "waiting" }; ctx.renderComposer();
  check("at a yes/no stop it still says 'Advice for this approval step' and takes advice", elOf("msg").placeholder === "Advice for this approval step" && elOf("msg").disabled === false && elOf("sendBtn").disabled === false, JSON.stringify([elOf("msg").placeholder, elOf("msg").disabled]));
  // ---- the Tests tab: drawn again only when the reply differs, and the scroll position stays
  const pane = { scrollTop: 0, scrollHeight: 2000, clientHeight: 500, parentNode: null }; const tb = { parentNode: pane }; els.testsBox = tb;
  S.tab = "tests"; S.tests = null; ctx.REPLY = { tests: [], totals: { tests: 0 }, n: 1 };
  await ctx.loadTests(); check("the first reply draws the tab", loads.renders === 1 && S.tests === ctx.REPLY, loads.renders);
  await ctx.loadTests(); await ctx.loadTests();
  check("the same reply again (the two-second timer) does not redraw", loads.renders === 1, loads.renders);
  ctx.REPLY = { tests: [], totals: { tests: 0 }, n: 1 };
  await ctx.loadTests(); check("a new reply with the same text does not redraw either", loads.renders === 1, loads.renders);
  ctx.REPLY = { tests: [], totals: { tests: 1 }, n: 2 }; pane.scrollTop = 321;
  let seenTop = -1; ctx.renderTests = () => { loads.renders++; seenTop = pane.scrollTop; pane.scrollTop = 0; };   // a redraw empties the box: the scroll jumps up
  await ctx.loadTests(); check("a reply that differs redraws once and the scroll position is put back", loads.renders === 2 && pane.scrollTop === 321, JSON.stringify([loads.renders, pane.scrollTop, seenTop]));
  S.cl.working = true; await ctx.loadTests(); check("a change in whether Claude is working redraws too (the buttons depend on it)", loads.renders === 3, loads.renders);
  // ---- the readiness panel: an unknown sign-in is "could not tell", never "Yes"
  const rd = (si) => { S.ready = { claude: { installed: true, signed_in: si }, model_server: { reachable: true, host: "h" }, model: { present: true, name: "m" }, claude_max_usd: 3, claude_max_minutes: 45 }; return all(ctx.readyNode()).map((n) => (n.props && n.props.text) || "").filter(Boolean); };
  let tx = rd(null);
  check("an unknown sign-in state reads 'Could not tell', not 'Yes'", tx.some((t) => /^Could not tell: Claude Code/.test(t)) && !tx.some((t) => /^Yes: Claude Code/.test(t)), tx.join(" | "));
  tx = rd(true); check("a known sign-in still reads 'Yes: Claude Code is installed and signed in.'", tx.includes("Yes: Claude Code is installed and signed in."), tx.join(" | "));
  tx = rd(false); check("a known 'not signed in' still reads No", tx.some((t) => /^No: Claude Code is installed but not signed in/.test(t)), tx.join(" | "));
  global.__done = true; console.log(JSON.stringify(results));
})().catch((e) => { console.log(JSON.stringify(results.concat([["page_check_i.js threw", false, String(e && e.stack || e).slice(0, 300)]]))); });

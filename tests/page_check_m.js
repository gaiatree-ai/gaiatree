// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 GaiaMP Holdings LLC
// Checks of the page's own functions for ready-made steps (taken from index.html, run on a plain stand-in for the page).
// usage: node page_check_m.js <index.html>   prints a JSON list of [name, ok, detail]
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
function texts(e) { return all(e).map((x) => (x.props && x.props.text) || "").filter(Boolean); }
const names = ["isReadyCard", "readyTitle", "readyLines", "readyStepNode", "repOf", "arr"];
const ctx = { h, arr: (x) => (Array.isArray(x) ? x : []), S: { repById: {} }, console };
vm.createContext(ctx); vm.runInContext(names.map(grab).join("\n"), ctx);
const S = ctx.S;

const ready = { id: "c1", tool: { name: "@check_text", does: "x" }, type: "tool" };
const plain = { id: "c2", tool: { name: "check_it", does: "x" }, type: "tool" };
check("m1 a tool name that starts with @ is a ready-made card, any other is not", ctx.isReadyCard(ready) === true && ctx.isReadyCard(plain) === false && ctx.isReadyCard({ id: "c3" }) === false && ctx.isReadyCard(null) === false);
check("m2 the title is the plain name from the server's report", (S.repById.c1 = { ready: { title: "Check text", settings: [{ label: "Most words", value: "5" }, { label: "Must not contain", value: '"a"; "b"' }] } }, ctx.readyTitle(ready) === "Check text"));
delete S.repById.c1;
check("m2 with no report yet the title is made from the step's name", ctx.readyTitle(ready) === "check text" && ctx.readyTitle({ id: "z", tool: { name: "@save_text" } }) === "save text");
S.repById.c1 = { ready: { title: "Check text", settings: [{ label: "Most words", value: "5" }, { label: "Must not contain", value: '"a"; "b"' }] } };
check("m3 the settings are listed in plain words, label then value", JSON.stringify(ctx.readyLines(ready)) === JSON.stringify(["Most words: 5", 'Must not contain: "a"; "b"']), ctx.readyLines(ready));
const n = ctx.readyStepNode(ready), tx = texts(n);
check("m4 the card shows 'Ready-made step: <plain name>', says no samples are needed and lists each setting", tx[0] === "Ready-made step: Check text" && tx.some((t) => /needs no samples/.test(t)) && tx.includes("Most words: 5") && tx.includes('Must not contain: "a"; "b"'), tx);
S.repById.c1 = { ready: { title: "Check text", settings: [] } };
check("m5 a card with no settings says so", texts(ctx.readyStepNode(ready)).includes("No settings yet"), texts(ctx.readyStepNode(ready)));
delete S.repById.c1;
check("m5 before the server has reported, the card still shows its name and no settings, and nothing throws", texts(ctx.readyStepNode(ready))[0] === "Ready-made step: check text" && ctx.readyLines(ready).length === 0);
check("m6 the page never uses innerHTML", !/innerHTML/.test(html));
check("m7 the canvas card names the step in its tool chip and the Tests tab says what covers it", /isReadyCard\(b\) \? "Ready-made step: " \+ readyTitle\(b\)/.test(src) && /rcs\[c\]/.test(src) && /\.covered/.test(src));
check("m8 the edit panel shows the settings as read-only text, not as fields to edit", /Its settings are kept in the card's set field and are shown here, not edited/.test(src));
check("m9 no em or en dash in the functions added", !/[\u2013\u2014]/.test(names.slice(0, 4).map(grab).join("")));
console.log(JSON.stringify(results));

// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 GaiaMP Holdings LLC
// Checks of the page's parts for a write card that fills fields ("LLM fills") and for a write card with lines (taken from index.html, run on a plain stand-in for the page).
// usage: node page_check_l.js <index.html>   prints a JSON list of [name, ok, detail]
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
const ctx = { h, console, NL: "\n", JSON, Object, Number, Math, String, TYPES: { tool: "Tool step", pick: "LLM picks", write: "LLM writes", gate: "You decide" },
  S: { selStep: null }, selectStep() {}, touch() {}, renderCards() {}, $: () => null };
const names = ["arr", "fmt", "kindOf", "isFills", "kindText", "fieldForm", "fieldLines", "filledText", "rowNode"];
vm.createContext(ctx); vm.runInContext(names.map(grab).join("\n"), ctx);
const F = [{ name: "Label", kind: "text", maxWords: 4, means: "a short name" }, { name: "Qty", kind: "number", means: "how many" },
  { name: "Due", kind: "date", optional: true, means: "the due date" }, { name: "Kind", kind: "choice", choices: ["small", "large"], means: "the size" }, { name: "Rush", kind: "yesno", means: "urgent or not" }];
const fills = { id: "f", label: "Fill", type: "write", fields: F }, plain = { id: "w", label: "W", type: "write" }, pick = { id: "p", label: "P", type: "pick" };
check("a write card with fields is labeled LLM fills where the kind is shown", ctx.kindText(fills) === "LLM fills", ctx.kindText(fills));
check("a write card without fields (or with an empty list) is still LLM writes; picks and tools are as before", ctx.kindText(plain) === "LLM writes" && ctx.kindText(Object.assign({}, plain, { fields: [] })) === "LLM writes" && ctx.kindText(pick) === "LLM picks" && ctx.kindText({ type: "tool", tool: {} }) === "Tool step", ctx.kindText(plain));
check("fields on a pick card do not make it an LLM fills card", ctx.kindText({ type: "pick", fields: F }) === "LLM picks", "");
const lines = ctx.fieldLines(fills);
check("the detail lists each field: name, form in plain words (choices, optional) and what it means",
  lines.length === 5 && lines[0] === "Label - one line of text, at most 4 words - a short name" && lines[1] === "Qty - a number - how many" && lines[2] === "Due - a date written as YYYY-MM-DD (optional) - the due date" && lines[3] === "Kind - exactly one of: small, large - the size" && lines[4] === "Rush - yes or no - urgent or not", lines.join(" | "));
check("a text field with no maxWords reads 12 words, as the engine does", ctx.fieldForm({ name: "A", kind: "text" }) === "one line of text, at most 12 words", ctx.fieldForm({ name: "A", kind: "text" }));
check("filled values are shown by name, an empty one as (empty)", ctx.filledText({ Label: "blue box", Qty: "12", Due: "" }) === "Label = blue box; Qty = 12; Due = (empty)", ctx.filledText({ Label: "blue box", Qty: "12", Due: "" }));
const rowOf = (e) => all(ctx.rowNode({ i: 0, e })).filter((n) => n.props && n.props["class"] === "rs")[0].props.text;
check("a run's step shows the filled values, and a card without fields shows its answer as before",
  rowOf({ label: "Fill", result: "{\"Label\":\"x\"}", fields: { Label: "blue box", Qty: "12" }, llm: { in: 1, out: 1, seconds: 1 } }) === "Label = blue box; Qty = 12" && rowOf({ label: "W", result: "fine now", llm: { in: 1, out: 1, seconds: 1 } }) === "fine now", rowOf({ label: "Fill", result: "x", fields: { Label: "blue box" }, llm: {} }));
// the edit form's own code (it needs the whole page to run, so it is read as text)
check("the card list tag and the detail use the same kind text", /text: kindText\(b\) \}\)\);/.test(src) && /row\(w, "Type", \[kindText\(b\)/.test(src), "");
check("the detail shows the fields of a fills card and the lines of a card with lines above 1", /if \(isFills\(b\)\) row\(w, "Fields", fieldLines\(b\)\)/.test(src) && /Number\(b\.lines\) > 1\) row\(w, "Lines"/.test(src), "");
check("the edit form has a lines box (1 to 100) for a write card without fields, and lists the fields (read-only) for a fills card", /Lines the answer may have \(1 to 100/.test(src) && /type: "number", min: "1", max: "100"/.test(src) && /The builder sets the fields/.test(src), "");
check("the lines box keeps lines out of the card when it is 1 (so an old card is not changed)", /if \(n > 1\) b\.lines = n; else delete b\.lines;/.test(src), "");
check("moving a card off the write type drops its fields and lines", /if \(ty\.value !== "write"\) \{ delete b\.fields; delete b\.lines; \}/.test(src), "");
check("the step pane and the one-card test show the filled fields", /step\.fields\)/.test(src) && /o\.event\.fields \? filledText\(o\.event\.fields\)/.test(src), "");
check("the page still never uses innerHTML", !/innerHTML/.test(html), "");
console.log(JSON.stringify(results));

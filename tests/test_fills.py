# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Tests for a write card that fills several fields ("LLM fills": a write card with `fields`) and for `lines` on a write card.
# Plain Python, no framework: python tests/test_fills.py. Needs no dashboard and no real model: a small fake model server (an Ollama-style one and an
# OpenAI-style one, the way Lemonade speaks) answers and records what it was sent. The page checks run through Node (page_check_l.js) when Node is installed.
import json, os, re, shutil, subprocess, sys, threading, http.server, socketserver, time, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _gt
ROOT = _gt.tempdir("gt_fills_"); POC = _gt.ROOT; JOBS = os.path.join(ROOT, "jobs"); os.makedirs(JOBS)
DASH = os.path.join(POC, "dashboard"); RUNNER = os.path.join(POC, "runner.py")
sys.path.insert(0, POC); sys.path.insert(0, DASH)
import assemble as A, runner as R, llm as LLM, testkit as TK, treeutil as TU
FAILS = []; PASSED = []; SKIPPED = []
def skip(name, why):
    SKIPPED.append(name); print("skip  " + name + "  <- " + why, flush=True)
def check(name, cond, detail=""):
    (PASSED if cond else FAILS).append(name)
    print(("ok    " if cond else "FAIL  ") + name + ("" if cond else "  <- " + str(detail)[:600]), flush=True)

# ---- fake model servers
REQS = []; ANSWERS = []; REFUSE = {"on": False}
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); b["_path"] = self.path
        if self.path not in ("/api/chat", "/v1/chat/completions"): self.send_error(404); return   # a server with no token counter: the engine asks once and estimates
        REQS.append(b)
        if REFUSE["on"] and ("format" in b or "response_format" in b):
            d = json.dumps({"error": "schema refused"}).encode(); self.send_response(400); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d); return
        out = ANSWERS.pop(0) if ANSWERS else "ok"
        if self.path.startswith("/v1/"): d = json.dumps({"choices": [{"message": {"content": out}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}).encode()
        else: d = json.dumps({"message": {"content": out}, "prompt_eval_count": 3, "eval_count": 2}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
srv = socketserver.TCPServer(("127.0.0.1", 0), H); PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

def settings(name, **kw):
    p = os.path.join(ROOT, "settings_%s.json" % name)
    s = {"model": "fake", "host": "http://127.0.0.1:%d" % PORT, "window": 4096}; s.update(kw)
    json.dump(s, open(p, "w")); return p
S_OLLAMA = settings("ollama"); S_OPENAI = settings("openai", runtime="openai")

def mkjob(name, tree, tools=None):
    d = os.path.join(JOBS, name)
    if os.path.exists(d): shutil.rmtree(d)
    os.makedirs(d); json.dump(tree, open(os.path.join(d, "tree.json"), "w"), indent=1)
    if tools is not None: open(os.path.join(d, "tools.py"), "w").write(tools)
    return d

def run(d, rid, *args, sett=None):
    rd = os.path.join(d, "runs", rid); os.makedirs(rd, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", GAIATREE_SETTINGS=sett or S_OLLAMA)
    cmd = [sys.executable, RUNNER, os.path.join(d, "tree.json"), d, os.path.join(rd, "state.json"), json.load(open(os.path.join(d, "tree.json")))["start"]] + list(args) + ["--events", os.path.join(rd, "events.jsonl")]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=POC, timeout=300)
    return r.returncode, r.stdout + r.stderr
def state(d, rid): return json.load(open(os.path.join(d, "runs", rid, "state.json"), encoding="utf-8"))
def events(d, rid):
    p = os.path.join(d, "runs", rid, "events.jsonl")
    return [json.loads(l) for l in open(p, encoding="utf-8")] if os.path.exists(p) else []
def W(to, when=None): return dict({"to": to}, **({"when": when} if when else {}))

FIELDS = [{"name": "Label", "kind": "text", "maxWords": 4, "means": "a short name for the item"},
          {"name": "Qty", "kind": "number", "means": "how many"},
          {"name": "Due", "kind": "date", "optional": True, "means": "the due date, when the text gives one"},
          {"name": "Kind", "kind": "choice", "choices": ["small", "large"], "means": "the size class"},
          {"name": "Rush", "kind": "yesno", "means": "whether it is urgent"}]
def fills_card(**kw):
    c = {"id": "f1", "label": "Fill the order", "type": "write", "rules": ["Read only the text."], "instruction": "Read the request and fill the fields.", "answer": "Answer as asked.",
         "fields": json.loads(json.dumps(FIELDS)), "gives": ["Label", "Qty", "Due", "Kind", "Rush"], "slots": [], "next": [W("use", "ok")]}
    c.update(kw); return c
USE = "def use(slots):\n    return 'ok', {'Echo': '|'.join(k + '=' + str(slots.get(k)) for k in ('Label', 'Qty', 'Due', 'Kind', 'Rush'))}\n"
def tree_fills(card=None):
    use = {"id": "use", "label": "Use", "type": "tool", "tool": {"name": "use", "does": "x"}, "next": [W("@end", "ok")],
           "slots": [{"name": k, "who": "tool", "from": "f1"} for k in ("Label", "Qty", "Due", "Kind", "Rush")]}
    return {"title": "t", "start": "in", "blocks": [{"id": "in", "label": "Req", "kind": "input", "value": "x", "cap": 200, "next": [W("f1")]}, card or fills_card(), use]}
GOOD = {"Label": "blue box", "Qty": 12, "Due": "2026-03-04", "Kind": "large", "Rush": "no"}

# =====================================================================  1  the engine on Ollama
d = mkjob("fills1", tree_fills(), USE)
del REQS[:]; ANSWERS[:] = [json.dumps(dict(GOOD, Extra="dropped"))]
rc, out = run(d, "r1", "--request", "Twelve blue boxes, large, due March 4 2026.")
st = state(d, "r1"); ev = events(d, "r1"); q = REQS[0] if REQS else {}
check("1 a fills run finishes and hands every field on by name (number as written, extra key dropped)", rc == 0 and st["given"]["f1"] == {"Label": "blue box", "Qty": "12", "Due": "2026-03-04", "Kind": "large", "Rush": "no"}, (out, st.get("given")))
check("1 the next step receives the fields through its slots", st["given"]["use"].get("Echo") == "Label=blue box|Qty=12|Due=2026-03-04|Kind=large|Rush=no", st["given"].get("use"))
sch = q.get("format") or {}
check("1 Ollama is sent format = an object schema with every field, all required, no extra keys", sch.get("type") == "object" and list(sch.get("properties", {})) == [f["name"] for f in FIELDS] and sch.get("required") == [f["name"] for f in FIELDS] and sch.get("additionalProperties") is False, sch)
p = sch.get("properties", {})
check("1 the schema: text and date are strings, number a number, choice an enum, yes/no an enum, the optional field also allows null",
      p["Label"]["type"] == "string" and p["Qty"]["type"] == "number" and p["Due"]["type"] == ["string", "null"] and p["Kind"]["enum"] == ["small", "large"] and p["Rush"]["enum"] == ["yes", "no"], p)
sysm = q["messages"][0]["content"]
check("1 the system text carries the generated block after the instruction and before the answer line", sysm.index("Read the request and fill the fields.") < sysm.index("Label: one line of text, at most 4 words - a short name for the item") < sysm.index("Answer as asked."), sysm)
check("1 the block: one line per field with its form in plain words and its means, then the fixed sentence", all(x in sysm for x in ("Qty: a number - how many", "Due: a date written as YYYY-MM-DD (optional) - the due date, when the text gives one", "Kind: exactly one of: small, large - the size class", "Rush: yes or no - whether it is urgent", A.FIELDS_END)), sysm)
check("1 the engine asks with the room of 24 + 2 per allowed word of the text + 10 for each other kind (24 + 8 + 40 = 72)", q["options"]["num_predict"] == 72 == A.answer_room(fills_card()), q.get("options"))
e = [x for x in ev if x["kind"] == "write"][-1]
check("1 the event carries the filled fields by name, and the run log line says LLM fills", e.get("fields") == st["given"]["f1"] and any(l.startswith("Fill the order") and "LLM fills" in l and "Qty=12" in l for l in st["log"]), (e.get("fields"), st["log"]))
check("1 the event records that the form was forced", e["llm"].get("form_forced") is True, e["llm"])

# an optional field the text does not hold: null, empty text, or missing all hand on empty text
for nm, ans in (("null", dict(GOOD, Due=None)), ("empty text", dict(GOOD, Due="")), ("left out", {k: v for k, v in GOOD.items() if k != "Due"})):
    d = mkjob("fills_opt", tree_fills(), USE); del REQS[:]; ANSWERS[:] = [json.dumps(ans)]
    rc, out = run(d, "r1", "--request", "Twelve blue boxes."); g = state(d, "r1")["given"]
    check("1 an optional field that is %s is handed on as empty text" % nm, rc == 0 and g["f1"]["Due"] == "" and g["use"]["Echo"].split("|")[2] == "Due=", (out, g.get("f1")))

# a wrong form: told in plain words, asked again with the model's own answer
d = mkjob("fills_retry", tree_fills(), USE); del REQS[:]
ANSWERS[:] = [json.dumps(dict(GOOD, Kind="medium", Qty="lots", Due="2026-02-30")), json.dumps(GOOD)]
rc, out = run(d, "r1", "--request", "Twelve blue boxes.")
um = REQS[1]["messages"][-1]["content"] if len(REQS) == 2 else ""
check("1 a wrong form is asked again, and the model is told each wrong field in plain words", rc == 0 and len(REQS) == 2 and "Kind is not one of: small, large" in um and "Qty is not a number" in um and "Due is not a real date written as YYYY-MM-DD" in um, (um, out))
check("1 the retry sends the model's own answer back first", REQS[1]["messages"][-2]["role"] == "assistant" and "medium" in REQS[1]["messages"][-2]["content"], REQS[1]["messages"][-2:])
ev = events(d, "r1"); check("1 every try is its own event with its tokens", len([x for x in ev if x.get("llm")]) == 2, len(ev))
d = mkjob("fills_fail", tree_fills(), USE); del REQS[:]; ANSWERS[:] = ["not json at all"] * 3
rc, out = run(d, "r1", "--request", "x"); st = state(d, "r1")
check("1 still wrong after the tries: the run stops and asks, saying what was wrong", rc == 0 and st["at"] == "@ask" and "not a JSON object that has the fields" in str(events(d, "r1")[-1].get("note")) and len(REQS) == 3, (events(d, "r1")[-1], len(REQS), out))

# code fences and words around the object are read
d = mkjob("fills_fence", tree_fills(), USE); del REQS[:]; ANSWERS[:] = ["Here you go:\n```json\n" + json.dumps(GOOD) + "\n```"]
rc, out = run(d, "r1", "--request", "x")
check("1 a JSON object inside a code fence (and words around it) is read", rc == 0 and state(d, "r1")["given"]["f1"]["Label"] == "blue box", out)

# the server refuses the schema: the same call without it, the JSON read from the text, and the log says so
d = mkjob("fills_refuse", tree_fills(), USE); del REQS[:]; ANSWERS[:] = ["```json\n" + json.dumps(GOOD) + "\n```"]; REFUSE["on"] = True
rc, out = run(d, "r1", "--request", "x"); REFUSE["on"] = False
st = state(d, "r1"); e = [x for x in events(d, "r1") if x["kind"] == "write"][-1]
check("1 a refused schema: the call is made again without it and the card still fills", rc == 0 and len(REQS) == 2 and "format" in REQS[0] and "format" not in REQS[1] and st["given"]["f1"]["Qty"] == "12", (out, [("format" in r) for r in REQS]))
check("1 a refused schema is logged as not forced", e["llm"].get("form_forced") is False and "not forced" in " ".join(st["log"]) and "not forced" in out, (e["llm"], st["log"]))

# a card without fields is unchanged: no format in the request
d = mkjob("write_plain", {"title": "t", "start": "w", "blocks": [{"id": "w", "label": "W", "type": "write", "instruction": "Write.", "answer": "x", "maxWords": 5, "answerRoom": 20, "next": [W("@end")]}]})
del REQS[:]; ANSWERS[:] = ["fine now"]; rc, out = run(d, "r1")
check("1 a write card without fields is asked exactly as before (no format, its own room, one value named Text)", rc == 0 and "format" not in REQS[0] and REQS[0]["options"]["num_predict"] == 20 and state(d, "r1")["given"]["w"] == {"Text": "fine now"}, (REQS[0], state(d, "r1")["given"]))

# the single card test
d = mkjob("fills_single", tree_fills(), USE); json.dump({}, open(os.path.join(d, "v.json"), "w")); del REQS[:]; ANSWERS[:] = [json.dumps(GOOD)]
env = dict(os.environ, GAIATREE_SETTINGS=S_OLLAMA, PYTHONIOENCODING="utf-8")
r = subprocess.run([sys.executable, RUNNER, os.path.join(d, "tree.json"), d, "--single", "f1", "--values", os.path.join(d, "v.json"), "--events", os.path.join(d, "ev.jsonl")], capture_output=True, text=True, env=env, cwd=POC)
sev = [json.loads(l) for l in open(os.path.join(d, "ev.jsonl"), encoding="utf-8")]
check("1 a single card test shows the fields by name and records them in the event", "ANSWER: Label=blue box; Qty=12; Due=2026-03-04; Kind=large; Rush=no" in r.stdout and sev[-1].get("fields", {}).get("Qty") == "12", r.stdout + r.stderr)

# =====================================================================  2  the engine on an OpenAI-style server (Lemonade)
d = mkjob("fills_openai", tree_fills(), USE); del REQS[:]
ANSWERS[:] = [json.dumps({k: GOOD[k] for k in sorted(GOOD)})]   # Lemonade hands the keys back in alphabetical order
rc, out = run(d, "r1", "--request", "x", sett=S_OPENAI); st = state(d, "r1"); q = REQS[0]
rf = q.get("response_format") or {}
check("2 an openai-style server is sent a strict json_schema response format with an object schema", q["_path"] == "/v1/chat/completions" and rf.get("type") == "json_schema" and rf["json_schema"]["strict"] is True and rf["json_schema"]["schema"]["type"] == "object" and "format" not in q, rf)
check("2 the fields are read by name whatever order the server returns them in", rc == 0 and st["given"]["f1"] == {"Label": "blue box", "Qty": "12", "Due": "2026-03-04", "Kind": "large", "Rush": "no"}, (out, st["given"].get("f1")))
check("2 the openai-style call keeps its own settings (max_tokens, temperature 0, thinking off)", q["max_tokens"] == 72 and q["temperature"] == 0.0 and q["enable_thinking"] is False, q)
d = mkjob("fills_openai_refuse", tree_fills(), USE); del REQS[:]; ANSWERS[:] = [json.dumps(GOOD)]; REFUSE["on"] = True
rc, out = run(d, "r1", "--request", "x", sett=S_OPENAI); REFUSE["on"] = False
check("2 a refused response format is asked again without it", rc == 0 and len(REQS) == 2 and "response_format" not in REQS[1] and state(d, "r1")["given"]["f1"]["Rush"] == "no", out)
r_ = LLM.chat(json.load(open(S_OLLAMA)), [{"role": "user", "content": "x"}], 5)
check("2 llm.chat without a schema returns exactly what it did (no forced key)", "forced" not in r_ and set(r_) == {"text", "in", "out", "seconds", "stop"}, r_)

# =====================================================================  3  the form check, field by field
def ff(fields, obj, raw=None):
    card = {"type": "write", "fields": fields}
    return R.fill_fields(card, raw if raw is not None else json.dumps(obj))
def one(kind, val, **kw): return ff([dict({"name": "F", "kind": kind, "means": "m"}, **kw)], {"F": val})
check("3 number: a JSON number is kept as written (12.50 stays 12.50, 1e3 stays 1e3)", one("number", 0)[1] == {"F": "0"} and ff([{"name": "F", "kind": "number", "means": "m"}], None, '{"F": 12.50}')[1] == {"F": "12.50"} and ff([{"name": "F", "kind": "number", "means": "m"}], None, '{"F": 1e3}')[1] == {"F": "1e3"}, one("number", 0))
check("3 number: a number written as text is accepted; words, NaN and a flag are not", one("number", "7")[0] and one("number", "-3.5")[0] and not one("number", "seven")[0] and not ff([{"name": "F", "kind": "number", "means": "m"}], None, '{"F": NaN}')[0] and not one("number", True)[0], "")
check("3 date: a real YYYY-MM-DD date is accepted; a day that does not exist, another form and a non-ASCII digit are not", one("date", "2028-02-29")[0] and not one("date", "2027-02-29")[0] and not one("date", "2026-13-01")[0] and not one("date", "03/04/2026")[0] and not one("date", "2026-0٣-01")[0] and not one("date", "0000-01-01")[0], "")
check("3 choice: exactly one of the choices", one("choice", "a", choices=["a", "b"])[0] and not one("choice", "c", choices=["a", "b"])[0] and not one("choice", "A", choices=["a", "b"])[0], "")
check("3 yes or no: yes, no (any case) and a JSON true or false are read", one("yesno", "Yes")[1] == {"F": "yes"} and one("yesno", False)[1] == {"F": "no"} and not one("yesno", "maybe")[0], "")
check("3 text: one line within maxWords (default 12), no control character, no emoji or symbol above U+2000", one("text", "a b c")[0] and not one("text", " ".join(["w"] * 13))[0] and one("text", " ".join(["w"] * 13), maxWords=13)[0] and not one("text", "a\nb")[0] and not one("text", "a\tb")[0] and not one("text", "go \U0001F600")[0] and not one("text", "a ™ b")[0], "")
check("3 text: curly quotes inside a value become plain ones", one("text", "it’s")[1] == {"F": "it's"}, one("text", "it’s"))
check("3 a required field that is missing, empty or null is a problem named in plain words", "the field F is missing" in ff([{"name": "F", "kind": "text", "means": "m"}], {})[2] and "the field F is empty" in one("text", "  ")[2] and "the field F is empty" in one("text", None)[2], one("text", None))
check("3 an optional field that is missing, null or empty is empty text", all(ff([{"name": "F", "kind": "number", "optional": True, "means": "m"}], o)[1] == {"F": ""} for o in ({}, {"F": None}, {"F": ""})), "")
check("3 not a JSON object (a list, words, nothing) is a problem", not ff([{"name": "F", "kind": "text", "means": "m"}], None, "[1]")[0] and not ff([{"name": "F", "kind": "text", "means": "m"}], None, "")[0] and not ff([{"name": "F", "kind": "text", "means": "m"}], None, "just words")[0], "")
check("3 a problem in two fields names both", "A is not a number" in ff([{"name": "A", "kind": "number", "means": "m"}, {"name": "B", "kind": "yesno", "means": "m"}], {"A": "x", "B": "x"})[2] and "B is not yes or no" in ff([{"name": "A", "kind": "number", "means": "m"}, {"name": "B", "kind": "yesno", "means": "m"}], {"A": "x", "B": "x"})[2], "")

# =====================================================================  4  assemble: room, parts, sizes
c = fills_card()
check("4 answer room: an explicit answerRoom wins; none gives 24 + 2 per text word + 10 per other kind", A.answer_room(dict(c, answerRoom=99)) == 99 and A.answer_room(c) == 72 and A.answer_room({"type": "write", "fields": [{"name": "A", "kind": "text", "means": "m"}]}) == 48, A.answer_room(c))
T = tree_fills(); rep = A.size_report(T, A.block_by(T, "f1")); est = A.estimate(T, A.block_by(T, "f1"))
check("4 the size report lists the generated block as a fixed part and counts the same answer room as the engine", any(p["label"].startswith("Fields to fill") for p in rep["parts"]) and rep["answer"] == 72 == est["answer"] and rep["fixed"] > est["fixed"] - 25, rep)
ps = [p["key"] for p in A.parts(T, A.block_by(T, "f1"))]
check("4 the parts are rules, instruction, fields, answer in that order", ps == ["rules", "instruction", "fields", "answer"], ps)
plain = {"id": "w", "label": "W", "type": "write", "instruction": "Write.", "answer": "x", "next": []}
check("4 a write card without fields has no generated part and the same text as before", [p["key"] for p in A.parts({"blocks": []}, plain)] == ["instruction", "answer"] and A.system_text({"blocks": []}, plain) == "W\nWrite.\n\nx", A.system_text({"blocks": []}, plain))
check("4 fields on a pick card are not read (only a write card fills)", A.fields_of({"type": "pick", "fields": FIELDS}) == [], "")

# =====================================================================  5  check_tree
def problems(card, extra=()):
    T = tree_fills(card) if card.get("id") == "f1" else {"title": "t", "start": card["id"], "blocks": [card] + list(extra)}
    return TU.check_tree(T, USE, 4096, 0, set())["problems"]
def has(ps, *words): return any(all(w in p for w in words) for p in ps)
base = problems(fills_card())
check("5 a good fills card has no problem about its fields", not has(base, "field", "fields", "gives"), base)
check("5 a gives name that is not a field is a problem", has(problems(fills_card(gives=["Label", "Nope"])), "gives \"Nope\"", "not one of its fields"), "")
f2 = lambda **kw: fills_card(fields=[dict(FIELDS[0], **kw)] + FIELDS[1:])
check("5 a field with no means is a problem", has(problems(f2(means="")), "no means"), "")
check("5 a choice without choices is a problem", has(problems(fills_card(fields=FIELDS[:3] + [{"name": "Kind", "kind": "choice", "means": "m"}])), "choice but has no choices"), "")
check("5 two fields with one name is a problem", has(problems(fills_card(fields=[FIELDS[0], FIELDS[0]])), "named twice"), "")
check("5 a name that starts with an underscore is a problem", has(problems(f2(name="_Hidden")), "underscore"), "")
check("5 a field with no kind or an unknown kind is a problem", has(problems(f2(kind="color")), "needs a kind"), "")
check("5 optional must be true or false, maxWords a whole number", has(problems(f2(optional="yes")), "optional set to") and has(problems(f2(maxWords=0)), "maxWords"), "")
tc = {"id": "t1", "label": "T", "type": "tool", "tool": {"name": "x"}, "fields": FIELDS, "next": [W("@end", "ok")], "slots": []}
check("5 fields on a card that is not a write card is a problem", has(problems(tc), "only a write card can fill fields"), "")
check("5 an empty fields list is a problem", has(problems(fills_card(fields=[])), "at least one field"), "")
check("5 a fills card hands on its field names (a slot taken from one of them is fine, a blank in a say line may use one)", not has(TU.check_tree(dict(tree_fills(), blocks=tree_fills()["blocks"][:2] + [dict(tree_fills()["blocks"][2], next=[dict(W("@end", "ok"), say="Got {Qty}")])]), USE, 4096, 0, set())["problems"], "blank"), "")

# =====================================================================  6  the test writer's side
T = tree_fills(); card = A.block_by(T, "f1"); info = TK.interface(T, card)
check("6 the interface of a fills card has kind 'fills fields' and fields (name, kind, optional, means, choices or max words) and no max_words", info["kind"] == TK.FILLS and "max_words" not in info and [f["name"] for f in info["fields"]] == [f["name"] for f in FIELDS] and info["fields"][3]["choices"] == ["small", "large"] and info["fields"][0]["max_words"] == 4 and info["fields"][2]["optional"] is True, info)
wc = {"id": "w", "label": "W", "type": "write", "instruction": "Write.", "answer": "x", "maxWords": 5, "slots": [], "next": [W("@end")], "playbook": "p"}
Tw = {"title": "t", "start": "w", "blocks": [wc]}
expect_i = {"id": "w", "name": "W", "kind": "writes", "for": "p", "thing": "", "given": {"request": None, "slots": []}, "max_words": 5}
check("6 the interface (so the hash) of a write card without fields or lines is exactly what it was", TK.interface(Tw, wc) == expect_i, TK.interface(Tw, wc))
check("6 lines 1 (or lines left out) leaves the interface alone; lines above 1 adds max_lines", TK.interface(Tw, dict(wc, lines=1)) == expect_i and TK.interface(Tw, dict(wc, lines=3)) == dict(expect_i, max_lines=3), "")
check("6 the interface hash of a card changes only for the new field", TK.ihash(TK.interface(Tw, wc)) == TK.ihash(expect_i) and TK.ihash(TK.interface(Tw, dict(wc, lines=3))) != TK.ihash(expect_i), "")
infos = {i["id"]: i for i in TK.targets(T, {})}
def mk(n, ex, req=None):
    return {"card": "f1", "name": "t%d" % n, "request": req or "request number %d" % n, "values": {}, "expect": ex}
good8 = [mk(n, {"field_is": {"Kind": "large"}}) for n in range(8)]
clean, un, errs = TK.validate(infos, good8, [], T)
check("6 field_is on a choice field is accepted, and eight different requests are enough", not errs and len(clean) == 8, errs)
bad = lambda ex: TK.validate(infos, [mk(0, ex)] + good8[1:], [], T)[2]
check("6 an expectation on a field the card does not have is refused, naming the fields", has(bad({"field_is": {"Nope": "x"}}), "not a field of the card", "Label, Qty"), bad({"field_is": {"Nope": "x"}}))
check("6 a choice value that is not one of the choices, a non-number for a number field and a bad date are refused", has(bad({"field_is": {"Kind": "medium"}}), "not one of the choices") and has(bad({"field_is": {"Qty": "many"}}), "not a number") and has(bad({"field_is": {"Due": "soon"}}), "not a real date"), "")
check("6 field_empty only on an optional field; includes and excludes only on a text field", has(bad({"field_empty": ["Qty"]}), "not optional") and has(bad({"field_includes": {"Qty": "x"}}), "only a text field") and not bad({"field_empty": ["Due"]}) and not bad({"field_includes": {"Label": ["box"]}, "field_excludes": {"Label": "red"}}) and not bad({"field_is_any": {"Kind": ["small", "large"]}}), "")
check("6 a key that fits another kind of card is refused (goes_to on a fills card, field_is on a write card)", has(bad({"goes_to": "x"}), "does not fit a card that fills fields") and has(TK.validate({"w": dict(TK.targets(Tw, {})[0])}, [{"card": "w", "name": "x", "request": "", "values": {}, "expect": {"field_is": {"A": "b"}}}], [], Tw)[2], "does not fit a card that writes"), "")
same = [mk(n, {"field_is": {"Kind": "large"}}, req="same request") for n in range(8)]
check("6 coverage counts by distinct input: eight tests with one input are not enough", has(TK.validate(infos, same, [], T)[2], "only 1 test"), TK.validate(infos, same, [], T)[2])
fc = lambda ans, ex: TK.judge(T, card, info, {"expect": ex}, ans, True, {})
a_ = json.dumps(dict(GOOD, Due=None))
check("6 judge: field_is exact (a number compared as a number), field_is_any, field_empty, field_includes, field_excludes",
      fc(a_, {"field_is": {"Kind": "large", "Qty": "12.0"}})[0] and fc(a_, {"field_is_any": {"Kind": ["small", "large"]}})[0] and fc(a_, {"field_empty": ["Due"]})[0] and fc(a_, {"field_includes": {"Label": ["BOX"]}})[0] and fc(a_, {"field_excludes": {"Label": ["red"]}})[0], "")
r1_ = fc(a_, {"field_is": {"Kind": "small"}}); r2_ = fc(a_, {"field_is_any": {"Kind": ["small"]}}); r3_ = fc(json.dumps(GOOD), {"field_empty": ["Due"]}); r4_ = fc(a_, {"field_includes": {"Label": ["red"]}}); r5_ = fc(a_, {"field_excludes": {"Label": ["blue"]}})
check("6 judge: each failure says in plain words what the field was", (not r1_[0]) and 'Kind was "large", not "small"' in r1_[1] and "not one of" in r2_[1] and 'Due was "2026-03-04", not empty' in r3_[1] and "Label is missing: red" in r4_[1] and "Label contains: blue" in r5_[1], (r1_, r2_, r3_, r4_, r5_))
check("6 judge: an answer that cannot be read as the fields fails with the reason", fc("nope", {"field_is": {"Kind": "large"}})[1].startswith("the answer could not be read"), fc("nope", {"field_is": {"Kind": "large"}}))
check("6 expected_text says each key in words", TK.expected_text({"field_is": {"Kind": "large"}, "field_empty": ["Due"], "field_includes": {"Label": ["box"]}, "max_lines": 2}) == 'at most 2 lines; Kind is "large"; empty: Due; Label includes: box', TK.expected_text({"field_is": {"Kind": "large"}, "field_empty": ["Due"], "field_includes": {"Label": ["box"]}, "max_lines": 2}))
# the exact comparison of numbers (hardening): decimal values, one size rule
def qa(q): return json.dumps(dict(GOOD, Due=None, Qty=q))
def qq(ans_q, exp_q): return fc(qa(ans_q), {"field_is": {"Qty": exp_q}})[0]
check("6 judge: 9007199254740992 is not 9007199254740993, in either direction, and each equals itself", not qq("9007199254740993", "9007199254740992") and not qq("9007199254740992", "9007199254740993") and qq("9007199254740993", "9007199254740993"), "")
check("6 judge: 2 equals 2.0 equals 2.00 (and -0 equals 0), and a different number does not", all(qq(a, b) for a in ("2", "2.0", "2.00") for b in ("2", "2.0", "2.00")) and qq("-0", "0") and not qq("2", "2.01") and not qq("2.0", "3"), "")
check("6 judge: a power of ten is compared by value (1e2 is 100) and 1e99 is not 2e99", qq("1e2", "100") and qq("100.0", "1E2") and not qq("1e99", "2e99") and qq("1e99", "1e99"), "")
check("6 judge: 1e999 and 2e999 are never numbers: the answer is a wrong form and the expectation cannot be saved", not fc(qa("1e999"), {"field_is": {"Qty": "1e999"}})[0] and "could not be read" in fc(qa("1e999"), {"field_is": {"Qty": "1e999"}})[1] and has(bad({"field_is": {"Qty": "1e999"}}), "not a number") and has(bad({"field_is": {"Qty": "2e999"}}), "not a number"), fc(qa("1e999"), {"field_is": {"Qty": "1e999"}}))
check("6 the size rule: 40 digits are accepted, 41 are a wrong form; an exponent from -99 to 99 is accepted, 100 and -100 are not; NaN and infinity never", all(one("number", v)[0] for v in ("9" * 40, "1e99", "1E-99", "0." + "0" * 38 + "1", "-" + "9" * 40)) and not any(one("number", v)[0] for v in ("9" * 41, "1e100", "1e-100", "1e99999999999999999999", "NaN", "Infinity", "-inf", "1,5", "0x10")), [one("number", v)[2] for v in ("9" * 41, "1e100")])
check("6 the retry line for a number that is too big says why, in plain words", "too big or too long" in one("number", "9" * 41)[2] and "40 digits" in one("number", "9" * 41)[2] and "is not a number" in one("number", "seven")[2], one("number", "9" * 41)[2])
check("6 an expectation of 41 digits or a power of ten past 99 is refused when the test is saved; 40 digits is fine", has(bad({"field_is": {"Qty": "9" * 41}}), "not a number") and has(bad({"field_is_any": {"Qty": ["1", "1e100"]}}), "not a number") and not bad({"field_is": {"Qty": "9" * 40}}) and not bad({"field_is": {"Qty": "1e99"}}), bad({"field_is": {"Qty": "9" * 41}}))
_k = open(os.path.join(POC, "kit", "02_card_format.md"), encoding="utf-8").read(); _t = open(os.path.join(POC, "kit", "tests", "01_test_writer.md"), encoding="utf-8").read()
check("6 the kit's form check and the test writer's kit state the number size rule (40 digits, power of ten from -99 to 99)", all("40 digits" in x and "-99 to 99" in x for x in (_k, _t)) and "R.NUMBER_MAX_DIGITS" not in _k and R.NUMBER_MAX_DIGITS == 40 and R.NUMBER_MAX_EXP == 99, "")
# part 2 in the test writer's judge
lw = dict(wc, lines=3, maxWords=20); Tl = {"title": "t", "start": "w", "blocks": [lw]}; il = TK.interface(Tl, lw)
check("6 judge: max_lines on a write card counts the lines of the answer", TK.judge(Tl, lw, il, {"expect": {"max_lines": 3}}, "a\nb\nc", True, {})[0] and not TK.judge(Tl, lw, il, {"expect": {"max_lines": 2}}, "a\nb\nc", True, {})[0], "")
check("6 the kit's test writer part names the new keys", all(w in open(os.path.join(POC, "kit", "tests", "01_test_writer.md"), encoding="utf-8").read() for w in ("field_is", "field_is_any", "field_empty", "field_includes", "field_excludes", "max_lines")), "")

import claude_tools as CT
_ev = {"event": {"result": "{raw}", "fields": {"Label": "blue box", "Qty": "12", "Due": ""}, "llm": {"answer_raw": "{raw}", "in": 5, "out": 6, "seconds": 0.5, "form_ok": True, "form_forced": True}}}
_old = CT.call; CT.call = lambda *a, **k: (200, _ev)
try:
    got = json.loads(CT.test_card({"card": "f1"})); _ev2 = {"event": {"result": "fine", "llm": {"answer_raw": "fine", "in": 1, "out": 1, "seconds": 0.1, "form_ok": True}}}
    CT.call = lambda *a, **k: (200, _ev2); got2 = json.loads(CT.test_card({"card": "w"}))
finally: CT.call = _old
check("6 the builder's test_card tool shows the filled fields by name (and a plain write card's reply keeps its old shape)", got["fields"] == {"Label": "blue box", "Qty": "12", "Due": ""} and got["form_forced"] is True and set(got2) == {"answer", "tokens_in", "tokens_out", "seconds", "form_ok"}, (got, got2))

# =====================================================================  7  part 2: a write card with more than one line
def lines_tree(n=3, **kw):
    return {"title": "t", "start": "in", "blocks": [{"id": "in", "label": "Req", "kind": "input", "value": "x", "cap": 100, "next": [W("w")]},
            dict({"id": "w", "label": "Note", "type": "write", "instruction": "Write the note.", "answer": "One fact on each line.", "maxWords": 12, "lines": n, "gives": ["Note"], "slots": [], "next": [W("@end")]}, **kw)]}
d = mkjob("lines3", lines_tree()); del REQS[:]; ANSWERS[:] = ["first fact\nsecond fact\nthird fact"]
rc, out = run(d, "r1", "--request", "x")
check("7 a write card with lines 3 takes three lines and hands the answer on with its line breaks", rc == 0 and state(d, "r1")["given"]["w"] == {"Note": "first fact\nsecond fact\nthird fact"} and REQS[0]["options"]["num_predict"] == 60 and "format" not in REQS[0], (out, state(d, "r1")["given"]))
for nm, ans, words in (("too many lines", "a\nb\nc\nd", "it has 4 lines and the most allowed is 3"), ("an empty line", "a\n\nc", "line 2 is empty"), ("too many words", "one two three four five six\nseven eight nine ten eleven twelve\nthirteen", "it has 13 words and the most allowed is 12"), ("an emoji", "ok\nfine \U0001F600", "emoji"), ("a tab", "ok\na\tb", "line 2 has a control character")):
    d = mkjob("lines_bad", lines_tree()); del REQS[:]; ANSWERS[:] = [ans, "fixed\nlines"]
    rc, out = run(d, "r1", "--request", "x")
    check("7 lines: %s is asked again with the plain reason" % nm, len(REQS) == 2 and words in REQS[1]["messages"][-1]["content"] and state(d, "r1")["given"]["w"]["Note"] == "fixed\nlines", (REQS[-1]["messages"][-1]["content"] if REQS else "", out))
d = mkjob("lines1", lines_tree(1)); del REQS[:]; ANSWERS[:] = ["a\nb", "fine"]
rc, out = run(d, "r1", "--request", "x")
check("7 lines 1 (and a card with no lines) still means one line, with the same words as before", len(REQS) == 2 and "it is more than one line" in REQS[1]["messages"][-1]["content"], REQS[-1]["messages"][-1]["content"])
check("7 lines is read as 1 to 100 and nothing else", [A.lines_of({"type": "write", "lines": x}) for x in (None, 0, 101, True, "3", 2.5, 2.0, 100, 1, 13, 20)] == [1, 1, 1, 1, 1, 1, 2, 100, 1, 13, 20] and A.lines_of({"type": "pick", "lines": 5}) == 1 and A.lines_of({"type": "write", "lines": 4, "fields": FIELDS}) == 1, "")
lp = lambda c: has(TU.check_tree({"title": "t", "start": "w", "blocks": [c]}, "", 4096, 0, set())["problems"], "lines")
w0 = {"id": "w", "label": "W", "type": "write", "instruction": "x", "answer": "x", "next": [W("@end")], "slots": []}
check("7 check_tree: lines must be a whole number from 1 to 100, on a write card without fields", lp(dict(w0, lines=0)) and lp(dict(w0, lines=101)) and lp(dict(w0, lines="3")) and lp(dict(w0, lines=True)) and not lp(dict(w0, lines=100)) and not lp(dict(w0, lines=20)) and not lp(dict(w0, lines=1)) and lp(dict(w0, lines=2, fields=FIELDS)) and lp({"id": "w", "label": "P", "type": "pick", "lines": 2, "instruction": "x", "next": [W("@end"), W("@ask")]}), "")
check("7 the size measurement still budgets 60 for a write card with lines and no answerRoom", A.answer_room(lw) == 60, A.answer_room(lw))

# =====================================================================  8  the kit says what the engine does
kit = open(os.path.join(POC, "kit", "02_card_format.md"), encoding="utf-8").read(); k3 = open(os.path.join(POC, "kit", "03_building.md"), encoding="utf-8").read()
check("8 the card-format kit part has the exact generated sentence and the field line form", A.FIELDS_END in kit and "<name>: <form> - <means>" in kit and "LLM fills" in kit and "`lines`" in kit, "")
check("8 the card-format kit part gives every form in the words the model is sent", all(w in kit for w in ("one line of text, at most <maxWords> words", "a number", "a date written as YYYY-MM-DD", "exactly one of: <choices, separated by commas>", "yes or no", "(optional)")), "")
check("8 the card-format kit part states the answer room and the checks", "24 tokens plus" in kit and "refuses the schema" in kit and "the form was not forced" in kit, "")
check("8 the building kit part says when to use one fills card and keeps limits in a tool", "fills card" in k3 and "optional" in k3 and "tool step" in k3, "")
for f in ("02_card_format.md", "03_building.md", os.path.join("tests", "01_test_writer.md")):
    t = open(os.path.join(POC, "kit", f), "rb").read().decode("utf-8")
    check("8 kit %s has no em or en dash and no lone line feed among its CRLF" % f, chr(0x2014) not in t and chr(0x2013) not in t and (t.count("\r\n") == t.count("\n")), "")

# =====================================================================  9  the page
node = shutil.which("node")
if not node: skip("9 page checks (page_check_l.js)", "skipped: needs Node.js (node is not installed)")
else:
    try:
        pr = subprocess.run([node, os.path.join(_gt.TESTS, "page_check_l.js"), os.path.join(DASH, "index.html")], capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
        rows = json.loads(pr.stdout.strip().splitlines()[-1])
    except Exception as ex: rows = [["page_check_l.js did not run", False, str(ex)[:300]]]
    for nm, ok, det in rows: check("9 page: " + nm, ok, det)

srv.shutdown(); srv.server_close()
_gt.cleanup_temps()
print("\n%d checks, %d passed, %d failed, %d skipped" % (len(PASSED) + len(FAILS), len(PASSED), len(FAILS), len(SKIPPED)))
for f in FAILS: print("  FAILED:", f)
sys.exit(1 if FAILS else 0)

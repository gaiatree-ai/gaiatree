# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree tools for Claude: a stdio MCP server named "gaiatree", stdlib only. Knows no job: it works on the one job it is started for.
# usage: python claude_tools.py --job <job id> --port <dashboard port> [--role build|tests]
# role build (default): the builder's tools. role tests: only get_job (no card wording), list_test_targets, read_sample and save_tests, for the separate test writer.
# Every tool calls the dashboard's own HTTP API for that job, so history, checks and measuring stay in one place.
# It cannot start a run, answer a stop or stop a run: runs can touch real devices and belong to the user.
import argparse, json, os, re, sys, urllib.error, urllib.request

ARGS = None

def call(method, path, body=None, timeout=330):
    """one dashboard request; returns (status code, parsed json)"""
    url = "http://127.0.0.1:%d/api/job/%s/%s" % (ARGS.port, ARGS.job, path)
    if not url.startswith("http://127.0.0.1:"): raise ValueError("the tools only call this computer's dashboard")
    data = None if body is None else json.dumps(body).encode("utf-8")
    # every request carries this dashboard start's token (given in the MCP config as GAIATREE_TOKEN) and says it is the Claude tools asking
    rq = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "X-GaiaTree-Token": os.environ.get("GAIATREE_TOKEN", ""), "X-GaiaTree-Client": "claude-tools"})
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r: return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode("utf-8"))
        except Exception: return e.code, {"error": e.reason}

class Fail(Exception): pass

def need(code, obj):
    if code != 200: raise Fail((obj or {}).get("error") or "The dashboard said %s." % code)
    return obj

def out(x): return json.dumps(x, indent=1, ensure_ascii=False)

REPLY_MAX = 20000   # characters. Claude Code does not show a longer tool reply: it saves it to a file, and a pass that cannot open that file is left with a short preview

def fit(d, key, start=0, ask=""):
    """the reply for d, with its list d[key] cut to the whole rows from `start` that fit in REPLY_MAX characters, and a line saying what is left and how to ask for it"""
    rows = d[key][max(0, start):]; lo, hi = 1 if rows else 0, len(rows)
    if len(out(dict(d, **{key: rows}))) <= REPLY_MAX: return out(dict(d, **{key: rows}))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(out(dict(d, **{key: rows[:mid], "more": "x" * 300}))) <= REPLY_MAX: lo = mid
        else: hi = mid - 1
    left = len(rows) - lo
    return out(dict(d, **{key: rows[:lo], "more": "%d more %s not shown because the reply would be too long. %s" % (left, key, ask.replace("{next}", str(max(0, start) + lo)))}))

def check_brief(ids):
    """what check_job would say about the cards just saved (their own problems and warnings, each cut short) and whether the whole job is clean; added to the reply of a save so the builder does not call check_job after every save. Never fails a save."""
    try:
        r = need(*call("GET", "check")); pr, wa = r.get("problems") or [], r.get("warnings") or []
        mine = lambda p: any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(str(i)), p) for i in ids)
        own, ownw = [p for p in pr if mine(p)], [w for w in wa if mine(w)]
        cut = lambda x: x if len(x) <= 300 else x[:297] + "..."
        out = ["Check of the job after this save: %s (%d problem%s in all, %d warning%s)." % ("CLEAN, no problems" if not pr else "NOT clean", len(pr), "" if len(pr) == 1 else "s", len(wa), "" if len(wa) == 1 else "s")]
        if own: out.append("Problems about the cards you just saved (fix these):\n- " + "\n- ".join(cut(p) for p in own[:6]) + ("\n- ...and %d more" % (len(own) - 6) if len(own) > 6 else ""))
        if len(pr) > len(own): out.append("%d other problem%s are not about these cards (a card you have not saved yet can cause some). Call check_job once, before mark_built." % (len(pr) - len(own), "" if len(pr) - len(own) == 1 else "s"))
        if ownw: out.append("Warnings about these cards:\n- " + "\n- ".join(cut(w) for w in ownw[:4]) + ("\n- ...and %d more" % (len(ownw) - 4) if len(ownw) > 4 else ""))
        return "\n" + "\n".join(out)
    except Exception: return ""

def list_cards(a):
    r = need(*call("GET", "cards")); start = a.get("start") if isinstance(a.get("start"), int) else 0
    rows = []
    for c in r["cards"]:
        row = {"id": c["id"], "name": c["label"], "kind": c["kind"]}
        if c.get("model_call"):
            row["written"] = c.get("written")
            if c.get("written"):
                row["tokens"] = c.get("total"); row["percent_of_window"] = c.get("percent")
            if c.get("last"): row["last_real"] = {"in": c["last"].get("in"), "out": c["last"].get("out")}
        rows.append(row)
    return fit({"window": r.get("window"), "model": r.get("model"), "tools": [t["name"] for t in r.get("tools") or []], "ready_steps": [{"name": x["name"], "line": x["line"]} for x in r.get("ready_steps") or []], "ready_steps_note": "A ready-made step is a tool step whose tool name is one of these: use it instead of writing a tool. Its slots, settings and statuses are in the kit part Ready-made steps.", "cards": rows}, "cards", start, "Call list_cards again with start {next} for the next ones, or get_card for one card.")

def get_card(a):
    T = need(*call("GET", "tree")); c = next((b for b in T["blocks"] if b.get("id") == a.get("id")), None)
    if c is None: raise Fail("No card with id %s." % a.get("id"))
    return out(c)

def save_card(a):
    c = a.get("card")
    if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not c["id"].strip(): raise Fail("The card needs an id.")
    if not isinstance(c.get("label"), str): raise Fail("The card needs a label.")
    T = need(*call("GET", "tree")); c = dict(c, editedBy="claude-2")   # claude-2: saved by a builder that was asked to give every tool wire its means (check_job treats a missing one as a problem for such a card)
    i = next((k for k, b in enumerate(T["blocks"]) if b.get("id") == c["id"]), None)
    if i is None: T["blocks"].append(c)
    else:
        for k in ("x", "y"):   # keep the card where it sits on the canvas
            if k in T["blocks"][i] and k not in c: c[k] = T["blocks"][i][k]
        T["blocks"][i] = c
    r = need(*call("PUT", "tree", T))
    return "The card %s was %s and saved (history file %s)." % (c["id"], "added" if i is None else "replaced", r.get("history")) + check_brief([c["id"]])

def delete_card(a):
    cid = a.get("id"); T = need(*call("GET", "tree"))
    if T.get("start") == cid: raise Fail("That is the first card; it cannot be deleted.")
    if not any(b.get("id") == cid for b in T["blocks"]): raise Fail("No card with id %s." % cid)
    T["blocks"] = [b for b in T["blocks"] if b.get("id") != cid]
    for b in T["blocks"]: b["next"] = [n for n in b.get("next") or [] if n and n.get("to") != cid]
    r = need(*call("PUT", "tree", T))
    return "The card %s was deleted, and the wires that led to it were removed (history file %s)." % (cid, r.get("history"))

def measure(a):
    r = need(*call("POST", "measure", dict({"card": a["card"]} if a.get("card") else {"all": True}, from_claude=True)))
    rows = [{"id": c["id"], "name": c["label"], "tokens": c.get("total"), "fixed": c.get("fixed"), "room": c.get("room_total"), "answer": c.get("answer"), "percent_of_window": c.get("percent")} for c in r["cards"]]
    return out(rows) if len(out(rows)) <= REPLY_MAX else fit({"cards": rows}, "cards", 0, "Call measure with one card id to see a card that is not shown.")

MAX_INPUTS = 8

def test_card_many(a):
    """several inputs for one card in one call, run one after another on the local model: one line per input (the answer, whether it was in the right form, the seconds)"""
    ins = a.get("inputs")
    if not isinstance(ins, list) or not ins or not all(isinstance(x, dict) for x in ins): raise Fail("inputs must be a list of objects, each with values (slot name to text) and request.")
    if len(ins) > MAX_INPUTS: raise Fail("At most %d inputs in one call (you gave %d). Send the rest in a second call." % (MAX_INPUTS, len(ins)))
    lines = []
    for k, x in enumerate(ins, 1):
        try: r = need(*call("POST", "single", {"card": a["card"], "values": x.get("values") or {}, "request": x.get("request") or "", "from_claude": True}))
        except Fail as ex: lines.append("%d) error: %s" % (k, ex)); continue
        l = r["event"]["llm"]; lines.append("%d) answer: %s | form ok: %s | %s s" % (k, json.dumps(l.get("answer_raw"), ensure_ascii=False), "yes" if l.get("form_ok") else "NO", l.get("seconds")))
    return "\n".join(lines)

def test_card(a):
    if not a.get("card"): raise Fail("Name the card id.")
    if a.get("inputs") is not None: return test_card_many(a)
    r = need(*call("POST", "single", {"card": a["card"], "values": a.get("values") or {}, "request": a.get("request") or "", "from_claude": True}))
    l = r["event"]["llm"]
    if r["event"].get("fields") is not None: return out({"fields": r["event"]["fields"], "answer": l.get("answer_raw"), "tokens_in": l.get("in"), "tokens_out": l.get("out"), "seconds": l.get("seconds"), "form_ok": l.get("form_ok"), "form_forced": l.get("form_forced")})
    return out({"answer": l.get("answer_raw"), "tokens_in": l.get("in"), "tokens_out": l.get("out"), "seconds": l.get("seconds"), "form_ok": l.get("form_ok")})

def read_log(a):
    rows = need(*call("GET", "log")); n = max(1, min(200, int(a.get("limit") or 20)))
    return out(rows[:n]) if len(out(rows[:n])) <= REPLY_MAX else fit({"rows": rows[:n]}, "rows", 0, "Call read_log again with a smaller limit.")

def get_job(a):
    r = need(*call("GET", "info"))
    r["source_note"] = "Read-only: you can read this folder and can never change it." if r.get("source") else "This job has no source folder: the user described it in the chat."
    return out(r)

def set_job(a):
    if "allow" in a: raise Fail("What a job's tools may do (allow) can only be changed by the user, on the page. Tell the user what the job needs.")
    body = {k: a[k] for k in ("title", "start") if a.get(k) is not None}
    if not body: raise Fail("Give a title or a start card id.")
    r = need(*call("POST", "set", body))
    return "The job is now called %s and starts at the card %s (history file %s)." % (r.get("title"), r.get("start") or "(none yet)", r.get("history"))

def save_plan(a):
    r = need(*call("POST", "plan", {"things": a.get("things")}))
    return "The list was saved (%d things): %s" % (r["saved"], "; ".join("%s [%s]%s" % (t["name"], t["touches"], " (built)" if t["built"] else "") for t in r["things"]))

def mark_built(a):
    if not str(a.get("id") or a.get("name") or "").strip(): raise Fail("mark_built needs the thing's name or id, as in the saved list.")
    r = need(*call("POST", "plan/built", {"id": a.get("id"), "name": a.get("name")}))
    return "%s is marked %s." % (r["name"], "built" if r["built"] else "not built")

def save_cards(a):
    cs = a.get("cards")
    if not isinstance(cs, list) or not cs: raise Fail("Give a list of cards.")
    r = need(*call("POST", "cards/save", {"cards": cs}))
    return "Saved %d cards in one save: %d added, %d replaced; the job now has %d cards. Cards with no x and y were placed left to right in wire order. History file %s." % (len(cs), len(r["added"]), len(r["replaced"]), r["cards"], r.get("history")) + check_brief(list(r["added"]) + list(r["replaced"]))

def save_addon(a):
    r = need(*call("POST", "addon", {"id": a.get("id"), "name": a.get("name"), "text": a.get("text")}))
    return "The add-on %s was %s: %s tokens%s." % (r["id"], "replaced" if r["replaced"] else "added", r["tokens"], " (an estimate: the model could not count)" if r.get("estimated") else " (counted by the model)")

def delete_addon(a):
    r = need(*call("POST", "addon/delete", {"id": a.get("id")}))
    return "The add-on %s was deleted%s." % (r["deleted"], "; it was taken off the cards " + ", ".join(r["taken_off"]) if r["taken_off"] else "")

def list_test_targets(a):
    cards = a.get("cards"); import urllib.parse
    if cards is not None and (not isinstance(cards, list) or not all(isinstance(c, str) for c in cards)): raise Fail("cards must be a list of card ids.")
    return out(need(*call("GET", "tests/targets" + ("?" + urllib.parse.urlencode([("cards", c) for c in cards]) if cards else ""))))

def save_tests(a):
    r = need(*call("POST", "tests/save", {"tests": a.get("tests"), "unsure": a.get("unsure") or []}))
    return "Saved %d tests (%s). %d unsure notes kept. Tests of cards that were not in this call were kept." % (r["saved"], ", ".join("%s: %d" % (k, v) for k, v in r["per_card"].items()), r["unsure"])

def answer_dispute(a):
    body = {k: a.get(k) for k in ("id", "action", "why", "replacement") if a.get(k) is not None}
    r = need(*call("POST", "tests/dispute/answer", body))
    return ("The test %s is withdrawn%s. The user will see that it was removed and both reasons." % (r["id"], (" and the corrected test %s is saved in its place" % r["replaced_by"]) if r.get("replaced_by") else "")) if r.get("action") == "withdraw" else "The test %s is kept. It stays disputed and waits for the user, with your line beside the builder's." % r["id"]

def read_failures(a):
    return fit(need(*call("GET", "tests/failures")), "failing", a.get("start") if isinstance(a.get("start"), int) else 0, "Fix the ones shown first, then call read_failures again with start {next} for the rest.")

def dispute_test(a):
    r = need(*call("POST", "tests/dispute", {"id": a.get("id"), "why": a.get("why")}))
    return "The test %s is disputed. It still runs, but it does not count as a failure until the user decides." % r["id"]

def save_sample(a):
    body = {k: a.get(k) for k in ("card", "file", "kind", "text", "sheets", "paragraphs", "to_work") if a.get(k) is not None}
    r = need(*call("POST", "samples/save", body))
    w = r.get("work_entry")
    return ("Saved the sample file %s (%d bytes) for the tool step %s. Its sample folder now holds: %s. Record the sample on the card in its samples field (name, files, slots, note)." % (r["file"], r["bytes"], r["card"], ", ".join(r["files"]))
            + ((" This file starts in the work folder at %s: add %s to the sample's work list (not to its files)." % (w["to"], json.dumps(w))) if w else ""))

def read_sample(a):
    import urllib.parse
    r = need(*call("GET", "samples/read?" + urllib.parse.urlencode({"card": a.get("card") or "", "file": a.get("file") or ""})))
    st = r.get("starts_in_the_work_folder") or []
    return "Sample file %s of the tool step %s, as text:\n%s%s" % (r["file"], r["card"], r["text"], "".join('\n(In the sample "%s" this file is already in the work folder as %s when the tool starts.)' % (x["sample"], x["to"]) for x in st))

def get_job_for_tests(a):
    r = need(*call("GET", "info"))
    return out({"title": r.get("title"), "the_users_own_words": r.get("request") or "(the user did not write a description for this job)", "things_the_job_does": [{"name": t.get("name"), "line": t.get("line")} for t in (r.get("plan") or {}).get("things") or []],
                "source": r.get("source"), "source_note": "The builder can read this folder (never change it). You cannot: you see the job only through these tools." if r.get("source") else "This job has no source folder.", "model": r.get("model"), "window": r.get("window")})

def list_functions(a):
    r = need(*call("GET", "tools/index")); start = a.get("start") if isinstance(a.get("start"), int) else 0
    d = {"file": r.get("file"), "lines": r.get("lines"), "defined_twice": r.get("defined_twice") or [], "entries": r.get("entries") or []}
    for k in ("note", "error"):
        if r.get(k): d[k] = r[k]
    return fit(d, "entries", start, "Call list_functions again with start {next} for the rest.")

def check_job(a):
    r = need(*call("GET", "check"))
    d = {"summary": r["summary"], "problems": r["problems"], "warnings": r["warnings"], "notes": r["notes"]}
    if len(out(d)) > REPLY_MAX:   # a very big job: the first of each list, and the counts
        d = dict({k: (v[:15] if isinstance(v, list) else v) for k, v in d.items()}, **{"more": "These lists are cut to 15 each (%s); fix the problems shown and call check_job again." % ", ".join("%s: %d" % (k, len(d[k])) for k in ("problems", "warnings", "notes"))})
    return out(d)

CARD = {"type": "object", "description": "A full card as saved in the tree (see the card format reference): it needs an id and a label.", "additionalProperties": True}
TOOLS = [
    ("list_cards", "List the cards: id, name, kind and, for cards the local model answers, their measured tokens and the model's window. A very long list is cut: the reply says where to go on (start).", {"type": "object", "properties": {"start": {"type": "integer", "description": "How many cards to skip, to go on after a cut reply."}}}, list_cards),
    ("get_card", "Read one card exactly as it is saved.", {"type": "object", "properties": {"id": {"type": "string", "description": "The id of the card to read."}}, "required": ["id"]}, get_card),
    ("save_card", "Add a card, or replace the card with the same id. The old tree is kept in history. The card needs an id and a label. The reply also gives the job check for the saved card: its own problems and whether the whole job is clean.", {"type": "object", "properties": {"card": CARD}, "required": ["card"]}, save_card),
    ("delete_card", "Delete one card and the wires that lead to it.", {"type": "object", "properties": {"id": {"type": "string", "description": "The id of the card to delete."}}, "required": ["id"]}, delete_card),
    ("measure", "Count the tokens of one card (or all written cards) with the local model.", {"type": "object", "properties": {"card": {"type": "string", "description": "Card id; leave out to measure all."}}}, measure),
    ("test_card", "Run one written LLM card on the local model and return its answer, tokens, seconds and whether the answer was in the right form. To try several inputs, give inputs (up to 8, each with values and request): one call returns one line per input (answer, form ok, seconds), so test a card with one call.",
     {"type": "object", "properties": {"card": {"type": "string", "description": "The id of the card to run."}, "values": {"type": "object", "description": "Slot name to text.", "additionalProperties": {"type": "string"}}, "request": {"type": "string", "description": "The request text, for a card fed by an input card."}, "inputs": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {"values": {"type": "object", "additionalProperties": {"type": "string"}}, "request": {"type": "string"}}}, "description": "Up to 8 inputs for this card, run one after another; use instead of values and request."}}, "required": ["card"]}, test_card),
    ("get_job", "The job's facts: title, first card, the source folder (read-only) if it has one, the local model, its window and the token budget per card, the number of cards, the add-ons and the saved list.", {"type": "object", "properties": {}}, get_job),
    ("set_job", "Set the job's title and/or its first card (the card the run starts at). Give at least one.", {"type": "object", "properties": {"title": {"type": "string", "description": "The job's new title."}, "start": {"type": "string", "description": "The id of the card the run starts at."}}}, set_job),
    ("save_plan", "Save the list of things this job does (replaces the earlier list). Each thing: name (the user's words), line (one plain line), touches (exactly one of: reads only, changes files here, acts outside, needs eyes), optional note.",
     {"type": "object", "properties": {"things": {"type": "array", "description": "The whole list of things, replacing the earlier one: each {name, line, touches, note}.", "items": {"type": "object", "properties": {"name": {"type": "string"}, "line": {"type": "string"}, "touches": {"type": "string", "enum": ["reads only", "changes files here", "acts outside", "needs eyes"]}, "note": {"type": "string"}}, "required": ["name", "line", "touches"]}}}, "required": ["things"]}, save_plan),
    ("mark_built", "Mark one thing in the saved list as built, by its name or id, once you have built, checked and tested it.", {"type": "object", "properties": {"name": {"type": "string", "description": "The thing's name, as in the saved list."}, "id": {"type": "string", "description": "The thing's id, as in the saved list (give this or the name)."}}}, mark_built),
    ("save_cards", "Add or replace many cards in ONE save (one history file). Same rules as save_card. A card with no x and y is placed on the canvas for you, left to right in wire order, one row per path. The list of paths (skills) is kept in step for you. The reply also gives the job check for the saved cards: their own problems and whether the whole job is clean, so you need not call check_job after every save.",
     {"type": "object", "properties": {"cards": {"type": "array", "description": "The cards to add or replace, each a full card.", "items": CARD}}, "required": ["cards"]}, save_cards),
    ("save_addon", "Add or replace an add-on (long standing context cards can attach): id, name and text. Its token count is measured for you.", {"type": "object", "properties": {"id": {"type": "string", "description": "The add-on's id."}, "name": {"type": "string", "description": "The add-on's name."}, "text": {"type": "string", "description": "The add-on's text."}}, "required": ["id", "name", "text"]}, save_addon),
    ("delete_addon", "Delete an add-on and take it off every card that attached it.", {"type": "object", "properties": {"id": {"type": "string", "description": "The id of the add-on to delete."}}, "required": ["id"]}, delete_addon),
    ("check_job", "Read the job without running anything and list what is wrong in plain words (an empty problems list is clean), plus warnings and notes such as tool steps that have not run yet. Saving cards already returns the check for them; call this once before mark_built.", {"type": "object", "properties": {}}, check_job),
    ("read_log", "Read the newest rows of the log book (every model call with tokens and seconds).", {"type": "object", "properties": {"limit": {"type": "integer", "description": "How many of the newest rows to read (1 to 200; 20 when left out)."}}}, read_log),
]
TOOLS += [
    ("list_functions", "An index of the job's tools.py without opening it: every top-level function, class and constant with its line range (first and last line) and the first line of its docstring or comment, plus the names defined twice. Never read tools.py whole: call this, then read only the lines you need, and pick new names that are not in this list.", {"type": "object", "properties": {"start": {"type": "integer", "description": "How many entries to skip, to go on after a cut reply."}}}, list_functions),
    ("save_sample", "Save one made-up sample file for a tool step, in the job's samples folder for that card. kind xlsx: give sheets [{name, rows: [[cell, ...], ...]}] (a cell is text, a number, true/false or null) and a file name ending in .xlsx. "
     "kind docx: give paragraphs [text, ...] and a name ending in .docx. kind text (the default for other names): give text; the name ends in .txt, .csv, .json, .md and the like. file is a name inside the card's sample folder (a/b.csv is fine; .. and absolute paths are refused). "
     "Samples are made-up data only. Then record the sample on the card (samples field) with save_card.",
     {"type": "object", "properties": {"card": {"type": "string", "description": "The tool step's card id."}, "file": {"type": "string", "description": "The sample file's name inside the card's sample folder, such as a/b.csv."}, "kind": {"type": "string", "enum": ["xlsx", "docx", "text"], "description": "xlsx, docx or text; left out, it follows the file name."},
      "text": {"type": "string", "description": "The file's text (kind text)."}, "sheets": {"type": "array", "description": "The workbook's sheets (kind xlsx): each {name, rows}.", "items": {"type": "object", "properties": {"name": {"type": "string"}, "rows": {"type": "array", "items": {"type": "array", "items": {}}}}, "required": ["rows"]}},
      "paragraphs": {"type": "array", "description": "The document's paragraphs (kind docx).", "items": {"type": "string"}},
      "to_work": {"type": "string", "description": "Optional. Where this file starts in the work folder (a path under it, such as a/b.csv) when a sample lists it under work: the state an earlier step left behind. The reply gives the entry to add to the sample's work list."}}, "required": ["card", "file"]}, save_sample),
    ("read_failures", "The newest failing tests: the card, what it was given, what was expected, what the local model answered and why it failed. Disputed tests are marked. A very long list is cut: the reply says where to go on (start).", {"type": "object", "properties": {"start": {"type": "integer", "description": "How many failures to skip, to go on after a cut reply."}}}, read_failures),
    ("dispute_test", "Say a test is wrong (it expects something the job's description or the source does not say). The test still runs but does not count as a failure; the user decides. You cannot change or delete a test.",
     {"type": "object", "properties": {"id": {"type": "string", "description": "The id of the test to dispute, as read_failures gives it."}, "why": {"type": "string", "description": "One plain line: why the test is wrong."}}, "required": ["id", "why"]}, dispute_test),
]
TOOLS_TESTS = [
    ("get_job", "What the job is: its title, the list of things it does (names and lines), the source folder (read-only) and the local model's window. It does not show how the cards are worded.", {"type": "object", "properties": {}}, get_job_for_tests),
    ("list_test_targets", "Without cards: a short index of every card to test (id, name, kind, whether it needs tests, how many current tests it has), no detail. With cards (a list of card ids): those cards in full; ask for exactly the ids you were given, and if the reply says some were left out, ask again for those. Each full card is an interface. A card a small local model answers: what it is for, what it is given, how it must answer. A tool step (kind 'runs a tool'): its plain line, what the tool does, its slots, the statuses it can return, what it hands on and its samples (name, note, files, and starts_with_saved_work_files: the files that are already in the work folder when the tool starts). Plus interface_hash and needs_tests.", {"type": "object", "properties": {"cards": {"type": "array", "items": {"type": "string"}, "description": "The card ids to show in full."}}}, list_test_targets),
    ("read_sample", "Read one sample file of a tool step as plain text: a .xlsx as its cells (row by row), a .docx as its paragraphs, anything else as its text (cut to a cap). Use the file names from the tool step's samples. When the file starts in the work folder in a sample, the reply says so.", {"type": "object", "properties": {"card": {"type": "string", "description": "The tool step's id."}, "file": {"type": "string", "description": "A file name from the tool step's samples."}}, "required": ["card", "file"]}, read_sample),
    ("answer_dispute", "Only when your message asks you to: answer the builder's dispute of one of YOUR tests. action withdraw: you agree the test was wrong (it expected something the interface does not promise, or broke a rule of the test harness); the test is taken out and kept in the records as withdrawn with both reasons. You may add replacement: one corrected test for the same case, in the same form as a test in save_tests (the card is the same one); the card's other tests stay as they are. action keep: the interface does promise what the test expects; the test stays and the user decides. why: one plain line, shown beside the builder's reason.",
     {"type": "object", "properties": {"id": {"type": "string", "description": "The test id given in your message."}, "action": {"type": "string", "enum": ["withdraw", "keep"], "description": "withdraw (you agree the test was wrong) or keep (the interface does promise it)."}, "why": {"type": "string", "description": "One plain line, shown beside the builder's reason."}, "replacement": {"type": "object", "additionalProperties": True, "description": "Optional, with withdraw: one corrected test."}}, "required": ["id", "action", "why"]}, answer_dispute),
    ("save_tests", "Save tests. Each: card (target id), name, why, and for a card the model answers: request, values (slot name to text), expect; for a tool step: sample (a sample's name or null), slots (overrides, slot name to text), expect (see your instructions). Tests of every card that appears in the call are replaced; others are kept. unsure: [{card, reason}] for cases you could not decide; a note is saved even when its card has fewer tests than the minimum (or none), and tests may be an empty list in a call of notes alone. A bad call saves nothing and returns the list of what is wrong.",
     {"type": "object", "properties": {"tests": {"type": "array", "description": "The tests to save, each as described above (may be empty in a call of notes alone).", "items": {"type": "object", "additionalProperties": True}}, "unsure": {"type": "array", "description": "Notes for cases you could not decide: each {card, reason}.", "items": {"type": "object", "additionalProperties": True}}}, "required": ["tests"]}, save_tests),
]
BY_NAME = {}

def argument_lines(schema):
    """the lines that name a tool's JSON arguments, for `gaiatree.py tools`: each key, required or optional, its kind and what it means, all from the tool's own schema (the one the builder's MCP server hands to Claude)"""
    props = (schema or {}).get("properties") or {}; req = (schema or {}).get("required") or []
    if not props: return ["    Arguments: none."]
    out = ["    Arguments (JSON keys):"]
    for k, p in props.items():
        kind = ("one of " + ", ".join(p["enum"])) if p.get("enum") else p.get("type") or "any"
        out.append("      %s (%s, %s)%s" % (k, "required" if k in req else "optional", kind, (": " + p["description"]) if p.get("description") else ""))
    return out

def run_tool(t, args):
    """calls a tool (name, description, schema, function) after one check for every tool: each required argument is there. A missing one is named, with what it is, before anything runs."""
    name, _desc, schema, fn = t
    if not isinstance(args, dict): raise Fail("The arguments of %s must be one JSON object ({...}). Nothing was called." % name)
    props = schema.get("properties") or {}; miss = [k for k in schema.get("required") or [] if args.get(k) is None]
    if miss:
        what = " ".join("%s: %s" % (k, (props.get(k) or {}).get("description") or "(no description)") for k in miss)
        raise Fail("The tool %s needs %s, which %s missing. %s Its required arguments are: %s. Nothing was called." % (name, ", ".join("the argument " + k for k in miss), "is" if len(miss) == 1 else "are", what, ", ".join(schema.get("required") or [])))
    return fn(args)

def reply(i, result=None, error=None):
    m = {"jsonrpc": "2.0", "id": i}
    if error: m["error"] = error
    else: m["result"] = result
    sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()

def main():
    global ARGS
    global BY_NAME, TOOLS
    ap = argparse.ArgumentParser(); ap.add_argument("--job", required=True); ap.add_argument("--port", type=int, required=True); ap.add_argument("--role", default="build", choices=["build", "tests"])
    ARGS = ap.parse_args()
    if ARGS.role == "tests": TOOLS = TOOLS_TESTS
    BY_NAME = {t[0]: t for t in TOOLS}
    for st in (sys.stdin, sys.stdout):   # the messages are UTF-8 (JSON-RPC); the Windows code page would garble every dash, accent and curly quote
        try: st.reconfigure(encoding="utf-8", errors="replace")
        except Exception: pass
    for line in sys.stdin:
        line = line.strip()
        if not line: continue
        try: m = json.loads(line)
        except Exception: continue
        i, method = m.get("id"), m.get("method")
        if i is None: continue   # a notification: no answer
        if method == "initialize":
            reply(i, {"protocolVersion": (m.get("params") or {}).get("protocolVersion") or "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "gaiatree", "version": "1"}})
        elif method == "tools/list":
            reply(i, {"tools": [{"name": n, "description": d, "inputSchema": s} for n, d, s, _ in TOOLS]})
        elif method == "tools/call":
            p = m.get("params") or {}; t = BY_NAME.get(p.get("name"))
            if not t: reply(i, {"content": [{"type": "text", "text": "No such tool."}], "isError": True}); continue
            try: reply(i, {"content": [{"type": "text", "text": run_tool(t, p.get("arguments") or {})}]})
            except Fail as ex: reply(i, {"content": [{"type": "text", "text": str(ex)}], "isError": True})
            except Exception as ex: reply(i, {"content": [{"type": "text", "text": "%s: %s" % (type(ex).__name__, ex)}], "isError": True})
        elif method == "ping": reply(i, {})
        else: reply(i, error={"code": -32601, "message": "Method not found"})

if __name__ == "__main__":
    main()

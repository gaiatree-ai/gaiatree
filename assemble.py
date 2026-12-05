# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Puts a card's text together from the card's own parts, its connections and its slots. Same rules as the page.
# No wording of its own: every word comes from the tree file. Only option letters, " - " and ":" are added.
import json, sys

NL = "\n"
L = "abcdefghijklmnopqrstuvwxyz"

def block_by(T, i):
    for b in T["blocks"]:
        if b["id"] == i: return b
    return None

def pkg_by(T, i):
    for p in T.get("packages") or []:
        if p.get("id") == i: return p
    return None

def next_label(T, n):
    b = block_by(T, n["to"])
    return b["label"] if b else ("Finish" if n["to"] == "@end" else "Stop and ask you")

def input_for(T, card):
    for b in T["blocks"]:
        if b.get("kind") == "input" and any(n and n.get("to") == card["id"] for n in b.get("next") or []): return b
    return None

def path_of(T, card):
    if not card.get("skill") or card.get("kind") == "path": return None
    for b in T["blocks"]:
        if b.get("kind") == "path" and b.get("skill") == card["skill"]: return b
    return None

def addons(T, card):
    ids = list(card.get("attach") or [])
    pc = path_of(T, card)
    for i in (pc.get("attach") or []) if pc else []:
        if i not in ids: ids.append(i)
    return [p for p in (pkg_by(T, i) for i in ids) if p]

def is_written(card):
    return bool(card.get("instruction")) and card.get("kind") not in ("path", "input") and card.get("type") not in ("tool", "gate")

def lists_next(card):
    return card.get("type") != "write" and card.get("pick") != "data"

def opt_line(T, n, i):
    t = block_by(T, n["to"])
    d = n.get("when") or (t.get("playbook") if t and t.get("kind") == "path" else "") or ""
    return L[i] + ") " + next_label(T, n) + (" - " + d if d else "")

# ---------- a write card that fills several fields ("LLM fills"): a write card with `fields`
FIELD_KINDS = ("text", "number", "date", "choice", "yesno")
FIELDS_END = "Answer with a JSON object that has these fields only. When the text does not say what an optional field asks for, leave that field empty (null) and never guess."

def _whole(x, default, low=1, high=None):
    """a whole number from the card (not a flag, not text), else the default; below low or above high it is the default too"""
    if isinstance(x, float) and x.is_integer(): x = int(x)
    if isinstance(x, bool) or not isinstance(x, int) or x < low or (high is not None and x > high): return default
    return x

def fields_of(card):
    """the fields of a write card that fills several fields, cleaned: [{name, kind, choices, maxWords, optional, means}]. [] for any other card.
    A kind that is not one of FIELD_KINDS is read as text (check_tree reports it)."""
    raw = card.get("fields")
    if card.get("type") != "write" or not isinstance(raw, list): return []
    out = []
    for f in raw:
        if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not f["name"].strip(): continue
        k = f.get("kind") if f.get("kind") in FIELD_KINDS else "text"
        ch = [c.strip() for c in f.get("choices") or [] if isinstance(c, str) and c.strip()] if isinstance(f.get("choices"), list) else []
        out.append({"name": f["name"].strip(), "kind": k, "choices": ch, "maxWords": _whole(f.get("maxWords"), 12), "optional": f.get("optional") is True, "means": str(f.get("means") or "").strip()})
    return out

def lines_of(card):
    """how many lines a write card's answer may have (1 to 100, default 1); a card that fills fields has no lines"""
    if card.get("type") != "write" or fields_of(card): return 1
    return _whole(card.get("lines"), 1, 1, 100)

def field_form(f):
    """a field's form in plain words, as the model is told it"""
    k = f["kind"]
    if k == "number": s = "a number"
    elif k == "date": s = "a date written as YYYY-MM-DD"
    elif k == "choice": s = "exactly one of: " + ", ".join(f["choices"])
    elif k == "yesno": s = "yes or no"
    else: s = "one line of text, at most %d words" % f["maxWords"]
    return s + (" (optional)" if f["optional"] else "")

def fields_text(card):
    """the generated block that lists a card's fields: one line per field, then one fixed sentence. Only the card's own words and these few fixed ones."""
    fs = fields_of(card)
    return NL.join(["%s: %s - %s" % (f["name"], field_form(f), f["means"]) for f in fs] + [FIELDS_END])

def fields_schema(card):
    """the object schema the model server is asked to force: every field is a key; an optional one may also be null"""
    props = {}
    for f in fields_of(card):
        k = f["kind"]
        t = {"number": "number", "yesno": "string"}.get(k, "string")
        p = {"type": [t, "null"] if f["optional"] else t}
        if k == "choice": p["enum"] = f["choices"] + ([None] if f["optional"] else [])
        elif k == "yesno": p["enum"] = ["yes", "no"] + ([None] if f["optional"] else [])
        props[f["name"]] = p
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}

def fills_room(card):
    """answer room for a card that fills fields when the card sets none: 24, plus per field 2 tokens for each allowed word of a text and 10 for any other kind"""
    return 24 + sum(2 * f["maxWords"] if f["kind"] == "text" else 10 for f in fields_of(card))

def parts(T, card):
    """Fixed parts of a written card, in the order they are sent."""
    out = []
    rules = [r for r in card.get("rules") or [] if r and r.strip()]
    if rules: out.append({"key": "rules", "label": "Rules for the LLM", "text": NL.join(rules)})
    out.append({"key": "instruction", "label": "This card's instruction", "text": card["label"] + NL + card["instruction"]})
    if fields_of(card): out.append({"key": "fields", "label": "Fields to fill (made from the card)", "text": fields_text(card)})
    for p in addons(T, card):
        if p.get("text"): out.append({"key": "addon", "label": p["name"] + " (add-on)", "text": p["name"] + ":" + NL + p["text"]})
    nxt = [n for n in card.get("next") or [] if n]
    if lists_next(card):
        for i, n in enumerate(nxt): out.append({"key": "option", "label": "Next steps, one line each", "text": opt_line(T, n, i)})
    d = card.get("done") or {}
    if d.get("on") and d.get("now"): out.append({"key": "done", "label": "Done-list", "text": d["now"], "cap": d.get("cap", 60)})
    if card.get("answer"):
        ls = [L[i] for i in range(len(nxt))]
        letters = ls[0] if len(ls) == 1 else ", ".join(ls[:-1]) + " or " + ls[-1] if ls else ""
        out.append({"key": "answer", "label": "How to answer", "text": card["answer"].replace("{letters}", letters)})
    return out

def system_text(T, card):
    groups, opts = [], []
    for p in parts(T, card):
        if p["key"] == "option": opts.append(p["text"]); continue
        if opts: groups.append(NL.join(opts)); opts = []
        groups.append(p["text"])
    if opts: groups.append(NL.join(opts))
    return (NL + NL).join(groups)

def sent_slots(card):
    return [s for s in card.get("slots") or [] if s and s.get("send")]

def user_text(T, card, value=None, values=None):
    """value: the request text for a card fed by an input card. values: {slot name: text} for slots that are sent."""
    out = []
    i = input_for(T, card)
    if i: out.append((i.get("prefix") or "") + (i.get("value") or "" if value is None else value))
    for s in sent_slots(card):
        src = block_by(T, s.get("from") or "")
        v = (values or {}).get(s["name"])
        if v is None: v = "{" + s["name"] + (" from " + src["label"] if src else "") + "}"
        if v == "": continue  # nothing handed on yet (for example no advice so far): the part is left out
        out.append(s["name"] + ":" + NL + v)
    return (NL + NL).join(out)

def cap_text(text, cap, lines=False):
    """Limits text to cap tokens (a slot's or an input card's `cap`), using the same estimate as the sizing: 4 characters to a token.
    A cap that is missing or 0 sets no limit. lines=True keeps whole lines (a numbered list the model picks from), so no line is cut in half.
    Returns (text, cut): cut is True when something was left out."""
    try: cap = int(cap or 0)
    except (TypeError, ValueError): cap = 0
    text = text if isinstance(text, str) else str(text)
    room = cap * 4
    if cap <= 0 or len(text) <= room: return text, False
    if lines:
        out, used = [], 0
        for ln in text.split(NL):
            if used + len(ln) + 1 > room and out: break
            if not out and len(ln) > room:   # an item that cannot be divided and does not fit is an error, never a cut item that could become the chosen value
                raise ValueError("the first item of the list is %d characters, more than this slot's cap of %d tokens (about %d characters) allows, and an item is never cut in half" % (len(ln), cap, room))
            out.append(ln); used += len(ln) + 1
        return NL.join(out), True
    cut = text[:room]
    sp = max(cut.rfind(" "), cut.rfind(NL))
    if sp > room * 0.8: cut = cut[:sp]
    return cut.rstrip(), True

def prepare_sent(slots, input_cap, lines, values, request_text, on_cut=None):
    """What really goes to the model: each sent slot's text and the request cut to their caps, with nothing stripped. The runner and the test coverage count both use this one function.
    slots: the sent slots (name and cap); input_cap: the input card's cap or None when the card is not given the request; lines: True for a card that picks a line.
    on_cut(what, before, after, cap) is called for each cut. Returns (values, request text). A line longer than its cap raises ValueError."""
    out = dict(values)
    for s in slots:
        v = out.get(s["name"])
        if s.get("cap") and isinstance(v, str):
            t, c = cap_text(v, s["cap"], lines=lines)
            if c:
                if on_cut: on_cut("slot " + s["name"], len(v), len(t), s["cap"])
                out[s["name"]] = t
    if input_cap and request_text is not None:
        t, c = cap_text(request_text, input_cap)
        if c:
            if on_cut: on_cut("the request", len(request_text), len(t), input_cap)
            request_text = t
    return out, request_text

def answer_room(card):
    """the tokens left for the answer: the card's answerRoom, else the same default the engine asks with (60 for a card that writes, 8 for one that picks)"""
    return int(card.get("answerRoom") or (fills_room(card) if fields_of(card) else 60 if card.get("type") == "write" else 8))

def counts_for(T, use=None):
    """The tree's measured counts (T["counts"]) when they were made for the model in use, else {} (every size is then an estimate).
    use: the settings (model; host and runtime too when the counts name them) or a model name. None takes the counts as they are."""
    c = T.get("counts")
    if not isinstance(c, dict): return {}
    if use is None: return c
    cfg = {"model": use} if isinstance(use, str) else (use or {})
    if not c.get("model") or c.get("model") != cfg.get("model"): return {}
    if c.get("host") and cfg.get("host") and str(c["host"]).rstrip("/") != str(cfg["host"]).rstrip("/"): return {}
    if c.get("runtime") and str(c["runtime"]).lower() != str(cfg.get("runtime") or "ollama").lower(): return {}
    return c

def estimate(T, card, use=None):
    """Token estimate for a written LLM card: {"fixed", "room", "answer", "total"}. None for a card that is not written.
    use: the settings or model in use; counts measured for another model are not used (see counts_for)."""
    import math
    if not is_written(card): return None
    counts = counts_for(T, use)
    measured = {p.get("text"): p.get("tokens") for p in counts.get("parts") or []}
    fixed = 0
    for p in parts(T, card):
        if p["key"] == "done": continue
        fixed += measured[p["text"]] if measured.get(p["text"]) is not None else math.ceil(len(p["text"]) / 4)
    fixed += (counts.get("overhead") or {}).get(card["id"], 0)
    room = 0
    inp = input_for(T, card)
    if inp: room += inp.get("cap") or 0
    d = card.get("done") or {}
    if d.get("on"): room += d.get("cap", 60)
    for s in sent_slots(card):
        if s.get("cap") is not None: room += s["cap"]
        elif s.get("who") == "fixed": room += math.ceil(len(s.get("value") or "") / 4)
    answer = answer_room(card)
    return {"fixed": fixed, "room": room, "answer": answer, "total": fixed + room + answer}

def size_report(T, card, use=None):
    """Token table for a written LLM card, for the dashboard. None if the card is not written.
    parts: each fixed part {label, tokens, tag} (tag measured when the part's exact text is in counts.parts measured for the model in use, else estimate = ceil(chars/4));
    room: the parts that change {label, tokens}; answer: room for the answer; fixed, room_total, total (same sums as estimate(),
    except that a card with no measured overhead gets a default of 20 for the chat markers instead of 0).
    use: the settings or model in use; counts measured for another model are treated as absent (see counts_for)."""
    import math
    if not is_written(card): return None
    counts = counts_for(T, use)
    measured = {p.get("text"): p.get("tokens") for p in counts.get("parts") or []}
    out, opt, all_known = [], None, True
    for p in parts(T, card):
        if p["key"] == "done": continue
        m = measured.get(p["text"])
        tk = m if m is not None else math.ceil(len(p["text"]) / 4)
        if m is None: all_known = False
        if p["key"] == "option":
            if opt is None:
                opt = {"label": p["label"], "tokens": 0, "tag": "measured"}; out.append(opt)
            opt["tokens"] += tk
            if m is None: opt["tag"] = "estimate"
            continue
        out.append({"label": p["label"], "tokens": tk, "tag": "measured" if m is not None else "estimate"})
    oh = (counts.get("overhead") or {}).get(card["id"])
    out.append({"label": "Chat markers and blank lines", "tokens": oh if oh is not None else 20, "tag": "measured" if (oh is not None and all_known) else "estimate"})
    room = []
    inp = input_for(T, card)
    if inp: room.append({"label": (inp.get("label") or "Input") + " (room for the request)", "tokens": inp.get("cap") or 0})
    d = card.get("done") or {}
    if d.get("on"): room.append({"label": "Done-list", "tokens": d.get("cap", 60)})
    for s in sent_slots(card):
        if s.get("cap") is not None: room.append({"label": s["name"], "tokens": s["cap"]})
        elif s.get("who") == "fixed": room.append({"label": s["name"] + " (fixed text)", "tokens": math.ceil(len(s.get("value") or "") / 4)})
        else: room.append({"label": s["name"] + " (no room set)", "tokens": 0})
    answer = answer_room(card)
    fixed = sum(x["tokens"] for x in out); room_total = sum(x["tokens"] for x in room)
    return {"parts": out, "room": room, "answer": answer, "fixed": fixed, "room_total": room_total, "total": fixed + room_total + answer}

if __name__ == "__main__":
    T = json.load(open(sys.argv[1], encoding="utf-8"))
    c = block_by(T, sys.argv[2] if len(sys.argv) > 2 else T["start"])
    print(system_text(T, c)); print(); print(user_text(T, c))

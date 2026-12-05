# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree job check, stdlib only. Knows no job. Reads a job and says what is wrong, in plain words; runs nothing.
# Lives at the program root so the engine (runner.py) can run it at the start of a run without the dashboard;
# dashboard/treeutil.py re-exports every name here, so the dashboard and the tests call it as before.
import ast, json, re
import runner as R
import assemble as A
import steps as ST

def wires(b): return [n for n in b.get("next") or [] if isinstance(n, dict)]

# ---------- reading tools.py without running it
def repeated_names(text):
    """the names tools.py defines more than once at its top level (a function, a class or a plain assignment), with the lines: all of a job's tools share one file, so a second definition silently replaces the first"""
    try: tree = ast.parse(text)
    except SyntaxError: return []
    seen = {}
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): names = [n.name]
        elif isinstance(n, ast.Assign): names = [t.id for t in n.targets if isinstance(t, ast.Name)]
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None: names = [n.target.id]
        else: names = []
        for nm in names: seen.setdefault(nm, []).append(n.lineno)
    return sorted((nm, lines) for nm, lines in seen.items() if len(lines) > 1)

def index_tools(text):
    """-> (entries, repeated, error): every top-level function, class and constant of tools.py read with ast, never run. An entry is {name, kind (function, class or constant), lines [first, last], about}:
    about is the first line of the docstring, else the comment on the line above or at the end of the first line. repeated: the names defined more than once, with their lines (see repeated_names)."""
    try: tree = ast.parse(text)
    except SyntaxError as e: return [], [], "tools.py has a syntax error on line %s: %s" % (e.lineno, e.msg)
    src = text.splitlines(); out = []
    def comment(first):
        m = re.search(r"\s#\s*(.*)$", src[first - 1]) if 0 < first <= len(src) else None
        above = src[first - 2].strip() if first >= 2 and first - 2 < len(src) else ""
        return m.group(1).strip() if m else above.lstrip("#").strip() if above.startswith("#") else ""
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): names = [n.name]; kind = "class" if isinstance(n, ast.ClassDef) else "function"
        elif isinstance(n, ast.Assign): names = [t.id for t in n.targets if isinstance(t, ast.Name)]; kind = "constant"
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name): names = [n.target.id]; kind = "constant"
        else: continue
        first = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])]); doc = ast.get_docstring(n) if kind != "constant" else None
        about = (doc or "").strip().splitlines()[0].strip() if doc and doc.strip() else comment(first)
        for nm in names: out.append({"name": nm, "kind": kind, "lines": [first, getattr(n, "end_lineno", n.lineno)], "about": about[:160]})
    return out, [{"name": nm, "lines": lines} for nm, lines in repeated_names(text)], None

def read_tools(text):
    """-> (functions, error). functions: name -> {ok_args, statuses (set), unreadable (bool), returns (count), keys (set or None)}"""
    try: tree = ast.parse(text)
    except SyntaxError as e: return {}, "tools.py has a syntax error on line %s: %s" % (e.lineno, e.msg)
    fns = {}
    for n in tree.body:
        if not isinstance(n, ast.FunctionDef): continue
        a = n.args
        info = {"ok_args": [x.arg for x in a.args] == ["slots"] and not a.vararg and not a.kwarg and not a.kwonlyargs and not a.defaults, "statuses": set(), "unreadable": False, "returns": 0, "keys": set()}
        stack = list(n.body)
        while stack:
            s = stack.pop()
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)): continue
            stack += list(ast.iter_child_nodes(s))
            if isinstance(s, ast.Return):
                info["returns"] += 1; v = s.value
                if not (isinstance(v, ast.Tuple) and len(v.elts) >= 1): info["unreadable"] = True; info["keys"] = None; continue
                first = v.elts[0]; opts = [first.body, first.orelse] if isinstance(first, ast.IfExp) else [first]
                for o in opts:
                    if isinstance(o, ast.Constant) and isinstance(o.value, str): info["statuses"].add(o.value)
                    else: info["unreadable"] = True
                vals = v.elts[1] if len(v.elts) > 1 else None
                if isinstance(vals, ast.Dict) and all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in vals.keys) and info["keys"] is not None:
                    info["keys"] |= {k.value for k in vals.keys}
                else: info["keys"] = None
        fns[n.name] = info
    return fns, None

PATH_NAME_RE = re.compile(r"(?<![a-z])(path|paths|file|files|filename|folder|directory|dir|workbook|spreadsheet|tracker|csv|xlsx|docx|document)(?![a-z])")

def TK_path_like(v):
    """does this fixed text look like a place on disk? (the same guess the tool tests make as a fallback)"""
    v = str(v or "").strip()
    if not v or chr(10) in v: return False
    if re.match(r"^[A-Za-z]:[\\/]", v) or v.startswith(("\\\\", "/", "~", "./", ".\\", "../", "..\\")): return True
    if ("/" in v or "\\" in v) and (not re.search(r"\s", v) or re.search(r"\.[A-Za-z0-9]{1,5}$", v)): return True
    return bool(re.search(r"^[^\s]+\.[A-Za-z][A-Za-z0-9]{0,4}$", v))

def catch_all(w): return (w.get("when") or "").startswith(("anything else", "other"))

def _whole_ok(x, low, high=None):
    if isinstance(x, float) and x.is_integer(): x = int(x)
    return isinstance(x, int) and not isinstance(x, bool) and x >= low and (high is None or x <= high)

def fills_problems(b, label):
    """what is wrong with `fields` (a write card that fills several fields) and `lines` (a write card whose answer may have several lines), in plain words"""
    P = []; k = R.card_kind(b)
    if "fields" in b:
        fs = b["fields"]
        if k != "write": P.append("%s has fields, but only a write card can fill fields." % label)
        elif not isinstance(fs, list) or not fs: P.append("%s: fields must be a list with at least one field." % label)
        else:
            seen = set()
            for n, f in enumerate(fs, 1):
                if not isinstance(f, dict): P.append("%s: field %d is not an object." % (label, n)); continue
                nm = f.get("name"); tag = "%s: the field %s" % (label, json.dumps(nm) if isinstance(nm, str) and nm.strip() else "number %d" % n)
                if not isinstance(nm, str) or not nm.strip(): P.append("%s has no name." % tag)
                else:
                    if nm.strip().startswith("_"): P.append("%s starts with an underscore; such a name is never handed on." % tag)
                    if nm.strip() in seen: P.append("%s is named twice." % tag)
                    seen.add(nm.strip())
                kd = f.get("kind")
                if kd not in A.FIELD_KINDS: P.append("%s needs a kind: one of %s." % (tag, ", ".join(A.FIELD_KINDS)))
                if kd == "choice":
                    ch = f.get("choices")
                    if not (isinstance(ch, list) and ch and all(isinstance(c, str) and c.strip() for c in ch)): P.append("%s is a choice but has no choices (a list of short texts)." % tag)
                    elif len({c.strip() for c in ch}) != len(ch): P.append("%s lists a choice twice." % tag)
                if not (isinstance(f.get("means"), str) and f["means"].strip()): P.append("%s has no means: one plain line saying what belongs in it." % tag)
                if "optional" in f and not isinstance(f["optional"], bool): P.append("%s has optional set to %s; it must be true or false." % (tag, json.dumps(f["optional"])))
                if "maxWords" in f and not _whole_ok(f["maxWords"], 1): P.append("%s has maxWords set to %s; it must be a whole number of 1 or more." % (tag, json.dumps(f["maxWords"])))
            for g in b.get("gives") or []:
                if g not in seen: P.append("%s gives %s, which is not one of its fields." % (label, json.dumps(g)))
    if "lines" in b:
        if k != "write": P.append("%s has lines, but only a write card can have lines." % label)
        elif isinstance(b.get("fields"), list) and b["fields"]: P.append("%s has both fields and lines; a card that fills fields has one line for each field." % label)
        elif not _whole_ok(b["lines"], 1, 100): P.append("%s has lines set to %s; it must be a whole number from 1 to 100." % (label, json.dumps(b["lines"])))
    return P

def back_path_cards(adj, byid, b):
    """for an @each card: how many cards a run walks to come back to it from its item wire (the card itself counted), or None when no route leads back"""
    wire = next((w for w in wires(b) if w.get("when") == "item"), None)
    if not wire or wire.get("to") not in byid: return None
    me = b.get("id"); dist = {wire["to"]: 1}; q = [wire["to"]]
    while q:
        v = q.pop(0)
        if v == me: return dist[v]
        for w in adj.get(v, []):
            if w not in dist: dist[w] = dist[v] + 1; q.append(w)
    return None

def means_missing(ws):
    """the status words of a tool step's wires that carry no `means` (one plain line saying when the tool gives that status and whether it wrote anything); the catch-all wire and done_by_user need none"""
    return [str(w.get("when")) for w in ws if str(w.get("when") or "").strip() and not catch_all(w) and w.get("when") != "done_by_user" and not str(w.get("means") or "").strip()]

SAVED_WITH_MEANS = "claude-2"   # the editedBy mark of a card saved through the builder's save_card or save_cards from the version that asks every tool wire for its means

NO_STOP = "(no stop)"   # a problem that is shown but never stops a run: it belongs to cards a run never gets to, or it is a size the run measures itself, with the real text, just before it sends

class _Found(list):
    """the problems found, each remembering which card was being checked when it was added: None (no one card), a card id, a tuple of ids, or NO_STOP"""
    def __init__(self): super().__init__(); self.cur = None; self.cards = []
    def append(self, x): super().append(x); self.cards.append(self.cur)
    def extend(self, xs):
        for x in xs: self.append(x)

def norm_name(x): return str(x).strip().lower()

def declared_outputs(b, fns):
    """the names of the values a card CAN hand on to a slot, the way a run hands them (a set), or None when they can not be known without running it (a tool whose returns are not all literal).
    A name that starts with an underscore is the engine's own note and is never handed to a slot, so it is never in the set. fns: read_tools(...)[0] of the job's tools.py"""
    out = _declared(b, fns)
    return None if out is None else {x for x in out if not str(x).startswith("_")}

def _declared(b, fns):
    k = R.card_kind(b); gives = [g for g in b.get("gives") or [] if isinstance(g, str)]
    if k == "gate": return set(gives) | {"Your yes"}
    if k == "tool":
        tn = (b.get("tool") or {}).get("name")
        if isinstance(tn, str) and tn.startswith(ST.PREFIX): return (set(gives) | ST.value_keys(tn)) if ST.known(tn) else None
        f = fns.get(tn) if isinstance(tn, str) else None
        return set(gives).union(f["keys"]) if f and f["keys"] is not None else (set(gives) if gives else None)
    if k == "write": return {f["name"] for f in A.fields_of(b)} if A.fields_of(b) else {gives[0] if gives else "Text"}
    if k == "pick" and b.get("pick") == "data": return {gives[0] if gives else "Choice"}
    return set()

def all_outputs(T, tools_text):
    """card id -> declared_outputs of that card (None when unknown)"""
    fns = read_tools(tools_text or "")[0]
    return {b["id"]: declared_outputs(b, fns) for b in T.get("blocks") or [] if isinstance(b, dict) and isinstance(b.get("id"), str)}

def closed_loops(blocks, adj, wires_of):
    """sets of cards that wire only to each other: more than one card, or one card that wires to itself, with no wire leaving the set and none to @end or @ask. In the order of the cards."""
    ids = [b["id"] for b in blocks if isinstance(b.get("id"), str)]; idx, low, on, st, out, n = {}, {}, set(), [], [], [0]
    def visit(v0):   # Tarjan's strongly connected sets, with a stack of its own so a long chain of cards cannot run the recursion out
        work = [(v0, iter(adj.get(v0, [])))]; idx[v0] = low[v0] = n[0]; n[0] += 1; st.append(v0); on.add(v0)
        while work:
            v, it = work[-1]
            for w in it:
                if w not in idx: idx[w] = low[w] = n[0]; n[0] += 1; st.append(w); on.add(w); work.append((w, iter(adj.get(w, [])))); break
                if w in on: low[v] = min(low[v], idx[w])
            else:
                work.pop()
                if work: low[work[-1][0]] = min(low[work[-1][0]], low[v])
                if low[v] == idx[v]:
                    comp = set()
                    while True:
                        w = st.pop(); on.discard(w); comp.add(w)
                        if w == v: break
                    out.append(comp)
    for i in ids:
        if i not in idx: visit(i)
    res = []
    for comp in out:
        if len(comp) == 1 and next(iter(comp)) not in adj.get(next(iter(comp)), []): continue
        if all(to in comp for c in comp for to in wires_of[c]): res.append([i for i in ids if i in comp])
    return res

def check_tree(T, tools_text, window, budget, ran_ids, browser_sites=None, use=None):
    """-> {problems, warnings, notes, summary, by_card, tree_level}. Runs nothing. ran_ids: card ids that appear in the job's log book (it only decides which tool steps are noted as not run yet). use: the settings in force (model, host, runtime), so sizes measured for another model count as estimates; None takes the tree's measured sizes as they are.
    by_card: card id -> its problems (a problem that belongs to several cards is in each of them); tree_level: the problems that belong to no one card; the run uses both at its start."""
    P, W, N = _Found(), [], []
    blocks = [b for b in T.get("blocks") or [] if isinstance(b, dict)]
    name = lambda b: '"%s" (%s)' % (b.get("label") or b.get("id"), b.get("id"))
    if not blocks:
        return {"problems": ["The job has no cards yet."], "warnings": [], "notes": [], "summary": "0 cards.", "by_card": {}, "tree_level": ["The job has no cards yet."]}
    ids = [b.get("id") for b in blocks]
    for i in sorted({x for x in ids if ids.count(x) > 1}, key=str): P.append("Two cards share the id %s." % i)
    byid = {b.get("id"): b for b in blocks if isinstance(b.get("id"), str)}
    start = T.get("start")
    if not start: P.append("The job has no first card (start is empty). Use set_job to name it.")
    elif start not in byid: P.append("The first card (start) is %s, which is not a card." % start)
    pk = {p.get("id") for p in T.get("packages") or [] if isinstance(p, dict)}
    fns, terr = read_tools(tools_text)
    if terr: P.append(terr)
    for nm, lines in repeated_names(tools_text or ""): P.append("tools.py defines %s more than once (lines %s). Every tool of the job shares this file, so the later one replaces the earlier and can break a step built before. Give each its own name." % (nm, ", ".join(str(x) for x in lines)))
    # wires
    adj = {}; wires_all = {}
    for b in blocks:
        adj[b.get("id")] = []; P.cur = b.get("id"); wires_all[b.get("id")] = [n.get("to") for n in wires(b)]
        for n in wires(b):
            to = n.get("to")
            if to in ("@end", "@ask"): continue
            if to not in byid: P.append("%s has a wire to %s, which is not a card, @end or @ask." % (name(b), to))
            else: adj[b.get("id")].append(to)
    P.cur = None
    # reachable from the start
    seen = set()
    if start in byid:
        q = [start]; seen.add(start)
        while q:
            for w in adj.get(q.pop(), []):
                if w not in seen: seen.add(w); q.append(w)
        un = [b for b in blocks if b.get("id") not in seen and R.card_kind(b) != "input"]
        P.cur = NO_STOP
        if un: P.append("Cards that can not be reached from the first card: " + ", ".join(name(b) for b in un) + ".")
        P.cur = None
    outs = all_outputs(T, tools_text)
    for loop in closed_loops(blocks, adj, wires_all):   # cards that wire only to each other: a run that gets in never gets out (only max_steps stops it)
        P.cur = tuple(loop); P.append("These cards wire only to each other, with no wire out of them and none to the end or to a stop, so a run that gets in never gets out: %s." % ", ".join(name(byid[i]) for i in loop))
    P.cur = None
    def reach(a):
        s, q = {a}, [a]
        while q:
            for w in adj.get(q.pop(), []):
                if w not in s: s.add(w); q.append(w)
        return s
    # cards a run can reach from the start without passing a stop (a gate): a tool that acts once and is among them acts with no yes before it
    no_stop = set()
    if start in byid and R.card_kind(byid[start]) != "gate":
        q = [start]; no_stop.add(start)
        while q:
            for w in adj.get(q.pop(), []):
                if w not in no_stop and R.card_kind(byid[w]) != "gate": no_stop.add(w); q.append(w)
    W_used = int(window or 0)
    worst = (0, None); llm = tools_n = 0
    for b in blocks:
        k = R.card_kind(b); ws = wires(b); bid = b.get("id"); P.cur = bid
        for a in b.get("attach") or []:
            if a not in pk: P.append("%s attaches the add-on %s, which does not exist." % (name(b), a))
        if k != "gate" and not ws: P.append("%s has no wire, so a run would stop there." % name(b))
        handed = set(b.get("gives") or [])
        P.extend(fills_problems(b, name(b)))
        if k == "tool":
            tools_n += 1
            tn = (b.get("tool") or {}).get("name"); handed = None
            once = b.get("once")
            if once not in (None, False, "", "run", "job"): P.append('%s has once set to %s; it must be "run", "job" or left out.' % (name(b), json.dumps(once)))
            elif once and not any((w.get("when") or "") == "done_by_user" or catch_all(w) for w in ws):
                P.append('%s runs once ("once": "%s"), so it can come back as done_by_user (the user said an earlier try had finished). Give it a wire for done_by_user or an "anything else" wire.' % (name(b), once))
            if once in ("run", "job") and bid in no_stop: W.append('%s acts once ("once": "%s") with no stop before it: a route reaches it without passing a stop that asks the user. Put a stop (gate) before it, or say why none is needed.' % (name(b), once))
            if tn and tn.startswith(ST.PREFIX):   # a ready-made step: its settings, slots and wires are checked against the table in steps.py
                for p_ in ST.card_problems(b): P.append("%s: %s." % (name(b), p_))
                if ST.known(tn) and ST.spec_of(tn).get("warn"):
                    for w_ in ST.spec_of(tn)["warn"](b, browser_sites): W.append("%s: %s." % (name(b), w_))
                if ST.known(tn): handed = set(b.get("gives") or []) | ST.value_keys(tn)
                if tn == "@each":
                    mi = (b.get("set") if isinstance(b.get("set"), dict) else {}).get("max_items", 20); back = back_path_cards(adj, byid, b); lim = int(R.load_settings().get("max_steps") or 200)
                    if back is None: W.append("%s: its item wire never leads back to it, so only the first item is handled." % name(b))
                    elif isinstance(mi, int) and not isinstance(mi, bool) and mi * back > lim: W.append("%s: %d items times %d cards in each round is %d steps, past the run's limit of %d (max_steps). Lower max_items or shorten the way round." % (name(b), mi, back, mi * back, lim))
            elif not tn: P.append("%s is a tool step with no tool named." % name(b))
            elif tn.startswith("_"): P.append("%s names %s, which starts with an underscore, so it is a helper and not a tool." % (name(b), tn))
            elif tn not in fns:
                if not terr: P.append("%s names the tool %s, which is not in tools.py." % (name(b), tn))
            else:
                f = fns[tn]
                if not f["ok_args"]: P.append("The tool %s must take exactly one argument named slots (def %s(slots))." % (tn, tn))
                if not f["returns"]: P.append("The tool %s never returns a status and values." % tn)
                if f["unreadable"]: P.append("Could not read every status of %s: return a literal status word, as in return (\"ok\", {...})." % tn)
                if not any(catch_all(w) for w in ws):
                    have = {w.get("when") for w in ws}
                    for s in sorted(f["statuses"]):
                        if s not in have: P.append("%s uses %s, which can return \"%s\", but no wire says \"%s\" and there is no \"anything else\" wire." % (name(b), tn, s, s))
                if f["keys"] is not None: handed = set(b.get("gives") or []) | f["keys"]
            nomeans = [] if (tn and tn.startswith(ST.PREFIX)) else means_missing(ws)   # a ready-made step's statuses have fixed meanings (the table in steps.py)
            if nomeans: (P if b.get("editedBy") == SAVED_WITH_MEANS else W).append('%s: the wire%s for the status%s %s %s no "means". Give every status of a tool a "means" (the plain line the test writer reads): when the tool gives it, and whether anything was written. Do it for the statuses for an empty, a missing and an unreadable input too.' % (name(b), "" if len(nomeans) == 1 else "s", "" if len(nomeans) == 1 else "es", ", ".join(json.dumps(x) for x in nomeans), "has" if len(nomeans) == 1 else "have"))
            if b.get("id") not in ran_ids: N.append("The tool step %s has not run yet." % name(b))
        elif k in ("pick", "write"):
            llm += 1
            ar = b.get("answerRoom"); room_bad = False
            if ar not in (None, ""):
                try: room_bad = isinstance(ar, bool) or int(ar) != float(ar) or int(ar) <= 0
                except (TypeError, ValueError, OverflowError): room_bad = True
                if room_bad: P.append("%s has an answer room of %s tokens; it must be a whole number above 0." % (name(b), json.dumps(ar)))
            if not A.is_written(b): P.append("%s is not written (it has no instruction)." % name(b))
            elif not room_bad:
                rep = A.size_report(T, b, use); t = rep["total"]; est = any(p["tag"] == "estimate" for p in rep["parts"])
                if t > worst[0]: worst = (t, b)
                if window and t > window: P.cur = NO_STOP; P.append("%s is %d tokens%s, over the model's window of %d." % (name(b), t, " (estimate)" if est else "", window)); P.cur = bid   # the size counts every slot at its cap; the run measures the real text just before it sends, and stops then
                elif budget and t > budget: W.append("%s is %d tokens%s, over the budget of %d per card." % (name(b), t, " (estimate)" if est else "", budget))
            if k == "pick" and b.get("pick") != "data" and len(ws) < 2: P.append("%s is an LLM pick with %d wire(s); it needs at least two." % (name(b), len(ws)))
            if handed is not None: handed |= {"Choice"} if b.get("pick") == "data" else ({"Text"} if k == "write" else set())
            if k == "write" and A.fields_of(b) and handed is not None: handed = set(b.get("gives") or []) | {f["name"] for f in A.fields_of(b)}
        elif k == "gate":
            if not ws or any(not str(w.get("answer") or "").strip() for w in ws): P.append("The stop %s needs an answer word on every wire." % name(b))
            if handed is not None: handed |= {"Your yes"}
        # wires of a model pick: as many as it has answer letters, each to a different place, and no two places under one name (a test and a reader judge by the place, not the name)
        if k == "pick" and b.get("pick") != "data":
            if len(ws) > len(A.L): P.append("%s is an LLM pick with %d wires, but the model can only answer with one of %d letters." % (name(b), len(ws), len(A.L)))
            seen_to, seen_lab = set(), {}
            for w in ws:
                to = w.get("to"); lab = (byid[to].get("label") if to in byid else "Finish" if to == "@end" else "Stop and ask you")
                if to in seen_to: P.append("%s has two wires to the same place (%s)." % (name(b), lab))
                elif str(lab).strip().lower() in seen_lab and seen_lab[str(lab).strip().lower()] != to: P.append("%s has two wires to different cards that are both called %s, so they cannot be told apart. Give one a different label." % (name(b), lab))
                seen_to.add(to); seen_lab[str(lab).strip().lower()] = to
        # slots: each has a name that is its own, and a fixed slot says what it holds
        names_seen = set()
        for s in b.get("slots") or []:
            if not isinstance(s, dict): continue
            sn = str(s.get("name") or "").strip()
            if not sn: P.append("%s has a slot with no name." % name(b))
            elif sn in names_seen: P.append("%s has two slots called %s." % (name(b), sn))
            names_seen.add(sn)
            if s.get("who") == "fixed" and not str(s.get("value") or "").strip(): P.append("%s has a fixed slot %s with no text in it." % (name(b), sn or "(no name)"))
            if "path" in s and not isinstance(s["path"], bool): P.append("%s: the slot %s has path set to %s; it must be true or false." % (name(b), sn, json.dumps(s["path"])))
            if "optional" in s and not isinstance(s["optional"], bool): P.append("%s: the slot %s has optional set to %s; it must be true or false." % (name(b), sn, json.dumps(s["optional"])))
            elif "optional" in s and s.get("who") != "you": P.append("%s: the slot %s has an optional setting, but only a slot the user fills in (who: you) can be optional." % (name(b), sn))
            if k == "tool" and s.get("who") == "fixed" and sn == "Work folder" and R.work_folder_problem(s.get("value")): P.append("%s: %s." % (name(b), R.work_folder_problem(s.get("value"))))
            if k == "tool" and s.get("who") == "fixed" and sn != "Work folder" and s.get("path") is None and TK_path_like(s.get("value")) and not PATH_NAME_RE.search(sn.lower()):
                W.append("%s: the fixed slot %s holds %s, which looks like a place on disk. Mark the slot \"path\": true (or false if it is not one) so tests never use the real place." % (name(b), sn, json.dumps(str(s.get("value"))[:80])))
        for x in b.get("slots") or []:
            if isinstance(x, dict) and "ask" in x and not (isinstance(x["ask"], str) and x["ask"].strip()): P.append("%s: the slot %s has an ask that is not text." % (name(b), x.get("name")))
            elif isinstance(x, dict) and x.get("who") == "you" and not str(x.get("value") or "").strip() and not x.get("ask") and (byid.get(x.get("from") or "") or {}).get("kind") != "input" and (byid.get(x.get("from") or "") or {}).get("type") != "gate":
                W.append("%s: the slot %s is asked of the user but has no ask. Give it the question to show, in plain words (\"ask\": \"...\"), so the user is not shown the slot's name." % (name(b), x.get("name")))
        asks = [str(x.get("name")) for x in b.get("slots") or [] if isinstance(x, dict) and x.get("who") == "you" and not str(x.get("value") or "").strip()]
        if asks: N.append("%s will stop and ask you to fill in: %s." % (name(b), ", ".join(asks)))
        # slots
        slotnames = set()
        for s in b.get("slots") or []:
            if not isinstance(s, dict): continue
            slotnames.add(str(s.get("name") or "").strip()); f = s.get("from")
            if not f or s.get("who") == "fixed": continue
            src = byid.get(f)
            if src is None: P.append("%s has a slot %s taken from %s, which is not a card." % (name(b), s.get("name"), f)); continue
            if bid not in reach(f) or f == bid: P.append("%s has a slot %s taken from %s, which does not come earlier on any route." % (name(b), s.get("name"), name(src)))
            elif outs.get(f) == set() and not (s.get("who") == "you" and R.card_kind(src) == "input"): P.append("%s has a slot %s taken from %s, which hands no values on." % (name(b), s.get("name"), name(src)))
            if s.get("who") != "you" and (bid in reach(f) and f != bid):   # which value of the earlier card the slot receives
                have, take = outs.get(f), s.get("take"); sn = str(s.get("name") or "").strip()
                if take is not None and not (isinstance(take, str) and take.strip()): P.append("%s: the slot %s has take set to %s; it must be the name of one of the values %s hands on." % (name(b), sn, json.dumps(take), name(src)))
                elif isinstance(take, str) and have is not None and norm_name(take) not in {norm_name(x) for x in have}:
                    P.append("%s: the slot %s takes %s from %s, which does not hand on a value of that name (it hands on: %s)." % (name(b), sn, json.dumps(take), name(src), ", ".join(sorted(have)) or "no values"))
                elif take is None and have is not None and len(have) > 1 and norm_name(sn) not in {norm_name(x) for x in have}:
                    W.append("%s: the slot %s has no value of its name in %s, so it takes the first value that card hands on, which may be the wrong one: %s hands on %s. Set take on the slot to the one it should receive." % (name(b), sn, name(src), name(src), ", ".join(sorted(have))))
        # blanks in say lines
        def blanks(text, where):
            for m in re.findall(r"\{([^{}]+)\}", str(text or "")):
                m = m.strip()
                if m in slotnames or (handed is None) or m in handed or (k == "gate" and m == "Your yes"): continue
                P.append("%s: the say line%s has the blank {%s}, which is not a slot on this card or a value it hands on." % (name(b), where, m))
        if k == "gate": blanks(b.get("say"), "")
        for w in ws: blanks(w.get("say"), " on a wire")
    P.cur = None
    if worst[1] is not None: N.append("The biggest LLM card is %s at %d tokens (window %s)." % (name(worst[1]), worst[0], window or "unknown"))
    # a status named on a card that holds the same tool twice is covered above; a tool no card uses is fine
    summary = "%d cards (%d model cards, %d tool steps). %d problem%s, %d warning%s." % (len(blocks), llm, tools_n, len(P), "" if len(P) == 1 else "s", len(W), "" if len(W) == 1 else "s")
    by_card = {}
    for p_, c_ in zip(P, P.cards):
        for cid in ((c_,) if isinstance(c_, str) and c_ != NO_STOP else c_ if isinstance(c_, tuple) else ()): by_card.setdefault(cid, []).append(p_)
    return {"problems": list(P), "warnings": W, "notes": N, "summary": summary, "by_card": by_card, "tree_level": [p_ for p_, c_ in zip(P, P.cards) if c_ is None]}

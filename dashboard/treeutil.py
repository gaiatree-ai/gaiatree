# GaiaTree tree helpers, stdlib only. Knows no job. Used by server.py.
#   place_cards(T)  gives cards that have no x/y a place on the canvas (left to right in wire order, one row per path)
#   sync_skills(T)  keeps the top-level skills list in step with the path cards
#   check_tree(...) reads a job without running anything and says what is wrong, in plain words
import ast, itertools, json, math, os, re, threading, time
import runner as R
import assemble as A
import steps as ST

_TMP = itertools.count()
def atomic_write_text(path, text):
    """write a file so a stop or crash never leaves half of it: a temp file in the same folder (its own name for every writer), flushed, then os.replace"""
    d = os.path.dirname(os.path.abspath(path)); os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, ".%s.%d.%d.%d.tmp" % (os.path.basename(path), os.getpid(), threading.get_ident(), next(_TMP)))
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text); f.flush()
            try: os.fsync(f.fileno())
            except OSError: pass
        for k in range(40):   # Windows refuses a replace for a moment when another writer or a reader has the file open: try again briefly
            try: os.replace(tmp, path); break
            except PermissionError:
                if k == 39: raise
                time.sleep(0.02 * (k + 1))
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise

def atomic_write_json(path, obj, indent=1):
    atomic_write_text(path, json.dumps(obj, indent=indent, ensure_ascii=False))

def odd_path(p):
    """True for a path that names a network share or a Windows device (two leading slashes of either kind, which covers UNC, the extended and the device prefixes) or holds a NUL"""
    s = str(p or "").strip().strip('"').replace("/", "\\")
    return s.startswith("\\\\") or chr(0) in s

CW, COLP, LEFT, TOP, GAP = 290, 390, 40, 40, 60   # card width, column pitch, first x, first y, gap between stacked cards
def num(x): return isinstance(x, (int, float)) and not isinstance(x, bool)
def wires(b): return [n for n in b.get("next") or [] if isinstance(n, dict)]

def est_h(b):
    """how tall a card is drawn (a safe estimate: the page lets a card grow with its wires and slots)"""
    k = R.card_kind(b)
    h = 150 if k in ("path", "input") else 250
    if k == "input": h += 40
    h += 42 * max(1, len(wires(b))) + 26 * len(b.get("slots") or []) + (26 if b.get("playbook") else 0) + (26 if b.get("attach") else 0)
    return h

# ---------- placing
def place_cards(T):
    """gives every card without a numeric x and y a place; never moves a card that has one. Returns the ids placed."""
    blocks = [b for b in T.get("blocks") or [] if isinstance(b, dict) and isinstance(b.get("id"), str)]
    new = [b for b in blocks if not (num(b.get("x")) and num(b.get("y")))]
    if not new: return []
    byid = {b["id"]: b for b in blocks}
    start = T.get("start") if T.get("start") in byid else (blocks[0]["id"] if blocks else None)
    adj = {b["id"]: [n["to"] for n in wires(b) if n.get("to") in byid] for b in blocks}
    # depth-first from the start, then from every card not reached yet: wire order, and which wires lead back
    order, state, back = [], {}, set()
    roots = ([start] if start else []) + [b["id"] for b in blocks if b["id"] != start]
    for r in roots:
        if r in state: continue
        stack = [(r, iter(adj[r]))]; state[r] = 1; order.append(r)
        while stack:
            v, it = stack[-1]
            for w in it:
                if w not in state: state[w] = 1; order.append(w); stack.append((w, iter(adj[w]))); break
                if state[w] == 1: back.add((v, w))
            else: state[v] = 2; stack.pop()
    post = []
    # reverse postorder over the forward wires gives the column: one more than the furthest card that wires into it
    seen, st2 = set(), []
    for r in roots:
        if r in seen: continue
        st2 = [(r, iter(adj[r]))]; seen.add(r)
        while st2:
            v, it = st2[-1]
            for w in it:
                if w not in seen: seen.add(w); st2.append((w, iter(adj[w]))); break
            else: post.append(v); st2.pop()
    col = {i: 0 for i in byid}
    for v in reversed(post):
        for w in adj[v]:
            if (v, w) not in back and w != v: col[w] = max(col[w], col[v] + 1)
    # lanes: one per path card; a card joins the lane of its own path, else of the first path whose wires reach it
    paths = [b for b in blocks if b.get("kind") == "path"]
    lane = {}
    for p in paths: lane[p["id"]] = p["id"]
    by_skill = {p.get("skill"): p["id"] for p in paths if p.get("skill")}
    for b in blocks:
        if b["id"] not in lane and b.get("skill") in by_skill and b.get("kind") != "input": lane[b["id"]] = by_skill[b["skill"]]
    for p in paths:
        q = list(adj[p["id"]])
        while q:
            w = q.pop(0)
            if w in lane or byid[w].get("kind") == "input": continue
            lane[w] = p["id"]; q += adj[w]
    lane_ids = [None] + [p["id"] for p in paths]
    placed = [b for b in blocks if b not in new]
    def rect(b): return (b["x"], b["y"], b["x"] + CW, b["y"] + est_h(b))
    rects = [rect(b) for b in placed if num(b.get("x")) and num(b.get("y"))]
    def hit(x, y, h): return next((r for r in rects if x < r[2] + 20 and x + CW > r[0] - 20 and y < r[3] + 20 and y + h > r[1] - 20), None)
    cursor = max([r[3] for r in rects] + [TOP - GAP]) + GAP
    preorder = {i: k for k, i in enumerate(order)}
    out = []
    for ln in lane_ids:
        mine = sorted([b for b in new if lane.get(b["id"]) == ln], key=lambda b: preorder.get(b["id"], 0))
        if not mine: continue
        existing = [b for b in placed if lane.get(b["id"]) == ln and num(b.get("y"))]
        base = min(b["y"] for b in existing) if existing else cursor
        bottom = base
        for b in mine:
            x = LEFT + col[b["id"]] * COLP; h = est_h(b); y = base
            r = hit(x, y, h)
            while r: y = r[3] + GAP; r = hit(x, y, h)
            b["x"], b["y"] = int(x), int(y); rects.append((x, y, x + CW, y + h)); bottom = max(bottom, y + h); out.append(b["id"])
        if not existing: cursor = bottom + 2 * GAP
    return out

def sync_skills(T):
    """the skills list holds one entry per path name; entries made here are marked auto and go when no path card claims them"""
    paths = [b for b in T.get("blocks") or [] if isinstance(b, dict) and b.get("kind") == "path" and b.get("skill")]
    sk = T.get("skills")
    if not isinstance(sk, list): sk = []
    names = {p["skill"] for p in paths}
    keep = [s for s in sk if not (isinstance(s, dict) and s.get("auto") and s.get("id") not in names)]
    have = {s.get("id") for s in keep if isinstance(s, dict)}
    for p in paths:
        if p["skill"] not in have: keep.append({"id": p["skill"], "name": p.get("label") or p["skill"], "auto": True}); have.add(p["skill"])
    if keep or "skills" in T: T["skills"] = keep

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

def check_tree(T, tools_text, window, budget, ran_ids, browser_sites=None):
    """-> {problems, warnings, notes, summary}. Runs nothing. ran_ids: card ids that appear in the job's log book."""
    P, W, N = [], [], []
    blocks = [b for b in T.get("blocks") or [] if isinstance(b, dict)]
    name = lambda b: '"%s" (%s)' % (b.get("label") or b.get("id"), b.get("id"))
    if not blocks:
        return {"problems": ["The job has no cards yet."], "warnings": [], "notes": [], "summary": "0 cards."}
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
    adj = {}
    for b in blocks:
        adj[b.get("id")] = []
        for n in wires(b):
            to = n.get("to")
            if to in ("@end", "@ask"): continue
            if to not in byid: P.append("%s has a wire to %s, which is not a card, @end or @ask." % (name(b), to))
            else: adj[b.get("id")].append(to)
    # reachable from the start
    seen = set()
    if start in byid:
        q = [start]; seen.add(start)
        while q:
            for w in adj.get(q.pop(), []):
                if w not in seen: seen.add(w); q.append(w)
        un = [b for b in blocks if b.get("id") not in seen and R.card_kind(b) != "input"]
        if un: P.append("Cards that can not be reached from the first card: " + ", ".join(name(b) for b in un) + ".")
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
        k = R.card_kind(b); ws = wires(b); bid = b.get("id")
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
            if not A.is_written(b): P.append("%s is not written (it has no instruction)." % name(b))
            else:
                rep = A.size_report(T, b); t = rep["total"]; est = any(p["tag"] == "estimate" for p in rep["parts"])
                if t > worst[0]: worst = (t, b)
                if window and t > window: P.append("%s is %d tokens%s, over the model's window of %d." % (name(b), t, " (estimate)" if est else "", window))
                elif budget and t > budget: W.append("%s is %d tokens%s, over the budget of %d per card." % (name(b), t, " (estimate)" if est else "", budget))
            if k == "pick" and b.get("pick") != "data" and len(ws) < 2: P.append("%s is an LLM pick with %d wire(s); it needs at least two." % (name(b), len(ws)))
            if handed is not None: handed |= {"Choice"} if b.get("pick") == "data" else ({"Text"} if k == "write" else set())
            if k == "write" and A.fields_of(b) and handed is not None: handed = set(b.get("gives") or []) | {f["name"] for f in A.fields_of(b)}
        elif k == "gate":
            if not any((w.get("answer") or "").strip().lower() == "yes" for w in ws): P.append("The stop %s has no wire with the answer yes." % name(b))
            if not any((w.get("answer") or "").strip().lower() == "no" for w in ws): P.append("The stop %s has no wire with the answer no." % name(b))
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
            elif not (src.get("gives") or R.card_kind(src) in ("tool", "gate") or (s.get("who") == "you" and R.card_kind(src) == "input")): P.append("%s has a slot %s taken from %s, which hands nothing on (no gives)." % (name(b), s.get("name"), name(src)))
        # blanks in say lines
        def blanks(text, where):
            for m in re.findall(r"\{([^{}]+)\}", str(text or "")):
                m = m.strip()
                if m in slotnames or (handed is None) or m in handed or (k == "gate" and m == "Your yes"): continue
                P.append("%s: the say line%s has the blank {%s}, which is not a slot on this card or a value it hands on." % (name(b), where, m))
        if k == "gate": blanks(b.get("say"), "")
        for w in ws: blanks(w.get("say"), " on a wire")
    if worst[1] is not None: N.append("The biggest LLM card is %s at %d tokens (window %s)." % (name(worst[1]), worst[0], window or "unknown"))
    # a status named on a card that holds the same tool twice is covered above; a tool no card uses is fine
    summary = "%d cards (%d model cards, %d tool steps). %d problem%s, %d warning%s." % (len(blocks), llm, tools_n, len(P), "" if len(P) == 1 else "s", len(W), "" if len(W) == 1 else "s")
    return {"problems": P, "warnings": W, "notes": N, "summary": summary}

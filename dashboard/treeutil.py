# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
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

from treecheck import (repeated_names, index_tools, read_tools, PATH_NAME_RE, TK_path_like, catch_all, _whole_ok, fills_problems, back_path_cards, means_missing, SAVED_WITH_MEANS, check_tree)   # the job check moved to the program root so the engine can run it too

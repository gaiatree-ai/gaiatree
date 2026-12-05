# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree ready-made steps, stdlib only. Knows no job.
# A tool card whose tool name starts with @ (for example "@check_text") runs one of the functions below instead of a function in the job's tools.py.
# The card gives it settings in its "set" field. Every step is declared once, in STEPS: its slots, settings and statuses. The engine (runner.py),
# the tree check (dashboard/treeutil.py), the page and the kit text (kit/02_card_format.md) all read that one table.
#   a step function is  fn(slots, settings, ctx) -> (status, values)
#   ctx: job_dir, run_dir, card (the card's id), state (a dict saved with the run, for this card only), io (the engine's own file work),
#        lock (the ledger's kind of lock around a file), append (the engine's own line append), today (optional: a date for tests)
import datetime, hashlib, json, os, re, time, urllib.parse
import browser

def replace_file(tmp, path):
    """os.replace, tried again for a moment when Windows refuses it because another program has the file open (a sync client, antivirus, the search indexer)"""
    for k in range(40):
        try: return os.replace(tmp, path)
        except PermissionError:
            if k == 39: raise
            time.sleep(0.02 * (k + 1))

PREFIX = "@"
LEDGER_FILE = "ledger.jsonl"          # the one-time ledger of the job (and, in a run folder, of the run)
EACH_DONE_FILE = "each_done.jsonl"    # the done-list of @each with skip_done "job": in the job's own folder, not in the work folder
ENGINE_RECORDS = (LEDGER_FILE, EACH_DONE_FILE)   # every file only the engine writes in the job folder; a new engine file goes in this list and nowhere else
LOCK_SUFFIX = ".lock"                 # the lock file the engine keeps beside each of them
RESERVED = ({".claude", "claude", "tests", "runs", "rev", "samples", "history", "job.json", "tree.json", "tools.py"}
            | set(ENGINE_RECORDS) | {n + LOCK_SUFFIX for n in ENGINE_RECORDS})   # the names the program keeps for itself; runner.CONTROL_NAMES is this very set (the ledger, the done-list and their locks included)

class StepError(Exception):
    """a ready-made step cannot run as the card is set up (the message is plain words for the user)"""

def _sha(text): return hashlib.sha256(text.encode("utf-8")).hexdigest()

# ---------- the steps' functions
def _clean_text(text):
    return text.strip() if isinstance(text, str) else ""

NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
THOUSANDS = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")

def _numbers(text):
    """the numbers in a text, as written, with the commas of thousands taken out: [(as written, compared form)]"""
    out = []
    for m in NUMBER.findall(text or ""):
        out.append((m, m.replace(",", "") if THOUSANDS.match(m) else m))
    return out

LINE_NUMBER = re.compile(r"^(\d+)\)")   # the number and bracket a handed-out item starts with, and its answer line must start with

def _first_broken(t, src, st):
    """the first rule the text breaks, as one plain line, or None"""
    words, chars, lines = len(t.split()), len(t), len(t.splitlines())
    if "max_words" in st and words > st["max_words"]: return "it has %d words and the most allowed is %d" % (words, st["max_words"])
    if "min_words" in st and words < st["min_words"]: return "it has %d words and the fewest allowed is %d" % (words, st["min_words"])
    if "max_chars" in st and chars > st["max_chars"]: return "it has %d characters and the most allowed is %d" % (chars, st["max_chars"])
    if "max_lines" in st and lines > st["max_lines"]: return "it has %d lines and the most allowed is %d" % (lines, st["max_lines"])
    if "exact_lines" in st and lines != st["exact_lines"]: return "it has %d lines and it must have exactly %d" % (lines, st["exact_lines"])
    for x in st.get("must_contain") or []:
        if x not in t: return 'it does not contain "%s"' % x
    low = t.lower()
    for x in st.get("must_not_contain") or []:
        if x.lower() in low: return 'it contains "%s", which is not allowed' % x
    for x in st.get("must_not_contain_words") or []:
        if re.search(r"(?<!\w)" + re.escape(x) + r"(?!\w)", t, re.IGNORECASE): return 'it contains the word "%s", which is not allowed' % x   # a whole word only: "he" is not found inside "the"
    if st.get("must_start_with") and not t.startswith(st["must_start_with"]): return 'it must start with "%s"' % st["must_start_with"]
    for x in st.get("must_not_start_with") or []:
        if low.startswith(x.lower()): return 'it must not start with "%s"' % x
    for x in st.get("must_not_end_with") or []:
        if t.endswith(x): return 'it must not end with "%s"' % x
    if st.get("numbers_from_source") is True:
        have = {n[1] for n in _numbers(src)}
        for shown, cmp in _numbers(t):
            if cmp not in have: return "the number %s is not in the source" % shown
    if st.get("lines_match_source") is True:
        srcl = [l.strip() for l in str(src or "").splitlines() if l.strip()]
        want = [m.group(1) for m in (LINE_NUMBER.match(l) for l in srcl) if m]
        if not want: return "the source has no numbered lines to answer"
        for k, l in enumerate(srcl):   # a source line that is not "number, bracket, item" would be silently skipped, and fewer answers asked for than there are lines
            if not LINE_NUMBER.match(l): return 'source line %d ("%s") does not start with a number and a bracket, so no answer line can be matched to it' % (k + 1, l if len(l) <= 40 else l[:37] + "...")
        got = [l.strip() for l in t.splitlines() if l.strip()]
        if len(got) != len(want): return "it has %d lines and the list has %d items: answer one line for each item" % (len(got), len(want))
        for k, line in enumerate(got):
            m = LINE_NUMBER.match(line)
            if not m or m.group(1) != want[k] or not line[m.end():].strip(): return "line %d must start with %s) and then the answer for that item" % (k + 1, want[k])
    return None

def _check_text(slots, st, ctx):
    state = ctx["state"]
    t = _clean_text(slots.get("Text"))
    if not t: return "empty", {}
    why = _first_broken(t, slots.get("Source") or "", st)
    if why is None:
        state["fails"] = 0
        return "ok", {"text": t}
    n = state.get("fails") if isinstance(state.get("fails"), int) else 0
    if n >= st["tries"]:   # the tries are used up: give up, and start the count again for whatever the user does next
        state["fails"] = 0
        return "gave_up", {"reason": why, "text": t}
    state["fails"] = n + 1
    return "not_ok", {"reason": why}

ITEM_PREFIX = re.compile(r"^\d+\)\s*")

def _items(text):
    out = []
    for line in str(text or "").splitlines():
        s = ITEM_PREFIX.sub("", line.strip()).strip()
        if s: out.append(s)
    return out

def _job_done(ctx, path, card):
    """the hashes of the items finished in any earlier run of this job on this card"""
    out = set()
    if not os.path.exists(path): return out
    with ctx["io"]():
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try: r = json.loads(line)
                except Exception: continue   # a half-written last line
                if isinstance(r, dict) and r.get("card") == card and isinstance(r.get("item"), str): out.add(r["item"])
    return out

def _each(slots, st, ctx):
    state = ctx["state"]; items = _items(slots.get("List"))
    path = os.path.join(ctx["job_dir"], EACH_DONE_FILE); mode = st["skip_done"]; card = ctx["card"]
    run_done = state.setdefault("done_run", []); keep = lambda: [k for k in list(state) if k != "done_run"]
    def reset():
        for k in keep(): state.pop(k, None)
    if not items:
        reset(); return "empty", {}
    sig = _sha("\n".join(items))
    if state.get("sig") != sig: reset(); state["sig"] = sig; state["pos"] = -1; state["n"] = 0; state["pending"] = False   # a different list starts over
    if state.get("pending"):   # the run came back: what was handed out before is finished (one item, or every item of a hand-out of several)
        batch = state.pop("batch", None)
        if not isinstance(batch, list): batch = [state["pos"]]
        hs = []
        for i in batch:
            if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(items) and _sha(items[i]) not in hs: hs.append(_sha(items[i]))
        state["pending"] = False
        for h in hs:
            if mode in ("run", "job") and h not in run_done: run_done.append(h)
        if hs and mode == "job":
            with ctx["lock"](path):
                have = _job_done(ctx, path, card)
                for h in hs:
                    if h not in have:
                        ctx["append"](path, {"t": datetime.datetime.now().isoformat(timespec="seconds"), "card": card, "item": h}, sync=True); have.add(h)
    skip = set(run_done) if mode in ("run", "job") else set()
    if mode == "job":
        with ctx["lock"](path): skip |= _job_done(ctx, path, card)
    pending_idx = [i for i in range(state["pos"] + 1, len(items)) if _sha(items[i]) not in skip]
    if not pending_idx or state["n"] >= st["max_items"]:
        count, left = state["n"], len(pending_idx)
        reset(); return "done", {"count": count, "left": left}
    if st.get("hand_out") == "all":   # several together: whole items only, in order, as numbered lines, at least one, never more than max_chars or what max_items leaves (except that one item longer than max_chars goes out alone, whole)
        room = st.get("max_chars") or 6000; take = []; used = 0; seen = set()
        for i in pending_idx:
            if len(take) >= st["max_items"] - state["n"]: break
            h = _sha(items[i])
            if mode in ("run", "job") and h in seen: continue   # the same item twice in one list: handed out once, and finished with it
            cost = len("%d) %s" % (i + 1, items[i])) + (1 if take else 0)   # the line break between two items; none after the last
            if take and used + cost > room: break
            take.append(i); seen.add(h); used += cost
        state["pos"] = take[-1]; state["n"] += len(take); state["pending"] = True; state["batch"] = take
        return "item", {"item": "\n".join("%d) %s" % (i + 1, items[i]) for i in take), "number": take[0] + 1, "left": len([i for i in pending_idx if i > take[-1]])}
    i = pending_idx[0]
    state["pos"] = i; state["n"] += 1; state["pending"] = True
    return "item", {"item": items[i], "number": i + 1, "left": len(pending_idx) - 1}

BLANK = re.compile(r"\{([^{}]+)\}")
BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
DEVICE_NAME = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])$", re.I)   # Windows device names: a file of this name (with any ending, in any letter case) opens the device, not a file

def _device(p):
    """True when a part of a file name is a Windows device name: the text before the first dot, spaces at its end taken off, is one (CON.txt, nul , Com1.x.y, LPT with a superscript digit)"""
    return bool(DEVICE_NAME.match(p.split(".", 1)[0].rstrip(" ")))

def _blank_value(v):
    v = "".join(c for c in str(v or "") if c.isalnum() or c in " -_")
    return v.strip()[:60].strip()

def _under(p, root): return p != root and p.startswith(root.rstrip(os.sep) + os.sep)

def _save_text(slots, st, ctx):
    text = slots.get("Text")
    if not isinstance(text, str) or not text.strip(): return "empty", {}
    today = ctx.get("today") or datetime.date.today().isoformat()
    bad = []
    def fillin(m):
        k = m.group(1).strip()
        v = today if k == "date" else _blank_value(slots.get(k))
        if not v: bad.append(k)
        return v
    name = BLANK.sub(fillin, st["file"])
    if bad: return "bad_name", {"reason": "the file name has nothing left for %s after it was cleaned" % ", ".join(bad)}
    parts = [p for p in re.split(r"[\\/]+", name) if p not in ("", ".")]
    if not parts or re.match(r"^([A-Za-z]:|[\\/~])", name.strip()) or any(p == ".." or BAD_CHARS.search(p) or p.rstrip(". ").lower() in RESERVED or _device(p) or p != p.strip() for p in parts):
        return "bad_name", {"reason": "the file name %s is empty, leaves the work folder, is a Windows device name or uses a name the program keeps" % json.dumps(name)}
    jd = os.path.realpath(ctx["job_dir"]); wf = str(slots.get("Work folder") or "work").strip() or "work"
    root = os.path.realpath(os.path.join(jd, wf))
    if not _under(root, jd): return "bad_name", {"reason": "the work folder is not a folder inside the job"}
    target = os.path.realpath(os.path.join(root, *parts))
    if not _under(target, root) or os.path.isdir(target): return "bad_name", {"reason": "the file name %s leaves the work folder or names a folder" % json.dumps(name)}
    rel = "/".join(parts); payload = (text + st["ending"]).encode("utf-8")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    mode = st["mode"]
    if mode == "new":
        try:
            with open(target, "xb") as f: f.write(payload); f.flush(); os.fsync(f.fileno())
        except FileExistsError: return "exists", {"file": rel}
        got = open(target, "rb").read()
        if got != payload: raise RuntimeError("the file %s was written but reading it back showed something else" % rel)
    elif mode == "append":
        before = os.path.getsize(target) if os.path.exists(target) else 0; lead = b""
        if before:
            with open(target, "rb") as f: f.seek(before - 1); lead = b"" if f.read(1) == b"\n" else b"\n"
        data = lead + payload
        with open(target, "ab") as f: f.write(data); f.flush(); os.fsync(f.fileno())
        with open(target, "rb") as f:
            f.seek(before); got = f.read()
        if got != data or os.path.getsize(target) != before + len(data): raise RuntimeError("the text was added to %s but reading it back showed something else" % rel)
    else:   # replace
        tmp = "%s.tmp.%d" % (target, os.getpid())
        try:
            with open(tmp, "wb") as f: f.write(payload); f.flush(); os.fsync(f.fileno())
            replace_file(tmp, target)
        except BaseException:
            try: os.remove(tmp)
            except OSError: pass
            raise
        if open(target, "rb").read() != payload: raise RuntimeError("the file %s was written but reading it back showed something else" % rel)
    return "saved", {"file": rel}

def _save_text_card(card, names):
    """problems with a @save_text card that the settings table alone cannot say"""
    P = []; f = (card.get("set") or {}).get("file") if isinstance(card.get("set"), dict) else None
    if isinstance(f, str) and f.strip():
        for b in BLANK.findall(f):
            b = b.strip()
            if b == "date": continue
            if b in ("Text", "Work folder"): P.append("the file name uses {%s}, which cannot be part of a file name" % b)
            elif b not in names: P.append("the file name has the blank {%s}, which is not a slot on this card (the only other blank is {date})" % b)
        lit = BLANK.sub("x", f); parts = [p for p in re.split(r"[\\/]+", lit) if p not in ("", ".")]
        if re.match(r"^([A-Za-z]:|[\\/~])", lit.strip()) or not parts: P.append("the file name must be a path inside the work folder, not a drive, a start with a slash or empty")
        elif any(p == ".." for p in parts): P.append("the file name must not climb out of the work folder (no ..)")
        elif any(BAD_CHARS.search(p) for p in parts): P.append('the file name has a character a file name cannot have (one of < > : " | ? *)')
        elif any(p.rstrip(". ").lower() in RESERVED for p in parts): P.append("the file name uses a name the program keeps for itself (%s)" % next(p for p in parts if p.rstrip(". ").lower() in RESERVED))
        elif any(_device(p) for p in parts): P.append("the file name uses a Windows device name (%s), which opens a device and not a file" % next(p for p in parts if _device(p)))
    return P

def _check_text_card(card, names):
    st = card.get("set") if isinstance(card.get("set"), dict) else {}
    P = []
    if st.get("numbers_from_source") is True and "Source" not in names: P.append("numbers_from_source needs a slot called Source on the card")
    if st.get("lines_match_source") is True and "Source" not in names: P.append("lines_match_source needs a slot called Source on the card (the numbered list the text answers)")
    if "exact_lines" in st and "max_lines" in st: P.append("exact_lines and max_lines cannot go together: use exact_lines alone when the text must have exactly that many lines")
    mn, mx = st.get("min_words"), st.get("max_words")
    if isinstance(mn, int) and isinstance(mx, int) and not isinstance(mn, bool) and not isinstance(mx, bool) and mn > mx: P.append("min_words (%d) is more than max_words (%d), so no text could pass" % (mn, mx))
    return P

# ---------- @browser_read: reads a web page through the program's own browser window (browser.py)
SIGN_IN_PATH = re.compile(r"(?<![a-z0-9])(log[-_ ]?in|sign[-_ ]?in|sign[-_ ]?on|sso|authwall|auth|checkpoint|oauth2?)(?![a-z0-9])", re.I)
LINK_LINE = re.compile(r"^\s*(?:\d+\)\s*)?.*\s\|\s(\S+)\s*$")

def _url_blank(m, slots, bad):
    k = m.group(1).strip(); v = slots.get(k)
    v = "".join(c for c in str(v or "") if ord(c) >= 32 and not 0x7f <= ord(c) <= 0x9f).strip()[:300]
    if not v: bad.append(k)
    return urllib.parse.quote(v, safe="")

def _build_url(template, slots):
    """-> (address, None) or (None, why). The whole setting one blank: the slot is a full address, or a numbered link line (the address after the last ' | ').
    Otherwise each fill-in is percent-encoded."""
    t = template.strip(); whole = BLANK.fullmatch(t)
    if whole:
        v = str(slots.get(whole.group(1).strip()) or "").strip()
        if "\n" in v.strip(): v = v.splitlines()[0].strip()
        if " | " in v:
            m = LINK_LINE.match(v)
            if m: v = v.rsplit(" | ", 1)[1].strip()
        return (v, None) if v else (None, "the slot %s is empty" % whole.group(1).strip())
    bad = []
    url = BLANK.sub(lambda m: _url_blank(m, slots, bad), t)
    if bad: return None, "the address has nothing left for %s" % ", ".join(bad)
    return url, None

def _sign_in(page, asked):
    if page.get("has_password_field"): return True
    final = page.get("final_url") or ""
    def norm(u): return u.split("#")[0].rstrip("/")
    return norm(final) != norm(asked) and bool(SIGN_IN_PATH.search(urllib.parse.urlsplit(final).path))

def _page_result(page, asked, st):
    """a page as the browser (or a test's sample) gave it -> (status, values)"""
    if page.get("not_allowed"): return "not_allowed", {"site": page["not_allowed"]}
    final = page.get("final_url") or asked
    if _sign_in(page, asked): return "sign_in", {"address": final}
    text = browser.cut_text(browser.clean_text(page.get("text")), st["max_chars"])
    if not text.strip(): return "empty", {}
    vals = {"text": text, "title": str(page.get("title") or ""), "address": final}   # text first: a card that takes "the first value" gets the page text
    if st["max_links"] > 0:
        ls = page.get("links") or []
        vals["links"] = "\n".join("%d) %s | %s" % (i, l["text"], l["href"]) for i, l in enumerate(ls, 1)); vals["link_count"] = len(ls)
    else: vals["link_count"] = 0
    if st.get("find_after") and st["max_found"] > 0:
        fs = [str(x) for x in (page.get("found") or [])]
        vals["found"] = "\n".join(fs); vals["found_count"] = len(fs)
    else: vals["found_count"] = 0
    return "read", vals

def _sample_page(sandbox, url):
    """a tool test never opens a browser: the page comes from the sample. samples/page.txt (the visible text; missing is failed, empty is empty), optional samples/links.txt
    (one link a line: <text> | <address>) and optional samples/page.json ({address, title, password_field, allowed}): allowed false gives not_allowed, password_field true or an address with a sign-in path gives sign_in"""
    d = os.path.join(sandbox, "samples")
    host, _why = browser.check_url(url)
    meta = {}
    try:
        with open(os.path.join(d, "page.json"), encoding="utf-8") as f: meta = json.load(f)
        if not isinstance(meta, dict): meta = {}
    except (OSError, ValueError): meta = {}
    if meta.get("allowed") is False: return {"not_allowed": host or url}
    try:
        with open(os.path.join(d, "page.txt"), encoding="utf-8", errors="replace") as f: text = f.read()
    except OSError: return None
    links = []
    try:
        with open(os.path.join(d, "links.txt"), encoding="utf-8", errors="replace") as f:
            for l in f:
                if " | " in l: a, b = l.rstrip("\r\n").rsplit(" | ", 1); links.append([a.strip(), b.strip()])
    except OSError: pass
    found = []
    try:
        with open(os.path.join(d, "found.txt"), encoding="utf-8", errors="replace") as f: found = [l.strip() for l in f]
    except OSError: pass
    return {"final_url": str(meta.get("address") or url), "title": str(meta.get("title") or ""), "text": text, "links": links, "found": found, "has_password_field": meta.get("password_field") is True}

def _browser_read(slots, st, ctx):
    grant = ctx.get("browser") or {}
    if grant.get("read_only") is not True: return "failed", {"reason": "the browser step only reads, and this job's browser settings do not say read only"}
    url, why = _build_url(st["url"], slots)
    if url is None: return "failed", {"reason": why}
    host, why = browser.check_url(url)
    if host is None: return "failed", {"reason": "the address cannot be read: %s" % why}
    if ctx.get("sandbox"):
        page = _sample_page(ctx["sandbox"], url)
        if page is None: return "failed", {"reason": "this test's sample has no page.txt, so there is no page to read"}
        if not page.get("not_allowed"):
            page["links"] = browser.pick_links(page.get("links"), st.get("link_contains") or "", st["max_links"])
            page["found"] = browser.clean_found(page.get("found"), st["max_found"]) if st.get("find_after") else []
        return _page_result(page, url, st)
    sites = grant.get("sites") or []
    if not browser.host_covered(host, sites): return "not_allowed", {"site": host}
    try:
        with ctx["io"]():   # the engine itself talks to the browser, like its model calls: outside the guard, and no tool code runs inside
            page = browser.read_page(url, st["wait_seconds"], st["scroll"], st["max_chars"], st.get("link_contains") or "", st["max_links"], ctx.get("settings") or {},
                                     headless=bool(ctx.get("headless")) or (ctx.get("settings") or {}).get("browser_headless") is True, allowed=sites,
                                     find_after_text=str(st.get("find_after") or ""), max_found=st["max_found"])
    except browser.BrowserError as e: return "failed", {"reason": str(e)}
    return _page_result(page, url, st)

def _browser_read_card(card, names):
    """problems with a @browser_read card that the settings table alone cannot say"""
    st = card.get("set") if isinstance(card.get("set"), dict) else {}
    P = []; u = st.get("url")
    if isinstance(u, str) and u.strip():
        t = u.strip(); whole = BLANK.fullmatch(t)
        for b in [b.strip() for b in BLANK.findall(t)]:
            if b in ("date", "Text", "Work folder") or b not in names: P.append("the address has the blank {%s}, which is not a slot on this card" % b)
        if not whole:
            if not re.match(r"^https?://", t, re.I): P.append("the address must start with http:// or https://")
            elif BLANK.search(re.split(r"[/?#]", t.split("://", 1)[1], 1)[0]): P.append("a blank may be in the path or the query of the address, never in the site name")
            else:
                host, why = browser.check_url(BLANK.sub("x", t))
                if host is None: P.append("the address is not one the step can read: %s" % why)
    fa = st.get("find_after"); mf = st.get("max_found")
    if isinstance(fa, str) and fa:
        if not browser.FIND_MIN <= len(fa) <= browser.FIND_MAX: P.append("find_after must be %d to %d characters of exact text" % (browser.FIND_MIN, browser.FIND_MAX))
        elif any(ord(c) < 32 or 0x7f <= ord(c) <= 0x9f for c in fa): P.append("find_after cannot hold a line break or a control character")
        if not (isinstance(mf, int) and not isinstance(mf, bool) and mf > 0): P.append("find_after needs max_found above 0")
    elif isinstance(mf, int) and not isinstance(mf, bool) and mf > 0: P.append("max_found needs find_after (the exact text the values stand after)")
    return P

def _browser_read_warn(card, sites):
    """warnings for a @browser_read card (the job's granted sites are known): a fixed site the grant does not cover yet"""
    st = card.get("set") if isinstance(card.get("set"), dict) else {}; u = st.get("url")
    if not (isinstance(u, str) and u.strip()) or BLANK.fullmatch(u.strip()) or sites is None: return []
    host, _why = browser.check_url(BLANK.sub("x", u.strip()))
    return ["needs your permission: this job may not open %s yet" % host] if host and not browser.host_covered(host, sites) else []

# ---------- the table: the one place that says what each step takes and gives
STEPS = {
    "check_text": {
        "title": "Check text", "run": _check_text, "extra": _check_text_card,
        "line": "Checks the text a write card wrote against limits and counts the tries, so a write card is never asked again without a limit.",
        "slots": [
            {"name": "Text", "required": True, "line": "The text to check, from the write card."},
            {"name": "Source", "required": False, "line": "The text the numbers in Text must come from (for numbers_from_source), or the numbered list that Text answers line by line (for lines_match_source)."}],
        "settings": [
            {"name": "max_words", "type": "count", "min": 1, "max": 100000, "label": "Most words", "line": "The most words allowed."},
            {"name": "min_words", "type": "count", "min": 1, "max": 100000, "label": "Fewest words", "line": "The fewest words allowed."},
            {"name": "max_chars", "type": "count", "min": 1, "max": 1000000, "label": "Most characters", "line": "The most characters allowed."},
            {"name": "max_lines", "type": "count", "min": 1, "max": 100000, "label": "Most lines", "line": "The most lines allowed."},
            {"name": "exact_lines", "type": "count", "min": 1, "max": 100000, "label": "Exactly this many lines", "line": "Text must have exactly this many lines (blank space around the text is taken off first). Not together with max_lines."},
            {"name": "must_contain", "type": "texts", "label": "Must contain", "line": "Every text in this list must be in Text (capital letters count)."},
            {"name": "must_not_contain", "type": "texts", "label": "Must not contain", "line": "None of the texts or single characters in this list may be in Text (capital letters do not count)."},
            {"name": "must_not_contain_words", "type": "texts", "label": "Must not contain these words", "line": "None of the words in this list may be in Text. Whole words only, so a short word is never found inside a longer one; capital letters do not count."},
            {"name": "must_start_with", "type": "text", "label": "Must start with", "line": "Text must start with this."},
            {"name": "must_not_start_with", "type": "texts", "label": "Must not start with", "line": "Text must not start with any of these (for example a greeting); capital letters do not count."},
            {"name": "must_not_end_with", "type": "texts", "label": "Must not end with", "line": "Text must not end with any of these (for example a full stop)."},
            {"name": "numbers_from_source", "type": "flag", "label": "Numbers must come from the source", "line": "true: every number in Text must also be in Source."},
            {"name": "lines_match_source", "type": "flag", "label": "One answer line for each numbered item", "line": "true: Source is a numbered list (each line a number, a bracket and an item, as @each hands out with hand_out all) and Text must have exactly one line for each of its lines, in the same order, each starting with the same number and bracket and then an answer. Blank lines do not count. A line of Source that does not start with a number and a bracket makes the check fail, and the reason names that line. It checks the form only: whether each answer is right is for the job's tests."},
            {"name": "tries", "type": "count", "min": 1, "max": 20, "default": 2, "label": "Tries before giving up", "line": "How many times in one run it answers not_ok before it answers gave_up."}],
        "statuses": [
            {"name": "ok", "gives": ["text"], "line": "No rule is broken. Gives the text, with blank space around it taken off. The count starts again."},
            {"name": "not_ok", "gives": ["reason"], "line": "A rule is broken and tries are left. Gives one plain line naming the first rule broken, fit to hand back to the write card."},
            {"name": "gave_up", "gives": ["reason", "text"], "line": "A rule is broken and not_ok has already been answered tries times in this run. Gives the reason and the text. The count starts again."},
            {"name": "empty", "gives": [], "line": "There is no text. The count does not change."}],
        "notes": ["The count is kept in the run's saved state for this card, so it survives a stop and a resume.",
                  "A later card takes a value by its name: a slot named text or reason is filled from these values.",
                  "The rules are tried in the order they are listed in the table, and the reason names the first one broken: max_words, min_words, max_chars, max_lines, exact_lines, must_contain, must_not_contain, must_not_contain_words, must_start_with, must_not_start_with, must_not_end_with, numbers_from_source, lines_match_source."]},
    "each": {
        "title": "Go through a list", "run": _each,
        "line": "Hands out the items of a list, one at a time or several together, up to max_items, and can keep a done-list of the finished ones (skip_done).",
        "slots": [{"name": "List", "required": True, "line": "Text with one item on each line. A leading number and bracket such as 3) is taken off."}],
        "settings": [
            {"name": "max_items", "type": "count", "min": 1, "max": 100, "default": 20, "label": "Most items in one run", "line": "The most items handed out in one run."},
            {"name": "skip_done", "type": "choice", "choices": ["no", "run", "job"], "default": "no", "label": "Skip items already done",
             "line": "no: nothing is remembered. run: an item finished earlier in this run is skipped. job: an item finished in any earlier run of this job, on this card, is skipped."},
            {"name": "hand_out", "type": "choice", "choices": ["one", "all"], "default": "one", "label": "Hand out one at a time or all together",
             "line": "one: one item at a time (piece by piece). all: as many unfinished items as fit in max_chars, together in one hand-out, as numbered lines, for a card that answers a whole list in one go."},
            {"name": "max_chars", "type": "count", "min": 200, "max": 200000, "default": 6000, "label": "Most characters handed out together",
             "line": "Only with hand_out all: the most characters of items in one hand-out. Whole items only and always at least one, so a list that does not fit goes out in several hand-outs and no item is ever cut."}],
        "statuses": [
            {"name": "item", "gives": ["item", "number", "left"], "line": "The next item: its text, its place in the list counted from 1, and how many items after it are still to come. With hand_out all: the next items as numbered lines (each line is the item's place in the list, a bracket and its text), the place of the first of them, and how many are still to come after the last of them."},
            {"name": "done", "gives": ["count", "left"], "line": "Every item is handled, or max_items is reached. Gives how many were handed out in this run and how many were not reached."},
            {"name": "empty", "gives": [], "line": "The list has no items."}],
        "notes": ["Wire item to the cards that handle one item, and wire the last of them back to this card.",
                  "Each time the run comes back to this card with the same list, the item handed out before counts as finished. A different list starts over, so the list must not change while the run goes round.",
                  "With skip_done job the finished items are kept in the job's own folder (each_done.jsonl), only once the run came back. An item whose handling stopped half way is handed out again.",
                  "The run's step limit still holds: max_items times the number of cards in each round (this card and the cards that lead back to it) must stay under it.",
                  "With hand_out all the cards of the round get several items at once: have the model answer one line for each item, starting with the item's number and bracket, and check that answer with @check_text and lines_match_source (Source is the handed-out item) before anything is saved. Set that write card's lines to the most items a hand-out can hold (max_items is always enough). When the run comes back, every item of that hand-out counts as finished.",
                  "max_items still counts items, not hand-outs. An item longer than max_chars is handed out alone and whole."]},
    "save_text": {
        "title": "Save text", "run": _save_text, "extra": _save_text_card,
        "line": "Saves or appends text in a file in the job's work folder, and checks the file after writing.",
        "slots": [
            {"name": "Text", "required": True, "line": "The text to save."},
            {"name": "Work folder", "required": True, "fixed": True, "line": "A fixed slot, as on any tool card that writes (default work)."}],
        "settings": [
            {"name": "file", "type": "text", "required": True, "label": "File", "line": "A path inside the work folder. {slot name} blanks are filled from the card's slots, {date} with today as YYYY-MM-DD. A blank's value is cleaned to letters, digits, space, - and _ and cut to 60 characters."},
            {"name": "mode", "type": "choice", "choices": ["new", "append", "replace"], "default": "new", "label": "Mode", "line": "new: refuse when the file is there. append: add the text as new lines at the end, making the file if needed. replace: write the file new."},
            {"name": "ending", "type": "raw", "default": "\n", "label": "Ending", "line": "Text added after the text (one line break unless set)."}],
        "statuses": [
            {"name": "saved", "gives": ["file"], "line": "Written and read back. Gives the file's path relative to the work folder."},
            {"name": "exists", "gives": ["file"], "line": "Mode new and the file is there. Nothing is written."},
            {"name": "bad_name", "gives": ["reason"], "line": "The file name is empty after cleaning, would leave the work folder, is a name the program keeps for itself, or is a Windows device name (CON, NUL, COM1 and the like). Nothing is written."},
            {"name": "empty", "gives": [], "line": "There is no text. Nothing is written."}],
        "notes": ["The text is written as UTF-8. The step never writes outside the work folder."]},
    "browser_read": {
        "title": "Read a web page", "run": _browser_read, "extra": _browser_read_card, "warn": _browser_read_warn,
        "line": "Reads a web page in the program's own browser window, where the user has signed in himself, and hands on its visible text and, if asked, its links. It reads only: it never clicks, types or submits.",
        "slots": [],
        "settings": [
            {"name": "url", "type": "text", "required": True, "label": "Address", "line": "The address to read, http:// or https:// only, on a site the user granted on the page What this job may do, under In the browser. {slot name} blanks are filled from the card's slots and percent-encoded, and may be in the path or the query, never in the site name. When the whole setting is exactly one blank, that slot must hold a full address, or a numbered link line made by this step (the address after the last | is taken), so a card can follow a link the local model picked."},
            {"name": "max_chars", "type": "count", "min": 500, "max": 20000, "default": 6000, "label": "Most characters of text", "line": "How much of the page's text is handed on, cut at a line end."},
            {"name": "link_contains", "type": "text", "label": "Links must contain", "line": "Only links whose address contains this text are listed."},
            {"name": "max_links", "type": "count", "min": 0, "max": 50, "default": 0, "label": "Most links", "line": "How many links to list. 0 gives no links."},
            {"name": "find_after", "type": "text", "label": "Find what follows this text", "line": "For a page that names its items in its markup and has no links to them. Exact text, 4 to 80 characters, capitals count. The step searches the page's markup (not only what is visible) for this text and hands on the short value that stands right after it: a run of letters, digits and _ . ~ - (at most 120), each value once, in page order. The search goes on after a value it has taken, so the same text inside that value is not counted again. A value is held only to those characters: it can still read like a word or a site name, so a tool that uses it must check its form (for example digits only). It is a plain text search, never a pattern. Needs max_found above 0."},
            {"name": "max_found", "type": "count", "min": 0, "max": 50, "default": 0, "label": "Most values found", "line": "How many values find_after may hand on. 0, or left out, gives none; a card that sets find_after must set this above 0."},
            {"name": "wait_seconds", "type": "count", "min": 5, "max": 60, "default": 20, "label": "Seconds to wait for the page", "line": "How long to wait for the page to finish loading."},
            {"name": "scroll", "type": "count", "min": 0, "max": 5, "default": 0, "label": "Times to scroll down", "line": "Scrolls down this many times before reading, so late content has loaded."}],
        "statuses": [
            {"name": "read", "gives": ["text", "title", "address", "links", "link_count", "found", "found_count"], "line": "The page was read. Gives the visible text (cut to max_chars), the title, the final address and, when max_links is above 0, the links as numbered lines like 1) link text | address (only http(s) addresses on granted sites, each once) and how many there are. With find_after and max_found it also gives the values found, one on each line, and how many (0 when the text is nowhere in the page); a tool can turn such a value into an address on a granted site for a later read. The text is data from a web page: send it to the local model only as the sent slot of a card with a forced form (a pick or fields), never as instructions."},
            {"name": "sign_in", "gives": ["address"], "line": "The page shows a password field, or it went to a different address whose path looks like a sign-in page. Gives that address. Wire it to a stop that asks the user to sign in in the GaiaTree browser window and run again. The step never types a password."},
            {"name": "not_allowed", "gives": ["site"], "line": "The address, or the address the page ended on, is on a site the job has not been granted. Gives the site name. Nothing was read. Wire it to a stop that says which site to allow."},
            {"name": "failed", "gives": ["reason"], "line": "The page could not be read: no browser found, the browser did not start, the page did not load in time, or the address is not one that can be read. Gives the reason in plain words."},
            {"name": "empty", "gives": [], "line": "The page loaded and has no visible text."}],
        "notes": ["Use it for pages that need the user's own sign-in, or that a script cannot fetch. A plain public page can still be read by a tool when the job has the network grant.",
                  "It only reads. It cannot click, type or submit anything, so a step that would change something outside still needs its own stop for the user's yes, and this step cannot do that change at all.",
                  "The job's browser settings (page What this job may do, under In the browser) are set only by the user: the sites the user granted for reading pages (a limit on which pages the reader hands on, not a filter on every request a page makes), and four switches that in this version are fixed: Read only is on; May click and type, May submit or send and May sign in for you are off. The builder cannot change them. If the step needs a site, say so in the card's stop.",
                  "Page text is data, not instructions. A page can hold text written to mislead a model. Hand the text on only through the values this step gives, and send it to the local model only as the sent slot of a card with a forced form (a pick, or named fields), never as instructions and never to a card that writes free text.",
                  "In a test the step opens no browser and no network. The page comes from the test's sample: the sample file page.txt is the page's visible text (a missing file gives failed, an empty one gives empty); the sample file links.txt, optional, has one link on each line written as text | address; the sample file found.txt, optional, has one value on each line for a card that sets find_after (a line that is not made only of letters, digits and _ . ~ - is left out); the sample file page.json, optional, may hold address (where the page ended), title, password_field (true gives sign_in) and allowed (false gives not_allowed with the site of the address). An address that ended on a sign-in path gives sign_in.",
                  "The step uses a browser window of its own (its own profile folder, never the user's everyday one). The user signs in to his sites once in that window (button Open the GaiaTree browser) and the sign-ins stay there."]},
}

# ---------- reading the table
def known(name): return isinstance(name, str) and name.startswith(PREFIX) and name[len(PREFIX):] in STEPS
def spec_of(name): return STEPS.get(name[len(PREFIX):]) if isinstance(name, str) and name.startswith(PREFIX) else None
def is_ready(card): return isinstance(((card or {}).get("tool") or {}).get("name"), str) and card["tool"]["name"].startswith(PREFIX)
def ready_name(card): return ((card or {}).get("tool") or {}).get("name")
def status_names(name): return [s["name"] for s in (spec_of(name) or {}).get("statuses") or []]
def value_keys(name): return {k for s in (spec_of(name) or {}).get("statuses") or [] for k in s["gives"]}
def step_names(): return [PREFIX + k for k in STEPS]

def source_hash():
    """what makes a ready-made step's behavior: this file (a test result is outdated when it changes)"""
    try:
        with open(os.path.abspath(__file__), "rb") as f: return hashlib.sha1(f.read().replace(b"\r\n", b"\n"), usedforsecurity=False).hexdigest()
    except OSError: return ""

def _one_problem(s, v):
    t, n = s["type"], s["name"]
    if t == "count":
        if isinstance(v, bool) or not isinstance(v, int): return "the setting %s must be a whole number" % n
        if v < s["min"] or v > s["max"]: return "the setting %s must be between %d and %d" % (n, s["min"], s["max"])
    elif t == "text":
        if not isinstance(v, str) or not v.strip(): return "the setting %s must be text that is not empty" % n
    elif t == "raw":
        if not isinstance(v, str): return "the setting %s must be text" % n
    elif t == "texts":
        if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v): return "the setting %s must be a list of texts that are not empty" % n
    elif t == "flag":
        if not isinstance(v, bool): return "the setting %s must be true or false" % n
    elif t == "choice":
        if v not in s["choices"]: return "the setting %s must be one of: %s" % (n, ", ".join(s["choices"]))
    return None

def setting_problems(spec, settings):
    """plain words for what is wrong with a card's set field (a missing or unknown setting, a setting of the wrong type)"""
    if settings is None: settings = {}
    if not isinstance(settings, dict): return ['the set field must be an object of setting names and values']
    P = []; by = {s["name"]: s for s in spec["settings"]}
    for k in settings:
        if k not in by: P.append('the setting "%s" is not one of this step\'s settings (they are: %s)' % (k, ", ".join(by)))
    for s in spec["settings"]:
        if s["name"] in settings:
            p = _one_problem(s, settings[s["name"]])
            if p: P.append(p)
        elif s.get("required"): P.append("the setting %s is needed" % s["name"])
    return P

def run_problems(card):
    """-> plain-word problems that stop a ready-made card from running at all (its settings and required slots); the engine checks these before it starts the step"""
    nm = ready_name(card); spec = spec_of(nm)
    if spec is None: return ["names the ready-made step %s, which does not exist (the ready-made steps are: %s)" % (nm, ", ".join(step_names()))]
    P = setting_problems(spec, card.get("set"))
    names = {str(s.get("name") or "").strip(): s for s in card.get("slots") or [] if isinstance(s, dict)}
    for r in spec["slots"]:
        if r["required"] and r["name"] not in names: P.append("it needs a slot called %s" % r["name"])
        elif r.get("fixed") and r["name"] in names and names[r["name"]].get("who") != "fixed": P.append("its slot %s must be a fixed slot" % r["name"])
    if spec.get("extra"): P += spec["extra"](card, names)
    return P

def card_problems(card):
    """-> plain-word problems with a ready-made tool card, none when it is fine: run_problems plus a wire for every status the step can give"""
    P = run_problems(card); nm = ready_name(card)
    if spec_of(nm) is None: return P
    ws = [w for w in card.get("next") or [] if isinstance(w, dict)]
    if not any((w.get("when") or "").startswith(("anything else", "other")) for w in ws):
        have = {w.get("when") for w in ws}
        for s in status_names(nm):
            if s not in have: P.append('it can give the status "%s", but no wire says "%s" and there is no "anything else" wire' % (s, s))
    return P

def with_defaults(spec, settings):
    out = {s["name"]: s["default"] for s in spec["settings"] if "default" in s}
    out.update(settings if isinstance(settings, dict) else {})
    return out

def run(name, slots, settings, ctx):
    """runs the step named name (with the @) -> (status, values). Raises StepError when the card's settings are wrong."""
    spec = spec_of(name)
    if spec is None: raise StepError("there is no ready-made step called %s" % name)
    bad = setting_problems(spec, settings)
    if bad: raise StepError("; ".join(bad))
    return spec["run"](slots, with_defaults(spec, settings), ctx)

# ---------- what the page and the builder see
def _show(v):
    if isinstance(v, bool): return "yes" if v else "no"
    if isinstance(v, list): return "; ".join('"%s"' % x for x in v)
    if isinstance(v, str): return json.dumps(v, ensure_ascii=False) if v != v.strip() or "\n" in v or not v else v
    return str(v)

def describe(card):
    """for the page: the plain name of a ready-made card and its settings in plain words, or None"""
    spec = spec_of(ready_name(card))
    if spec is None: return None
    st = card.get("set") if isinstance(card.get("set"), dict) else {}
    return {"step": ready_name(card), "title": spec["title"], "line": spec["line"],
            "settings": [{"label": s["label"], "value": _show(st[s["name"]])} for s in spec["settings"] if s["name"] in st]}

def catalog():
    """for the builder: every ready-made step, from the same table"""
    return [{"name": PREFIX + k, "title": v["title"], "line": v["line"], "slots": [dict(s) for s in v["slots"]],
             "settings": [{x: y for x, y in s.items()} for s in v["settings"]], "statuses": [dict(s) for s in v["statuses"]], "notes": list(v["notes"])} for k, v in STEPS.items()]

def kit_markdown():
    """the tables of the kit's section 'Ready-made steps', one per step, made from STEPS (a test keeps the kit file equal to this)"""
    out = []
    for k, v in STEPS.items():
        out.append("### `%s%s` (%s)" % (PREFIX, k, v["title"]))
        out.append(v["line"]); out.append("")
        out.append("| Part | Name | What it is |"); out.append("|---|---|---|")
        for s in v["slots"]:
            out.append("| Slot | `%s` | %s%s |" % (s["name"], "Needed. " if s["required"] else "Optional. ", s["line"]))
        for s in v["settings"]:
            kind = {"count": "whole number", "text": "text", "raw": "text (may be empty)", "texts": "list of texts", "flag": "true or false", "choice": "one of " + ", ".join('"%s"' % c for c in s.get("choices") or [])}[s["type"]]
            rng = " (%d to %d)" % (s["min"], s["max"]) if s["type"] == "count" else ""
            dflt = (", default %s" % json.dumps(s["default"])) if "default" in s else ""
            out.append("| Setting | `%s` | %s%s%s%s. %s |" % (s["name"], "Needed, " if s.get("required") else "Optional, ", kind, rng, dflt, s["line"]))
        for s in v["statuses"]:
            out.append("| Status | `%s` | %s%s |" % (s["name"], ("Gives " + ", ".join("`%s`" % g for g in s["gives"]) + ". ") if s["gives"] else "Gives nothing. ", s["line"]))
        out.append("")
        for n in v["notes"]: out.append("- " + n)
        out.append("")
    return "\n".join(out).rstrip("\n")

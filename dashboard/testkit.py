# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree test kit: what the test writer may see of a card, how tests are saved, judged and viewed. Stdlib only, knows no job.
# A job's tests live in <job>\tests\: tests.json (tests + unsure notes), disputes.json, results\<time>.json.
import hashlib, json, os, re, shutil, subprocess, sys, tempfile, threading, time
from datetime import datetime
import runner as R
import assemble as A
import treeutil as TU
import samplekit as SK
import steps as ST

ASK, FIN = "stop and ask", "finish"
STEP, LINE, WRITES = "picks a next step", "picks a line", "writes"
KEYS = {STEP: ("goes_to",), LINE: ("picks_line",), WRITES: ("max_words", "one_line", "includes_any", "includes_all", "excludes", "not_same_as")}
FILLS = "fills fields"   # a write card that has fields: it answers once with all of them
KEYS[WRITES] = KEYS[WRITES] + ("max_lines",)
KEYS[FILLS] = ("field_is", "field_is_any", "field_empty", "field_includes", "field_excludes")
LINE_NOTE = "The slot holds one candidate per line, each line numbered like '1) text'. The right answer is the number of one line."
KEEP_RESULTS = 30
MIN_TESTS = 8   # a card is only validated with at least this many current tests (the kit tells the test writer the same number)
# tool steps: tests of what a tool does. Samples are made by the builder, the expected results by the separate test writer, and one smoke test per tool is made by the program.
TOOL = "runs a tool"
TOOL_MIN = 3             # a tool step needs this many current passing tests from the test writer (and its smoke test passing)
TOOL_KEYS = ("status", "status_any", "gives_includes", "gives_excludes", "creates", "file_includes", "creates_nothing")
TOOL_SECONDS = 30        # one tool test is stopped after this long
SMOKE = "smoke-"         # a program-made test's id starts with this
POC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def read_json(p, default=None):
    try: return json.load(open(p, encoding="utf-8"))
    except Exception: return default

def write_json(p, obj): TU.atomic_write_json(p, obj)

def slug(s, n=40): return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:n] or "x"

# ---------- the interface the test writer sees (no rules, instruction, answer, when text, add-ons or tools)
def wire_label(T, n):
    to = n.get("to"); b = A.block_by(T, to)
    return b["label"] if b else (FIN if to == "@end" else ASK)

def plain_line(T, card):
    if not card: return ""
    if card.get("playbook"): return card["playbook"]
    pc = A.path_of(T, card)
    return (pc.get("playbook") or "") if pc else ""

def interface(T, b):
    nxt = [n for n in b.get("next") or [] if n]
    kind = (FILLS if A.fields_of(b) else WRITES) if b.get("type") == "write" else LINE if b.get("pick") == "data" else STEP
    inp = A.input_for(T, b); pc = A.path_of(T, b)
    slots = []
    for s in A.sent_slots(b):
        src = A.block_by(T, s.get("from") or "")
        slots.append(dict({"name": s["name"], "cap": s.get("cap"), "from": "fixed" if s.get("who") == "fixed" else (src["label"] if src else "(none)")}, **({"fixed": True} if s.get("who") == "fixed" else {})))   # "fixed" is the slot's own data; the label of a source card never decides it
    i = {"id": b["id"], "name": b["label"], "kind": kind, "for": plain_line(T, b), "thing": pc["label"] if pc else "",
         "given": {"request": {"cap": inp.get("cap")} if inp else None, "slots": slots}}
    if kind == STEP: i["can_go_to"] = [{"label": wire_label(T, n), "line": plain_line(T, A.block_by(T, n.get("to") or ""))} for n in nxt]
    elif kind == LINE: i["note"] = LINE_NOTE
    elif kind == FILLS: i["fields"] = fields_interface(b)
    else:
        i["max_words"] = int(b.get("maxWords") or 12)
        if A.lines_of(b) > 1: i["max_lines"] = A.lines_of(b)   # only a card with more than one line shows it, so the interface of every other card is what it was
    return i

def fields_interface(b):
    """the fields of a card that fills fields, as the test writer sees them (name, kind, choices or max words, optional, means)"""
    out = []
    for f in A.fields_of(b):
        d = {"name": f["name"], "kind": f["kind"], "optional": f["optional"], "means": f["means"]}
        if f["kind"] == "choice": d["choices"] = list(f["choices"])
        if f["kind"] == "text": d["max_words"] = f["maxWords"]
        out.append(d)
    return out

def ihash(i):
    if isinstance(i, dict) and isinstance((i.get("given") or {}).get("slots"), list):   # the "fixed" mark is read from the slot's data and does not change the hash tests were saved under
        i = dict(i, given=dict(i["given"], slots=[{k: v for k, v in s.items() if k != "fixed"} if isinstance(s, dict) else s for s in i["given"]["slots"]]))
    return hashlib.sha1(json.dumps(i, sort_keys=True, ensure_ascii=False).encode("utf-8"), usedforsecurity=False).hexdigest()[:12]

def test_key(t):
    """what makes a test the same as another: its inputs (request and values, or sample and slot overrides) and what it expects"""
    return json.dumps([t.get("request"), t.get("values"), t.get("sample"), t.get("slots"), t.get("expect")], sort_keys=True, ensure_ascii=False)

def fixed_input_only(info):
    """a card that is given no request and no slot the user or an earlier step fills: its input cannot vary, so one test covers it"""
    return info["given"]["request"] is None and not any(not s.get("fixed") for s in info["given"]["slots"])

def min_tests(info):
    """how many current tests a card needs: MIN_TESTS, or one for a card whose input cannot vary"""
    return 1 if fixed_input_only(info) else MIN_TESTS

def effective_key(info, t):
    """what a test really gives the model: the request (only when the card is given it) and the values of the slots that are not fixed (a fixed slot always sends its own text),
    prepared by the same function the runner uses before a card goes to the model (each cut to its cap, nothing stripped): two inputs sent as different text never count as one,
    and two sent as the same text count as one. The expectation does not count. A card that is given nothing that can change has one possible input, so its tests are told apart as a whole.
    Raises ValueError when an input cannot be prepared (a line longer than the cap)."""
    sl = sorted((s for s in info["given"]["slots"] if not s.get("fixed")), key=lambda s: s["name"]); vals = t.get("values") if isinstance(t.get("values"), dict) else {}
    inp = info["given"]["request"]
    if inp is None and not sl: return test_key(t)
    got, req = A.prepare_sent(sl, inp.get("cap") if inp is not None else None, info.get("kind") == LINE,
                              {s["name"]: str(vals.get(s["name"]) or "") for s in sl}, str(t.get("request") or "") if inp is not None else None)
    return json.dumps([req, [got[s["name"]] for s in sl]], ensure_ascii=False)

def targets(T, saved=None):
    """one interface per written LLM card, plus interface_hash, how many current tests it has and needs_tests (no current tests, or fewer than MIN_TESTS).
    Tests count by their distinct inputs (the request and the slot values the card uses), whatever they expect. A test whose hash is out of date is not counted and its values are
    not prepared; a test whose values can no longer be prepared (a line now longer than the cap) is out of date too, and never stops the list."""
    have = {}; seen = set(); ifc = {}
    for t in (saved or {}).get("tests") or []:
        b = A.block_by(T, t["card"]) if t.get("kind") != "tool" else None
        if b is not None and R.card_kind(b) in ("pick", "write"):
            if b["id"] not in ifc: i0 = interface(T, b); ifc[b["id"]] = (i0, ihash(i0))
            if t.get("hash") != ifc[b["id"]][1]: continue   # out of date: it counts for nothing, so its values are not prepared
            try: tk = effective_key(ifc[b["id"]][0], t)
            except Exception: continue   # its input can no longer be prepared: out of date
        else: tk = test_key(t)
        k = (t["card"], t.get("hash"), tk)
        if k in seen: continue   # a copy of a test (same card, same inputs, same expectation) counts once
        seen.add(k); c = have.setdefault(t["card"], {}); c[t.get("hash")] = c.get(t.get("hash"), 0) + 1
    out = []
    for b in T["blocks"]:
        if R.card_kind(b) not in ("pick", "write") or not A.is_written(b): continue
        i = interface(T, b); h = ihash(i); n = have.get(b["id"], {}).get(h, 0)
        out.append(dict(i, interface_hash=h, tests_now=n, needs_tests=n < min_tests(i), min_tests=min_tests(i)))
    return out

# ---------- tool steps: the interface the test writer sees, program-made smoke tests, the sandbox a tool test runs in, and judging
PATH_NAME = re.compile(r"(?<![a-z])(path|paths|file|files|filename|folder|directory|dir|workbook|spreadsheet|tracker|csv|xlsx|docx|document)(?![a-z])")
WORK_SLOT = "Work folder"
READY_COVER = "ready-made step, tested with the program"

def path_like_value(v):
    """does this fixed text look like a place on disk? (a drive or a folder separator, or a file name with an extension)"""
    v = str(v or "").strip()
    if not v or "\n" in v: return False
    if re.match(r"^[A-Za-z]:[\\/]", v) or v.startswith(("\\\\", "/", "~", "./", ".\\", "../", "..\\")): return True
    if ("/" in v or "\\" in v) and not re.search(r"\s", v): return True
    if ("/" in v or "\\" in v) and re.search(r"\.[A-Za-z0-9]{1,5}$", v): return True   # a name with spaces, a separator and an extension
    return bool(re.search(r"^[^\s]+\.[A-Za-z][A-Za-z0-9]{0,4}$", v))

def is_path_slot(s):
    """a slot that names a file or folder: marked "path": true on the card (the builder's explicit word), else by its name, or (for a fixed slot) by what it holds.
    "path": false says it is not one. The Work folder slot is the job's own folder and is not one."""
    if not isinstance(s, dict) or s.get("name") == WORK_SLOT: return False
    if s.get("path") is True: return True
    if s.get("path") is False: return False
    if PATH_NAME.search(str(s.get("name") or "").lower()): return True
    return s.get("who") == "fixed" and path_like_value(s.get("value"))

def tool_name_of(card): return ((card or {}).get("tool") or {}).get("name")

def tool_cards(T, tool_names):
    """the tool steps whose function is in tools.py"""
    return [b for b in T["blocks"] if R.card_kind(b) == "tool" and tool_name_of(b) and tool_name_of(b) in (tool_names or ())]

def ready_cards(T):
    """the ready-made steps (tool name starts with @, see steps.py): tested with the program, so the test writer is never asked about them"""
    return [b for b in T["blocks"] if R.card_kind(b) == "tool" and ST.known(tool_name_of(b))]

def ready_infos(T): return {b["id"]: {"id": b["id"], "name": b["label"], "interface_hash": None, "needs_tests": False, "tests_now": 0} for b in ready_cards(T)}

MAX_WORK_FILES = 20                 # saved work files one sample may start with
MAX_WORK_BYTES = 8 * 1024 * 1024    # and the most they hold together

def work_entries(raw):
    """a sample's work list, cleaned: [{file, to}]. An entry is a stored file name (it starts in the work folder under the same name) or {file, to: where under the work folder}."""
    out = []
    for w in (raw if isinstance(raw, list) else []):
        if isinstance(w, str) and w.strip(): out.append({"file": w.strip(), "to": w.strip()})
        elif isinstance(w, dict) and isinstance(w.get("file"), str) and w["file"].strip():
            t = w.get("to"); out.append({"file": w["file"].strip(), "to": t.strip() if isinstance(t, str) and t.strip() else w["file"].strip()})
    return out

def work_target(to):
    """a place under the work folder -> the clean text (/ as the separator), or raises SampleError. No way out of the folder, and no name the program keeps for itself in any part."""
    r = SK.sane_rel(re.sub(r"^\{work\}[\\/]?", "", str(to)))
    bad = [x for x in r.split("/") if x.rstrip(". ").lower() in R.CONTROL_NAMES]
    if bad: raise SK.SampleError("the name %s is one the program keeps for itself" % bad[0])
    return r

def card_samples(card):
    """the samples recorded on a card, cleaned: [{name, files, work, slots, note}]"""
    out = []
    for s in (card.get("samples") if isinstance(card.get("samples"), list) else []):
        if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"].strip():
            out.append({"name": s["name"].strip(), "files": [f for f in (s.get("files") if isinstance(s.get("files"), list) else []) if isinstance(f, str)], "work": work_entries(s.get("work")),
                        "slots": {str(k): str(v) for k, v in (s.get("slots") if isinstance(s.get("slots"), dict) else {}).items()}, "note": str(s.get("note") or "").strip()})
    return out

def statuses_of(card):
    """-> (the status words the card has wires for, whether it has an 'anything else' wire)"""
    ws = [n for n in card.get("next") or [] if n]
    return [str(n.get("when")) for n in ws if str(n.get("when") or "").strip() and not TU.catch_all(n)], any(TU.catch_all(n) for n in ws)

def tool_interface(T, b):
    sts, anything = statuses_of(b); src = lambda s: (A.block_by(T, s.get("from") or "") or {}).get("label") or "(none)"
    slots = []
    for s in b.get("slots") or []:
        if not isinstance(s, dict): continue
        d = {"name": s.get("name"), "who": s.get("who"), "cap": s.get("cap")}
        if s.get("who") == "fixed":
            if s.get("name") == WORK_SLOT: d["holds"] = "the job's work folder"
            elif is_path_slot(s): d["path"] = True; d["holds"] = "a place on disk (a test points it at a sample file, or at a path that does not exist)"
            else: d["value"] = s.get("value") or ""
        else: d["from"] = src(s)
        slots.append(d)
    pc = A.path_of(T, b)
    return {"id": b["id"], "name": b["label"], "kind": TOOL, "for": plain_line(T, b), "thing": pc["label"] if pc else "", "does": str((b.get("tool") or {}).get("does") or ""),
            "slots": slots, "statuses": sts, "anything_else_wire": anything, "gives": [str(g) for g in b.get("gives") or []],
            "samples": [dict({"name": x["name"], "note": x["note"], "files": x["files"]}, **({"starts_with_saved_work_files": [w["to"] for w in x["work"]]} if x["work"] else {})) for x in card_samples(b)]}

def with_means(b, i):
    """the interface with `status_means` added: for each status wire that has a `means`, its one plain line (when the tool gives that status, and whether anything was written). Added only when at least one wire has one, so the interface hash of a card without any stays as it was."""
    m = {str(n.get("when")): str(n["means"]).strip() for n in b.get("next") or [] if isinstance(n, dict) and str(n.get("when") or "").strip() and str(n.get("means") or "").strip()}
    return dict(i, status_means=m) if m else i

def tool_hash_text(i):
    """the interface a tool's tests depend on. A sample counts by its name only: fixing a sample's content does not make the tests stale (the result is simply run again)."""
    d = dict(i); d["samples"] = [x["name"] for x in i["samples"]]
    return ihash(d)

def tool_targets(T, saved, tool_names):
    """one interface per tool step whose function exists, with interface_hash, tests_now (current tests from the test writer), uses_sample and needs_tests"""
    have = {}; seen = set()
    for t in (saved or {}).get("tests") or []:
        if t.get("kind") != "tool": continue
        k = (t["card"], t.get("hash"), test_key(t))
        if k in seen: continue
        seen.add(k); c = have.setdefault(t["card"], {}).setdefault(t.get("hash"), [0, 0]); c[0] += 1; c[1] += 1 if t.get("sample") else 0
    out = []
    for b in tool_cards(T, tool_names):
        i = with_means(b, tool_interface(T, b)); h = tool_hash_text(i); n, ns = have.get(b["id"], {}).get(h, [0, 0])
        out.append(dict(i, interface_hash=h, tests_now=n, uses_sample=ns, needs_tests=n < TOOL_MIN or (bool(i["samples"]) and ns == 0)))
    return out

def all_targets(T, saved, tool_names): return targets(T, saved) + tool_targets(T, saved, tool_names)

def smoke_test(card):
    return {"id": SMOKE + slug(card["id"], 40), "card": card["id"], "kind": "tool", "name": "runs on empty and missing values", "smoke": True, "made_by": "program", "sample": None, "slots": {},
            "why": "Every non-fixed slot is empty and every file or folder slot points at a path that does not exist. The tool must return a status the card has a wire for, raise nothing and write nothing outside the work folder.",
            "expect": {"smoke": True}}

def sample_problems(T, jd, tool_names):
    """-> (problems, warnings) about the samples recorded on tool cards (the files must exist, the slot names must be the card's)"""
    P, W = [], []
    for b in tool_cards(T, tool_names):
        nm = '"%s" (%s)' % (b.get("label") or b["id"], b["id"]); raw = b.get("samples")
        if raw is not None and not isinstance(raw, list): P.append("%s: samples must be a list." % nm); continue
        slotnames = [str(s.get("name")) for s in b.get("slots") or [] if isinstance(s, dict)]; seen = set()
        for k, x in enumerate(raw or [], 1):
            tag = "%s sample %d" % (nm, k)
            if not isinstance(x, dict): P.append("%s is not an object." % tag); continue
            n = x.get("name")
            if not isinstance(n, str) or not n.strip(): P.append("%s needs a name." % tag); continue
            tag = "%s sample %s" % (nm, json.dumps(n))
            if n.strip() in seen: P.append("%s: two samples are called %s." % (nm, json.dumps(n)))
            seen.add(n.strip())
            if not str(x.get("note") or "").strip(): P.append("%s needs a note: one plain line saying what this sample contains." % tag)
            if not isinstance(x.get("files", []), list): P.append("%s: files must be a list of file names." % tag)
            for f in (x.get("files") if isinstance(x.get("files"), list) else []):
                try: path, rel = SK.resolve(jd, b["id"], f)
                except SK.SampleError as e: P.append("%s: the file %s is refused: %s" % (tag, json.dumps(f), e)); continue
                if not os.path.isfile(path): P.append("%s lists the file %s, which is not in samples\\%s. Save it with save_sample." % (tag, rel, b["id"]))
            wk = x.get("work", [])
            if not isinstance(wk, list): P.append("%s: work must be a list of files that start in the work folder." % tag); wk = []
            seen_w = set(); size = 0
            if len(wk) > MAX_WORK_FILES: P.append("%s: work may list at most %d files." % (tag, MAX_WORK_FILES))
            for w in wk:
                if not (isinstance(w, str) or (isinstance(w, dict) and isinstance(w.get("file"), str))): P.append("%s: every work entry is a stored file name or {file, to}." % tag); continue
                e = work_entries([w])
                if not e: P.append("%s: a work entry has an empty file name." % tag); continue
                e = e[0]
                try: path, rel = SK.resolve(jd, b["id"], e["file"])
                except SK.SampleError as ex: P.append("%s: the work file %s is refused: %s" % (tag, json.dumps(e["file"]), ex)); continue
                try: to = work_target(e["to"])
                except SK.SampleError as ex: P.append("%s: the work file %s cannot start at %s: %s" % (tag, json.dumps(e["file"]), json.dumps(e["to"]), ex)); continue
                if to.lower() in seen_w: P.append("%s: two work files start at %s." % (tag, to))
                seen_w.add(to.lower())
                if not os.path.isfile(path): P.append("%s lists the work file %s, which is not in samples\\%s. Save it with save_sample." % (tag, rel, b["id"])); continue
                try: size += os.path.getsize(path)
                except OSError: pass
            if size > MAX_WORK_BYTES: P.append("%s: its work files are larger than %d MB together." % (tag, MAX_WORK_BYTES // (1024 * 1024)))
            sl = x.get("slots", {})
            if not isinstance(sl, dict) or not all(isinstance(v, str) for v in sl.values()): P.append("%s: slots must map slot names to text." % tag)
            else:
                for k2 in sl:
                    if k2 not in slotnames: P.append("%s: the card has no slot called %s. Its slots are: %s." % (tag, k2, ", ".join(slotnames) or "none"))
                if x.get("files") and not any("{samples}" in v for v in sl.values()): W.append("%s has files but no slot value uses {samples}, so no test can reach them." % tag)
        if len(card_samples(b)) < 2: W.append("%s has %s. Give it a normal case and an edge case (the builder rules say how), or say why it only acts outside." % (nm, "no samples, so it is tested on its error paths only" if not card_samples(b) else "one sample"))
    return P, W

def tools_hash(jd):
    try:
        with open(os.path.join(jd, "tools.py"), "rb") as f: return hashlib.sha1(f.read(), usedforsecurity=False).hexdigest()
    except OSError: return ""

def samples_hash(jd, cid):
    h = hashlib.sha1(usedforsecurity=False)
    try:
        for f in SK.list_files(jd, cid):
            h.update(f.encode("utf-8") + b"\0")
            try:
                with open(os.path.join(SK.sample_dir(jd, cid), *f.split("/")), "rb") as fh: h.update(fh.read(64 * 1024 * 1024))
            except OSError: pass
    except Exception: pass
    return h.hexdigest()

def tool_impl_text(card, jd):
    """everything that makes a tool test's result what it is: the card as saved (slots, wires, samples recorded), the tool file and the sample files"""
    d = {k: v for k, v in card.items() if k not in ("x", "y", "editedBy")}
    if ST.is_ready(card): return _jd({"card": d, "tools": ST.source_hash(), "samples": ""})   # a ready-made step: its code is steps.py, not the job's tools.py
    return _jd({"card": d, "tools": tools_hash(jd), "samples": samples_hash(jd, card["id"])})

def tool_test_text(t): return _jd({k: t.get(k) for k in ("card", "sample", "slots", "expect")})

def tool_fingerprint(card, t, jd, impl=None):
    return hashlib.sha1("|".join((tool_test_text(t), impl if impl is not None else tool_impl_text(card, jd))).encode("utf-8"), usedforsecurity=False).hexdigest()[:16]

# ---- the sandbox
def _missing_path(S, original=""):
    ext = os.path.splitext(str(original or ""))[1]
    return os.path.join(S, "_nothing_here", "missing" + (ext if re.match(r"^\.[A-Za-z0-9]{1,5}$", ext) else ""))

def resolve_slots(card, test, sample, S):
    """the text each slot of the card holds in a tool test. A fixed slot that holds a real place on disk is not used: the sample gives its value, else it points at a path that does not exist.
    {samples} and {work} in a value are replaced by the sandbox's folders. Order: the card's own, then the sample's, then the test's."""
    work = os.path.join(S, "work"); samples = os.path.join(S, "samples"); out = {}
    for s in card.get("slots") or []:
        if not isinstance(s, dict) or not s.get("name"): continue
        nm = s["name"]
        if s.get("who") == "fixed":
            v = str(s.get("value") or "")
            if nm == WORK_SLOT: v = work if (os.path.isabs(v) or re.match(r"^[A-Za-z]:", v) or not v.strip()) else v
            elif is_path_slot(s): v = _missing_path(S, v)
        else: v = _missing_path(S) if is_path_slot(s) else ""
        out[nm] = v
    for src in ((sample or {}).get("slots") or {}, test.get("slots") or {}):
        for k, v in src.items(): out[k] = str(v)
    return {k: str(v).replace("{samples}", samples).replace("{work}", work) for k, v in out.items()}

def make_sandbox(jd, card, sample):
    """a throwaway folder: a copy of the job's tools.py, the sample's files under samples/ and an empty work/ -> (folder, problem or None)"""
    S = tempfile.mkdtemp(prefix="gaiatree_tooltest_"); problem = None
    if not ST.is_ready(card): shutil.copyfile(os.path.join(jd, "tools.py"), os.path.join(S, "tools.py"))   # a ready-made step needs no tools.py
    for d in ("work", "samples", "_run"): os.makedirs(os.path.join(S, d), exist_ok=True)
    for f in (sample or {}).get("files") or []:
        try: src, rel = SK.resolve(jd, card["id"], f)
        except SK.SampleError as e: problem = "the sample %s lists a file that is refused (%s)" % (json.dumps(sample["name"]), e); continue
        if not os.path.isfile(src): problem = "the sample %s lists the file %s, which is not in samples\\%s" % (json.dumps(sample["name"]), rel, card["id"]); continue
        dst = os.path.join(S, "samples", *rel.split("/")); os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copyfile(src, dst)
    wk = (sample or {}).get("work") or []; seen = set(); total = 0
    if len(wk) > MAX_WORK_FILES: problem = "the sample %s starts with more than %d saved work files" % (json.dumps(sample["name"]), MAX_WORK_FILES); wk = []
    base = os.path.realpath(os.path.join(S, "work"))
    for w in wk:   # saved work files: copied into the work folder before the tool runs
        try:
            src, rel = SK.resolve(jd, card["id"], w["file"]); to = work_target(w["to"])
            if not os.path.isfile(src): raise SK.SampleError("the stored file %s is not in samples\\%s" % (rel, card["id"]))
            if to.lower() in seen: raise SK.SampleError("two work files start at %s" % to)
            seen.add(to.lower()); total += os.path.getsize(src)
            if total > MAX_WORK_BYTES: raise SK.SampleError("the work files are larger than %d MB together" % (MAX_WORK_BYTES // (1024 * 1024)))
            dst = os.path.join(S, "work", *to.split("/")); os.makedirs(os.path.dirname(dst), exist_ok=True)
            if not os.path.realpath(dst).startswith(base + os.sep): raise SK.SampleError("that place is outside the work folder")
            shutil.copyfile(src, dst)
        except (SK.SampleError, OSError) as e: problem = "the sample %s lists a saved work file that cannot be placed (%s)" % (json.dumps(sample["name"]), e)
    return S, problem

def work_snapshot(S):
    """the files in the sandbox's work folder as they are now: {path: fingerprint}. Taken before the tool runs, so the judge can tell what the tool made or changed."""
    out = {}
    for rel, p in _work_files(S).items():
        try:
            with open(p, "rb") as f: out[rel] = hashlib.sha1(f.read(32 * 1024 * 1024), usedforsecurity=False).hexdigest()
        except OSError: out[rel] = None
    return out

def made_or_changed(S, initial):
    """the work files the tool itself made or changed: not the ones that were there before it ran and still are what they were"""
    now = work_snapshot(S); initial = initial or {}
    return {rel for rel, h in now.items() if rel not in initial or initial[rel] != h}

def _work_files(S):
    out = {}; base = os.path.join(S, "work")
    for d, _, fs in os.walk(base):
        for f in fs: out[os.path.relpath(os.path.join(d, f), base).replace(os.sep, "/")] = os.path.join(d, f)
    return out

def _clip(x, n=200):
    x = str(x); return x if len(x) <= n else x[:n - 3] + "..."

def work_path(S, rel):
    """a path from a test (under {work}) -> the real path in the sandbox, or None when it would leave the work folder"""
    r = str(rel).replace("\\", "/")
    for pre in ("{work}/", "{work}"):
        if r.startswith(pre): r = r[len(pre):]; break
    try: r = SK.sane_rel(r)
    except SK.SampleError: return None
    return os.path.join(S, "work", *r.split("/"))

def _blocked_write(blocks): return [b for b in blocks if "write outside" in b]

def judge_tool(card, test, res, S, initial=None):
    """res: what the child process wrote. initial: the work folder before the tool ran (work_snapshot), when the sample put saved files there.
    -> (passed, reason, answer text). The fixed rules; nothing is asked of a model. creates and creates_nothing judge only what the tool made or changed."""
    sts, anything = statuses_of(card); ex = test["expect"]; blocks = res.get("blocks") or []; r = res.get("raised")
    files = _work_files(S); new = made_or_changed(S, initial) if initial else set(files); gone = {rel for rel in (initial or {}) if rel not in files}   # gone: saved work files the tool deleted
    if res.get("timeout"): return False, "the tool did not finish within %d seconds and was stopped" % TOOL_SECONDS, "(no answer: stopped after %d seconds)" % TOOL_SECONDS
    note = ("; the guard blocked: " + "; ".join(_clip(b, 120) for b in blocks)) if blocks else ""
    if r:
        line = "%s: %s%s" % (r.get("type"), _clip(r.get("message"), 160), (" (" + r["where"] + ")") if r.get("where") else "")
        if test.get("smoke") and r.get("blocked") and not _blocked_write(blocks):
            return True, "gap", "blocked as designed (%s). A test has no grants, so what this tool does after that was not exercised" % _clip(r.get("message"), 120)
        return False, "the tool raised %s%s" % (line, note), "raised " + line + note
    if res.get("bad_return"): return False, res["bad_return"], res["bad_return"]
    status = res.get("status"); vals = res.get("values") or {}
    shown = "status %s" % json.dumps(status)
    if vals: shown += "; gives " + ", ".join("%s=%s" % (k, json.dumps(_clip(v, 80), ensure_ascii=False)) for k, v in list(vals.items())[:6])
    if not initial:
        if files: shown += "; work folder: " + ", ".join(sorted(files)[:8])
    elif new or gone: shown += (("; made or changed in the work folder: " + ", ".join(sorted(new)[:8])) if new else "") + (("; deleted from the work folder: " + ", ".join(sorted(gone)[:8])) if gone else "")
    else: shown += "; the work folder holds only the files it started with"
    shown += note
    if test.get("smoke"):
        why = []
        if status not in sts and not anything: why.append("it returned the status %s, which has no wire on the card (and there is no \"anything else\" wire)" % json.dumps(status))
        if _blocked_write(blocks): why.append("it tried to write outside the work folder: " + _clip(_blocked_write(blocks)[0], 160))
        return not why, "; ".join(why), shown
    why = []
    if "status" in ex and status != ex["status"]: why.append("the status was %s, not %s" % (json.dumps(status), json.dumps(ex["status"])))
    if "status_any" in ex and status not in ex["status_any"]: why.append("the status was %s, not one of %s" % (json.dumps(status), ", ".join(json.dumps(x) for x in ex["status_any"])))
    def lst(v): return [v] if isinstance(v, str) else list(v)
    for k, bad in (("gives_includes", False), ("gives_excludes", True)):
        for name, subs in (ex.get(k) or {}).items():
            have = str(vals.get(name)) if name in vals else None
            for sub in lst(subs):
                if have is None:
                    if not bad: why.append("it did not give %s" % name)
                elif (sub.lower() in have.lower()) == bad: why.append("%s %s %s" % (name, "contains" if bad else "is missing", json.dumps(sub)))
    for p in ex.get("creates") or []:
        wp = work_path(S, p); rp = os.path.relpath(wp, os.path.join(S, "work")).replace(os.sep, "/") if wp else None
        if not wp or not os.path.exists(wp): why.append("it did not create %s" % p)
        elif initial and rp in initial and rp not in new: why.append("%s was already there before the tool ran and the tool did not change it" % p)
    for p, subs in (ex.get("file_includes") or {}).items():
        wp = work_path(S, p)
        if not wp or not os.path.isfile(wp): why.append("the file %s does not exist" % p); continue
        with open(wp, "rb") as fh: text = SK.bytes_text(wp, fh.read(16 * 1024 * 1024)).lower()
        for sub in lst(subs):
            if sub.lower() not in text: why.append("%s is missing %s" % (p, json.dumps(sub)))
    if ex.get("creates_nothing") and gone: why.append("it deleted files that were in the work folder when it started: " + ", ".join(sorted(gone)[:6]))
    if ex.get("creates_nothing") and new: why.append(("it made or changed files in the work folder: " if initial else "it created files in the work folder: ") + ", ".join(sorted(new)[:6]))
    return not why, "; ".join(why), shown

OUTPUT_CAP = 64 * 1024     # what is kept of a tool test's output; a test that writes several times this much is stopped

def _drain(stream, keep, kill):
    """reads a pipe to its end, keeping the first OUTPUT_CAP bytes; past 4 times that the test is stopped"""
    total = 0
    try:
        while True:
            b = stream.read(8192)
            if not b: break
            total += len(b)
            if sum(len(x) for x in keep) < OUTPUT_CAP: keep.append(b[:OUTPUT_CAP])
            if total > 4 * OUTPUT_CAP: kill(); break
    except Exception: pass

def run_tool_test(jd, tree_path, card, test, timeout=None, stopped=None, owner=None):
    """one tool test, run in a throwaway sandbox in a child process (runner.py --tool-test) with the guard on and no grants -> {outcome: pass|fail, answer, reason, seconds}.
    A problem with the sample or the sandbox is a fail the builder can fix, never an error that stops the test loop."""
    t0 = datetime.now(); S = None
    try:
        sample = next((x for x in card_samples(card) if x["name"] == test.get("sample")), None) if test.get("sample") else None
        if test.get("sample") and not sample: return {"outcome": "fail", "answer": "(did not run)", "reason": "the card has no sample called %s" % json.dumps(test["sample"]), "seconds": 0}
        S, problem = make_sandbox(jd, card, sample)
        if problem: return {"outcome": "fail", "answer": "(did not run)", "reason": problem, "seconds": 0}
        slots = resolve_slots(card, test, sample, S); initial = work_snapshot(S) if (sample or {}).get("work") else None
        pnames = [str(s["name"]) for s in card.get("slots") or [] if isinstance(s, dict) and s.get("name") and is_path_slot(s)]
        esc = R.slot_path_escapes(slots, S, pnames)
        if esc: return {"outcome": "fail", "answer": "(did not run)", "reason": "the test would point the slot%s %s at a real place outside the sandbox (a test may only use {samples}, {work} or a path that does not exist), so the tool was not run" % ("" if len(esc) == 1 else "s", ", ".join(esc)), "seconds": 0}
        spec = {"card": card["id"], "slots": slots, "paths": pnames, "out": os.path.join(S, "_run", "result.json")}
        sp = os.path.join(S, "_run", "spec.json")
        TU.atomic_write_json(sp, spec)
        cmd = [sys.executable, os.path.join(POC, "runner.py"), tree_path, S, "--tool-test", sp]
        # owner: the server's own process owner (spawn under a Job Object, a kill that ends the whole tree, a registry Stop can reach); without one the test still runs, unowned
        spawn = (owner or {}).get("spawn") or subprocess.Popen; kill = (owner or {}).get("kill") or (lambda q: q.kill())
        kw = dict(cwd=S, env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x08000000 if os.name == "nt" else 0)
        # A test whose process could not be started, or died before it gave a result (the runner always writes one once the tool has been called, even when the tool raised), never ran: it is tried once more,
        # and if it still cannot run its outcome is "noran" (did not run), which is not a failed test and is never sent to the builder.
        noran = None
        for attempt in (1, 2):
            noran = None; res = None
            try: p = spawn(cmd, **kw)
            except Exception as ex: noran = "the test process could not be started under the program's control: %s" % _clip(ex, 200)
            else:
                token = (owner or {}).get("track", lambda q: None)(p)
                try:
                    outs, errs = [], []
                    ths = [threading.Thread(target=_drain, args=(p.stdout, outs, lambda: kill(p)), daemon=True), threading.Thread(target=_drain, args=(p.stderr, errs, lambda: kill(p)), daemon=True)]
                    for th in ths: th.start()
                    t0w = time.time(); lim = timeout or TOOL_SECONDS
                    while p.poll() is None:
                        if stopped and stopped(): kill(p); return {"outcome": "fail", "answer": "(stopped)", "reason": "the test was stopped", "seconds": 0, "stopped": True}
                        if time.time() - t0w > lim: kill(p); res = {"timeout": True}; break
                        time.sleep(0.05)
                    for th in ths: th.join(timeout=2)
                    err = b"".join(errs)
                finally:
                    (owner or {}).get("untrack", lambda t: None)(token)
                if res is None:
                    try:
                        with open(spec["out"], encoding="utf-8") as f: res = json.load(f)
                    except Exception:
                        last = (err or b"").decode("utf-8", "replace").strip().splitlines(); what = _clip(last[-1] if last else "exit code %s" % p.returncode, 300)
                        if os.path.exists(os.path.join(S, "_run", "called")): return {"outcome": "fail", "answer": "(no answer)", "reason": "the tool ended the test process before it gave an answer (it was stopped for writing far too much output, or it crashed the process): " + what, "seconds": 0}   # the tool had been called: that is the tool's own doing, so the builder can fix it
                        noran = "the test process ended before it called the tool: " + what
            if noran is None: break
            if stopped and stopped(): return {"outcome": "fail", "answer": "(stopped)", "reason": "the test was stopped", "seconds": 0, "stopped": True}
        if noran: return {"outcome": "noran", "answer": "(did not run)", "reason": noran + " (tried twice). This is a problem with the program or the computer, not with the card.", "seconds": 0}
        ok, why, shown = judge_tool(card, test, res, S, initial)
        out = {"outcome": "pass" if ok else "fail", "answer": shown, "reason": "" if why == "gap" else why, "seconds": round((datetime.now() - t0).total_seconds(), 2)}
        if ok and why == "gap": out["gap"] = "not exercised: needs a grant"   # the tool raised an uncaught block for the network or a program: what it does with the grant was never run
        return out
    finally:
        if S: shutil.rmtree(S, ignore_errors=True)

def slot_escapes(info, ov):
    """the names of the slots whose test value the harness would refuse (run_tool_test does the same check on the real sandbox): a path that climbs out with .., or an absolute path that is not inside the sandbox"""
    if not isinstance(ov, dict) or not ov: return []
    fake = os.path.join(tempfile.gettempdir(), "gaiatree_tooltest_check")   # a made-up sandbox: nothing is made on disk
    vals = {k: str(v).replace("{samples}", os.path.join(fake, "samples")).replace("{work}", os.path.join(fake, "work")) for k, v in ov.items()}
    return [k for k in R.slot_path_escapes(vals, fake, [s["name"] for s in info["slots"] if s.get("path")]) if k in ov]

def validate_tool_test(info, t, tag, errs):
    """one tool test from the test writer -> {sample, slots, expect} cleaned, or None (the problems are added to errs)"""
    names = [s["name"] for s in info["samples"]]; slots = [s["name"] for s in info["slots"]]; ex = t.get("expect"); sample = t.get("sample")
    n0 = len(errs)
    if sample in ("", None): sample = None
    elif sample not in names: errs.append("%s: the card has no sample called %s. Its samples are: %s." % (tag, json.dumps(sample), ", ".join(names) or "none (leave sample out, or use null)"))
    ov = t.get("slots") if t.get("slots") is not None else {}
    if not isinstance(ov, dict) or not all(isinstance(v, str) for v in ov.values()): errs.append("%s: slots must map slot names to text." % tag); ov = {}
    else:
        for k in ov:
            if k not in slots: errs.append("%s: the card has no slot called %s. Its slots are: %s." % (tag, k, ", ".join(slots) or "none"))
    for k in slot_escapes(info, ov):   # the harness refuses these before the tool runs, so the test could never pass (see runner.slot_path_escapes)
        v = ov[k]; dots = ".." in re.split(r"[\/]+", v.strip())
        errs.append("%s: the slot %s holds %s, %s. The harness refuses such a value before the tool runs, so this test could never pass, and a test cannot prove that a tool refuses a path like that. Build every path in a test from {samples} and {work}, or leave the slot alone." % (tag, k, json.dumps(_clip(v, 80)), "a path with .. that climbs out of the sandbox" if dots else "a path that is not inside the sandbox"))
    if not isinstance(ex, dict) or not ex: errs.append("%s: expect must say what a right result looks like." % tag); return None
    if "status" not in ex and "status_any" not in ex: errs.append("%s: expect needs status or status_any." % tag)
    clean = {}
    strip_work = lambda x: re.sub(r"^\{work\}/?", "", str(x).replace("\\", "/"))
    for k, v in ex.items():
        if k not in TOOL_KEYS: errs.append("%s: the expect key %s does not fit a tool step. Allowed: %s." % (tag, k, ", ".join(TOOL_KEYS))); continue
        if k in ("status", "status_any"):
            vs = [v] if k == "status" else v
            if not (isinstance(vs, list) and vs and all(isinstance(x, str) and x.strip() for x in vs)): errs.append("%s: %s must be %s." % (tag, k, "a status word" if k == "status" else "a list of status words")); continue
            bad = [x for x in vs if x not in info["statuses"]]
            if bad and not info["anything_else_wire"]: errs.append("%s: %s is not a status this card lists (%s)." % (tag, ", ".join(json.dumps(x) for x in bad), ", ".join(info["statuses"]) or "none")); continue
            clean[k] = v.strip() if k == "status" else [x.strip() for x in v]
        elif k in ("gives_includes", "gives_excludes", "file_includes"):
            if not isinstance(v, dict) or not v: errs.append("%s: %s must map a name to text or a list of text." % (tag, k)); continue
            c = {}
            for name, subs in v.items():
                ss = [subs] if isinstance(subs, str) else subs
                if not (isinstance(ss, list) and ss and all(isinstance(x, str) and x for x in ss)): errs.append("%s: %s for %s must be text or a list of text." % (tag, k, name)); continue
                if k != "file_includes":
                    if info["gives"] and name not in info["gives"] and name != "_note": errs.append("%s: the card does not hand on %s. It hands on: %s." % (tag, name, ", ".join(info["gives"]))); continue
                    c[name] = subs
                else:
                    try: c["{work}/" + SK.sane_rel(strip_work(name))] = subs
                    except SK.SampleError as e: errs.append("%s: file_includes path %s: %s" % (tag, json.dumps(name), e))
            if c: clean[k] = c
        elif k == "creates":
            if not (isinstance(v, list) and v and all(isinstance(x, str) and x.strip() for x in v)): errs.append("%s: creates must be a list of paths under {work}." % tag); continue
            c = []
            for x in v:
                try: c.append("{work}/" + SK.sane_rel(strip_work(x)))
                except SK.SampleError as e: errs.append("%s: creates path %s: %s" % (tag, json.dumps(x), e))
            if c: clean[k] = c
        elif k == "creates_nothing":
            if not isinstance(v, bool): errs.append("%s: creates_nothing must be true or false." % tag)
            elif v: clean[k] = True
    if clean.get("creates_nothing") and (clean.get("creates") or clean.get("file_includes")): errs.append("%s: creates_nothing cannot go with creates or file_includes." % tag)
    return None if len(errs) > n0 else {"sample": sample, "slots": ov, "expect": clean}

# ---------- the fingerprint of a result: it only counts while nothing it depended on has changed
def _jd(x): return json.dumps(x, sort_keys=True, ensure_ascii=False)

def impl_text(T, card):
    """everything that makes a card behave: the card as saved (text, slots with their fixed values, wires), the add-ons it attaches, the words of the cards its wires lead to,
    and the exact text the model is sent. The canvas place and who edited it do not count."""
    d = {k: v for k, v in card.items() if k not in ("x", "y", "editedBy")}
    add = [{"id": p.get("id"), "name": p.get("name"), "text": p.get("text")} for p in T.get("packages") or [] if isinstance(p, dict) and p.get("id") in (card.get("attach") or [])]
    dest = [{"to": n.get("to"), "label": wire_label(T, n), "line": plain_line(T, A.block_by(T, n.get("to") or ""))} for n in card.get("next") or [] if n]
    try: sent = {"system": A.system_text(T, card), "user": A.user_text(T, card)}
    except Exception: sent = None
    return _jd({"card": d, "addons": add, "dest": dest, "sent": sent})

def model_text(cfg):
    """the settings that change what the model answers"""
    d = {k: cfg.get(k) for k in ("runtime", "host", "model", "window", "options", "request")}
    try: d["tries"] = max(1, int(cfg.get("tries", 3)))   # the number of tries, the way the engine counts them: 0 means one try, like 1
    except (TypeError, ValueError): d["tries"] = 3
    return _jd(d)

def test_text(t):
    return _jd({k: t.get(k) for k in ("card", "request", "values", "expect")})

def fingerprint(T, card, t, cfg=None, impl=None, model=None):
    """impl and model: the texts impl_text and model_text give, when the caller has them already"""
    impl = impl if impl is not None else impl_text(T, card)
    model = model if model is not None else model_text(cfg if cfg is not None else R.load_settings())
    return hashlib.sha1("|".join((test_text(t), impl, model)).encode("utf-8"), usedforsecurity=False).hexdigest()[:16]

# ---------- saved files
def load(td):
    d = read_json(os.path.join(td, "tests.json"), {}) or {}
    return {"tests": d.get("tests") if isinstance(d.get("tests"), list) else [], "unsure": d.get("unsure") if isinstance(d.get("unsure"), list) else []}

def store(td, saved):
    write_json(os.path.join(td, "tests.json"), dict(saved, saved=datetime.now().isoformat(timespec="seconds")))

def disputes(td): return read_json(os.path.join(td, "disputes.json"), {}) or {}

# ---------- notes the test writer could not decide (unsure). A note is {card, reason} and, once the user leaves it untested, settled + settled_at. asked says the builder was already asked about it.
def note_key(u): return json.dumps([str(u.get("card") or ""), re.sub(r"\s+", " ", str(u.get("reason") or "")).strip().lower()], ensure_ascii=False)
def note_id(u): return hashlib.sha1(note_key(u).encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
def open_notes(unsure): return [u for u in unsure or [] if isinstance(u, dict) and not u.get("settled")]
def settled_notes(unsure): return [u for u in unsure or [] if isinstance(u, dict) and u.get("settled")]
NOTE_FLAGS = ("settled", "settled_at", "asked")

def settle_note(td, nid, settled=True):
    """the user leaves a note untested (or opens it again) -> (the note, None) or (None, plain problem). A note the same card and reason wrote twice is one note."""
    cur = load(td); hit = [u for u in cur["unsure"] if isinstance(u, dict) and note_id(u) == nid]
    if not hit: return None, "There is no such note. Reload the page."
    now = datetime.now().isoformat(timespec="seconds")
    for u in hit:
        if settled: u["settled"] = True; u["settled_at"] = now
        else: u.pop("settled", None); u.pop("settled_at", None)
    store(td, cur); return hit[0], None

def mark_asked(td):
    """the builder was asked about every open note once: remember it, so a later validation does not ask again about the same words -> how many notes"""
    cur = load(td); n = 0
    for u in open_notes(cur["unsure"]): u["asked"] = True; n += 1
    if n: store(td, cur)
    return n

def _strs(x): return isinstance(x, list) and len(x) > 0 and all(isinstance(s, str) and s.strip() for s in x)
def _int(x): return (isinstance(x, int) and not isinstance(x, bool)) or (isinstance(x, float) and x.is_integer())

def dest_ids(T, card_id):
    """label (lower case) -> the ids of the places the card's wires lead to under that label"""
    out = {}
    b = A.block_by(T, card_id) if T else None
    for n in (b or {}).get("next") or []:
        if n: out.setdefault(wire_label(T, n).strip().lower(), []).append(n.get("to"))
    return out

def field_key_problems(info, k, v, tag):
    """the problems with one expect key of a card that fills fields (field_is, field_is_any, field_empty, field_includes, field_excludes)"""
    fs = {f["name"]: f for f in info.get("fields") or []}; names = ", ".join(fs) or "none"; P = []
    if k == "field_empty":
        if not _strs(v): return ["%s: field_empty must be a list of field names." % tag]
        items = [(n, None) for n in v]
    else:
        if not isinstance(v, dict) or not v: return ["%s: %s must map a field name to its expected %s." % (tag, k, "list of texts" if k == "field_is_any" else "text" if k == "field_is" else "words")]
        items = list(v.items())
    for n, x in items:
        f = fs.get(n)
        if f is None: P.append("%s: %s names %s, which is not a field of the card. Its fields are: %s." % (tag, k, json.dumps(n), names)); continue
        if k == "field_empty":
            if not f["optional"]: P.append("%s: the field %s is not optional, so it is never empty." % (tag, n))
        elif k in ("field_includes", "field_excludes"):
            if f["kind"] != "text": P.append("%s: %s fits only a text field, and %s is %s." % (tag, k, n, f["kind"]))
            elif not _strs(x if isinstance(x, list) else [x]): P.append("%s: %s for %s must be a text or a list of text." % (tag, k, n))
        else:
            vals = x if k == "field_is_any" else [x]
            if not (isinstance(vals, list) and vals and all(isinstance(y, str) and y.strip() for y in vals)): P.append("%s: %s for %s must be %s." % (tag, k, n, "a list of texts" if k == "field_is_any" else "a text")); continue
            for y in vals:
                y = y.strip()
                if f["kind"] == "choice" and y not in f["choices"]: P.append("%s: %s is not one of the choices of %s (%s)." % (tag, json.dumps(y), n, ", ".join(f["choices"])))
                elif f["kind"] == "yesno" and y not in ("yes", "no"): P.append("%s: %s must be yes or no for %s." % (tag, json.dumps(y), n))
                elif f["kind"] == "number" and R.number_value(y) is None: P.append("%s: %s is not a number the program accepts (digits with an optional minus sign, a decimal point and a power of ten; at most %d digits and a power of ten from -%d to %d), and %s is a number field." % (tag, json.dumps(y), R.NUMBER_MAX_DIGITS, R.NUMBER_MAX_EXP, R.NUMBER_MAX_EXP, n))
                elif f["kind"] == "date" and not _real_date(y): P.append("%s: %s is not a real date written as YYYY-MM-DD, and %s is a date field." % (tag, json.dumps(y), n))
    return P

def _real_date(s):
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s): return False
        datetime.strptime(s, "%Y-%m-%d"); return True
    except ValueError: return False

def validate(infos, tests, unsure, T=None):
    """-> (clean tests, clean unsure, list of plain problems); nothing is saved when there is a problem"""
    errs, out = [], []
    if tests is None: tests = []
    if not isinstance(tests, list) or (not tests and not (isinstance(unsure, list) and unsure)): return None, None, ["Give a list of tests."]   # a call of notes alone is fine
    noted = {str(u.get("card") or "") for u in unsure or [] if isinstance(u, dict) and str(u.get("reason") or u.get("why") or u.get("note") or "").strip()}   # cards the writer could not decide: their tests may fall short of the minimum
    for n, t in enumerate(tests, 1):
        tag = "Test %d" % n
        if not isinstance(t, dict): errs.append(tag + " is not an object."); continue
        nm = t.get("name")
        if isinstance(nm, str) and nm.strip(): tag += " (" + nm.strip() + ")"
        else: errs.append(tag + " needs a name.")
        info = infos.get(t.get("card"))
        if not info: errs.append("%s: there is no written card with the id %s. The ids are: %s." % (tag, json.dumps(t.get("card")), ", ".join(sorted(infos)) or "none")); continue
        if info["kind"] == TOOL:
            c = validate_tool_test(info, t, tag, errs)
            if c is not None: out.append(dict(c, card=info["id"], kind="tool", name=str(nm or "").strip(), why=str(t.get("why") or "").strip()))
            continue
        kind = info["kind"]; ex = t.get("expect"); slots = [s["name"] for s in info["given"]["slots"]]; req = t.get("request")
        if info["given"]["request"] is not None:
            if not isinstance(req, str) or not req.strip(): errs.append("%s: this card is given the request, so the test needs a request." % tag)
        elif req not in (None, ""): errs.append("%s: this card is not given the request, so leave the request out." % tag)
        vals = t.get("values") if t.get("values") is not None else {}
        if not isinstance(vals, dict) or not all(isinstance(v, str) for v in vals.values()): errs.append("%s: values must map slot names to text." % tag)
        else:
            for k in vals:
                if k not in slots: errs.append("%s: the card has no slot called %s. Its slots are: %s." % (tag, k, ", ".join(slots) or "none"))
            for s in info["given"]["slots"]:
                if not s.get("fixed") and s["name"] not in vals: errs.append("%s: give a value for the slot %s (an empty text is fine)." % (tag, s["name"]))
        if not isinstance(ex, dict) or not ex: errs.append("%s: expect must say what a right answer looks like." % tag); continue
        for k, v in ex.items():
            if k not in KEYS[kind]: errs.append("%s: the expect key %s does not fit a card that %s. Allowed: %s." % (tag, k, kind, ", ".join(KEYS[kind]))); continue
            if k == "goes_to":
                labels = [c["label"] for c in info["can_go_to"]]
                if not isinstance(v, str) or v.strip().lower() not in [x.lower() for x in labels]: errs.append("%s: goes_to %s is not one of the places this card can go to: %s." % (tag, json.dumps(v), "; ".join(labels) or "none"))
                elif T is not None and len(set(dest_ids(T, info["id"]).get(v.strip().lower(), []))) > 1: errs.append("%s: two different places this card can go to are both called %s, so a test cannot tell them apart. Leave this test out and add an unsure note." % (tag, json.dumps(v)))
            elif k == "picks_line":
                if not _int(v) or v < 1: errs.append("%s: picks_line must be a whole number of 1 or more." % tag)
            elif k == "max_words":
                if not _int(v) or v < 1: errs.append("%s: max_words must be a whole number of 1 or more." % tag)
            elif k == "max_lines":
                if not _int(v) or v < 1: errs.append("%s: max_lines must be a whole number of 1 or more." % tag)
            elif k in KEYS[FILLS]: errs.extend(field_key_problems(info, k, v, tag))
            elif k == "one_line":
                if not isinstance(v, bool): errs.append("%s: one_line must be true or false." % tag)
            elif k == "not_same_as":
                if v not in slots: errs.append("%s: not_same_as must name a slot of the card (%s)." % (tag, ", ".join(slots) or "none"))
            elif not _strs(v): errs.append("%s: %s must be a list of text." % (tag, k))
        clean_ex = {k: (int(v) if k in ("picks_line", "max_words", "max_lines") and _int(v) else v.strip() if k == "goes_to" and isinstance(v, str) else v) for k, v in ex.items() if k in KEYS[kind]}
        if "goes_to" in clean_ex and T is not None:   # the test is judged by where the wire leads (its id), not by the name it is shown under
            ids = dest_ids(T, info["id"]).get(str(clean_ex["goes_to"]).lower(), [])
            if ids: clean_ex["goes_to_id"] = ids[0]
        out.append({"card": info["id"], "name": str(nm or "").strip(), "why": str(t.get("why") or "").strip(), "request": req or "", "values": vals if isinstance(vals, dict) else {}, "expect": clean_ex})
    per = {}
    seen_in = set()
    for t in out:
        ek = None
        if t.get("kind") != "tool":   # a model card's tests count by distinct input, not by what they expect
            try: ek = (t["card"], effective_key(infos[t["card"]], t))
            except Exception as ex: errs.append("The test %s cannot be prepared as the card would send it: %s" % (json.dumps(t.get("name")), ex)); continue
        if ek is None or ek not in seen_in: per[t["card"]] = per.get(t["card"], 0) + 1
        if ek is not None: seen_in.add(ek)
    for cid, n in per.items():
        if infos[cid]["kind"] == TOOL:
            if n < TOOL_MIN:
                if cid not in noted and not errs: errs.append("The tool step %s has only %d test%s in this call. Every tool step needs at least %d (different cases, not copies). Send the whole list again." % (cid, n, "" if n == 1 else "s", TOOL_MIN))   # a tool step with an unsure note may fall short in this save, as a card the model answers may; validation still finds it short
            elif infos[cid]["samples"] and not any(t.get("sample") for t in out if t["card"] == cid) and not errs:
                errs.append("The tool step %s has samples (%s) but no test uses one. At least one test must set sample. Send the whole list again." % (cid, ", ".join(x["name"] for x in infos[cid]["samples"])))
        elif n < min_tests(infos[cid]) and cid not in noted and not errs: errs.append("The card %s has only %d test%s in this call. Every card needs at least %d (different requests or slot values, not copies and not the same input with another expectation). Send the whole list again." % (cid, n, "" if n == 1 else "s", MIN_TESTS))
    un = []
    for u in unsure or []:
        if isinstance(u, str) and u.strip(): un.append({"card": "", "reason": u.strip()})
        elif isinstance(u, dict) and str(u.get("reason") or u.get("why") or u.get("note") or "").strip():
            c = str(u.get("card") or ""); un.append({"card": c if c in infos else "", "reason": str(u.get("reason") or u.get("why") or u.get("note")).strip()})
        else: errs.append("An unsure note needs a reason.")
    return out, un, errs

SAVED_NOTES = {}   # tests folder -> the cards that got an unsure note in each save that worked (same order as SAVES)
SAVES = {}   # tests folder -> one {card: tests saved} per save that worked, in order: the loop reads what a pass saved from the part after its mark

def save_batch(td, infos, tests, unsure, T=None):
    """-> (summary or None, problems). Replaces the saved tests of each card in the call; other cards keep theirs."""
    clean, un, errs = validate(infos, tests, unsure, T)
    if errs: return None, errs
    cur = load(td); cards = {t["card"] for t in clean}
    gone = {t["id"] for t in cur["tests"] if t["card"] in cards}
    kept = [t for t in cur["tests"] if t["card"] not in cards]; ids = {t["id"] for t in kept}
    now = datetime.now().isoformat(timespec="seconds")
    for t in clean:
        base = slug(t["card"], 24) + "-" + slug(t["name"]); tid = base; k = 1
        while tid in ids: k += 1; tid = "%s-%d" % (base, k)
        ids.add(tid); t["id"] = tid; t["hash"] = infos[t["card"]]["interface_hash"]; t["saved"] = now
    touched = cards | {u["card"] for u in un if u["card"]}
    old = {note_key(u): u for u in cur["unsure"] if isinstance(u, dict)}; seen_n = set(); un2 = []
    for u in un:   # the same card and reason as a note written before stays settled (and stays asked)
        k = note_key(u)
        if k in seen_n: continue
        seen_n.add(k); o = old.get(k)
        if o: u.update({f: o[f] for f in NOTE_FLAGS if f in o})
        un2.append(u)
    un = un2
    cur["unsure"] = [u for u in cur["unsure"] if u.get("card") and u["card"] not in touched] + un
    cur["tests"] = kept + clean
    store(td, cur)
    d = disputes(td)
    if any(i in d for i in gone):
        for i in gone: d.pop(i, None)
        write_json(os.path.join(td, "disputes.json"), d)
    per = {}
    for t in clean: per[t["card"]] = per.get(t["card"], 0) + 1
    SAVES.setdefault(td, []).append(dict(per)); SAVED_NOTES.setdefault(td, []).append({u["card"] for u in un if u["card"]})
    return {"saved": len(clean), "per_card": per, "unsure": len(un)}, []

# ---------- disputes
def raise_dispute(td, tid, why):
    if not any(t["id"] == tid for t in load(td)["tests"]): return None, "No test with id %s." % tid
    if not str(why or "").strip(): return None, "Say why the test is wrong."
    d = disputes(td); old = d.get(tid)
    if old and old.get("status") == "rejected": return None, "The user rejected the dispute of this test. Fix the card instead."
    d[tid] = {"why": str(why).strip(), "at": datetime.now().isoformat(timespec="seconds"), "status": "open"}
    write_json(os.path.join(td, "disputes.json"), d); return d[tid], None

def resolve_dispute(td, tid, action):
    d = disputes(td); x = d.get(tid)
    if not x or x.get("status") != "open": return None, "That test has no open dispute."
    if action == "accept":
        s = load(td); s["tests"] = [t for t in s["tests"] if t["id"] != tid]; store(td, s); x["status"] = "accepted"
    elif action == "reject": x["status"] = "rejected"
    else: return None, "The action is accept or reject."
    write_json(os.path.join(td, "disputes.json"), d); return x, None

def awaiting_writer(td):
    """the open disputes the test writer has not answered yet, for tests that still exist: [(test, dispute)]"""
    dp = disputes(td); return [(t, dp[t["id"]]) for t in load(td)["tests"] if (dp.get(t["id"]) or {}).get("status") == "open" and not dp[t["id"]].get("writer_says")]

def writer_answer(td, tid, action, why, infos=None, replacement=None, T=None):
    """the test writer's answer to a disputed test: withdraw (it agrees the test was wrong: the test leaves the tests and is kept in the records as withdrawn with both reasons; a corrected test for the same case may come with it)
    or keep (the test stays disputed and waits for the user, with the writer's line beside the builder's) -> (record, None) or (None, plain problem). Only the test writer's own route calls this; the builder cannot."""
    why = str(why or "").strip()
    if action not in ("withdraw", "keep"): return None, "The action is withdraw or keep."
    if not why: return None, "Say in one line why."
    d = disputes(td); x = d.get(tid); s = load(td); t = next((t for t in s["tests"] if t["id"] == tid), None)
    if not x or x.get("status") != "open" or not t: return None, "That test has no open dispute."
    now = datetime.now().isoformat(timespec="seconds")
    if action == "keep":
        x["writer_says"] = "keep"; x["writer_why"] = why; x["writer_at"] = now; write_json(os.path.join(td, "disputes.json"), d); return x, None
    new = None
    if replacement is not None:
        if not isinstance(replacement, dict): return None, "The corrected test must be an object, like a test in save_tests."
        info = (infos or {}).get(t["card"])
        if not info: return None, "The card of this test is gone, so a corrected test cannot be saved."
        clean, _, errs = validate({t["card"]: info}, [dict(replacement, card=t["card"])], [{"card": t["card"], "reason": "(a corrected test for a withdrawn one)"}], T)   # the note only lifts the minimum: one test is saved here, the card's other tests stay
        if errs: return None, "Nothing was changed. The corrected test has problems:\n- " + "\n- ".join(errs)
        new = clean[0]; ids = {u["id"] for u in s["tests"]}; ids.discard(tid); base = slug(new["card"], 24) + "-" + slug(new["name"]); nid = base; k = 1
        while nid in ids or nid + "~withdrawn" in d or nid == tid: k += 1; nid = "%s-%d" % (base, k)
        new.update(id=nid, hash=info["interface_hash"], saved=now)
    x = dict(x, status="withdrawn", writer_says="withdraw", writer_why=why, writer_at=now, test={"card": t["card"], "name": t["name"], "expected": expected_text(t["expect"]), "why": t.get("why")}, replaced_by=(new or {}).get("id"))
    d.pop(tid, None); d[tid + "~withdrawn"] = x
    s["tests"] = [u for u in s["tests"] if u["id"] != tid] + ([new] if new else []); store(td, s); write_json(os.path.join(td, "disputes.json"), d)
    return x, None

# ---------- judging an answer
def expected_text(ex):
    p = []
    if ex.get("smoke"): return "a status the card has a wire for; nothing raised; nothing written outside the work folder"
    if "status" in ex: p.append("status " + json.dumps(ex["status"]))
    if "status_any" in ex: p.append("status is one of " + ", ".join(json.dumps(x) for x in ex["status_any"]))
    for k, w in (("gives_includes", "gives %s with"), ("gives_excludes", "gives %s without")):
        for n, v in (ex.get(k) or {}).items(): p.append(w % n + " " + ", ".join(json.dumps(x) for x in ([v] if isinstance(v, str) else v)))
    if ex.get("creates"): p.append("creates " + ", ".join(x.replace("{work}/", "") for x in ex["creates"]))
    for n, v in (ex.get("file_includes") or {}).items(): p.append("%s includes " % n.replace("{work}/", "") + ", ".join(json.dumps(x) for x in ([v] if isinstance(v, str) else v)))
    if ex.get("creates_nothing"): p.append("creates nothing in the work folder")
    if "goes_to" in ex: p.append("goes to " + str(ex["goes_to"]))
    if "picks_line" in ex: p.append("picks line %s" % ex["picks_line"])
    if "max_words" in ex: p.append("at most %s words" % ex["max_words"])
    if ex.get("one_line"): p.append("one line")
    for k, w in (("includes_any", "includes any of"), ("includes_all", "includes all of"), ("excludes", "leaves out")):
        if ex.get(k): p.append(w + ": " + ", ".join(ex[k]))
    if "not_same_as" in ex: p.append("differs from " + str(ex["not_same_as"]))
    if "max_lines" in ex: p.append("at most %s lines" % ex["max_lines"])
    for n, x in (ex.get("field_is") or {}).items(): p.append("%s is %s" % (n, json.dumps(x, ensure_ascii=False)))
    for n, x in (ex.get("field_is_any") or {}).items(): p.append("%s is one of %s" % (n, ", ".join(json.dumps(y, ensure_ascii=False) for y in x)))
    if ex.get("field_empty"): p.append("empty: " + ", ".join(ex["field_empty"]))
    for k, w in (("field_includes", "%s includes"), ("field_excludes", "%s leaves out")):
        for n, x in (ex.get(k) or {}).items(): p.append(w % n + ": " + ", ".join([x] if isinstance(x, str) else x))
    return "; ".join(p)

def judge_fields(card, ex, ans):
    """a card that fills fields: the answer is read the way the engine reads it, then each field is compared with what the test expects -> (passed, reason)"""
    ok, got, why_ = R.fill_fields(card, ans)
    if not ok: return False, "the answer could not be read as the card's fields: " + why_
    kinds = {f["name"]: f["kind"] for f in A.fields_of(card)}; why = []
    def same(n, a, b):
        if kinds.get(n) == "number":
            x, y = R.number_value(a), R.number_value(b)   # exact decimal values: 2, 2.0 and 2.00 are the same, 9007199254740992 and 9007199254740993 are not
            return x is not None and y is not None and x == y
        return a == b.strip()
    for n, x in (ex.get("field_is") or {}).items():
        if not same(n, got.get(n, ""), x): why.append("%s was %s, not %s" % (n, json.dumps(got.get(n, ""), ensure_ascii=False), json.dumps(x, ensure_ascii=False)))
    for n, xs in (ex.get("field_is_any") or {}).items():
        if not any(same(n, got.get(n, ""), x) for x in xs): why.append("%s was %s, not one of %s" % (n, json.dumps(got.get(n, ""), ensure_ascii=False), ", ".join(json.dumps(x, ensure_ascii=False) for x in xs)))
    for n in ex.get("field_empty") or []:
        if got.get(n, ""): why.append("%s was %s, not empty" % (n, json.dumps(got[n], ensure_ascii=False)))
    for n, xs in (ex.get("field_includes") or {}).items():
        miss = [s for s in ([xs] if isinstance(xs, str) else xs) if s.lower() not in got.get(n, "").lower()]
        if miss: why.append("%s is missing: %s" % (n, ", ".join(miss)))
    for n, xs in (ex.get("field_excludes") or {}).items():
        bad = [s for s in ([xs] if isinstance(xs, str) else xs) if s.lower() in got.get(n, "").lower()]
        if bad: why.append("%s contains: %s" % (n, ", ".join(bad)))
    return not why, "; ".join(why)

def judge(T, card, info, test, ans, form_ok, vals):
    """-> (passed, reason). ans is the model's last answer; form_ok is the engine's own form check, after its asking again."""
    ex = test["expect"]
    if not form_ok: return False, "the answer was still in the wrong form after the engine asked again: " + json.dumps(ans[:80], ensure_ascii=False)
    if info["kind"] == STEP:
        nxt = [n for n in card.get("next") or [] if n]; wire = nxt[A.L.index(ans)]; got = wire_label(T, wire)
        if ex.get("goes_to_id"): ok = wire.get("to") == ex["goes_to_id"]   # by destination id: two places with one name are not mixed up
        else: ok = got.strip().lower() == str(ex["goes_to"]).strip().lower()
        return ok, "" if ok else "it went to %s, not %s" % (got, ex["goes_to"])
    if info["kind"] == LINE:
        ok = int(ans) == int(ex["picks_line"]); return ok, "" if ok else "it picked line %s, not line %s" % (ans, ex["picks_line"])
    if info["kind"] == FILLS: return judge_fields(card, ex, ans)
    why = []; low = ans.lower()
    if "max_words" in ex and len(ans.split()) > ex["max_words"]: why.append("it has %d words and the most is %s" % (len(ans.split()), ex["max_words"]))
    if "max_lines" in ex and len(ans.strip().split("\n")) > ex["max_lines"]: why.append("it has %d lines and the most is %s" % (len(ans.strip().split("\n")), ex["max_lines"]))
    if ex.get("one_line") and ("\n" in ans.strip() or not ans.strip()): why.append("it is not one line")
    if ex.get("includes_any") and not any(s.lower() in low for s in ex["includes_any"]): why.append("it has none of: " + ", ".join(ex["includes_any"]))
    if ex.get("includes_all"):
        miss = [s for s in ex["includes_all"] if s.lower() not in low]
        if miss: why.append("it is missing: " + ", ".join(miss))
    if ex.get("excludes"):
        bad = [s for s in ex["excludes"] if s.lower() in low]
        if bad: why.append("it contains: " + ", ".join(bad))
    if "not_same_as" in ex and ans.strip().lower() == (vals.get(ex["not_same_as"]) or "").strip().lower(): why.append("it is the same as the slot " + ex["not_same_as"])
    return not why, "; ".join(why)

# ---------- results and the combined view
def result_order(name):
    """sort key of a results file name: its time, then its number (a second round saved in the same second is <time>-2.json, and -10 comes after -9). Plain name order put <time>-2.json BEFORE <time>.json, so a quick second round showed the first round's results (and a pruning could remove the newest)."""
    m = re.match(r"^(\d{8}-\d{6})(?:-(\d+))?\.json$", name)
    return (m.group(1), int(m.group(2) or 1)) if m else (name, 0)

def save_result(td, results, totals):
    t = datetime.now().strftime("%Y%m%d-%H%M%S"); p = os.path.join(td, "results", t + ".json"); n = 1
    while os.path.exists(p): n += 1; p = os.path.join(td, "results", "%s-%d.json" % (t, n))
    write_json(p, {"t": datetime.now().isoformat(timespec="seconds"), "totals": totals, "results": results})
    try:
        names = sorted((x for x in os.listdir(os.path.join(td, "results")) if x.endswith(".json")), key=result_order)
        for x in names[:-KEEP_RESULTS]: os.remove(os.path.join(td, "results", x))
    except Exception: pass
    return os.path.basename(p)

def latest_by_id(td):
    """each test's newest result row (a run of only some cards does not hide the older results of the others), and the newest run's time"""
    out, first = {}, None
    try: names = sorted((x for x in os.listdir(os.path.join(td, "results")) if x.endswith(".json")), key=result_order, reverse=True)[:12]
    except Exception: names = []
    for x in names:
        d = read_json(os.path.join(td, "results", x), {}) or {}
        first = first or d.get("t")
        for r in d.get("results") or []:
            if r.get("id") and r["id"] not in out: out[r["id"]] = dict(r, at=d.get("t"))
    return out, first

def view(td, T, cfg=None, jd=None, tool_names=None):
    """every test with its newest result. jd (the job folder) and tool_names (the functions in tools.py) switch on the tool steps: their saved tests and one smoke test per tool made by the program."""
    saved = load(td); llm = {i["id"]: i for i in targets(T, saved)}; tool = {i["id"]: i for i in (tool_targets(T, saved, tool_names) if jd else [])}
    infos = dict(llm, **tool, **(ready_infos(T) if jd else {})); res, last = latest_by_id(td); dp = disputes(td); rows = []
    mt = model_text(cfg if cfg is not None else R.load_settings()); impls = {}
    tests = list(saved["tests"]) + ([smoke_test(b) for b in tool_cards(T, tool_names) + ready_cards(T)] if jd else [])
    for t in tests:
        is_tool = t.get("kind") == "tool"; smoke = bool(t.get("smoke"))
        info = infos.get(t["card"]); stale = info is None or (not smoke and info["interface_hash"] != t.get("hash")); r = res.get(t["id"]) or {}; d = dp.get(t["id"]); stale_why = None
        if not stale and not is_tool and not smoke:   # a current test whose values can no longer be prepared is left out of coverage, so its row reads as out of date too
            try: effective_key(info, t)
            except Exception: stale = True; stale_why = "This test's input no longer fits the card, so it is out of date; the test is written again on the next validation."
        card = A.block_by(T, t["card"])
        # a result only counts while the test, the card as built, the tool file and the model settings are what they were when it ran
        if card is not None and t["card"] not in impls: impls[t["card"]] = tool_impl_text(card, jd) if (is_tool and jd) else impl_text(T, card)
        if is_tool: old = bool(r) and not stale and (card is None or r.get("fp") != tool_fingerprint(card, t, jd, impl=impls[t["card"]]))
        else: old = bool(r) and not stale and (card is None or r.get("fp") != fingerprint(T, card, t, impl=impls[t["card"]], model=mt))
        outcome = r.get("outcome") if r and not stale and not old else None
        noran = r.get("reason") if outcome == "noran" else None   # the test could not be run (a problem with the program or the computer): it reads as not run yet, never as a failure
        if noran is not None: outcome = None
        status = "stale" if stale else "disputed" if (d and d.get("status") == "open") else (outcome or "not run")
        rows.append({"id": t["id"], "card": t["card"], "card_name": info["name"] if info else t["card"], "name": t["name"], "why": t.get("why"), "request": t.get("request"), "values": (t.get("slots") if is_tool else t.get("values")),
                     "kind": "tool" if is_tool else "model", "sample": t.get("sample"), "made_by": "program" if smoke else "test writer",
                     "sample_note": next((x["note"] for x in card_samples(card or {}) if x["name"] == t.get("sample")), "") if (is_tool and t.get("sample")) else "",
                     "expect": t["expect"], "expected": expected_text(t["expect"]), "status": status, "outcome": outcome, "answer": r.get("answer") if outcome else None, "reason": r.get("reason") if outcome else None,
                     "did_not_run": noran, "in": r.get("in"), "out": r.get("out"), "seconds": r.get("seconds"), "at": r.get("at"), "dispute": d, "result_outdated": old, "gap": r.get("gap") if outcome else None, "stale_why": stale_why})
    tot = {"tests": len(rows)}
    for s in ("pass", "fail", "error", "stale", "disputed", "not run"): tot[s.replace(" ", "_")] = sum(1 for r in rows if r["status"] == s)
    names = {i["id"]: i["name"] for i in infos.values()}
    notes = [dict(u, id=note_id(u), card_name=(names.get(u.get("card")) or (A.block_by(T, u.get("card") or "") or {}).get("label") or ("a card that is gone" if u.get("card") else "")), settled=bool(u.get("settled")))
             for u in saved["unsure"] if isinstance(u, dict)]
    out = {"tests": rows, "unsure": notes, "totals": tot, "last_run": last, "needs_tests": [i["id"] for i in infos.values() if i["needs_tests"]],
            "cards": [{"id": i["id"], "name": i["name"], "min_tests": i["min_tests"]} for i in llm.values()],
            "tool_cards": [{"id": i["id"], "name": i["name"], "samples": len(i["samples"]), "uses_sample": i["uses_sample"]} for i in tool.values()],
            "tests_now": {i["id"]: i["tests_now"] for i in infos.values()}}
    out["withdrawn"] = [{"id": k, "name": (x.get("test") or {}).get("name"), "card_name": names.get((x.get("test") or {}).get("card")) or (x.get("test") or {}).get("card"), "expected": (x.get("test") or {}).get("expected"), "builder_why": x.get("why"), "writer_why": x.get("writer_why"), "at": x.get("writer_at"), "replaced_by": x.get("replaced_by")}
                        for k, x in dp.items() if isinstance(x, dict) and x.get("status") == "withdrawn"]   # tests the test writer took back after the builder disputed them: kept so the user can see what was removed and why
    if jd and ready_cards(T): out["ready_cards"] = [{"id": b["id"], "name": b["label"], "step": tool_name_of(b), "covered": READY_COVER} for b in ready_cards(T)]
    return out

def plural(n, one, many): return "%d %s" % (n, one if n == 1 else many)

def unwritten(T, tool_names):
    """the names of the cards that would run but cannot: a model card with no instruction, a tool step whose function is not in tools.py"""
    out = []
    for b in T["blocks"]:
        k = R.card_kind(b)
        if k in ("pick", "write") and not A.is_written(b): out.append(b.get("label") or b["id"])
        elif k == "tool" and not (tool_name_of(b) and (tool_name_of(b) in (tool_names or ()) or ST.known(tool_name_of(b)))): out.append(b.get("label") or b["id"])
    return out

def validity(td, T, cfg=None, jd=None, tool_names=None, problems=None):
    """is the job validated? Only when every card the local model answers has at least MIN_TESTS current tests, every tool step has its smoke test and at least TOOL_MIN current tests from the test writer
    (one of them using a sample when it has samples), every one of them has a result that is still current, none fails and no dispute waits for the user.
    A tool step with no samples is tested on its error paths only: the job is then 'validated with gaps', never plain 'validated'.
    -> {state: validated | validated_gaps | not_validated | stale | nothing_to_test, label, reasons, counts, gaps}"""
    v = view(td, T, cfg, jd, tool_names); cards = v["cards"]; tcards = v["tool_cards"]
    unw = unwritten(T, tool_names) if jd else []
    ready = ready_cards(T) if jd else []
    if not cards and not tcards and not unw and not ready: return {"state": "nothing_to_test", "label": "Nothing to validate yet: no card for the local model is written and no tool step is written.", "reasons": [], "counts": {"cards": 0, "tests": 0}, "gaps": []}
    names = {c["id"]: c["name"] for c in cards}; now = v["tests_now"]
    need = {c["id"]: c.get("min_tests", MIN_TESTS) for c in cards}
    none = [names[c] + (" (its input cannot change, so one test is enough)" if need[c] == 1 else "") for c in names if now.get(c, 0) == 0]; few = [names[c] for c in names if 0 < now.get(c, 0) < need[c]]
    t_none = [c["name"] for c in tcards if now.get(c["id"], 0) == 0]; t_few = [c["name"] for c in tcards if 0 < now.get(c["id"], 0) < TOOL_MIN]
    t_nosample = [c["name"] for c in tcards if c["samples"] and not c["uses_sample"] and now.get(c["id"], 0) >= TOOL_MIN]
    gaps = [c["name"] for c in tcards if not c["samples"]]
    gap_rows = [r for r in v["tests"] if r.get("gap") and r["status"] == "pass"]
    ungranted = sorted({r["card_name"] for r in gap_rows})
    cur = [r for r in v["tests"] if r["status"] != "stale"]
    notrun = [r for r in cur if r["status"] == "not run"]; outdated = [r for r in notrun if r.get("result_outdated")]
    fails = [r for r in cur if r["status"] in ("fail", "error")]; disp = [r for r in cur if r["status"] == "disputed"]
    hard, soft = [], []
    if problems: hard.append(("structure", "the job check finds %s" % plural(len(problems), "problem", "problems"), list(problems)))
    if unw: hard.append(("unwritten", "%s not written yet (no instruction, or no tool function)" % plural(len(unw), "card is", "cards are"), unw))
    un_open = [u for u in v["unsure"] if not u.get("settled")]; un_settled = [u for u in v["unsure"] if u.get("settled")]
    if un_open: hard.append(("unsure", "%s the test writer could not decide: see the Tests tab" % plural(len(un_open), "case", "cases"), [((u.get("card_name") + ": ") if u.get("card_name") else "") + str(u.get("reason"))[:120] for u in un_open]))
    if none: hard.append(("no_tests", "%s %s no tests" % (plural(len(none), "card", "cards"), "has" if len(none) == 1 else "have"), none))
    if few: hard.append(("too_few", "%s %s fewer than %d tests" % (plural(len(few), "card", "cards"), "has" if len(few) == 1 else "have", MIN_TESTS), few))
    if t_none: hard.append(("tool_no_tests", "%s %s no tests from the test writer" % (plural(len(t_none), "tool step", "tool steps"), "has" if len(t_none) == 1 else "have"), t_none))
    if t_few: hard.append(("tool_too_few", "%s %s fewer than %d tests from the test writer" % (plural(len(t_few), "tool step", "tool steps"), "has" if len(t_few) == 1 else "have", TOOL_MIN), t_few))
    if t_nosample: hard.append(("tool_no_sample_test", "%s %s samples but no test uses one" % (plural(len(t_nosample), "tool step", "tool steps"), "has" if len(t_nosample) == 1 else "have"), t_nosample))
    if fails: hard.append(("failing", "%s fail" % plural(len(fails), "test", "tests"), [r["name"] for r in fails]))
    if disp: hard.append(("disputed", "%s disputed and waiting for you" % plural(len(disp), "test is", "tests are"), [r["name"] for r in disp]))
    if notrun and not outdated:
        cant = [r for r in notrun if r.get("did_not_run")]
        hard.append(("not_run", "%s not run yet%s" % (plural(len(notrun), "test", "tests"), (" (%d could not be run: a problem with the program or the computer, not with the cards)" % len(cant)) if cant else ""), [r["name"] for r in notrun]))
    if outdated: soft.append(("outdated", "cards, tools or settings changed since the last run (%s need a new run)" % plural(len(outdated), "test", "tests"), [r["name"] for r in outdated]))
    if v["totals"]["stale"]: soft.append(("stale_tests", "%s were written for an older wording of a card" % plural(v["totals"]["stale"], "test", "tests"), []))
    counts = {"cards": len(cards), "tool_steps": len(tcards), "tests": len(cur), "pass": sum(1 for r in cur if r["status"] == "pass")}
    if ready: counts["ready_steps"] = len(ready)
    reasons = [{"key": k, "text": t, "items": it[:20]} for k, t, it in hard + soft]
    where = plural(len(cards), "card", "cards") + (" and " + plural(len(tcards), "tool step", "tool steps") if tcards else "") if cards else plural(len(tcards), "tool step", "tool steps")
    if ready: where = ((where + " and ") if (cards or tcards) else "") + plural(len(ready), "ready-made step", "ready-made steps") + " (tested with the program)"
    if not hard and not soft:
        if gaps or ungranted or un_settled:
            rs = []
            if gaps: rs.append({"key": "no_samples", "text": "%s %s no samples, so %s tested on %s error paths only" % (plural(len(gaps), "tool step", "tool steps"), "has" if len(gaps) == 1 else "have", "it is" if len(gaps) == 1 else "they are", "its" if len(gaps) == 1 else "their"), "items": gaps[:20]})
            if ungranted: rs.append({"key": "needs_grant", "text": "not exercised: needs a grant (%s raised an uncaught block for the network or a program in its test)" % plural(len(ungranted), "tool step", "tool steps"), "items": ungranted[:20]})
            names = gaps + [x for x in ungranted if x not in gaps]
            if un_settled:
                items = [((u.get("card_name") + ": ") if u.get("card_name") else "") + str(u.get("reason"))[:100] for u in un_settled]
                rs.append({"key": "left_untested", "text": "left untested by you: " + "; ".join(items[:3]) + (" (and %d more)" % (len(items) - 3) if len(items) > 3 else ""), "items": items[:20]})
            allgaps = names + [("left untested by you: " + x) for x in (rs[-1]["items"] if un_settled else [])]
            return {"state": "validated_gaps", "label": "Validated with gaps: %s%s. %s passed on %s." % ("; ".join(r["text"] for r in rs), (" (%s)" % (", ".join(names[:6]) + ("..." if len(names) > 6 else ""))) if names else "", plural(counts["pass"], "test", "tests"), where),
                    "reasons": rs, "counts": counts, "gaps": allgaps}
        return {"state": "validated", "label": "Validated: %s passed on %s." % (plural(counts["pass"], "test", "tests"), where), "reasons": [], "counts": counts, "gaps": []}
    if not hard: return {"state": "stale", "label": "Stale: " + "; ".join(t for _, t, _ in soft) + ".", "reasons": reasons, "counts": counts, "gaps": gaps}
    return {"state": "not_validated", "label": "Not validated: " + "; ".join(t for _, t, _ in hard + soft) + ".", "reasons": reasons, "counts": counts, "gaps": gaps}

def marks(td, T, jd=None, tool_names=None):
    """per card: {total, pass, ran} for the little mark on the canvas"""
    v = view(td, T, None, jd, tool_names); out = {}
    for r in v["tests"]:
        if r["status"] == "stale": continue
        m = out.setdefault(r["card"], {"total": 0, "pass": 0, "ran": False})
        m["total"] += 1
        eff = r["outcome"] if r["status"] == "disputed" else r["status"]
        if eff in ("pass", "fail", "error"): m["ran"] = True
        if eff == "pass": m["pass"] += 1
    return out

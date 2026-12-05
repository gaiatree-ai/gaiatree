# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree dashboard server (version 2). Python standard library only. Knows no job: every job is a folder in the jobs directory.
# usage: python server.py --jobs <jobs dir> [--port 8940]
#   a job is a subfolder of the jobs dir that has a tree.json (plus tools.py, runs\ and history\)
# old form, one job: python server.py --tree <tree.json> --tools <job tools dir> --runs <runs dir> [--port 8940]
import argparse, ast, hmac, json, math, os, re, secrets, shutil, subprocess, sys, threading, time, urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PRODUCT = "GaiaTree"  # the product name lives here only
HERE = os.path.dirname(os.path.abspath(__file__))
POC = os.path.dirname(HERE)
sys.path.insert(0, POC)
sys.path.insert(0, HERE)
import runner as R          # card_kind and load_settings only; importing it runs nothing
import assemble as A
import llm as LLM          # the one place that talks to the local model server
import treeutil as TU
import testkit as TK
import samplekit as SK
import steps as ST
import browser as BR
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

ARGS = None
TOKEN = secrets.token_urlsafe(32)   # new at every start: the page gets it from the page request itself, the Claude tools get it in their MCP config (see claude_cmd_base)
def handed_token(t):
    """the token gaiatree.py serve made for this start (in GAIATREE_SERVER_TOKEN, taken out of this process's environment at once so no child inherits it), when it is a long url-safe text; else None"""
    return t if isinstance(t, str) and re.fullmatch(r"[A-Za-z0-9_-]{32,200}", t) else None
TOKEN = handed_token(os.environ.pop("GAIATREE_SERVER_TOKEN", None)) or TOKEN
TEST_GRANTS = {}   # a test writer's token -> the job it was made for. One token per pass: made when the pass starts, removed when it ends. Accepted only for the routes the test writer's tools use (TEST_ROUTES), on that job
TEST_ROUTES = {("GET", "info"), ("GET", "tests/targets"), ("GET", "samples/read"), ("POST", "tests/save"), ("POST", "tests/dispute/answer")}
DISPUTE_REVIEW = {}   # job id -> the ids of the disputed tests the test writer may answer right now (set only while the loop's dispute stage runs); nothing else can withdraw a test
TOKEN_HEADER = "X-GaiaTree-Token"
CLIENT_HEADER = "X-GaiaTree-Client"   # "claude-tools" on the requests the MCP tools make; the page sends nothing
MAX_BODY = 8 * 1024 * 1024
PROCS = {}                  # (job id, run id) -> subprocess
CLAUDE = {}                 # job id -> {turn, proc, working, stopped}: the newest Claude pass of that job
LOOPS = {}                  # job id -> the live state of the test-and-fix loop (see validate_loop)
TESTRUN = {}                # job id -> progress of a tests-only run (no Claude)
LOCK = threading.RLock()
MEASURING = {}              # job id -> True while a measuring pass of that job is counting (no run, Claude pass or test run starts meanwhile)
RUN_ID = re.compile(r"^\d{8}-\d{6}(-\d+)?$")
JOB_ID = re.compile(r"^[A-Za-z0-9._-]+$")
KEEP_HISTORY = 20
KEEP_RUNS = 100            # runs kept per job (the oldest finished ones go first; a run that is going or waits at a gate is never removed)
KEEP_TEST_RUNS = 40        # single-card test runs kept per job, counted apart from the user's runs
KEEP_TURNS = 40            # Claude turn files kept per job and per folder
KEEP_PASSES = 1000         # rows of passes.jsonl kept
LOG_CAP = 2 * 1024 * 1024  # a runner log or a turn file stops growing here (a pass's final result line is always kept)

class Job:
    def __init__(self, jid, tree, tools, runs, history):
        self.id, self.tree, self.tools, self.runs, self.history = jid, tree, tools, runs, history

def list_jobs():
    """the jobs: every subfolder of the jobs dir that has a tree.json (the old one-job form gives one job)"""
    if ARGS.jobs is None:
        return [Job("default", ARGS.tree, ARGS.tools, ARGS.runs, os.path.join(os.path.dirname(ARGS.tree), "history"))]
    out = []
    try:
        for name in sorted(os.listdir(ARGS.jobs)):
            d = os.path.join(ARGS.jobs, name)
            if JOB_ID.match(name) and os.path.isfile(os.path.join(d, "tree.json")) and job_folder_ok(name, d):
                out.append(Job(name, os.path.join(d, "tree.json"), d, os.path.join(d, "runs"), os.path.join(d, "history")))
    except Exception: pass
    return out

def job_folder_ok(name, d):
    """a job folder must be a real folder inside the jobs folder: a junction or symlink (to anywhere), or a folder inside it that points outside, is refused"""
    try:
        jobs = os.path.normcase(os.path.realpath(ARGS.jobs))
        if os.path.normcase(os.path.realpath(d)) != os.path.join(jobs, os.path.normcase(name)): return False
        for sub in ("runs", "history", "claude", "tests", "samples", "tools.py", "tree.json", "job.json"):
            f = os.path.join(d, sub)
            if os.path.lexists(f) and os.path.normcase(os.path.realpath(f)) != os.path.join(jobs, os.path.normcase(name), os.path.normcase(sub)): return False
        return True
    except Exception: return False

def get_job(jid):
    if not jid or not JOB_ID.match(jid): return None
    return next((j for j in list_jobs() if j.id == jid), None)

def default_job():
    js = list_jobs()
    return js[0] if js else None

def tree_rev(T):
    r = T.get("rev") if isinstance(T, dict) else None
    return r if isinstance(r, int) and not isinstance(r, bool) and r >= 0 else 0

def load_tree(j):
    with open(j.tree, encoding="utf-8") as f: T = json.load(f)
    if not isinstance(T.get("blocks"), list): T["blocks"] = []
    T.setdefault("start", "")
    T["rev"] = tree_rev(T)   # the revision counter: every save adds one; a save made from an older revision is refused
    return T

def write_json_atomic(path, obj): TU.atomic_write_json(path, obj)

def tool_list(j):
    """the functions in the job's tools file, read as text (the file is never run or imported here): [{name, does}]"""
    try:
        t = ast.parse(open(os.path.join(j.tools, "tools.py"), encoding="utf-8").read())
        out = []
        for n in t.body:
            # a tool is a function that takes the card's slots; helpers in the same file are not listed
            if isinstance(n, ast.FunctionDef) and not n.name.startswith("_") and [a.arg for a in n.args.args] == ["slots"]:
                doc = (ast.get_docstring(n) or "").strip().split("\n")[0]
                out.append({"name": n.name, "does": doc})
        return out
    except Exception: return []

def run_dir(j, rid): return os.path.join(j.runs, rid)
def read_json(path, default=None):
    try: return json.load(open(path, encoding="utf-8"))
    except Exception: return default
def read_events(j, rid):
    out = []
    try:
        for line in open(os.path.join(run_dir(j, rid), "events.jsonl"), encoding="utf-8"):
            line = line.strip()
            if line:
                try: out.append(json.loads(line))
                except Exception: pass
    except Exception: pass
    return out
def alive(j, rid):
    p = PROCS.get((j.id, rid))
    return bool(p and p.poll() is None)
def any_alive():
    return any(p.poll() is None for p in list(PROCS.values()))
def job_alive(j):
    return any(p.poll() is None for (jid, _), p in list(PROCS.items()) if jid == j.id)
def active_run():
    for (jid, rid), p in list(PROCS.items()):
        if p.poll() is None: return {"job": jid, "run": rid}
    return None

def status_of(j, rid, meta, events):
    if meta.get("kind") == "single": return "single test"
    if alive(j, rid): return "running"
    if meta.get("stopped"): return "stopped"
    if not events: return "no steps"
    last = events[-1]
    if last["kind"] == "gate" and last["result"] == "waiting": return "waiting"
    if last["kind"] == "stop":
        if last["result"] == "finished": return "finished"
        return "error" if (last.get("note") or "").startswith("error") else "stopped, asks you"
    return "ended"

def llm_calls(events): return [e for e in events if e.get("llm")]

def real_child(parent, name):
    """True when parent\name is a real entry of parent: not a link, a junction or a folder that points somewhere else (checked on the resolved path, so every component counts)"""
    try: return os.path.normcase(os.path.realpath(os.path.join(parent, name))) == os.path.join(os.path.normcase(os.path.realpath(parent)), os.path.normcase(name))
    except Exception: return False

def run_dir_ok(j, rid):
    """a run folder that exists, is a real folder of this job's runs folder, and whose run record files are real files (not links to other places)"""
    d = run_dir(j, rid)
    if not (RUN_ID.match(rid or "") and os.path.isdir(d) and real_child(j.runs, rid)): return False
    return all(real_child(d, n) for n in ("events.jsonl", "state.json", "meta.json", "rev", "ledger.jsonl", "runner.log") if os.path.lexists(os.path.join(d, n)))

def list_run_ids(j):
    try: return sorted([d for d in os.listdir(j.runs) if RUN_ID.match(d) and run_dir_ok(j, d)], reverse=True)
    except Exception: return []

def new_run(j, meta):
    os.makedirs(j.runs, exist_ok=True)
    base = datetime.now().strftime("%Y%m%d-%H%M%S"); rid = base; n = 1
    while os.path.exists(run_dir(j, rid)): n += 1; rid = "%s-%d" % (base, n)
    os.makedirs(run_dir(j, rid))
    meta = dict(meta, id=rid, started=datetime.now().isoformat(timespec="seconds"))
    write_json_atomic(os.path.join(run_dir(j, rid), "meta.json"), meta)
    trim_runs(j, rid)
    return rid, meta

def trim_runs(j, keep_id):
    """keeps the newest KEEP_RUNS runs and the newest KEEP_TEST_RUNS single-card test runs; never the one just made, one that is going, or one waiting at a gate"""
    ids = list_run_ids(j); real = []; tests = []
    for rid in ids:   # single-card test runs are counted apart, so a round of tests never pushes out the user's own runs
        try: kind = read_json(os.path.join(run_dir(j, rid), "meta.json")).get("kind")
        except Exception: kind = None
        (tests if kind == "single" else real).append(rid)
    for rid in real[KEEP_RUNS:] + tests[KEEP_TEST_RUNS:]:
        if rid == keep_id or alive(j, rid): continue
        ev = read_events(j, rid)
        if ev and ev[-1].get("kind") == "gate" and ev[-1].get("result") == "waiting": continue
        try: shutil.rmtree(run_dir(j, rid))
        except Exception: continue
        PROCS.pop((j.id, rid), None)

# ---------- who owns a process: on Windows every child (runner, Claude pass) gets its own Job Object that kills the whole tree when it is closed.
# Stop closes it, and so does the server's own exit (even a crash), so a tool's child processes never outlive their run.
_OWNED = {}      # pid -> (process, job handle or None)
_OWN_LOCK = threading.Lock(); _SPAWN_LOCK = threading.Lock()   # several threads start and end processes at once (tool tests run 4 at a time)
def _win_job(p):
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.CreateJobObjectW.restype = wintypes.HANDLE; k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        class BASIC(ctypes.Structure): _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                                                     ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]
        class IOC(ctypes.Structure): _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]
        class EXT(ctypes.Structure): _fields_ = [("Basic", BASIC), ("Io", IOC), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
        h = k.CreateJobObjectW(None, None)
        if not h: return None
        info = EXT(); info.Basic.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)) or not k.AssignProcessToJobObject(h, wintypes.HANDLE(int(p._handle))):
            k.CloseHandle(h); return None
        return h
    except Exception: return None

def _close_job(h):
    """closing the handle ends every process still in the job"""
    try:
        import ctypes
        k = ctypes.windll.kernel32; k.TerminateJobObject(ctypes.c_void_p(int(h)), 1); k.CloseHandle(ctypes.c_void_p(int(h)))
    except Exception: pass

def _resume(p):
    """lets a process that was created suspended run: NtResumeProcess on its handle"""
    import ctypes
    from ctypes import wintypes
    nt = ctypes.windll.ntdll; nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
    return nt.NtResumeProcess(wintypes.HANDLE(int(p._handle))) == 0

def spawn(cmd, **kw):
    """Popen, with the child (and everything it starts) owned by this server. On Windows the child is made suspended, put in its Job Object and only then let run;
    when ownership cannot be established the child is killed and the launch fails (OSError)."""
    reap()
    with _SPAWN_LOCK:   # one process is started, put in its job and let run at a time: Windows handles that are inherited or closed by a start in another thread must not be touched halfway
        if os.name != "nt":
            kw.setdefault("start_new_session", True)
            p = subprocess.Popen(cmd, **kw)
            with _OWN_LOCK: _OWNED[p.pid] = (p, None)
            return p
        kw["creationflags"] = kw.get("creationflags", 0) | 0x4   # CREATE_SUSPENDED
        p = subprocess.Popen(cmd, **kw)
        h = _win_job(p)
        if not h or not _safe(_resume, p):
            try: p.kill()
            except Exception: pass
            if h: _close_job(h)
            raise OSError("the program could not put the new process under its control, so the process was stopped and not started")
        with _OWN_LOCK: _OWNED[p.pid] = (p, h)
        return p

def _safe(f, *a):
    try: return f(*a)
    except Exception: return False

def reap():
    """a process that has ended may have left children behind: end them"""
    with _OWN_LOCK: items = list(_OWNED.items())
    for pid, (p, h) in items:
        if p.poll() is not None:
            with _OWN_LOCK: mine = _OWNED.pop(pid, None)   # only the thread that takes the entry out closes its job: a second close of the same handle number would close a handle that now belongs to something else
            if mine and mine[1]: _close_job(mine[1])

def kill_tree(p, wait=8):
    """ends a process and every process it started, and waits until it is gone"""
    if not p: return
    with _OWN_LOCK: h = _OWNED.pop(p.pid, (None, None))[1]
    if os.name == "nt":
        if p.poll() is None: subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
        if h: _close_job(h)
    elif p.poll() is None:
        try:
            import signal
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except Exception: p.kill()
    try: p.wait(timeout=wait)
    except Exception: pass

def kill_all():
    """the server is going away: nothing it started stays behind"""
    with _OWN_LOCK: items = list(_OWNED.items())
    for pid, (p, h) in items: kill_tree(p, 3)

def launch(j, rid, extra):
    d = run_dir(j, rid)
    cmd = [sys.executable, os.path.join(POC, "runner.py"), j.tree, j.tools] + extra + ["--events", os.path.join(d, "events.jsonl")]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    rl = os.path.join(d, "runner.log")
    try:
        if os.path.getsize(rl) > LOG_CAP: os.replace(rl, rl + ".old")   # one old log is kept; a run that is resumed many times does not grow one file forever
    except OSError: pass
    log = open(rl, "a", encoding="utf-8")
    try: PROCS[(j.id, rid)] = spawn(cmd, stdout=log, stderr=log, cwd=POC, env=env, creationflags=0x08000000 if os.name == "nt" else 0)
    except OSError as ex:   # the launch failed: the run says so, it does not look busy or empty
        R.append_line(os.path.join(d, "events.jsonl"), {"t": datetime.now().isoformat(timespec="seconds"), "card": None, "label": "", "kind": "stop", "result": "stop and ask you", "next": None, "note": "error: could not start: %s" % ex})
        return False
    finally: log.close()   # the child has its own copy of the handle
    try: TU.atomic_write_text(os.path.join(d, "pid.txt"), str(PROCS[(j.id, rid)].pid))   # so a restarted dashboard can tell whether the runner is still going
    except Exception: pass

# ---------- API pieces
def last_values(j, T):
    """for each LLM card, the slot values sent the last time it ran (read back from the saved user text)"""
    out = {}; slots = {b["id"]: [s["name"] for s in A.sent_slots(b)] for b in T["blocks"] if R.card_kind(b) in ("pick", "write")}
    for rid in list_run_ids(j):
        if (read_json(os.path.join(run_dir(j, rid), "meta.json"), {}) or {}).get("test"): continue   # a test's made-up input is not the last real input
        for e in reversed(read_events(j, rid)):
            l = e.get("llm")
            if not l or e.get("card") not in slots or e["card"] in out: continue
            text = l.get("sent_user") or ""; pos = []
            for n in slots[e["card"]]:
                m = re.search("(?:^|\n\n)" + re.escape(n) + ":\n", text)
                if m: pos.append((m.start(), m.end(), n))
            pos.sort(); vals = {}
            for i, (st, en, n) in enumerate(pos): vals[n] = text[en:(pos[i + 1][0] if i + 1 < len(pos) else len(text))]
            out[e["card"]] = vals
    return out

def last_real(j):
    """newest real token counts per card, read from the log book (every model call in every run and single test)"""
    best = {}
    for rid in list_run_ids(j):
        for e in read_events(j, rid):
            l = e.get("llm")
            if not l or not e.get("card"): continue
            key = (e.get("t") or "", rid)
            if e["card"] not in best or key > best[e["card"]][0]:
                best[e["card"]] = (key, {"in": l.get("in"), "out": l.get("out"), "seconds": l.get("seconds"), "run": rid, "t": e.get("t"), "window": l.get("window")})
    return {c: v[1] for c, v in best.items()}

def card_report(T, b, T_tools, win, last, use=None):
    """use: the settings in use; counts measured for another model show as estimates"""
    kind = R.card_kind(b)
    c = {"id": b["id"], "label": b["label"], "kind": kind}
    if kind in ("pick", "write"):
        c["model_call"] = True; c["written"] = A.is_written(b)
        if c["written"]:
            rep = A.size_report(T, b, use)
            c.update(rep)
            c["system"] = A.system_text(T, b); c["user"] = A.user_text(T, b)
            c["percent"] = round(100.0 * rep["total"] / win, 1) if win else None
        l = last.get(b["id"])
        c["last"] = l
        c["real_percent"] = round(100.0 * ((l.get("in") or 0) + (l.get("out") or 0)) / win, 1) if (l and win) else None
    else:
        c["model_call"] = False; c["note"] = "no model call"
        if kind == "tool": c["written"] = bool((b.get("tool") or {}).get("name") in T_tools or ST.known((b.get("tool") or {}).get("name"))); c.update({"ready": ST.describe(b)} if ST.is_ready(b) else {})
        else: c["written"] = True
    return c

def api_cards(j):
    T = load_tree(j); s = R.load_settings(); win = int(s.get("window") or 0)
    tools = tool_list(j); names = {t["name"] for t in tools}; last = last_real(j)
    mk = TK.marks(tests_dir(j), T, job_dir(j), names); cards = [card_report(T, b, names, win, last, s) for b in T["blocks"]]
    for c in cards:
        if (c.get("model_call") or c.get("kind") == "tool") and c.get("written"): c["tests"] = mk.get(c["id"]) or {"total": 0, "pass": 0, "ran": False}
        if c.get("kind") == "tool": c["samples"] = len(TK.card_samples(A.block_by(T, c["id"])))
    return {"window": win, "loaded_window": LLM.loaded_window(s, timeout=1), "model": s.get("model"), "tools": tools, "ready_steps": ST.catalog(), "last_values": last_values(j, T), "cards": cards}

def run_view(j, rid):
    meta = read_json(os.path.join(run_dir(j, rid), "meta.json"))
    if meta is None: return None
    ev = read_events(j, rid); st = status_of(j, rid, meta, ev)
    waiting = None
    if st == "waiting":
        last = ev[-1]; g = next((e for e in reversed(ev) if e.get("kind") == "gate" and e.get("result") == "waiting" and e.get("buttons") is not None and not str(e.get("note") or "").startswith("answer refused")), last)
        note = str(last.get("note") or ""); st_ = read_json(os.path.join(run_dir(j, rid), "state.json"), {}) or {}
        occ = (st_.get("gate") or {}).get("occurrence", g.get("occurrence"))
        waiting = {"card": g["card"], "label": g["label"], "shows": g.get("shows") or {}, "say": g.get("say"), "buttons": g.get("buttons") or [], "occurrence": occ, "gate_kind": g.get("gate_kind"), "fields": g.get("fields") or [],
                   "refused": note[len("answer refused: "):] if note.startswith("answer refused") else None}
    return {"meta": meta, "alive": alive(j, rid), "status": st, "events": ev, "waiting": waiting, "notes": run_notes(j, rid, ev), "drifted": (st == "waiting" or any(e.get("kind") == "gate" and e.get("result") != "waiting" for e in ev)) and run_drift(j, rid), "pinned": os.path.isfile(os.path.join(run_dir(j, rid), "rev", "tree.json"))}

NOTE_PREFIXES = ("GRANTS:", "blocked:")
def run_notes(j, rid, ev):
    """the runner's GRANTS: and blocked: lines (from the end of its log and from the steps' notes), oldest first, each once"""
    out = []
    try:
        fp = os.path.join(run_dir(j, rid), "runner.log")
        with open(fp, "rb") as f:
            f.seek(max(0, os.path.getsize(fp) - 65536)); text = f.read().decode("utf-8", "replace")
        out += [l.strip() for l in text.splitlines() if l.strip().startswith(NOTE_PREFIXES)]
    except OSError: pass
    for e in ev:
        for part in str(e.get("note") or "").split(" | "):
            if part.strip().startswith(NOTE_PREFIXES): out.append(part.strip())
    seen, res = set(), []
    for l in out:
        if l not in seen: seen.add(l); res.append(l[:400])
    return res[-50:]

def _behaviour(T):
    """a tree without what the server itself rewrites (the revision counter, measured counts, canvas places, who edited)"""
    T = json.loads(json.dumps(T)) if isinstance(T, dict) else {}
    for k in ("rev", "counts"): T.pop(k, None)
    for b in T.get("blocks") or []:
        if isinstance(b, dict):
            for k in ("x", "y", "editedBy"): b.pop(k, None)
    return T

def run_drift(j, rid):
    """True when the job's cards or tools now really differ from the copy this run is pinned to"""
    d = os.path.join(run_dir(j, rid), "rev"); old = read_json(os.path.join(d, "tree.json"))
    if not isinstance(old, dict): return False
    try:
        if _behaviour(old) != _behaviour(load_tree(j)): return True
        a = os.path.join(d, "tools.py")
        if os.path.isfile(a) and os.path.isfile(os.path.join(j.tools, "tools.py")):
            with open(a, encoding="utf-8", errors="replace") as f1, open(os.path.join(j.tools, "tools.py"), encoding="utf-8", errors="replace") as f2:
                return f1.read().replace("\r\n", "\n") != f2.read().replace("\r\n", "\n")
    except Exception: return False
    return False

def run_tree(j, rid):
    """the cards as this run saw them: its own pinned copy (the rev folder in its run folder) when it has one, else the job's tree now"""
    T = read_json(os.path.join(run_dir(j, rid), "rev", "tree.json"))
    return T if isinstance(T, dict) else load_tree(j)

def totals(events):
    c = llm_calls(events)
    return {"calls": len(c), "in": sum(e["llm"].get("in") or 0 for e in c), "out": sum(e["llm"].get("out") or 0 for e in c),
            "seconds": round(sum(e["llm"].get("seconds") or 0 for e in c), 2)}

def api_runs(j):
    out = []
    for rid in list_run_ids(j):
        meta = read_json(os.path.join(run_dir(j, rid), "meta.json"), {}); ev = read_events(j, rid)
        if not ev and not os.path.isfile(os.path.join(run_dir(j, rid), "state.json")) and not alive(j, rid): continue   # an empty folder (a test or a clean-up left it): nothing ran in it, so it is not a run to list
        out.append(dict({"id": rid, "kind": meta.get("kind", "run"), "started": meta.get("started"), "start": meta.get("start"),
                         "request": meta.get("request"), "status": status_of(j, rid, meta, ev)}, **totals(ev)))
    return out

def api_log(j):
    rows = []
    for rid in list_run_ids(j):
        is_test = bool((read_json(os.path.join(run_dir(j, rid), "meta.json"), {}) or {}).get("test"))
        for e in read_events(j, rid):
            l = e.get("llm")
            if not l: continue
            used = (l.get("in") or 0) + (l.get("out") or 0); win = l.get("window") or 0
            rows.append({"t": e["t"], "run": rid, "card": e["label"] + (" (test)" if is_test else ""), "test": is_test, "card_id": e["card"], "estimate": (l.get("estimate") or {}).get("total"),
                         "in": l.get("in"), "out": l.get("out"), "seconds": l.get("seconds"), "window": win,
                         "percent": round(100.0 * used / win, 1) if win else None, "note": e.get("note")})
    rows += claude_rows(j)
    rows.sort(key=lambda r: (r["t"], r["run"]), reverse=True)
    return rows

def api_watch():
    gpus, models = [], []
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4, creationflags=0x08000000 if os.name == "nt" else 0).stdout
        for line in o.strip().splitlines():
            p = [x.strip() for x in line.split(",")]
            if len(p) >= 4: gpus.append({"name": p[0], "used_mb": float(p[1]), "total_mb": float(p[2]), "util": float(p[3])})
    except Exception: pass
    try:
        models = LLM.loaded(R.load_settings())
    except Exception: pass
    cfg = R.load_settings()
    return {"gpus": gpus, "models": models, "configured": {"model": cfg.get("model"), "runtime": cfg.get("runtime") or "ollama"}, "browser": {"line": BR.browser_line(cfg), "found": BR.find_browser(cfg) is not None}}

def do_browser_open(who):
    """the button Open the GaiaTree browser: starts the program's own browser window on a blank page so the user can sign in. Only the page may ask; no address comes from the request."""
    if who != "page": return 403, {"error": "Only the user, on the page, can open the browser window."}
    try: b = BR.open_window(R.load_settings())
    except BR.BrowserError as e: return 400, {"error": str(e)}
    return 200, {"opened": b.get("name")}

def api_jobs():
    out = []
    for j in list_jobs():
        t = read_json(j.tree, {}) or {}
        out.append({"id": j.id, "title": t.get("title") or j.id, "cards": len(t.get("blocks") or []), "source": job_meta(j).get("source")})
    return {"product": PRODUCT, "jobs": out, "active": active_run(), "claude_active": next((k for k, v in CLAUDE.items() if v.get("working")), None)}

def clean_values(v):
    """-> (values, error): the text a run is started with, or a fill stop is answered with, by slot name"""
    if v is None: return None, None
    if not isinstance(v, dict) or len(v) > 50: return None, "values must be an object of slot name to text."
    out = {}
    for k, x in v.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(x, str) or len(x) > 20000: return None, "values must be an object of slot name to text."
        out[k] = x
    return out, None

def do_run(j, b):
    T = load_tree(j); start = b.get("start") or T["start"]
    if not T["blocks"] or not T["start"]: return 400, {"error": "There is nothing to run yet: this job has no cards. Ask Claude to build it first."}
    card = A.block_by(T, start)
    if card is None: return 400, {"error": "No card with id %s." % start}
    if start != T["start"] and card.get("kind") != "path": return 400, {"error": "A run can start at the first card or at a path card."}
    request = b.get("request")
    if request is None: request = ""
    vals, err = clean_values(b.get("values"))
    if err: return 400, {"error": err}
    with LOCK:
        if any_alive(): return 409, {"error": "A run is already active. Stop it or wait for it to finish."}
        if claude_working() or tests_busy(): return 409, {"error": "Claude is working on a job. Wait for it to finish or stop it."}
        rid, meta = new_run(j, {"kind": "run", "start": start, "request": request, "stopped": False})
        more = ["--values", json.dumps(vals, ensure_ascii=False)] if vals else []   # one argument, no shell
        launch(j, rid, [os.path.join(run_dir(j, rid), "state.json"), start, "--request", request] + more)
    return 200, {"run": rid}

def do_answer(j, b):
    rid = b.get("run") or ""; answer = (b.get("answer") or "").strip(); note = (b.get("note") or "").strip()
    if not RUN_ID.match(rid) or not run_dir_ok(j, rid): return 404, {"error": "No such run."}
    if not answer: return 400, {"error": "An answer is needed."}
    if answer == "advice" and not note: return 400, {"error": "Advice cannot be empty."}
    with LOCK:
        v = run_view(j, rid)
        if any_alive(): return 409, {"error": "A run is still active."}
        if claude_working() or tests_busy(): return 409, {"error": "Claude is working on a job. Wait for it to finish or stop it."}
        if v["status"] != "waiting": return 409, {"error": "That run is not waiting at a gate."}
        meta = v["meta"]
        extra = [os.path.join(run_dir(j, rid), "state.json"), meta["start"], "--request", meta.get("request") or "", "--answer", answer]
        occ = b.get("occurrence")   # the stop the page showed; never taken from the run's current stop: the runner refuses the answer if the run is at another one
        if occ is None or isinstance(occ, bool): return 400, {"error": "An answer must say which stop it is for (occurrence), the stop that was shown to you."}
        try: extra += ["--gate-occurrence", str(int(occ))]
        except (TypeError, ValueError): return 400, {"error": "The stop number must be a whole number."}
        if note: extra += ["--note", note]
        if answer == "fill":
            vals, err = clean_values(b.get("values"))
            if err or not vals: return 400, {"error": err or "Fill in every field first."}
            extra += ["--values", json.dumps(vals, ensure_ascii=False)]
        launch(j, rid, extra)
    return 200, {"run": rid}

RETRYABLE = ("stopped, asks you", "error")   # the ways a run ends when it stops and asks (a wire to the stop, a wrong form, an error)

def do_retry(j, b):
    """Try this step again: the card that stopped runs once more with the state the run had handed on, and the run carries on from there"""
    rid = b.get("run") or ""
    if not RUN_ID.match(rid) or not run_dir_ok(j, rid): return 404, {"error": "No such run."}
    with LOCK:
        if any_alive(): return 409, {"error": "A run is still active."}
        if claude_working() or tests_busy(): return 409, {"error": "Claude is working on a job. Wait for it to finish or stop it."}
        v = run_view(j, rid)
        if v["status"] not in RETRYABLE: return 409, {"error": "That run did not stop and ask you, so there is no step to try again."}
        S = read_json(os.path.join(run_dir(j, rid), "state.json"))
        if not isinstance(S, dict) or not isinstance(S.get("given"), dict): return 400, {"error": "This run's saved state is missing, so the step cannot be tried again. Start over instead."}
        meta = v["meta"]; stop = next((e for e in reversed(v["events"]) if e.get("kind") == "stop"), None)
        cid = (stop or {}).get("card") or meta.get("start")
        if A.block_by(load_tree(j), cid or "") is None: return 400, {"error": "The card that stopped is no longer in this job. Start over instead."}
        launch(j, rid, [os.path.join(run_dir(j, rid), "state.json"), meta["start"], "--request", meta.get("request") or "", "--resume-at", cid])
    return 200, {"run": rid, "card": cid}

def do_startover(j, b):
    """Start over: a new run with the same request and the same start"""
    rid = b.get("run") or ""
    if not RUN_ID.match(rid) or not run_dir_ok(j, rid): return 404, {"error": "No such run."}
    v = run_view(j, rid)
    if v["status"] not in RETRYABLE: return 409, {"error": "That run did not stop and ask you."}
    return do_run(j, {"start": v["meta"].get("start"), "request": v["meta"].get("request") or ""})

def start_single(j, cid, values, request, meta=None):
    """starts one LLM card on the local model, once (call with LOCK held) -> (process, run id)"""
    rid, m = new_run(j, dict({"kind": "single", "card": cid, "values": values, "request": request}, **(meta or {})))
    vf = os.path.join(run_dir(j, rid), "values.json")
    write_json_atomic(vf, values)
    if launch(j, rid, ["--single", cid, "--values", vf, "--request", request]) is False: raise OSError("the card's test process could not be started under the program's control")
    return PROCS[(j.id, rid)], rid

def single_event(j, p, rid):
    """the card's last event of a single run, or None when it did not run"""
    ev = read_events(j, rid); e = ev[-1] if ev else None
    return e if (p.returncode == 0 and e and e.get("llm")) else None

def do_single(j, b):
    T = load_tree(j); cid = b.get("card"); card = A.block_by(T, cid or "")
    if card is None or R.card_kind(card) not in ("pick", "write") or not A.is_written(card): return 400, {"error": "Pick a written LLM card."}
    values = dict(b.get("values") or {}); request = b.get("request") or ""
    for s_ in A.sent_slots(card):
        if s_.get("who") == "fixed": values[s_["name"]] = s_.get("value") or ""   # a fixed slot always sends its fixed text, as in a real run and in a saved test
    with LOCK:
        if any_alive(): return 409, {"error": "A run is active; wait for it before running one card."}
        if (claude_working() and not b.get("from_claude")) or tests_busy(): return 409, {"error": "Claude is working on a job. Wait for it to finish or stop it."}
        p, rid = start_single(j, cid, values, request)
    try: p.wait(timeout=300)
    except subprocess.TimeoutExpired: kill_tree(p); return 504, {"error": "The model took too long.", "run": rid}
    e = single_event(j, p, rid)
    if not e: return 500, {"error": ((read_events(j, rid) or [{}])[-1].get("note")) or "The card did not run.", "run": rid}
    return 200, {"run": rid, "event": e}

def do_stop(j, b):
    """Stop this run. With pause_loop, the loop that started it is paused too, so no later occurrence starts by itself"""
    rid = b.get("run") or ""
    if not RUN_ID.match(rid) or not run_dir_ok(j, rid): return 404, {"error": "No such run."}
    with LOCK:
        p = PROCS.get((j.id, rid))
        if b.get("pause_loop"):
            lid = (read_json(os.path.join(run_dir(j, rid), "meta.json"), {}) or {}).get("loop"); L = get_loop(lid) if lid else None
            if not L: return 400, {"error": "This run was not started by a loop, so there is no loop to pause."}
            sched_pause(L, "stopped by you, with the loop paused"); sched_save()
        if p: kill_tree(p)   # the runner and everything a tool started; waits until they are gone
        mp = os.path.join(run_dir(j, rid), "meta.json"); meta = read_json(mp, {}); meta["stopped"] = True
        write_json_atomic(mp, meta)
    return 200, {"run": rid, "status": "stopped"}

# ---------- saving the tree
def job_busy_reason(j):
    """why the page may not change this job's tree right now (a plain sentence), or None"""
    if job_alive(j): return "A run is active for this job. Edits wait until it stops."
    st = CLAUDE.get(j.id) or {}; L = LOOPS.get(j.id) or {}
    if st.get("working"): return "Claude is building this job. Edits wait until the pass ends."
    if L.get("active"): return "Claude is writing and fixing tests for this job. Edits wait until validation ends."
    if (TESTRUN.get(j.id) or {}).get("running"): return "The tests are running on the local model. Edits wait until they end."
    if MEASURING.get(j.id): return "The cards are being measured. Edits wait a moment."
    return None

def do_put_tree(j, T, who="internal", history=True):
    """who: "page" (the dashboard page), "claude-tools" (the MCP tools) or "internal" (this server, which has just read the tree under LOCK).
    The page and the tools must send the revision they loaded; a different revision means the tree changed since, and the save is refused (409)."""
    if not isinstance(T, dict) or not isinstance(T.get("blocks"), list): return 400, {"error": "The tree needs a list of blocks."}
    ids = []
    for b in T["blocks"]:
        if not isinstance(b, dict) or not isinstance(b.get("id"), str) or not b["id"] or not isinstance(b.get("label"), str): return 400, {"error": "Every card needs an id and a label."}
        ids.append(b["id"])
    if len(set(ids)) != len(ids): return 400, {"error": "Two cards share an id."}
    if T.get("start") not in ids and not (T.get("start") == "" or "start" not in T): return 400, {"error": "The first card is missing."}
    T.setdefault("start", "")
    placed = TU.place_cards(T); TU.sync_skills(T)
    with LOCK:
        if job_alive(j): return 409, {"error": "A run is active for this job. Edits wait until it stops."}
        if who == "page":
            why = job_busy_reason(j)
            if why: return 409, {"error": why, "busy": True}
        cur = tree_rev(read_json(j.tree, {}) or {})
        if who != "internal":
            sent = T.get("rev")
            if not isinstance(sent, int) or isinstance(sent, bool): return 400, {"error": "The save needs the revision it was loaded at (rev)."}
            if sent != cur: return 409, {"error": "This job's cards changed since you loaded them (revision %d, now %d). Reloaded; nothing was overwritten." % (sent, cur), "stale": True, "rev": cur}
        T["rev"] = cur + 1
        hist = None
        if history and os.path.exists(j.tree):
            os.makedirs(j.history, exist_ok=True)
            hist = "tree-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json"
            with open(j.tree, "rb") as f: old = f.read()
            with open(os.path.join(j.history, hist), "wb") as f: f.write(old)
            keep = sorted(n for n in os.listdir(j.history) if n.startswith("tree-") and n.endswith(".json"))
            for n in keep[:-KEEP_HISTORY]:
                try: os.remove(os.path.join(j.history, n))
                except Exception: pass
        write_json_atomic(j.tree, T)
    return 200, {"saved": True, "history": hist, "placed": placed, "rev": T["rev"]}

# ---------- measuring: count each fixed part with the server's whole-chat counter where it has one, else with 1-token model calls the way design\tests\run_card.py does
def model_count(cfg, system_text):
    return LLM.chat(cfg, [{"role": "system", "content": system_text}, {"role": "user", "content": "."}], 1, timeout=300)["in"]

def do_measure(j, b):
    T = load_tree(j); cfg = R.load_settings()
    if b.get("all"): cards = [c for c in T["blocks"] if R.card_kind(c) in ("pick", "write") and A.is_written(c)]
    else:
        c = A.block_by(T, b.get("card") or "")
        if c is None or R.card_kind(c) not in ("pick", "write") or not A.is_written(c): return 400, {"error": "Pick a written LLM card to measure."}
        cards = [c]
    if not cards: return 400, {"error": "There is no written LLM card to measure."}
    with LOCK:   # measuring is a job operation like a run or a test run: it takes its place here, and nothing else starts while it counts
        if MEASURING.get(j.id): return 409, {"error": "A measuring pass is already running."}
        if any_alive(): return 409, {"error": "A run is active; measure when it stops."}
        if any(t.get("running") for t in TESTRUN.values()) or (claude_working() and not b.get("from_claude")): return 409, {"error": "Claude or a test run is working on a job. Measure when it stops."}
        MEASURING[j.id] = True
    try:
        try:
            cache, overheads = {}, {}
            if LLM.count(cfg, [{"role": "system", "content": "."}, {"role": "user", "content": "."}])["exact"]:   # count whole rendered chats; otherwise use measured model calls
                how = "the model server's tokenizer"
                for c in cards:
                    ps = A.parts(T, c)
                    for p in ps:
                        if p["text"] not in cache:
                            n = LLM.tokens(cfg, p["text"])
                            if n is None: raise RuntimeError("the model server's token counter stopped answering")
                            cache[p["text"]] = n
                    whole = LLM.count(cfg, [{"role": "system", "content": A.system_text(T, c)}, {"role": "user", "content": ""}])   # the same count the engine's stop uses, so the two agree on the chat markers
                    if not whole["exact"]: raise RuntimeError("the chat template's tokens could not be learned from the model server")
                    overheads[c["id"]] = whole["tokens"] - sum(cache[p["text"]] for p in ps)
            else:   # no token counter (Ollama): 1-token calls to the model, reading the server's prompt count
                how = "1-token calls to the model"
                model_count(cfg, "."); base = model_count(cfg, ".")
                for c in cards:
                    ps = A.parts(T, c)
                    for p in ps:
                        if p["text"] not in cache: cache[p["text"]] = model_count(cfg, p["text"]) - base + 1
                    whole = model_count(cfg, A.system_text(T, c)) - 1
                    overheads[c["id"]] = whole - sum(cache[p["text"]] for p in ps)
        except Exception as ex:
            return 502, {"error": "The model could not count (%s: %s)." % (type(ex).__name__, ex)}
        with LOCK:   # the same lock as every other tree write; the tree is read again here, so a save made while counting is kept
            if job_alive(j): return 409, {"error": "A run started while counting; try again when it stops."}
            T2 = load_tree(j)
            same = A.counts_for(T2, cfg) and ((T2.get("counts") or {}).get("how") or "1-token calls to the model") == how   # counts saved before "how" was kept were made by model calls
            if not same: T2["counts"] = {"parts": [], "overhead": {}}   # counts made for another model, server or way are not mixed with these
            counts = T2["counts"]
            counts.update({"model": cfg["model"], "host": str(cfg.get("host") or "").rstrip("/"), "runtime": (cfg.get("runtime") or "ollama").lower(), "how": how})
            known = {p["text"]: p for p in counts.get("parts") or []}
            for text, tk in cache.items(): known[text] = {"text": text, "tokens": tk}
            counts["parts"] = list(known.values())
            counts.setdefault("overhead", {}).update(overheads)
            code, r = do_put_tree(j, T2, history=False)
            if code != 200: return code, r
        names = {t["name"] for t in tool_list(j)}; win = int(cfg.get("window") or 0); last = last_real(j)
        return 200, {"measured": [c["id"] for c in cards], "counts": T2["counts"],
                     "cards": [card_report(T2, A.block_by(T2, c["id"]), names, win, last, cfg) for c in cards]}
    finally:
        MEASURING.pop(j.id, None)

# ---------- a job's own facts: its source folder, its plan, its add-ons, its checks
PLAN_TOUCHES = ("reads only", "changes files here", "acts outside", "needs eyes")
def job_dir(j): return os.path.dirname(j.tree)
def job_meta(j): return read_json(os.path.join(job_dir(j), "job.json"), {}) or {}
def job_source(j):
    s = job_meta(j).get("source")
    return s if isinstance(s, str) and s and os.path.isdir(s) else None

def norm(p): return os.path.normcase(os.path.realpath(os.path.abspath(p)))
def under(p, folder):
    try: return os.path.commonpath([norm(p), norm(folder)]) == norm(folder)
    except ValueError: return False

def check_source(raw):
    """-> (absolute path or None, error or None)"""
    raw = (raw or "").strip().strip('"')
    if not raw: return None, None
    if TU.odd_path(raw): return None, "Network (UNC) and device paths are not accepted. Pick a folder on this computer."
    p = os.path.abspath(os.path.expanduser(raw))
    if not os.path.isdir(p): return None, "That folder does not exist: %s" % p
    if os.path.dirname(p) == p: return None, "That is a drive root. Pick the folder of one Claude Code chat."
    if ARGS.jobs and (under(p, ARGS.jobs) or under(ARGS.jobs, p)): return None, "That folder is, or holds, the jobs folder. Pick the folder of one Claude Code chat."
    return p, None

def new_job_id():
    n = int(time.time() * 1000); digits = "0123456789abcdefghijklmnopqrstuvwxyz"; s = ""
    while n: n, r = divmod(n, 36); s = digits[r] + s
    jid = "job-" + s; k = 1
    while os.path.exists(os.path.join(ARGS.jobs, jid)): k += 1; jid = "job-%s%d" % (s, k)
    return jid

def do_create_job(b, who="page"):
    if not ARGS.jobs: return 400, {"error": "This dashboard was started for one job, so it cannot add jobs."}
    src, err = check_source(b.get("source"))
    if err: return 400, {"error": err}
    title = str(b.get("title") or "").strip()[:80] or (os.path.basename(src.rstrip("\\/")) if src else "") or "New job"
    request = str(b.get("request") or "").strip()[:20000]   # the user's own words as typed: the test writer reads them, the builder cannot change them
    with LOCK:
        jid = new_job_id(); d = os.path.join(ARGS.jobs, jid); os.makedirs(d)
        TU.atomic_write_text(os.path.join(d, "tools.py"), "# Tools for this job: one function per tool step, taking exactly `slots` and returning (status, values).\n")
        meta = {"source": src, "created": datetime.now().isoformat(timespec="seconds")}
        if request: meta["request"] = request
        if who == "claude-tools" and b.get("compiler") is True: meta["compiler"] = True   # a Claude Code chat on this computer builds this job through gaiatree.py: the Build tab says so
        write_json_atomic(os.path.join(d, "job.json"), meta)
        write_json_atomic(os.path.join(d, "tree.json"), {"title": title, "start": "", "blocks": [], "rev": 0})   # last: a job exists once its tree does
    return 200, {"id": jid, "title": title, "source": src}

def api_info(j):
    T = load_tree(j); s = R.load_settings(); win = int(s.get("window") or 0); bd = T.get("budget") if isinstance(T.get("budget"), dict) else {}
    st = A.block_by(T, T["start"]) if T["start"] else None
    return {"title": T.get("title") or j.id, "start": {"id": T["start"], "label": st["label"]} if st else None, "source": job_source(j), "source_read_only": bool(job_source(j)),
            "model": s.get("model"), "window": win, "budget_per_card": int(bd.get("window") or win), "cards": len(T["blocks"]),
            "addons": [{"id": p.get("id"), "name": p.get("name"), "tokens": p.get("tokens")} for p in T.get("packages") or [] if isinstance(p, dict)], "plan": read_plan(j),
            "request": job_meta(j).get("request") or "", "allow": allow_view(j), **api_info_digest(j)}

def allow_view(j):
    """the job's grants as the page shows them: the browser part always whole (an invalid one in a hand-edited job.json shows as no sites)"""
    a = job_meta(j).get("allow"); a = dict(a) if isinstance(a, dict) else {"write": [], "programs": [], "network": False}
    a["browser"] = BR.browser_grant(a)[0]
    return a

def api_info_digest(j):
    dg = digest_view(j)
    return {"already_read_from_source": dg, "already_read_note": "Earlier passes on this job already read these files from the source folder (newest first; size in bytes and the first line each has now). You do not need to open one just to find out what it is: open it only when a step needs what is inside."} if dg else {}

def clean_allow(a):
    """-> (grants, error). The grants a job may be given: folders its tools may write in, programs they may start, the network, and what the browser step may do (the sites, and four switches with one legal value each in this version). Nothing is granted unless it is here."""
    if not isinstance(a, dict): return None, "Give the grants as an object."
    out = {}
    for k in ("write", "programs"):
        v = a.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() and not any(ord(c) < 32 for c in x) for x in v): return None, "%s must be a list of text." % k
        if k == "write" and any(TU.odd_path(x) or not os.path.isabs(x) for x in v): return None, "Folders to write in must be full paths on this computer (no network paths)."
        out[k] = [x.strip() for x in v][:50]
    n = a.get("network", False)
    if not isinstance(n, bool): return None, "network must be true or false."
    out["network"] = n
    b, err = BR.clean_browser(a.get("browser"))
    if err: return None, err
    out["browser"] = b
    return out, None

def do_grants(j, b):
    """What this job may do (the page). Only the page sets it (the route refuses the Claude tools), and only with the job's name typed back as the confirmation."""
    if not isinstance(b.get("confirm"), str) or b["confirm"].strip() not in (j.id, str((read_json(j.tree, {}) or {}).get("title") or "").strip()): return 400, {"error": "Type the job's name to confirm the change."}
    a, err = clean_allow(b.get("allow"))
    if err: return 400, {"error": err}
    with LOCK:
        if job_alive(j): return 409, {"error": "A run is active for this job. Change what its tools may do when it stops."}
        meta = job_meta(j); meta["allow"] = a; write_json_atomic(os.path.join(job_dir(j), "job.json"), meta)
    return 200, {"allow": a}

def do_set_job(j, b):
    if "allow" in b: return 403, {"error": "What a job's tools may do can only be changed by the user, on the page."}
    with LOCK:
        T = load_tree(j)
        if "title" in b:
            t = str(b.get("title") or "").strip()
            if not t: return 400, {"error": "The title cannot be empty."}
            T["title"] = t[:80]
        if b.get("start") is not None:
            if not A.block_by(T, str(b["start"])): return 400, {"error": "No card with id %s to start at." % b["start"]}
            T["start"] = str(b["start"])
        code, r = do_put_tree(j, T)
    return (code, r) if code != 200 else (200, {"title": T.get("title"), "start": T["start"], "history": r.get("history")})

# the plan: what the job does, as a list the user ticks
def slug(s): return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:40] or "thing"
def read_plan(j): return read_json(os.path.join(claude_dir(j), "plan.json"), None) or {"things": []}
def do_save_plan(j, b):
    things = b.get("things")
    if not isinstance(things, list) or not things: return 400, {"error": "Give a list of things: [{name, line, touches}]."}
    old = {t["id"]: t for t in read_plan(j).get("things") or []}; out, used = [], set()
    for t in things:
        if not isinstance(t, dict) or not str(t.get("name") or "").strip() or not str(t.get("line") or "").strip(): return 400, {"error": "Every thing needs a name and a line."}
        if t.get("touches") not in PLAN_TOUCHES: return 400, {"error": "touches must be one of: %s (got %s)." % (", ".join(PLAN_TOUCHES), json.dumps(t.get("touches")))}
        base = slug(t["name"]); tid = base; k = 1
        while tid in used: k += 1; tid = "%s-%d" % (base, k)
        used.add(tid)
        row = {"id": tid, "name": str(t["name"]).strip(), "line": str(t["line"]).strip(), "touches": t["touches"], "built": bool(old.get(tid, {}).get("built"))}
        if str(t.get("note") or "").strip(): row["note"] = str(t["note"]).strip()
        out.append(row)
    os.makedirs(claude_dir(j), exist_ok=True)
    write_json_atomic(os.path.join(claude_dir(j), "plan.json"), {"saved": datetime.now().isoformat(timespec="seconds"), "things": out})
    return 200, {"saved": len(out), "things": out}

def do_mark_built(j, b):
    key = str(b.get("id") or b.get("name") or "").strip().lower(); plan = read_plan(j)
    t = next((x for x in plan["things"] if x["id"] == key or x["name"].lower() == key or x["id"] == slug(key)), None)
    if not t: return 404, {"error": "No thing in the plan called %s." % key}
    t["built"] = b.get("built", True) is not False; plan["saved"] = datetime.now().isoformat(timespec="seconds")
    write_json_atomic(os.path.join(claude_dir(j), "plan.json"), plan)
    return 200, {"id": t["id"], "name": t["name"], "built": t["built"]}

# many cards in one save
def do_save_cards(j, b):
    cards = b.get("cards")
    if not isinstance(cards, list) or not cards: return 400, {"error": "Give a list of cards."}
    ids = []
    for c in cards:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not c["id"].strip(): return 400, {"error": "Every card needs an id."}
        if not isinstance(c.get("label"), str): return 400, {"error": "The card %s needs a label." % c["id"]}
        for s_ in c.get("slots") or []:
            if isinstance(s_, dict) and "path" in s_ and not isinstance(s_["path"], bool): return 400, {"error": "The card %s: a slot's path must be true or false." % c["id"]}
        ids.append(c["id"])
    if len(set(ids)) != len(ids): return 400, {"error": "Two cards in this list share an id."}
    with LOCK:
        T = load_tree(j); added, replaced = [], []
        for c in cards:
            c = dict(c, editedBy=TU.SAVED_WITH_MEANS); i = next((k for k, x in enumerate(T["blocks"]) if x.get("id") == c["id"]), None)
            if i is None: T["blocks"].append(c); added.append(c["id"])
            else:
                for k in ("x", "y"):
                    if k in T["blocks"][i] and k not in c: c[k] = T["blocks"][i][k]
                T["blocks"][i] = c; replaced.append(c["id"])
        code, r = do_put_tree(j, T)
    if code != 200: return code, r
    T = load_tree(j); placed = set(r.get("placed") or [])
    return 200, {"added": added, "replaced": replaced, "placed": {x["id"]: [x.get("x"), x.get("y")] for x in T["blocks"] if x["id"] in placed}, "history": r.get("history"), "cards": len(T["blocks"])}

# add-ons: the tree's packages
def count_text(text):
    """tokens of one add-on part, counted by the model the way Measure counts a part; an estimate when the model is not reachable"""
    cfg = R.load_settings()
    try:
        base = model_count(cfg, "."); return model_count(cfg, text) - base + 1, False
    except Exception: return math.ceil(len(text) / 4), True

def do_save_addon(j, b):
    aid, name, text = str(b.get("id") or "").strip(), str(b.get("name") or "").strip(), b.get("text")
    if not aid or not JOB_ID.match(aid): return 400, {"error": "The add-on needs an id of letters, numbers, dots, dashes or underscores."}
    if not name or not isinstance(text, str) or not text.strip(): return 400, {"error": "The add-on needs a name and its text."}
    tokens, est = count_text(name + ":\n" + text)   # the same text an add-on part sends (see assemble.parts)
    with LOCK:
        T = load_tree(j); pk = T.setdefault("packages", []); row = {"id": aid, "name": name, "text": text, "tokens": tokens}
        i = next((k for k, p in enumerate(pk) if p.get("id") == aid), None)
        if i is None: pk.append(row)
        else: pk[i] = row
        code, r = do_put_tree(j, T)
    if code != 200: return code, r
    return 200, {"id": aid, "tokens": tokens, "estimated": est, "replaced": i is not None, "history": r.get("history")}

def do_delete_addon(j, b):
    aid = str(b.get("id") or "")
    with LOCK:
        T = load_tree(j)
        if not any(p.get("id") == aid for p in T.get("packages") or []): return 404, {"error": "No add-on with id %s." % aid}
        T["packages"] = [p for p in T["packages"] if p.get("id") != aid]; cut = []
        for c in T["blocks"]:
            if aid in (c.get("attach") or []): c["attach"] = [x for x in c["attach"] if x != aid]; cut.append(c["id"])
        code, r = do_put_tree(j, T)
    return (code, r) if code != 200 else (200, {"deleted": aid, "taken_off": cut, "history": r.get("history")})

def api_check(j):
    T = load_tree(j); s = R.load_settings(); win = int(s.get("window") or 0); bd = T.get("budget") if isinstance(T.get("budget"), dict) else {}
    try: tools_text = open(os.path.join(j.tools, "tools.py"), encoding="utf-8").read()
    except Exception: tools_text = ""
    ran = {e.get("card") for rid in list_run_ids(j) for e in read_events(j, rid) if e.get("card")}
    r = TU.check_tree(T, tools_text, win, int(bd.get("window") or win), ran, browser_sites=BR.browser_grant(job_meta(j).get("allow"))[0]["sites"], use=s)
    r["not_run_yet"] = [b["id"] for b in T["blocks"] if R.card_kind(b) == "tool" and b["id"] not in ran]
    sp, sw = TK.sample_problems(T, job_dir(j), {t["name"] for t in tool_list(j)})
    r["problems"] += sp; r["warnings"] += sw
    return r

def api_tools_index(j):
    """the builder's list_functions: every top-level function and constant of the job's tools.py with its line range and a line about it, read with ast (the file is never run), plus the names defined twice"""
    p = os.path.join(j.tools, "tools.py")
    try: text = open(p, encoding="utf-8").read()
    except OSError: return {"file": "tools.py", "exists": False, "entries": [], "defined_twice": [], "lines": 0, "note": "The job has no tools.py yet."}
    entries, twice, err = TU.index_tools(text)
    return {"file": "tools.py", "exists": True, "lines": len(text.splitlines()), "entries": entries, "defined_twice": twice, **({"error": err} if err else {})}

# ---------- what earlier passes read from the source folder: a short digest for the builder's first call (get_job), so a later build does not read rule files again just to find out what they are
DIGEST_KEEP, DIGEST_SHOWN = 200, 40
def digest_path(j): return os.path.join(claude_dir(j), "source_digest.json")

def first_line_of(path):
    """the first heading or line of a text file (cut short), or a plain word when it is not text"""
    try:
        with open(path, "rb") as f: b = f.read(4096)
    except OSError: return ""
    if b"\0" in b: return "(not a text file)"
    for ln in b.decode("utf-8", "replace").splitlines():
        ln = ln.strip().lstrip("#").strip()
        if ln: return ln[:120]
    return ""

def digest_source_reads(j, sub, tid):
    """when a pass ends: the files it read from the job's source folder (its Read calls in the turn file) are added to the job's claude folder (source_digest.json) with their size and first line"""
    src = job_source(j)
    if not src: return
    seen = []
    with open(os.path.join(claude_dir(j), sub, tid + ".jsonl"), encoding="utf-8") as f:
        for line in f:
            try: m = json.loads(line)
            except Exception: continue
            if m.get("type") != "assistant": continue
            for c in (m.get("message") or {}).get("content") or []:
                fp = (c.get("input") or {}).get("file_path") if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Read" else None
                if isinstance(fp, str) and fp and fp not in seen: seen.append(fp)
    d = read_json(digest_path(j), {}) or {}; files = d.get("files") if isinstance(d.get("files"), dict) else {}; now = datetime.now().isoformat(timespec="seconds")
    for fp in seen:
        ap = os.path.abspath(fp)
        if under(ap, src) and os.path.isfile(ap): files[os.path.relpath(ap, src).replace(os.sep, "/")] = {"size": os.path.getsize(ap), "starts": first_line_of(ap), "read": now}
    if len(files) > DIGEST_KEEP: files = dict(sorted(files.items(), key=lambda kv: kv[1].get("read") or "")[-DIGEST_KEEP:])
    write_json_atomic(digest_path(j), {"files": files})

def digest_view(j):
    """the newest files earlier passes read, still in the source folder, with the size and first line they have now: [] when there are none"""
    src = job_source(j); d = read_json(digest_path(j), {}) or {}; files = d.get("files") if isinstance(d.get("files"), dict) else {}
    if not src or not files: return []
    out = []
    for rel, e in sorted(files.items(), key=lambda kv: kv[1].get("read") or "", reverse=True):
        ap = os.path.join(src, *rel.split("/"))
        if os.path.isfile(ap) and under(ap, src): out.append({"file": rel, "size": os.path.getsize(ap), "starts": first_line_of(ap)})
        if len(out) >= DIGEST_SHOWN: break
    return out

# ---------- looking at a folder (names and counts only, never contents)
SCRIPT_EXT = (".py", ".ps1", ".sh", ".js")
SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv"}
def do_browse(b):
    """Folder names only, for the page's folder picker. An empty path lists the drives; '~' is the home folder."""
    raw = (b.get("path") or "").strip().strip('"')
    home = os.path.expanduser("~")
    short = [{"name": "This computer", "path": ""}, {"name": "Home", "path": home}]
    for n in ("Desktop", "Documents", os.path.join("OneDrive", "Desktop"), os.path.join("OneDrive", "Documents")):
        if os.path.isdir(os.path.join(home, n)): short.append({"name": n.replace(os.sep, " "), "path": os.path.join(home, n)})
    if not raw:
        if os.name == "nt": dirs = [{"name": c + ":", "path": c + ":" + os.sep} for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(c + ":" + os.sep)]
        else: dirs = [{"name": "/", "path": "/"}]
        return 200, {"path": "", "parent": None, "folders": dirs, "shortcuts": short}
    if TU.odd_path(raw): return 400, {"error": "Network (UNC) and device paths are not browsed. Pick a folder on this computer."}
    p = os.path.abspath(os.path.expanduser(raw))
    if not os.path.isdir(p): return 400, {"error": "That folder does not exist."}
    try: names = sorted(os.listdir(p), key=str.lower)
    except Exception: return 400, {"error": "That folder cannot be opened."}
    dirs = []
    for n in names:
        if n.startswith((".", "$")): continue
        f = os.path.join(p, n)
        try:
            if os.path.isdir(f): dirs.append({"name": n, "path": f, "claude": os.path.isfile(os.path.join(f, "CLAUDE.md"))})
        except Exception: pass
        if len(dirs) >= 500: break
    up = os.path.dirname(p)
    return 200, {"path": p, "parent": "" if up == p else up, "folders": dirs, "shortcuts": short, "claude": os.path.isfile(os.path.join(p, "CLAUDE.md"))}

def do_scan(b):
    raw = (b.get("path") or "").strip().strip('"')
    if not raw: return 400, {"error": "Type a folder path."}
    if TU.odd_path(raw): return 400, {"error": "Network (UNC) and device paths are not scanned. Pick a folder on this computer."}
    p = os.path.abspath(os.path.expanduser(raw))
    out = {"path": p, "exists": os.path.isdir(p), "has_claude_md": False, "skills": 0, "scripts": 0, "chats": 0, "chats_folder_found": False}
    slug = re.sub(r"[^A-Za-z0-9]", "-", p)
    chats_dir = os.path.join(os.path.expanduser("~"), ".claude", "projects", slug)
    try:
        if os.path.isdir(chats_dir):
            out["chats_folder_found"] = True
            out["chats"] = sum(1 for n in os.listdir(chats_dir) if n.endswith(".jsonl"))
    except Exception: pass
    if not out["exists"]: return 200, out
    out["has_claude_md"] = os.path.isfile(os.path.join(p, "CLAUDE.md"))
    try:
        sk = os.path.join(p, ".claude", "skills")
        if os.path.isdir(sk): out["skills"] = len(os.listdir(sk))
    except Exception: pass
    n = 0; seen = 0
    for root, dirs, files in os.walk(p):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            seen += 1
            if f.lower().endswith(SCRIPT_EXT): n += 1
        if seen > 50000: out["scripts_capped"] = True; break
    out["scripts"] = n
    return 200, out

# ---------- Build with Claude: the user's own Claude Code, no window, in the job's folder
KIT_DIR = os.path.join(POC, "kit")
TURN_ID = re.compile(r"^\d{8}-\d{6}(-\d+)?$")
_VERSION = {}
def claude_exe(): return shutil.which("claude")
def claude_dir(j): return os.path.join(os.path.dirname(j.tree), "claude")
def claude_working(): return any(s.get("working") for s in CLAUDE.values()) or any(l.get("active") for l in LOOPS.values())
def tests_busy(): return any(t.get("running") for t in TESTRUN.values()) or any(MEASURING.values())
def claude_check():
    exe = claude_exe(); model = R.load_settings().get("claude_model")
    if not exe: return {"installed": False, "version": None, "model": model}
    if "v" not in _VERSION:
        try: _VERSION["v"] = subprocess.run([exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=0x08000000 if os.name == "nt" else 0).stdout.strip()
        except Exception: _VERSION["v"] = ""
    return {"installed": True, "version": _VERSION["v"], "model": model}

def claude_session(j): return (read_json(os.path.join(claude_dir(j), "session.json"), {}) or {}).get("session_id")
def claude_session_cost(j): return (read_json(os.path.join(claude_dir(j), "session.json"), {}) or {}).get("cost") or 0   # Claude reports one running total for a whole conversation
def claude_save_session(j, sid, cost=0):
    os.makedirs(claude_dir(j), exist_ok=True)
    write_json_atomic(os.path.join(claude_dir(j), "session.json"), {"session_id": sid, "cost": cost} if sid else {})

def kit_text(sub=""):
    d = os.path.join(KIT_DIR, sub) if sub else KIT_DIR
    parts = [open(os.path.join(d, n), encoding="utf-8").read().strip() for n in sorted(os.listdir(d)) if n.endswith(".md")] if os.path.isdir(d) else []
    return "\n\n".join(parts) + "\n"

def tests_dir(j): return os.path.join(job_dir(j), "tests")
def tool_names(j): return {t["name"] for t in tool_list(j)}
def tk_view(j, T=None): return TK.view(tests_dir(j), T or load_tree(j), None, job_dir(j), tool_names(j))
def tk_validity(j, T=None):
    """the one decision about 'validated', used by the loop, the validity route and the page: it includes the job check (structure) as well as the tests"""
    T = T or load_tree(j)
    return TK.validity(tests_dir(j), T, None, job_dir(j), tool_names(j), problems=api_check(j)["problems"])


def hook_selftest():
    """runs the guard on calls it must refuse and on ones it must allow, EVERY time a pass is about to start (nothing is cached). Claude Code treats a guard that crashes or is missing as no guard,
    so a pass does not start unless the guard answers right: here, with the guard file as it is now and the interpreter the pass will use."""
    guard = os.path.join(HERE, "claude_hook.py"); jd = os.path.join(ARGS.jobs or os.path.dirname(os.path.abspath(ARGS.tree)), "_selftest")
    if not os.path.isfile(guard): raise RuntimeError("The guard that keeps Claude inside the job folder is missing (claude_hook.py), so no Claude pass was started.")
    def call(role, tool, inp):
        r = subprocess.run([sys.executable, "-I", guard, jd, role], input=json.dumps({"tool_name": tool, "tool_input": inp, "cwd": jd}).encode("utf-8"), capture_output=True, timeout=30,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        return r.returncode
    ok = (call("build", "Write", {"file_path": os.path.join(jd, "claude", "settings.json")}) == 2 and call("build", "Write", {"file_path": os.path.join(jd, "tools.py")}) == 0
          and call("tests", "Bash", {"command": "x"}) == 2 and call("tests", "Read", {"file_path": os.path.join(jd, "tools.py")}) == 2
          and call("tests", "Read", {"file_path": os.path.join(jd, "tests", "mcp.json")}) == 2 and call("tests", "Read", {"file_path": os.path.join(jd, "tests", "tests.json")}) == 0)
    if not ok: raise RuntimeError("The guard that keeps Claude inside the job folder did not work (claude_hook.py), so no Claude pass was started.")

def claude_cmd_base(j, cd, role, kitfile, tools, mcp_role=None, usd=None, token=None):
    """the flags shared by every pass: the user's own Claude Code, no window, only the tools named here, a guard on file access, a spending cap"""
    os.makedirs(cd, exist_ok=True)
    hook_selftest()   # a pass never starts with a guard that is missing or does not refuse
    mcp = os.path.join(cd, "mcp.json")
    # the tools reach the dashboard with this start's token (not kept anywhere else); a new token is made every time the dashboard starts
    write_json_atomic(mcp, {"mcpServers": {"gaiatree": {"command": sys.executable, "args": ["-I", os.path.join(HERE, "claude_tools.py").replace("\\", "/"), "--job", j.id, "--port", str(ARGS.port)] + (["--role", mcp_role] if mcp_role else []),
                                                         "env": {"GAIATREE_TOKEN": token or TOKEN, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}}}})
    # the guard: a PreToolUse hook (see claude_hook.py). The source folder is read-only, the tests folder belongs to the test writer: enforced here, not by instructions
    guard = os.path.join(HERE, "claude_hook.py").replace("\\", "/"); jd = os.path.abspath(job_dir(j)).replace("\\", "/")
    settings = {"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": '"%s" -I "%s" "%s" %s' % (sys.executable.replace("\\", "/"), guard, jd, role)}]}]}}
    sf = os.path.join(cd, "settings.json"); write_json_atomic(sf, settings)
    cfg = R.load_settings(); src = job_source(j)
    cmd = [claude_exe(), "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits", "--restricted", "--strict-mcp-config", "--mcp-config", mcp, "--settings", sf]
    if src and role != "tests": cmd += ["--add-dir", src]   # read access to the source folder; the guard keeps it read-only (the test writer reads through its tools only)
    cmd += ["--tools"] + tools + ["--allowedTools", "mcp__gaiatree", "--append-system-prompt-file", kitfile, "--system-prompt-snapshot", "off"]   # off: a continued conversation gets the current kit, not the one it started with
    model = cfg.get("claude_model")
    if model: cmd += ["--model", model]
    cmd += ["--max-budget-usd", str(usd if usd is not None else claude_limits(cfg)[0])]   # usd: what is left of this pass's spending cap when a retry starts
    return cmd

def claude_limits(cfg):
    """(dollars, minutes) one Claude pass may use. A missing, zero, negative or unreadable value is replaced by the default (3 dollars, 45 minutes): a pass is never unlimited"""
    def num(v, d, hi):
        try: x = float(v)
        except (TypeError, ValueError): return d
        return x if 0 < x <= hi else d
    usd = num(cfg.get("claude_max_usd"), 3, 1000); mins = num(cfg.get("claude_max_minutes"), 45, 1440)
    return (int(usd) if usd == int(usd) else usd), (int(mins) if mins == int(mins) else mins)

def claude_cmd(j, resume, usd=None):
    """the builder (and its fix passes): one conversation per job, resumed"""
    cd = claude_dir(j); os.makedirs(os.path.join(cd, "turns"), exist_ok=True)
    kit = os.path.join(cd, "kit.md")
    TU.atomic_write_text(kit, kit_text())
    cmd = claude_cmd_base(j, cd, "build", kit, ["Read", "Edit", "Write", "Glob", "Grep"], usd=usd)
    if resume: cmd += ["--resume", resume]
    return cmd

def claude_cmd_tests(j, st=None):
    """the test writer: its own folder as the working folder, read-only tools, only its three MCP tools, never resumed"""
    td = tests_dir(j); os.makedirs(td, exist_ok=True)
    kit = os.path.join(td, "kit.md")
    TU.atomic_write_text(kit, kit_text("tests"))
    for old_cfg in ("mcp.json", "settings.json"):   # an earlier version kept these in the tests folder
        try: os.remove(os.path.join(td, old_cfg))
        except OSError: pass
    cfgdir = os.path.join(claude_dir(j), "testrole")   # its MCP config and guard settings (they hold its token) are not in the folder it may read
    tok = secrets.token_urlsafe(32); TEST_GRANTS[tok] = j.id   # this pass's own token, for this job only
    if st is not None: st["test_token"] = tok
    return claude_cmd_base(j, cfgdir, "tests", kit, ["Read", "Glob", "Grep"], "tests", token=tok)

def revoke_test_pass(j, st):
    """the end of a test writer's pass: its token stops working and the config files that held it are removed"""
    TEST_GRANTS.pop((st or {}).get("test_token"), None)
    for n in ("mcp.json", "settings.json"):
        try: os.remove(os.path.join(claude_dir(j), "testrole", n))
        except OSError: pass

def hit_cap(res):
    """a pass that ended because it reached the spending cap (settings: claude_max_usd)"""
    return str((res or {}).get("subtype") or "").startswith("error_max_budget")

def prune_turns(j, sub):
    """keeps the newest KEEP_TURNS turn files (and their error files) of one folder"""
    d = os.path.join(claude_dir(j), sub)
    try: ids = sorted(n[:-6] for n in os.listdir(d) if n.endswith(".jsonl"))
    except Exception: return
    for tid in ids[:-KEEP_TURNS]:
        for ext in (".jsonl", ".err.txt"):
            try: os.remove(os.path.join(d, tid + ext))
            except OSError: pass
        _TURNS.pop(os.path.join(d, tid + ".jsonl"), None)
    while len(_TURNS) > 200: _TURNS.pop(next(iter(_TURNS)), None)

def log_pass_row(j, row):
    """one line in passes.jsonl; when the file holds more than KEEP_PASSES * 1.5 rows the oldest are dropped"""
    fp = os.path.join(claude_dir(j), "passes.jsonl")
    with open(fp, "a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
    try:
        with open(fp, encoding="utf-8") as f: lines = f.read().splitlines()
        if len(lines) > KEEP_PASSES * 1.5: TU.atomic_write_text(fp, "\n".join(lines[-KEEP_PASSES:]) + "\n")
    except Exception: pass

ERR_CAP = 256 * 1024   # what is kept of one pass's error output (Claude's stderr)

def pump_limited(stream, f, cap=ERR_CAP):
    """copies a pipe into a text file, keeping the first cap bytes and reading (and dropping) the rest so the child never waits on a full pipe"""
    n = 0
    try:
        for chunk in iter(lambda: stream.read(8192), b""):
            if n < cap: f.write(chunk[:cap - n].decode("utf-8", "replace")); f.flush()
            n += len(chunk)
    except Exception: pass

def tail_text(path, n=4096):
    """the last n bytes of a file as text ('' when it cannot be read): never the whole file"""
    try:
        with open(path, "rb") as f: f.seek(max(0, os.path.getsize(path) - n)); return f.read().decode("utf-8", "replace")
    except OSError: return ""

def known_cost(r):
    """the total cost a Claude result reports, when it is a real number of 0 or more; else None (what that try cost cannot be read)"""
    c = r.get("total_cost_usd") if isinstance(r, dict) else None
    return c if isinstance(c, (int, float)) and not isinstance(c, bool) and c == c and c not in (float("inf"), float("-inf")) and c >= 0 else None

def claude_pass(j, st, message):
    """one pass, run to its end in the calling thread: streams Claude's lines into the turn file, keeps the session id, logs the pass.
    st: turn id, role (build, fix or tests), dir (where the turn file goes), stopped, auto. Returns (pass row, result)."""
    cd = claude_dir(j); tid = st["turn"]; t0 = time.monotonic(); result = None; role = st.get("role") or "build"; sub = st.get("dir") or "turns"
    own_session = role != "tests"   # the test writer never resumes: a fresh conversation every time
    tf = None; size = [0]; lim_usd, lim_min = claude_limits(R.load_settings()); deadline_at = t0 + lim_min * 60   # (monotonic clock, so a changed system clock cannot move it) one deadline and one spending cap for the whole pass, a retry included
    def put(o):
        if tf: tf.write(json.dumps(o, ensure_ascii=False) + "\n"); tf.flush()
    def once(resume, usd=None):
        errf = open(os.path.join(cd, sub, tid + ".err.txt"), "a", encoding="utf-8")
        try:
            cmd = claude_cmd(j, resume, usd) if own_session else claude_cmd_tests(j, st)
            p = spawn(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=job_dir(j) if own_session else tests_dir(j),
                      env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=0x08000000 if os.name == "nt" else 0)
        except BaseException:
            errf.close(); raise
        st["proc"] = p; res = None; tries[0] += 1   # this try has started: from here on it has a cost, known or not
        pump = threading.Thread(target=pump_limited, args=(p.stderr, errf), daemon=True); pump.start()
        def late():   # the wall-clock limit of a pass: past it the pass is ended and reported, never left waiting
            st["deadline"] = True; kill_tree(p)
        timer = threading.Timer(max(0.1, deadline_at - time.monotonic()), late); timer.daemon = True; timer.start()
        try:
            if st["stopped"]: kill_tree(p)   # Stop was pressed while this pass was starting
            try: p.stdin.write(message.encode("utf-8")); p.stdin.close()
            except Exception: pass
            for raw in p.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line: continue
                try: m = json.loads(line)
                except Exception: m = None
                is_result = isinstance(m, dict) and m.get("type") == "result"
                if size[0] < LOG_CAP or is_result:   # a very long pass stops filling its turn file; the answer at the end is always kept
                    tf.write(line + "\n"); tf.flush(); size[0] += len(line) + 1
                elif size[0] < LOG_CAP + 1000: tf.write(json.dumps({"type": "gaiatree_trimmed", "text": "The rest of this pass's log was not kept (it passed the size limit)."}) + "\n"); tf.flush(); size[0] += 1000
                if is_result: res = m
            p.wait()
        finally:
            timer.cancel()
            if p.poll() is None: kill_tree(p)
            pump.join(timeout=3); errf.close()
        return res, p.returncode
    row = None; base = 0; first = None; first_cost = 0; tries = [0, 0]   # tries: how many were started, and how many came back to be accounted for
    try:
        os.makedirs(os.path.join(cd, sub), exist_ok=True)
        tf = open(os.path.join(cd, sub, tid + ".jsonl"), "a", encoding="utf-8")
        put({"type": "gaiatree_start", "message": message, "t": datetime.now().isoformat(timespec="seconds")})
        sid = claude_session(j) if own_session else None; base = claude_session_cost(j) if sid else 0
        result, rc = once(sid); tries[1] += 1
        if result is None:   # no result at all (it ended, was stopped or ran out of time): what this try cost cannot be read, so it is never retried (a retry would get a fresh spending allowance)
            st["cost_unknown"] = True
            if not st["stopped"] and not st.get("deadline"):
                try: put({"type": "gaiatree_error", "text": "Claude ended without a result, so what this pass cost could not be read. The pass was not retried."})
                except Exception: pass
        elif known_cost(result) is None:   # a result with no readable cost (missing, not a number, below zero): the same rule, so an error here is never retried with a fresh allowance
            st["cost_unknown"] = True
            if result.get("is_error") and not st["stopped"] and not st.get("deadline"):
                try: put({"type": "gaiatree_error", "text": "Claude reported an error without a cost, so what this pass cost could not be read. The pass was not retried."})
                except Exception: pass
        if sid and not st["stopped"] and not st.get("deadline") and not hit_cap(result) and result and result.get("is_error") and known_cost(result) is not None:
            put({"type": "gaiatree_retry", "text": "The earlier conversation could not be continued, so this is a new conversation."})
            first = result; first_cost = max(0, ((first or {}).get("total_cost_usd") or 0) - base); left = lim_usd - first_cost
            if time.monotonic() < deadline_at and left > 0: claude_save_session(j, None); base = 0; result = None; result, rc = once(None, round(left, 6)); tries[1] += 1   # the new conversation gets only what is left of the pass's time and money; each try keeps its own record (a retry that cannot start leaves the first try counted once, in first)
            else: first = None   # nothing is left, so the pass ends with this result
            if first is not None and known_cost(result) is None:   # the new conversation was started and ended with no result (finished, stopped or out of time) or with no readable cost: the first try's cost is recorded, and the total cannot be read
                st["cost_unknown"] = True
            if first is not None and result is None and not st["stopped"] and not st.get("deadline"):
                try: put({"type": "gaiatree_error", "text": "The new conversation ended without a result, so the total cost of this pass could not be read. Only the first try's cost is counted."})
                except Exception: pass
        if own_session and result and (not result.get("is_error") or hit_cap(result)) and result.get("session_id"): claude_save_session(j, result["session_id"], known_cost(result) or 0)
    except Exception as ex:
        try: put({"type": "gaiatree_error", "text": "%s: %s" % (type(ex).__name__, ex)})
        except Exception: pass
    finally:
        try:
            u = (result or {}).get("usage") or {}; u0 = (first or {}).get("usage") or {}   # first: the earlier try of a pass that started a new conversation; its tokens and cost count too
            row = {"t": datetime.now().isoformat(timespec="seconds"), "turn": tid, "role": role, "message": st["message"][:200], "model": R.load_settings().get("claude_model") or "default",
                   "num_turns": ((result or {}).get("num_turns") or 0) + ((first or {}).get("num_turns") or 0) or None, "seconds": round(time.monotonic() - t0, 1), "in": (u.get("input_tokens") or 0) + (u0.get("input_tokens") or 0), "cache_new": (u.get("cache_creation_input_tokens") or 0) + (u0.get("cache_creation_input_tokens") or 0),
                   "cache_read": (u.get("cache_read_input_tokens") or 0) + (u0.get("cache_read_input_tokens") or 0), "out": (u.get("output_tokens") or 0) + (u0.get("output_tokens") or 0), "cost": round(max(0, (known_cost(result) or 0) - base) + (first_cost if first else 0), 6),
                   "is_error": bool(st["stopped"] or result is None or result.get("is_error"))}
            if st["stopped"]: row["stopped"] = True
            if tries[0] > tries[1]: st["cost_unknown"] = True   # a try started and never came back (an error while its output was read): what it cost cannot be read; known costs are kept
            if st.get("cost_unknown"): row["cost_unknown"] = True; row["is_error"] = bool(row["is_error"] or result is None or first is not None)   # the cost shown is then only what could be read
            if st.get("deadline"):
                row["deadline"] = True; row["is_error"] = True
                try: put({"type": "gaiatree_error", "text": "This pass was stopped after %s minutes, the limit (claude_max_minutes in settings.json)." % claude_limits(R.load_settings())[1]})
                except Exception: pass
            try: log_pass_row(j, row)
            except Exception: pass
            try:
                if role != "tests": digest_source_reads(j, sub, tid)
            except Exception: pass
            try: prune_turns(j, sub)
            except Exception: pass
        finally:   # whatever went wrong above, the job is not left marked busy
            try:
                if tf: tf.close()
            except Exception: pass
            try:
                if role == "tests": revoke_test_pass(j, st)
            except Exception: pass
            st["working"] = False
    if row is None: row = {"turn": tid, "role": role, "is_error": True, "cost": 0}
    if st.get("auto") and not row["is_error"] and not hit_cap(result) and R.load_settings().get("auto_validate", True):
        start_validate(j, st["turn"])   # a build from the page's "Build ticked" message goes straight to the tests
    return row, result

def last_turn_id(j):
    try: return sorted(n[:-6] for n in os.listdir(os.path.join(claude_dir(j), "turns")) if n.endswith(".jsonl") and TURN_ID.match(n[:-6]))[-1]
    except Exception: return None

def do_claude(j, b):
    message = (b.get("message") or "").strip()
    if not message: return 400, {"error": "Type a message for Claude."}
    if not claude_exe(): return 400, {"error": "Claude Code is not installed on this computer."}
    with LOCK:
        if claude_working() or tests_busy(): return 409, {"error": "Claude is already working. Wait for it to finish or stop it."}
        if any_alive(): return 409, {"error": "A run is active. Wait for it to finish before asking Claude."}
        cd = claude_dir(j); os.makedirs(os.path.join(cd, "turns"), exist_ok=True)
        base = datetime.now().strftime("%Y%m%d-%H%M%S"); tid = base; n = 1
        while os.path.exists(os.path.join(cd, "turns", tid + ".jsonl")): n += 1; tid = "%s-%d" % (base, n)
        open(os.path.join(cd, "turns", tid + ".jsonl"), "w", encoding="utf-8").close()
        st = CLAUDE[j.id] = {"turn": tid, "proc": None, "working": True, "stopped": False, "message": message, "role": "build", "auto": message.startswith("Build these")}
        try: threading.Thread(target=claude_pass, args=(j, st, message), daemon=True).start()
        except BaseException: st["working"] = False; raise
    return 200, {"turn": tid}

def do_claude_stop(j, b):
    """Stop ends whatever is active: a build pass, the test-and-fix loop (whatever stage it is in) or a tests-only run"""
    def kill_runs():
        for (jid, _), p in list(PROCS.items()):
            if jid == j.id: kill_tree(p)
    L = LOOPS.get(j.id)
    if L and L.get("active"):
        L["stop"] = True; st = L.get("st")
        if st and st.get("working"): st["stopped"] = True; kill_tree(st.get("proc"))
        kill_runs()
        return 200, {"stopped": "validation"}
    tr = TESTRUN.get(j.id)
    if tr and tr.get("running"): tr["stop"] = True; kill_runs(); return 200, {"stopped": "tests"}
    st = CLAUDE.get(j.id)
    if not st or not st.get("working"): return 409, {"error": "Claude is not working on this job."}
    st["stopped"] = True; kill_tree(st.get("proc"))
    try:
        with open(os.path.join(claude_dir(j), "turns", st["turn"] + ".jsonl"), "a", encoding="utf-8") as f: f.write(json.dumps({"type": "gaiatree_stopped"}) + "\n")
    except Exception: pass
    return 200, {"stopped": st["turn"]}

def do_claude_new(j, b):
    claude_save_session(j, None)
    return 200, {"session": None}

# ---------- the tests: run on the local model, no Claude involved
_TT = {"n": 0}; _TT_LOCK = threading.Lock()
def tool_workers():
    """how many tool tests run side by side: up to 4, fewer on a PC with few cores (one for each two cores)"""
    return max(1, min(4, (os.cpu_count() or 2) // 2))

def tool_owner(j):
    """how a tool test's process is owned: started under a Job Object like every other child, listed with the job's processes so Stop ends it at once"""
    def track(p):
        with _TT_LOCK: _TT["n"] += 1; key = (j.id, "tooltest-%d" % _TT["n"]); PROCS[key] = p
        return key
    return {"spawn": spawn, "kill": kill_tree, "track": track, "untrack": lambda key: PROCS.pop(key, None)}

def one_test(j, T, card, t, stopped):
    """one saved test, asked of the card once on the local model, the way a real run builds its text -> the result fields"""
    vals = dict(t.get("values") or {})
    for s in A.sent_slots(card):
        if s.get("who") == "fixed": vals[s["name"]] = s.get("value") or ""   # a fixed slot always sends its fixed text
    with LOCK: p, rid = start_single(j, card["id"], vals, t.get("request") or "", {"test": True, "test_id": t["id"]})
    t0 = time.time()
    while True:
        try: p.wait(timeout=1); break
        except subprocess.TimeoutExpired:
            if stopped() or time.time() - t0 > 300: kill_tree(p); break
    if stopped(): return None
    ev = [e for e in read_events(j, rid) if e.get("llm")]; e = single_event(j, p, rid)
    tot = {"in": sum(x["llm"].get("in") or 0 for x in ev), "out": sum(x["llm"].get("out") or 0 for x in ev), "seconds": round(sum(x["llm"].get("seconds") or 0 for x in ev), 2), "run": rid}
    if not e: return dict(tot, outcome="error", answer="", reason="the card did not run: " + str(((read_events(j, rid) or [{}])[-1].get("note")) or "no answer from the model"))
    ans = e.get("result") or ""
    info = TK.interface(T, card); form = bool(e["llm"].get("form_ok"))
    ok, why = TK.judge(T, card, info, t, ans, form, vals)
    if info["kind"] == TK.STEP and form: ans = "%s (%s)" % (ans, TK.wire_label(T, [n for n in card.get("next") or [] if n][A.L.index(ans)]))   # a letter alone says nothing to a reader
    return dict(tot, outcome="pass" if ok else "fail", answer=ans, reason=why)

def run_tests(j, only, prog, stopped):
    """every saved test (or those of some cards), one at a time, plus the smoke test of each tool step the program makes itself -> (results, totals), or None when stopped.
    A model test is asked of the local model; a tool test runs the tool in a sandbox (no Claude, no model). prog: a dict that gets done and total."""
    unfreeze_failures(j)   # a new test round starts: the failures of the earlier round are no longer the ones to fix
    T = load_tree(j); jd = job_dir(j); names = tool_names(j); saved = TK.load(tests_dir(j)); infos = {i["id"]: i for i in TK.all_targets(T, saved, names)}; cfg = R.load_settings(); impls = {}
    allt = list(saved["tests"]) + [TK.smoke_test(b) for b in TK.tool_cards(T, names) + TK.ready_cards(T)]
    infos.update(TK.ready_infos(T))   # a ready-made step has its program-made smoke test and no test from the test writer
    sel = [t for t in allt if not only or t["card"] in only]; prog.update(done=0, total=len(sel)); results = []
    # tool tests (each in its own throwaway sandbox process, no model) run side by side, up to tool_workers() at a time, before the model tests; the results are put in the order of sel as before
    futs = {}; todo = [k for k, t in enumerate(sel) if t.get("kind") == "tool" and infos.get(t["card"]) and (t.get("smoke") or infos[t["card"]]["interface_hash"] == t.get("hash"))]
    if len(todo) > 1:
        with ThreadPoolExecutor(max_workers=tool_workers()) as pool:
            for k in todo: futs[k] = pool.submit(lambda t=sel[k]: {"stopped": True} if stopped() else TK.run_tool_test(jd, j.tree, A.block_by(T, t["card"]), t, stopped=stopped, owner=tool_owner(j)))
            for f in as_completed(list(futs.values())): prog["done"] += 1
        if stopped(): return None
    for k, t in enumerate(sel):
        if stopped(): return None
        info = infos.get(t["card"]); card = A.block_by(T, t["card"]); is_tool = t.get("kind") == "tool"
        base = {"id": t["id"], "card": t["card"], "card_name": info["name"] if info else t["card"], "name": t["name"], "expected": TK.expected_text(t["expect"])}
        if not info or (not t.get("smoke") and info["interface_hash"] != t.get("hash")): results.append(dict(base, outcome="stale", reason="the card's interface changed after this test was written" if info else "the card is gone"))
        elif is_tool:
            r = futs[k].result() if k in futs else TK.run_tool_test(jd, j.tree, card, t, stopped=stopped, owner=tool_owner(j))
            if r.get("stopped"): return None
            if t["card"] not in impls: impls[t["card"]] = TK.tool_impl_text(card, jd)
            results.append(dict(base, fp=TK.tool_fingerprint(card, t, jd, impl=impls[t["card"]]), **r))   # the result counts only while the test, the card, the tool file and the samples stay as they were
        else:
            r = one_test(j, T, card, t, stopped)
            if r is None: return None
            if t["card"] not in impls: impls[t["card"]] = TK.impl_text(T, card)
            results.append(dict(base, fp=TK.fingerprint(T, card, t, impl=impls[t["card"]], model=TK.model_text(cfg)), **r))   # the result counts only while the test, the card and the model settings stay as they were
        if k not in futs: prog["done"] += 1
    dp = TK.disputes(tests_dir(j))
    tot = {"tests": len(results), "pass": 0, "fail": 0, "error": 0, "stale": 0, "noran": 0, "disputed": sum(1 for r in results if (dp.get(r["id"]) or {}).get("status") == "open")}
    for r in results: tot[r["outcome"]] += 1
    return results, tot

def do_tests_run(j, b):
    only = b.get("cards") if isinstance(b.get("cards"), list) and b.get("cards") else None
    if not tk_view(j)["tests"]: return 400, {"error": "There are no tests yet. Validate the job and a separate Claude pass writes them."}
    with LOCK:
        if any_alive() or claude_working() or tests_busy(): return 409, {"error": "A run or a Claude pass is active. Wait for it to finish or stop it."}
        prog = TESTRUN[j.id] = {"running": True, "done": 0, "total": 0, "stop": False, "error": None}
    def work():
        try:
            r = run_tests(j, only, prog, lambda: prog["stop"])
            if r: prog["saved"] = TK.save_result(tests_dir(j), r[0], r[1]); prog["totals"] = r[1]; freeze_failures(j, [x for x in tk_view(j)["tests"] if x["status"] == "fail"])   # kept for whoever fixes them: the first edit makes every result outdated
        except Exception as ex: prog["error"] = "%s: %s" % (type(ex).__name__, ex)
        finally: prog["running"] = False
    th = threading.Thread(target=work, daemon=True); th.start()
    if b.get("wait"):
        th.join(); return 200, {"done": not prog["error"] and not prog["stop"], "error": prog["error"], "totals": prog.get("totals"), "result_file": prog.get("saved")}
    return 200, {"started": True}

def api_validity(j):
    """the honest state of the job: validated, not validated (and why), stale (cards or settings changed since the last run) or nothing to validate"""
    return tk_validity(j)

def api_tests(j):
    T = load_tree(j); v = tk_view(j, T); tr = TESTRUN.get(j.id) or {}; v["validity"] = tk_validity(j, T)
    v["running"] = {"running": bool(tr.get("running")), "done": tr.get("done"), "total": tr.get("total"), "error": tr.get("error")}
    return v

TARGET_REPLY_MAX = 20000   # characters. Claude Code does not show a longer tool reply: it saves it to a file the test writer cannot open

def reply_size(x): return len(json.dumps(x, indent=1, ensure_ascii=False))   # the size of the reply as the Claude tools print it

def api_test_targets(j, query=""):
    """the cards to test. Without cards (ids): a short index, no detail. With cards: those cards in full, as many whole cards as fit in about TARGET_REPLY_MAX characters, and the ids to ask for next."""
    T = load_tree(j); allt = TK.all_targets(T, TK.load(tests_dir(j)), tool_names(j)); want = [w for w in urllib.parse.parse_qs(query).get("cards") or [] if w]
    if not want:
        rows = [{"id": t["id"], "name": t["name"], "kind": t["kind"], "needs_tests": t["needs_tests"], "tests_now": t["tests_now"]} for t in allt]
        make = lambda r, more: dict({"targets": r, "detail": False, "note": "This is only the index: no card is shown in full. Call list_test_targets again with the cards you want, using their ids."}, **({"not_shown": more} if more else {}))
        if reply_size(make(rows, 0)) > TARGET_REPLY_MAX:
            rows = [r for r in rows if r["needs_tests"]] + [r for r in rows if not r["needs_tests"]]; n = len(rows)
            while n > 1 and reply_size(make(rows[:n], len(rows) - n)) > TARGET_REPLY_MAX: n = max(1, int(n * 0.9))
            return make(rows[:n], len(rows) - n)
        return make(rows, 0)
    byid = {t["id"]: t for t in allt}; ids = list(dict.fromkeys(want)); unknown = [i for i in ids if i not in byid]; ids = [i for i in ids if i in byid]
    def make(chosen, later):
        d = {"targets": chosen, "detail": True}
        if later: d["not_included"] = later; d["note"] = "These cards were left out because the reply would be too long. Call list_test_targets again with only these ids: " + ", ".join(later)
        if unknown: d["unknown_ids"] = unknown
        return d
    chosen = []; later = []
    for k, i in enumerate(ids):
        if not chosen or reply_size(make(chosen + [byid[i]], later + ids[k + 1:])) <= TARGET_REPLY_MAX: chosen.append(byid[i])
        else: later.append(i)
    return make(chosen, later)

def do_tests_save(j, b):
    T = load_tree(j); td = tests_dir(j)
    with LOCK:
        infos = {i["id"]: i for i in TK.all_targets(T, TK.load(td), tool_names(j))}
        r, errs = TK.save_batch(td, infos, b.get("tests"), b.get("unsure"), T)
    if errs: return 400, {"error": "Nothing was saved. Fix these and send the whole list again:\n- " + "\n- ".join(errs)}
    return 200, r

def do_samples_save(j, b):
    """the builder's save_sample: one made-up sample file for a tool step, kept in the job's samples folder under the card's id"""
    T = load_tree(j); cid = b.get("card"); card = A.block_by(T, cid if isinstance(cid, str) else "")
    if card is None or R.card_kind(card) != "tool": return 400, {"error": "Samples belong to a tool step. Save the card first (save_card), then its samples."}
    tw = b.get("to_work")
    if tw not in (None, ""):   # the file starts in the work folder, at this place, when a test uses the sample that lists it under work
        try: tw = TK.work_target(tw)
        except (SK.SampleError, TypeError) as e: return 400, {"error": "to_work: %s" % e}
    else: tw = None
    try: r = SK.save_sample(job_dir(j), cid, b.get("file"), b.get("kind"), b.get("text"), b.get("sheets"), b.get("paragraphs"))
    except SK.SampleError as e: return 400, {"error": str(e)}
    return 200, dict(r, card=cid, folder="samples\\" + cid, files=SK.list_files(job_dir(j), cid), **({"work_entry": {"file": r["file"], "to": tw}} if tw else {}))

def api_sample_read(j, query):
    """a sample file as plain text (an .xlsx as its cells, a .docx as its paragraphs), cut to a cap: for the test writer, who cannot open the job's files"""
    q = urllib.parse.parse_qs(query); cid = (q.get("card") or [""])[0]; f = (q.get("file") or [""])[0]
    T = load_tree(j); card = A.block_by(T, cid)
    if card is None or R.card_kind(card) != "tool": return 404, {"error": "No tool step with the id %s." % cid}
    try: path, rel = SK.resolve(job_dir(j), cid, f)
    except SK.SampleError as e: return 400, {"error": str(e)}
    if not os.path.isfile(path): return 404, {"error": "No sample file %s for this tool step. Its files are: %s." % (rel, ", ".join(SK.list_files(job_dir(j), cid)) or "none")}
    starts = [{"sample": x["name"], "to": w["to"]} for x in TK.card_samples(card) for w in x["work"] if w["file"].replace("\\", "/") == rel]
    return 200, dict({"card": cid, "file": rel, "text": SK.read_text(path)}, **({"starts_in_the_work_folder": starts} if starts else {}))

def failure_item(T, r):
    if r["kind"] == "tool":
        smp = next((x for x in TK.card_samples(A.block_by(T, r["card"]) or {}) if x["name"] == r["sample"]), None) if r["sample"] else None
        return {"id": r["id"], "card": r["card"], "card_name": r["card_name"], "test": r["name"], "made_by": r["made_by"], "given": {"sample": r["sample"], "sample_note": (smp or {}).get("note"), "slots_set_by_the_test": r["values"]},
                "expected": r["expected"], "tool_returned": r["answer"], "reason": r["reason"], "disputed": r["status"] == "disputed"}
    return {"id": r["id"], "card": r["card"], "card_name": r["card_name"], "test": r["name"], "given": {"request": r["request"], "values": r["values"]},
            "expected": r["expected"], "model_answered": r["answer"], "reason": r["reason"], "disputed": r["status"] == "disputed"}

def frozen_path(j): return os.path.join(tests_dir(j), "frozen_failures.json")

def freeze_failures(j, rows):
    """the failures of the round being fixed, kept as they were with their ids: results go stale the moment the builder edits a card, a tool or a sample, and the builder still needs the list"""
    T = load_tree(j)
    write_json_atomic(frozen_path(j), {"at": datetime.now().isoformat(timespec="seconds"), "failing": [failure_item(T, r) for r in rows if r.get("outcome") == "fail" or r.get("status") in ("fail", "disputed")]})

def unfreeze_failures(j):
    try: os.remove(frozen_path(j))
    except OSError: pass

def api_failures(j):
    """the newest failing tests. During a fix pass this is the list of the round being fixed, frozen until the next test round starts, whatever has been edited since"""
    fz = read_json(frozen_path(j))
    if isinstance(fz, dict) and isinstance(fz.get("failing"), list):
        dp = TK.disputes(tests_dir(j)); out = []
        for x in fz["failing"]: out.append(dict(x, disputed=(dp.get(x.get("id")) or {}).get("status") == "open" or bool(x.get("disputed"))))
        return {"failing": out, "frozen": True, "note": "These are the failures of the round you are fixing, as they were when the round ended. They stay until the next test round starts, even after you edit a card, a tool or a sample."}
    out = []; T = load_tree(j); rows = tk_view(j, T)["tests"]
    for r in rows:
        if r["outcome"] != "fail" or r["status"] == "stale": continue
        out.append(failure_item(T, r))
    old = sum(1 for r in rows if r["status"] == "not run" and r.get("result_outdated"))
    if not out and old: return {"failing": out, "note": "No test has a current failing result, but %d test%s ha%s a result that is out of date (a card, a tool, a sample or a setting changed after it ran), so it is not shown. The program runs every test again after your fix." % (old, "" if old == 1 else "s", "s" if old == 1 else "ve")}
    return {"failing": out}

def do_dispute(j, b):
    with LOCK: d, err = TK.raise_dispute(tests_dir(j), str(b.get("id") or ""), b.get("why"))
    return (400, {"error": err}) if err else (200, {"id": b["id"], "dispute": d})

def do_note_settle(j, b):
    """the user leaves a case the test writer could not decide untested (settled: true), or opens it again (settled: false). Page only: Claude cannot settle its own notes."""
    nid = str(b.get("id") or ""); st = b.get("settled", True)
    if not isinstance(st, bool): return 400, {"error": "settled must be true or false."}
    with LOCK: u, err = TK.settle_note(tests_dir(j), nid, st)
    return (400, {"error": err}) if err else (200, {"id": nid, "settled": st, "settled_at": u.get("settled_at")})

def do_dispute_answer(j, b):
    """the test writer's answer to a disputed test (withdraw or keep), only for the tests the loop's dispute stage handed it"""
    tid = str(b.get("id") or "")
    with LOCK:
        if tid not in DISPUTE_REVIEW.get(j.id, ()): return 400, {"error": "You were not asked about that test. Answer only the tests named in your message."}
        T = load_tree(j); td = tests_dir(j); infos = {i["id"]: i for i in TK.all_targets(T, TK.load(td), tool_names(j))}
        x, err = TK.writer_answer(td, tid, b.get("action"), b.get("why"), infos, b.get("replacement"), T)
        if err: return 400, {"error": err}
        DISPUTE_REVIEW[j.id].discard(tid)
    return 200, {"id": tid, "action": b.get("action"), "replaced_by": x.get("replaced_by")}

def do_dispute_resolve(j, b):
    with LOCK: d, err = TK.resolve_dispute(tests_dir(j), str(b.get("id") or ""), b.get("action"))
    return (400, {"error": err}) if err else (200, {"id": b["id"], "dispute": d})

# ---------- the test-and-fix loop: write tests (separate pass), run them, send failures to the builder, up to fix_rounds times
def plural_n(n, word): return "%d %s%s" % (n, word, "" if n == 1 else "s")

def clip(x, n=500):
    x = str(x if x is not None else ""); return x if len(x) <= n else x[:n] + "..."

def fix_message(fails, problems):
    out = ["These tests failed. For a card the local model answers, fix the card as your instructions say. For a tool step, fix the tool in tools.py, or a sample you made wrongly, never the test." if fails else "The job check found problems. Fix the cards as your instructions say."]
    for f in fails:
        out.append("\nTest id (for dispute_test): %s" % f.get("id"))
        if f.get("kind") == "tool":
            given = (["the sample %s%s" % (json.dumps(f["sample"]), (" (" + clip(f["sample_note"], 160) + ")") if f.get("sample_note") else "")] if f.get("sample") else ["no sample"]) + ["the slot %s set to: %s" % (k, clip(v)) for k, v in (f.get("values") or {}).items()]
            out.append("\nTool step: %s%s\nTest: %s\nIt was given: %s\nExpected: %s\nThe tool returned: %s\nWhy it failed: %s" % (f["card_name"], " (test made by the program)" if f.get("made_by") == "program" else "", f["name"], "; ".join(given), f["expected"], clip(f["answer"]), f["reason"]))
            continue
        given = (["the request: " + clip(f["request"])] if f.get("request") else []) + ["the slot %s: %s" % (k, clip(v)) for k, v in (f.get("values") or {}).items()]
        out.append("\nCard: %s\nTest: %s\nIt was given: %s\nExpected: %s\nThe model answered: %s\nWhy it failed: %s" % (f["card_name"], f["name"], "; ".join(given) or "nothing", f["expected"], clip(f["answer"]), f["reason"]))
    if problems: out.append("\nThe job check (check_job) found these problems:\n- " + "\n- ".join(problems))
    return "\n".join(out)

def tree_sig(T):
    sig = {b["id"]: (b["label"], json.dumps({k: v for k, v in b.items() if k not in ("x", "y", "editedBy")}, sort_keys=True)) for b in T["blocks"]}
    for p in T.get("packages") or []: sig["add-on " + str(p.get("id"))] = ("add-on " + str(p.get("name") or p.get("id")), json.dumps(p, sort_keys=True))
    return sig

def changed_names(before, after):
    names = [after[k][0] for k in after if k not in before or before[k][1] != after[k][1]] + [before[k][0] + " (deleted)" for k in before if k not in after]
    return names

def tool_files_sig(j):
    """what a fix to a tool step can change besides the cards: the tool file and each card's sample files"""
    T = load_tree(j); return {"tools.py": TK.tools_hash(job_dir(j)), **{"samples:" + b["id"]: TK.samples_hash(job_dir(j), b["id"]) for b in T["blocks"] if R.card_kind(b) == "tool"}}

def changed_tool_files(before, after, T):
    out = []
    if before.get("tools.py") != after.get("tools.py"): out.append("the tools (tools.py)")
    for k, h in after.items():
        if k.startswith("samples:") and before.get(k) != h: out.append("the sample files of " + str((A.block_by(T, k[8:]) or {}).get("label") or k[8:]))
    return out

def notes_message(T, notes):
    """what the builder is told about the cases the test writer could not decide"""
    out = ["The test writer could not decide these cases, because the card does not say enough (or the test cannot make what the case needs). For each note below, make the card say it:",
           "- For a tool step: its does text, the list of statuses the tool returns for the case, what each slot holds and in what form, and a sample for the case (a sample may start with saved work files: see the samples part of your instructions).",
           "- For a card the local model answers: its instruction and the when words on its wires.",
           "Fix the tool only if the card promised something the tool does not do. Do not change what a working tool does. Do not write tests, and do not dispute these notes. After your changes run check_job and say in two or three lines what you changed.", ""]
    for u in notes:
        b = A.block_by(T, u.get("card") or "")
        out.append("Card %s: %s" % ('"%s" (id %s)' % (b.get("label") or b["id"], b["id"]) if b else "(not named)", str(u.get("reason"))))
    return chr(10).join(out)

def changed_card_ids(T, before, after_T, files_before, files_after):
    """the ids of the cards a pass changed: a card whose words differ, a tool step whose sample files differ, and every tool step when tools.py differs"""
    sa = tree_sig(after_T); ids = {k for k in sa if k not in before or before[k][1] != sa[k][1]}
    for k, h in files_after.items():
        if k.startswith("samples:") and files_before.get(k) != h: ids.add(k[8:])
    if files_before.get("tools.py") != files_after.get("tools.py"): ids |= {b["id"] for b in after_T["blocks"] if R.card_kind(b) == "tool"}
    return ids

def loop_view(L):
    return {k: L.get(k) for k in ("state", "reason", "after_turn", "stage", "round", "fix_rounds", "stages", "failing", "counts", "problems", "passes", "cost", "started", "ended", "untested", "gaps")}

def loop_persist(j, L): write_json_atomic(os.path.join(tests_dir(j), "validation.json"), loop_view(L))

def start_validate(j, after_turn=None, fixes=True):
    """fixes False: the builder works outside the dashboard (gaiatree.py validate). The loop then starts no builder pass: no fix rounds and no notes pass; it ends with the failures and notes for that builder"""
    with LOCK:
        if claude_working() or any_alive() or tests_busy(): return 409, {"error": "Claude, a run or a test run is active. Wait for it to finish or stop it."}
        if not claude_exe(): return 400, {"error": "Claude Code is not installed on this computer."}
        T = load_tree(j)
        if not TK.all_targets(T, None, tool_names(j)): return 400, {"error": "There is no written card for the local model to answer and no written tool step yet, so there is nothing to test."}
        L = LOOPS[j.id] = {"active": True, "stop": False, "st": None, "state": "running", "reason": None, "after_turn": after_turn or last_turn_id(j), "stage": None, "round": 0,
                           "fix_rounds": max(0, int(R.load_settings().get("fix_rounds", 3))), "stages": [], "failing": [], "counts": None, "problems": [], "passes": 0, "cost": 0.0,
                           "started": datetime.now().isoformat(timespec="seconds"), "ended": None, "untested": []}
        if not fixes: L.update(fixes=False, fix_rounds=0)
        try:
            os.makedirs(tests_dir(j), exist_ok=True); loop_persist(j, L)
            threading.Thread(target=validate_loop, args=(j, L), daemon=True).start()
        except BaseException:
            L.update(active=False, state="error", reason="The validation could not start."); raise
    return 200, {"started": True}

def loop_pass(j, L, role, message):
    tid = role + "-" + datetime.now().strftime("%Y%m%d-%H%M%S"); n = 1; d = os.path.join(claude_dir(j), "loop")
    while os.path.exists(os.path.join(d, tid + ".jsonl")): n += 1; tid = "%s-%s-%d" % (role, datetime.now().strftime("%Y%m%d-%H%M%S"), n)
    st = L["st"] = {"turn": tid, "proc": None, "working": True, "stopped": L["stop"], "message": message, "role": role, "dir": "loop"}
    row, result = claude_pass(j, st, message)
    L["passes"] += 1; L["cost"] = round(L["cost"] + (row.get("cost") or 0), 6)
    return row, result, tid

def tests_message(ids, again=(), retry=False):
    """what the test writer is asked: the card ids to read with list_test_targets (exactly these, so the reply stays short) and what to do when a reply is cut"""
    return (("You saved no tests for these cards last time. " if retry else "") + "Write the tests for these cards: %s. Call list_test_targets with its cards argument set to exactly these ids: %s. If the reply says some cards were left out, call it again for those ids only; never guess a card's interface. Read the job and the targets, then save the tests of the cards you have read in one save_tests call, and go on with the rest." % (", ".join(ids), json.dumps(list(ids)))
            + ((" The builder changed these cards to answer the notes you left: %s. Read them again and save all their tests again. Leave a note again only for a case that is still unclear." % ", ".join(again)) if again else ""))

def disputes_message(rows):
    """what the test writer is asked about the tests the builder disputed: each test and the builder's reason, and nothing about how the cards were built"""
    out = ["The builder says these tests of yours are wrong. For each one, call answer_dispute with its id, the action (withdraw or keep) and one plain line why. Read the card first with list_test_targets (cards set to the card's id) and judge the test only against what that interface promises.",
           "- withdraw: the test expected something the interface does not promise, or it broke a rule of the test harness (see your instructions). You may add one corrected test for the same case as the replacement of that call.",
           "- keep: the interface does promise what the test expects. The test then stays, and the user decides between you and the builder.",
           "Do not call save_tests in this pass. Answer every test below."]
    for t, d in rows:
        s = t.get("sample"); sl = t.get("slots") or {}
        out.append("\nTest id: %s\nCard: %s\nTest: %s%s\nSample: %s%s\nIt expects: %s\nThe builder's reason: %s" % (t["id"], t["card"], t["name"], (" (you wrote it to check: %s)" % t["why"]) if t.get("why") else "", json.dumps(s) if s else "none",
                   ("; slots set by the test: " + "; ".join("%s = %s" % (k, json.dumps(clip(v, 200))) for k, v in sl.items())) if sl else "", TK.expected_text(t["expect"]), clip(d.get("why"), 600)))
    return "\n".join(out)

def validate_loop(j, L):
    td = tests_dir(j)
    def stage(name, **kw): L["stage"] = dict({"name": name, "round": L["round"]}, **kw); loop_persist(j, L)
    def end(state, reason=None):
        try:
            try: tot = tk_view(j)["totals"]; L["counts"] = {"tests": tot["tests"], "passed": tot["pass"], "failed": tot["fail"], "disputed": tot["disputed"], "stale": tot["stale"]}
            except Exception: pass
            L.update(state=state, reason=reason, stage=None, ended=datetime.now().isoformat(timespec="seconds"))
            try: loop_persist(j, L)
            except Exception: pass
        finally: L["active"] = False   # even when the file could not be written, the job is not left marked busy
    def pass_state(row, result):
        """None when the pass finished well; else the way the loop ends: (state, reason)"""
        if row.get("stopped") or L["stop"]: return "stopped", "Stopped."
        if row.get("deadline"): return "error", "A Claude pass was stopped after %s minutes, the limit for one pass (claude_max_minutes in settings.json)." % claude_limits(R.load_settings())[1]
        if hit_cap(result): return "stopped", "A Claude pass reached its spending cap ($%s for one pass)." % claude_limits(R.load_settings())[0]
        if row["is_error"]: return "error", "A Claude pass ended with an error: " + clip((result or {}).get("result") or "no answer", 200)
        return None
    try:
        tried = set(); notes_done = False; forced = set(); disputes_done = False
        if L.get("fixes") is False:   # the builder works outside the dashboard (gaiatree.py validate): no builder pass here; the tests it disputed since the last validation go to the test writer first, once
            notes_done = True; asked = TK.awaiting_writer(td)
            if asked:
                disputes_done = True; stage("reviewing", disputes=len(asked)); ids = [t["id"] for t, _ in asked]; DISPUTE_REVIEW[j.id] = set(ids)
                try: row, result, tid = loop_pass(j, L, "tests", disputes_message(asked))
                finally: DISPUTE_REVIEW.pop(j.id, None)
                bad = pass_state(row, result); dd = TK.disputes(td); tv = claude_turn_view(j, tid, False, "loop")
                gone = [k for k in ids if (dd.get(k + "~withdrawn") or {}).get("status") == "withdrawn"]; kept = [k for k in ids if (dd.get(k) or {}).get("writer_says") == "keep"]; names = {t["id"]: t["name"] for t, _ in asked}
                L["stages"].append({"kind": "disputes", "asked": len(ids), "withdrawn": [names[k] for k in gone], "kept": [names[k] for k in kept], "unanswered": [names[k] for k in ids if k not in gone and k not in kept], "reply": clip(tv["reply"], 1500)}); loop_persist(j, L)
                if bad: return end(*bad)
                if L["stop"]: return end("stopped", "Stopped.")
        while True:
            T = load_tree(j); saved = TK.load(td)
            need = [t for t in TK.all_targets(T, saved, tool_names(j)) if (t["needs_tests"] and (t["id"], t["interface_hash"]) not in tried) or (t["id"] in forced and ("forced", t["id"], t["interface_hash"]) not in tried)]
            if need:
                again = [t["id"] for t in need if t["id"] in forced]
                for t in need:
                    tried.add((t["id"], t["interface_hash"]))
                    if t["id"] in forced: tried.add(("forced", t["id"], t["interface_hash"]))
                forced.clear()
                want = list(need)   # the cards still to get tests; the test writer is asked once more for those it saved none for
                for attempt in (1, 2):
                    stage("writing"); mark = len(TK.SAVES.get(td, []))
                    row, result, tid = loop_pass(j, L, "tests", tests_message([t["id"] for t in want], again if attempt == 1 else [], attempt == 2))
                    bad = pass_state(row, result)
                    if bad: return end(*bad)
                    now = {}   # what this pass saved: card -> number of tests (never the tests that were there before)
                    for per in TK.SAVES.get(td, [])[mark:]: now.update(per)
                    noted = set()   # cards the writer saved an unsure note for in this pass: a note is a result too, the builder is asked about it next (the job stays not validated while their tests are missing)
                    for ns in TK.SAVED_NOTES.get(td, [])[mark:]: noted |= ns
                    miss = [t for t in want if not now.get(t["id"]) and t["id"] not in noted]; gstage = {"kind": "tests", "count": sum(now.get(t["id"], 0) for t in want), "cards": len(want) - len(miss), "wanted": len(want)}
                    if any(not now.get(t["id"]) and t["id"] in noted for t in want): gstage["noted_only"] = [t["name"] for t in want if not now.get(t["id"]) and t["id"] in noted]
                    if miss: gstage.update(missing=[t["name"] for t in miss], reply=clip(claude_turn_view(j, tid, False, "loop")["reply"] or "(no reply)", 1500))
                    L["stages"].append(gstage); loop_persist(j, L)
                    if not miss: break
                    if attempt == 2: return end("error", "The test writer saved no tests for: %s. It was asked twice. Its last reply: %s" % (", ".join(gstage["missing"]), clip(gstage["reply"], 300)))
                    want = miss
            if L["stop"]: return end("stopped", "Stopped.")
            if not notes_done:   # once per loop: the builder answers the cases the test writer could not decide, then the writer rewrites the tests of the cards that changed
                T = load_tree(j); opn = [u for u in TK.open_notes(TK.load(td)["unsure"]) if not u.get("asked")]
                if opn:
                    notes_done = True; TK.mark_asked(td); stage("answering", notes=len(opn))
                    before = tree_sig(T); files_before = tool_files_sig(j)
                    row, result, tid = loop_pass(j, L, "fix", notes_message(T, opn))
                    bad = pass_state(row, result); tv = claude_turn_view(j, tid, False, "loop"); T2 = load_tree(j)
                    ids = changed_card_ids(T, before, T2, files_before, tool_files_sig(j))
                    changed = changed_names(before, tree_sig(T2)) + changed_tool_files(files_before, tool_files_sig(j), T2)
                    L["stages"].append({"kind": "notes", "notes": len(opn), "changed": changed, "reply": clip(tv["reply"], 1500), "steps": tv["steps"][:40]}); loop_persist(j, L)
                    if bad: return end(*bad)
                    forced = {u["card"] for u in opn if u.get("card") in ids}
                    if forced: continue   # back to the top: the test writer rewrites the tests of the changed cards
            if not TK.load(td)["tests"]: return end("error", "The test writer saved no tests.")
            stage("testing")
            r = run_tests(j, None, L["stage"], lambda: L["stop"])
            if r is None: return end("stopped", "Stopped.")
            TK.save_result(td, r[0], r[1])
            nr = [x for x in r[0] if x["outcome"] == "noran"]
            if nr:   # a test that could not be run is not a failed test and never goes to the builder: it is run again, by itself, before anything else; if it still cannot run the loop stops and says so
                stage("testing"); r2 = run_tests(j, {x["card"] for x in nr}, L["stage"], lambda: L["stop"])
                if r2 is None: return end("stopped", "Stopped.")
                TK.save_result(td, r2[0], r2[1]); ids = {x["id"] for x in nr}; still = [x for x in r2[0] if x["id"] in ids and x["outcome"] == "noran"]
                if still: return end("error", "%s could not be run, even after a second try: %s. This is a problem with the program or this computer, not with the cards, so Claude was not asked to change anything. Run the validation again; if it keeps happening, restart the dashboard." % (plural_n(len(still), "test"), clip(still[0]["reason"], 300)))
                r = (r[0] + r2[0], r[1])
            bad = [x for x in r[0] if x["outcome"] == "error"]
            if bad: return end("error", "The local model did not answer: " + clip(bad[0]["reason"], 200))
            v = tk_view(j); fails = [x for x in v["tests"] if x["status"] == "fail"]; freeze_failures(j, fails)   # every finished round keeps its failures for a fix pass, the notes pass and the user's own asks too
            written = {x["card"] for x in v["tests"] if x["status"] != "stale" and x["made_by"] != "program"}
            L["untested"] = [c["name"] for c in v["cards"] + v["tool_cards"] if c["id"] not in written]
            problems = api_check(j)["problems"]; run = [x for x in v["tests"] if x["status"] not in ("stale", "not run")]
            L["problems"] = problems
            L["failing"] = [{"id": x["id"], "card_name": x["card_name"], "name": x["name"], "expected": x["expected"], "answered": x["answer"], "reason": x["reason"]} for x in fails]
            L["stages"].append({"kind": "round", "n": L["round"] + 1, "passed": sum(1 for x in run if (x["outcome"] if x["status"] == "disputed" else x["status"]) == "pass"), "total": len(run),
                                "failures": L["failing"], "stale": v["totals"]["stale"], "disputed": v["totals"]["disputed"], "problems": problems})
            if not fails and not problems:
                vd = tk_validity(j)   # validated only with enough current tests, a current result for each, no failures and no dispute waiting
                if vd["state"] == "validated_gaps": L["gaps"] = vd["gaps"]; return end("validated_gaps", vd["label"])
                return end("validated") if vd["state"] == "validated" else end("failing", vd["label"])
            if L.get("fixes") is False: return end("failing", ("%s failed" % plural_n(len(fails), "test") + (" and the job check finds problems" if problems else "") if fails else "The job check finds problems") + ". The builder fixes them outside the dashboard, then validates again.")
            if L["round"] >= L["fix_rounds"]: return end("failing", "%d tests still fail after %d fix rounds." % (len(fails), L["fix_rounds"]) if fails else "The job check still finds problems after %d fix rounds." % L["fix_rounds"])
            if L["stop"]: return end("stopped", "Stopped.")
            L["round"] += 1; stage("fixing"); freeze_failures(j, fails); before = tree_sig(load_tree(j)); disp = set(TK.disputes(td)); files_before = tool_files_sig(j)
            row, result, tid = loop_pass(j, L, "fix", fix_message(fails, problems))
            bad = pass_state(row, result)
            tv = claude_turn_view(j, tid, False, "loop")
            changed = changed_names(before, tree_sig(load_tree(j))) + changed_tool_files(files_before, tool_files_sig(j), load_tree(j))   # a fix to a tool or a sample is a change too
            L["stages"].append({"kind": "fix", "n": L["round"], "changed": changed, "reply": clip(tv["reply"], 1500), "steps": tv["steps"][:40]}); loop_persist(j, L)
            if bad: return end(*bad)
            if not changed and set(TK.disputes(td)) == disp:   # nothing changed and nothing disputed: the same tests would fail the same way, so more rounds only cost money
                return end("failing", ("%d tests still fail" % len(fails) if fails else "The job check still finds problems") + ": the builder changed no cards in fix round %d, so it stopped there." % L["round"])
            asked = TK.awaiting_writer(td)
            if asked and not disputes_done:   # once per loop: the test writer sees each disputed test with the builder's reason and withdraws it (it was wrong) or keeps it (then it waits for the user). The builder can never withdraw a test.
                disputes_done = True; stage("reviewing", disputes=len(asked)); ids = [t["id"] for t, _ in asked]; DISPUTE_REVIEW[j.id] = set(ids)
                try: row, result, tid = loop_pass(j, L, "tests", disputes_message(asked))
                finally: DISPUTE_REVIEW.pop(j.id, None)
                bad = pass_state(row, result); dd = TK.disputes(td); tv = claude_turn_view(j, tid, False, "loop")
                gone = [k for k in ids if (dd.get(k + "~withdrawn") or {}).get("status") == "withdrawn"]; kept = [k for k in ids if (dd.get(k) or {}).get("writer_says") == "keep"]
                names = {t["id"]: t["name"] for t, _ in asked}
                L["stages"].append({"kind": "disputes", "asked": len(ids), "withdrawn": [names[k] for k in gone], "kept": [names[k] for k in kept], "unanswered": [names[k] for k in ids if k not in gone and k not in kept], "reply": clip(tv["reply"], 1500)}); loop_persist(j, L)
                if bad: return end(*bad)
                if L["stop"]: return end("stopped", "Stopped.")
    except Exception as ex:
        end("error", "%s: %s" % (type(ex).__name__, ex))

def do_validate(j, b): return start_validate(j, last_turn_id(j), fixes=b.get("fixes") is not False)   # fixes false: gaiatree.py validate, whose builder fixes outside the dashboard

def api_validation(j):
    """the loop's live state (or the saved end state), plus the disputes that are open now"""
    L = LOOPS.get(j.id); d = loop_view(L) if L else read_json(os.path.join(tests_dir(j), "validation.json"), None)
    if not d: return None
    if not L and d.get("state") == "running": d = dict(d, state="stopped", reason="The dashboard was restarted while this was running.", stage=None)
    open_d = [{"id": r["id"], "name": r["name"], "card_name": r["card_name"], "why": (r["dispute"] or {}).get("why"), "writer_why": (r["dispute"] or {}).get("writer_why")} for r in tk_view(j)["tests"] if r["status"] == "disputed"]
    return dict(d, disputes=open_d)

def step_of(name, inp):
    inp = inp if isinstance(inp, dict) else {}
    f = os.path.basename(str(inp.get("file_path") or inp.get("path") or "").replace("\\", "/")) or "a file"
    if name == "Read": return "Read " + f
    if name in ("Edit", "Write"): return "Changed " + f
    if name in ("Glob", "Grep"): return "Searched the folder"
    if not name.startswith("mcp__gaiatree__"): return name
    k = name[len("mcp__gaiatree__"):]; card = inp.get("card") if isinstance(inp.get("card"), dict) else {}
    if k == "save_card": return "Saved the card " + str(card.get("label") or card.get("id") or "")
    if k == "save_cards": return "Saved %d cards" % len(inp.get("cards") or [])
    if k == "get_job": return "Looked at the job"
    if k == "set_job": return "Set the job's " + " and ".join(x for x in ("title", "first card") if inp.get({"title": "title", "first card": "start"}[x]) is not None)
    if k == "save_plan": return "Saved the list (%d things)" % len(inp.get("things") or [])
    if k == "mark_built": return "Marked built: " + str(inp.get("name") or inp.get("id") or "")
    if k == "save_addon": return "Saved the add-on " + str(inp.get("name") or inp.get("id") or "")
    if k == "delete_addon": return "Deleted the add-on " + str(inp.get("id") or "")
    if k == "check_job": return "Checked the job"
    if k == "get_card": return "Read the card " + str(inp.get("id") or "")
    if k == "list_cards": return "Listed the cards"
    if k == "measure": return "Measured " + (str(inp["card"]) if inp.get("card") else "all cards")
    if k == "test_card": return "Tested the card " + str(inp.get("card") or "")
    if k == "delete_card": return "Deleted the card " + str(inp.get("id") or "")
    if k == "read_log": return "Read the log book"
    if k == "read_failures": return "Read the failing tests"
    if k == "list_functions": return "Listed the functions in tools.py"
    if k == "dispute_test": return "Disputed the test " + str(inp.get("id") or "")
    if k == "list_test_targets": return "Listed the cards to test"
    if k == "save_tests": return "Saved %d tests" % len(inp.get("tests") or [])
    if k == "save_sample": return "Saved the sample file %s for %s" % (inp.get("file") or "", inp.get("card") or "")
    if k == "read_sample": return "Read the sample file %s" % (inp.get("file") or "")
    return k

def pass_cost(j, tid, fallback):
    """this pass's own cost (Claude's result holds a running total for the whole conversation)"""
    try:
        for line in open(os.path.join(claude_dir(j), "passes.jsonl"), encoding="utf-8"):
            p = json.loads(line)
            if p.get("turn") == tid: return p.get("cost")
    except Exception: pass
    return fallback

_TURNS = {}   # turn file -> (size, working, view): a long pass is parsed again only when its file grew
def claude_turn_view(j, tid, working, sub="turns"):
    fp = os.path.join(claude_dir(j), sub, tid + ".jsonl")
    try: size = os.path.getsize(fp)
    except OSError: size = -1
    hit = _TURNS.get(fp)
    if hit and hit[0] == size and hit[1] == working: return hit[2]
    v = claude_turn_view_(j, tid, working, sub)
    _TURNS[fp] = (size, working, v)
    return v

def claude_turn_view_(j, tid, working, sub="turns"):
    t = {"id": tid, "message": "", "working": working, "steps": [], "reply": "", "error": None, "tokens": 0, "cost": 0, "seconds": 0, "stopped": False, "capped": False}
    pend, idx, last_text, res = [], {}, "", None
    try: lines = open(os.path.join(claude_dir(j), sub, tid + ".jsonl"), encoding="utf-8").read().splitlines()
    except Exception: return t
    for line in lines:
        try: m = json.loads(line)
        except Exception: continue
        ty = m.get("type")
        if ty == "gaiatree_start": t["message"] = m.get("message") or ""
        elif ty == "gaiatree_retry": t["steps"].append({"text": m.get("text"), "detail": ""}); res = None; pend = []
        elif ty == "gaiatree_error": t["error"] = m.get("text")
        elif ty == "gaiatree_stopped": t["stopped"] = True
        elif ty == "assistant":
            for c in (m.get("message") or {}).get("content") or []:
                if c.get("type") == "text" and (c.get("text") or "").strip(): pend.append(c["text"].strip()); last_text = c["text"].strip()
                elif c.get("type") == "tool_use":
                    for x in pend: t["steps"].append({"text": "Note: " + (x if len(x) < 160 else x[:157] + "..."), "detail": x if len(x) >= 160 else ""})
                    pend = []; idx[c.get("id")] = len(t["steps"]); t["steps"].append({"text": step_of(c.get("name") or "", c.get("input")), "detail": ""})
        elif ty == "user":
            for c in (m.get("message") or {}).get("content") or []:
                if c.get("type") == "tool_result" and c.get("tool_use_id") in idx:
                    body = c.get("content"); body = "".join(x.get("text", "") for x in body if isinstance(x, dict)) if isinstance(body, list) else str(body or "")
                    t["steps"][idx[c["tool_use_id"]]]["detail"] = body.strip()[:300]
        elif ty == "result": res = m
    if res:
        t["reply"] = str(res.get("result") or ""); u = res.get("usage") or {}
        t["tokens"] = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) + (u.get("output_tokens") or 0)
        t["cost"] = pass_cost(j, tid, res.get("total_cost_usd") or 0); t["seconds"] = round((res.get("duration_ms") or 0) / 1000.0, 1)
        if hit_cap(res):
            cap = R.load_settings().get("claude_max_usd")
            t["capped"] = True; t["error"] = "This pass ended at the spending cap" + (" ($%s for one pass)" % cap if cap else "") + ". What was built so far is saved. Send a message to carry on; the next pass starts with a fresh cap."; t["reply"] = ""
        elif res.get("is_error"): t["error"] = t["reply"] or "Claude reported an error."; t["reply"] = ""
    elif not working:
        t["reply"] = last_text
        if not t["stopped"] and not t["error"]:
            try: err = tail_text(os.path.join(claude_dir(j), sub, tid + ".err.txt")).strip()[-300:]
            except Exception: err = ""
            t["error"] = "Claude ended without an answer." + (" " + err if err else "")
    return t

def api_claude(j):
    st = CLAUDE.get(j.id) or {}; cur = st.get("turn") if st.get("working") else None
    try: ids = sorted(n[:-6] for n in os.listdir(os.path.join(claude_dir(j), "turns")) if n.endswith(".jsonl") and TURN_ID.match(n[:-6]))[-50:]
    except Exception: ids = []
    L = LOOPS.get(j.id); tr = TESTRUN.get(j.id) or {}
    return {"working": bool(cur) or bool(L and L.get("active")) or bool(tr.get("running")), "session": claude_session(j), "source": job_source(j), "plan": read_plan(j), "compiler": job_meta(j).get("compiler") is True, "turns": [claude_turn_view(j, i, i == cur) for i in ids],
            "loop": api_validation(j), "validity": api_validity(j), "tests_running": {"running": bool(tr.get("running")), "done": tr.get("done"), "total": tr.get("total")}}

def claude_rows(j):
    """the job's Claude passes as log book rows (same shape as a model call, plus kind, cost and the cached tokens)"""
    rows = []
    try:
        for line in open(os.path.join(claude_dir(j), "passes.jsonl"), encoding="utf-8"):
            try: p = json.loads(line)
            except Exception: continue
            role = p.get("role") or "build"
            rows.append({"t": p["t"], "run": p["turn"], "card": "Claude pass" + ("" if role == "build" else " (%s)" % {"tests": "writes tests", "fix": "fixes"}.get(role, role)), "role": role, "card_id": None, "kind": "claude", "estimate": None, "in": p["in"] + p["cache_new"], "cache_read": p["cache_read"],
                         "out": p["out"], "seconds": p["seconds"], "window": 0, "percent": None, "cost": p["cost"], "model": p["model"], "message": p["message"], "is_error": p["is_error"]})
    except Exception: pass
    return rows

# ---------- loops: one path of one job, one request and a schedule, run by the dashboard on the local model.
# No Claude is ever involved, and nothing here answers a gate: the scheduler only ever starts NEW runs (new_run + launch with no --answer).
# Times are the computer's local time, kept as ISO text without a zone. Every change is made with LOCK held and saved with an atomic replace.
SCHED = {"loops": []}
HM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
LATE_AFTER = 120          # seconds past a daily time before a run counts as late
HISTORY_KEEP = 200        # runs kept per loop
STOP_LIMIT = 3            # an "again" or "every" loop that stops this many times in a row is paused
TICK = 3                  # seconds between scheduler ticks

def loops_path(): return os.path.join(ARGS.jobs if ARGS.jobs else os.path.dirname(os.path.abspath(ARGS.runs)), "loops.json")
def sched_load():
    d = read_json(loops_path(), {}) or {}
    SCHED["loops"] = [L for L in d.get("loops") or [] if isinstance(L, dict) and L.get("id")]
def sched_save(): write_json_atomic(loops_path(), {"loops": SCHED["loops"]})
def now_dt(): return datetime.now().replace(microsecond=0)
def iso(d): return d.isoformat(timespec="seconds") if d else None
def when(s):
    try: return datetime.fromisoformat(s) if s else None
    except Exception: return None
def mins(s): m = HM.match(s); return int(m.group(1)) * 60 + int(m.group(2))
def at_time(day, s): m = mins(s); return day.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)
def get_loop(lid): return next((L for L in SCHED["loops"] if L.get("id") == lid), None)

def next_daily(sch, after):
    """the first time of day strictly after `after`"""
    t = at_time(after, sch["time"])
    return t if t > after else t + timedelta(days=1)

def in_window(sch, t):
    if not sch.get("from") or not sch.get("to"): return True
    x, a, b = t.hour * 60 + t.minute, mins(sch["from"]), mins(sch["to"])
    return (a <= x <= b) if a <= b else (x >= a or x <= b)

def clamp_window(sch, t):
    """t, or the next opening of the from-to window when t falls outside it"""
    if in_window(sch, t): return t
    s = at_time(t, sch["from"])
    return s if s > t else s + timedelta(days=1)

def first_next(sch, now):
    """when a new (or edited) loop first runs"""
    k = sch["kind"]
    if k == "daily": return next_daily(sch, now)
    if k == "every": return clamp_window(sch, now + timedelta(minutes=sch["minutes"]))
    if k == "again": return now + timedelta(seconds=sch.get("gap_seconds", 60))
    return None

def next_after_run(sch, started, ended):
    """when the loop runs next, once a run that began at `started` has ended at `ended`"""
    k = sch["kind"]
    if k == "daily": return next_daily(sch, ended)
    if k == "every": return clamp_window(sch, max(started + timedelta(minutes=sch["minutes"]), ended))
    if k == "again": return ended + timedelta(seconds=sch.get("gap_seconds", 60))
    return None

def clean_schedule(sch, self_id=None):
    """-> (schedule, error)"""
    if not isinstance(sch, dict): return None, "Pick how often it runs."
    k = sch.get("kind")
    if k == "daily":
        t = str(sch.get("time") or "").strip()
        if not HM.match(t): return None, "The daily time must look like 06:30 or 18:05."
        return {"kind": "daily", "time": "%02d:%02d" % divmod(mins(t), 60)}, None
    if k == "every":
        try: n = int(sch.get("minutes"))
        except (TypeError, ValueError): return None, "Minutes must be a whole number of 1 or more."
        if n < 1 or n > 10080: return None, "Minutes must be between 1 and 10080."
        out = {"kind": "every", "minutes": n}; f, to = str(sch.get("from") or "").strip(), str(sch.get("to") or "").strip()
        if f or to:
            if not (HM.match(f) and HM.match(to)): return None, "Give both the from and the to time (like 08:00 and 22:00), or neither."
            if mins(f) == mins(to): return None, "The from and to times must differ."
            out["from"], out["to"] = "%02d:%02d" % divmod(mins(f), 60), "%02d:%02d" % divmod(mins(to), 60)
        return out, None
    if k == "again":
        try: g = int(sch.get("gap_seconds", 60))
        except (TypeError, ValueError): return None, "The gap must be a whole number of seconds."
        if g < 0 or g > 86400: return None, "The gap must be between 0 and 86400 seconds."
        return {"kind": "again", "gap_seconds": g}, None
    if k == "after":
        other = get_loop(str(sch.get("loop") or ""))
        if other is None: return None, "Pick the loop it follows."
        if other["id"] == self_id: return None, "A loop cannot follow itself."
        seen = {self_id}; cur = other
        while cur and (cur.get("schedule") or {}).get("kind") == "after":   # a ring of loops that follow each other would never stop
            if cur["id"] in seen: return None, "Those loops would follow each other in a ring."
            seen.add(cur["id"]); cur = get_loop(cur["schedule"].get("loop"))
        return {"kind": "after", "loop": other["id"]}, None
    return None, "Pick how often it runs."

def path_cards(j):
    T = load_tree(j); return T, [b for b in T["blocks"] if b.get("kind") == "path"]

def clean_loop(b, cur=None):
    """the fields of a loop from a request body (checked against the jobs on disk) -> (fields, error). cur: the loop being edited"""
    f = {}
    name = str(b.get("name") if "name" in b else (cur or {}).get("name") or "").strip()
    if not name: return None, "Give the loop a name."
    f["name"] = name[:80]
    jid = str(b.get("job") if "job" in b else (cur or {}).get("job") or "")
    j = get_job(jid)
    if j is None: return None, "Pick a job that exists."
    f["job"] = jid
    start = str(b.get("start") if "start" in b else (cur or {}).get("start") or "").strip()
    T, paths = path_cards(j)
    if not T["blocks"] or not T["start"]: return None, "That job has no cards yet, so there is nothing to run."
    if start and start not in {p["id"] for p in paths}: return None, "That path card is not in the job."
    f["start"] = start
    req = b.get("request") if "request" in b else (cur or {}).get("request")
    if not isinstance(req, str): req = ""
    if len(req) > 4000: return None, "The request is too long."
    f["request"] = req
    lv = b["values"] if "values" in b else (cur or {}).get("values")
    lv, verr = clean_values(lv)
    if verr: return None, verr
    f["values"] = lv or {}
    sch, err = clean_schedule(b["schedule"] if "schedule" in b else (cur or {}).get("schedule"), (cur or {}).get("id"))
    if err: return None, err
    f["schedule"] = sch
    return f, None

def run_alive(j, rid):
    """the runner of a run is going: started by this server, or (after a restart) found by the process id saved at launch"""
    if alive(j, rid): return True
    if (j.id, rid) in PROCS: return False
    try: pid = int(open(os.path.join(run_dir(j, rid), "pid.txt"), encoding="utf-8").read().strip())
    except Exception: return False
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32; k.OpenProcess.restype = ctypes.c_void_p
            hnd = k.OpenProcess(0x1000, False, pid)
            if not hnd: return False
            code = ctypes.c_ulong(0); ok = k.GetExitCodeProcess(ctypes.c_void_p(hnd), ctypes.byref(code)); k.CloseHandle(ctypes.c_void_p(hnd))
            return bool(ok) and code.value == 259
        except Exception: return False
    try: os.kill(pid, 0); return True
    except Exception: return False

def loop_run_view(L):
    """-> (job, run view or None, running?) for the loop's active run"""
    a = L.get("active"); j = get_job(a["job"]) if a else None
    if not j: return None, None, False
    v = run_view(j, a["run"]); alv = run_alive(j, a["run"])
    return j, v, alv

def one_line(x, n=200): x = " ".join(str(x or "").split()); return x if len(x) <= n else x[:n - 3] + "..."

def sched_pause(L, why):
    L["paused"] = True; L["pause_reason"] = why

def sched_finish(L, j, v, now):
    """a loop's run has ended (finished or stopped): record it and set the next time"""
    a = L["active"]; ev = v["events"] if v else []; st = v["status"] if v else "no steps"; meta = v["meta"] if v else {}
    fin = st == "finished"; started = when(meta.get("started")) or now; ended = (when(ev[-1].get("t")) if ev else None) or now
    if fin:
        says = [e for e in ev if e.get("kind") == "say" and str(e.get("result") or "").strip()]
        notes = [e for e in ev if str(e.get("note") or "").strip()]
        line = one_line(says[-1]["result"] if says else notes[-1]["note"] if notes else "finished")
    else:
        why = ("you stopped it" if st == "stopped" else "it was cut off before it finished" if st in ("ended", "no steps") else
               one_line((next((e for e in reversed(ev) if e.get("kind") == "stop"), {}) or {}).get("note") or "it stopped and needs you").rstrip(". ")) if v else "the run folder is gone"
        line = "Stopped: " + why
    if a.get("late"): line += " (late)"
    tot = totals(ev)
    row = {"run": a["run"], "job": a["job"], "started": iso(started), "ended": iso(ended), "status": "finished" if fin else "stopped", "line": line, "seconds": tot["seconds"], "tokens": tot["in"] + tot["out"], "late": bool(a.get("late"))}
    L["history"] = ([row] + (L.get("history") or []))[:HISTORY_KEEP]
    L["last"] = {"run": a["run"], "when": iso(ended), "status": row["status"], "line": line}
    c = L.setdefault("counts", {"runs": 0, "stopped": 0}); c["runs"] = c.get("runs", 0) + 1
    L["active"] = None; sch = L["schedule"]
    if fin: L["stops_in_row"] = 0; c["finished"] = c.get("finished", 0) + 1
    else: c["stopped"] = c.get("stopped", 0) + 1; L["stops_in_row"] = L.get("stops_in_row", 0) + 1
    L["next"] = iso(next_after_run(sch, started, ended)) if sch["kind"] != "after" else None
    if not fin and sch["kind"] in ("again", "every") and L["stops_in_row"] >= STOP_LIMIT: sched_pause(L, "stopped %d times in a row" % STOP_LIMIT)
    if fin:
        for B in SCHED["loops"]:   # a loop that follows this one runs once after each finished run
            if (B.get("schedule") or {}).get("loop") == L["id"] and B["schedule"].get("kind") == "after" and not B.get("paused") and not B.get("trigger"): B["trigger"] = iso(now)

def sched_update(L, now):
    """follow the loop's active run; True when something changed that must be saved"""
    a = L.get("active")
    if not a: return False
    j, v, alv = loop_run_view(L)
    if j is None: sched_finish(L, None, None, now); return True
    if alv or (v and v["status"] in ("running", "waiting")): return False   # still going, or at a gate: the loop waits on you and starts nothing new
    sched_finish(L, j, v, now); return True

def sched_check_targets(L):
    """pause a loop whose job, path card or followed loop no longer exists; True when changed"""
    if L.get("paused"): return False
    j = get_job(L["job"])
    if j is None: sched_pause(L, "its job no longer exists"); return True
    try: T = load_tree(j)
    except Exception: return False
    if L.get("start") and A.block_by(T, L["start"]) is None: sched_pause(L, "its path card no longer exists"); return True
    if not T["blocks"] or not T["start"]: sched_pause(L, "its job has no cards"); return True
    sch = L["schedule"]
    if sch["kind"] == "after" and get_loop(sch.get("loop")) is None: sched_pause(L, "the loop it follows was deleted"); return True
    return False

def due_at(L, now):
    """when this loop became due (a time at or before now), or None"""
    if L.get("paused") or L.get("active"): return None
    for k in ("queued", "trigger", "next"):
        t = when(L.get(k))
        if t and t <= now: return t
    return None

def sched_start(L, now):
    """starts the loop's run, the same way /run starts one. Never anything else: no answer is ever sent to a gate from here"""
    j = get_job(L["job"]); T = load_tree(j); start = L.get("start") or T["start"]
    t = when(L.get("next")); late = bool(L.pop("late_flag", False)) or (L["schedule"]["kind"] == "daily" and not L.get("queued") and t is not None and (now - t).total_seconds() > LATE_AFTER)
    rid, meta = new_run(j, {"kind": "run", "start": start, "request": L.get("request") or "", "stopped": False, "loop": L["id"], "late": late})
    L["active"] = {"run": rid, "job": j.id, "late": late, "started": iso(now)}
    L["queued"] = None; L["trigger"] = None
    more = ["--values", json.dumps(L["values"], ensure_ascii=False)] if L.get("values") else []
    launch(j, rid, [os.path.join(run_dir(j, rid), "state.json"), start, "--request", L.get("request") or ""] + more)

def sched_tick():
    with LOCK:
        now = now_dt(); changed = False
        for L in SCHED["loops"]:
            changed |= sched_update(L, now)
            changed |= sched_check_targets(L)
        orphan = any(L.get("active") and loop_run_view(L)[2] for L in SCHED["loops"])
        if not any_alive() and not claude_working() and not tests_busy() and not orphan:
            cands = [(0 if L.get("queued") else 1, due, L) for L in SCHED["loops"] for due in [due_at(L, now)] if due]
            if cands:
                cands.sort(key=lambda x: (x[0], x[1]))
                try: sched_start(cands[0][2], now)
                except Exception as ex: sched_pause(cands[0][2], "it could not start (%s)" % one_line(ex, 80))
                changed = True
        if changed: sched_save()

def sched_startup():
    """after a restart: a daily time that passed while the dashboard was off runs once (marked late) when the loop has not run today"""
    with LOCK:
        now = now_dt()
        for L in SCHED["loops"]:
            sch = L.get("schedule") or {}
            if sch.get("kind") != "daily" or L.get("paused") or L.get("active"): continue
            slot = at_time(now, sch["time"]); ran_today = bool(when((L.get("last") or {}).get("when")) and when(L["last"]["when"]).date() == now.date())
            if ran_today: L["next"] = iso(next_daily(sch, now) if slot <= now else slot)
            elif slot <= now: L["next"] = iso(now); L["late_flag"] = True
            else: L["next"] = iso(slot)
        sched_save()

def sched_thread():
    while True:
        time.sleep(TICK)
        try: reap(); sched_tick()
        except Exception as ex: print("scheduler: %s: %s" % (type(ex).__name__, ex), file=sys.stderr, flush=True)

def new_loop_id():
    n = int(time.time() * 1000); digits = "0123456789abcdefghijklmnopqrstuvwxyz"; s = ""
    while n: n, r = divmod(n, 36); s = digits[r] + s
    lid = "loop-" + s; k = 1
    while get_loop(lid): k += 1; lid = "loop-%s%d" % (s, k)
    return lid

def do_loop_create(b):
    with LOCK:
        f, err = clean_loop(b)
        if err: return 400, {"error": err}
        now = now_dt(); L = dict(f, id=new_loop_id(), paused=False, pause_reason=None, created=iso(now), last=None, counts={"runs": 0, "stopped": 0}, history=[], active=None,
                                 queued=None, trigger=None, stops_in_row=0, next=iso(first_next(f["schedule"], now)))
        SCHED["loops"].append(L); sched_save()
    return 200, {"id": L["id"]}

def do_loop_edit(lid, b):
    with LOCK:
        L = get_loop(lid)
        if not L: return 404, {"error": "No such loop."}
        f, err = clean_loop(b, L)
        if err: return 400, {"error": err}
        was = L.get("paused"); sch_changed = f["schedule"] != L["schedule"]; L.update(f)
        if "paused" in b:
            L["paused"] = bool(b["paused"])
            if L["paused"] and not was: L["pause_reason"] = "paused by you"
            if was and not L["paused"]: L["pause_reason"] = None; L["stops_in_row"] = 0; sch_changed = True   # resuming never runs a missed time
        if sch_changed or (was and not L["paused"]):
            L["next"] = iso(first_next(L["schedule"], now_dt())); L["late_flag"] = False
        sched_save()
    return 200, {"id": lid}

def do_loop_run(lid, b):
    with LOCK:
        L = get_loop(lid)
        if not L: return 404, {"error": "No such loop."}
        if L.get("active"): return 409, {"error": "This loop already has a run going."}
        if L.get("paused"): return 409, {"error": "This loop is paused. Resume it first."}
        L["queued"] = iso(now_dt()); sched_save()
    try: sched_tick()
    except Exception: pass
    return 200, {"queued": True}

def do_loop_delete(lid, b):
    with LOCK:
        L = get_loop(lid)
        if not L: return 404, {"error": "No such loop."}
        SCHED["loops"] = [x for x in SCHED["loops"] if x["id"] != lid]; sched_save()   # a run it started keeps going like any run; the loops that followed it pause on the next tick
    return 200, {"deleted": lid}

def loop_state(L, now):
    """-> (state, run view, running?)"""
    if L.get("active"):
        j, v, alv = loop_run_view(L)
        if v and v["status"] == "waiting" and not alv: return "waiting", v, False
        return "running", v, True   # a run that has just ended counts as running until the next tick records it
    return ("paused" if L.get("paused") else "scheduled"), None, False

def steps_of(v): return len([e for e in (v or {}).get("events") or [] if e.get("kind") != "say"])

def week_counts(now):
    cut = now - timedelta(days=7); runs = stopped = 0
    for L in SCHED["loops"]:
        for r in L.get("history") or []:
            t = when(r.get("ended"))
            if t and t >= cut: runs += 1; stopped += 1 if r["status"] == "stopped" else 0
    return {"runs": runs, "stopped": stopped, "claude_cost": 0}

def api_loops():
    with LOCK:
        now = now_dt(); out = []; running = waiting = None; ups = []
        for L in SCHED["loops"]:
            st, v, _ = loop_state(L, now); j = get_job(L["job"]); w = None
            if v and v.get("waiting"): w = one_line(v["waiting"].get("say") or v["waiting"].get("label"), 120)
            nxt = L.get("queued") or L.get("trigger") or L.get("next")
            e = {k: L.get(k) for k in ("id", "name", "job", "start", "request", "values", "schedule", "paused", "pause_reason", "created", "last", "counts")}
            e.update(state=st, next=nxt if not L.get("paused") else None, job_title=(read_json(j.tree, {}) or {}).get("title") or j.id if j else None, waiting_for=w, run=(L.get("active") or {}).get("run"),
                     step=steps_of(v) if st == "running" else None, week=week_counts_one(L, now), stops_in_row=L.get("stops_in_row", 0))
            if st == "running" and not running: running = {"id": L["id"], "name": L["name"], "step": e["step"], "run": e["run"], "job": L["job"]}
            if st == "waiting" and not waiting: waiting = {"id": L["id"], "name": L["name"], "run": e["run"], "job": L["job"], "for": w or ""}
            if st == "scheduled" and nxt: ups.append((nxt, L["name"], L["id"], bool(L.get("queued") or L.get("trigger"))))
            out.append(e)
        ups.sort(); up = {"id": ups[0][2], "name": ups[0][1], "at": ups[0][0]} if ups else None
        return {"now": iso(now), "loops": out, "strip": {"running": running, "next": up, "waiting": waiting}, "week": week_counts(now)}

def week_counts_one(L, now):
    cut = now - timedelta(days=7); rs = [r for r in L.get("history") or [] if (when(r.get("ended")) or cut) >= cut]
    return {"runs": len(rs), "stopped": sum(1 for r in rs if r["status"] == "stopped"), "claude_cost": 0}

def api_loop_runs(lid):
    with LOCK:
        L = get_loop(lid)
        if not L: return 404, {"error": "No such loop."}
        out = []; st, v, _ = loop_state(L, now_dt())
        if st in ("running", "waiting") and v:
            a = L["active"]; out.append({"run": a["run"], "job": a["job"], "started": (v["meta"] or {}).get("started"), "status": st, "line": (one_line((v.get("waiting") or {}).get("say") or (v.get("waiting") or {}).get("label"), 120) if st == "waiting" else ""), "seconds": totals(v["events"])["seconds"], "tokens": None, "late": bool(a.get("late"))})
        return 200, {"runs": out + list(L.get("history") or [])}

# ---------- the web side
def page_bytes(name):
    """a page of the dashboard; the request token is put into it here, so only a page this server serves to this browser has it"""
    return read_file(name).replace(b"@@TOKEN@@", TOKEN.encode("ascii"))

# a short list of the setup facts the page's readiness panel shows
_READY = {"t": 0, "v": None}
def ready_status():
    """Claude Code installed and signed in, the local model server reachable, the model present. Checked at most every 20 seconds; nothing here starts a model or a pass."""
    if _READY["v"] and time.time() - _READY["t"] < 20: return _READY["v"]
    cfg = R.load_settings(); out = {"claude": {"installed": False, "signed_in": None, "version": None}, "model_server": {"reachable": False, "host": cfg.get("host"), "runtime": cfg.get("runtime") or "ollama"},
                                    "model": {"name": cfg.get("model"), "present": None, "window": cfg.get("window")}, "claude_max_usd": claude_limits(cfg)[0], "claude_max_minutes": claude_limits(cfg)[1], "claude_model": cfg.get("claude_model")}
    c = claude_check(); out["claude"]["installed"] = c["installed"]; out["claude"]["version"] = c["version"]
    if c["installed"]:
        try:
            r = subprocess.run([claude_exe(), "auth", "status"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=0x08000000 if os.name == "nt" else 0)
            out["claude"]["signed_in"] = bool(json.loads(r.stdout or "{}").get("loggedIn"))
        except Exception: out["claude"]["signed_in"] = None
    try:
        host = str(cfg.get("host") or "").rstrip("/"); key = cfg.get("api_key")
        if out["model_server"]["runtime"] == "ollama": names = [m.get("name") or m.get("model") for m in (LLM._call(host + "/api/tags", key=key, timeout=3).get("models") or [])]
        else: names = [m.get("id") for m in (LLM._call(host + "/v1/models", key=key, timeout=3).get("data") or [])]
        out["model_server"]["reachable"] = True; out["model"]["present"] = cfg.get("model") in names
    except Exception: pass
    _READY.update(t=time.time(), v=out)
    return out

def read_file(name):
    with open(os.path.join(HERE, name), "rb") as f: return f.read()

class H(BaseHTTPRequestHandler):
    server_version = PRODUCT
    def log_message(self, *a): pass
    def send(self, code, obj, ctype="application/json; charset=utf-8"):
        data = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store"); self.send_header("X-Frame-Options", "DENY"); self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'")
        self.end_headers(); self.wfile.write(data)
    def own_hosts(self):
        port = self.server.server_address[1]
        return ("127.0.0.1:%d" % port, "localhost:%d" % port)
    def host_ok(self):
        return (self.headers.get("Host") or "").strip().lower() in self.own_hosts()
    def origin_ok(self):
        """a request from a page carries an Origin; it must be this server's own address (a request with none comes from a tool, which has to show the token)"""
        o = self.headers.get("Origin")
        return o is None or o.strip().lower() in ["http://" + h for h in self.own_hosts()]
    def token_ok(self):
        """the token's role: 'full' (the page and the builder's tools), 'tests' (the test writer's tools, for TEST_ROUTES only) or None"""
        t = (self.headers.get(TOKEN_HEADER) or "").encode("utf-8", "replace")
        if hmac.compare_digest(t, TOKEN.encode("ascii")): return "full"
        for tok, jid in list(TEST_GRANTS.items()):   # a test writer's token works on its own job only, while its pass lasts
            if hmac.compare_digest(t, tok.encode("ascii")):
                m = re.match(r"^/api/job/([A-Za-z0-9._-]+)/(.+)$", self.path.split("?")[0])
                if m and m.group(1) == jid and (self.command, m.group(2)) in TEST_ROUTES: return "tests"
        return None
    def guard(self, api):
        """the checks every request passes first -> True when the request may go on (otherwise the answer is already sent)"""
        if not self.host_ok(): self.send(403, {"error": "Bad host."}); return False
        if not self.origin_ok(): self.send(403, {"error": "This request comes from another web page, so it was refused."}); return False
        self.token_role = self.token_ok() if api else None
        if api and self.token_role is None: self.send(403, {"error": "The request token is missing or wrong. Reload the page."}); return False
        return True
    def route(self, path):
        """returns (job or None, rest like 'tree' or 'run/<id>', is_job_path); the old job-less paths use the first job"""
        if path.startswith("/api/job/"):
            parts = path[len("/api/job/"):].split("/", 1)
            return get_job(parts[0]), (parts[1] if len(parts) > 1 else ""), True
        if path.startswith("/api/"): return default_job(), path[len("/api/"):], False
        return None, "", False
    def do_GET(self):
        path = self.path.split("?")[0]; query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if not self.guard(path.startswith("/api/")): return
        try:
            if path in ("/", "/index.html"): return self.send(200, page_bytes("index.html"), "text/html; charset=utf-8")
            if path == "/api/jobs": return self.send(200, api_jobs())
            if path == "/api/watch": return self.send(200, api_watch())
            if path == "/api/claude/check": return self.send(200, claude_check())
            if path == "/api/ready": return self.send(200, ready_status())
            if path == "/api/loops": return self.send(200, api_loops())
            m = re.match(r"^/api/loops/([A-Za-z0-9._-]+)/runs$", path)
            if m: code, obj = api_loop_runs(m.group(1)); return self.send(code, obj)
            j, rest, jp = self.route(path)
            if not path.startswith("/api/"): return self.send(404, {"error": "Not found."})
            if j is None: return self.send(404, {"error": "No such job."})
            if rest == "tree": return self.send(200, load_tree(j))
            if rest == "cards" and jp: return self.send(200, api_cards(j))
            if rest == "runs": return self.send(200, api_runs(j))
            if rest == "log": return self.send(200, api_log(j))
            if rest == "claude" and jp: return self.send(200, api_claude(j))
            if rest == "info" and jp: return self.send(200, api_info(j))
            if rest == "plan" and jp: return self.send(200, read_plan(j))
            if rest == "tests" and jp: return self.send(200, api_tests(j))
            if rest == "tests/targets" and jp: return self.send(200, api_test_targets(j, query))
            if rest == "samples/read" and jp: code, obj = api_sample_read(j, query); return self.send(code, obj)
            if rest == "tests/failures" and jp: return self.send(200, api_failures(j))
            if rest == "validation" and jp: return self.send(200, api_validation(j) or {})
            if rest == "validity" and jp: return self.send(200, api_validity(j))
            if rest == "check" and jp: return self.send(200, api_check(j))
            if rest == "tools/index" and jp: return self.send(200, api_tools_index(j))
            if rest.startswith("run/") and rest.endswith("/tree"):
                rid = rest[len("run/"):-len("/tree")]
                return self.send(200, run_tree(j, rid)) if RUN_ID.match(rid) and run_dir_ok(j, rid) else self.send(404, {"error": "No such run."})
            if rest.startswith("run/"):
                rid = rest[len("run/"):]
                v = run_view(j, rid) if RUN_ID.match(rid) and run_dir_ok(j, rid) else None
                return self.send(200, v) if v else self.send(404, {"error": "No such run."})
            return self.send(404, {"error": "Not found."})
        except Exception as ex: return self.send(500, {"error": "%s: %s" % (type(ex).__name__, ex)})
    def body_json(self):
        """-> (parsed body, None) or (None, (status, message)). Only the exact media type application/json is taken, so a page cannot send a body without the browser's preflight."""
        ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ct != "application/json": return None, (415, "Send JSON (Content-Type: application/json).")
        try: n = int(self.headers.get("Content-Length") or 0)
        except ValueError: return None, (400, "Bad Content-Length.")
        if n < 0 or n > MAX_BODY: return None, (413, "The request is too large.")
        try: body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except ValueError: return None, (400, "The body is not valid JSON.")
        if not isinstance(body, dict): return None, (400, "The body must be a JSON object.")
        return body, None
    def who(self):
        return "claude-tools" if (self.headers.get(CLIENT_HEADER) or "") == "claude-tools" else "page"
    def do_POST(self):
        if not self.guard(True): return
        try:
            body, bad = self.body_json()
            if bad: return self.send(bad[0], {"error": bad[1]})
            path = self.path.split("?")[0]
            if path == "/api/scan": code, obj = do_scan(body); return self.send(code, obj)
            if path == "/api/browse": code, obj = do_browse(body); return self.send(code, obj)
            if path == "/api/browser/open": code, obj = do_browser_open(self.who()); return self.send(code, obj)
            if path == "/api/jobs": code, obj = do_create_job(body, self.who()); return self.send(code, obj)
            if path == "/api/loops": code, obj = do_loop_create(body); return self.send(code, obj)
            m = re.match(r"^/api/loops/([A-Za-z0-9._-]+)(/run|/delete)?$", path)
            if m:
                fn = {None: do_loop_edit, "/run": do_loop_run, "/delete": do_loop_delete}[m.group(2)]
                code, obj = fn(m.group(1), body); return self.send(code, obj)
            j, rest, jp = self.route(path)
            if j is None: return self.send(404, {"error": "No such job."})
            fn = {"run": do_run, "answer": do_answer, "single": do_single, "stop": do_stop, "measure": do_measure if jp else None,
                  "set": do_set_job if jp else None, "grants": do_grants if jp else None, "plan": do_save_plan if jp else None, "plan/built": do_mark_built if jp else None, "cards/save": do_save_cards if jp else None, "samples/save": do_samples_save if jp else None,
                  "addon": do_save_addon if jp else None, "addon/delete": do_delete_addon if jp else None,
                  "tests/run": do_tests_run if jp else None, "tests/save": do_tests_save if jp else None, "tests/dispute": do_dispute if jp else None, "tests/dispute/resolve": do_dispute_resolve if jp else None, "tests/dispute/answer": do_dispute_answer if jp else None, "tests/note/settle": do_note_settle if jp else None,
                  "retry": do_retry if jp else None, "startover": do_startover if jp else None, "validate": do_validate if jp else None, "claude": do_claude if jp else None, "claude/stop": do_claude_stop if jp else None, "claude/new": do_claude_new if jp else None}.get(rest)
            if not fn: return self.send(404, {"error": "Not found."})
            if rest == "tests/note/settle" and self.who() != "page": return self.send(403, {"error": "Only the user, on the page, can leave a case untested."})
            if rest == "tests/dispute/answer" and self.token_role != "tests": return self.send(403, {"error": "Only the test writer, in the pass that reviews disputes, can answer a dispute. The builder cannot withdraw a test."})
            if rest == "grants" and self.who() != "page": return self.send(403, {"error": "Only the user, on the page, can change what a job's tools may do."})
            if self.who() == "page" and rest in ("measure",): body = dict(body, from_claude=False)   # only the Claude tools may say a call comes from Claude
            elif self.who() == "page" and rest == "single": body = dict(body, from_claude=False)
            code, obj = fn(j, body); return self.send(code, obj)
        except Exception as ex: return self.send(500, {"error": "%s: %s" % (type(ex).__name__, ex)})
    def do_PUT(self):
        if not self.guard(True): return
        try:
            body, bad = self.body_json()
            if bad: return self.send(bad[0], {"error": bad[1]})
            j, rest, jp = self.route(self.path.split("?")[0])
            if not jp or rest != "tree": return self.send(404, {"error": "Not found."})
            if j is None: return self.send(404, {"error": "No such job."})
            code, obj = do_put_tree(j, body, who=self.who()); return self.send(code, obj)
        except Exception as ex: return self.send(500, {"error": "%s: %s" % (type(ex).__name__, ex)})

_JOBS_LOCK = []
def lock_jobs_folder():
    """one dashboard per jobs folder: an operating-system lock on a file in it, held until this process ends (a crash frees it). A second dashboard on another port exits with a plain message."""
    path = os.path.join(ARGS.jobs or os.path.dirname(os.path.abspath(ARGS.runs)), ".gaiatree-server.lock")
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt; f.seek(0); msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl; fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("%s cannot start: another dashboard is already using this jobs folder (%s). Close it first. Nothing was changed." % (PRODUCT, os.path.dirname(path)))
    _JOBS_LOCK.append(f)

def open_when_ready():
    """opens the page in the default browser once the server really answers"""
    import http.client, webbrowser
    for _ in range(100):
        try:
            c = http.client.HTTPConnection("127.0.0.1", ARGS.port, timeout=2); c.request("GET", "/"); ok = c.getresponse().status == 200; c.close()
            if ok: webbrowser.open("http://127.0.0.1:%d/" % ARGS.port); return
        except Exception: pass
        time.sleep(0.2)

class Server(ThreadingHTTPServer):
    """the dashboard's socket: never shares its port (on Windows the default lets a second server bind a port that is already served)"""
    allow_reuse_address = False
    def server_bind(self):
        import socket
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"): self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

def reconcile_startup():
    """after a crash or a stop: a test loop saved as running, or a run that ended with no stop or gate, was cut off, because everything this server started goes down with it.
    They are marked interrupted, so nothing looks busy and the page says what happened."""
    for j in list_jobs():
        try:
            vp = os.path.join(tests_dir(j), "validation.json"); v = read_json(vp)
            if isinstance(v, dict) and v.get("state") == "running":
                v.update(state="stopped", reason="Interrupted: the dashboard stopped while this was running.", stage=None, ended=iso(now_dt())); write_json_atomic(vp, v)
            for rid in list_run_ids(j):
                mp = os.path.join(run_dir(j, rid), "meta.json"); meta = read_json(mp, {}) or {}
                if meta.get("kind") == "single" or meta.get("stopped") or meta.get("interrupted"): continue
                ev = read_events(j, rid); last = ev[-1] if ev else None
                if last and (last.get("kind") == "stop" or (last.get("kind") == "gate" and last.get("result") == "waiting")): continue
                if not run_alive(j, rid): meta["interrupted"] = True; write_json_atomic(mp, meta)
        except Exception as ex: print("startup check of %s: %s: %s" % (j.id, type(ex).__name__, ex), file=sys.stderr, flush=True)

def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs")
    ap.add_argument("--tree"); ap.add_argument("--tools"); ap.add_argument("--runs")
    ap.add_argument("--port", type=int, default=8940)
    ap.add_argument("--settings", help="a settings file to use instead of the one next to runner.py (for tests)")
    ap.add_argument("--open", action="store_true", help="open the page in the browser once the server answers")
    ARGS = ap.parse_args()
    if ARGS.settings: os.environ["GAIATREE_SETTINGS"] = os.path.abspath(ARGS.settings)
    if ARGS.jobs:
        ARGS.jobs = os.path.abspath(ARGS.jobs)
        if not os.path.isdir(ARGS.jobs): ap.error("the jobs folder does not exist: " + ARGS.jobs)
    elif ARGS.tree and ARGS.tools and ARGS.runs:
        ARGS.tree, ARGS.tools, ARGS.runs = [os.path.abspath(x) for x in (ARGS.tree, ARGS.tools, ARGS.runs)]
        os.makedirs(ARGS.runs, exist_ok=True)
    else: ap.error("give --jobs <dir>, or --tree, --tools and --runs")
    try: srv = Server(("127.0.0.1", ARGS.port), H)   # bind first: nothing below changes anything when the port is taken
    except OSError as ex: sys.exit("%s cannot start: port %d is not free (%s). Nothing was changed." % (PRODUCT, ARGS.port, ex))
    lock_jobs_folder()
    reconcile_startup(); sched_load(); sched_startup(); threading.Thread(target=sched_thread, daemon=True).start()
    import atexit, signal
    atexit.register(kill_all)
    for sig in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, sig):
            try: signal.signal(getattr(signal, sig), lambda *a: sys.exit(0))
            except Exception: pass
    print("%s dashboard on http://127.0.0.1:%d" % (PRODUCT, ARGS.port), flush=True)
    if ARGS.open: threading.Thread(target=open_when_ready, daemon=True).start()
    try: srv.serve_forever()
    except (KeyboardInterrupt, SystemExit): pass
    finally: kill_all()

if __name__ == "__main__":
    main()

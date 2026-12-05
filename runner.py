# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Walks a tree of cards. Knows no job: the cards come from a tree file, the tools from the job's own tools file.
#   tool step  -> the program runs the card's tool and follows the wire for the status it reports. No LLM call.
#   LLM card   -> the card's text is put together by assemble.py, sent to the local model, and the answer is checked.
#   gate       -> stops and waits for the user's answer (resume with --answer).
# usage: runner.py <tree.json> <tools dir> <state.json> <start card id> [--answer <word on one of the gate's wires>] [--note "the user's advice"]
#        [--keep-going card_id] [--resume-at card_id] [--events <file>] [--request "text"] [--gate-occurrence <n>] [--values '{"slot name": "text"}']
#   --resume-at: carry on a run that stopped and asked, from that card (the one that stopped), with the state the run had handed on
#   --values (a run): JSON object of slot name to text, run values for slots with who "you"; with --answer fill it answers a fill stop
#   --gate-occurrence: the occurrence id the run printed when it stopped (WAITING ... | occurrence n); the answer is refused if it names another stop
#        runner.py <tree.json> <tools dir> --single <card id> --values <json file> [--events <file>] [--request "text"]
#        runner.py <tree.json> <sandbox dir> --tool-test <spec.json>   (one tool step, called once in a sandbox with the guard on and no grants; see tool_test)
# settings.json (next to this file) holds the model, the host and the window; the values below are used if it is missing.
#   max_steps (default 200): the most cards one run may walk; past it the run stops with a clear message.
# A run is pinned to a revision: at its start the tree, the tools and job.json are copied to <run folder>\rev\ and every later process of
# that run (after a gate answer, --resume-at) uses that copy, never the job's current files.
# Every tool step is written to <run folder>\ledger.jsonl (started, then done). A card with "once": "run" (or "job", which uses
# <job folder>\ledger.jsonl and outlives runs) is never run twice for the same input: its recorded result is reused.
# Built tools run behind a guard (see install_guard): files only in the work folder, no programs, no network, unless job.json grants it.
# A tool step whose tool name starts with @ is a ready-made step (steps.py): its settings are the card's "set" field, its saved state is S["steps"][card id].
# It runs under the same guard, ledger and once rules as a tool from tools.py.
import json, sys, os, time, re, hashlib, types, threading, socket, argparse, urllib.parse, traceback, decimal
from datetime import datetime
if __name__ == "__main__": sys.dont_write_bytecode = True   # run as the program: leave no .pyc beside the code
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import assemble as A
import llm as LLM
import steps as ST
import browser as BR

DEFAULTS = {"model": "qwen3.5:9b-q4_K_M", "host": "http://127.0.0.1:11434", "window": 4096, "max_steps": 200}

def load_settings():
    s = dict(DEFAULTS)
    sf = os.environ.get("GAIATREE_SETTINGS") or os.path.join(HERE, "settings.json")
    for f in (sf, os.path.join(os.path.dirname(sf), "settings.local.json")):   # settings.local.json (never committed) is read after settings.json: a key or any personal setting goes there, its values win, a missing file is fine
        try: s.update(json.load(open(f, encoding="utf-8")))
        except Exception: pass
    return s

def card_kind(card):
    """path, tool, gate, pick or write (the LLM kinds), input"""
    if card.get("kind") in ("path", "input"): return card["kind"]
    if card.get("type") == "tool" or card.get("tool"): return "tool"
    if card.get("type") == "gate": return "gate"
    return "write" if card.get("type") == "write" else "pick"

# ---------- the engine's own file work (not subject to the guard below)
_TL = threading.local()
class engine_io:
    """Wrap the engine's own writes in this. The guard lets them through for this thread only; a thread a tool starts is still guarded."""
    def __enter__(self): _TL.d = getattr(_TL, "d", 0) + 1
    def __exit__(self, *e): _TL.d -= 1

def replace_file(tmp, path):
    """os.replace, tried again for a moment when Windows refuses it because another program has the file open (a sync client, antivirus, the search indexer)"""
    for k in range(40):
        try: return os.replace(tmp, path)
        except PermissionError:
            if k == 39: raise
            time.sleep(0.02 * (k + 1))

def atomic_write(path, text):
    """Writes to a temp file in the same folder, flushes it to disk, then replaces the target: a reader sees the old file or the new one, never half."""
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with engine_io():
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text); f.flush(); os.fsync(f.fileno())
            replace_file(tmp, path)
        except BaseException:
            try: os.remove(tmp)
            except OSError: pass
            raise

def atomic_json(path, obj): atomic_write(path, json.dumps(obj, indent=1, ensure_ascii=False))

def append_line(path, rec, sync=False):
    with engine_io():
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n"); f.flush()
            if sync: os.fsync(f.fileno())

# ---------- the guard: built tools run inside this
# This stops MISTAKES by honestly written tools (a path that climbs out of the work folder, a program started by accident, a call
# to the internet nobody asked for). It is an in-process audit hook: it does not stop hostile code, which can get around any
# check made inside its own process. For hostile code the answer is an operating-system boundary, not this.
GUARD = None
BLOCKS = []
class WindowStop(Exception):
    """A card that does not fit the context window. The run stops with these words as the reason."""

class CheckStop(WindowStop):
    """The job check (treecheck.py) found a problem, and the run stops at the card it belongs to (or at the start). Recorded the same way as a window stop: "error: " and the words."""

class Blocked(PermissionError):
    """A built tool tried something its job has no grant for. The message is shown in the run log as is."""

def _canon(p):
    if p is None or isinstance(p, int): return None
    try: return os.path.normcase(os.path.realpath(os.fsdecode(os.fspath(p))))
    except Exception: return None

def _under(p, roots):
    return any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) for r in roots)

def _remote_path(p):
    """True for a path on a network share or a Windows device (UNC, the device prefix, the extended UNC prefix): reading it can start network traffic"""
    if p is None or isinstance(p, int): return False
    try: s = os.fsdecode(os.fspath(p))
    except Exception: return False
    s = s.strip().replace("/", "\\")
    if not s.startswith("\\\\"): return False
    if s.startswith("\\\\?\\") and re.match(r"^[A-Za-z]:", s[4:]): return False   # an extended local path
    return True

def _prog(x):
    """a program's base name, lower case, without .exe and the like"""
    if isinstance(x, (list, tuple)): x = x[0] if x else ""
    x = os.fsdecode(x) if isinstance(x, (bytes, os.PathLike)) else str(x or "")
    x = x.strip()
    if x[:1] in "\"'": x = x[1:].split(x[0])[0]
    else: x = x.split(" ")[0] if not os.path.exists(x) else x
    b = os.path.basename(x.replace("\\", "/")).lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        if b.endswith(ext): b = b[:-len(ext)]
    return b

_WRITES = {"os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.truncate": (0,), "os.chmod": (0,), "os.chown": (0,), "os.utime": (0,),
           "os.mkfifo": (0,), "os.mknod": (0,), "os.rename": (0, 1), "os.link": (0, 1), "os.symlink": (1,),
           "shutil.copyfile": (1,), "shutil.copymode": (1,), "shutil.copystat": (1,), "shutil.copytree": (1,), "shutil.move": (0, 1),
           "shutil.rmtree": (0,), "shutil.chown": (0,), "shutil.make_archive": (0,), "shutil.unpack_archive": (1,),
           "tempfile.mkdtemp": (0,), "tempfile.mkstemp": ()}
_REGISTRY = ("winreg.CreateKey", "winreg.DeleteKey", "winreg.DeleteValue", "winreg.SetValue", "winreg.LoadKey", "winreg.SaveKey")
_PROC_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile", "winapi.CreateProcess", "_winapi.CreateProcess")
_NET_NAMES = ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex", "socket.gethostbyaddr", "socket.getnameinfo")
_NET_ADDR = ("socket.connect", "socket.bind", "socket.sendto")
_DIR_EVENTS = ("os.listdir", "os.scandir", "glob.glob")   # os.walk and pathlib's iterdir go through these

def _audit(event, args):
    G = GUARD
    if G is None or getattr(_TL, "d", 0): return
    try:
        if event == "open":
            path, mode, flags = args[0], args[1], args[2]
            w = False
            if isinstance(mode, str) and any(c in mode for c in "wax+"): w = True
            elif isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC): w = True
            if w: _check_write(G, path)
            elif not G["network"] and (_remote_path(path) or _remote_path(_canon(path))):
                _block("blocked: tried to read a network or device path without a network grant: " + os.fsdecode(os.fspath(path)))
        elif event == "sqlite3.connect":
            db = args[0] if args else None
            dbs = os.fsdecode(db) if isinstance(db, (bytes, os.PathLike)) else str(db or "")
            if dbs.strip() in ("", ":memory:") or dbs.startswith("file::memory:"): return
            if dbs.startswith("file:"):
                dbs = urllib.parse.unquote(urllib.parse.urlparse(dbs).path)
                if re.match(r"^/[A-Za-z]:", dbs): dbs = dbs[1:]
            _check_write(G, dbs)
        elif event in _DIR_EVENTS:   # a folder listing on a network or device path can start network traffic as a read can
            if not G["network"]:
                for p in ((args[0],) if event != "glob.glob" else (args[0], args[2] if len(args) > 2 else None)):
                    if _remote_path(p) or _remote_path(_canon(p)): _block("blocked: tried to read a network or device path without a network grant: " + os.fsdecode(os.fspath(p)))
        elif event in _REGISTRY:
            _block("blocked: tried to change the Windows registry (%s)" % event.split(".")[-1])
        elif event in _WRITES:
            for i in _WRITES[event]:
                if i < len(args): _check_write(G, args[i])
        elif event in _PROC_EVENTS:
            if event == "subprocess.Popen": who = args[0] or args[1]
            elif event == "os.system": who = args[0]
            elif event == "os.exec": who = args[0]
            elif event == "os.spawn": who = args[1]
            elif event == "os.posix_spawn": who = args[0]
            elif event == "os.startfile": who = args[0]
            else:   # _winapi.CreateProcess: subprocess.Popen already checked and announced this one; a direct call is checked by its own name
                if getattr(_TL, "popen_ok", 0): _TL.popen_ok -= 1; return
                who = args[0] or args[1]
            name = _prog(who)
            if name not in G["programs"]: _block("blocked: tried to start a program that this job has no grant for: " + (name or "?"))
            if event == "subprocess.Popen": _TL.popen_ok = 1
        elif event in _NET_NAMES or event in _NET_ADDR:
            if G["network"]: return
            if event in _NET_ADDR:
                ad = args[1]
                host, port = (ad[0], ad[1]) if isinstance(ad, tuple) and len(ad) >= 2 else (ad, None)
                _block("blocked: tried to use the network without a grant: %s%s" % (host, "" if port is None else ":%s" % port))
            host = args[0]
            host = os.fsdecode(host) if isinstance(host, bytes) else host
            _block("blocked: tried to use the network without a grant: " + str(host))
    except Blocked: raise
    except Exception: return   # the guard never breaks a tool by its own fault

def _block(msg):
    BLOCKS.append(msg); raise Blocked(msg)

def _engine_file(G, c):
    """True for a path that is, or is inside, a name the program keeps for itself directly in the job folder (the ledger, the done-list, their locks, job.json, tree.json, tools.py, the runs and the other control folders), whatever the work folders and grants are"""
    j = G.get("job")
    if not j or not _under(c, [j]) or c == j: return False
    first = os.path.relpath(c, j).split(os.sep)[0]
    return first.split(":")[0].rstrip(". ").lower() in CONTROL_NAMES   # (a name with a colon is a data stream of the same file on Windows)

def _check_write(G, p):
    c = _canon(p)
    if c is None: return
    if _engine_file(G, c):
        _block("blocked: tried to write outside the work folder (a file or folder the program keeps for itself): " + (os.fsdecode(os.fspath(p)) if not isinstance(p, int) else str(p)))
    if not _under(c, G["write"]):
        _block("blocked: tried to write outside the work folder: " + (os.fsdecode(os.fspath(p)) if not isinstance(p, int) else str(p)))

def _sqlite_authorizer(action, arg1, arg2, dbname, source):
    """every sqlite connection a tool opens: ATTACH of a database outside the write roots is refused (an in-memory or unnamed one is fine)"""
    import sqlite3
    G = GUARD
    if action != sqlite3.SQLITE_ATTACH or G is None or getattr(_TL, "d", 0): return sqlite3.SQLITE_OK
    if arg1 is None:   # the file name is an expression (a parameter, a join of texts): sqlite does not say which file it will be, so it cannot be checked
        BLOCKS.append("blocked: tried to write outside the work folder: an attached database whose file name is not written out in the statement")
        return sqlite3.SQLITE_DENY
    db = arg1.strip()
    if db in ("", ":memory:") or db.startswith("file::memory:"): return sqlite3.SQLITE_OK
    if db.startswith("file:"):
        db = urllib.parse.unquote(urllib.parse.urlparse(db).path)
        if re.match(r"^/[A-Za-z]:", db): db = db[1:]
    c = _canon(db)
    if c is not None and _engine_file(G, c):   # the same rule as _check_write: a file the program keeps for itself is never a tool's, whatever the grants are
        BLOCKS.append("blocked: tried to write outside the work folder (a file or folder the program keeps for itself): " + arg1)
        return sqlite3.SQLITE_DENY
    if c is not None and _under(c, G["write"]): return sqlite3.SQLITE_OK
    BLOCKS.append("blocked: tried to write outside the work folder: " + arg1)
    return sqlite3.SQLITE_DENY

def _wrap_sqlite():
    """sqlite3.connect (and the same function as sqlite3.dbapi2.connect) hands back connections with the authorizer above. A tool that reaches the low-level _sqlite3 module directly is not covered."""
    import sqlite3, sqlite3.dbapi2
    orig = sqlite3.connect
    def connect(*a, **k):
        c = orig(*a, **k)
        try: c.set_authorizer(_sqlite_authorizer)
        except Exception: pass
        return c
    connect.__doc__ = orig.__doc__
    sqlite3.connect = connect; sqlite3.dbapi2.connect = connect

def install_guard(job_dir, run_dir, cfg, allow, extra_work=()):
    """Turns the guard on for this process. Must be called before the job's tools.py is imported. Returns the line that lists the grants.
    The run's own folder is not a write root: the engine writes its records inside engine_io, a tool never does."""
    global GUARD
    sys.dont_write_bytecode = True
    roots = [os.path.join(job_dir, "work")] + list(extra_work)
    gw = []
    for w in (allow.get("write") or []):
        if isinstance(w, str) and w.strip(): gw.append(w if os.path.isabs(w) else os.path.join(job_dir, w))
    progs = {_prog(x) for x in (allow.get("programs") or []) if isinstance(x, str) and x.strip()}
    net = allow.get("network") is True
    GUARD = {"write": [_canon(r) or r for r in roots + gw], "programs": progs, "network": net, "job": _canon(job_dir) or job_dir}
    if not hasattr(sys, "_gaiatree_guard"):
        sys.addaudithook(_audit); sys._gaiatree_guard = True
        _wrap_sqlite()
    bg, _bp = BR.browser_grant(allow)
    shown, seen = [], set()   # the line lists each folder once: the job's own work folder first, then the others in a stable order; paths are compared the way the file system does (normcase: case-blind on Windows)
    for p in [os.path.join(job_dir, "work")] + sorted(list(extra_work) + gw, key=lambda x: (os.path.normcase(os.path.normpath(_canon(x) or x)), x)):
        k = os.path.normcase(os.path.normpath(_canon(p) or p))
        if k not in seen: seen.add(k); shown.append(p)
    return "GRANTS: write only in %s | programs: %s | network: %s | browser: %s (only the engine's own model calls, to %s, and the browser step's own page reads are outside the guard)" % (
        ", ".join(shown), ", ".join(sorted(progs)) or "none", "yes" if net else "no", BR.browser_text(bg), cfg["host"])

# ---------- the revision a run is pinned to
def _sha(b): return hashlib.sha256(b).hexdigest()

def snapshot(rev_dir, tree_path, tools_path, job_json):
    """Copies what a run executes into <run>\\rev. rev.json is written last: a folder without it is not a complete snapshot.
    The add-ons and attached text of a tree are inside tree.json (packages), so these files are everything a run executes."""
    files = {}
    with engine_io():
        os.makedirs(rev_dir, exist_ok=True)
        for name, src in (("tree.json", tree_path), ("tools.py", tools_path), ("job.json", job_json)):
            if src and os.path.exists(src):
                b = open(src, "rb").read(); files[name] = _sha(b)
                atomic_write_bytes(os.path.join(rev_dir, name), b)
    meta = {"created": datetime.now().isoformat(timespec="seconds"), "files": files, "id": _sha(json.dumps(files, sort_keys=True).encode())[:12]}
    atomic_json(os.path.join(rev_dir, "rev.json"), meta)
    return meta

def atomic_write_bytes(path, b):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with engine_io():
        with open(tmp, "wb") as f: f.write(b); f.flush(); os.fsync(f.fileno())
        replace_file(tmp, path)

def open_revision(rev_dir):
    """The snapshot's rev.json after checking that its files are still the ones recorded. None when there is no complete snapshot."""
    rj = os.path.join(rev_dir, "rev.json")
    if not os.path.exists(rj): return None
    meta = json.load(open(rj, encoding="utf-8"))
    for name, h in (meta.get("files") or {}).items():
        p = os.path.join(rev_dir, name)
        if not os.path.exists(p) or _sha(open(p, "rb").read()) != h: raise RuntimeError("the run's saved revision was changed (%s); the run will not continue from it" % name)
    return meta

def load_tools(real_path, source):
    """Runs the snapshot's source as a module whose __file__ is the job's real tools.py (tools find their work folder next to it)."""
    mod = types.ModuleType("job_tools"); mod.__file__ = real_path
    exec(compile(source, real_path, "exec"), mod.__dict__)
    return mod

# ---------- the ledger
def ledger_state(path, key):
    """('none'|'pending'|'done', record) for one key, read from the ledger file: the latest records win.
    pending = started and never finished, or failed after the function was entered (a block proves one operation was refused, not that nothing happened before it)."""
    st = ("none", None)
    if not os.path.exists(path): return st
    for line in open(path, encoding="utf-8", errors="replace"):
        try: r = json.loads(line)
        except Exception: continue   # a half-written last line
        if r.get("key") != key: continue
        k = r.get("rec")
        if k == "started": st = ("pending", r)
        elif k == "done": st = ("done", r)
        elif k == "failed": st = ("pending", r)   # once the tool function was entered, any failure (a block too) leaves it unknown whether the effect happened
        elif k == "resolved": st = ("done", r) if r.get("as") == "done" else ("none", r)
    return st

LOCK_WAIT = 30        # seconds a runner waits for another runner's ledger lock

class ledger_lock:
    """An interprocess lock around ledger lookup plus the started record: an operating-system lock on a file beside the ledger, held until this runner lets go
    or its process ends (a crash frees it), never taken over because of the file's age. After LOCK_WAIT seconds the wait ends with an error and the step is not run."""
    def __init__(self, ledger_path): self.path = ledger_path + ST.LOCK_SUFFIX; self.f = None
    def _try(self):
        with engine_io(): f = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt; f.seek(0); msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl; fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            f.close(); raise
        return f
    def __enter__(self):
        t0 = time.monotonic()   # elapsed time is measured on the monotonic clock: a changed system clock cannot cut the wait short or stretch it
        while True:
            try: self.f = self._try(); return self
            except OSError: pass   # held by another runner, or not openable right now: wait and try again
            if time.monotonic() - t0 > LOCK_WAIT: raise RuntimeError("another run holds the lock on the one-time ledger (%s); try again in a moment" % os.path.basename(self.path))
            time.sleep(0.05)
    def __exit__(self, *e):
        if self.f is not None:
            try:
                if os.name == "nt":
                    import msvcrt; self.f.seek(0); msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl; fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
            except OSError: pass
            try: self.f.close()
            except OSError: pass
            self.f = None

def current_allow(job_dir):
    """the grants in the job's job.json now: {} when the file is missing or unreadable (no grants)"""
    try: a = (json.load(open(os.path.join(job_dir, "job.json"), encoding="utf-8")).get("allow") or {})
    except Exception: return {}
    return a if isinstance(a, dict) else {}

def intersect_allow(snap, cur, job_dir):
    """no more than both the run's snapshot and the job's current job.json allow"""
    out = {}
    if snap.get("network") is True and cur.get("network") is True: out["network"] = True
    cp = {_prog(x) for x in (cur.get("programs") or []) if isinstance(x, str) and x.strip()}
    out["programs"] = [x for x in (snap.get("programs") or []) if isinstance(x, str) and x.strip() and _prog(x) in cp]
    def root(w): return _canon(w if os.path.isabs(w) else os.path.join(job_dir, w)) or w
    cw = [root(w) for w in (cur.get("write") or []) if isinstance(w, str) and w.strip()]
    out["write"] = []; seen = set()   # a folder both allow: the run's own grant when it is inside a current one, else the current folder when that is inside the run's grant (a parent narrowed to a child keeps the child)
    for w in (snap.get("write") or []):
        if not (isinstance(w, str) and w.strip()): continue
        for c in cw:
            keep = w if _under(root(w), [c]) else c if _under(c, [root(w)]) else None
            if keep is not None and (_canon(keep) or keep) not in seen: seen.add(_canon(keep) or keep); out["write"].append(keep)
    out["browser"] = BR.narrow_browser(snap.get("browser"), cur.get("browser"))   # the sites both cover, and for each switch the more careful value
    return out

def control_free(s):
    """True when s has no control characters (C0, DEL, C1). A newline is a control character too: callers that allow several lines split first."""
    return all(ord(c) >= 32 and not 0x7f <= ord(c) <= 0x9f for c in s)

# ---------- the answer of a card that fills several fields, and of a write card with more than one line
class _Num(str):
    """a number as the model wrote it"""

def _no_constant(x): raise ValueError("not a number: " + x)

def read_object(text):
    """the JSON object in a model's answer (a code fence, or words around the object, are tolerated) -> a dict, or None. Numbers come back as _Num, kept as written."""
    t = (text or "").strip(); cands = [t]
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S | re.I)
    if m: cands.append(m.group(1).strip())
    if "{" in t and "}" in t: cands.append(t[t.index("{"): t.rindex("}") + 1])
    for c in cands:
        try: v = json.loads(c, parse_float=_Num, parse_int=_Num, parse_constant=_no_constant)
        except ValueError: continue
        if isinstance(v, dict): return v
    return None

NUMBER_TEXT = re.compile(r"^-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$")
NUMBER_MAX_DIGITS = 40   # the size rule of a number field, in one place: at most this many digits in the number as written,
NUMBER_MAX_EXP = 99      # and a power of ten (e or E) from -99 to 99. NaN, infinities and anything else that is not plain digits are not numbers.

def number_value(text):
    """the exact value (a decimal.Decimal) of the text of a number field, or None when it is not a number the program accepts: the form of NUMBER_TEXT, at most
    NUMBER_MAX_DIGITS digits and a power of ten within plus or minus NUMBER_MAX_EXP. 2, 2.0 and 2.00 have the same value; nothing that differs does."""
    s = text.strip() if isinstance(text, str) else ""
    if not NUMBER_TEXT.match(s): return None
    mant, _, exp = s.lower().partition("e")
    if sum(c.isdigit() for c in mant) > NUMBER_MAX_DIGITS or len(exp.lstrip("+-").lstrip("0")) > 3: return None   # (an exponent of many digits is far too big; int() of it would be refused by Python)
    try:
        if abs(int(exp or 0)) > NUMBER_MAX_EXP: return None
        return decimal.Decimal(s)
    except (ValueError, decimal.InvalidOperation): return None

def fill_fields(card, text):
    """checks the answer of a card that fills fields -> (ok, values, problem). values: {field name: text} for every field in the card's order (an empty optional field is empty text; keys the card does not name are dropped).
    problem: in plain words, everything that is wrong, to tell the model."""
    obj = read_object(text)
    if obj is None: return False, None, "it is not a JSON object that has the fields"
    out, bad = {}, []
    for f in A.fields_of(card):
        nm, k = f["name"], f["kind"]; v = obj.get(nm)
        if isinstance(v, str) and not isinstance(v, _Num): v = v.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').strip()
        if v is None or v == "":
            if f["optional"]: out[nm] = ""
            else: bad.append("the field %s is %s" % (nm, "missing" if nm not in obj else "empty"))
            continue
        if k == "number":
            s = str(v) if isinstance(v, _Num) else (v.strip() if isinstance(v, str) else None)
            if s is not None and number_value(s) is not None: out[nm] = s
            elif s is not None and NUMBER_TEXT.match(s): bad.append("%s is too big or too long for a number here (at most %d digits and a power of ten from -%d to %d)" % (nm, NUMBER_MAX_DIGITS, NUMBER_MAX_EXP, NUMBER_MAX_EXP))
            else: bad.append("%s is not a number" % nm)
        elif k == "date":
            s = v if isinstance(v, str) and not isinstance(v, _Num) else ""
            try:
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s): raise ValueError(s)
                datetime.strptime(s, "%Y-%m-%d"); out[nm] = s
            except ValueError: bad.append("%s is not a real date written as YYYY-MM-DD" % nm)
        elif k == "choice":
            if isinstance(v, str) and not isinstance(v, _Num) and v in f["choices"]: out[nm] = v
            else: bad.append("%s is not one of: %s" % (nm, ", ".join(f["choices"])))
        elif k == "yesno":
            s = ("yes" if v else "no") if isinstance(v, bool) else (v.lower() if isinstance(v, str) else None)
            if s in ("yes", "no"): out[nm] = s
            else: bad.append("%s is not yes or no" % nm)
        else:
            if not isinstance(v, str) or isinstance(v, _Num): bad.append("%s is not text" % nm)
            elif "\n" in v: bad.append("%s is more than one line" % nm)
            elif not control_free(v): bad.append("%s has a control character (such as a tab); only plain text on one line is allowed" % nm)
            elif len(v.split()) > f["maxWords"]: bad.append("%s has %d words and the most allowed is %d" % (nm, len(v.split()), f["maxWords"]))
            elif any(ord(c) >= 0x2000 for c in v): bad.append("%s has an emoji or another symbol; only plain letters, numbers and punctuation are allowed" % nm)
            else: out[nm] = v
    return (not bad), (None if bad else out), "; ".join(bad)

def fills_line(got):
    """the filled fields on one line for the run log: name=value, an empty one shown as (empty)"""
    return "; ".join("%s=%s" % (k, v if v != "" else "(empty)") for k, v in (got or {}).items())

def lines_problem(card, ans):
    """a write card that may have several lines (lines above 1): what is wrong with the answer in plain words, or None"""
    n = A.lines_of(card); most = int(card.get("maxWords") or 12)
    if not ans: return "it is empty"
    rows = ans.split("\n")
    if len(rows) > n: return "it has %d lines and the most allowed is %d" % (len(rows), n)
    for i, r in enumerate(rows, 1):
        if not r.strip(): return "line %d is empty" % i
        if not control_free(r): return "line %d has a control character (such as a tab or carriage return); only plain text is allowed" % i
    if len(ans.split()) > most: return "it has %d words and the most allowed is %d" % (len(ans.split()), most)
    if any(ord(c) >= 0x2000 for c in ans): return "it has an emoji or another symbol; only plain letters, numbers and punctuation are allowed"
    return None

def skip_listed(S, card_id, slot):
    """was this optional field left empty earlier in the run? An entry is [card id, slot name]; an older state's text "id|slot" counts only when it matches this card and slot exactly"""
    for e in (S or {}).get("skipped") or []:
        if isinstance(e, (list, tuple)) and len(e) == 2 and e[0] == card_id and e[1] == slot: return True
        if isinstance(e, str) and e == "%s|%s" % (card_id, slot): return True
    return False

def skip_honored(S, card, slot):
    """a skip counts only for a slot that is optional on this card"""
    return slot.get("optional") is True and skip_listed(S, card["id"], slot["name"])

def step_ctx(job_dir, run_dir, card_id, state, allow=None, cfg=None, sandbox=None):
    """what a ready-made step (steps.py) is given besides its slots and settings. allow: the grants of this run (the browser step reads its sites); cfg: the settings; sandbox: the folder of a tool test (no browser is opened then)"""
    return {"job_dir": job_dir, "run_dir": run_dir, "card": card_id, "state": state, "io": engine_io, "lock": ledger_lock, "append": append_line,
            "browser": BR.browser_grant(allow)[0], "settings": cfg or {}, "sandbox": sandbox}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tree"); ap.add_argument("tools_dir")
    ap.add_argument("state", nargs="?"); ap.add_argument("start", nargs="?")
    ap.add_argument("--answer"); ap.add_argument("--note"); ap.add_argument("--keep-going"); ap.add_argument("--resume-at")
    ap.add_argument("--events"); ap.add_argument("--request"); ap.add_argument("--gate-occurrence", type=int)
    ap.add_argument("--single"); ap.add_argument("--values"); ap.add_argument("--tool-test")
    a = ap.parse_args()
    cfg = load_settings()
    if a.tool_test: return tool_test(a, cfg)
    answer, note, request = a.answer, a.note, a.request
    cur = {"card": None}
    T = None; S = None; tools = None
    job_dir = os.path.abspath(a.tools_dir)
    run_dir = os.path.dirname(os.path.abspath(a.state)) if a.state else None
    # A run works in the job's folder, as a tool test does in its sandbox: a tool's relative paths (its "work" folder) mean the same in a test,
    # a run from the dashboard, `gaiatree.py run` and an exported copy, whatever folder the run was started from.
    for k in ("tree", "state", "events"):
        if getattr(a, k): setattr(a, k, os.path.abspath(getattr(a, k)))
    if a.single and a.values: a.values = os.path.abspath(a.values)
    if os.environ.get("GAIATREE_SETTINGS"): os.environ["GAIATREE_SETTINGS"] = os.path.abspath(os.environ["GAIATREE_SETTINGS"])
    cfg["browser_profile"] = BR.profile_dir(cfg)
    browser_path = str(cfg.get("browser") or "auto").strip()
    if browser_path.lower() != "auto": cfg["browser"] = os.path.abspath(browser_path)
    os.chdir(job_dir)

    def event(card, kind, result, nxt=None, note_=None, llm=None, shows=None, extra=None):
        e = {"t": datetime.now().isoformat(timespec="seconds"), "card": card["id"] if card else None, "label": card["label"] if card else "",
             "kind": kind, "result": result, "next": nxt, "note": note_}
        if llm is not None:
            e["llm"] = llm
            if llm.get("stop") == "length":   # the server says the answer ended because it reached the answer room
                e["note"] = (note_ + "; " if note_ else "") + "the answer filled its answer room of %s tokens (it may be cut short)" % llm.get("room")
        if shows is not None: e["shows"] = shows
        if extra: e.update(extra)
        if a.events: append_line(a.events, e)

    def cut_note(card, what, before, after, cap):
        line = "%s cut to its cap: %d to %d characters (cap %s tokens of about 4 characters)" % (what, before, after, cap)
        print("%-22s %-10s %s" % (card["label"][:22], "cut", line), flush=True)
        if S is not None: S["log"].append("%-22s %-10s %s" % (card["label"][:22], "cut", line))
        return line

    def capped(card, values, request_text, cuts):
        """what is sent is limited to each slot's cap (tokens, about 4 characters each); the input card's cap limits the request"""
        inp = A.input_for(T, card)
        return A.prepare_sent(A.sent_slots(card), inp.get("cap") if inp else None, card.get("pick") == "data", values, request_text,
                              on_cut=lambda what, before, after, cap: cuts.append(cut_note(card, what, before, after, cap)))

    WIN = {"noted": False, "called": False}
    def held_window(card):
        """the window a card is held to: window in settings.json, or the window the model server says the model is loaded with when that is smaller.
        Returns (window, loaded window or None, where the number comes from in plain words). A difference is said once per run in the run's log."""
        setw = int(cfg["window"]); lw = None
        try: ask = LLM.runtime(cfg) != "ollama" or WIN["called"]   # Ollama loads the model with the window the engine asks for (num_ctx): before this process's first call its list says nothing about this run
        except ValueError: ask = False
        if ask:
            with engine_io(): lw = LLM.loaded_window(cfg)
        if lw and lw != setw and not (WIN["noted"] or (S is not None and S.get("window_noted"))):
            WIN["noted"] = True
            line = ("the model server says the model is loaded with a window of %d tokens, %s than the window of %d in settings.json; the cards are held to %d"
                    % (lw, "smaller" if lw < setw else "larger", setw, min(lw, setw)) + ("" if lw < setw else " (raise window in settings.json to use more)"))
            print("%-22s %-10s %s" % (card["label"][:22], "window", line), flush=True)
            if S is not None: S["log"].append("%-22s %-10s %s" % (card["label"][:22], "window", line)); S["window_noted"] = True
        if lw and lw < setw: return lw, lw, "the model is loaded with %d, settings.json says %d" % (lw, setw)
        return setw, lw, "window in settings.json"

    def count_card(card, messages, extra):
        """the size of what is about to be sent: exact when the server lays out and tokenizes the whole chat; else an estimate, with the system text as measured
        for this model when the tree holds counts for every fixed part of this card (T["counts"], made by the dashboard's Measure)"""
        with engine_io(): c = LLM.count(cfg, messages)
        if c["exact"] or c.get("tokenized_messages"): return c
        counts = A.counts_for(T, cfg); measured = {p.get("text"): p.get("tokens") for p in counts.get("parts") or []}
        oh = (counts.get("overhead") or {}).get(card["id"]); ps = A.parts(T, card)
        if oh is None or not ps or any(measured.get(p["text"]) is None for p in ps): return c
        fixed = sum(measured[p["text"]] for p in ps) + oh   # the system text and the markers of a system and a user message, measured for this model
        rest = sum((len(m["content"]) + 3) // 4 for m in messages[1:]) + (20 if extra else 0)
        return {"tokens": fixed + rest, "exact": False, "how": "estimate: the system text as measured for this model, about 4 characters a token for the rest"}

    def ask_llm(card, values, extra=None):
        cuts = []
        values, req = capped(card, values, request if A.input_for(T, card) else None, cuts)
        system = A.system_text(T, card)
        user = A.user_text(T, card, value=req if A.input_for(T, card) else None, values=values)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}] + (extra or [])
        room = A.answer_room(card); name = card.get("label") or card.get("id")
        if room <= 0:
            raise WindowStop("the card \"%s\" has an answer room of %d tokens; it must be above 0. Nothing was sent to the model" % (name, room))
        window, lw, wsrc = held_window(card)
        c = count_card(card, messages, extra)
        if c["tokens"] + room > window:   # never sent: a too-long request is stopped here, before any server could cut it
            raise WindowStop("the card \"%s\" is too big for the window: %s %d tokens of text (%s) plus %d for the answer, and the window is %d (%s). Nothing was sent to the model. Have the card made smaller, or raise the window if the model is loaded with more"
                             % (name, "exactly" if c["exact"] else "about", c["tokens"], "counted by the model server's tokenizer" if c["exact"] else "an estimate", room, window, wsrc))
        try:
            with engine_io():   # the engine's own call to the model server: the only place the guard lets the model address through; no tool code runs inside it
                r = LLM.chat(cfg, messages, room, **({"schema": A.fields_schema(card)} if A.fields_of(card) else {}))
        except LLM.TooLong as ex:
            got = ("it counted %d tokens and the model is loaded with %d" % (ex.tokens, ex.window) if ex.tokens is not None and ex.window is not None else "it said: " + ex.text)
            raise WindowStop("the model server refused the card \"%s\" as too long for the context the model is loaded with: %s (the engine counted %s %d tokens plus %d for the answer, against a window of %d). Nothing was used. Have the card made smaller, or set window in settings.json to what the model is really loaded with"
                             % (name, got, "exactly" if c["exact"] else "about", c["tokens"], room, window))
        WIN["called"] = True
        d = {"prompt_eval_count": r["in"], "eval_count": r["out"]}; secs = r["seconds"]
        raw = (r["text"] or "").strip()
        ans = raw if A.fields_of(card) else raw.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')   # a fills answer is JSON: its quotes stay as they are, each field's text is cleaned when it is read
        llm = {"in": d.get("prompt_eval_count"), "out": d.get("eval_count"), "seconds": secs, "window": window, "model": cfg["model"],
               "sent_system": system, "sent_user": user, "answer_raw": raw, "form_ok": None, "estimate": A.estimate(T, card, cfg),
               "count": c["tokens"], "count_exact": c["exact"], "count_how": c["how"], "room": room, "stop": r.get("stop")}
        if window != int(cfg["window"]) or lw: llm["window_settings"] = int(cfg["window"]); llm["window_loaded"] = lw
        if cuts: llm["cut"] = cuts
        if (llm["in"] or 0) + (llm["out"] or 0) > window:   # the server holds more than the window, and the card is larger than its size shows
            why = ("the model server counted %d tokens for the card \"%s\" (%d in, %d out), more than the window of %d (%s). The answer was not used. The card is larger than its size shows: have it made smaller, or set the window to what the model is really loaded with"
                   % ((llm["in"] or 0) + (llm["out"] or 0), name, llm["in"] or 0, llm["out"] or 0, window, wsrc))
            event(card, "write" if card.get("type") == "write" else "pick", ans, note_="not used: over the window", llm=llm)
            raise WindowStop(why)
        if A.fields_of(card):
            llm["form_forced"] = r.get("forced") is True
            if r.get("forced") is False:
                llm["form_note"] = "the model server refused the forced form; the card was asked without it and the fields were read from the text"
                print("%-22s %-10s %s" % (card["label"][:22], "form", "not forced: " + llm["form_note"]), flush=True)
                if S is not None: S["log"].append("%-22s %-10s %s" % (card["label"][:22], "form", "not forced: " + llm["form_note"]))
        return ans, llm, values

    def check_form(card, ans, values):
        """returns ok, and the value to hand on (write / data pick) or the index of the chosen wire (letter pick)"""
        nxt = [x for x in card.get("next") or [] if x]
        if card.get("type") == "write":
            if A.fields_of(card): ok, got, _w = fill_fields(card, ans); return ok, got
            if A.lines_of(card) > 1: return lines_problem(card, ans) is None, ans
            ok = bool(ans) and control_free(ans) and len(ans.split()) <= int(card.get("maxWords") or 12) and all(ord(c) < 0x2000 for c in ans)
            return ok, ans
        if card.get("pick") == "data":
            lines = [x for x in values[A.sent_slots(card)[0]["name"]].split("\n") if x.strip()]
            ok = ans.isascii() and ans.isdigit() and 1 <= int(ans) <= len(lines)
            return ok, (re.sub(r"^\d+\)\s*", "", lines[int(ans) - 1]) if ok else None)
        ok = len(ans) == 1 and ans in A.L[:len(nxt)]
        return ok, (A.L.index(ans) if ok else None)

    def form_problem(card, ans, values):
        """in plain words, what is wrong with the form of an answer (used to ask the model again)"""
        nxt = [x for x in card.get("next") or [] if x]
        if card.get("type") == "write":
            if A.fields_of(card): return fill_fields(card, ans)[2] or "it is not in the form the card asks for"
            if A.lines_of(card) > 1: return lines_problem(card, ans) or "it is not in the form the card asks for"
            most = int(card.get("maxWords") or 12)
            if not ans: return "it is empty"
            if "\n" in ans: return "it is more than one line"
            if not control_free(ans): return "it has a control character (such as a tab or carriage return); only plain text on one line is allowed"
            if len(ans.split()) > most: return "it has %d words and the most allowed is %d" % (len(ans.split()), most)
            if any(ord(c) >= 0x2000 for c in ans): return "it has an emoji or another symbol; only plain letters, numbers and punctuation are allowed"
            return "it is not in the form the card asks for"
        if card.get("pick") == "data":
            return "it is not just the number of one item on the list"
        return "it is not just one of the letters " + ", ".join(A.L[:len(nxt)])

    def ask_until_ok(card, values, tag=None):
        """asks the card; when the answer's form is wrong, tells the model what was wrong and asks again (settings: tries, default 3).
        Every try is its own event, so the log book counts all of its tokens. Returns the last answer and the values as sent (after caps)."""
        tries = max(1, int(cfg.get("tries", 3)))
        extra = None
        for n in range(tries):
            ans, llm, sent = ask_llm(card, values, extra)
            if S is not None: S["llm"].append({"card": card["id"], "in": llm["in"], "out": llm["out"], "s": llm["seconds"]})
            try: ok, got = check_form(card, ans, sent)
            except Exception: ok, got = False, None
            llm["form_ok"] = bool(ok)
            if ok or n == tries - 1: return ans, llm, ok, got, sent
            why = form_problem(card, ans, sent)
            print("%-22s %-10s %s" % (card["label"][:22], "LLM again", "wrong form (" + why + "), asking again | " + ans.replace("\n", " ")), flush=True)
            event(card, "write" if card.get("type") == "write" else "pick", ans, note_=(tag + "; " if tag else "") + "wrong form: " + why + ". Asked again.", llm=llm)
            extra = [{"role": "assistant", "content": llm["answer_raw"]},
                     {"role": "user", "content": "That answer is not in the right form: " + why + ". Answer again in the right form, with nothing else."}]

    def run_inner():
        nonlocal T, S, tools, answer, note
        # ---- single card test: one LLM card, given values, nothing saved
        if a.single:
            T = json.load(open(a.tree, encoding="utf-8"))
            card = A.block_by(T, a.single)
            if card is None: print("REFUSED: no card with id " + a.single); return 2
            if card_kind(card) not in ("pick", "write"): print("REFUSED: only an LLM card can be run alone; this one is a %s card." % card_kind(card)); return 2
            if not A.is_written(card): print("REFUSED: this card is not written yet."); return 2
            values = json.load(open(a.values, encoding="utf-8")) if a.values else {}
            cur["card"] = card
            def one(s): return values[s["name"]] if values.get(s["name"]) not in (None, "") else (s.get("value", "") if s.get("who") == "fixed" else "")
            try:
                ans, llm, ok, got1, _s = ask_until_ok(card, {s["name"]: one(s) for s in A.sent_slots(card)}, tag="single card test")
                event(card, "write" if card.get("type") == "write" else "pick", ans, note_="single card test", llm=llm, extra={"fields": got1} if (ok and A.fields_of(card)) else None)
                print("ANSWER: " + (fills_line(got1) if (ok and A.fields_of(card)) else ans) + " | %s in, %s out, %.2f s" % (llm["in"], llm["out"], llm["seconds"]))
                return 0
            except Exception as ex:
                event(card, "stop", "stop and ask you", note_="error: %s" % ex if isinstance(ex, WindowStop) else "error: %s: %s" % (type(ex).__name__, ex)); print("ERROR: %s" % ex); return 1

        if not a.state or not a.start: ap.error("state and start are needed unless --single is used")
        state_path, start = a.state, a.start
        resuming = bool(answer or a.resume_at)
        S = json.load(open(state_path, encoding="utf-8")) if os.path.exists(state_path) and resuming else {"at": start, "given": {}, "log": [], "llm": []}
        if a.resume_at: S["at"] = a.resume_at; S.pop("why", None); S.pop("gate", None)
        S.setdefault("step", 0); S.setdefault("values", {})
        # ---- the revision this run is pinned to
        rev_dir = os.path.join(run_dir, "rev")
        meta = open_revision(rev_dir) if resuming else None
        if resuming and S.get("rev_files") is not None:   # a run made by this version: its saved revision must be whole, or it does not continue
            if meta is None: raise RuntimeError("the run's saved revision (rev.json) is missing, so the run will not continue: it would be running files it was not started with")
            lost = [n for n in S["rev_files"] if n not in (meta.get("files") or {})]
            if not (meta.get("files") or {}) or lost: raise RuntimeError("the run's saved revision lacks %s, so the run will not continue" % (", ".join(lost) or "its files"))
        if meta is None:
            meta = snapshot(rev_dir, a.tree, os.path.join(job_dir, "tools.py"), os.path.join(job_dir, "job.json"))
            if resuming: print("NOTE: this run had no saved revision (started before they existed); pinned now to the files as they are.", flush=True)
            else: S["rev_files"] = sorted(meta["files"])
        S["rev"] = meta["id"]
        T = json.load(open(os.path.join(rev_dir, "tree.json"), encoding="utf-8"))
        real_tools = os.path.join(job_dir, "tools.py")
        tools_src = open(os.path.join(rev_dir, "tools.py"), encoding="utf-8").read() if os.path.exists(os.path.join(rev_dir, "tools.py")) else None
        allow = {}
        if os.path.exists(os.path.join(rev_dir, "job.json")):
            try: allow = (json.load(open(os.path.join(rev_dir, "job.json"), encoding="utf-8")).get("allow") or {})
            except Exception: allow = {}
            if not isinstance(allow, dict): allow = {}
        allow = intersect_allow(allow, current_allow(job_dir), job_dir)   # a grant taken back since the run started is gone; a new one is not picked up by a run that began without it
        ledger = os.path.join(run_dir, ST.LEDGER_FILE)
        job_ledger = os.path.join(job_dir, ST.LEDGER_FILE)
        max_steps = int(cfg.get("max_steps") or 200)
        # ---- the job check, once, on the pinned tree, before the first card. A problem that belongs to one card stops the run when that card is reached (the cards before it run as usual);
        # a problem that belongs to no one card stops it here. Warnings and notes never stop a run. Not asked for ran_ids (it only words a note).
        sys.modules.setdefault("runner", sys.modules[__name__])   # run as the program, treecheck.py must find THIS module and not load a second copy
        import treecheck as TC
        bd = T.get("budget") if isinstance(T.get("budget"), dict) else {}
        chk = TC.check_tree(T, tools_src or "", int(cfg["window"]), int(bd.get("window") or cfg["window"]), set(), browser_sites=BR.browser_grant(allow)[0]["sites"], use=cfg)
        outs = TC.all_outputs(T, tools_src or "")
        if chk["tree_level"]:
            raise CheckStop("the job check found %s that belongs to no one card, so the run did not start and nothing was run: %s" % ("a problem" if len(chk["tree_level"]) == 1 else "%d problems" % len(chk["tree_level"]), " ".join(chk["tree_level"])))

        def save():
            if tools is not None: S["tool_state"] = {k: v for k, v in getattr(tools, "STATE", {}).items() if isinstance(v, (str, int, list, dict))}
            atomic_json(state_path, S)
        def say(card, kind, text):
            line = "%-22s %-10s %s" % (card["label"][:22], kind, text)
            S["log"].append(line); print(line, flush=True)
        def slot_values(card, sent_only=False):
            out = {}
            for s in card.get("slots") or []:
                if sent_only and not s.get("send"): continue
                if s.get("who") == "fixed": out[s["name"]] = s.get("value", ""); continue
                if s.get("who") == "you":   # what the user gives: a handed-on value, else a run value (--values), else the card's own saved value
                    g = S["given"].get(s.get("from") or "", {})
                    src = A.block_by(T, s.get("from") or "")
                    if src is not None and card_kind(src) == "gate":   # only this gate's real answer from this run: never a run value, a fill answer or a saved value
                        out[s["name"]] = g[s["name"]] if isinstance(g.get(s["name"]), str) else ""; continue
                    if src is not None and card_kind(src) == "input":   # the request text of this run
                        out[s["name"]] = request if isinstance(request, str) else ""; continue
                    v = next((x for x in (g.get(s["name"]), S["values"].get(s["name"]), s.get("value")) if isinstance(x, str) and x.strip()), None)
                    if v is not None: out[s["name"]] = v; continue
                g = S["given"].get(s.get("from") or "", {})
                nm = s["name"]   # a key that starts with an underscore is the engine's own note (for example _note): never handed to a slot, named or not
                if s.get("who") == "you": out[nm] = g[nm] if (nm in g and not str(nm).startswith("_")) else next((v for k, v in g.items() if not str(k).startswith("_")), ""); continue
                out[nm] = taken(g, nm, s.get("take"), outs.get(s.get("from") or ""))
            return out
        def taken(g, nm, take, have):
            """the value a slot receives from the values the earlier card handed on (g; the engine's notes, keys that start with an underscore, are never handed on). have: the names that card can hand on, or None when they cannot be known.
            The wanted name is `take` when the slot has one, else the slot's own name; capital letters and spaces around it do not matter. A card that can hand on that name but did not this time gives an empty value, never another value.
            Only when the wanted name is one the card never declares (a tree from before `take`) does the slot get the first value, as it always did."""
            vals = {k: v for k, v in g.items() if not str(k).startswith("_")}
            want = take.strip() if isinstance(take, str) and take.strip() else None
            nn = TC.norm_name(want if want is not None else nm)
            if want is not None and want in vals: return vals[want]
            if want is None and nm in vals: return vals[nm]
            m = next((v for k, v in vals.items() if TC.norm_name(k) == nn), None)
            if m is not None or any(TC.norm_name(k) == nn for k in vals): return m if m is not None else ""
            if have is not None and nn in {TC.norm_name(x) for x in have}: return ""
            if want is not None: return ""   # take names a value the card does not hand on: the job check says so, and the slot is left empty
            return next(iter(vals.values()), "")
        def go(card, i): return [x for x in card.get("next") or [] if x][i]["to"]
        def fill(template, vals):
            """a template's {Slot name} blanks filled from vals (a blank with no value stays empty)"""
            return re.sub(r"\{([^{}]+)\}", lambda m: str(vals.get(m.group(1).strip(), "")), str(template))
        def wire_say(card, wire, handed=None):
            """when a wire has a say line, the assistant says it as the run follows the wire: the card's slots plus the values the card just handed on fill the blanks"""
            if not wire or not wire.get("say"): return
            vals = dict(slot_values(card))
            for k, v in (handed or {}).items():
                if not str(k).startswith("_"): vals[k] = v
            event(card, "say", fill(wire["say"], vals))
        def stop_here(card, why):
            say(card, "stop", why); S["why"] = why; S["at"] = "@ask"; save()
        def wait_here(card, kind, shows, say_text, buttons, extra=None):
            """stops the process and waits for an answer; the stop gets an occurrence id (the step number), kept in the state"""
            S["gate"] = dict({"occurrence": S["step"], "card": card["id"], "kind": kind}, **(extra or {}))
            S["step"] -= 1   # the stop is not a finished step: the answered card is the same step when the run continues
            save(); print("WAITING: " + card["label"] + " | " + json.dumps(shows, ensure_ascii=False) + " | occurrence %d" % S["gate"]["occurrence"], flush=True)
            if S["gate"].get("fields"):   # a stop that asks for values: the names to give (--answer fill --values), each with its question
                print("NEEDS: " + "; ".join(f["name"] + ((" (" + f["ask"] + ")") if f.get("ask") else "") + (" (optional)" if f.get("optional") else "") for f in S["gate"]["fields"]) + " | answer with --answer fill --values and exactly these names", flush=True)
            event(card, "gate", "waiting", shows=shows, extra={"say": say_text, "buttons": buttons, "occurrence": S["gate"]["occurrence"], "gate_kind": kind, **({"fields": S["gate"]["fields"]} if "fields" in S["gate"] else {})})
        def refuse(card, why):
            print("REFUSED: " + why, flush=True)
            g = S.get("gate") or {}
            event(card, "gate", "waiting", note_="answer refused: " + why, extra={"occurrence": g.get("occurrence"), "buttons": None})
            return 2

        def parse_values(txt, empty_ok=False):
            """--values: a JSON object of slot name to text. Returns (dict, problem). empty_ok: an answer to a fill stop may leave an optional field empty (the stop's own check says which)"""
            try: v = json.loads(txt)
            except Exception: return None, "--values is not valid JSON"
            if not isinstance(v, dict): return None, "--values must be a JSON object of slot name to text"
            for k, x in v.items():
                if not isinstance(x, str): return None, "the value for %s is not text" % k
                if not x.strip() and not empty_ok: return None, "the value for %s is empty" % k
                if not control_free(x.replace(chr(10), " ")): return None, "the value for %s has a control character" % k
            return v, None
        fill_now = answer is not None and (S.get("gate") or {}).get("kind") == "fill"
        vals_in, bad = (parse_values(a.values, fill_now) if a.values else ({}, None))
        if bad and not (answer is not None and (S.get("gate") or {}).get("kind") == "fill"): raise ValueError(bad)
        if answer is not None:
            g = S.get("gate")
            at = A.block_by(T, S["at"])
            if a.gate_occurrence is None: return refuse(at, "an answer must name the stop it is for (--gate-occurrence, the number the run printed when it stopped)")
            if not g or g.get("occurrence") != a.gate_occurrence or g.get("card") != S["at"]:
                return refuse(at, "the answer is for stop number %s, but this run is %s" % (a.gate_occurrence, ("waiting at stop number %s (card %s)" % (g.get("occurrence"), g.get("card"))) if g else "not waiting at a stop"))
            if g and g.get("card") != S["at"]: return refuse(at, "this run is waiting at card %s, not at %s" % (g.get("card"), S["at"]))
            if g and g.get("kind") == "fill":
                names = [f["name"] for f in g["fields"]]
                if answer != "fill": return refuse(at, "this stop needs the answer fill with --values")
                if bad: return refuse(at, bad)
                if set(vals_in) != set(names): return refuse(at, "the values must be exactly: %s (missing: %s; not asked: %s)" % (", ".join(names), ", ".join(n for n in names if n not in vals_in) or "none", ", ".join(k for k in vals_in if k not in names) or "none"))
                empty_req = [f["name"] for f in g["fields"] if not f.get("optional") and not (vals_in.get(f["name"]) or "").strip()]
                if empty_req: return refuse(at, "the value for %s is empty" % ", ".join(empty_req))
                for f in g["fields"]:   # an optional field left empty is not asked for again in this run
                    if f.get("optional") and not (vals_in.get(f["name"]) or "").strip():
                        if not skip_listed(S, g["card"], f["name"]): S.setdefault("skipped", []).append([g["card"], f["name"]])
                S.pop("gate", None); answer = None
        S["values"].update(vals_in)

        # ---- the guard goes on before the job's tools are imported
        if tools_src is not None or any(ST.is_ready(b) for b in T.get("blocks") or []):
            line = install_guard(job_dir, run_dir, cfg, allow, extra_work=work_folders(T, job_dir))
            print(line, flush=True); S["log"].append(line)
            tools = load_tools(real_tools, tools_src) if tools_src is not None else None
            if resuming and "tool_state" in S and hasattr(tools, "STATE"): tools.STATE.update(S["tool_state"])
        while True:
            if S["at"] in ("@end", "@ask"):
                fin = S["at"] == "@end"
                print("STOPPED: " + ("finished" if fin else "stop and ask you"))
                event(cur["card"], "stop", "finished" if fin else "stop and ask you", note_=None if fin else S.pop("why", None))
                save(); return 0
            card = A.block_by(T, S["at"]); cur["card"] = card
            if card is None:
                S["why"] = "no card with id " + str(S["at"]); S["at"] = "@ask"; continue
            if chk["by_card"].get(card["id"]):
                bad = chk["by_card"][card["id"]]
                raise CheckStop("the job check found %s on the card \"%s\" (%s), so nothing was run for this card (no tool call, no model call): %s" % ("a problem" if len(bad) == 1 else "%d problems" % len(bad), card.get("label") or card["id"], card["id"], " ".join(bad)))
            S["step"] += 1
            if S["step"] > max_steps:
                S["why"] = "the run stopped after %d steps, the limit (max_steps in settings.json); a loop in the tree may never end" % max_steps
                S["at"] = "@ask"; print("LIMIT: " + S["why"], flush=True); continue
            nxt = [x for x in card.get("next") or [] if x]
            kind = card_kind(card)
            if kind in ("tool", "pick", "write"):
                miss = [s for s in card.get("slots") or [] if s and s.get("who") == "you" and (A.block_by(T, s.get("from") or "") or {}).get("kind") != "input" and (A.block_by(T, s.get("from") or "") or {}).get("type") != "gate" and not (slot_values(card).get(s["name"]) or "").strip() and not skip_honored(S, card, s)]
                if miss:
                    names = [s["name"] for s in miss]
                    asked = all(isinstance(s.get("ask"), str) and s["ask"].strip() for s in miss)   # every field has its own question: the line says so without the slot names
                    # a field: the slot's name, the question the card asks for it (ask, when the card has one) and its cap (a cap only cuts what goes to the model, so a tool step's field has none)
                    wait_here(card, "fill", {}, "This step needs a few answers from you." if asked else "This step needs you to fill in: %s." % ", ".join(names), [],
                              {"fields": [{"name": s["name"], "cap": s.get("cap") if kind != "tool" else None, **({"ask": str(s["ask"]).strip()[:300]} if isinstance(s.get("ask"), str) and s["ask"].strip() else {}), **({"optional": True} if s.get("optional") is True else {})} for s in miss]}); return 0
            if kind == "path":
                to = go(card, 0)
                event(card, "path", "", nxt=A.next_label(T, nxt[0])); wire_say(card, nxt[0]); S["at"] = to; continue
            if kind == "input":
                wire_say(card, nxt[0] if nxt else None)
                S["at"] = go(card, 0); continue
            if kind == "tool":
                name = (card.get("tool") or {}).get("name")
                fn = getattr(tools, name, None) if (tools is not None and name) else None
                if ST.known(name):   # a ready-made step: its settings are checked before anything starts, and it never takes a function from tools.py
                    bad = ST.run_problems(card)
                    if bad: stop_here(card, "the ready-made step %s cannot run: %s" % (name, "; ".join(bad))); continue
                    fn = lambda sl, card=card, name=name: ST.run(name, sl, card.get("set"), step_ctx(job_dir, run_dir, card["id"], S.setdefault("steps", {}).setdefault(card["id"], {}), allow=allow, cfg=cfg))
                if fn is None:
                    stop_here(card, "this card is not written yet (no tool function%s)" % (" named " + name if name else "")); continue
                vin = slot_values(card)
                key = hashlib.sha256(json.dumps([card["id"], name, vin] + ([card.get("set")] if ST.known(name) else []), sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:20]
                once = card.get("once")
                if once not in (None, False, "", "run", "job"):
                    stop_here(card, 'the card\'s "once" must be "run" or "job", not %r' % (once,)); continue
                lpath = job_ledger if once == "job" else ledger
                status = vals = None
                lk = ledger_lock(lpath) if once else None   # lookup plus the started record are one step: no other runner can slip in between
                if lk: lk.__enter__()
                try:
                    if once:
                        st, rec = ledger_state(lpath, key)
                        if st == "pending":
                            g = S.get("gate")
                            if answer is not None and g and g.get("kind") == "uncertain" and g.get("card") == card["id"] and g.get("key") == key:
                                ans = answer.strip().lower().replace("_", " ")
                                if ans in ("done", "not done"):
                                    for lp in {lpath, ledger}:
                                        append_line(lp, {"t": datetime.now().isoformat(timespec="seconds"), "rec": "resolved", "step": S["step"], "card": card["id"], "tool": name, "key": key,
                                                         "as": "done" if ans == "done" else "not done", "status": "done_by_user", "values": {}}, sync=True)
                                    event(card, "gate", ans, note_="the user said this step was " + ans)
                                    answer = None; note = None; S.pop("gate", None)
                                    st, rec = ledger_state(lpath, key)
                                else:
                                    return refuse(card, "answer done or not done (not %r)" % answer)
                            else:
                                msg = ("The step \"%s\" (tool %s) started earlier and never recorded that it finished. It may or may not have happened. "
                                       "Was it done?" % (card["label"], name))
                                wait_here(card, "uncertain", {"step": card["label"], "tool": name}, msg,
                                          [{"label": "It was done", "answer": "done"}, {"label": "It was not done", "answer": "not done"}], {"key": key})
                                return 0
                        if st == "done":
                            status, vals = rec.get("status") or "done_by_user", dict(rec.get("values") or {})
                            append_line(ledger, {"t": datetime.now().isoformat(timespec="seconds"), "rec": "reused", "step": S["step"], "card": card["id"], "tool": name, "key": key, "status": status}, sync=True)
                            say(card, "tool", "already done earlier (%s), not repeated" % (rec.get("t") or "earlier"))
                            event(card, "tool", status, note_="already done earlier, not repeated")
                    if status is None:
                        now = lambda: datetime.now().isoformat(timespec="seconds")
                        for lp in {ledger, lpath}:
                            append_line(lp, {"t": now(), "rec": "started", "step": S["step"], "card": card["id"], "tool": name, "key": key}, sync=True)
                finally:
                    if lk: lk.__exit__(None, None, None)
                if status is None:
                    now = lambda: datetime.now().isoformat(timespec="seconds")
                    del BLOCKS[:]
                    try:
                        res = fn(vin)
                        if not (isinstance(res, (tuple, list)) and len(res) == 2 and isinstance(res[0], str) and isinstance(res[1], dict)):
                            raise TypeError("the tool must return (status, values): a word and a dict")
                        status, vals = res
                    except Exception as ex:
                        was_block = isinstance(ex, Blocked) or bool(BLOCKS)
                        msg = str(ex) if isinstance(ex, Blocked) else "the tool failed: %s: %s" % (type(ex).__name__, ex)
                        if BLOCKS and not isinstance(ex, Blocked): msg += " (it also tried: " + "; ".join(BLOCKS) + ")"
                        if once: msg += " (this step is marked one-time and was entered, so it may have done part of its work: trying it again will ask you whether it was done)"
                        for lp in {ledger, lpath}:
                            append_line(lp, {"t": now(), "rec": "failed", "step": S["step"], "card": card["id"], "tool": name, "key": key, "error": msg, "blocked": was_block and isinstance(ex, Blocked)}, sync=True)
                        say(card, "tool", "FAILED " + msg); event(card, "tool", "failed", note_=msg)
                        S["why"] = msg; S["at"] = "@ask"; save(); continue
                    for lp in {ledger, lpath}:
                        append_line(lp, {"t": now(), "rec": "done", "step": S["step"], "card": card["id"], "tool": name, "key": key, "status": status, "values": vals}, sync=True)
                    if BLOCKS: vals = dict(vals); vals["_note"] = ((vals.get("_note") + " | ") if vals.get("_note") else "") + "blocked inside the tool: " + "; ".join(BLOCKS)
                S["given"][card["id"]] = vals
                i = next((k for k, n in enumerate(nxt) if n.get("when") == status), None)
                if i is None: i = next((k for k, n in enumerate(nxt) if (n.get("when") or "").startswith(("anything else", "other"))), None)
                nl = A.next_label(T, nxt[i]) if i is not None else None
                say(card, "tool", "status " + status + (" | " + vals["_note"] if vals.get("_note") else "") + (" -> " + nl if nl else " -> no wire for that status"))
                event(card, "tool", status, nxt=nl, note_=vals.get("_note"))
                if i is not None: wire_say(card, nxt[i], vals)
                if i is None: S["at"] = "@ask"; S["why"] = "no wire for status " + status
                else: S["at"] = go(card, i)
                save(); continue
            if kind == "gate":
                if answer is None:
                    shows = slot_values(card)
                    buttons = [{"label": n["button"], "answer": n["answer"]} for n in nxt if n.get("button") and n.get("answer")]
                    wait_here(card, "gate", shows, fill(card["say"], shows) if card.get("say") else None, buttons); return 0
                S.pop("gate", None)
                # the user's advice is kept as a list, so a second round of advice does not lose the first
                # and it is one list for the whole run: every stop hands on the same advice, whichever stop it was given at
                if isinstance(S.get("advice"), dict): S["advice"] = [x for v in S["advice"].values() for x in v]
                notes = S.setdefault("advice", [])
                if note: notes.append(note)
                S["given"].setdefault(card["id"], {})["Your yes"] = answer
                for b in T["blocks"]:
                    if b.get("type") == "gate" and b.get("gives"): S["given"].setdefault(b["id"], {})[b["gives"][0]] = chr(10).join(notes)
                i = next((k for k, n in enumerate(nxt) if n.get("answer") and n["answer"] == answer), None)
                if i is None: i = next((k for k, n in enumerate(nxt) if answer in (n.get("when") or "").split()), None)
                nl = A.next_label(T, nxt[i]) if i is not None else None
                say(card, "you", "answered " + answer + (" with advice" if note else "") + (" -> " + nl if nl else ""))
                event(card, "gate", answer, nxt=nl, note_=note or None)
                if i is not None: wire_say(card, nxt[i], {"Your yes": answer})
                answer = None; note = None
                S["at"] = go(card, i) if i is not None else "@ask"
                if i is None: S["why"] = "no wire for that answer"
                save(); continue
            # an LLM card
            if not A.is_written(card):
                stop_here(card, "this card is not written yet (no instruction)"); continue
            values = slot_values(card, sent_only=True)
            ans, llm, ok, got, values = ask_until_ok(card, values)
            cost = "%s tokens in, %s out, %.2f s" % (llm["in"], llm["out"], llm["seconds"])
            if kind == "write":
                if ok: S["given"][card["id"]] = dict(got) if A.fields_of(card) else {(card.get("gives") or ["Text"])[0]: got}
                nl = A.next_label(T, nxt[0]) if ok else None
                say(card, "LLM fills" if A.fields_of(card) else "LLM writes", ("ok form" if ok else "WRONG FORM") + " | " + cost + " | " + (fills_line(got) if (ok and A.fields_of(card)) else ans.replace("\n", " ")))
                S["at"] = go(card, 0) if ok else "@ask"
            elif card.get("pick") == "data":
                if ok: S["given"][card["id"]] = {(card.get("gives") or ["Choice"])[0]: got}
                nl = A.next_label(T, nxt[0]) if ok else None
                say(card, "LLM picks", ("answer " + ans if ok else "WRONG FORM " + repr(ans[:30])) + " of " + str(len([x for x in values[A.sent_slots(card)[0]["name"]].split("\n") if x.strip()])) + " | " + cost)
                S["at"] = go(card, 0) if ok else "@ask"
            else:
                i = got; n_ = ""
                if ok and a.keep_going == card["id"] and i != 0: n_ = " (test: carrying on anyway)"; i = 0
                nl = A.next_label(T, nxt[i]) if ok else None
                say(card, "LLM picks", ("answer " + ans + " = " + A.next_label(T, nxt[A.L.index(ans)]) if ok else "WRONG FORM " + repr(ans[:30])) + n_ + " | " + cost)
                S["at"] = go(card, i) if ok else "@ask"
            if not ok: S["why"] = "the model's answer was still in the wrong form after %d tries: %s" % (max(1, int(cfg.get("tries", 3))), form_problem(card, ans, values))
            event(card, "write" if kind == "write" else "pick", ans, nxt=nl, note_=None if ok else "wrong form", llm=llm, extra={"fields": got} if (ok and kind == "write" and A.fields_of(card)) else None)
            if ok: wire_say(card, nxt[i if (kind == "pick" and card.get("pick") != "data") else 0], S["given"].get(card["id"]))
            save()

    try:
        return run_inner()
    except BaseException as ex:
        if isinstance(ex, SystemExit): raise
        msg = "error: %s" % ex if isinstance(ex, WindowStop) else "error: %s: %s" % (type(ex).__name__, ex)
        print("ERROR: " + msg, file=sys.stderr, flush=True)
        # a run that fails always ends in a recorded stopped state, so it never looks busy; each write is tried on its own
        try: event(cur["card"], "stop", "stop and ask you", note_=msg)
        except Exception: pass
        if S is not None and a.state:
            try: S["at"] = "@ask"; S["why"] = msg; S.pop("gate", None); atomic_json(a.state, S)
            except Exception: pass
        return 1

def tool_test(a, cfg):
    """One tool step called once, for a test. a.tools_dir is a SANDBOX folder made by the dashboard: a copy of the job's tools.py, the sample's files under samples/ and an empty work/.
    The guard is on with NO grants (no network, no programs) whatever the job's real grants are; files can only be written in the sandbox's work folder. The ledger is not consulted.
    spec (json): {"card": id, "slots": {name: text}, "out": result file}. The result file: {status, values, raised, bad_return, blocks, seconds}.
    raised: null, or {type, message, where, blocked}. A call the guard blocked is the tool's own result: a tool may turn it into a status, or let it raise."""
    spec = json.load(open(a.tool_test, encoding="utf-8")); S = os.path.abspath(a.tools_dir); out = spec["out"]
    res = {"status": None, "values": None, "raised": None, "bad_return": None, "blocks": [], "seconds": None}
    t0 = time.time(); tp = os.path.join(S, "tools.py")
    try:
        T = json.load(open(a.tree, encoding="utf-8")); card = A.block_by(T, spec["card"]); name = ((card or {}).get("tool") or {}).get("name")
        src = open(tp, encoding="utf-8").read() if not ST.known(name) else None   # a ready-made step needs no tools.py
        esc = slot_path_escapes(spec.get("slots"), S, spec.get("paths"))
        if esc: raise ValueError("the slot%s %s hold%s a path outside the sandbox, so the tool was not run" % ("" if len(esc) == 1 else "s", ", ".join(esc), "s" if len(esc) == 1 else ""))
        install_guard(S, os.path.join(S, "_run"), cfg, {}, extra_work=work_folders(T, S))
        mod = load_tools(tp, src) if src is not None else None; fn = getattr(mod, name, None) if name else None
        if ST.known(name): fn = lambda sl: ST.run(name, sl, card.get("set"), step_ctx(S, os.path.join(S, "_run"), card["id"], {}, cfg=cfg, sandbox=S))
        if fn is None: res["raised"] = {"type": "NoTool", "message": "tools.py has no function named %s" % name, "where": "", "blocked": False}
        else:
            del BLOCKS[:]
            try:
                with engine_io(): open(os.path.join(S, "_run", "called"), "w").close()   # the dashboard reads this: a process that ends without a result and without this file never reached the tool
                r = fn(dict(spec.get("slots") or {}))
                if isinstance(r, (tuple, list)) and len(r) == 2 and isinstance(r[0], str) and isinstance(r[1], dict):
                    res["status"] = r[0]; res["values"] = {str(k): (v if isinstance(v, (str, int, float, bool, type(None))) else str(v)) for k, v in r[1].items()}
                else: res["bad_return"] = "the tool must return (status, values): a word and a dict, but it returned %s" % (repr(r)[:200])
            except BaseException as ex:
                if isinstance(ex, KeyboardInterrupt): raise
                where = ""
                for fr in reversed(traceback.extract_tb(ex.__traceback__)):
                    if os.path.normcase(fr.filename) == os.path.normcase(tp): where = "tools.py line %s in %s" % (fr.lineno, fr.name); break
                res["raised"] = {"type": type(ex).__name__, "message": str(ex)[:500], "where": where, "blocked": isinstance(ex, Blocked)}
            res["blocks"] = list(BLOCKS)
    except BaseException as ex:
        res["raised"] = {"type": type(ex).__name__, "message": "the test could not start: " + str(ex)[:300], "where": "", "blocked": False}
    res["seconds"] = round(time.time() - t0, 3)
    try:
        with engine_io(): atomic_json(out, res)
    except Exception as ex:
        print("ERROR: could not write the result: %s" % ex, file=sys.stderr); return 1
    return 0

_ABS_TOKEN = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/][^\s\"'<>|*?]*|\\\\[^\s\"'<>|*?]+")   # a drive letter that is not the end of a word (the s:// of a web address is not a drive), or a network path

def _rel_escape(v, sb, is_path):
    """True when a relative path (a path slot's value, or any value with a .. part) resolved against the sandbox lands outside it"""
    v = v.strip()
    if not v or "\n" in v or sb is None or os.path.isabs(v) or re.match(r"^([A-Za-z]:|[\\/~])", v): return False   # an absolute one is checked by the caller
    if not is_path and ".." not in re.split(r"[\\/]+", v): return False
    c = _canon(os.path.join(sb, v))
    return c is None or not _under(c, [sb])

def slot_path_escapes(slots, sandbox, path_names=()):
    """the names of the slots whose text is, or holds, an absolute path that does not resolve inside the sandbox folder (a tool test must never be pointed at a real place).
    A relative path is resolved against the sandbox too, when the slot is one of path_names or the value has a .. part: it may not land outside it."""
    sb = _canon(sandbox); bad = []
    for k, v in (slots or {}).items():
        v = str(v)
        if _rel_escape(v, sb, str(k) in set(path_names or ())): bad.append(str(k)); continue
        found = [v.strip()] if (os.path.isabs(v.strip()) or re.match(r"^([A-Za-z]:|[\\/~])", v.strip())) else []
        if not found: found += _ABS_TOKEN.findall(v)   # a value that is one path is checked whole (it may hold spaces); other text is searched for paths in it
        for f in found:
            f = f.strip().strip("\"'")
            c = _canon(os.path.expanduser(f)) if f.startswith("~") else _canon(f)
            if c is None or not (sb and _under(c, [sb])): bad.append(str(k)); break
    return bad

CONTROL_NAMES = ST.RESERVED   # one list for the whole program (steps.py): the control folders, job.json, tree.json, tools.py, the ledger, the done-list and the lock beside each

def work_folder_problem(value):
    """None when a 'Work folder' value is acceptable, else why not: it may not name a control file or folder of the job (in any part of the path)"""
    parts = [x for x in re.split(r"[\\/]+", str(value or "")) if x not in ("", ".")]
    bad = [x for x in parts if x.rstrip(". ").lower() in CONTROL_NAMES]
    return ("the work folder %r names %s, which the program keeps for itself" % (str(value), bad[0])) if bad else None

def work_folders(T, job_dir):
    """Extra work folders named by 'Work folder' fixed slots in the tree, when they are inside the job's folder and do not name a control file or folder."""
    out = []
    jd = _canon(job_dir)
    for b in T.get("blocks") or []:
        for s in b.get("slots") or []:
            if s and s.get("name") == "Work folder" and s.get("who") == "fixed" and isinstance(s.get("value"), str) and s["value"].strip():
                if work_folder_problem(s["value"]): continue
                p = _canon(os.path.join(job_dir, s["value"]))
                if p and p != jd and _under(p, [jd]) and not work_folder_problem(os.path.relpath(p, jd)): out.append(p)
    return out

if __name__ == "__main__":
    sys.exit(main())

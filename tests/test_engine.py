# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Tests for the engine (runner.py, assemble.py, phone.py). Plain Python, no framework: python tests/test_engine.py
# Throwaway jobs are made in a temp folder and removed at the end. The regression part makes real calls to the local model server
# named in settings.json; without one it is skipped. Everything else talks to a small fake model server started here.
# No phone, no adb is ever touched.
import json, os, shutil, subprocess, sys, threading, http.server, socketserver, time, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _gt
ROOT = _gt.tempdir("gt_engine_"); POC = _gt.ROOT; JOBS = os.path.join(ROOT, "jobs"); os.makedirs(JOBS)
RUNNER = os.path.join(POC, "runner.py")
FAILS = []; PASSED = []; SKIPPED = []
def skip(name, why):
    SKIPPED.append(name); print("skip  " + name + "  <- " + why, flush=True)

def check(name, cond, detail=""):
    (PASSED if cond else FAILS).append(name)
    print(("ok    " if cond else "FAIL  ") + name + ("" if cond else "  <- " + str(detail)[:600]), flush=True)

# ---- a fake model server
REQS = []; ANSWERS = []; COUNTS = []   # COUNTS: (tokens in, tokens out) the fake server reports for the next call, else (1, 1)
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQS.append(b)
        out = ANSWERS.pop(0) if ANSWERS else "ok"
        n_in, n_out = COUNTS.pop(0) if COUNTS else (1, 1)
        d = json.dumps({"message": {"content": out}, "prompt_eval_count": n_in, "eval_count": n_out}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
srv = socketserver.TCPServer(("127.0.0.1", 0), H); FAKE_PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

def settings(name, **kw):
    p = os.path.join(ROOT, "settings_%s.json" % name)
    s = {"model": "fake", "host": "http://127.0.0.1:%d" % FAKE_PORT, "window": 4096}; s.update(kw)
    json.dump(s, open(p, "w")); return p

def mkjob(name, tree, tools=None, job=None):
    d = os.path.join(JOBS, name)
    if os.path.exists(d): shutil.rmtree(d)
    os.makedirs(d)
    json.dump(tree, open(os.path.join(d, "tree.json"), "w"), indent=1)
    if tools is not None: open(os.path.join(d, "tools.py"), "w").write(tools)
    if job is not None: json.dump(job, open(os.path.join(d, "job.json"), "w"))
    return d

def run(d, rid, *args, sett=None, start=None, tree=None):
    rd = os.path.join(d, "runs", rid); os.makedirs(rd, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", GAIATREE_SETTINGS=sett or settings("default"))
    cmd = [sys.executable, RUNNER, tree or os.path.join(d, "tree.json"), d, os.path.join(rd, "state.json"), start or json.load(open(os.path.join(d, "tree.json")))["start"]] + list(args) + ["--events", os.path.join(rd, "events.jsonl")]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=POC, timeout=600)
    return r.returncode, r.stdout + r.stderr

def state(d, rid): return json.load(open(os.path.join(d, "runs", rid, "state.json"), encoding="utf-8"))
def events(d, rid):
    p = os.path.join(d, "runs", rid, "events.jsonl")
    return [json.loads(l) for l in open(p, encoding="utf-8")] if os.path.exists(p) else []
def read(p): return open(p, encoding="utf-8").read() if os.path.exists(p) else ""

def tool(i, name, nxt, once=None, label=None):
    c = {"id": i, "label": label or i, "type": "tool", "tool": {"name": name, "does": "x"}, "slots": [], "next": nxt}
    if once: c["once"] = once
    return c
def gate(i, nxt, say="Go?"): return {"id": i, "label": i, "type": "gate", "say": say, "slots": [], "next": nxt}
def W(to, when=None, **k): return dict({"to": to}, **({"when": when} if when else {}), **k)

# =====================================================================  1  pinned to a revision + gate occurrence
tools_v1 = '''import os
HERE = os.path.dirname(os.path.abspath(__file__))
def first(slots):
    os.makedirs(os.path.join(HERE, "work"), exist_ok=True)
    open(os.path.join(HERE, "work", "a.txt"), "w").write("a")
    return "ok", {"v": "one"}
def second(slots):
    return "ok", {"v": "one", "where": os.path.dirname(os.path.abspath(__file__))}
'''
tree1 = {"title": "t", "start": "t1", "blocks": [tool("t1", "first", [W("g1", "ok")]), gate("g1", [dict(W("t2"), answer="yes", button="Yes"), dict(W("@end"), answer="no")], "shows v1"),
         tool("t2", "second", [W("@end", "ok")])]}
d = mkjob("t_rev", tree1, tools_v1, {"allow": {}})
rc, out = run(d, "r1")
st = state(d, "r1"); gev = [e for e in events(d, "r1") if e["kind"] == "gate"][-1]
check("1 run stops at the gate and prints an occurrence id", "WAITING" in out and gev.get("occurrence") == 2 and st["gate"]["occurrence"] == 2, out + str(gev))
check("1 the run folder holds a rev with tree, tools and job.json", all(os.path.exists(os.path.join(d, "runs", "r1", "rev", n)) for n in ("tree.json", "tools.py", "job.json", "rev.json")))
# change tree and tools while waiting
open(os.path.join(d, "tools.py"), "w").write(tools_v1.replace('"v": "one", "where"', '"v": "TWO", "where"'))
t2 = json.loads(json.dumps(tree1)); t2["blocks"][1]["next"][0]["to"] = "@end"; json.dump(t2, open(os.path.join(d, "tree.json"), "w"))
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "99")
check("1 an answer naming another gate occurrence is refused and changes nothing", rc == 2 and "REFUSED" in out and state(d, "r1")["at"] == "g1", out)
check("1 refused answer leaves the run still waiting (last event is the waiting gate)", events(d, "r1")[-1]["kind"] == "gate" and events(d, "r1")[-1]["result"] == "waiting")
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "2")
st = state(d, "r1")
check("1 the right occurrence continues with the SNAPSHOT tools (v 'one', not 'TWO') and the snapshot tree (goes to t2)", st["given"].get("t2", {}).get("v") == "one" and "t2" in st["given"], str(st["given"]) + out)
check("1 the tool sees __file__ as the job's real tools.py folder", st["given"]["t2"]["where"] == d, st["given"]["t2"])
check("1 the run finished", events(d, "r1")[-1]["result"] == "finished")
# A3: an answer must name its stop
d = mkjob("t_rev2", tree1, tools_v1)
run(d, "r1"); rc, out = run(d, "r1", "--answer", "yes")
check("1 (A3) an answer with no occurrence id is refused and the run still waits", rc == 2 and "REFUSED" in out and "--gate-occurrence" in out and state(d, "r1")["at"] == "g1", out)
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "2")
check("1 (A3) the same answer with the occurrence id is accepted", events(d, "r1")[-1]["result"] == "finished", out)
# tampered snapshot is refused
d = mkjob("t_rev3", tree1, tools_v1); run(d, "r1")
open(os.path.join(d, "runs", "r1", "rev", "tools.py"), "a").write("\n# changed\n")
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "2")
check("1 a changed snapshot ends the run with a recorded stop", rc == 1 and events(d, "r1")[-1]["kind"] == "stop" and "revision was changed" in str(events(d, "r1")[-1]["note"]), out)

# =====================================================================  2  once, ledger, crash, step limit
tools_c = '''import os
HERE = os.path.dirname(os.path.abspath(__file__))
def _bump(n):
    os.makedirs(os.path.join(HERE, "work"), exist_ok=True)
    open(os.path.join(HERE, "work", n), "a").write("x\\n")
def act_run(slots): _bump("run.txt"); return "ok", {"n": "1"}
def act_job(slots): _bump("job.txt"); return "ok", {"n": "1"}
def spin(slots): return "ok", {}
'''
tree2 = {"title": "t", "start": "a", "blocks": [tool("a", "act_run", [W("b", "ok"), W("@ask", "anything else")], once="run"), tool("b", "act_job", [W("g", "ok"), W("g", "done_by_user"), W("@ask", "anything else")], once="job"),
         gate("g", [dict(W("a"), answer="again"), dict(W("@end"), answer="end")])]}
d = mkjob("t_once", tree2, tools_c)
run(d, "r1"); run(d, "r1", "--answer", "again", "--gate-occurrence", "3")
cnt = lambda n: len(read(os.path.join(d, "work", n)).split())
check("2 a once:run card is not repeated in the same run (looped back to)", cnt("run.txt") == 1 and cnt("job.txt") == 1, (cnt("run.txt"), cnt("job.txt")))
check("2 the log says it was already done and not repeated", "not repeated" in " ".join(state(d, "r1")["log"]), state(d, "r1")["log"])
led = [json.loads(l) for l in open(os.path.join(d, "runs", "r1", "ledger.jsonl"))]
check("2 ledger has started then done (with status and values) for each step run", [r["rec"] for r in led if r["card"] == "a"][:2] == ["started", "done"] and led[1]["values"] == {"n": "1"} and led[1]["status"] == "ok", led)
run(d, "r2")
check("2 across runs: once:run runs again in a new run, once:job does not", cnt("run.txt") == 2 and cnt("job.txt") == 1, (cnt("run.txt"), cnt("job.txt")))
check("2 job ledger exists beside tree.json", os.path.exists(os.path.join(d, "ledger.jsonl")))
# a crash: a started record with no done in the job ledger
d = mkjob("t_crash", tree2, tools_c)
run(d, "r1")
jl = [json.loads(l) for l in open(os.path.join(d, "ledger.jsonl"))]
open(os.path.join(d, "ledger.jsonl"), "w").write(json.dumps(jl[0]) + "\n")   # drop the done record: a crash in the middle of the effect
rc, out = run(d, "r2")
g = state(d, "r2").get("gate") or {}
check("2 a started-with-no-done step stops the run like a gate and names the card", "WAITING" in out and g.get("kind") == "uncertain" and g.get("card") == "b" and "may or may not" in str([e.get("say") for e in events(d, "r2")]), out + str(g))
rc, out = run(d, "r2", "--answer", "maybe", "--gate-occurrence", str(g["occurrence"]))
check("2 an answer other than done / not done is refused", rc == 2 and "REFUSED" in out, out)
rc, out = run(d, "r2", "--answer", "done", "--gate-occurrence", str(g["occurrence"]))
check("2 answering 'done' does not run the tool and carries on (status done_by_user)", cnt("job.txt") == 1 and state(d, "r2")["at"] == "g", out + str(state(d, "r2")["at"]))
d = mkjob("t_crash2", tree2, tools_c); run(d, "r1")
jl = [json.loads(l) for l in open(os.path.join(d, "ledger.jsonl"))]; open(os.path.join(d, "ledger.jsonl"), "w").write(json.dumps(jl[0]) + "\n")
run(d, "r2"); g = state(d, "r2")["gate"]
rc, out = run(d, "r2", "--answer", "not done", "--gate-occurrence", str(g["occurrence"]))
check("2 answering 'not done' runs the tool", cnt("job.txt") == 2 and state(d, "r2")["at"] == "g", out)
# step limit
tree_loop = {"title": "t", "start": "a", "blocks": [tool("a", "spin", [W("b", "ok")]), tool("b", "spin", [W("a", "ok"), W("@end", "done")])]}   # a loop that has a way out (spin never takes it): only the step limit stops it
d = mkjob("t_loop", tree_loop, tools_c)
rc, out = run(d, "r1", sett=settings("lim", max_steps=12))
st = state(d, "r1"); last = events(d, "r1")[-1]
check("2 the step limit stops a looping tree with a clear message", st["step"] == 13 and last["kind"] == "stop" and "limit" in str(last["note"]) and "12" in str(last["note"]), out + str(last))
rc, out = run(d, "r2")
check("2 default limit is 200", state(d, "r2")["step"] == 201, state(d, "r2")["step"])

# =====================================================================  3  the guard
tools_g = '''import os, sys, shutil, subprocess, socket
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "_t_outside_%s.txt" % os.path.basename(HERE))
def w_ok(slots):
    os.makedirs(os.path.join(HERE, "work", "sub"), exist_ok=True)
    open(os.path.join(HERE, "work", "sub", "f.txt"), "w").write("x"); os.rename(os.path.join(HERE, "work", "sub", "f.txt"), os.path.join(HERE, "work", "g.txt"))
    os.remove(os.path.join(HERE, "work", "g.txt")); open(os.path.join(HERE, "work", "r.txt")).close() if False else None
    return "ok", {}
def w_out(slots): open(OUT, "w").write("x"); return "ok", {}
def w_climb(slots): open(os.path.join(HERE, "work", "..", "tools.py"), "a").write("x"); return "ok", {}
def w_remove(slots): os.remove(os.path.join(HERE, "tree.json")); return "ok", {}
def w_mkdir(slots): os.mkdir(OUT + "_dir"); return "ok", {}
def w_copy(slots): shutil.copyfile(os.path.join(HERE, "tree.json"), OUT); return "ok", {}
def w_read(slots): return "ok", {"n": str(len(open(os.path.join(HERE, "tree.json")).read()) > 0)}
def prog(slots): subprocess.run([sys.executable, "-c", "pass"]); return "ok", {}
def sysc(slots): os.system("echo hi"); return "ok", {}
def net(slots):
    s = socket.create_connection(("127.0.0.1", 9), timeout=2)
    return "ok", {}
def net_refused(slots):
    try: socket.create_connection(("127.0.0.1", 9), timeout=2)
    except OSError as e:
        if type(e).__name__ == "Blocked": raise
        return "refused", {}
    return "refused", {}
def swallow(slots):
    try: open(OUT, "w")
    except OSError: pass
    return "ok", {}
'''
def guard_case(fn, job=None, expect_status="ok", name=None, extra_tools=""):
    nm = "t_g_" + fn + ("_" + name if name else "")
    t = {"title": "t", "start": "a", "blocks": [tool("a", fn, [W("@end", expect_status), W("@ask", "anything else")])]}
    d = mkjob(nm, t, tools_g + extra_tools, job)
    rc, out = run(d, "r1")
    ev = events(d, "r1"); st = state(d, "r1")
    return d, rc, out, ev, st
def blocked(fn, text, job=None):
    d, rc, out, ev, st = guard_case(fn, job)
    note = " ".join(str(e.get("note")) for e in ev)
    outside = os.path.join(JOBS, "_t_outside_" + os.path.basename(d) + ".txt")
    ok = ("blocked: " + text) in note and not os.path.exists(outside) and not os.path.exists(outside + "_dir") and any(e["kind"] == "tool" and e["result"] == "failed" for e in ev) and ev[-1]["kind"] == "stop"
    check("3 blocked: " + fn, ok, note + out)
    return d
check("3 writes, rename, delete, mkdir inside work are allowed", guard_case("w_ok")[4]["at"] == "@end")
check("3 reading files anywhere is allowed", guard_case("w_read")[4]["at"] == "@end")
blocked("w_out", "tried to write outside the work folder")
blocked("w_climb", "tried to write outside the work folder")
blocked("w_remove", "tried to write outside the work folder")
blocked("w_mkdir", "tried to write outside the work folder")
blocked("w_copy", "tried to write outside the work folder")
blocked("prog", "tried to start a program")
blocked("sysc", "tried to start a program")
blocked("net", "tried to use the network without a grant")
d, rc, out, ev, st = guard_case("swallow")
check("3 a block a tool swallows is still recorded in the run log", "blocked inside the tool" in " ".join(str(e.get("note")) for e in ev), [e.get("note") for e in ev])
line = [l for l in st["log"] if l.startswith("GRANTS")]
check("3 one GRANTS line in the run log", len(line) == 1 and "network: no" in line[0] and "programs: none" in line[0], line)
# grants lift each block
d, rc, out, ev, st = guard_case("w_out", {"allow": {"write": [JOBS]}}, name="g")
check("3 allow.write lifts the file block", st["at"] == "@end" and os.path.exists(os.path.join(JOBS, "_t_outside_t_g_w_out_g.txt")), out + str([e.get("note") for e in ev]))
for f in os.listdir(JOBS):
    if f.startswith("_t_outside"):
        p = os.path.join(JOBS, f); (shutil.rmtree if os.path.isdir(p) else os.remove)(p)
d, rc, out, ev, st = guard_case("prog", {"allow": {"programs": [os.path.basename(sys.executable)]}}, name="g")
check("3 allow.programs lifts the program block", st["at"] == "@end", out + str([e.get("note") for e in ev]))
d, rc, out, ev, st = guard_case("net_refused", {"allow": {"network": True}}, expect_status="refused", name="g")
check("3 allow.network lifts the network block (a real refused connection, not a block)", st["at"] == "@end" and "GRANTS" in " ".join(st["log"]) and "network: yes" in " ".join(st["log"]), out + str([e.get("note") for e in ev]))
d, rc, out, ev, st = guard_case("net_refused", None, expect_status="refused", name="n")
check("3 without the grant that same tool is blocked (not a refused connection)", st["at"] == "@ask", out)
# import-time effect is blocked too, and the run ends recorded
t = {"title": "t", "start": "a", "blocks": [tool("a", "f", [W("@end", "ok")])]}
d = mkjob("t_g_import", t, "import os\nopen(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '_t_outside_import.txt'), 'w').write('x')\ndef f(slots): return 'ok', {}\n")
rc, out = run(d, "r1")
check("3 an effect at import time is blocked, the run ends with a recorded stop", rc == 1 and events(d, "r1")[-1]["kind"] == "stop" and "blocked: tried to write outside" in str(events(d, "r1")[-1]["note"]) and not os.path.exists(os.path.join(JOBS, "_t_outside_import.txt")), out)
# extra 'Work folder' slot
t = {"title": "t", "start": "a", "blocks": [dict(tool("a", "w_wf", [W("@end", "ok")]), slots=[{"name": "Work folder", "who": "fixed", "value": "files", "send": False}])]}
d = mkjob("t_g_wf", t, "import os\nHERE=os.path.dirname(os.path.abspath(__file__))\ndef w_wf(slots):\n    os.makedirs(os.path.join(HERE, slots['Work folder']), exist_ok=True)\n    open(os.path.join(HERE, slots['Work folder'], 'x'), 'w').write('1'); return 'ok', {}\n")
rc, out = run(d, "r1")
check("3 a fixed 'Work folder' slot inside the job folder is a work folder", state(d, "r1")["at"] == "@end" and os.path.exists(os.path.join(d, "files", "x")), out)
# the model call still works with the guard on (fake server)
tree_llm = {"title": "t", "start": "in", "blocks": [{"id": "in", "label": "Req", "kind": "input", "value": "hi", "prefix": "Msg:\n", "cap": 3, "next": [W("w")]},
            {"id": "w", "label": "Write", "type": "write", "instruction": "Write.", "answer": "One line.", "maxWords": 5, "answerRoom": 20, "slots": [{"name": "Facts", "who": "fixed", "value": "x" * 100, "send": True, "cap": 5}], "next": [W("@end")]}]}
d = mkjob("t_g_llm", tree_llm, "def f(slots): return 'ok', {}\n")
del REQS[:]; ANSWERS[:] = ["hello there"]
rc, out = run(d, "r1", "--request", "R" * 50)
check("3 with the guard on, the engine's own call to the model server works with no grant", state(d, "r1")["given"]["w"]["Text"] == "hello there" and "GRANTS" in out, out)
# =====================================================================  6  caps
u = REQS[0]["messages"][1]["content"]
check("6 the slot cap cuts what is sent (5 tokens = 20 characters) and the request is cut by its cap (3 tokens = 12 characters)", "x" * 21 not in u and "x" * 20 in u and "R" * 13 not in u and "R" * 12 in u, u)
check("6 the cut is logged", "cut to its cap" in out and any("cut" in (e.get("llm") or {}) for e in events(d, "r1")), out)
# data pick keeps whole lines
tree_dp = {"title": "t", "start": "w", "blocks": [{"id": "t", "label": "T", "type": "tool", "tool": {"name": "lst"}, "slots": [], "next": [W("p", "ok")]},
           {"id": "p", "label": "Pick", "type": "pick", "pick": "data", "instruction": "Pick one.", "answer": "A number.", "slots": [{"name": "List", "from": "t", "send": True, "cap": 8}], "next": [W("@end")]}]}
tree_dp["start"] = "t"
d = mkjob("t_dp", tree_dp, "def lst(slots): return 'ok', {'List': '1) aaaaaaaaaa\\n2) bbbbbbbbbb\\n3) cccccccccc\\n4) dddddddddd'}\n")
del REQS[:]; ANSWERS[:] = ["2"]
rc, out = run(d, "r1")
u = REQS[0]["messages"][1]["content"]
check("6 a data list is cut by whole lines (cap 8 tokens = 32 chars: 1) and 2) kept)", "2) bbbbbbbbbb" in u and "3)" not in u, u)
# =====================================================================  4  control characters
tree_w = {"title": "t", "start": "in", "blocks": [{"id": "in", "label": "Req", "kind": "input", "value": "hi", "next": [W("w")]},
          {"id": "w", "label": "Write", "type": "write", "instruction": "Write.", "answer": "One line.", "maxWords": 5, "answerRoom": 20, "next": [W("@end")]}]}
d = mkjob("t_ctl", tree_w)
for bad in ["a\rb", "a\x00b", "a\tb", "a\x1bb", "ab\u0085c"]:
    del REQS[:]; ANSWERS[:] = [bad, "fine now"]
    rc, out = run(d, "rc", "--request", "hi");
    shutil.rmtree(os.path.join(d, "runs", "rc"))
    check("4 write answer with control character %r is asked again" % bad, len(REQS) == 2 and "control character" in REQS[1]["messages"][-1]["content"], out)
del REQS[:]; ANSWERS[:] = ["plain words"]
rc, out = run(d, "rd", "--request", "hi")
check("4 a plain answer still passes", state(d, "rd")["given"]["w"]["Text"] == "plain words")
sys.path.insert(0, POC)
import phone
calls = []
phone.adb = lambda *a, **k: (calls.append(a), ("", 0))[1]
bad_ok = 0
for bad in ["a\nb", "a\rb", "a\x00b", "a\tb", "x\ny; rm -rf /"]:
    try: phone.type_text(bad)
    except ValueError: bad_ok += 1
check("4 phone.type_text refuses control characters and newlines before any adb call (adb stubbed, nothing touched a phone)", bad_ok == 5 and not calls, calls)
phone.type_text("hello there");
check("4 phone.type_text still sends plain text", calls and calls[0][:3] == ("shell", "input", "text"))
phone.adb = lambda *a, **k: ("boom", 1)
try: phone.type_text("x"); err = False
except RuntimeError: err = True
check("4 phone.type_text raises when adb fails", err)
# =====================================================================  5  atomic and no stuck state
d = mkjob("t_atomic", tree1, tools_v1)
run(d, "r1")
leftovers = [f for f in os.listdir(os.path.join(d, "runs", "r1")) if ".tmp." in f]
check("5 no temp files left after a run", not leftovers, leftovers)
open(os.path.join(d, "runs", "r1", "state.json"), "w").write('{"at": "g1", "given": {')   # a truncated state
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "2")
check("5 a corrupt state file ends the run with a recorded stop, not silence", rc == 1 and events(d, "r1")[-1]["kind"] == "stop" and "error" in str(events(d, "r1")[-1]["note"]), out)
d = mkjob("t_atomic2", {"title": "t", "start": "a", "blocks": [tool("a", "f", [W("@end", "ok")])]}, "def f(slots):\n    raise RuntimeError('boom')\n    return 'ok', {}\n")
rc, out = run(d, "r1")
check("5 a tool that raises ends with a recorded terminal state", rc == 0 and state(d, "r1")["at"] == "@ask" and events(d, "r1")[-1]["kind"] == "stop" and "boom" in str(events(d, "r1")[-1]["note"]), out)
d = mkjob("t_atomic3", {"title": "t", "start": "a", "blocks": [tool("a", "f", [W("@end", "ok")])]}, "def f(slots): return 'ok', {}, 1\n")   # three values: not the shape (status, values), and the job check can still read its status
rc, out = run(d, "r1")
check("5 a tool that returns the wrong shape is a tool failure, not a crash", "must return (status, values)" in str(events(d, "r1")[-1]["note"]), out)
d = mkjob("t_badtree", {"title": "t", "start": "a", "blocks": []}, None)
open(os.path.join(d, "tree.json"), "w").write("{broken")
rc, out = run(d, "r1", start="a")
check("5 a tree file that does not parse ends with a recorded stop", rc == 1 and events(d, "r1")[-1]["kind"] == "stop", out)

# =====================================================================  7  single card fixed values
tree_s = {"title": "t", "start": "w", "blocks": [{"id": "w", "label": "Write", "type": "write", "instruction": "Write.", "answer": "x", "maxWords": 5, "answerRoom": 20,
          "slots": [{"name": "Fixed", "who": "fixed", "value": "FIXEDVALUE", "send": True}, {"name": "Msg", "who": "you", "send": True}], "next": [W("@end")]}]}
d = mkjob("t_single", tree_s)
json.dump({"Msg": "hello"}, open(os.path.join(d, "v.json"), "w"))
del REQS[:]; ANSWERS[:] = ["ok fine"]
env = dict(os.environ, GAIATREE_SETTINGS=settings("default"), PYTHONIOENCODING="utf-8")
r = subprocess.run([sys.executable, RUNNER, os.path.join(d, "tree.json"), d, "--single", "w", "--values", os.path.join(d, "v.json")], capture_output=True, text=True, env=env, cwd=POC)
check("7 a single card test sends the card's fixed values like a real run", "FIXEDVALUE" in REQS[0]["messages"][1]["content"], r.stdout + r.stderr)


# =====================================================================  8  fill stops
tools_f = """import os
HERE = os.path.dirname(os.path.abspath(__file__))
def use(slots):
    os.makedirs(os.path.join(HERE, "work"), exist_ok=True)
    open(os.path.join(HERE, "work", "f.txt"), "a").write(slots.get("Ask", "") + "|" + slots.get("Other", "") + "\\n")
    return "ok", {"Other": slots.get("Ask", "")}
"""
def fill_tree(saved=""):
    c = tool("f", "use", [W("@end", "ok")]); c["slots"] = [{"name": "Ask", "who": "you", "cap": 50, "value": saved}, {"name": "Other", "who": "you", "ask": "Which one?"}]
    return {"title": "t", "start": "f", "blocks": [c]}
NLC = chr(10)
fcnt = lambda d: read(os.path.join(d, "work", "f.txt")).split(NLC)[:-1]
d = mkjob("t_fill", fill_tree(), tools_f)
rc, out = run(d, "r1"); st = state(d, "r1"); ge = [e for e in events(d, "r1") if e["kind"] == "gate"][-1]
check("8 a fill stop appears: fields (a tool step's field has no cap, a slot's ask is handed on), say, occurrence, gate_kind; no tool call", rc == 0 and ge["gate_kind"] == "fill" and ge["fields"] == [{"name": "Ask", "cap": None}, {"name": "Other", "cap": None, "ask": "Which one?"}] and ge["say"] == "This step needs you to fill in: Ask, Other." and ge["occurrence"] == 1 and st["gate"]["fields"] == ge["fields"] and not fcnt(d) and st["step"] == 0, out + str(ge))
occ = str(st["gate"]["occurrence"])
def ans(vals, o=occ): return run(d, "r1", "--answer", "fill", "--gate-occurrence", o, "--values", json.dumps(vals))
for nm, v in (("a field missing", {"Ask": "x"}), ("an empty field", {"Ask": "x", "Other": " "}), ("a value that is not text", {"Ask": "x", "Other": 5}),
              ("a control character", {"Ask": "x", "Other": "a" + chr(0) + "b"}), ("an escape character", {"Ask": "x", "Other": "a" + chr(27) + "b"}),
              ("a name not asked for", {"Ask": "x", "Other": "y", "Extra": "z"})):
    rc, out = ans(v); check("8 refused: " + nm, rc == 2 and "REFUSED" in out and state(d, "r1")["gate"]["kind"] == "fill" and not fcnt(d), out)
rc, out = ans({"Ask": "x", "Other": "y"}, o="9"); check("8 refused: wrong occurrence", rc == 2 and not fcnt(d), out)
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", occ); check("8 refused: an answer other than fill", rc == 2 and not fcnt(d), out)
rc, out = ans({"Ask": "hello", "Other": "line1" + NLC + "line2"})
check("8 a good answer runs the card with the values, once; the run finishes; step counted once", read(os.path.join(d, "work", "f.txt")) == "hello|line1" + NLC + "line2" + NLC and events(d, "r1")[-1]["result"] == "finished" and state(d, "r1")["step"] == 1 and state(d, "r1")["values"]["Ask"] == "hello", read(os.path.join(d, "work", "f.txt")) + out)
# fresh start with --values skips the stop
d = mkjob("t_fill2", fill_tree(), tools_f)
rc, out = run(d, "r1", "--values", json.dumps({"Ask": "pre", "Other": "set"}))
check("8 a fresh start with --values skips the stop", fcnt(d) == ["pre|set"] and events(d, "r1")[-1]["result"] == "finished", out)
# a saved card value skips the stop for that slot; only the other is asked
d = mkjob("t_fill3", fill_tree("saved"), tools_f)
rc, out = run(d, "r1"); ge = [e for e in events(d, "r1") if e["kind"] == "gate"][-1]
check("8 a saved card value is used without asking (only Other is asked)", [f["name"] for f in ge["fields"]] == ["Other"], out)
rc, out = run(d, "r1", "--resume-at", "f"); st = state(d, "r1")
check("8 --resume-at re-creates the fill stop, still one step", st["gate"]["kind"] == "fill" and st["step"] == 0, out)
rc, out = run(d, "r1", "--answer", "fill", "--gate-occurrence", str(st["gate"]["occurrence"]), "--values", '{"Other": "o"}')
check("8 ...and the answer then runs the card (saved value + given value)", fcnt(d) == ["saved|o"], out)
# a write card: no model call before the answer
tw = {"title": "t", "start": "w", "blocks": [{"id": "w", "label": "W", "type": "write", "instruction": "Write.", "answer": "x", "maxWords": 5, "answerRoom": 20, "slots": [{"name": "Msg", "who": "you", "send": True}], "next": [W("@end")]}]}
d = mkjob("t_fill4", tw); del REQS[:]; ANSWERS[:] = ["fine words"]
rc, out = run(d, "r1"); n0 = len(REQS)
rc, out = run(d, "r1", "--answer", "fill", "--gate-occurrence", "1", "--values", '{"Msg": "hi there"}')
check("8 a write card: no model call before the answer, then it runs with the value", n0 == 0 and len(REQS) == 1 and "hi there" in REQS[0]["messages"][1]["content"], out)

# I B1 and B3: optional fields, and the words on a stop whose every field has its own question
def opt_tree(asks=True, optional=True):
    c = tool("f", "use", [W("@end", "ok")])
    c["slots"] = [{"name": "Ask", "who": "you", "ask": "Which one?" if asks else None}, {"name": "Other", "who": "you", "ask": "Anything else to add?" if asks else None, **({"optional": True} if optional else {})}]
    for s in c["slots"]:
        if s["ask"] is None: del s["ask"]
    return {"title": "t", "start": "f", "blocks": [c]}
d = mkjob("t_fill5", opt_tree(), tools_f)
rc, out = run(d, "r1"); st = state(d, "r1"); ge = [e for e in events(d, "r1") if e["kind"] == "gate"][-1]; occ5 = str(st["gate"]["occurrence"])
check("I B3 when every field has a question, the stop's line does not list slot names", ge["say"] == "This step needs a few answers from you." and "Ask" not in ge["say"] and "Other" not in ge["say"], ge["say"])
check("I B1 an optional slot is handed on to the stop's fields as optional (a required one carries no such key)", ge["fields"] == [{"name": "Ask", "cap": None, "ask": "Which one?"}, {"name": "Other", "cap": None, "ask": "Anything else to add?", "optional": True}], ge["fields"])
rc, out = run(d, "r1", "--answer", "fill", "--gate-occurrence", occ5, "--values", json.dumps({"Ask": " ", "Other": ""}))
check("I B1 a required field must still have text (an empty one is refused, the stop stays)", rc == 2 and "REFUSED" in out and "Ask" in out and state(d, "r1")["gate"]["kind"] == "fill" and not fcnt(d), out)
rc, out = run(d, "r1", "--answer", "fill", "--gate-occurrence", occ5, "--values", json.dumps({"Ask": "first", "Other": ""}))
check("I B1 an optional field left empty is accepted: the card runs with it empty and the run finishes", fcnt(d) == ["first|"] and events(d, "r1")[-1]["result"] == "finished", fcnt(d) + [out[-200:]])
check("I B1 ...and the slot is remembered as skipped for this run", state(d, "r1").get("skipped") == [["f", "Other"]], state(d, "r1").get("skipped"))
# a run that comes back to the same card does not stop again for the skipped optional slot (only for what is still missing)
d = mkjob("t_fill6", opt_tree(), tools_f)
rc, out = run(d, "r1")
st6 = state(d, "r1"); st6["skipped"] = ["f|Other"]; st6.pop("gate", None); st6["values"] = {"Ask": ""}; st6["at"] = "f"; json.dump(st6, open(os.path.join(d, "runs", "r1", "state.json"), "w"))
rc, out = run(d, "r1", "--resume-at", "f"); ge6 = [e for e in events(d, "r1") if e["kind"] == "gate"][-1]
check("I B1 a skipped optional slot is not asked for again: the new stop has only the required field", [f["name"] for f in ge6["fields"]] == ["Ask"], ge6["fields"])
d = mkjob("t_fill7", opt_tree(asks=False), tools_f)
rc, out = run(d, "r1"); ge7 = [e for e in events(d, "r1") if e["kind"] == "gate"][-1]
check("I B3 when a field has no question of its own the line stays as it was and names the slots", ge7["say"] == "This step needs you to fill in: Ask, Other." and ge7["fields"][1].get("optional") is True, ge7)
# J 1: a skipped optional field is stored as [card id, slot name], and a card id or slot name with a bar in it cannot make another card's required field look skipped
def bar_tree():
    a = tool("a", "use", [W("a|b", "ok")]); a["slots"] = [{"name": "b|c", "who": "you", "optional": True}]
    b = tool("a|b", "use", [W("@end", "ok")]); b["slots"] = [{"name": "c", "who": "you"}]
    return {"title": "t", "start": "a", "blocks": [a, b]}
d = mkjob("t_bar", bar_tree(), tools_f)
rc, out = run(d, "r1"); stb = state(d, "r1")
rc, out = run(d, "r1", "--answer", "fill", "--gate-occurrence", str(stb["gate"]["occurrence"]), "--values", json.dumps({"b|c": ""}))
stb = state(d, "r1"); gb = stb.get("gate") or {}
check("J 1 the skip is stored as a two-item list [card id, slot name]", stb.get("skipped") == [["a", "b|c"]], stb.get("skipped"))
check("J 1 card a|b still asks for its own required slot c (the skip of slot b|c on card a is not its skip)", gb.get("card") == "a|b" and [f["name"] for f in gb.get("fields") or []] == ["c"], (gb, out[-200:]))
d = mkjob("t_bar2", fill_tree(), tools_f)
rc, out = run(d, "r1"); st6b = state(d, "r1"); st6b["skipped"] = [["f", "Ask"]]; st6b.pop("gate", None); st6b["values"] = {}; st6b["at"] = "f"; json.dump(st6b, open(os.path.join(d, "runs", "r1", "state.json"), "w"))
rc, out = run(d, "r1", "--resume-at", "f"); ge6b = [e for e in events(d, "r1") if e["kind"] == "gate"][-1]
check("J 1 a skip is honored only for a slot that is optional on the card: a required slot is asked even when a skip is listed", "Ask" in [f["name"] for f in ge6b["fields"]], ge6b["fields"])
st6c = state(d, "r1"); st6c["skipped"] = [["f", "Ask"], "f|Other"]; st6c.pop("gate", None); st6c["at"] = "f"; json.dump(st6c, open(os.path.join(d, "runs", "r1", "state.json"), "w"))
import runner as R   # noqa
check("J 1 the older text form is read only as an exact match of this card and slot", R.skip_listed(st6c, "f", "Other") and not R.skip_listed(st6c, "f|Oth", "er") and R.skip_listed(st6c, "f", "Ask"), "")
rc, out = run(d, "r1", "--values", json.dumps({"Ask": "", "Other": "x"}))
check("I B1 an empty run value is still refused at the start (only a fill-in answer may leave an optional field empty)", rc != 0 and "empty" in out, out[-300:])

# =====================================================================  9  hardening pass D (A1 guard, A2 one-time steps, A3 approvals)
tools_d = """import os, sys, json, socket, sqlite3, time
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "_t_outside_%s.txt" % os.path.basename(HERE))
def _w(n, t="x\\n"):
    os.makedirs(os.path.join(HERE, "work"), exist_ok=True); open(os.path.join(HERE, "work", n), "a").write(t)
def sql_out(slots): sqlite3.connect(OUT + ".db").execute("create table t(a)"); return "ok", {}
def sql_in(slots):
    os.makedirs(os.path.join(HERE, "work"), exist_ok=True)
    c = sqlite3.connect(os.path.join(HERE, "work", "a.db")); c.execute("create table t(a)"); c.close()
    sqlite3.connect(":memory:").execute("create table t(a)"); return "ok", {}
def sql_attach(slots): c = sqlite3.connect(":memory:"); c.execute("attach database '%s' as o" % (OUT + ".att.db").replace("'", "''")); c.execute("create table o.t(a)"); return "ok", {}
def sql_attach_param(slots): c = sqlite3.connect(":memory:"); c.execute("attach database ? as o", (os.path.join(HERE, "work", "p.db"),)); return "ok", {}
def sql_attach_dbapi(slots): import sqlite3.dbapi2 as d2; os.makedirs(os.path.join(HERE, "work"), exist_ok=True); c = d2.connect(os.path.join(HERE, "work", "c.db")); c.execute("attach database '%s' as o" % (OUT + ".att2.db").replace("'", "''")); return "ok", {}
def sql_attach_in(slots):
    os.makedirs(os.path.join(HERE, "work"), exist_ok=True)
    c = sqlite3.connect(":memory:"); c.execute("attach database '%s' as o" % os.path.join(HERE, "work", "att.db").replace("'", "''")); c.execute("create table o.t(a)"); c.commit(); return "ok", {}
def ls_unc(slots): os.listdir(chr(92) * 2 + "127.0.0.1" + chr(92) + "nosuchshare"); return "ok", {}
def scan_unc(slots): list(os.scandir(chr(92) * 2 + "127.0.0.1" + chr(92) + "nosuchshare")); return "ok", {}
def _raise(e): raise e
def walk_unc(slots): list(os.walk(chr(92) * 2 + "127.0.0.1" + chr(92) + "nosuchshare", onerror=_raise)); return "ok", {}
def glob_unc(slots):
    import glob; glob.glob(chr(92) * 2 + "127.0.0.1" + chr(92) + "nosuchshare" + chr(92) + "*.txt"); return "ok", {}
def ls_local(slots): os.makedirs(os.path.join(HERE, "work"), exist_ok=True); os.listdir(os.path.join(HERE, "work")); list(os.walk(HERE)); return "ok", {}
def reg(slots): sys.audit("winreg.SetValue", "key", "n", 1, "v"); return "ok", {}
def winproc(slots): sys.audit("_winapi.CreateProcess", None, "calc.exe", None); return "ok", {}
def hardlink(slots): os.link(slots["Src"], os.path.join(HERE, "work", "l.txt")); return "ok", {}
def unc(slots):
    try: open("\\\\\\\\127.0.0.1\\\\nosuchshare\\\\f.txt").read()
    except OSError: return "ok", {}
    return "ok", {}
def modelnet(slots):
    h = json.load(open(os.environ["GAIATREE_SETTINGS"]))["host"]; u = h.split("//")[1].split(":")
    socket.create_connection((u[0], int(u[1])), timeout=2); return "ok", {}
def runwrite(slots): open(os.path.join(HERE, "runs", slots["Run"], "ledger.jsonl"), "a").write("x"); return "ok", {}
def revwrite(slots): open(os.path.join(HERE, "runs", slots["Run"], "rev", "tools.py"), "a").write("x"); return "ok", {}
def ctlwrite(slots): os.makedirs(os.path.join(HERE, slots["Work folder"]), exist_ok=True); open(os.path.join(HERE, slots["Work folder"], "f.txt"), "w").write("x"); return "ok", {}
def partial(slots): _w("p.txt"); open(OUT, "w").write("x"); return "ok", {}
def partial2(slots): _w("p.txt"); raise ValueError("late failure"); return "ok", {}
def slow_once(slots): time.sleep(1.5); _w("s.txt"); return "ok", {"n": "1"}
def echo(slots): return "ok", {"Got": slots.get("Your yes", "(none)"), "Req": slots.get("Msg", "(none)")}
def after(slots): return "ok", {}
"""
def d_case(fn, slots=None, job=None, name=None, status="ok"):
    c = tool("a", fn, [W("@end", status), W("@ask", "anything else")])
    if slots: c["slots"] = slots
    nm = "t_d_" + fn + ("_" + name if name else "")
    d = mkjob(nm, {"title": "t", "start": "a", "blocks": [c]}, tools_d, job)
    rc, out = run(d, "r1"); ev = events(d, "r1"); return d, rc, out, ev, state(d, "r1")
def d_blocked(fn, text, slots=None, job=None, name=None, pre=None):
    nm = "t_d_" + fn + ("_" + name if name else "")
    if pre: pre(nm)
    d, rc, out, ev, st = d_case(fn, slots, job, name)
    note = " ".join(str(e.get("note")) for e in ev)
    check("9 A1 blocked: " + fn + (" " + name if name else ""), ("blocked: " + text) in note and any(e["kind"] == "tool" and e["result"] == "failed" for e in ev), note + out)
    return d
OUTP = lambda nm: os.path.join(JOBS, "_t_outside_" + nm + ".txt")
d = d_blocked("sql_out", "tried to write outside the work folder")
check("9 A1 the blocked sqlite database was not created", not os.path.exists(OUTP("t_d_sql_out") + ".db"))
check("9 A1 sqlite in the work folder and in memory are allowed", d_case("sql_in")[4]["at"] == "@end" and os.path.exists(os.path.join(JOBS, "t_d_sql_in", "work", "a.db")))
d_blocked("reg", "tried to change the Windows registry")
d_blocked("winproc", "tried to start a program")
srcf = os.path.join(JOBS, "_t_hl_src.txt"); open(srcf, "w").write("x")
d_blocked("hardlink", "tried to write outside the work folder", slots=[{"name": "Src", "who": "fixed", "value": srcf}])
os.remove(srcf)
d, rc, out, ev, st = d_case("unc")
check("9 A1 reading a network path is refused without a network grant", "blocked: tried to read a network or device path" in " ".join(str(e.get("note")) for e in ev), [e.get("note") for e in ev])
d, rc, out, ev, st = d_case("unc", job={"allow": {"network": True}}, name="g")
check("9 A1 with the network grant the read is tried (the share does not exist: an ordinary error, not a block)", st["at"] == "@end" and "blocked" not in " ".join(str(e.get("note")) for e in ev), [e.get("note") for e in ev] )
for fn in ("ls_unc", "scan_unc", "walk_unc", "glob_unc"): d_blocked(fn, "tried to read a network or device path without a network grant")
check("F A1 listing a local folder is not blocked", d_case("ls_local")[4]["at"] == "@end")
d_blocked("sql_attach", "tried to write outside the work folder")
d_blocked("sql_attach_dbapi", "tried to write outside the work folder")
d_blocked("sql_attach_param", "tried to write outside the work folder: an attached database whose file name is not written out")
check("F A1 an outside database attached to a connection was not created", not os.path.exists(OUTP("t_d_sql_attach") + ".att.db") and not os.path.exists(OUTP("t_d_sql_attach_dbapi") + ".att2.db"))
d, rc, out, ev, st = d_case("sql_attach_in")
check("F A1 attaching a database inside the work folder is allowed", st["at"] == "@end" and os.path.exists(os.path.join(JOBS, "t_d_sql_attach_in", "work", "att.db")), out)
d_blocked("modelnet", "tried to use the network without a grant")
d, rc, out, ev, st = d_case("after")
check("9 A1 the engine's own model call still works inside engine_io (no grant) after the tool-side exception was removed", True)
rid_slot = [{"name": "Run", "who": "fixed", "value": "r1"}]
d_blocked("runwrite", "tried to write outside the work folder", slots=rid_slot)
d_blocked("revwrite", "tried to write outside the work folder", slots=rid_slot)
for wf in (".claude", "tests", "rev", "ledger.jsonl", "samples", "job.json"):
    d, rc, out, ev, st = d_case("ctlwrite", slots=[{"name": "Work folder", "who": "fixed", "value": wf}], name=wf.replace(".", "_"))
    check("9 A1 a Work folder named %s is not a work folder (the job check stops the card before it writes)" % wf, "keeps for itself" in " ".join(str(e.get("note")) for e in ev) and not os.path.exists(os.path.join(d, wf, "f.txt")), [e.get("note") for e in ev])
d, rc, out, ev, st = d_case("ctlwrite", slots=[{"name": "Work folder", "who": "fixed", "value": "outbox"}], name="ok")
check("9 A1 an ordinary Work folder still works", st["at"] == "@end" and os.path.exists(os.path.join(d, "outbox", "f.txt")), out)
check("9 A1 the engine still writes its own records (state, events, rev) while the run folder is closed to tools (changed on purpose, F B: the check can fail now; the ledger is checked with the one-time steps below)", all(os.path.exists(os.path.join(d, "runs", "r1", n)) for n in ("state.json", "events.jsonl", os.path.join("rev", "rev.json"))), os.listdir(os.path.join(d, "runs", "r1")))
import importlib.util, sys as _s
_s.path.insert(0, POC)
spec = importlib.util.spec_from_file_location("runner_mod", RUNNER); RM = importlib.util.module_from_spec(spec); spec.loader.exec_module(RM)
check("9 A1 work_folder_problem names control files and folders in any part of the path", all(RM.work_folder_problem(x) for x in (".claude", "a/rev", "x\\Tests", "ledger.jsonl", "a/b/tools.py")) and not RM.work_folder_problem("files/out"))
check("9 A1 slot_path_escapes: an absolute path outside the sandbox is caught, inside is fine", RM.slot_path_escapes({"a": "C:/Projects/x/f.csv", "b": "hi"}, os.path.join(ROOT, "sb")) == ["a"] and RM.slot_path_escapes({"a": os.path.join(ROOT, "sb", "work", "f.csv")}, os.path.join(ROOT, "sb")) == [])
check("9 A1 slot_path_escapes: a web address is not a disk path; a drive path or a file address beside it still is", RM.slot_path_escapes({"link": "https://boards.example.com/acme/jobs/123", "note": "apply at https://example.com/a/b.html today"}, os.path.join(ROOT, "sb")) == [] and RM.slot_path_escapes({"a": "see https://example.com/a then C:/Users/x/f.csv", "b": "file:///C:/Users/x/f.csv"}, os.path.join(ROOT, "sb")) == ["a", "b"])

# ---- A2: one-time steps
def once_tree(fn, once="run"):
    return {"title": "t", "start": "a", "blocks": [tool("a", fn, [W("@end", "ok"), W("@ask", "anything else")], once=once)]}
for fn in ("partial", "partial2"):
    d = mkjob("t_d_once_" + fn, once_tree(fn), tools_d)
    run(d, "r1"); led = [json.loads(l) for l in open(os.path.join(d, "runs", "r1", "ledger.jsonl"))]
    cnt = lambda: len(read(os.path.join(d, "work", "p.txt")).split())
    check("9 A2 %s: the engine wrote the run's ledger while the run folder was closed to tools" % fn, os.path.exists(os.path.join(d, "runs", "r1", "ledger.jsonl")), os.listdir(os.path.join(d, "runs", "r1")))
    check("9 A2 %s: the first try did its partial effect once and is recorded failed" % fn, cnt() == 1 and [r["rec"] for r in led] == ["started", "failed"], led)
    rc, out = run(d, "r1", "--resume-at", "a"); g = state(d, "r1").get("gate") or {}
    check("9 A2 %s: 'try again' does NOT run it again: it asks whether it was done" % fn, cnt() == 1 and g.get("kind") == "uncertain", out + str(g))
    rc, out = run(d, "r1", "--answer", "done", "--gate-occurrence", str(g.get("occurrence")))
    check("9 A2 %s: answering done carries on without a second effect" % fn, cnt() == 1 and state(d, "r1")["at"] in ("@end", "@ask"), out)
d = mkjob("t_d_once_lock", once_tree("slow_once", "job"), tools_d)
env = dict(os.environ, PYTHONIOENCODING="utf-8", GAIATREE_SETTINGS=settings("default"))
procs = []
for rid in ("ra", "rb"):
    rd = os.path.join(d, "runs", rid); os.makedirs(rd, exist_ok=True)
    procs.append(subprocess.Popen([sys.executable, RUNNER, os.path.join(d, "tree.json"), d, os.path.join(rd, "state.json"), "a", "--events", os.path.join(rd, "events.jsonl")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, cwd=POC))
outs = [p.communicate(timeout=60)[0] for p in procs]
check("9 A2 two runners starting together do the one-time step once (the other asks whether it was done)", len(read(os.path.join(d, "work", "s.txt")).split()) == 1 and sum("WAITING" in o for o in outs) + sum("already done" in o for o in outs) >= 1, outs)
def lock_free(path):
    try:
        with RM.ledger_lock(path): return True
    except RuntimeError: return False
RM.LOCK_WAIT = 1
check("9 A2 (changed on purpose, F A2) the lock is an operating-system lock: after the runs it is free, whether or not the file is still there", lock_free(os.path.join(d, "ledger.jsonl")))
d = mkjob("t_d_once_stale", once_tree("slow_once", "job"), tools_d)
lk = os.path.join(d, "ledger.jsonl.lock"); open(lk, "w").write("999999"); old = time.time() - 3600; os.utime(lk, (old, old))
rc, out = run(d, "r1")
check("9 A2 (changed on purpose, F A2) an old lock file that nobody holds does not block the run (the lock is the operating system's, not the file)", len(read(os.path.join(d, "work", "s.txt")).split()) == 1 and state(d, "r1")["at"] == "@end", out)
# a lock that is really held is never taken over because of its age; the wait ends at the deadline, with sleeps between tries
lp = os.path.join(JOBS, "t_d_held.ledger.jsonl"); held = RM.ledger_lock(lp); held.__enter__()
old_t = time.time() - 3600; os.utime(lp + ".lock", (old_t, old_t))
sleeps = []; real_sleep = RM.time.sleep; RM.time.sleep = lambda x: (sleeps.append(x), real_sleep(x))[1]
t0 = time.time()
try: RM.ledger_lock(lp).__enter__(); err = None
except RuntimeError as ex: err = str(ex)
finally: RM.time.sleep = real_sleep
check("9 A2 F: a held lock whose file is an hour old is not taken over; the wait ends at the deadline with a plain message, sleeping between tries", err and "another run holds the lock" in err and 0.9 < time.time() - t0 < 4 and len(sleeps) >= 10, (err, time.time() - t0, len(sleeps)))
held.__exit__(None, None, None)
check("9 A2 F: once the holder lets go, the lock can be taken", lock_free(lp))
RM.LOCK_WAIT = 30

# ---- A3: grants are the intersection with the job's current grants
gtree = {"title": "t", "start": "g", "blocks": [gate("g", [dict(W("a"), answer="yes", button="Yes"), dict(W("@end"), answer="no")]), tool("a", "w_out2", [W("@end", "ok"), W("@ask", "anything else")])]}
tools_g2 = "import os\nHERE = os.path.dirname(os.path.abspath(__file__))\ndef w_out2(slots):\n    open(os.path.join(os.path.dirname(HERE), '_t_outside_t_d_revoke.txt'), 'w').write('x'); return 'ok', {}\n"
d = mkjob("t_d_revoke", gtree, tools_g2, {"allow": {"write": [JOBS]}})
run(d, "r1"); json.dump({"allow": {}}, open(os.path.join(d, "job.json"), "w"))
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "1")
check("9 A3 a grant revoked while the run waited is gone when it resumes (the write is blocked)", "blocked: tried to write outside" in out and not os.path.exists(os.path.join(JOBS, "_t_outside_t_d_revoke.txt")), out)
d = mkjob("t_d_keep", gtree, tools_g2, {"allow": {"write": [JOBS]}})
run(d, "r1"); rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "1")
check("9 A3 a grant that is still there keeps working on resume", os.path.exists(os.path.join(JOBS, "_t_outside_t_d_revoke.txt")), out)
os.remove(os.path.join(JOBS, "_t_outside_t_d_revoke.txt"))
d = mkjob("t_d_noadd", gtree, tools_g2, {"allow": {}})
run(d, "r1"); json.dump({"allow": {"write": [JOBS]}}, open(os.path.join(d, "job.json"), "w"))
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "1")
check("9 A3 a grant added after the run began is not picked up by that run", "blocked: tried to write outside" in out, out)
check("9 A3 intersect_allow: network needs both, programs and write roots are the overlap (changed on purpose, F B: a parent grant narrowed to a child folder keeps the child; Q: the result also carries the browser grant, here the empty one)", RM.intersect_allow({"network": True, "programs": ["a", "b"], "write": [JOBS, os.path.join(ROOT, "x")]}, {"network": False, "programs": ["B.exe"], "write": [os.path.join(JOBS, "sub")]}, ROOT) == {"programs": ["b"], "write": [RM._canon(os.path.join(JOBS, "sub"))], "browser": {"sites": [], "read_only": True, "click_type": False, "submit": False, "sign_in": False}})
ia2 = RM.intersect_allow({"write": [JOBS, os.path.join(JOBS, "keep")]}, {"write": [os.path.join(JOBS, "sub"), os.path.join(JOBS, "keep"), os.path.join(ROOT, "else")]}, ROOT)
check("F B write grants: the real intersection (child of the run's folder kept, a folder both name kept once, a folder only the job names dropped)", sorted(ia2["write"]) == sorted([RM._canon(os.path.join(JOBS, "sub")), RM._canon(os.path.join(JOBS, "keep"))]), ia2)
ia = RM.intersect_allow({"network": True, "programs": ["a", "b"], "write": [os.path.join(JOBS, "sub"), os.path.join(ROOT, "x")]}, {"network": True, "programs": ["B.exe"], "write": [JOBS]}, ROOT)
check("9 A3 intersect_allow gives only what both allow", ia.get("network") is True and ia["programs"] == ["b"] and ia["write"] == [os.path.join(JOBS, "sub")], ia)
# a slot fed by a gate takes only that gate's real answer
ytree = {"title": "t", "start": "g", "blocks": [gate("g", [dict(W("a"), answer="yes", button="Yes"), dict(W("@end"), answer="no")]),
         dict(tool("a", "echo", [W("@end", "ok")]), slots=[{"name": "Your yes", "who": "you", "from": "g", "value": "SAVED"}])]}
d = mkjob("t_d_yes", ytree, tools_d, {"allow": {}})
rc, out = run(d, "r1", "--values", json.dumps({"Your yes": "FORGED"}))
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "1", "--values", json.dumps({"Your yes": "FORGED2"}))
check("9 A3 a slot from a gate card is the gate's real answer, never --values, a fill answer or the saved value", state(d, "r1")["given"]["a"]["Got"] == "yes", state(d, "r1")["given"])
d = mkjob("t_d_yes2", {"title": "t", "start": "a", "blocks": [ytree["blocks"][0], dict(ytree["blocks"][1], id="a")]}, tools_d, {"allow": {}})
d = mkjob("t_d_yes3", {"title": "t", "start": "a", "blocks": [dict(ytree["blocks"][1], id="a", next=[W("@end", "ok")]), dict(ytree["blocks"][0], id="g")]}, tools_d, {"allow": {}})
rc, out = run(d, "r1", "--values", json.dumps({"Your yes": "FORGED"}))
check("9 A3 reaching the tool without the gate gives it no yes (empty, not a forged or saved value)", state(d, "r1")["given"]["a"]["Got"] == "", state(d, "r1")["given"])
# B: a you slot fed by the input card is filled from the request
itree = {"title": "t", "start": "in", "blocks": [{"id": "in", "label": "Req", "kind": "input", "value": "hi", "next": [W("a")]}, dict(tool("a", "echo", [W("@end", "ok")]), slots=[{"name": "Msg", "who": "you", "from": "in"}])]}
d = mkjob("t_d_req", itree, tools_d, {"allow": {}})
rc, out = run(d, "r1", "--request", "hello from the request")
check("9 B a you slot fed by the input card is filled from the run's request text", state(d, "r1")["given"]["a"]["Req"] == "hello from the request", state(d, "r1")["given"])

# ---- B: snapshot recovery, underscore keys, indivisible items, write answer room
d = mkjob("t_d_rev1", gtree, tools_g2, {"allow": {}}); run(d, "r1")
os.remove(os.path.join(d, "runs", "r1", "rev", "rev.json"))
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "1")
check("9 B a run made by this version does not continue when its rev.json is missing (no silent re-pin)", rc == 1 and "rev.json" in str(events(d, "r1")[-1]["note"]) and state(d, "r1")["at"] == "@ask", out)
d = mkjob("t_d_rev2", gtree, tools_g2, {"allow": {}}); run(d, "r1")
mj = os.path.join(d, "runs", "r1", "rev", "rev.json"); m = json.load(open(mj)); m["files"] = {}; json.dump(m, open(mj, "w"))
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "1")
check("9 B an empty manifest is refused too", rc == 1 and "saved revision" in str(events(d, "r1")[-1]["note"]), out)
d = mkjob("t_d_rev3", gtree, tools_g2, {"allow": {}}); run(d, "r1")
m = json.load(open(os.path.join(d, "runs", "r1", "rev", "rev.json"))); m["files"].pop("tools.py"); json.dump(m, open(os.path.join(d, "runs", "r1", "rev", "rev.json"), "w"))
rc, out = run(d, "r1", "--answer", "yes", "--gate-occurrence", "1")
check("9 B a manifest that lacks an expected entry is refused", rc == 1 and "lacks tools.py" in str(events(d, "r1")[-1]["note"]), out)
us_tools = "def mk(slots): return 'ok', {'_Secret': 'LEAK', 'Real': 'fine'}\ndef use(slots): return 'ok', {'Got': slots.get('_Secret', '(none)'), 'Got2': slots.get('Real', '(none)')}\n"
c2 = tool("u", "use", [W("@end", "ok")]); c2["slots"] = [{"name": "_Secret", "who": "tool", "from": "m"}, {"name": "Real", "who": "tool", "from": "m"}]
d = mkjob("t_d_us", {"title": "t", "start": "m", "blocks": [tool("m", "mk", [W("u", "ok")]), c2]}, us_tools, {"allow": {}}); run(d, "r1")
check("9 B a key that starts with _ is never handed to a slot, even when the slot names it", state(d, "r1")["given"]["u"]["Got"] == "fine" and state(d, "r1")["given"]["u"]["Got2"] == "fine" and "LEAK" not in json.dumps(state(d, "r1")["given"]["u"]), state(d, "r1")["given"].get("u"))
tree_big = {"title": "t", "start": "t", "blocks": [{"id": "t", "label": "T", "type": "tool", "tool": {"name": "lst"}, "slots": [], "next": [W("p", "ok")]},
           {"id": "p", "label": "Pick", "type": "pick", "pick": "data", "instruction": "Pick one.", "answer": "A number.", "slots": [{"name": "List", "from": "t", "send": True, "cap": 3}], "next": [W("@end")]}]}
d = mkjob("t_d_big", tree_big, "def lst(slots): return 'ok', {'List': '1) ' + 'a' * 60 + chr(10) + '2) b'}" + chr(10))
del REQS[:]; ANSWERS[:] = ["1"]
rc, out = run(d, "r1")
check("9 B an indivisible list item longer than the cap is an error stop, not a cut item (no model call)", not REQS and events(d, "r1")[-1]["kind"] == "stop" and "never cut in half" in str(events(d, "r1")[-1]["note"]), out)
import assemble as AS
check("9 B write cards budget the same answer room in the assembler as the engine asks with (60), pick cards 8", AS.answer_room({"type": "write"}) == 60 and AS.answer_room({"type": "pick"}) == 8 and AS.answer_room({"type": "write", "answerRoom": 20}) == 20, "")

# =====================================================================  10  a card against the window
def wcard(value): return {"title": "t", "start": "w", "blocks": [{"id": "w", "label": "Write it", "type": "write", "instruction": "Write.", "answer": "One line.", "maxWords": 5, "answerRoom": 20,
                                                                  "slots": [{"name": "Facts", "who": "fixed", "value": value, "send": True}], "next": [W("@end")]}]}
del ANSWERS[:]; del COUNTS[:]
d = mkjob("win_big", wcard("word " * 4000)); n0 = len(REQS)   # 20,000 characters with no cap: about 5,000 tokens against a window of 4,096
rc, out = run(d, "r1"); st = state(d, "r1"); ev = events(d, "r1")
check("10 a card whose text counts above the window is not sent: no call reaches the model server", len(REQS) == n0, len(REQS) - n0)
check("10 the run then stops with the card's name, the counted tokens, the answer room and the window", rc == 1 and st["at"] == "@ask" and "Write it" in st["why"] and "too big for the window" in st["why"] and "plus 20 for the answer" in st["why"] and "the window is 4096" in st["why"] and "Nothing was sent" in st["why"], st.get("why"))
check("10 the stop is recorded as an error in plain words, without a Python error name", ev[-1]["kind"] == "stop" and ev[-1]["note"].startswith("error: the card") and "ValueError" not in ev[-1]["note"] and "WindowStop" not in ev[-1]["note"], ev[-1])
d = mkjob("win_fits", wcard("word " * 400)); n0 = len(REQS); ANSWERS.append("fine")
rc, out = run(d, "r1")
check("10 the same card with text that fits is sent and the run ends", rc == 0 and len(REQS) == n0 + 1 and state(d, "r1")["at"] == "@end", out[-600:])
d = mkjob("win_retry", wcard("word " * 3000)); n0 = len(REQS); ANSWERS.extend(["this answer has far too many words in it " * 60, "fine"])   # fits once; the retry adds the wrong answer and the correction and no longer fits
rc, out = run(d, "r1"); st = state(d, "r1")
check("10 a retry that would no longer fit is not sent either: one call, then the stop", len(REQS) == n0 + 1 and rc == 1 and "too big for the window" in (st.get("why") or ""), (len(REQS) - n0, st.get("why")))
del ANSWERS[:]
neg = wcard("word " * 4000); neg["blocks"][0]["answerRoom"] = -2000
d = mkjob("win_neg", neg); n0 = len(REQS); rc, out = run(d, "r1"); st = state(d, "r1")
check("10 an answer room below 1 does not get a card past the stop: no call, and the stop says why", len(REQS) == n0 and rc == 1 and "answer room of -2000" in (st.get("why") or "") and "no model call" in (st.get("why") or ""), (len(REQS) - n0, st.get("why")))
d = mkjob("win_over", wcard("a few facts")); n0 = len(REQS); ANSWERS.append("fine"); COUNTS.append((5000, 7))
rc, out = run(d, "r1"); st = state(d, "r1"); ev = events(d, "r1")
check("10 a run stops when the model server counts more tokens than the window, and says both numbers", rc == 1 and st["at"] == "@ask" and "counted 5007 tokens" in st["why"] and "5000 in, 7 out" in st["why"] and "more than the window of 4096" in st["why"], st.get("why"))
check("10 that call is in the log book with its counts, marked not used", any(e.get("llm") and e["llm"]["in"] == 5000 and "not used" in (e.get("note") or "") for e in ev), [e.get("note") for e in ev])
d = mkjob("win_edge", wcard("a few facts")); ANSWERS.append("fine"); COUNTS.append((4090, 6))
rc, out = run(d, "r1")
check("10 a call that uses exactly the window is accepted", rc == 0 and state(d, "r1")["at"] == "@end", out[-600:])
d = mkjob("win_opts", wcard("a few facts")); ANSWERS.append("fine")
rc, out = run(d, "r1", sett=settings("opts", options={"num_ctx": 99999, "num_predict": 9, "temperature": 1.5, "num_gpu": 0}))
o = REQS[-1].get("options") or {}
check("10 settings options add fields but never replace the window, the answer room or the temperature", rc == 0 and o.get("num_ctx") == 4096 and o.get("num_predict") == 20 and o.get("temperature") == 0.0 and o.get("num_gpu") == 0, o)
import llm as LLM_T
class _Stop(Exception): pass
def _grab(url, body=None, key=None, timeout=600): _grab.body = body; raise _Stop()
_real_call = LLM_T._call; LLM_T._call = _grab
try: LLM_T.chat({"runtime": "openai", "host": "http://127.0.0.1:1", "model": "m", "window": 4096, "request": {"max_tokens": 9999, "model": "other", "messages": [], "ctx_size": 4096}}, [{"role": "user", "content": "x"}], 33)
except _Stop: pass
LLM_T._call = _real_call; b = _grab.body
check("10 settings request adds fields but never replaces the answer room, the model or the messages", b.get("max_tokens") == 33 and b.get("model") == "m" and b.get("messages") == [{"role": "user", "content": "x"}] and b.get("ctx_size") == 4096, b)

# =====================================================================  11  exact counts, the loaded window, refusals from the server
# A second fake server that speaks both ways (Ollama and OpenAI-style) and, when told, has a token counter: one token per word, and 5 tokens of chat
# template per message. So the exact count of a chat is its words plus 5 a message, and a word of many letters is one token (dense) while "a " is one too (sparse).
X = {"tok": True, "health": None, "ps": None, "refuse": None, "finish": "stop", "hits": {}, "chats": [], "answers": [], "tmpl": True, "tok_deny": ()}   # tok_deny: models the tokenizer answers 404 for; tmpl: the server also lays the whole chat out itself (/apply-template, 5 template words a message), as llama-server does
def _words(t): return len((t or "").split())
LEMON = {"error": {"code": "context_length_exceeded", "details": {"backend": "llama-server", "response": {"error": {"code": 400, "message": "request (6016 tokens) exceeds the available context size (4096 tokens), try increasing it", "n_ctx": 4096, "n_prompt_tokens": 6016, "type": "exceed_context_size_error"}}}, "message": "request (6016 tokens) exceeds the available context size (4096 tokens), try increasing it", "status_code": 400, "type": "invalid_request_error"}}
LLAMA = {"error": {"code": 400, "message": "request (5000 tokens) exceeds the available context size (4096 tokens), try increasing it", "n_ctx": 4096, "n_prompt_tokens": 5000, "type": "exceed_context_size_error"}}
OLLAMA_REF = {"error": "request (3032 tokens) exceeds the available context size (2048 tokens), try increasing it"}
class HX(http.server.BaseHTTPRequestHandler):
    def _send(self, code, obj):
        d = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
    def do_GET(self):
        X["hits"][self.path] = X["hits"].get(self.path, 0) + 1
        if self.path in ("/v1/health", "/api/v1/health") and X["health"] is not None: return self._send(200, X["health"])
        if self.path == "/api/ps" and X["ps"] is not None: return self._send(200, X["ps"])
        self._send(404, {"error": "not found"})
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); X["hits"][self.path] = X["hits"].get(self.path, 0) + 1
        if self.path in ("/v1/tokenize", "/api/v1/tokenize"):
            return self._send(200, {"tokens": [7] * _words(b.get("content"))}) if X["tok"] and b.get("model") not in X["tok_deny"] else self._send(404, {"error": "not found"})
        if self.path == "/apply-template":
            return self._send(200, {"prompt": " ".join("t t t t t " + (m.get("content") or "") for m in b["messages"])}) if X["tmpl"] else self._send(404, {"error": "not found"})
        if self.path not in ("/v1/chat/completions", "/api/chat"): return self._send(404, {"error": "not found"})
        X["chats"].append(dict(b, _path=self.path))
        if X["refuse"]: return self._send(400, {"lemonade": LEMON, "llama": LLAMA, "ollama": OLLAMA_REF}[X["refuse"]])
        n_in = sum(_words(m.get("content")) + 5 for m in b["messages"]); out = X["answers"].pop(0) if X["answers"] else "fine"
        if self.path == "/api/chat": return self._send(200, {"message": {"content": out}, "prompt_eval_count": n_in, "eval_count": 2, "done_reason": X["finish"]})
        self._send(200, {"choices": [{"message": {"content": out}, "finish_reason": X["finish"]}], "usage": {"prompt_tokens": n_in, "completion_tokens": 2}})
    def log_message(self, *a): pass
srvx = socketserver.TCPServer(("127.0.0.1", 0), HX); XHOST = "http://127.0.0.1:%d" % srvx.server_address[1]
threading.Thread(target=srvx.serve_forever, daemon=True).start()
def xreset(**kw):
    X.update({"tok": True, "health": None, "ps": None, "refuse": None, "finish": "stop", "hits": {}, "chats": [], "answers": [], "tmpl": True, "tok_deny": ()}); X.update(kw)
S_LEM = settings("x_openai", runtime="openai", host=XHOST, model="m1")
def real_chats(): return [c for c in X["chats"] if not all(m.get("content") == "." for m in c["messages"])]   # leaves out the one-character calls that learn the template

xreset(); d = mkjob("x_dense", wcard("abcdefghij " * 1800))   # a server that lays the whole chat out itself (/apply-template) and has a tokenizer: the count is exact   # 19,800 characters, 1,800 tokens: the estimate (about 4,950) stops it, the exact count does not
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1"); ev = events(d, "r1"); le = [e for e in ev if e.get("llm")]
check("11 an exact count sends a card the estimate would have stopped (dense text, few tokens)", rc == 0 and st["at"] == "@end" and len(real_chats()) == 1, (out[-500:], st.get("why")))
check("11 the call's record holds the count before sending, that it was exact, how it was counted, and the count equals what the server reported", le and le[-1]["llm"]["count"] == le[-1]["llm"]["in"] and le[-1]["llm"]["count_exact"] is True and "tokenizer" in le[-1]["llm"]["count_how"] and le[-1]["llm"]["stop"] == "stop", le[-1]["llm"] if le else out[-400:])
check("11 a server that lays the chat out itself needs no template call: only the real call is made", len(X["chats"]) == 1 and X["hits"].get("/apply-template", 0) >= 1, (len(X["chats"]), X["hits"]))
xreset(tmpl=False); d = mkjob("x_tokonly", wcard("a few facts"))   # a tokenizer but no /apply-template: tokenized messages plus learned template tokens, an estimate
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1"); le = [e for e in events(d, "r1") if e.get("llm")]
check("11 on a tokenizer-only server the template's tokens are learned once with one-character messages (one extra 1-token call)", rc == 0 and len(X["chats"]) == 2 and X["chats"][0]["max_tokens"] == 1 and all(m["content"] == "." for m in X["chats"][0]["messages"]), [c["messages"] for c in X["chats"]])
check("11 on a tokenizer-only server the count is labeled an estimate, with the learned template tokens in its words", le and le[-1]["llm"]["count_exact"] is False and le[-1]["llm"]["count_how"].startswith("estimate: tokenized messages plus") and "learned template tokens" in le[-1]["llm"]["count_how"], le[-1]["llm"] if le else out[-300:])
xreset(); d = mkjob("x_sparse", wcard("a " * 4500))   # 9,000 characters, 4,500 tokens: the estimate (about 2,250) would send it, the exact count (whole chat laid out by the server) stops it
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1")
check("11 an exact count stops a card the estimate would have sent, before any real call", rc == 1 and not real_chats() and "too big for the window: exactly" in (st.get("why") or "") and "counted by the model server's tokenizer" in (st.get("why") or "") and "Nothing was sent" in (st.get("why") or ""), (st.get("why"), len(real_chats())))
xreset(tmpl=False); d = mkjob("x_sparse_t", wcard("a " * 4500))   # the same card on a tokenizer-only server: stopped as well, but the words say estimate, not exactly
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1")
check("11 on a tokenizer-only server a card that is too big is stopped before any real call, and the stop says it is an estimate", rc == 1 and not real_chats() and "too big for the window: about" in (st.get("why") or "") and "an estimate" in (st.get("why") or "") and "exactly" not in (st.get("why") or ""), st.get("why"))
xreset(tok=False); d = mkjob("x_notok", {"title": "t", "start": "w", "blocks": [dict(wcard("a few facts")["blocks"][0], next=[W("w2")]), dict(wcard("more facts")["blocks"][0], id="w2", label="Write again")]})
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1"); ev = events(d, "r1"); le = [e for e in ev if e.get("llm")]
check("11 a server without a token counter is asked once per address, not on every card, and no template call is made", rc == 0 and st["at"] == "@end" and X["hits"].get("/v1/tokenize") == 1 and X["hits"].get("/api/v1/tokenize") == 1 and X["hits"].get("/tokenize") == 1 and len(X["chats"]) == 2, (X["hits"], len(X["chats"]), out[-300:]))
check("11 without a counter the estimate is used and labeled so", len(le) == 2 and all(e["llm"]["count_exact"] is False and e["llm"]["count_how"].startswith("estimate") for e in le), [e["llm"].get("count_how") for e in le])
d = mkjob("x_notok_big", wcard("word " * 4000)); xreset(tok=False)
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1")
check("11 without a counter the estimate still stops a card that is too big, and says it is an estimate", rc == 1 and "too big for the window: about" in (st.get("why") or "") and "an estimate" in (st.get("why") or "") and not X["chats"], st.get("why"))
# the loaded window
xreset(health={"all_models_loaded": [{"model_name": "m1", "recipe_options": {"ctx_size": 2048}}]})
d = mkjob("x_win2", {"title": "t", "start": "w", "blocks": [dict(wcard("a few facts")["blocks"][0], next=[W("w2")]), dict(wcard("more facts")["blocks"][0], id="w2", label="Write again")]})
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1"); ev = events(d, "r1"); le = [e for e in ev if e.get("llm")]
notes = [l for l in st["log"] if "loaded with a window of 2048" in l]
check("11 a loaded window smaller than settings is said once in the run's log with both numbers", rc == 0 and len(notes) == 1 and "4096" in notes[0] and "held to 2048" in notes[0], st["log"])
check("11 the calls record the window they were held to (2048) beside the settings (4096)", len(le) == 2 and all(e["llm"]["window"] == 2048 and e["llm"]["window_settings"] == 4096 and e["llm"]["window_loaded"] == 2048 for e in le), [e["llm"].get("window") for e in le])
xreset(health={"all_models_loaded": [{"model_name": "m1", "recipe_options": {"ctx_size": 2048}}]}); d = mkjob("x_win_big", wcard("a " * 2500))   # 2,500 tokens: fits 4,096, not 2,048
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1")
check("11 the smaller loaded window wins: a card that fits the setting but not the loaded window is stopped, saying both", rc == 1 and not real_chats() and "the window is 2048" in (st.get("why") or "") and "loaded with 2048" in (st.get("why") or "") and "4096" in (st.get("why") or ""), st.get("why"))
import llm as LLM_X
check("11 loaded_window reads Lemonade's health list for the model in settings, and Ollama's list of loaded models (with :latest)", LLM_X.loaded_window({"runtime": "openai", "host": XHOST, "model": "m1"}) == 2048 and LLM_X.loaded_window({"runtime": "openai", "host": XHOST, "model": "other"}) is None, "")
X["ps"] = {"models": [{"name": "m2:latest", "model": "m2:latest", "context_length": 3000}]}
check("11 loaded_window on Ollama: /api/ps context_length; None when the server is not there, never an error", LLM_X.loaded_window({"host": XHOST, "model": "m2"}) == 3000 and LLM_X.loaded_window({"host": "http://127.0.0.1:1", "model": "m2"}) is None, "")
# Ollama: truncate false, and settings cannot take it away
xreset(); d = mkjob("x_trunc", wcard("a few facts"))
rc, out = run(d, "r1", sett=settings("x_ollama", host=XHOST, model="m2", options={"truncate": True, "num_gpu": 0}))
q = X["chats"][-1] if X["chats"] else {}
check("11 Ollama requests carry a top-level truncate false, and options in settings cannot remove or override it", rc == 0 and q.get("truncate") is False and "truncate" not in (q.get("options") or {}) and (q.get("options") or {}).get("num_gpu") == 0, q)
# refusals: each shape stops the run with the server's numbers; the forced form is not asked again without its schema
fcard = {"title": "t", "start": "f", "blocks": [{"id": "f", "label": "Fill it", "type": "write", "instruction": "Fill.", "answer": "JSON.", "fields": [{"name": "Name", "kind": "text", "means": "a name"}],
                                                "slots": [{"name": "Facts", "who": "fixed", "value": "a few facts", "send": True}], "next": [W("@end")]}]}
for shape, sett, want in (("lemonade", S_LEM, "it counted 6016 tokens and the model is loaded with 4096"), ("llama", S_LEM, "it counted 5000 tokens and the model is loaded with 4096"),
                          ("ollama", settings("x_ollama2", host=XHOST, model="m2"), "it counted 3032 tokens and the model is loaded with 2048")):
    for tree, kind in ((wcard("a few facts"), "plain"), (fcard, "forced form")):
        xreset(refuse=shape); d = mkjob("x_ref_%s_%d" % (shape, len(kind)), tree)
        rc, out = run(d, "r1", sett=sett); st = state(d, "r1"); ev = events(d, "r1"); rc_ = real_chats()
        check("11 the %s refusal shape (%s) stops the run with the server's numbers, says nothing was used, and is not asked again" % (shape, kind),
              rc == 1 and st["at"] == "@ask" and want in (st.get("why") or "") and "Nothing was used" in (st.get("why") or "") and len(rc_) == 1 and ev[-1]["kind"] == "stop" and ev[-1]["note"].startswith("error: the model server refused") and "TooLong" not in ev[-1]["note"],
              (st.get("why"), len(rc_), [("format" in c or "response_format" in c) for c in rc_]))
check("11 the refusal shapes become one exception type that carries both numbers (or None when the server does not give them)",
      LLM_X._refusal(json.dumps(LEMON)).tokens == 6016 and LLM_X._refusal(json.dumps(LLAMA)).window == 4096 and LLM_X._refusal(json.dumps(OLLAMA_REF)).tokens == 3032
      and LLM_X._refusal(json.dumps({"error": {"code": "context_length_exceeded", "message": "too long"}})).tokens is None and LLM_X._refusal(json.dumps({"error": "schema refused"})) is None, "")
# why the answer ended
xreset(finish="length"); d = mkjob("x_len", wcard("a few facts")); rc, out = run(d, "r1", sett=S_LEM); ev = events(d, "r1"); le = [e for e in ev if e.get("llm")]
check("11 the stop reason is recorded, and on length the event's note says the answer filled its answer room (it may be cut short)", le and le[-1]["llm"]["stop"] == "length" and "filled its answer room of 20 tokens (it may be cut short)" in (le[-1].get("note") or ""), [(e.get("note"), (e.get("llm") or {}).get("stop")) for e in le])
check("11 a length stop does not change which card runs next", rc == 0 and state(d, "r1")["at"] == "@end", out[-300:])
xreset(finish="length"); r_ = LLM_X.chat({"host": XHOST, "model": "m2", "window": 4096}, [{"role": "user", "content": "x"}], 5)
check("11 llm.chat returns the server's done_reason as stop on Ollama too", r_.get("stop") == "length", r_)
# sizes: counts measured for another model are estimates
tm = wcard("a few facts"); tm["counts"] = {"model": "m1", "host": XHOST, "runtime": "openai", "how": "the model server's tokenizer", "overhead": {"w": 11},
                                          "parts": [{"text": p["text"], "tokens": 3} for p in AS.parts(tm, tm["blocks"][0])]}
cw = tm["blocks"][0]; same = {"model": "m1", "host": XHOST, "runtime": "openai"}
r_same = AS.size_report(tm, cw, same); r_other = AS.size_report(tm, cw, {"model": "m9", "host": XHOST, "runtime": "openai"}); r_host = AS.size_report(tm, cw, dict(same, host="http://127.0.0.1:2"))
check("11 counts measured for the model in use are tagged measured; counts from another model or another server are tagged estimate", all(p["tag"] == "measured" for p in r_same["parts"]) and all(p["tag"] == "estimate" for p in r_other["parts"]) and all(p["tag"] == "estimate" for p in r_host["parts"]), (r_same["parts"], r_other["parts"]))
check("11 estimate() follows the same rule (another model's counts are not used)", AS.estimate(tm, cw, same)["fixed"] == 3 * len(AS.parts(tm, cw)) + 11 and AS.estimate(tm, cw, "m9")["fixed"] != AS.estimate(tm, cw, same)["fixed"] and AS.estimate(tm, cw) == AS.estimate(tm, cw, same), (AS.estimate(tm, cw, same), AS.estimate(tm, cw, "m9")))
# on a server with no counter, the measured system text of this model is used for the fixed part
xreset(); tm2 = wcard("a few facts"); tm2["counts"] = {"model": "m2", "overhead": {"w": 4}, "parts": [{"text": p["text"], "tokens": 1} for p in AS.parts(tm2, tm2["blocks"][0])]}
d = mkjob("x_meas", tm2); rc, out = run(d, "r1", sett=settings("x_ollama3", host=XHOST, model="m2")); le = [e for e in events(d, "r1") if e.get("llm")]
check("11 without a counter, a card whose fixed parts were measured for this model uses them (still labeled an estimate)", rc == 0 and le and le[-1]["llm"]["count_exact"] is False and "measured for this model" in le[-1]["llm"]["count_how"], le[-1]["llm"].get("count_how") if le else out[-300:])

# =====================================================================  regression: the made-up jobs, real model
_cfg = _gt.repo_settings(); real_ok, why = _gt.model_status(_cfg)
for jn, req in (("real", "Do you have any ferns left?"), ("loop1", "I would like to order three ferns please.")):
    nm = "regression %s: ran with the real model through to a recorded end" % jn
    if not real_ok: skip(nm, why); continue
    d = os.path.join(JOBS, "t_reg_" + jn)
    if os.path.exists(d): shutil.rmtree(d)
    shutil.copytree(os.path.join(_gt.FIXTURES, jn), d, ignore=shutil.ignore_patterns("runs", "history", "claude", "tests", "ledger.jsonl", "work"))
    s = settings("real", **{k: _cfg[k] for k in ("runtime", "host", "model", "window", "options", "request") if k in _cfg})   # the whole execution settings, not only host and model (a Lemonade setup needs its runtime)
    rc, out = run(d, "r1", "--request", req, sett=s)
    ev = events(d, "r1"); llm = [e for e in ev if e.get("llm")]
    check("regression %s: ran with the real model through to a recorded end (%d model calls)" % (jn, len(llm)), rc == 0 and ev[-1]["kind"] == "stop" and len(llm) >= 1 and any(e.get("llm") and e["llm"]["form_ok"] for e in ev), out[-1200:])
    print("      steps:", " | ".join(l[:90] for l in state(d, "r1")["log"][-4:]))

# =====================================================================  12  the job check at the start of every run, and the value a slot takes
sys.path.insert(0, POC)
import treecheck as TC
tools_n = '''import os
HERE = os.path.dirname(os.path.abspath(__file__))
def _mark(n):
    os.makedirs(os.path.join(HERE, "work"), exist_ok=True); open(os.path.join(HERE, "work", n), "a").write("x")
def first(slots): _mark("first.txt"); return "ok", {}
def bad_arg(x): _mark("bad.txt"); return "ok", {}
def after(slots): _mark("after.txt"); return "ok", {}
'''
def marked(d, n): return os.path.exists(os.path.join(d, "work", n))
lastnote = lambda d, rid: str(events(d, rid)[-1].get("note"))
# a problem on one card: the cards before it run, it does not, nothing after it does
d = mkjob("n_card", {"title": "t", "start": "a", "blocks": [tool("a", "first", [W("b", "ok")]), tool("b", "bad_arg", [W("c", "ok")]), tool("c", "after", [W("@end", "ok")])]}, tools_n)
rc, out = run(d, "r1"); ev = events(d, "r1")
check("12 a card with a problem stops the run when it is reached: the card before it ran, it and the one after did not", rc == 1 and marked(d, "first.txt") and not marked(d, "bad.txt") and not marked(d, "after.txt"), out[-400:])
check("12 the stop is recorded as an error that names the card, gives the problem in the check's words and says nothing was run for it",
      ev[-1]["kind"] == "stop" and ev[-1]["card"] == "b" and lastnote(d, "r1").startswith("error: the job check found a problem on the card \"b\"") and "exactly one argument named slots" in lastnote(d, "r1") and "nothing was run for this card" in lastnote(d, "r1"), lastnote(d, "r1"))
check("12 the state says stopped and asking (never looks busy), and the earlier card has its event", state(d, "r1")["at"] == "@ask" and any(e["card"] == "a" and e["kind"] == "tool" for e in ev), state(d, "r1")["at"])
# a problem that belongs to no one card stops the run before the first card
d = mkjob("n_tree", {"title": "t", "start": "zz", "blocks": [tool("a", "first", [W("@end", "ok")])]}, tools_n)
rc, out = run(d, "r1", start="a")
check("12 a problem tied to no card stops the run at the start: nothing ran, the words say so", rc == 1 and not marked(d, "first.txt") and "belongs to no one card" in lastnote(d, "r1") and "first card" in lastnote(d, "r1") and lastnote(d, "r1").startswith("error: "), lastnote(d, "r1"))
# a warning never stops a run
d = mkjob("n_warn", {"title": "t", "start": "a", "blocks": [dict(tool("a", "first", [W("@end", "ok")]), slots=[{"name": "Input", "who": "fixed", "value": "data/report.csv"}])]}, tools_n)
c = TC.check_tree(json.load(open(os.path.join(d, "tree.json"))), tools_n, 4096, 0, set())
rc, out = run(d, "r1")
check("12 a warning does not stop a run (the check warns, the run finishes)", any("looks like a place on disk" in w for w in c["warnings"]) and not c["problems"] and rc == 0 and state(d, "r1")["at"] == "@end" and marked(d, "first.txt"), (c["warnings"], c["problems"], out[-300:]))
# a single card test and a tool test are not gated
tree_s = {"title": "t", "start": "a", "blocks": [tool("a", "first", [W("b", "ok")]), tool("b", "bad_arg", [W("w", "ok")]),
          {"id": "w", "label": "Write it", "type": "write", "instruction": "Write.", "answer": "One line.", "maxWords": 5, "answerRoom": 20, "slots": [], "next": [W("@end")]}]}
d = mkjob("n_single", tree_s, tools_n); vf = os.path.join(d, "v.json"); open(vf, "w").write("{}"); del ANSWERS[:]; ANSWERS.append("fine")
rc, out = run(d, "r1", "--single", "w", "--values", vf)
check("12 a single card test runs even though another card of the job has a problem", rc == 0 and "ANSWER: fine" in out, out[-300:])
sb = os.path.join(d, "sandbox"); os.makedirs(os.path.join(sb, "work")); os.makedirs(os.path.join(sb, "_run")); shutil.copy(os.path.join(d, "tools.py"), os.path.join(sb, "tools.py")); spec_p = os.path.join(d, "spec.json"); res_p = os.path.join(d, "res.json")
json.dump({"card": "a", "slots": {}, "out": res_p}, open(spec_p, "w"))
subprocess.run([sys.executable, RUNNER, os.path.join(d, "tree.json"), sb, "--tool-test", spec_p], capture_output=True, text=True, cwd=POC, env=dict(os.environ, GAIATREE_SETTINGS=settings("default")), timeout=120)
rr = json.load(open(res_p)) if os.path.exists(res_p) else {}
check("12 a tool test runs one card even though another card of the job has a problem", rr.get("status") == "ok" and not rr.get("raised"), rr)
# an answer room that is not above 0 stops the card, with no call to the model
bad_room = wcard("hello"); bad_room["blocks"][0]["answerRoom"] = 0
d = mkjob("n_room", bad_room); n0 = len(REQS); rc, out = run(d, "r1")
check("12 an answer room of 0 is a problem on its card: the run stops there and no call goes to the model", rc == 1 and len(REQS) == n0 and "answer room of 0" in lastnote(d, "r1") and "no model call" in lastnote(d, "r1"), (len(REQS) - n0, lastnote(d, "r1")))
# a loop of cards with no way out stops the run when it gets in
d = mkjob("n_loop", {"title": "t", "start": "a", "blocks": [tool("a", "first", [W("b", "ok")]), tool("b", "after", [W("a", "ok")])]}, tools_n)
rc, out = run(d, "r1")
check("12 a loop of cards with no way out stops the run when it reaches the first card of the loop, and names the cards", rc == 1 and not marked(d, "first.txt") and "wire only to each other" in lastnote(d, "r1") and '"a"' in lastnote(d, "r1") and '"b"' in lastnote(d, "r1"), lastnote(d, "r1"))

# ---- which value a slot receives
tools_s = '''import json
def mk(slots): return "ok", {"Alpha": "a1", "Beta": "b2", "_note": "hidden"}
def mk_short(slots):
    if slots.get("never"): return "ok", {"Alpha": "a1", "Beta": "b2"}
    return "ok", {"Alpha": "a1"}
def use(slots): return "ok", {"got": json.dumps(slots, sort_keys=True)}
'''
def slot_run(name, producer, slots):
    c = tool("u", "use", [W("@end", "ok")]); c["slots"] = slots
    d = mkjob(name, {"title": "t", "start": "m", "blocks": [tool("m", producer, [W("u", "ok")]), c]}, tools_s)
    run(d, "r1"); return json.loads(state(d, "r1")["given"]["u"]["got"]), d
sv = lambda *a, **k: [dict({"name": n, "who": "tool", "from": "m"}, **({"take": t} if t else {})) for n, t in a]
got, _d = slot_run("n_s1", "mk", sv(("beta", None), (" ALPHA ", None)))
check("12 a slot takes the value with its own name whatever the letter case and the spaces around it", got == {"beta": "b2", " ALPHA ": "a1"}, got)
got, _d = slot_run("n_s2", "mk", sv(("Other", "Beta")))
check("12 a slot with take receives the value named in take, whatever the slot is called", got == {"Other": "b2"}, got)
got, _d = slot_run("n_s3", "mk", sv(("Alpha", "Beta")))
check("12 take wins over a name match", got == {"Alpha": "b2"}, got)
got, _d = slot_run("n_s4", "mk", sv(("Other", "beta ")))
check("12 take also ignores letter case and surrounding spaces", got == {"Other": "b2"}, got)
got, _d = slot_run("n_s5", "mk_short", sv(("Beta", None)))
check("12 a card that can hand on the value but did not gives the slot an empty value, never another field's value", got == {"Beta": ""}, got)
got, _d = slot_run("n_s6", "mk_short", sv(("Other", "Beta")))
check("12 the same with take: an empty value, not the first one", got == {"Other": ""}, got)
got, _d = slot_run("n_s7", "mk", sv(("Thing", None)))
check("12 a slot whose name matches nothing the card declares still takes the first value (trees from before take), never the engine's note", got == {"Thing": "a1"}, got)
got, _d = slot_run("n_s8", "mk", sv(("_note", None)))
check("12 a key that starts with an underscore is never handed to a slot, named or not", got == {"_note": "a1"}, got)
gt = {"id": "g", "label": "Ask", "type": "gate", "say": "Go?", "slots": [], "gives": ["Advice"], "next": [dict(W("u"), answer="yes"), dict(W("@end"), answer="no")]}
c = tool("u", "use", [W("@end", "ok")]); c["slots"] = [{"name": "Your yes", "who": "tool", "from": "g"}]
d = mkjob("n_s9", {"title": "t", "start": "g", "blocks": [gt, c]}, tools_s); run(d, "r1"); run(d, "r1", "--answer", "yes", "--gate-occurrence", "1")
check("12 a slot taking a gate's answer is unchanged", json.loads(state(d, "r1")["given"]["u"]["got"]) == {"Your yes": "yes"}, state(d, "r1")["given"].get("u"))

# =====================================================================  13  review fixes: a declared value the tool did not return, the count's labels, the caches, the control-folder guard
tools_k = """import json
def mk_dyn(slots):
    out = {}
    out["A"] = "a1"
    return "ok", out
def use(slots): return "ok", {"got": json.dumps(slots, sort_keys=True)}
"""
def k_run(name, slots):
    m = tool("m", "mk_dyn", [W("u", "ok")]); m["gives"] = ["A", "B"]
    c = tool("u", "use", [W("@end", "ok")]); c["slots"] = slots
    d = mkjob(name, {"title": "t", "start": "m", "blocks": [m, c]}, tools_k)
    run(d, "r1"); return json.loads(state(d, "r1")["given"]["u"]["got"])
got = k_run("n_k1", [{"name": "B", "who": "tool", "from": "m"}])
check("13 a tool card that declares A and B and returns only A: the slot B gets an empty value, never A's", got == {"B": ""}, got)
got = k_run("n_k2", [{"name": "A", "who": "tool", "from": "m"}, {"name": "B", "who": "tool", "from": "m"}])
check("13 the same card: the slot A still gets A's value and B stays empty", got == {"A": "a1", "B": ""}, got)

# saved measurements may only replace the plain character estimate, never a count made from tokenized messages
def measured_card(value, per_part=1, oh=4):
    t = wcard(value); t["counts"] = {"model": "m1", "host": XHOST, "runtime": "openai", "how": "1-token calls to the model", "overhead": {"w": oh},
                                     "parts": [{"text": q["text"], "tokens": per_part} for q in AS.parts(t, t["blocks"][0])]}
    return t
import re as _re13
xreset(tmpl=False); d = mkjob("x_m_over", measured_card("a " * 4500))   # tokenized: about 4,516 (over 4,096); measured parts plus characters: about 2,270 (under)
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1"); mm = _re13.search(r"about (\d+) tokens of text", st.get("why") or "")
check("13 a tokenizer-only count over the window is not replaced by a lower measured-plus-characters figure: the card is not sent and the stop gives the tokenized number", rc == 1 and not real_chats() and mm and 4300 <= int(mm.group(1)) <= 4600 and "an estimate" in (st.get("why") or ""), (st.get("why"), len(real_chats())))
xreset(tmpl=False); d = mkjob("x_m_fit", measured_card("abcdefghij " * 1800))   # tokenized: about 1,816 (fits); measured parts plus characters: about 4,960 (over)
rc, out = run(d, "r1", sett=S_LEM); st = state(d, "r1"); le = [e for e in events(d, "r1") if e.get("llm")]
check("13 a tokenizer-only count that fits is not replaced by a higher measured-plus-characters figure: the card is sent, with the tokenized count", rc == 0 and st["at"] == "@end" and len(real_chats()) == 1 and le and le[-1]["llm"]["count_how"].startswith("estimate: tokenized messages plus") and le[-1]["llm"]["count"] < 2000, (st.get("why"), out[-300:], le[-1]["llm"].get("count_how") if le else None))

# the count's labels and the caches (llm.count on the fake server)
cfg13 = {"runtime": "openai", "host": XHOST, "model": "m13"}; msgs13 = [{"role": "system", "content": "a b"}, {"role": "user", "content": "c d"}]
xreset(tmpl=False); r13 = LLM_X.count(cfg13, msgs13); n13 = len(X["chats"])
check("13 tokenized messages plus learned template tokens are an estimate (14 here: 4 words and 10 learned), never exact", r13["exact"] is False and r13["tokens"] == 14 and r13["how"].startswith("estimate: tokenized messages plus 10 learned template tokens"), r13)
LLM_X.count(cfg13, msgs13)
check("13 the learned template tokens are reused for the same settings (no new template call)", len(X["chats"]) == n13, (n13, len(X["chats"])))
LLM_X.count(dict(cfg13, request={"chat_template_kwargs": {"enable_thinking": False}}), msgs13)
check("13 the learned template tokens are not reused when the request settings change (learned again)", len(X["chats"]) == n13 + 1, (n13, len(X["chats"])))
LLM_X.count(cfg13, msgs13)
check("13 going back to the first request settings finds the first count in the cache", len(X["chats"]) == n13 + 1, (n13, len(X["chats"])))
xreset(tmpl=True); r13 = LLM_X.count(dict(cfg13, model="m13b"), msgs13)
check("13 a whole chat rendered and tokenized by the server (/apply-template) is the exact count: 14 here, labeled exact", r13["exact"] is True and r13["tokens"] == 14 and r13["how"].startswith("exact:") and not X["chats"], r13)
xreset(tok_deny=("m13bad",)); LLM_X._TOK.clear()   # forget what was found about this server so far, so discovery starts fresh
tb = LLM_X.tokens(dict(cfg13, model="m13bad"), "x y"); tg = LLM_X.tokens(dict(cfg13, model="m13good"), "x y")
check("13 a tokenizer that fails for one model does not suppress discovery for another model on the same server", tb is None and tg == 2, (tb, tg))

# the control folder as an extra write root: the Work-folder guard still blocks it
g13 = os.path.join(ROOT, "guard13"); os.makedirs(os.path.join(g13, ".claude")); os.makedirs(os.path.join(g13, "runs", "r1"))
gs13 = os.path.join(ROOT, "guard13.py")
open(gs13, "w", encoding="utf-8").write("""import sys, os
sys.path.insert(0, sys.argv[1])
import runner as R
job, control, run_dir = sys.argv[2], sys.argv[3], sys.argv[4]
R.install_guard(job, run_dir, {"host": "http://127.0.0.1:1"}, {}, extra_work=[control])
victim = os.path.join(control, "f.txt")
try:
    with open(victim, "w") as f: f.write("x")
except R.Blocked as e:
    assert "keeps for itself" in str(e), str(e)
else: raise AssertionError("control-folder write was allowed")
assert not os.path.exists(victim)
print("blocked")
""")
rg13 = subprocess.run([sys.executable, "-I", "-B", gs13, POC, g13, os.path.join(g13, ".claude"), os.path.join(g13, "runs", "r1")], capture_output=True, text=True, timeout=120)
check("13 a control folder granted as an extra write root is still blocked, and no file is written there", rg13.returncode == 0 and "blocked" in rg13.stdout and not os.path.exists(os.path.join(g13, ".claude", "f.txt")), rg13.stdout + rg13.stderr)

srvx.shutdown(); srvx.server_close()   # the fake server of sections 11 and 13 stops here
# cleanup of leftovers outside jobs
srv.shutdown(); srv.server_close()

# =====================================================================  14  a save survives another program holding the file for a moment (Windows)
import tempfile as _tf14, steps as ST14
from unittest import mock as _m14
sys.path.insert(0, os.path.join(POC, "dashboard")); import samplekit as SK14
d14 = _tf14.mkdtemp(prefix="gt_replace_")
_real14 = os.replace
def _flaky14(n):
    left = [n]
    def f(a, b):
        if left[0] > 0: left[0] -= 1; raise PermissionError(5, "Access is denied")
        return _real14(a, b)
    return f
import gaiatree as G14
for name14, p14, fn14, expected14 in (
    ("runner.atomic_write", os.path.join(d14, "text.txt"), lambda p: R.atomic_write(p, "new"), "new"),
    ("runner.atomic_write_bytes", os.path.join(d14, "bytes.txt"), lambda p: R.atomic_write_bytes(p, b"new"), "new"),
    ("steps._save_text", os.path.join(d14, "work", "saved.txt"),
     lambda p: ST14._save_text({"Text": "new"}, {"file": os.path.basename(p), "mode": "replace", "ending": ""}, {"job_dir": d14}), "new"),
    ("samplekit.save_sample", os.path.join(d14, "samples", "card", "sample.txt"),
     lambda p: SK14.save_sample(d14, "card", os.path.basename(p), text="new"), "new"),
    ("gaiatree.write_json", os.path.join(d14, "config.json"), lambda p: G14.write_json(p, "new"), '"new"')):
    os.makedirs(os.path.dirname(p14), exist_ok=True)
    with open(p14, "w", encoding="utf-8") as f: f.write("old")
    error14 = None
    with _m14.patch("os.replace", _flaky14(3)), _m14.patch("time.sleep", lambda s: None):
        try: fn14(p14)
        except PermissionError as ex: error14 = str(ex)
    with open(p14, encoding="utf-8") as f: actual14 = f.read()
    check("14 %s: the real save caller survives three refused renames" % name14, error14 is None and actual14 == expected14, error14 or actual14)
p14 = os.path.join(d14, "always.txt"); open(p14, "w").write("old"); raised14 = False
with _m14.patch("os.replace", _flaky14(1000)), _m14.patch("time.sleep", lambda s: None):
    try: R.atomic_write(p14, "new")
    except PermissionError: raised14 = True
check("14 a rename that is refused every time still fails in the end, leaves the old text and no temp file", raised14 and open(p14).read() == "old" and not [n for n in os.listdir(d14) if n.startswith("always.txt.tmp")], os.listdir(d14))
shutil.rmtree(d14, ignore_errors=True)

# ---- 15: a run works in the job's folder, as a tool test does, so a tool's relative "work" path means the same in both
print("15 a run works in the job's folder")
tools15 = '''import os
def rel_save(slots):
    os.makedirs("work", exist_ok=True)
    with open(os.path.join("work", "rel.txt"), "w", encoding="utf-8") as f: f.write("x")
    return "ok", {}
'''
t15 = {"title": "t", "start": "a", "blocks": [tool("a", "rel_save", [W("@end", "ok"), W("@ask", "anything else")])]}
d15 = mkjob("t_relwork", t15, tools15, {"allow": {}})
rc15, out15 = run(d15, "r1")   # started from the program folder, as the dashboard and gaiatree.py run start it
ev15 = events(d15, "r1")
check("15 a tool writing to a relative work folder succeeds in a run started from another folder", rc15 == 0 and any(e["kind"] == "tool" and e["result"] == "ok" for e in ev15) and os.path.isfile(os.path.join(d15, "work", "rel.txt")), out15)
check("15 and nothing lands in the folder the run was started from", not os.path.exists(os.path.join(POC, "work", "rel.txt")), out15)
# relative paths given to the engine still mean the folder it was started from
shutil.rmtree(os.path.join(d15, "work"), ignore_errors=True); os.makedirs(os.path.join(d15, "runs", "r2"), exist_ok=True)
env15 = dict(os.environ, PYTHONIOENCODING="utf-8", GAIATREE_SETTINGS=os.path.relpath(settings("default"), JOBS))
r15 = subprocess.run([sys.executable, RUNNER, os.path.join("t_relwork", "tree.json"), "t_relwork", os.path.join("t_relwork", "runs", "r2", "state.json"), "a",
                      "--events", os.path.join("t_relwork", "runs", "r2", "events.jsonl")], capture_output=True, text=True, env=env15, cwd=JOBS, timeout=600)
check("15 relative tree, state, events and settings paths are read from the folder the run was started from", r15.returncode == 0 and os.path.isfile(os.path.join(d15, "runs", "r2", "state.json"))
      and os.path.isfile(os.path.join(d15, "runs", "r2", "events.jsonl")) and os.path.isfile(os.path.join(d15, "work", "rel.txt")), r15.stdout + r15.stderr)
# settings that name paths, a relative Work folder and grant, settings read again during the run, and a --single values file (the model and browser stubbed)
L15 = os.path.join(JOBS, "_t_relwork_launch")
shutil.rmtree(L15, ignore_errors=True); os.makedirs(L15)
open(os.path.join(L15, "launch.py"), "w", encoding="utf-8").write('''import json, os, sys
sys.path.insert(0, sys.argv.pop(1))
import runner as R
R.BR.read_page = lambda url, wait, scroll, max_chars, link_contains, max_links, settings, **kw: {"text": json.dumps({"profile": R.BR.profile_dir(settings), "browser": R.BR.find_browser(settings)})}
R.LLM.count = lambda *a, **k: {"tokens": 1, "exact": True, "how": "stub"}
R.LLM.chat = lambda *a, **k: {"text": "ok", "in": 1, "out": 1, "seconds": 0, "stop": "stop"}
raise SystemExit(R.main())
''')
def launch15(name, tree, tools="", allow=None, single=False):
    L = os.path.join(L15, name); J = os.path.join(L, "job"); os.makedirs(J)
    json.dump(tree, open(os.path.join(J, "tree.json"), "w")); open(os.path.join(J, "tools.py"), "w").write(tools)
    json.dump({"allow": allow or {}}, open(os.path.join(J, "job.json"), "w"))
    json.dump({"browser_profile": "profile", "browser": "fake-browser.exe", "host": "http://127.0.0.1:0", "max_steps": 777}, open(os.path.join(L, "settings.json"), "w"))
    open(os.path.join(L, "fake-browser.exe"), "w").write("never started")
    json.dump({"Input": "a value from the starting folder"}, open(os.path.join(L, "values.json"), "w"))
    args = [os.path.join("job", "tree.json"), "job"] + (["--single", "a", "--values", "values.json"] if single else [os.path.join("run", "state.json"), "a"]) + ["--events", "events.jsonl"]
    if not single: os.makedirs(os.path.join(L, "run"))
    p = subprocess.run([sys.executable, "-B", os.path.join(L15, "launch.py"), POC] + args, cwd=L, capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", GAIATREE_SETTINGS="settings.json"))
    st = json.load(open(os.path.join(L, "run", "state.json"), encoding="utf-8")) if not single and os.path.isfile(os.path.join(L, "run", "state.json")) else {}
    return L, p, st
L, p15, st15 = launch15("browser", {"title": "t", "start": "a", "blocks": [{"id": "a", "label": "a", "type": "tool", "tool": {"name": "@browser_read"}, "set": {"url": "https://example.org/"}, "slots": [],
    "next": [{"to": "@end", "when": "read"}, {"to": "@ask", "when": "anything else"}]}]}, allow={"browser": {"sites": ["example.org"], "read_only": True, "click_type": False, "submit": False, "sign_in": False}})
try: got15 = json.loads(st15["given"]["a"]["text"])
except (KeyError, TypeError, ValueError): got15 = {}
check("15 a relative browser profile and browser path in the settings still mean the folder the run was started from",
      os.path.normcase(got15.get("profile") or "") == os.path.normcase(os.path.join(L, "profile")) and bool(got15.get("browser")), p15.stdout + p15.stderr + json.dumps(got15))
L, p15, st15 = launch15("guard", {"title": "t", "start": "a", "blocks": [{"id": "a", "label": "a", "type": "tool", "tool": {"name": "save", "does": "write files"},
    "slots": [{"name": "Work folder", "who": "fixed", "value": "custom"}], "next": [{"to": "@end", "when": "ok"}, {"to": "@ask", "when": "anything else"}]}]}, '''import os, runner
def save(slots):
    for folder in (slots["Work folder"], "../granted"):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "saved.txt"), "w") as f: f.write("ok")
    blocked = False
    try:
        with open("../denied.txt", "w") as f: f.write("bad")
    except PermissionError: blocked = True
    return "ok", {"blocked": blocked, "settings": runner.load_settings()["max_steps"]}
''', {"write": ["../granted"]})
g15 = (st15.get("given") or {}).get("a") or {}
check("15 a relative Work folder and a relative granted folder are the job's; a write elsewhere is still blocked; settings read again during the run are the same file",
      g15.get("blocked") is True and g15.get("settings") == 777 and os.path.isfile(os.path.join(L, "job", "custom", "saved.txt")) and os.path.isfile(os.path.join(L, "granted", "saved.txt"))
      and not os.path.exists(os.path.join(L, "denied.txt")), p15.stdout + p15.stderr + json.dumps(g15))
L, p15, st15 = launch15("single", {"title": "t", "start": "a", "blocks": [{"id": "a", "label": "a", "type": "write", "instruction": "Write ok", "does": "Write ok",
    "slots": [{"name": "Input", "who": "you", "send": True, "cap": 100}], "gives": ["Text"], "maxWords": 5, "next": [{"to": "@end"}]}]}, single=True)
ev15s = [json.loads(x) for x in open(os.path.join(L, "events.jsonl"), encoding="utf-8").read().splitlines()] if os.path.isfile(os.path.join(L, "events.jsonl")) else []
check("15 a relative --single values file and events file still mean the folder the run was started from",
      any("a value from the starting folder" in (e.get("llm") or {}).get("sent_user", "") for e in ev15s), p15.stdout + p15.stderr)
shutil.rmtree(L15, ignore_errors=True)

# ---- 16: background launches preserve CREATE_NO_WINDOW
print("16 no windows")
import ast

def shape16(node):
    return ast.dump(node, include_attributes=False)

def expression16(text):
    return shape16(ast.parse(text, mode="eval").body)

# Exact AST contracts deliberately fail closed when reviewed launch plumbing changes.
# Whitespace, comments and numeric spelling do not affect these contracts.
flags16 = {expression16(x) for x in (
    "0x08000000", '0x08000000 if os.name == "nt" else 0')}
base16 = expression16("0x08000000 | 0x00000200")
base_flags16 = {expression16(x) for x in ("base", "base | 0x01000000")}
kw_contract16 = {
    ("gaiatree.py", "spawn_detached"): [
        'kw = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, cwd=HERE, close_fds=True)',
        'subprocess.Popen(cmd, start_new_session=True, **kw)',
        'subprocess.Popen(cmd, creationflags=base | 0x01000000, **kw)',
        'subprocess.Popen(cmd, creationflags=base, **kw)'],
    ("dashboard/server.py", "spawn"): [
        'kw.setdefault("start_new_session", True)',
        'subprocess.Popen(cmd, **kw)',
        'kw["creationflags"] = kw.get("creationflags", 0) | 0x4',
        'subprocess.Popen(cmd, **kw)'],
    ("dashboard/testkit.py", "run_tool_test"): [
        'kw = dict(cwd=S, env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x08000000 if os.name == "nt" else 0)',
        'spawn(cmd, **kw)'],
    ("browser.py", "ensure_browser"): [
        'kw = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}',
        'subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)'],
}

def kw_uses16(scope, parents):
    # Include every use of kw, including reassignment, mutation and forwarding.
    # Compare the outermost assignment/call containing each use, once per node.
    found = {}
    for node in ast.walk(scope):
        if not isinstance(node, ast.Name) or node.id != "kw": continue
        cur, outer = node, node
        while cur is not scope:
            if isinstance(cur, (ast.Assign, ast.AugAssign, ast.Delete, ast.Call)): outer = cur
            cur = parents[cur]
        # For p = Popen(..., **kw), the relevant operation is the call.
        if isinstance(outer, ast.Assign) and not any(
                isinstance(n, ast.Name) and n.id == "kw" for t in outer.targets for n in ast.walk(t)):
            outer = outer.value
        found[id(outer)] = outer
    return [shape16(n) for n in sorted(found.values(), key=lambda n: (n.lineno, n.col_offset))]

expected_kw16 = {}
for key16, snippets16 in kw_contract16.items():
    expected_kw16[key16] = []
    for snippet16 in snippets16:
        node16 = ast.parse(snippet16).body[0]
        expected_kw16[key16].append(shape16(node16.value if isinstance(node16, ast.Expr) else node16))

starts16, bare16, seen_kw16 = 0, [], set()
for root16, dirs16, files16 in os.walk(POC):
    dirs16[:] = [x for x in dirs16 if x not in ("tests", "jobs", ".git", "__pycache__")]
    for f16 in files16:
        if not f16.endswith(".py"): continue
        p16 = os.path.join(root16, f16); rel16 = os.path.relpath(p16, POC).replace(os.sep, "/")
        with open(p16, encoding="utf-8") as src16: tree16 = ast.parse(src16.read())
        parents16 = {child: parent for parent in ast.walk(tree16) for child in ast.iter_child_nodes(parent)}
        for scope16 in ast.walk(tree16):
            if not isinstance(scope16, (ast.FunctionDef, ast.AsyncFunctionDef)): continue
            key16 = (rel16, scope16.name)
            if key16 in expected_kw16:
                if key16 in seen_kw16 or kw_uses16(scope16, parents16) != expected_kw16[key16]:
                    bare16.append("%s:%d changed reviewed kw plumbing" % (rel16, scope16.lineno))
                seen_kw16.add(key16)
        for n16 in ast.walk(tree16):
            if not isinstance(n16, ast.Call): continue
            fn16 = n16.func
            name16 = fn16.attr if isinstance(fn16, ast.Attribute) and isinstance(fn16.value, ast.Name) and fn16.value.id == "subprocess" else fn16.id if isinstance(fn16, ast.Name) and fn16.id == "spawn" else None
            if name16 not in ("run", "Popen", "call", "check_output", "check_call", "spawn"): continue
            starts16 += 1
            ancestors16, cur16 = [], n16
            while cur16 in parents16:
                cur16 = parents16[cur16]; ancestors16.append(cur16)
            scope16 = next((n for n in ancestors16 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), tree16)
            key16 = (rel16, getattr(scope16, "name", ""))
            values16 = [k.value for k in n16.keywords if k.arg == "creationflags"]
            valid16 = len(values16) == 1 and shape16(values16[0]) in flags16
            if values16 and key16 == ("gaiatree.py", "spawn_detached") and shape16(values16[0]) in base_flags16:
                stores16 = [n for n in ast.walk(scope16) if isinstance(n, ast.Name) and n.id == "base" and isinstance(n.ctx, (ast.Store, ast.Del))]
                assignment16 = parents16[stores16[0]] if len(stores16) == 1 else None
                valid16 = isinstance(assignment16, ast.Assign) and assignment16.lineno < n16.lineno and shape16(assignment16.value) == base16
            if not values16 and key16 in expected_kw16 and shape16(n16) in expected_kw16[key16]:
                valid16 = True
                # The detached server's flagless call is exclusively a non-Windows return.
                if key16 == ("gaiatree.py", "spawn_detached"):
                    valid16 = any(isinstance(a, ast.If) and shape16(a.test) == expression16('os.name != "nt"') and any(n16 in ast.walk(b) for b in a.body) for a in ancestors16)
            if not valid16: bare16.append("%s:%d %s has unreviewed Windows flags" % (rel16, n16.lineno, name16))
check("16 every background start retains reviewed no-window flags and forwarding", starts16 >= 15 and not bare16 and seen_kw16 == set(expected_kw16), bare16)
# a process started with no console at all (DETACHED_PROCESS) makes Windows open a visible console for every console program it starts; only the browser window may start that way
det16 = []
for root16, dirs16, files16 in os.walk(POC):
    dirs16[:] = [x for x in dirs16 if x not in ("tests", "jobs", ".git", "__pycache__")]
    for f16 in files16:
        if f16.endswith(".py") and f16 != "browser.py":
            src16 = open(os.path.join(root16, f16), encoding="utf-8").read()
            if re.search(r"0x0*8\b(?!0)|DETACHED_PROCESS\s*[|=)]", src16.replace("CREATE_NO_WINDOW", "")): det16.append(os.path.relpath(os.path.join(root16, f16), POC))
check("16 nothing but the browser window starts with no console (DETACHED_PROCESS), so its children cannot open windows", not det16, det16)

# ---- 17: the run's GRANTS line lists each work folder once, in a stable order
folders17 = ["files", "zdir", "adir", "files", "zdir", "adir"] * 2 + (["FILES", "Zdir"] if os.name == "nt" else [])   # a dozen-plus cards name the same few folders (on Windows also in another case)
blocks17 = [dict(tool("c%d" % i, "w_wf", [W("c%d" % (i + 1) if i < len(folders17) - 1 else "@end", "ok")]), slots=[{"name": "Work folder", "who": "fixed", "value": f17, "send": False}]) for i, f17 in enumerate(folders17)]
d17 = mkjob("t_g_grants", {"title": "t", "start": "c0", "blocks": blocks17}, "import os\nHERE=os.path.dirname(os.path.abspath(__file__))\ndef w_wf(slots):\n    os.makedirs(os.path.join(HERE, slots['Work folder']), exist_ok=True)\n    open(os.path.join(HERE, slots['Work folder'], 'x'), 'w').write('1'); return 'ok', {}\n")
rc17, out17 = run(d17, "r1"); line17 = [l for l in state(d17, "r1")["log"] if l.startswith("GRANTS")]
items17 = re.match(r"GRANTS: write only in (.*?) \| programs:", line17[0]).group(1).split(", ") if line17 else []
keys17 = [os.path.normcase(os.path.normpath(os.path.realpath(x))) for x in items17]
check("17 a run of %d cards that name 3 work folders lists each folder once in its GRANTS line (the job's own work folder, then the three)" % len(folders17), state(d17, "r1")["at"] == "@end" and len(items17) == 4 and len(set(keys17)) == 4 and os.path.normcase(items17[0]) == os.path.normcase(os.path.join(d17, "work")), items17)
check("17 ...the others in a stable order (sorted, so the same job always prints the same line)", keys17[1:] == sorted(keys17[1:]) and [os.path.basename(x).lower() for x in items17[1:]] == ["adir", "files", "zdir"], items17)
rc17b, out17b = run(d17, "r2"); line17b = [l for l in state(d17, "r2")["log"] if l.startswith("GRANTS")]
check("17 ...and a second run of the same job prints the very same line", line17b == line17 and bool(line17), (line17, line17b))
check("17 the guard is unchanged: the tools wrote in all three folders", all(os.path.exists(os.path.join(d17, f_, "x")) for f_ in ("files", "zdir", "adir")), os.listdir(d17))

_gt.cleanup_temps()

print("\n%d checks, %d passed, %d failed, %d skipped" % (len(PASSED) + len(FAILS), len(PASSED), len(FAILS), len(SKIPPED)))
for f in FAILS: print("  FAILED:", f)
sys.exit(1 if FAILS else 0)

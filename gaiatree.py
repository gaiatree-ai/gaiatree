# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree command line: the compiler. Builds a job from a program the user already has, in the user's own Claude Code, with the dashboard's own server,
# the builder's own tools (dashboard/claude_tools.py) and the build kit (kit/). Standard library only. Knows no job.
# usage: python gaiatree.py <command> [...]      python gaiatree.py -h lists the commands
#   serve, stop             start the dashboard server headless for a jobs folder (or reuse it), end it
#   new, kit, tools, tool   make a job from a source folder, print the compiler's kit, list and call the builder tools
#   validate, export        the dashboard's validation (test writer, then tests), a stand-alone folder that runs with runner.py
#   run                     for the user only: one run of a job, as the dashboard's Run starts it
#   install-skill, guard    copy the Claude Code skill; add or remove the optional file guard (a PreToolUse hook) in a project
# Every command takes --jobs <folder> (default: the jobs folder next to this file) and --settings <file> (default: the program's settings.json).
import argparse, hashlib, json, os, secrets, shutil, socket, subprocess, sys, time, types, urllib.error, urllib.request
from datetime import datetime
sys.dont_write_bytecode = True   # leave no __pycache__ in the program folder
HERE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.join(HERE, "dashboard")
sys.path.insert(0, HERE); sys.path.insert(0, DASH)
import server as SV          # the dashboard server: its product name, kit folder and job rules (importing it starts nothing)
import claude_tools as CT    # the builder's tools, the same functions its MCP server runs
import runner as R           # load_settings only
import steps as ST           # the names of the engine's own records

PRODUCT = SV.PRODUCT
AVOID_PORTS = {8765, 7860, 8940, 11434, 11436, 11450, 11452, 13305}   # ports other programs on this computer use: never picked
ENGINE = ("runner.py", "assemble.py", "llm.py", "steps.py", "browser.py", "treecheck.py", "phone.py")   # what a run needs (phone.py: a helper a job's tools may import)
SKILL = "gaiatree-compile"
SKILL_HOME = "{{GAIATREE}}"   # in the skill's text: replaced by the path of this file when the skill is installed
WRITERS = "Edit|Write|MultiEdit|NotebookEdit"   # the file-changing tools the optional guard watches
SECRET_WORDS = ("key", "token", "secret", "password")
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # the server is on this computer: never through a proxy

class Fail(Exception): pass

def say(*lines): print("\n".join(str(x) for x in lines), flush=True)

# ---------- where things are
def jobs_folder(a): return os.path.abspath(a.jobs) if a.jobs else os.path.join(HERE, "jobs")
def state_dir():
    d = os.environ.get("GAIATREE_STATE_DIR")
    if d: return os.path.abspath(d)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"): return os.path.join(os.environ["LOCALAPPDATA"], PRODUCT, "cli")   # the user's own profile folder
    return os.path.join(os.path.expanduser("~"), "." + PRODUCT.lower(), "cli")
def state_key(jobs): return hashlib.sha256(os.path.normcase(os.path.realpath(jobs)).encode("utf-8")).hexdigest()[:16]   # a name for the file, not for security
def state_path(jobs): return os.path.join(state_dir(), "server-%s.json" % state_key(jobs))
def log_path(jobs): return os.path.join(state_dir(), "server-%s.log" % state_key(jobs))
def norm(p): return os.path.normcase(os.path.realpath(os.path.abspath(p)))
def under(p, folder):
    try: return os.path.commonpath([norm(p), norm(folder)]) == norm(folder)
    except ValueError: return False

def use_settings(path):
    """the settings file every engine part reads (runner.load_settings honors GAIATREE_SETTINGS)"""
    if path: os.environ["GAIATREE_SETTINGS"] = os.path.abspath(path)

def job_folder(jobs, jid):
    """-> the job's folder, or Fail with the reason in plain words"""
    if not jid or not SV.JOB_ID.match(jid): raise Fail("%r is not a job id (letters, digits, dot, dash and underscore only)." % jid)
    d = os.path.join(jobs, jid)
    if not os.path.isfile(os.path.join(d, "tree.json")): raise Fail("There is no job %s in %s." % (jid, jobs))
    if norm(d) != os.path.join(norm(jobs), os.path.normcase(jid)): raise Fail("The job folder %s is a link to somewhere else, so it is refused." % d)
    return d

# ---------- the state file: where the server is, only this user can read it
def user_sid():
    try:
        r = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=20, creationflags=0x08000000)
        sid = r.stdout.strip().split(",")[-1].strip('"')
        return sid if sid.startswith("S-1-") else None
    except Exception: return None

def private(path):
    """limits the file to this user -> True when that was done. Windows: icacls takes the inherited entries off and gives the current user alone full control. Elsewhere: mode 600."""
    if os.name != "nt":
        try: os.chmod(path, 0o600); return True
        except OSError: return False
    sid = user_sid()
    if not sid: return False
    try: return subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", "*%s:(F)" % sid], capture_output=True, timeout=30, creationflags=0x08000000).returncode == 0
    except Exception: return False

def write_state(jobs, obj):
    """the file is made empty, limited to this user, and only then filled; then it takes its name"""
    p = state_path(jobs); os.makedirs(os.path.dirname(p), exist_ok=True)
    if os.name != "nt":
        try: os.chmod(os.path.dirname(p), 0o700)
        except OSError: pass
    tmp = p + ".tmp"
    try: os.remove(tmp)
    except OSError: pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); os.close(fd)
    ok = private(tmp)
    if not ok:
        os.remove(tmp)
        raise Fail("The server record could not be limited to your account. No token was saved.")
    with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f)
    os.replace(tmp, p)
    return ok

def read_state(jobs):
    try:
        with open(state_path(jobs), encoding="utf-8") as f: s = json.load(f)
        return s if isinstance(s, dict) and isinstance(s.get("port"), int) and isinstance(s.get("token"), str) else None
    except (OSError, ValueError): return None

def drop_state(jobs):
    try: os.remove(state_path(jobs))
    except OSError: pass

# ---------- talking to the server
def req(st, method, path, body=None, client="claude-tools", timeout=330):
    """one request to the server -> (status, parsed json). client: the X-GaiaTree-Client header ("claude-tools" for the builder's commands, None for the user's own)"""
    h = {"X-GaiaTree-Token": st["token"]}
    if client: h["X-GaiaTree-Client"] = client
    data = None
    if body is not None: data = json.dumps(body).encode("utf-8"); h["Content-Type"] = "application/json"
    rq = urllib.request.Request("http://127.0.0.1:%d%s" % (st["port"], path), data=data, method=method, headers=h)
    try:
        with NO_PROXY.open(rq, timeout=timeout) as r: return r.status, json.loads(r.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode("utf-8"))
        except Exception: return e.code, {"error": str(e.reason)}

def answers(st):
    """True when the server in the state answers with its token"""
    try: return req(st, "GET", "/api/jobs", timeout=5)[0] == 200
    except Exception: return False

def need_server(a):
    jobs = jobs_folder(a); st = read_state(jobs)
    if not st or not answers(st):
        raise Fail("No %s server is running for the jobs folder %s. Start it (in PowerShell) with: python %s serve%s" % (PRODUCT, jobs, ps_quote(os.path.join(HERE, "gaiatree.py")), (" --jobs " + ps_quote(jobs)) if a.jobs else ""))
    if not a.settings and st.get("settings"): use_settings(st["settings"])   # the same settings the server was started with
    return st

def free_port():
    for _ in range(200):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
        if p not in AVOID_PORTS: return p
    raise Fail("No free port was found on 127.0.0.1.")

def ps_quote(s):
    """A PowerShell literal: double every ASCII or Unicode single-quote delimiter."""
    return "'" + "".join(c * 2 if c in "'\u2018\u2019\u201a\u201b" else c for c in str(s)) + "'"

def spawn_detached(cmd, log, env):
    """the server runs on after this command ends: its own process group, its own hidden console (so programs it starts show no window either), out of the caller's job object when Windows allows it"""
    out = open(log, "ab")
    try:
        kw = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, cwd=HERE, close_fds=True)
        if os.name != "nt": return subprocess.Popen(cmd, start_new_session=True, **kw)
        base = 0x08000000 | 0x00000200   # CREATE_NO_WINDOW, CREATE_NEW_PROCESS_GROUP
        try: return subprocess.Popen(cmd, creationflags=base | 0x01000000, **kw)   # CREATE_BREAKAWAY_FROM_JOB
        except OSError: return subprocess.Popen(cmd, creationflags=base, **kw)
    finally: out.close()

def end_process(pid):
    if os.name == "nt":
        try: subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30, creationflags=0x08000000)
        except Exception: pass
    else:
        try: os.killpg(pid, 15)
        except Exception: pass

# ---------- the commands
def cmd_serve(a):
    jobs = jobs_folder(a)
    if a.jobs and not os.path.isdir(jobs): raise Fail("The jobs folder does not exist: %s" % jobs)
    os.makedirs(jobs, exist_ok=True)
    st = read_state(jobs)
    if st and answers(st):
        say("%s server already running for %s on port %d (process %s). Reused it." % (PRODUCT, jobs, st["port"], st.get("pid")), "Page: http://127.0.0.1:%d/" % st["port"]); return 0
    if st: drop_state(jobs)   # left by a server that has ended
    sett = os.path.abspath(a.settings) if a.settings else (os.environ.get("GAIATREE_SETTINGS") or None)
    os.makedirs(state_dir(), exist_ok=True); log = log_path(jobs)
    for _ in range(5):
        token = secrets.token_urlsafe(32); port = free_port(); mark = os.path.getsize(log) if os.path.exists(log) else 0
        env = dict(os.environ, GAIATREE_SERVER_TOKEN=token, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        cmd = [sys.executable, "-B", os.path.join(DASH, "server.py"), "--jobs", jobs, "--port", str(port)] + (["--settings", sett] if sett else [])
        p = spawn_detached(cmd, log, env); st = {"port": port, "pid": p.pid, "token": token, "jobs": jobs, "settings": sett, "log": log, "started": datetime.now().isoformat(timespec="seconds")}
        t0 = time.time()
        while time.time() - t0 < 30 and p.poll() is None and not answers(st): time.sleep(0.2)
        if p.poll() is None and answers(st):
            try: ok = write_state(jobs, st)
            except Exception:
                end_process(p.pid)
                raise
            say("%s server started for %s on port %d (process %d), with no browser." % (PRODUCT, jobs, port, p.pid), "Page: http://127.0.0.1:%d/" % port,
                "Where it is (port and token): %s, %s." % (state_path(jobs), "readable by you only" if ok else "in your own profile folder; it could not be limited further"))
            return 0
        if p.poll() is None: end_process(p.pid); raise Fail("The %s server did not answer within 30 seconds, so it was ended. Its log: %s" % (PRODUCT, log))
        with open(log, "rb") as f: f.seek(mark); why = f.read().decode("utf-8", "replace").strip()   # what this start wrote, not an earlier one
        if "is not free" in why: continue   # the port was taken between the check and the start: another one
        raise Fail("The %s server could not start: %s" % (PRODUCT, why.splitlines()[-1] if why else "it ended with code %s" % p.returncode) + (" If that is the dashboard page, it can do the same work: close it first, or use its own page." if "another dashboard" in why else ""))
    raise Fail("No free port could be bound after 5 tries.")

def cmd_stop(a):
    jobs = jobs_folder(a); st = read_state(jobs)
    if not st: say("No %s server was recorded for %s; nothing to stop." % (PRODUCT, jobs)); return 0
    if not answers(st): drop_state(jobs); say("The %s server for %s had already ended. Its record was removed." % (PRODUCT, jobs)); return 0
    end_process(st["pid"]); t0 = time.time()
    while time.time() - t0 < 15 and answers(st): time.sleep(0.2)
    if answers(st): raise Fail("The server on port %d (process %s) did not end. End it by hand." % (st["port"], st.get("pid")))
    drop_state(jobs); say("Ended the %s server on port %d (process %s) and anything it had started." % (PRODUCT, st["port"], st.get("pid"))); return 0

def cmd_new(a):
    source = (a.source or "").strip().strip('"')
    if source: source = os.path.abspath(os.path.expanduser(source))
    st = need_server(a); body = {"source": source, "title": a.title or "", "compiler": True}   # compiler: a Claude Code chat builds this job (the page says so on its Build tab)
    if a.request: body["request"] = a.request
    code, r = req(st, "POST", "/api/jobs", body)
    if code != 200: raise Fail((r or {}).get("error") or "The server said %s." % code)
    say(r["id"], "Made the job %s (\"%s\") in %s." % (r["id"], r["title"], os.path.join(jobs_folder(a), r["id"])),
        "Source folder (read-only): %s" % r["source"] if r.get("source") else "No source folder: the job is described in words only.")
    return 0

def compiler_kit():
    """the dashboard builder's kit (kit_text("")) with its role part swapped for the compiler's (kit/cli/01_role.md), joined the same way"""
    d = SV.KIT_DIR; own = os.path.join(d, "cli")
    parts = [open(os.path.join(own if os.path.isfile(os.path.join(own, n)) else d, n), encoding="utf-8").read().strip() for n in sorted(os.listdir(d)) if n.endswith(".md")]
    return "\n\n".join(parts) + "\n"

def cmd_kit(a): sys.stdout.write(compiler_kit()); sys.stdout.flush(); return 0

def cmd_tools(a):
    for name, desc, schema, _fn in CT.TOOLS: say("%s\n    %s" % (name, desc), *CT.argument_lines(schema))   # the argument names come from the same schemas the dashboard's own builder passes get
    say("", "Call one with: python gaiatree.py tool <job id> <tool name> '<JSON arguments>'  (or - and the JSON on standard input, or @<file>)")
    return 0

def tool_args(raw):
    """the JSON arguments: text, - (standard input) or @<file> -> a dict, or Fail in plain words"""
    if raw is None: return {}
    src = "the arguments"
    if raw == "-": text = sys.stdin.buffer.read().decode("utf-8-sig", "replace"); src = "the JSON on standard input"
    elif raw.startswith("@"):
        try:
            with open(raw[1:], encoding="utf-8-sig") as f: text = f.read()
        except OSError as ex: raise Fail("The arguments file %s could not be read: %s" % (raw[1:], ex.strerror or ex))
        src = "the file %s" % raw[1:]
    else: text = raw
    if not text.strip(): return {}
    Src = src[0].upper() + src[1:]
    try: v = json.loads(text)
    except ValueError as ex: raise Fail("%s is not valid JSON: %s (line %s, column %s). Nothing was called." % (Src, getattr(ex, "msg", ex), getattr(ex, "lineno", "?"), getattr(ex, "colno", "?")))
    if not isinstance(v, dict): raise Fail("%s must be one JSON object ({...}), not a %s. Nothing was called." % (Src, {"list": "list", "str": "text", "int": "number", "float": "number", "bool": "true or false", "NoneType": "null"}.get(type(v).__name__, type(v).__name__)))
    return v

def cmd_tool(a):
    t = {x[0]: x for x in CT.TOOLS}.get(a.name)
    if not t: raise Fail("There is no builder tool named %s. The %d tools are: %s." % (a.name, len(CT.TOOLS), ", ".join(x[0] for x in CT.TOOLS)))
    args = tool_args(a.args)
    st = need_server(a); job_folder(jobs_folder(a), a.job)
    CT.ARGS = types.SimpleNamespace(job=a.job, port=st["port"], role="build"); os.environ["GAIATREE_TOKEN"] = st["token"]   # what claude_tools.main sets up for the MCP server
    try: say(CT.run_tool(t, args)); return 0
    except CT.Fail as ex: say(str(ex)); return 1
    except urllib.error.URLError as ex: raise Fail("The %s server on port %d did not answer (%s). Start it again with serve." % (PRODUCT, st["port"], ex.reason))

STAGES = {"writing": "the test writer is writing tests", "reviewing": "the test writer is answering the disputed tests", "testing": "the tests are running", "answering": "the builder is answering notes", "fixing": "fixing"}

def validation_report(st, jid):
    _c, v = req(st, "GET", "/api/job/%s/validation" % jid); v = v or {}
    _c, tv = req(st, "GET", "/api/job/%s/tests" % jid); tv = tv or {}
    c = v.get("counts") or {}; out = ["Validation of %s: %s%s" % (jid, (v.get("state") or "unknown").replace("_", " "), (" - " + v["reason"]) if v.get("reason") else "")]
    if c: out.append("Tests: %s, passed %s, failed %s, disputed %s, out of date %s." % (c.get("tests"), c.get("passed"), c.get("failed"), c.get("disputed"), c.get("stale")))
    if v.get("failing"):
        out.append("Failing (read them in full with the tool read_failures):")
        out += ["- %s: %s (expected %s; got %s)" % (f.get("card_name"), f.get("name"), f.get("expected"), str(f.get("answered"))[:120]) for f in v["failing"][:15]]
        if len(v["failing"]) > 15: out.append("- ...and %d more" % (len(v["failing"]) - 15))
    if v.get("problems"): out += ["Job check problems (check_job):"] + ["- " + str(p)[:300] for p in v["problems"][:10]]
    notes = [u for u in tv.get("unsure") or [] if not u.get("settled")]
    if notes: out += ["Notes the test writer could not decide (make the card say it, as kit part 4 says, then validate again; or the user leaves one untested on the page):"] + ["- %s: %s" % (u.get("card_name") or u.get("card"), u.get("reason")) for u in notes]
    if v.get("disputes"): out += ["Disputed tests waiting for the user (on the page):"] + ["- %s: %s" % (d.get("card_name"), d.get("name")) for d in v["disputes"]]
    if v.get("untested"): out.append("Cards with no tests from the test writer: %s." % ", ".join(v["untested"]))
    if v.get("gaps"): out += ["Gaps:"] + ["- " + str(g) for g in v["gaps"]]
    return v, out

def cmd_validate(a):
    st = need_server(a); jd = job_folder(jobs_folder(a), a.job); jid = a.job
    code, r = req(st, "POST", "/api/job/%s/validate" % jid, {"fixes": False})
    if code == 200: say("Started the validation of %s: the separate test writer first, then the tests." % jid)
    else:
        _c, v = req(st, "GET", "/api/job/%s/validation" % jid)
        if code == 409 and (v or {}).get("state") == "running": say("A validation of %s is already running; waiting for it." % jid)
        else: raise Fail((r or {}).get("error") or "The server said %s." % code)
    t0 = time.time(); last = None; last_t = 0
    while True:
        _c, v = req(st, "GET", "/api/job/%s/validation" % jid); v = v or {}
        if v.get("state") != "running": break
        sg = v.get("stage") or {}; line = STAGES.get(sg.get("name"), sg.get("name") or "starting") + (" (%s of %s)" % (sg.get("done"), sg.get("total")) if sg.get("total") else "")
        if line != last or time.time() - last_t > 60: say("  ... " + line); last, last_t = line, time.time()
        if time.time() - t0 > a.minutes * 60:
            say("Still running after %s minutes (%s). Run the same command again to keep waiting; it does not start a second one." % (a.minutes, line)); return 3
        time.sleep(2)
    v, lines = validation_report(st, jid); say(*lines)
    ok = v.get("state") in ("validated", "validated_gaps")
    fr = max(0, int(R.load_settings().get("fix_rounds", 3) or 0))
    if not ok and v.get("state") == "failing": say("Next: fix as kit part 4 says, then validate again. The settings allow %d fix round%s (fix_rounds)." % (fr, "" if fr == 1 else "s"))
    T = SV.read_json(os.path.join(jd, "tree.json"), {}) or {}; name = "validated, with gaps" if v.get("state") == "validated_gaps" else (v.get("state") or "unknown").replace("_", " ")
    if not T.get("blocks") or not T.get("start"): say("The job is %s and has no cards or no first card yet, so it cannot be run until it is built." % name)
    else:   # the run command is printed in every end state: validation says how far the tests agree, it does not lock the job
        say("The job is %s%s." % (name, ", and it can be run" if ok else ", not validated, but it can still be run (the checks above say what is not met yet)"),
            "For the user, to run the job (Claude never runs it), in PowerShell: python %s run %s --request \"<what you want done>\"%s" % (ps_quote(os.path.join(HERE, "gaiatree.py")), jid, (" --jobs " + ps_quote(jobs_folder(a))) if a.jobs else ""))
    return 0 if ok else 1

def scrub(x):
    """settings without any key: every entry whose name holds key, token, secret or password is left out, at any depth"""
    if isinstance(x, dict): return {k: scrub(v) for k, v in x.items() if not any(w in str(k).lower() for w in SECRET_WORDS)}
    if isinstance(x, list): return [scrub(v) for v in x]
    return x

RUN_CMD = '@python -I -B "%~dp0run_export.py" %*\r\n'

EXPORT_RUNNER = r'''# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
import argparse, json, os, re, subprocess, sys

def main():
    p = argparse.ArgumentParser(description="Run this exported job.")
    p.add_argument("name"); p.add_argument("request", nargs="?", default="")
    p.add_argument("--answer"); p.add_argument("--gate-occurrence", type=int)
    p.add_argument("--values", help="a JSON file of the values the job asks you for: {\"<slot name>\": \"<text>\"}")
    a = p.parse_args()
    vals = None
    if a.values:
        try:
            with open(a.values, encoding="utf-8-sig") as f: vals = json.load(f)
        except (OSError, ValueError) as ex: p.error("The values file %s could not be read as JSON: %s" % (a.values, ex))
        if not isinstance(vals, dict) or not all(isinstance(v, str) for v in vals.values()): p.error("The values file must hold one JSON object of slot name to text.")
    if not re.fullmatch(r"[A-Za-z0-9]{1,80}", a.name) or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", a.name, re.I):
        p.error("Use 1-80 letters or digits for the run name, not a path or a Windows device name.")
    here = os.path.dirname(os.path.realpath(__file__))
    rd = os.path.join(here, "runs", a.name)
    if os.path.normcase(os.path.realpath(rd)) != os.path.normcase(rd):
        p.error("The run folder is a link to somewhere else, so it is refused.")
    job = os.path.join(here, "job"); tree = os.path.join(job, "tree.json")
    with open(tree, encoding="utf-8") as f: first = json.load(f)["start"]
    env = dict(os.environ, GAIATREE_SETTINGS=os.path.join(here, "settings.json"), PYTHONDONTWRITEBYTECODE="1")
    cmd = [sys.executable, "-I", "-B", os.path.join(here, "runner.py"), tree, job, os.path.join(rd, "state.json"), first,
           "--events", os.path.join(rd, "events.jsonl"), "--request", a.request]
    if a.answer is not None: cmd += ["--answer", a.answer]
    if a.gate_occurrence is not None: cmd += ["--gate-occurrence", str(a.gate_occurrence)]
    if vals is not None: cmd += ["--values", json.dumps(vals, ensure_ascii=False)]
    return subprocess.call(cmd, cwd=here, env=env)

if __name__ == "__main__": sys.exit(main())
'''

def export_files(jd):
    """Preflight a fixed set of job artifacts before creating the destination."""
    root = norm(jd); files = []
    def local(path):
        expected = os.path.normcase(os.path.abspath(path))
        if norm(path) != expected or not under(path, root) or (os.path.isfile(path) and os.stat(path).st_nlink > 1):
            raise Fail("The export includes a link to somewhere else: %s. Nothing was written." % path)
        return path
    # the one-time run records (ST.ENGINE_RECORDS) can hold private values: they are left out of the export and left as they are in the job
    meta = os.path.join(jd, "job.json")
    if os.path.lexists(meta): local(meta)
    for n in ("tree.json", "tools.py"):
        p = os.path.join(jd, n)
        if os.path.lexists(p): files.append(local(p))
    for sub in ("tests", "samples"):
        base = os.path.join(jd, sub)
        if not os.path.lexists(base): continue
        local(base)
        for parent, dirs, names in os.walk(base, followlinks=False):
            for n in dirs + names: local(os.path.join(parent, n))
            dirs[:] = [n for n in dirs if n != "__pycache__" and (sub == "samples" or (parent == base and n == "results"))]
            for n in names:
                rel = os.path.relpath(parent, base)
                if sub == "tests" and not ((rel == "." and n in {"tests.json", "disputes.json", "validation.json", "frozen_failures.json"}) or (rel == "results" and n.endswith(".json"))): continue
                files.append(os.path.join(parent, n))
    return files

README_TXT = """%(product)s job: %(title)s
Exported from the job %(job)s on %(when)s. It runs with no dashboard and no Claude.

What it needs
- Python 3.10 or newer, on the PATH as python. No packages.
- A local model server: %(runtime)s at %(host)s with the model %(model)s (window %(window)s), as in settings.json. A key, if your server needs one, goes in a new file settings.local.json next to settings.json ({"api_key": "..."}); none was copied here.

How to run it
- Open a terminal in this folder. In PowerShell (the default Windows terminal), type:
  python -I -B .\\run_export.py <run name> "<what you want done>"
  In Command Prompt (cmd), type:
  run.cmd <run name> "<what you want done>"
  Use a new run name (letters and digits) for every run. The run's files go in runs\\<run name>\\ (events.jsonl is its log).
- When a run stops at a stop card it prints WAITING with what it shows and an occurrence number. To answer it, repeat the same run name and request and add the answer word and that number (PowerShell; in Command Prompt replace python -I -B .\\run_export.py with run.cmd):
  python -I -B .\\run_export.py <run name> "<same request>" --answer <word> --gate-occurrence <n>
- It prints STOPPED: finished at the end, or STOPPED: stop and ask you when it needs you.

Values the job asks you for
%(values)s

What it may do
- Its tools write only in job\\work, start no program and use no network, unless job\\job.json grants more (the grants were copied from the dashboard as they were: %(grants)s).
- This copy starts with no one-time run records: they were left out of the export (nothing was deleted in the dashboard's job). So a step marked once may run again for inputs the dashboard's job already handled. Files the job saved in its work folder were not copied.

What it is not
- The tests in job\\tests are a record of the validation in the dashboard (%(valid)s); this folder cannot run them. Change the job in the dashboard and export it again.
"""

def asked_values(T):
    """the values a run asks the user for: every slot filled by the user (who "you") that is not the request and not a stop's answer -> [(slot, card)], each slot name once"""
    out, seen = [], set()
    for c in T.get("blocks") or []:
        for s in c.get("slots") or []:
            if not isinstance(s, dict) or s.get("who") != "you" or not isinstance(s.get("name"), str) or s["name"] in seen: continue
            src = SV.A.block_by(T, s.get("from") or "") or {}
            if src.get("kind") == "input" or src.get("type") == "gate": continue
            seen.add(s["name"]); out.append((s, c))
    return out

def values_text(T):
    """the README part that lists the values the job asks for, with an example values file"""
    asked = asked_values(T)
    if not asked: return "- None: this job asks you for no values when it runs."
    lines = ["- %s (asked by the card \"%s\")%s%s%s" % (s["name"], c.get("label") or c.get("id"), (": " + " ".join(str(s["ask"]).split())) if isinstance(s.get("ask"), str) and s["ask"].strip() else "",
             " (optional)" if s.get("optional") is True else "", ("; the card has a saved answer, used when you give none: " + json.dumps(s["value"], ensure_ascii=False)) if isinstance(s.get("value"), str) and s["value"].strip() else "") for s, c in asked]
    ex = json.dumps({s["name"]: "<your answer>" for s, _c in asked}, ensure_ascii=False, indent=1)
    return "\n".join(lines + ["Give them in a values file, for example values.json holding:", ex,
                              "and run (PowerShell; in Command Prompt replace python -I -B .\\run_export.py with run.cmd): python -I -B .\\run_export.py <run name> \"<what you want done>\" --values values.json",
                              "A run started without a value it needs stops and prints WAITING and NEEDS with the names. Answer it with the same run name and request, plus --answer fill --gate-occurrence <n> --values values.json, where the file holds exactly the names it printed."])

def cmd_export(a):
    jobs = jobs_folder(a); jd = job_folder(jobs, a.job); out = os.path.abspath(a.out)
    if not a.settings:
        st = read_state(jobs)
        if st and st.get("settings"): use_settings(st["settings"])
    if os.path.exists(out) and (not os.path.isdir(out) or os.listdir(out)): raise Fail("%s is not an empty folder, so nothing was written. Give a new or empty folder." % out)
    if under(out, jd): raise Fail("The export folder cannot be inside the job's own folder. Nothing was written.")
    files = export_files(jd)
    with open(os.path.join(jd, "tree.json"), encoding="utf-8") as f: T = json.load(f)
    if not T.get("blocks") or not T.get("start"): raise Fail("The job %s has no cards or no first card yet, so there is nothing to export." % a.job)
    os.makedirs(out, exist_ok=True); jo = os.path.join(out, "job")
    for n in ENGINE + ("LICENSE", "NOTICE"):
        if os.path.isfile(os.path.join(HERE, n)): shutil.copyfile(os.path.join(HERE, n), os.path.join(out, n))
    os.makedirs(jo)
    for src in files:
        dest = os.path.join(jo, os.path.relpath(src, jd))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)
    meta = SV.read_json(os.path.join(jd, "job.json"), {}) or {}
    allow = meta.get("allow") if isinstance(meta.get("allow"), dict) else {"write": [], "programs": [], "network": False}
    with open(os.path.join(jo, "job.json"), "w", encoding="utf-8") as f: json.dump({"allow": allow, "exported": {"from_job": a.job, "at": datetime.now().isoformat(timespec="seconds")}}, f, indent=1)
    cfg = scrub(R.load_settings())
    with open(os.path.join(out, "settings.json"), "w", encoding="utf-8") as f: json.dump(cfg, f, indent=1)
    os.makedirs(os.path.join(out, "runs"))
    with open(os.path.join(out, "run.cmd"), "w", encoding="ascii", newline="") as f: f.write(RUN_CMD)
    with open(os.path.join(out, "run_export.py"), "w", encoding="utf-8") as f: f.write(EXPORT_RUNNER)
    vj = SV.read_json(os.path.join(jd, "tests", "validation.json"), {}) or {}
    g = "network: %s, write folders: %s, programs: %s" % ("yes" if allow.get("network") is True else "no", ", ".join(allow.get("write") or []) or "none", ", ".join(allow.get("programs") or []) or "none")
    with open(os.path.join(out, "README.txt"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(README_TXT % {"product": PRODUCT, "title": T.get("title") or a.job, "job": a.job, "when": datetime.now().strftime("%Y-%m-%d %H:%M"), "runtime": cfg.get("runtime") or "ollama", "host": cfg.get("host"), "model": cfg.get("model"), "window": cfg.get("window"),
                              "grants": g, "values": values_text(T), "valid": "its state when exported: %s" % (vj.get("state") or "not validated").replace("_", " ")})
    say("Exported the job %s to %s: %d engine files, the job's files, settings.json (no key), run.cmd and README.txt." % (a.job, out, len([n for n in ENGINE if os.path.isfile(os.path.join(out, n))])),
        "Validation state when exported: %s." % (vj.get("state") or "not validated").replace("_", " "),
        "Values the job asks the user for: %s (README.txt says how to give them)." % (", ".join(s["name"] for s, _c in asked_values(T)) or "none"),
        "For the user, to run it, in PowerShell (the default Windows terminal): python -I -B %s <run name> \"<what you want done>\"" % ps_quote(os.path.join(out, "run_export.py")),
        "In Command Prompt (cmd) the line is: \"%s\" <run name> \"<what you want done>\"" % os.path.join(out, "run.cmd"))
    return 0

def cmd_run(a):
    st = need_server(a); jd = job_folder(jobs_folder(a), a.job)
    code, r = req(st, "POST", "/api/job/%s/run" % a.job, {"request": a.request}, client=None)
    if code != 200: raise Fail((r or {}).get("error") or "The server said %s." % code)
    rd = os.path.join(jd, "runs", r["run"])
    say("Started run %s of %s." % (r["run"], a.job), "Its log: %s (events: %s)." % (os.path.join(rd, "runner.log"), os.path.join(rd, "events.jsonl")),
        "Watch it, and answer its stops, on the page: http://127.0.0.1:%d/" % st["port"])
    return 0

def skill_files():
    src = os.path.join(HERE, "skill", SKILL); home = os.path.join(HERE, "gaiatree.py").replace("\\", "/")
    out = {}
    for n in sorted(os.listdir(src)):
        if os.path.isfile(os.path.join(src, n)):
            with open(os.path.join(src, n), encoding="utf-8") as f: out[n] = f.read().replace(SKILL_HOME, ps_quote(home)).encode("utf-8")
    return out

def sha(b): return hashlib.sha256(b).hexdigest()

def cmd_install_skill(a):
    if a.project:
        if not os.path.isdir(a.project): raise Fail("The project folder does not exist: %s" % os.path.abspath(a.project))
        base = os.path.join(os.path.abspath(a.project), ".claude")
    else: base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    dest = os.path.join(base, "skills", SKILL); rec_p = os.path.join(dest, ".gaiatree-install.json")
    files = skill_files(); rec = SV.read_json(rec_p, {}) or {}
    have = {}
    for n in files:
        p = os.path.join(dest, n)
        if os.path.isfile(p):
            with open(p, "rb") as f: have[n] = f.read()
    if have and all(have.get(n) == b for n, b in files.items()):
        say("The skill %s is already installed and current in %s." % (SKILL, dest)); return 0
    changed = [n for n, b in have.items() if sha(b) != (rec.get("files") or {}).get(n)]
    if changed and not a.force:
        raise Fail("%s in %s was changed after it was installed (or was not installed by this command), so it was not overwritten. Add --force to replace it." % (", ".join(changed), dest))
    os.makedirs(dest, exist_ok=True)
    for n, b in files.items():
        with open(os.path.join(dest, n), "wb") as f: f.write(b)
    with open(rec_p, "w", encoding="utf-8") as f: json.dump({"files": {n: sha(b) for n, b in files.items()}, "program": HERE, "at": datetime.now().isoformat(timespec="seconds")}, f, indent=1)
    say("%s the skill %s in %s. It calls %s." % ("Updated" if have else "Installed", SKILL, dest, os.path.join(HERE, "gaiatree.py")),
        "In Claude Code, type /%s <program folder> [what the job should do]." % SKILL)
    return 0

def hook_command(jd):
    return '"%s" -I "%s" "%s" build' % (sys.executable.replace("\\", "/"), os.path.join(DASH, "claude_hook.py").replace("\\", "/"), os.path.abspath(jd).replace("\\", "/"))

def ours(h): return isinstance(h, dict) and "claude_hook.py" in str(h.get("command") or "") and "/dashboard/" in str(h.get("command") or "").replace("\\", "/")

def cmd_guard(a):
    proj = os.path.abspath(a.project or os.getcwd()); sf = os.path.join(proj, ".claude", "settings.local.json")
    if not os.path.isdir(proj): raise Fail("The project folder does not exist: %s" % proj)
    cur = {}
    if os.path.exists(sf):
        try:
            with open(sf, encoding="utf-8-sig") as f: cur = json.load(f)
        except (OSError, ValueError) as ex: raise Fail("%s could not be read as JSON (%s), so it was left as it is." % (sf, ex))
        if not isinstance(cur, dict): raise Fail("%s is not a JSON object, so it was left as it is." % sf)
    hooks = cur.get("hooks", {}); pre = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(hooks, dict) or not isinstance(pre, list): raise Fail("The hooks in %s are not in the form Claude Code uses, so they were left as they are." % sf)
    kept, removed = [], 0
    for e in pre:
        hs = e.get("hooks") if isinstance(e, dict) else None
        if isinstance(hs, list) and any(ours(h) for h in hs):
            removed += 1; rest = [h for h in hs if not ours(h)]
            if rest: kept.append(dict(e, hooks=rest))
        else: kept.append(e)
    if a.off:
        if not removed: say("There is no %s guard in %s; nothing was changed." % (PRODUCT, sf)); return 0
        hooks["PreToolUse"] = kept
        if not kept: hooks.pop("PreToolUse")
        if not hooks: cur.pop("hooks", None)
        else: cur["hooks"] = hooks
        write_json(sf, cur); say("Removed the %s guard from %s. Claude Code reads hooks when a session starts: start a new session (or check /hooks)." % (PRODUCT, sf)); return 0
    if not a.job: raise Fail("Name the job whose folder the guard keeps file changes in: guard <job id>.")
    jd = job_folder(jobs_folder(a), a.job)
    def test(path):
        r = subprocess.run([sys.executable, "-I", os.path.join(DASH, "claude_hook.py"), jd, "build"], input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": path}, "cwd": proj}).encode("utf-8"), capture_output=True, timeout=30, creationflags=0x08000000 if os.name == "nt" else 0)
        return r.returncode
    if test(os.path.join(proj, "gaiatree-guard-check.txt")) != 2 or test(os.path.join(jd, "tools.py")) != 0:
        raise Fail("The guard (dashboard/claude_hook.py) did not answer as it must, so it was not installed.")
    kept.append({"matcher": WRITERS, "hooks": [{"type": "command", "command": hook_command(jd)}]}); hooks["PreToolUse"] = kept; cur["hooks"] = hooks
    os.makedirs(os.path.dirname(sf), exist_ok=True); write_json(sf, cur)
    say("Installed the %s guard in %s: in this project, Claude Code's file tools (%s) may change files only inside %s, and never its tree.json, job.json, tests, claude or runs." % (PRODUCT, sf, WRITERS.replace("|", ", "), jd),
        "It does not cover commands Claude runs (Bash and the like): those follow your own Claude Code permissions.",
        "Claude Code reads hooks when a session starts: start a new session in this project (or check /hooks). Remove it with: guard --off")
    return 0

def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f, indent=2)
    R.replace_file(tmp, path)

def parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--jobs", help="the jobs folder (default: jobs next to gaiatree.py)")
    common.add_argument("--settings", help="a settings file to use instead of the program's settings.json")
    ap = argparse.ArgumentParser(prog="gaiatree.py", description="%s command line: build a job from an existing program with your own Claude Code, then run it on a local model." % PRODUCT)
    sp = ap.add_subparsers(dest="cmd", metavar="<command>")
    def add(name, fn, help_):
        p = sp.add_parser(name, parents=[common], help=help_, description=help_); p.set_defaults(fn=fn); return p
    add("serve", cmd_serve, "start the server headless for the jobs folder (no browser), or reuse the running one")
    add("stop", cmd_stop, "end the server this command started for the jobs folder")
    p = add("new", cmd_new, "make a job; its source folder is read-only"); p.add_argument("--source", required=True, help="the program folder to rebuild"); p.add_argument("--title", default=""); p.add_argument("--request", help="what the job should do, in the user's own words")
    add("kit", cmd_kit, "print the compiler's build kit (its role part, then the parts the dashboard's builder reads)")
    add("tools", cmd_tools, "list the builder tools")
    p = add("tool", cmd_tool, "call one builder tool on a job and print its reply"); p.add_argument("job"); p.add_argument("name"); p.add_argument("args", nargs="?", help="JSON object, - for standard input, or @<file>")
    p = add("validate", cmd_validate, "the separate test writer, then the tests; waits and prints the result"); p.add_argument("job"); p.add_argument("--minutes", type=float, default=9, help="how long to wait before saying it is still running (default 9)")
    p = add("export", cmd_export, "write a stand-alone folder that runs the job with runner.py on a local model"); p.add_argument("job"); p.add_argument("out")
    p = add("run", cmd_run, "for the user: run a job once, as the dashboard's Run does"); p.add_argument("job"); p.add_argument("--request", default="")
    p = add("install-skill", cmd_install_skill, "copy the Claude Code skill into your skills folder (or a project's)"); p.add_argument("--project"); p.add_argument("--force", action="store_true")
    p = add("guard", cmd_guard, "add (or with --off remove) a hook in a project that keeps Claude Code's file changes inside one job's folder"); p.add_argument("job", nargs="?"); p.add_argument("--project"); p.add_argument("--off", action="store_true")
    return ap

def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try: s.reconfigure(encoding="utf-8", errors="replace")
        except Exception: pass
    ap = parser(); a = ap.parse_args(argv)
    if not getattr(a, "fn", None): ap.print_help(); return 2
    use_settings(a.settings)
    try: return a.fn(a)
    except Fail as ex: say(str(ex)); return 1

if __name__ == "__main__":
    sys.exit(main())

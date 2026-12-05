# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Shared helpers for the test scripts: where the program is, a free port, a throwaway dashboard, a check for the local model.
# Standard library only. Nothing here writes into the repository; temp folders are removed by the caller (or at exit).
import atexit, json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
TESTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS)                      # the repository root: the program lives here
FIXTURES = os.path.join(TESTS, "fixtures", "jobs")
AVOID_PORTS = {8940, 8765, 7860, 11434, 11436, 11450, 11452, 13305}

def strip_claude_from_path():
    """No check may start a real Claude pass: take every folder that holds a claude program off PATH for this process and its children."""
    keep = []
    for p in os.environ.get("PATH", "").split(os.pathsep):
        if p and any(os.path.exists(os.path.join(p, n)) for n in ("claude", "claude.exe", "claude.cmd", "claude.bat", "claude.ps1")): continue
        keep.append(p)
    os.environ["PATH"] = os.pathsep.join(keep)
strip_claude_from_path()

# Every temp folder this run makes (ours, the dashboard's, the tools tests') goes under ONE base folder, removed at the end.
# run_all.py makes the base and passes it down (GT_TEST_BASE); a script run alone makes and removes its own.
_OWN_BASE = not os.environ.get("GT_TEST_BASE")
BASE = os.environ.get("GT_TEST_BASE") or tempfile.mkdtemp(prefix="gt_base_")
os.environ["GT_TEST_BASE"] = BASE; os.environ["TEMP"] = os.environ["TMP"] = BASE; tempfile.tempdir = BASE

def free_port():
    for _ in range(200):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
        if p not in AVOID_PORTS: return p
    raise RuntimeError("no free port")

_TEMPS = []
def tempdir(prefix="gt_test_"):
    d = tempfile.mkdtemp(prefix=prefix); _TEMPS.append(d); return d
def cleanup_temps(final=False):
    for d in _TEMPS: shutil.rmtree(d, ignore_errors=True)
    del _TEMPS[:]
    if final and _OWN_BASE: shutil.rmtree(BASE, ignore_errors=True)
atexit.register(cleanup_temps, True)

def repo_settings():
    try: return json.load(open(os.path.join(ROOT, "settings.json"), encoding="utf-8"))
    except Exception: return {"model": "qwen3.5:9b-q4_K_M", "host": "http://127.0.0.1:11434"}

def model_status(settings=None):
    """(True, '') when the model server at the host in settings answers and holds the model; else (False, why). With the environment variable GT_NO_MODEL set (to anything but 0, no or false) it always says no."""
    if os.environ.get("GT_NO_MODEL", "").strip().lower() not in ("", "0", "no", "false"):   # offline run: no check calls a real model, whatever server is running
        return False, "skipped: GT_NO_MODEL is set, so no check calls a real model"
    s = settings or repo_settings(); host = (s.get("host") or "http://127.0.0.1:11434").rstrip("/"); model = s.get("model") or ""
    for path in ("/api/tags", "/v1/models"):
        try:
            data = json.loads(urllib.request.urlopen(host + path, timeout=3).read().decode("utf-8"))
        except Exception: continue
        names = [m.get("name") or m.get("model") or m.get("id") or "" for m in (data.get("models") or data.get("data") or [])]
        if model and names and model not in names: return False, "skipped: the model %s is not installed on the local model server" % model
        return True, ""
    return False, "skipped: needs a local model server (nothing answers at %s)" % host

def write_settings(path, **kw):
    s = dict(repo_settings()); s.update({"auto_validate": False, "claude_max_usd": 1.5})
    if os.environ.get("GT_NO_MODEL", "").strip().lower() not in ("", "0", "no", "false"):
        s["host"] = "http://127.0.0.1:0"   # unreachable port: readiness probes cannot contact the configured model server
    s.update(kw)
    json.dump(s, open(path, "w", encoding="utf-8")); return path

def copy_fixtures(dest_jobs, names=("real", "loop1", "tools1")):
    os.makedirs(dest_jobs, exist_ok=True)
    for n in names: shutil.copytree(os.path.join(FIXTURES, n), os.path.join(dest_jobs, n))

def start_dashboard(jobs, port, settings):
    """starts dashboard/server.py as a child (new process group so its children can be ended too); returns the Popen"""
    cmd = [sys.executable, os.path.join(ROOT, "dashboard", "server.py"), "--jobs", jobs, "--port", str(port), "--settings", settings]
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    for _ in range(100):
        if p.poll() is not None: raise RuntimeError("the dashboard did not start (exit %s)" % p.returncode)
        try:
            urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=2).read(); return p
        except Exception: time.sleep(0.2)
    stop_dashboard(p); raise RuntimeError("the dashboard did not answer on port %d" % port)

def stop_dashboard(p):
    """ends the dashboard process and its children, and checks that it is gone: a failed taskkill is not ignored, the known process is ended directly"""
    if p is None or p.poll() is not None: return
    if os.name == "nt":
        try: subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=30)
        except Exception: pass
    else: p.kill()
    try: p.wait(timeout=10)
    except Exception: pass
    if p.poll() is None:   # still running: end the process we started directly
        try: p.kill()
        except Exception: pass
        try: p.wait(timeout=10)
        except Exception: pass
    if p.poll() is None: print("warning: the test dashboard (process %s) could not be ended; end it by hand" % p.pid, flush=True)

def server_from_env_or_new(jobs_name_hint="jobs"):
    """run_all.py starts one dashboard and hands it over in the environment (GT_TEST_PORT, GT_TEST_JOBS); run alone, a script starts its own.
    Returns (port, jobs_folder, process_or_None, settings_file)."""
    if os.environ.get("GT_TEST_PORT") and os.environ.get("GT_TEST_JOBS"):
        return int(os.environ["GT_TEST_PORT"]), os.environ["GT_TEST_JOBS"], None, os.environ.get("GT_TEST_SETTINGS", "")
    tmp = tempdir("gt_dash_"); jobs = os.path.join(tmp, "jobs"); copy_fixtures(jobs)
    sett = write_settings(os.path.join(tmp, "settings.json"))
    port = free_port(); p = start_dashboard(jobs, port, sett)
    return port, jobs, p, sett

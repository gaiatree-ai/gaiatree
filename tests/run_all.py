# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# One command for the whole test run: python tests/run_all.py
# Starts a dashboard for each script that needs one, on its own free port (never 8940 or another port the program or a model server uses)
# with its own temp jobs folder, runs the scripts, prints one totals line per script and a final line, then stops the dashboard and removes its temp folders.
# Exit code 0 only if nothing failed. Checks that need a local model server are skipped, and counted separately, when none answers.
import os, re, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _gt

SCRIPTS = ("test_engine.py", "test_dashboard.py", "test_tooltests.py", "test_fills.py", "test_steps.py", "test_browser.py", "test_compiler.py")
NEEDS_DASHBOARD = ("test_dashboard.py", "test_tooltests.py", "test_steps.py")
TOTALS = re.compile(r"^(\d+) checks, (\d+) passed, (\d+) failed, (\d+) skipped\s*$", re.M)

def main():
    t0 = time.time(); tmp = _gt.tempdir("gt_runall_"); code = 0; proc = None
    try:
        ok, why = _gt.model_status()
        print("local model server: %s" % ("found" if ok else why))
        tot = [0, 0, 0, 0]
        for name in SCRIPTS:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
            for k in ("GT_TEST_PORT", "GT_TEST_JOBS", "GT_TEST_SETTINGS"): env.pop(k, None)
            if name in NEEDS_DASHBOARD:
                # one dashboard per script: its own temp jobs folder (the server locks its folder) and its own free port
                sub = os.path.join(tmp, name[:-3]); jobs = os.path.join(sub, "jobs"); _gt.copy_fixtures(jobs)
                sett = _gt.write_settings(os.path.join(sub, "settings.json")); port = _gt.free_port()
                print("%-18s dashboard on port %d, jobs in a temp folder" % (name, port))
                proc = _gt.start_dashboard(jobs, port, sett)
                env.update(GT_TEST_PORT=str(port), GT_TEST_JOBS=jobs, GT_TEST_SETTINGS=sett)
            try:
                r = subprocess.run([sys.executable, os.path.join(_gt.TESTS, name)], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=_gt.ROOT)
            finally:
                _gt.stop_dashboard(proc); proc = None
            out = r.stdout + r.stderr; m = TOTALS.findall(out)
            if m:
                c, p, f, s = (int(x) for x in m[-1]); tot = [a + b for a, b in zip(tot, (c, p, f, s))]
                print("%-18s %d checks, %d passed, %d failed, %d skipped" % (name, c, p, f, s))
                for l in out.splitlines():
                    if l.startswith(("skip", "n/a")): print("    " + l[:200])
                if f or r.returncode:
                    code = 1
                    for l in out.splitlines():
                        if l.startswith(("FAIL", "  FAILED")): print("    " + l[:300])
            else:
                code = 1; print("%-18s did not finish (exit %s)" % (name, r.returncode))
                for l in out.splitlines()[-15:]: print("    " + l[:300])
        print("%s: %d checks, %d passed, %d failed, %d skipped, %.0f s" % ("ALL PASSED" if code == 0 else "FAILED", tot[0], tot[1], tot[2], tot[3], time.time() - t0))
    finally:
        _gt.stop_dashboard(proc); _gt.cleanup_temps(True)
    return code

if __name__ == "__main__": sys.exit(main())

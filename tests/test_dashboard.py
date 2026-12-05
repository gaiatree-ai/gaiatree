# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Tests for the dashboard. Plain Python, standard library: python tests/test_dashboard.py
# Run alone, it starts its own dashboard on a free port with a temp jobs folder (copied from tests/fixtures/jobs); run_all.py hands it one instead.
# It makes its own made-up jobs (names start with zz-) in that temp folder; everything is removed at the end.
# No real Claude pass is ever started (claude is taken off PATH) and no model call is made.
import http.client, json, os, re, shutil, subprocess, sys, tempfile, time, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _gt

HERE = _gt.TESTS; POC = _gt.ROOT; DASH = os.path.join(POC, "dashboard")
PORT, JOBS, _PROC, _SETT = _gt.server_from_env_or_new()
if _SETT: os.environ["GAIATREE_SETTINGS"] = _SETT
SKIPPED = []
def skip(name, why):
    SKIPPED.append(name); print("skip  " + name + "  <- " + why, flush=True)
sys.path.insert(0, POC); sys.path.insert(0, DASH)
BS = chr(92)

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail)); print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   <- " + str(detail)[:300]), flush=True)

def raw(method, path, body=None, headers=None, host=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    h = dict(headers or {})
    if host: h["Host"] = host
    data = body if isinstance(body, (bytes, str)) else (json.dumps(body) if body is not None else None)
    c.request(method, path, body=data, headers=h)
    r = c.getresponse(); b = r.read(); c.close()
    try: j = json.loads(b.decode("utf-8"))
    except Exception: j = None
    return r.status, j, dict((k.lower(), v) for k, v in r.getheaders()), b

# the token the way the page gets it: from the page request itself
st, _, hdr, page = raw("GET", "/")
m = re.search(rb'name="gaiatree-token" content="([^"]+)"', page)
TOKEN = m.group(1).decode() if m else ""
GOOD = {"X-GaiaTree-Token": TOKEN, "Content-Type": "application/json"}
def api(method, path, body=None, extra=None):
    h = dict(GOOD); h.update(extra or {})
    s, j, hd, _ = raw(method, path, body, h); return s, j

# ---------------------------------------------------------------- item 1: cross-site protection
check("1 page is served with a real token in it", len(TOKEN) >= 30 and b"@@TOKEN@@" not in page, TOKEN)
check("1 page sends X-Frame-Options DENY", hdr.get("x-frame-options") == "DENY", hdr)
check("1 page sends CSP with frame-ancestors none", "frame-ancestors 'none'" in hdr.get("content-security-policy", ""), hdr.get("content-security-policy"))
check("1 page JS sends the token header and has no innerHTML", b"X-GaiaTree-Token" in page and b"innerHTML" not in page)
s, _, _, _ = raw("GET", "/api/jobs"); check("1 no token: GET /api/jobs refused", s == 403, s)
s, _, _, _ = raw("GET", "/api/jobs", headers={"X-GaiaTree-Token": "wrong"}); check("1 wrong token refused", s == 403, s)
s, j = api("GET", "/api/jobs"); check("1 page-style request with the token works", s == 200 and "jobs" in j, s)
s, _, _, _ = raw("POST", "/api/browse", json.dumps({"path": ""}), {"Content-Type": "text/plain; x=application/json", "X-GaiaTree-Token": TOKEN})
check("1 forged content type (text/plain; x=application/json) refused", s == 415, s)
s, _, _, _ = raw("POST", "/api/browse", json.dumps({"path": ""}), {"Content-Type": "text/plain", "X-GaiaTree-Token": TOKEN}); check("1 text/plain refused", s == 415, s)
s, _, _, _ = raw("POST", "/api/browse", json.dumps({"path": ""}), {"Content-Type": "application/json; charset=utf-8", "X-GaiaTree-Token": TOKEN}); check("1 application/json with charset accepted", s == 200, s)
s, _, _, _ = raw("POST", "/api/browse", json.dumps({"path": ""}), {"Content-Type": "application/json"}); check("1 POST without the token refused", s == 403, s)
s, _, _, _ = raw("POST", "/api/browse", json.dumps({"path": ""}), dict(GOOD, Origin="http://evil.example")); check("1 foreign Origin refused even with the token", s == 403, s)
s, _, _, _ = raw("POST", "/api/browse", json.dumps({"path": ""}), dict(GOOD, Origin="null")); check("1 Origin null refused", s == 403, s)
s, _, _, _ = raw("GET", "/api/jobs", headers={"X-GaiaTree-Token": TOKEN, "Origin": "http://evil.example"}); check("1 foreign Origin refused on a GET too", s == 403, s)
s, _, _, _ = raw("POST", "/api/browse", json.dumps({"path": ""}), dict(GOOD, Origin="http://127.0.0.1:%d" % PORT)); check("1 own Origin accepted", s == 200, s)
s, _, _, _ = raw("GET", "/api/jobs", headers={"X-GaiaTree-Token": TOKEN}, host="evil.example:%d" % PORT); check("1 foreign Host refused", s == 403, s)
s, _, _, _ = raw("POST", "/api/browse", "{not json", GOOD); check("1 bad JSON gets 400", s == 400, s)

# ---------------------------------------------------------------- helpers for made-up jobs
def make_job(request=None):
    s, j = api("POST", "/api/jobs", {"title": "zz-test", "request": request} if request else {"title": "zz-test"})
    assert s == 200, (s, j); return j["id"]

def jp(jid, rest): return "/api/job/%s/%s" % (jid, rest)

def put_tree(jid, T):
    s, cur = api("GET", jp(jid, "tree")); T = dict(T); T["rev"] = cur["rev"]; return api("PUT", jp(jid, "tree"), T)

INPUT = {"id": "in", "label": "Request", "kind": "input", "value": "hello", "prefix": "Message:" + chr(10), "cap": 120, "gives": ["Request"], "next": [{"to": "w1"}]}
def writer(instr="Write one friendly line."):
    return {"id": "w1", "label": "Write the reply", "type": "write", "maxWords": 12, "rules": ["One line only."], "instruction": instr, "answer": "Answer with the line only.", "answerRoom": 40,
            "slots": [{"name": "Message", "who": "you", "send": True, "cap": 120, "from": "in"}], "next": [{"to": "@end"}]}
TREE = {"title": "zz-test", "start": "in", "blocks": [INPUT, writer()]}

created = []
def cleanup():
    for jid in created:
        shutil.rmtree(os.path.join(JOBS, jid), ignore_errors=True)
    for n in os.listdir(JOBS):
        d = os.path.join(JOBS, n)
        if n.startswith("zz-link-"):
            try: os.rmdir(d)
            except OSError: pass

try:
    # ------------------------------------------------------------ item 4: revisions
    jid = make_job("Reply to every customer message in one line."); created.append(jid)
    s, t0 = api("GET", jp(jid, "tree")); check("4 a new job starts at revision 0", s == 200 and t0.get("rev") == 0, t0)
    s, r = put_tree(jid, TREE); check("4 a save from the loaded revision works and bumps it", s == 200 and r.get("rev") == 1, (s, r))
    stale = dict(TREE, rev=0)
    s, r = api("PUT", jp(jid, "tree"), stale); check("4 a save from an old revision is refused (409, stale)", s == 409 and r.get("stale") is True, (s, r))
    s, r = api("PUT", jp(jid, "tree"), dict(TREE)); check("4 a save with no revision is refused", s == 400, (s, r))
    s, r = api("PUT", jp(jid, "tree"), dict(TREE, rev=1), {"X-GaiaTree-Client": "claude-tools"}); check("4 the Claude tools save with the same rule and the new revision is 2", s == 200 and r.get("rev") == 2, (s, r))
    s, now = api("GET", jp(jid, "tree")); check("4 the tree on disk holds the new revision", now.get("rev") == 2, now.get("rev"))
    import server as SV
    SV.ARGS = types.SimpleNamespace(jobs=JOBS, tree=None, tools=None, runs=None, port=PORT)
    j_obj = SV.get_job(jid)
    # the server module in this process is a second copy: the busy state above was set in THIS process, so ask it directly too
    SV.CLAUDE[jid] = {"working": True}; check("4 job_busy_reason names a builder pass", "building" in (SV.job_busy_reason(j_obj) or ""), SV.job_busy_reason(j_obj)); SV.CLAUDE.pop(jid)
    SV.LOOPS[jid] = {"active": True}; check("4 job_busy_reason names a validation", "validation" in (SV.job_busy_reason(j_obj) or ""), SV.job_busy_reason(j_obj)); SV.LOOPS.pop(jid)
    SV.MEASURING[jid] = True; check("4 job_busy_reason names measuring", "measured" in (SV.job_busy_reason(j_obj) or ""), SV.job_busy_reason(j_obj)); SV.MEASURING.pop(jid)
    SV.TESTRUN[jid] = {"running": True}; check("4 job_busy_reason names a test run", "tests are running" in (SV.job_busy_reason(j_obj) or ""), SV.job_busy_reason(j_obj)); SV.TESTRUN.pop(jid)
    SV.MEASURING[jid] = True; busy = SV.tests_busy(); SV.MEASURING.pop(jid); check("4 measuring counts as busy for runs, passes and test runs (tests_busy)", busy and not SV.tests_busy(), "")

    # ------------------------------------------------------------ item 8: the user's own words
    s, info = api("GET", jp(jid, "info")); check("8 the original request is saved in job.json and returned by info", info.get("request") == "Reply to every customer message in one line.", info.get("request"))
    check("8 job.json holds it on disk", json.load(open(os.path.join(JOBS, jid, "job.json"), encoding="utf-8")).get("request", "").startswith("Reply to every"), "")
    import claude_tools as CT
    CT.ARGS = types.SimpleNamespace(job=jid, port=PORT, role="tests"); os.environ["GAIATREE_TOKEN"] = TOKEN
    out = json.loads(CT.get_job_for_tests({})); check("8 the test writer's get_job shows the user's own words", "Reply to every customer message" in out.get("the_users_own_words", ""), out)
    check("8 the Claude tools reach the dashboard with the token (tool call works)", out.get("title") == "zz-test", out)
    os.environ["GAIATREE_TOKEN"] = "wrong"
    try: CT.get_job_for_tests({}); ok = False
    except Exception as ex: ok = True
    check("8 the Claude tools fail without the right token", ok, "")
    os.environ["GAIATREE_TOKEN"] = TOKEN

    # ------------------------------------------------------------ item 3: validation tells the truth
    import testkit as TK, runner as R, assemble as A
    jd = os.path.join(JOBS, jid); td = os.path.join(jd, "tests")
    s, T = api("GET", jp(jid, "tree"))
    def validity():
        s, v = api("GET", jp(jid, "validity")); return v
    v = validity(); check("3 no tests: not validated, says the card has no tests", v["state"] == "not_validated" and "no tests" in v["label"], v)
    card = A.block_by(T, "w1"); info_ = TK.targets(T)[0]; h = info_["interface_hash"]
    def mk_tests(n):
        return [{"id": "w1-t%d" % i, "card": "w1", "name": "case %d" % i, "why": "", "request": "hello %d" % i, "values": {"Message": "hello %d" % i}, "expect": {"max_words": 12}, "hash": h, "saved": "2026-12-04T00:00:00"} for i in range(n)]
    def put_tests(n): TK.write_json(os.path.join(td, "tests.json"), {"tests": mk_tests(n), "unsure": []})
    rs_seq = [500000]   # made-up result files are numbered in the order they are written (a number taken from the clock wrapped round about every 17 minutes and then put a newer file before an older one)
    def put_results(outcomes, fp_of=None):
        tests = TK.load(td)["tests"]; rows = []; rs_seq[0] += 1
        for t, o in zip(tests, outcomes):
            rows.append({"id": t["id"], "card": t["card"], "outcome": o, "answer": "ok", "reason": "", "fp": (fp_of or (lambda t: TK.fingerprint(T2(), A.block_by(T2(), "w1"), t)))(t)})
        TK.write_json(os.path.join(td, "results", "20261204-%06d.json" % rs_seq[0]), {"t": "2026-12-04T10:00:00", "totals": {}, "results": rows})
    def T2(): return api("GET", jp(jid, "tree"))[1]
    shutil.rmtree(os.path.join(td, "results"), ignore_errors=True)
    put_tests(3); v = validity(); check("3 three tests: not validated, fewer than 8", v["state"] == "not_validated" and "fewer than 8" in v["label"], v)
    put_tests(8); v = validity(); check("3 eight tests with no result: not validated, not run", v["state"] == "not_validated" and "not run" in v["label"], v)
    put_results(["pass"] * 8); v = validity(); check("3 eight current passing results: validated", v["state"] == "validated", v)
    # the interface did not change, but the instruction did: results must go stale
    s, cur = api("GET", jp(jid, "tree")); B = [dict(b) for b in cur["blocks"]]; B[1]["instruction"] = "Write one polite line and never promise a price."
    s, r = put_tree(jid, dict(TREE, blocks=[B[0], B[1]])); check("3 the card instruction is changed", s == 200, r)
    check("3 interface hash did not change (tests are not asked to be rewritten)", TK.targets(T2())[0]["interface_hash"] == h, "")
    v = validity(); check("3 changed instruction: results are stale, honest label says so", v["state"] == "stale" and "changed since the last run" in v["label"], v)
    s, tv = api("GET", jp(jid, "tests")); check("3 stale results show as not run in the tests view", tv["totals"]["not_run"] == 8 and tv["tests"][0]["result_outdated"], tv["totals"])
    put_results(["pass"] * 8); v = validity(); check("3 a new run makes it validated again", v["state"] == "validated", v)
    put_results(["pass"] * 7 + ["fail"]); v = validity(); check("3 one failure: not validated", v["state"] == "not_validated" and "fail" in v["label"], v)
    put_results(["pass"] * 8)
    TK.write_json(os.path.join(td, "disputes.json"), {"w1-t3": {"why": "wrong", "status": "open", "at": "x"}}); v = validity()
    check("3 an unresolved dispute blocks validated", v["state"] == "not_validated" and "disputed" in v["label"], v)
    TK.write_json(os.path.join(td, "disputes.json"), {"w1-t3": {"why": "wrong", "status": "accepted", "at": "x"}}); v = validity()
    check("3 an accepted dispute counts as resolved", v["state"] == "validated", v)
    os.remove(os.path.join(td, "disputes.json"))
    # same test id, new content: the old result must not carry over
    tests = TK.load(td)["tests"]; tests[0]["expect"] = {"max_words": 3}; TK.write_json(os.path.join(td, "tests.json"), {"tests": tests, "unsure": []})
    v = validity(); check("3 a test with the same id but new content has no current result", v["state"] != "validated", v)
    check("3 model settings are part of the fingerprint", TK.model_text({"model": "a", "window": 1}) != TK.model_text({"model": "b", "window": 1}) and TK.model_text({"model": "a", "window": 1}) != TK.model_text({"model": "a", "window": 2}), "")
    infos = {i["id"]: i for i in TK.targets(T2())}
    r_, errs = TK.save_batch(td, infos, [dict(c, expect={"max_words": 5}) for c in [{"card": "w1", "name": "only", "request": "x", "values": {"Message": "x"}}]], [], T2())
    check("3 the test writer cannot save a single test for a card (8 needed)", r_ is None and errs and "at least 8" in errs[0], errs)
    # fixed slots in a single-card try
    B2 = [dict(b) for b in T2()["blocks"]]; B2[1]["slots"] = B2[1]["slots"] + [{"name": "Fixed note", "who": "fixed", "value": "FIXED-TEXT", "send": True, "cap": 40}]
    put_tree(jid, dict(TREE, blocks=[B2[0], B2[1]]))
    src = open(os.path.join(DASH, "server.py"), encoding="utf-8").read()
    check("3 single-card tries fill fixed slots (do_single)", 's_.get("who") == "fixed": values[s_["name"]]' in src, "")

    # ------------------------------------------------------------ item 2: the hook, called directly
    HOOK = os.path.join(DASH, "claude_hook.py")
    hj = os.path.join(JOBS, "zz-hook"); os.makedirs(os.path.join(hj, "tests"), exist_ok=True); os.makedirs(os.path.join(hj, "claude"), exist_ok=True); os.makedirs(os.path.join(hj, "runs", "r1"), exist_ok=True)
    outside = tempfile.mkdtemp(prefix="gt-out-"); created.append("zz-hook")
    for f in ("tree.json", "tools.py", "job.json"): open(os.path.join(hj, f), "w").write("{}")
    open(os.path.join(hj, "tests", "tests.json"), "w").write("{}")
    def hook(role, tool, inp, cwd=None, stdin=None):
        data = stdin if stdin is not None else json.dumps({"tool_name": tool, "tool_input": inp, "cwd": cwd or (hj if role == "build" else os.path.join(hj, "tests"))})
        r = subprocess.run([sys.executable, "-I", HOOK, hj, role], input=data, capture_output=True, text=True, timeout=30); return r.returncode
    J = lambda *p: os.path.join(hj, *p)
    for name, exp, args in [
        ("builder writes tools.py", 0, ("build", "Write", {"file_path": J("tools.py")})),
        ("builder edits a new file with a relative path", 0, ("build", "Edit", {"file_path": "notes.txt"})),
        ("builder reads anything", 0, ("build", "Read", {"file_path": J("tree.json")})),
        ("builder uses a dashboard tool", 0, ("build", "mcp__gaiatree__save_card", {})),
        ("builder writes outside the job", 2, ("build", "Write", {"file_path": os.path.join(outside, "x.txt")})),
        ("builder writes into tests", 2, ("build", "Write", {"file_path": J("tests", "tests.json")})),
        ("builder writes into claude (mcp config and hook settings)", 2, ("build", "Write", {"file_path": J("claude", "settings.json")})),
        ("builder writes claude with different case", 2, ("build", "Write", {"file_path": J("CLAUDE", "Settings.JSON")})),
        ("builder writes a .claude folder inside the job", 2, ("build", "Write", {"file_path": J(".claude", "settings.json")})),
        ("builder writes a nested .claude folder", 2, ("build", "Write", {"file_path": J("sub", ".claude", "settings.local.json")})),
        ("builder writes CLAUDE.md", 2, ("build", "Write", {"file_path": J("CLAUDE.md")})),
        ("builder writes .mcp.json", 2, ("build", "Write", {"file_path": J(".mcp.json")})),
        ("builder writes job.json", 2, ("build", "Write", {"file_path": J("job.json")})),
        ("builder writes tree.json directly", 2, ("build", "Write", {"file_path": J("tree.json")})),
        ("builder writes into runs", 2, ("build", "Write", {"file_path": J("runs", "r1", "state.json")})),
        ("builder writes a ledger file", 2, ("build", "Write", {"file_path": J("ledger.jsonl")})),
        ("builder writes with a UNC path", 2, ("build", "Write", {"file_path": BS * 2 + "server" + BS + "share" + BS + "x.txt"})),
        ("builder writes with an extended prefix", 2, ("build", "Write", {"file_path": BS * 2 + "?" + BS + J("tools.py")})),
        ("builder writes with a device prefix", 2, ("build", "Write", {"file_path": BS * 2 + "." + BS + "C:" + BS + "x"})),
        ("builder writes with forward-slash UNC", 2, ("build", "Write", {"file_path": "//server/share/x.txt"})),
        ("builder writes with a stream colon", 2, ("build", "Write", {"file_path": J("tools.py") + ":hidden"})),
        ("builder writes a name ending in a dot (Windows drops it)", 2, ("build", "Write", {"file_path": J("claude.") + BS + "x"})),
        ("builder writes with ~", 2, ("build", "Write", {"file_path": "~/x.txt"})),
        ("builder writes with .. into tests", 2, ("build", "Write", {"file_path": J("sub", "..", "tests", "x")})),
        ("builder write with no path", 2, ("build", "Write", {})),
        ("builder NotebookEdit into claude", 2, ("build", "NotebookEdit", {"notebook_path": J("claude", "n.ipynb")})),
        ("unknown tool is refused", 2, ("build", "Bash", {"command": "dir"})),
        ("unknown tool (made up) is refused", 2, ("tests", "SomethingNew", {})),
        ("unparseable input is refused", 2, ("build", None, None, None, "{not json")),
        ("empty input is refused", 2, ("build", None, None, None, "")),
        ("input that is not an object is refused", 2, ("build", None, None, None, "[1,2]")),
        ("test writer cannot write", 2, ("tests", "Write", {"file_path": J("tests", "x.json")})),
        ("test writer cannot write claude", 2, ("tests", "Write", {"file_path": J("claude", "x.json")})),
        ("test writer reads its tests", 0, ("tests", "Read", {"file_path": J("tests", "tests.json")})),
        ("test writer reads its tests with a relative path", 0, ("tests", "Read", {"file_path": "tests.json"})),
        ("test writer reads outside the job (source folder): A8 changed this on purpose, only its tests folder is readable", 2, ("tests", "Read", {"file_path": os.path.join(outside, "a.txt")})),
        ("A8 test writer cannot read a builder transcript path outside the job", 2, ("tests", "Read", {"file_path": os.path.join(outside, ".claude", "projects", "x", "s.jsonl")})),
        ("A8 test writer cannot read tests/mcp.json", 2, ("tests", "Read", {"file_path": J("tests", "mcp.json")})),
        ("A8 test writer cannot read tests/settings.json (any case)", 2, ("tests", "Read", {"file_path": J("tests", "Settings.JSON")})),
        ("A8 test writer reads another file in tests", 0, ("tests", "Read", {"file_path": J("tests", "kit.md")})),
        ("test writer cannot read tree.json", 2, ("tests", "Read", {"file_path": J("tree.json")})),
        ("test writer cannot read tools.py with different case", 2, ("tests", "Read", {"file_path": J("TOOLS.PY").upper()})),
        ("test writer cannot read with the extended prefix (audit finding 3)", 2, ("tests", "Read", {"file_path": BS * 2 + "?" + BS + J("tree.json")})),
        ("test writer cannot read with the device prefix", 2, ("tests", "Read", {"file_path": BS * 2 + "." + BS + J("tree.json")})),
        ("test writer cannot read with .. from its folder", 2, ("tests", "Read", {"file_path": ".." + BS + "tree.json"})),
        ("test writer cannot read the claude folder", 2, ("tests", "Read", {"file_path": J("claude", "mcp.json")})),
        ("a Read path with a ? is literal (outside its tests folder is refused)", 2, ("tests", "Read", {"file_path": os.path.join(outside, "what?.txt")})),
        ("a Read path with a * that names a job file is still refused", 2, ("tests", "Read", {"file_path": J("tree.json") + "*"})),
        ("test writer cannot Glob an absolute pattern into the job", 2, ("tests", "Glob", {"pattern": J("*.json")})),
        ("test writer cannot Glob with path = job", 2, ("tests", "Glob", {"pattern": "*.json", "path": hj})),
        ("test writer cannot Glob from above the job", 2, ("tests", "Glob", {"pattern": "**/*.json", "path": JOBS})),
        ("test writer Globs its own folder", 0, ("tests", "Glob", {"pattern": "*.json"})),
        ("test writer cannot Glob with .. in the pattern", 2, ("tests", "Glob", {"pattern": ".." + BS + "*.json"})),
        ("test writer cannot Grep the job", 2, ("tests", "Grep", {"pattern": "x", "path": hj})),
        ("test writer cannot Grep a parent with a glob into the job", 2, ("tests", "Grep", {"pattern": "x", "path": JOBS})),
        ("test writer Greps its own folder", 0, ("tests", "Grep", {"pattern": "x"})),
        ("test writer cannot Grep with an absolute glob into the job", 2, ("tests", "Grep", {"pattern": "x", "glob": J("*.json")})),
        ("test writer cannot Grep with an extended-prefix path", 2, ("tests", "Grep", {"pattern": "x", "path": BS * 2 + "?" + BS + hj})),
    ]:
        role, tool, inp = args[0], args[1], args[2]; stdin = args[4] if len(args) > 4 else None
        got = hook(role, tool, inp, stdin=stdin)
        check("2 hook: " + name, got == exp, "exit %s, wanted %s" % (got, exp))
    # junction inside the job pointing outside
    link = J("jlink"); r = subprocess.run(["cmd", "/c", "mklink", "/J", link, outside], capture_output=True, text=True)
    if r.returncode == 0:
        check("2 hook: a junction inside the job to the outside is not a way out (build)", hook("build", "Write", {"file_path": os.path.join(link, "x.txt")}) == 2, "")
        tlink = J("tlink"); subprocess.run(["cmd", "/c", "mklink", "/J", tlink, hj], capture_output=True, text=True)
        os.makedirs(J("tests"), exist_ok=True)
        check("2 hook: a junction to the job folder gives the test writer no way in", hook("tests", "Read", {"file_path": os.path.join(outside, "x")}) == 2 and hook("tests", "Read", {"file_path": os.path.join(tlink, "tree.json")}) == 2, "")
        subprocess.run(["cmd", "/c", "rmdir", link], capture_output=True); subprocess.run(["cmd", "/c", "rmdir", tlink], capture_output=True)
        # a junction placed in the jobs folder itself
        jl = os.path.join(JOBS, "zz-link-1"); subprocess.run(["cmd", "/c", "mklink", "/J", jl, jd], capture_output=True, text=True)
        s, jobs = api("GET", "/api/jobs"); ids = [x["id"] for x in jobs["jobs"]]
        check("7 a job folder that is a junction is refused (not listed)", "zz-link-1" not in ids and jid in ids, ids)
        subprocess.run(["cmd", "/c", "rmdir", jl], capture_output=True)
        # a job whose claude subfolder is a junction pointing outside
        jid2 = make_job(); created.append(jid2); jd2 = os.path.join(JOBS, jid2); subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(jd2, "runs"), outside], capture_output=True, text=True)
        s, jobs = api("GET", "/api/jobs"); check("7 a job whose runs folder points outside is refused", jid2 not in [x["id"] for x in jobs["jobs"]], "")
        subprocess.run(["cmd", "/c", "rmdir", os.path.join(jd2, "runs")], capture_output=True)
    else: check("2 junction tests need mklink /J", False, r.stderr)
    # the dashboard's own self-test of the hook
    SV.hook_selftest(); check("2 the dashboard's hook self-test passes (it raises when the guard is wrong; it is not cached)", not hasattr(SV, "_HOOK_OK"), "")

    # ------------------------------------------------------------ item 7: browse and scan
    for p in (BS * 2 + "server" + BS + "share", BS * 2 + "?" + BS + "C:" + BS, BS * 2 + "." + BS + "pipe", "//host/share"):
        s, r = api("POST", "/api/browse", {"path": p}); check("7 browse refuses " + p, s == 400 and "Network" in r.get("error", ""), (s, r))
    s, r = api("POST", "/api/scan", {"path": BS * 2 + "server" + BS + "share"}); check("7 scan refuses a UNC path", s == 400, (s, r))
    s, r = api("POST", "/api/jobs", {"source": BS * 2 + "server" + BS + "share", "title": "x"}); check("7 a job cannot take a UNC source", s == 400, (s, r))
    s, r = api("POST", "/api/browse", {"path": ""}); check("7 browse still lists the drives", s == 200 and r["folders"], (s, r))
    s, r = api("GET", "/api/job/..%2f..%2fx/tree"); check("7 ids stay validated", s == 404, s)

    # ------------------------------------------------------------ item 6: atomic writes
    import treeutil as TU
    d = tempfile.mkdtemp(prefix="gt-atomic-"); f = os.path.join(d, "a.json")
    TU.atomic_write_json(f, {"a": 1}); check("6 atomic write writes the file and leaves no temp file", json.load(open(f)) == {"a": 1} and os.listdir(d) == ["a.json"], os.listdir(d))
    try: TU.atomic_write_json(f, {"a": object()})
    except TypeError: pass
    check("6 a failed write keeps the last good file and leaves no temp", json.load(open(f)) == {"a": 1} and os.listdir(d) == ["a.json"], os.listdir(d))
    import threading
    errs = []
    def w(n):
        try:
            for k in range(30): TU.atomic_write_json(f, {"n": n, "k": k, "pad": "x" * 2000})
        except Exception as ex: errs.append(ex)
    ths = [threading.Thread(target=w, args=(n,)) for n in range(6)]; [t.start() for t in ths]; [t.join() for t in ths]
    check("6 six writers at once never leave a broken file", not errs and json.load(open(f))["pad"] == "x" * 2000, errs)
    src = open(os.path.join(DASH, "server.py"), encoding="utf-8").read() + open(os.path.join(DASH, "testkit.py"), encoding="utf-8").read()
    check("6 no state file is written with a bare open(..., 'w') + json.dump", "json.dump(" not in src.replace("json.dumps(", ""), "")
    shutil.rmtree(d, ignore_errors=True)

    # ------------------------------------------------------------ item 5: stopping really stops
    pidf = os.path.join(tempfile.mkdtemp(prefix="gt-stop-"), "child.pid")
    parent = "import subprocess,sys,time;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(300)']);open(sys.argv[1],'w').write(str(p.pid));time.sleep(300)"
    def alive(pid):
        import ctypes
        k = ctypes.windll.kernel32; k.OpenProcess.restype = ctypes.c_void_p; hd = k.OpenProcess(0x1000, False, pid)
        if not hd: return False
        code = ctypes.c_ulong(0); k.GetExitCodeProcess(ctypes.c_void_p(hd), ctypes.byref(code)); k.CloseHandle(ctypes.c_void_p(hd)); return code.value == 259
    def wait_file(p):
        for _ in range(100):
            if os.path.exists(p) and open(p).read().strip(): return int(open(p).read())
            time.sleep(0.1)
    p = SV.spawn([sys.executable, "-c", parent, pidf]); gc = wait_file(pidf)
    check("5 a child tree is running (parent and grandchild)", p.poll() is None and gc and alive(gc), gc)
    t0 = time.time(); SV.kill_tree(p)
    check("5 kill_tree ends the parent and the grandchild and waits for it", p.poll() is not None and not alive(gc) and time.time() - t0 < 10, "")
    os.remove(pidf); p = SV.spawn([sys.executable, "-c", "import subprocess,sys;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(300)']);open(sys.argv[1],'w').write(str(p.pid))", pidf]); gc = wait_file(pidf); p.wait(timeout=20)
    time.sleep(0.5); check("5 the parent exited first: the grandchild is still there until it is reaped", alive(gc), gc)
    SV.reap(); time.sleep(0.5); check("5 reap ends what a finished process left behind", not alive(gc), gc)
    os.remove(pidf); p = SV.spawn([sys.executable, "-c", parent, pidf]); gc = wait_file(pidf); SV.kill_all(); time.sleep(0.5)
    check("5 kill_all (server shutdown) ends every child tree", p.poll() is not None and not alive(gc), gc)
    # reconcile after a crash: a validation saved as running, and a run cut off
    jid3 = make_job(); created.append(jid3); d3 = os.path.join(JOBS, jid3)
    TK.write_json(os.path.join(d3, "tests", "validation.json"), {"state": "running", "stage": {"name": "testing"}})
    os.makedirs(os.path.join(d3, "runs", "20261204-010101")); TK.write_json(os.path.join(d3, "runs", "20261204-010101", "meta.json"), {"id": "20261204-010101", "kind": "run", "start": "x"})
    open(os.path.join(d3, "runs", "20261204-010101", "events.jsonl"), "w").write(json.dumps({"t": "2026-12-04T01:01:01", "card": "a", "label": "A", "kind": "tool", "result": "ok"}) + chr(10))
    SV.reconcile_startup()
    check("5 startup marks a validation that was running as stopped (interrupted)", json.load(open(os.path.join(d3, "tests", "validation.json")))["state"] == "stopped", "")
    check("5 startup marks a cut-off run as interrupted", json.load(open(os.path.join(d3, "runs", "20261204-010101", "meta.json"))).get("interrupted") is True, "")
    s, vv = api("GET", jp(jid3, "validation")); check("5 nothing is shown as busy after the crash", not (SV.claude_working() or SV.tests_busy() or SV.any_alive()), vv)
    # a file error in a pass releases the busy state
    st_ = {"turn": "20261204-020202", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
    j3 = SV.get_job(jid3); os.makedirs(os.path.join(d3, "claude"), exist_ok=True)
    blocker = os.path.join(d3, "claude", "turns"); open(blocker, "w").write("not a folder")   # the turns folder cannot be made
    row, res = SV.claude_pass(j3, st_, "x"); check("5 a file error inside a pass releases the busy state (try/finally)", st_["working"] is False and row.get("is_error"), (st_, row))
    os.remove(blocker)
    # F A5: a retry in a fresh conversation keeps the pass's one deadline and one spending cap, and the row adds both tries up (fake Claude, no real pass)
    seen_calls = []; timers = []
    def fake_cmd(j_, resume, usd=None):
        seen_calls.append((resume, usd)); first_try = resume is not None
        body = ("time.sleep(0.7); print(json.dumps({'type': 'result', 'is_error': True, 'total_cost_usd': 1.0, 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'num_turns': 2, 'session_id': 's1'})); sys.exit(1)" if first_try else
                "print(json.dumps({'type': 'result', 'is_error': False, 'total_cost_usd': 0.5, 'usage': {'input_tokens': 20, 'output_tokens': 7}, 'num_turns': 3, 'session_id': 's2'}))")
        return [sys.executable, "-c", "import sys, json, time; sys.stdin.read(); " + body]
    saved_fn = {k: getattr(SV, k) for k in ("claude_cmd", "claude_session", "claude_session_cost", "claude_save_session", "claude_limits")}
    real_timer = SV.threading.Timer
    class SpyTimer(real_timer):
        def __init__(self, interval, *a, **k): timers.append(interval); super().__init__(interval, *a, **k)
    try:
        SV.claude_cmd = fake_cmd; SV.claude_session = lambda j_: "old"; SV.claude_session_cost = lambda j_: 0.2; SV.claude_save_session = lambda *a: None; SV.claude_limits = lambda cfg: (3, 45)
        SV.threading.Timer = SpyTimer
        st5 = {"turn": "20261204-030303", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
        row5, res5 = SV.claude_pass(j3, st5, "x")
    finally:
        SV.threading.Timer = real_timer
        for k, v in saved_fn.items(): setattr(SV, k, v)
    check("F A5 the retry in a fresh conversation gets only what is left of the pass's spending cap (3 dollars minus the 0.80 the first try used)", len(seen_calls) == 2 and seen_calls[1][0] is None and abs(seen_calls[1][1] - 2.2) < 0.001, seen_calls)
    check("F A5 ...and only what is left of the pass's time: the second timer is shorter than the first, never a new 45 minutes", len(timers) == 2 and timers[0] <= 2700 and timers[1] < timers[0] - 0.4, timers)
    check("F A5 the recorded cost, tokens and turns are the sum of both tries (0.80 + 0.50, 10 + 20 in, 5 + 7 out, 2 + 3 turns)", abs(row5["cost"] - 1.3) < 0.001 and row5["in"] == 30 and row5["out"] == 12 and row5["num_turns"] == 5 and not row5["is_error"], row5)
    for ext in (".jsonl", ".err.txt"):
        try: os.remove(os.path.join(d3, "claude", "turns", st5["turn"] + ext))
        except OSError: pass

    # I A1: a first try that ends with no result (cost unknown) is not retried; a retry that cannot start does not count the first try twice
    seen_i = []
    def fake_cmd_i(j_, resume, usd=None):
        seen_i.append((resume, usd))
        if mode_i[0] == "noresult": return [sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(3)"]
        if mode_i[0] == "errnocost":   # recheck: an error result that reports no cost at all
            return [sys.executable, "-c", "import sys, json; sys.stdin.read(); print(json.dumps({'type': 'result', 'is_error': True, 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'num_turns': 2, 'session_id': 's1'})); sys.exit(1)"]
        if mode_i[0] == "errbadcost":   # recheck: an error result whose cost is not a real number of 0 or more
            return [sys.executable, "-c", "import sys, json; sys.stdin.read(); print(json.dumps({'type': 'result', 'is_error': True, 'total_cost_usd': -1, 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'num_turns': 2, 'session_id': 's1'})); sys.exit(1)"]
        if mode_i[0] in ("firststopped", "firstdeadline"):   # recheck: the first try itself is stopped (or runs out of time) before any result
            (sti6 if mode_i[0] == "firststopped" else sti7)["stopped" if mode_i[0] == "firststopped" else "deadline"] = True
            return [sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(3)"]
        if resume is None and mode_i[0] == "retrynoresult": return [sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(3)"]
        if resume is None and mode_i[0] in ("retrystopped", "retrydeadline"):   # K B2: the retry was started, then stopped (or ran out of time) before any result
            (sti4 if mode_i[0] == "retrystopped" else sti5)["stopped" if mode_i[0] == "retrystopped" else "deadline"] = True
            return [sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(3)"]
        if resume is None and mode_i[0] == "retryok":   # recheck 2: the retry is a real process that would answer; the check breaks its output pipe
            return [sys.executable, "-c", "import sys, json; sys.stdin.read(); print(json.dumps({'type': 'result', 'is_error': False, 'total_cost_usd': 0.5, 'usage': {'input_tokens': 20, 'output_tokens': 7}, 'num_turns': 3, 'session_id': 's2'}))"]
        if resume is None: raise OSError("cannot start")
        return [sys.executable, "-c", "import sys, json; sys.stdin.read(); print(json.dumps({'type': 'result', 'is_error': True, 'total_cost_usd': 1.0, 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'num_turns': 2, 'session_id': 's1'})); sys.exit(1)"]
    mode_i = ["noresult"]
    sti4 = {"turn": "20261204-040407", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
    sti5 = {"turn": "20261204-040408", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
    sti6 = {"turn": "20261204-040409", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
    sti7 = {"turn": "20261204-040410", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
    sti8 = {"turn": "20261204-040411", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
    sti9 = {"turn": "20261204-040412", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
    try:
        SV.claude_cmd = fake_cmd_i; SV.claude_session = lambda j_: "old"; SV.claude_session_cost = lambda j_: 0.2; SV.claude_save_session = lambda *a: None; SV.claude_limits = lambda cfg: (3, 45)
        sti = {"turn": "20261204-040404", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
        rowi, resi = SV.claude_pass(j3, sti, "x")
        tfi = open(os.path.join(d3, "claude", "turns", sti["turn"] + ".jsonl"), encoding="utf-8").read()
        check("I A1 a first try with no result is not retried automatically (one launch only)", len(seen_i) == 1 and "gaiatree_retry" not in tfi, seen_i)
        check("I A1 ...the pass says its cost could not be read, in plain words", "could not be read" in tfi and rowi.get("cost_unknown") is True and rowi["is_error"] is True, (rowi, tfi[-300:]))
        mode_i[0] = "badretry"; del seen_i[:]
        sti2 = {"turn": "20261204-040405", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
        rowi2, resi2 = SV.claude_pass(j3, sti2, "x")
        check("I A1 a retry that fails to launch counts the first try once (1.0 - 0.2 base = 0.80, not 1.60)", len(seen_i) == 2 and abs(rowi2["cost"] - 0.8) < 0.001 and rowi2["in"] == 10 and rowi2["is_error"], (seen_i, rowi2))
        mode_i[0] = "retrynoresult"; del seen_i[:]
        sti3 = {"turn": "20261204-040406", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
        rowi3, resi3 = SV.claude_pass(j3, sti3, "x")
        tfi3 = open(os.path.join(d3, "claude", "turns", sti3["turn"] + ".jsonl"), encoding="utf-8").read()
        check("J 6 a retry that itself ends with no result: the row keeps the first try's known cost (0.80) and says the total could not be read", len(seen_i) == 2 and rowi3.get("cost_unknown") is True and rowi3["is_error"] is True and abs(rowi3["cost"] - 0.8) < 0.001 and "could not be read" in tfi3, (seen_i, rowi3))
        check("J 6 ...a retry that cannot even start still does not say cost_unknown (nothing ran)", rowi2.get("cost_unknown") is None, rowi2)
        mode_i[0] = "retrystopped"; del seen_i[:]
        rowi4, resi4 = SV.claude_pass(j3, sti4, "x")
        check("K B2 a retry that was started and then stopped without a result keeps the first try's cost (0.80) and says cost_unknown", len(seen_i) == 2 and rowi4.get("stopped") is True and rowi4.get("cost_unknown") is True and abs(rowi4["cost"] - 0.8) < 0.001, (seen_i, rowi4))
        mode_i[0] = "retrydeadline"; del seen_i[:]
        rowi5, resi5 = SV.claude_pass(j3, sti5, "x")
        check("K B2 a retry that reached the pass's time limit without a result keeps the first try's cost (0.80) and says cost_unknown", len(seen_i) == 2 and rowi5.get("deadline") is True and rowi5.get("cost_unknown") is True and abs(rowi5["cost"] - 0.8) < 0.001, (seen_i, rowi5))
        mode_i[0] = "errnocost"; del seen_i[:]
        rowi8, resi8 = SV.claude_pass(j3, sti8, "x")
        tfi8 = open(os.path.join(d3, "claude", "turns", sti8["turn"] + ".jsonl"), encoding="utf-8").read()
        check("recheck: an error result with no cost is not retried (one launch, no fresh allowance) and the row says cost_unknown", len(seen_i) == 1 and "gaiatree_retry" not in tfi8 and rowi8.get("cost_unknown") is True and rowi8["is_error"] is True and "without a cost" in tfi8, (seen_i, rowi8))
        mode_i[0] = "errbadcost"; del seen_i[:]
        rowi9, resi9 = SV.claude_pass(j3, sti9, "x")
        check("recheck: an error result whose cost is below zero is treated the same (one launch, cost_unknown, cost recorded as 0)", len(seen_i) == 1 and rowi9.get("cost_unknown") is True and rowi9["cost"] == 0, (seen_i, rowi9))
        mode_i[0] = "firststopped"; del seen_i[:]
        rowi6, resi6 = SV.claude_pass(j3, sti6, "x")
        check("recheck: a first try that is stopped before any result says cost_unknown and is not retried", len(seen_i) == 1 and rowi6.get("stopped") is True and rowi6.get("cost_unknown") is True, (seen_i, rowi6))
        mode_i[0] = "firstdeadline"; del seen_i[:]
        rowi7, resi7 = SV.claude_pass(j3, sti7, "x")
        check("recheck: a first try that runs out of time before any result says cost_unknown and is not retried", len(seen_i) == 1 and rowi7.get("deadline") is True and rowi7.get("cost_unknown") is True, (seen_i, rowi7))
        class BrokenRead:   # recheck 2: the output pipe fails after the process started and reported some usage
            def __iter__(self):
                yield b'{"type":"assistant","message":{"usage":{"input_tokens":1000}}}\n'
                raise OSError("made-up pipe read failure")
        real_spawn = SV.spawn; broken_at = [0]; spawned = [0]
        def spawn_broken(cmd, **kw):
            pr = real_spawn(cmd, **kw); spawned[0] += 1
            if spawned[0] == broken_at[0]: pr.stdout = BrokenRead()
            return pr
        try:
            SV.spawn = spawn_broken
            mode_i[0] = "retryok"; del seen_i[:]; spawned[0] = 0; broken_at[0] = 1
            stiA = {"turn": "20261204-040413", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
            rowiA, resiA = SV.claude_pass(j3, stiA, "x")
            check("recheck 2: a first try whose output cannot be read after it started says cost_unknown and is not retried", len(seen_i) == 1 and rowiA.get("cost_unknown") is True and rowiA["is_error"] is True, (seen_i, rowiA))
            del seen_i[:]; spawned[0] = 0; broken_at[0] = 2
            stiB = {"turn": "20261204-040414", "proc": None, "working": True, "stopped": False, "message": "x", "role": "build"}
            rowiB, resiB = SV.claude_pass(j3, stiB, "x")
            check("recheck 2: a retry whose output cannot be read keeps the first try's cost (0.80) and says cost_unknown", len(seen_i) == 2 and rowiB.get("cost_unknown") is True and abs(rowiB["cost"] - 0.8) < 0.001, (seen_i, rowiB))
        finally:
            SV.spawn = real_spawn
            for t_ in ("20261204-040413", "20261204-040414"):
                for ext in (".jsonl", ".err.txt"):
                    try: os.remove(os.path.join(d3, "claude", "turns", t_ + ext))
                    except OSError: pass
        check("recheck: known_cost reads only a real number of 0 or more", SV.known_cost({"total_cost_usd": 0}) == 0 and SV.known_cost({"total_cost_usd": 1.5}) == 1.5 and all(SV.known_cost(x) is None for x in (None, {}, {"total_cost_usd": None}, {"total_cost_usd": "2"}, {"total_cost_usd": True}, {"total_cost_usd": -0.1}, {"total_cost_usd": float("nan")}, {"total_cost_usd": float("inf")})))
    finally:
        for k, v in saved_fn.items(): setattr(SV, k, v)
    for t_ in (sti["turn"], sti2["turn"], sti3["turn"], sti4["turn"], sti5["turn"], sti6["turn"], sti7["turn"], sti8["turn"], sti9["turn"]):
        for ext in (".jsonl", ".err.txt"):
            try: os.remove(os.path.join(d3, "claude", "turns", t_ + ext))
            except OSError: pass

    import io
    ef = os.path.join(d3, "claude", "pump.err.txt")
    with open(ef, "w", encoding="utf-8") as fh: SV.pump_limited(io.BytesIO(b"e" * (SV.ERR_CAP * 3)), fh)
    check("F B Claude's error output is kept only up to its cap (the rest is read and dropped so the child never waits)", os.path.getsize(ef) == SV.ERR_CAP, os.path.getsize(ef))
    check("F B an error file is read from its end only (never the whole file into the answer)", len(SV.tail_text(ef, 100)) == 100 and SV.tail_text(os.path.join(d3, "nothing.txt")) == "", "")
    os.remove(ef)

    # ------------------------------------------------------------ item 10-ish: bounded logs
    for i in range(SV.KEEP_RUNS + 6):
        rd = os.path.join(d3, "runs", "20260101-%06d" % i); os.makedirs(rd); open(os.path.join(rd, "meta.json"), "w").write("{}")
    SV.new_run(j3, {"kind": "run", "start": "x"})
    check("9 old runs are trimmed to the limit", len(SV.list_run_ids(j3)) <= SV.KEEP_RUNS + 1, len(SV.list_run_ids(j3)))
    td3 = os.path.join(d3, "claude", "turns"); os.makedirs(td3, exist_ok=True)
    for i in range(SV.KEEP_TURNS + 10): open(os.path.join(td3, "20260101-%06d.jsonl" % i), "w").write("{}")
    SV.prune_turns(j3, "turns"); check("9 old Claude turn files are trimmed", len(os.listdir(td3)) == SV.KEEP_TURNS, len(os.listdir(td3)))
    for i in range(SV.KEEP_PASSES * 2): SV.log_pass_row(j3, {"i": i, "t": "x"})
    n = len(open(os.path.join(d3, "claude", "passes.jsonl")).read().splitlines())
    check("9 passes.jsonl is bounded and keeps the newest rows", n <= SV.KEEP_PASSES * 1.5 + 1 and json.loads(open(os.path.join(d3, "claude", "passes.jsonl")).read().splitlines()[-1])["i"] == SV.KEEP_PASSES * 2 - 1, n)

    # ------------------------------------------------------------ engine wiring: gate occurrence (1), grants (4), once (5), fill, notes
    jg = make_job(); created.append(jg)
    GATE = {"title": "zz-gate", "start": "g", "blocks": [{"id": "g", "label": "Okay to go on?", "type": "gate", "say": "Shall I go on?", "next": [{"to": "@end", "answer": "yes", "button": "Yes"}, {"to": "@end", "answer": "no", "button": "No"}], "x": 10, "y": 10}]}
    s, r = put_tree(jg, GATE); check("E set up a one-gate job", s == 200, r)
    s, r = api("POST", jp(jg, "run"), {"request": "go"}); rid = r["run"]
    def wait_run(rid, want, tmo=40):
        t0 = time.time()
        while time.time() - t0 < tmo:
            s, v = api("GET", jp(jg, "run/" + rid))
            if v and v["status"] in want and not v["alive"]: return v
            time.sleep(0.4)
        return v
    v = wait_run(rid, ("waiting",)); check("E1 the run waits at the gate and the view carries its stop number", v["status"] == "waiting" and v["waiting"]["occurrence"] is not None, v.get("waiting"))
    occ = v["waiting"]["occurrence"]; check("E1 the run is pinned (its own rev folder)", v.get("pinned") is True, v.get("pinned"))
    s, rt = api("GET", jp(jg, "run/%s/tree" % rid)); check("E2 the run's own tree is served at run/<id>/tree", s == 200 and rt["blocks"][0]["id"] == "g", s)
    s, r = api("POST", jp(jg, "answer"), {"run": rid, "answer": "yes", "occurrence": occ + 7}); check("E1 an answer is sent with --gate-occurrence", s == 200, (s, r))
    v = wait_run(rid, ("waiting",)); check("E1 a refused answer leaves the run waiting and the view says it was refused", v["status"] == "waiting" and v["waiting"]["refused"], v["waiting"])
    check("E1 the original stop text and buttons are still there after a refusal", v["waiting"]["say"] == "Shall I go on?" and len(v["waiting"]["buttons"]) == 2, v["waiting"])
    s, r = api("POST", jp(jg, "answer"), {"run": rid, "answer": "yes"})
    check("E1 (A3) an answer with no stop number is refused by the server (400) and the run keeps waiting", s == 400 and "stop" in str(r), (s, r))
    s, r = api("POST", jp(jg, "answer"), {"run": rid, "answer": "yes", "occurrence": occ}); v = wait_run(rid, ("finished",))
    check("E1 an answer for the right stop (taken from the view) goes through", v["status"] == "finished", v["status"])
    # editing the job while a run waits is allowed, and the run keeps its copy
    s, r = api("POST", jp(jg, "run"), {"request": "again"}); rid2 = r["run"]; v = wait_run(rid2, ("waiting",))
    s, r = put_tree(jg, dict(GATE, title="zz-gate-edited")); check("E2 editing a job while its run waits at a stop is allowed", s == 200, (s, r))
    s, rt = api("GET", jp(jg, "run/%s/tree" % rid2)); check("E2 the waiting run still shows the title it started with", rt.get("title") == "zz-gate", rt.get("title"))
    api("POST", jp(jg, "stop"), {"run": rid2})
    # grants
    s, r = api("POST", jp(jg, "grants"), {"allow": {"write": [], "programs": [], "network": True}, "confirm": "wrong name"}); check("E4 changing grants needs the job's name typed back", s == 400, (s, r))
    s, r = api("POST", jp(jg, "grants"), {"allow": {"network": True}, "confirm": "zz-gate-edited"}, {"X-GaiaTree-Client": "claude-tools"}); check("E4 the Claude tools cannot change grants (403)", s == 403, (s, r))
    s, r = api("POST", jp(jg, "set"), {"allow": {"network": True}}); check("E4 the /set route refuses an allow key", s == 403, (s, r))
    s, r = api("POST", jp(jg, "set"), {"allow": {"network": True}}, {"X-GaiaTree-Client": "claude-tools"}); check("E4 /set refuses allow from the Claude tools too", s == 403, (s, r))
    try: CT.ARGS = types.SimpleNamespace(job=jg, port=PORT, role="build"); CT.set_job({"allow": {"network": True}}); ok = False
    except CT.Fail: ok = True
    check("E4 the MCP set_job tool refuses an allow key", ok, "")
    s, r = api("POST", jp(jg, "grants"), {"allow": {"write": ["relative/dir"], "programs": [], "network": False}, "confirm": "zz-gate-edited"}); check("E4 a write grant must be a full local path", s == 400, (s, r))
    s, r = api("POST", jp(jg, "grants"), {"allow": {"write": [outside], "programs": ["git"], "network": True}, "confirm": "zz-gate-edited"}); check("E4 the page can set grants", s == 200 and r["allow"]["network"] is True, (s, r))
    s, inf = api("GET", jp(jg, "info")); check("E4 info shows the three grants", inf["allow"]["programs"] == ["git"] and inf["allow"]["write"] == [outside], inf.get("allow"))
    s, r = api("PUT", jp(jg, "tree"), dict(GATE, rev=api("GET", jp(jg, "tree"))[1]["rev"]))
    check("E4 saving cards leaves the grants alone", json.load(open(os.path.join(JOBS, jg, "job.json")))["allow"]["network"] is True, "")
    shutil.copy(HOOK, HOOK + ".keep") if False else None
    # once
    TOOLS = "def put_it(slots):" + chr(10) + "    return ('ok', {})" + chr(10)
    open(os.path.join(JOBS, jg, "tools.py"), "w").write(TOOLS)
    def tool_tree(once, wires):
        return {"title": "zz-once", "start": "t", "blocks": [{"id": "t", "label": "Put it", "type": "tool", "tool": {"name": "put_it", "does": ""}, "once": once, "next": wires, "x": 1, "y": 1}]}
    def check_of(T):
        s, r = put_tree(jg, T); s, c = api("GET", jp(jg, "check")); return c
    c = check_of(tool_tree("sometimes", [{"to": "@end", "when": "ok"}])); check("E5 check_tree rejects a once value that is not run or job", any("once" in p and "sometimes" in p for p in c["problems"]), c["problems"])
    c = check_of(tool_tree("run", [{"to": "@end", "when": "ok"}])); check("E5 check_tree says a once card needs done_by_user or anything else", any("done_by_user" in p for p in c["problems"]), c["problems"])
    c = check_of(tool_tree("job", [{"to": "@end", "when": "ok"}, {"to": "@end", "when": "done_by_user"}])); check("E5 a once card with a done_by_user wire passes that check", not any("done_by_user" in p for p in c["problems"]), c["problems"])
    c = check_of(tool_tree("run", [{"to": "@end", "when": "ok"}, {"to": "@end", "when": "anything else"}])); check("E5 an anything-else wire is enough too", not any("done_by_user" in p for p in c["problems"]), c["problems"])
    c = check_of(tool_tree("", [{"to": "@end", "when": "ok"}])); check("E5 a card with no once is untouched", not any("once" in p for p in c["problems"]), c["problems"])
    # fill note
    FILL = {"title": "zz-fill", "start": "w1", "blocks": [dict(writer(), slots=[{"name": "Who", "who": "you", "send": True, "cap": 40}, {"name": "Fixed", "who": "fixed", "value": "abc", "send": True, "cap": 40}])]}
    FILL["blocks"][0]["id"] = "w1"; c = check_of(FILL); check("F check_tree lists a card that will ask you to fill slots as a note, not a problem", any("will stop and ask you to fill in: Who" in n for n in c["notes"]) and not any("fill" in p for p in c["problems"]), c)
    check("G a slot asked of the user with no ask is a warning that says to add the question", any("has no ask" in w and "Who" in w for w in c["warnings"]), c["warnings"])
    FILL["blocks"][0]["slots"][0]["ask"] = "Who is it for?"; c = check_of(FILL); check("G with an ask there is no such warning", not any("has no ask" in w for w in c["warnings"]), c["warnings"])
    FILL["blocks"][0]["slots"][0]["ask"] = 5; c = check_of(FILL); check("G an ask that is not text is a problem", any("ask that is not text" in p for p in c["problems"]), c["problems"])
    FILL["blocks"][0]["slots"][0]["ask"] = "Who is it for?"; s0 = FILL["blocks"][0]["slots"][0]; who0 = s0.get("who")
    for val, good in ((True, True), (False, True), ("yes", False), (1, False)):
        s0["optional"] = val; c = check_of(FILL)
        check("I B1 check_tree: optional %s on a slot the user fills in is %s" % (json.dumps(val), "accepted" if good else "a problem"), (not any("optional" in p for p in c["problems"])) == good, c["problems"])
    s0["optional"] = True; s0["who"] = "fixed"; s0["value"] = "x"; c = check_of(FILL)
    check("I B1 check_tree: optional on a slot that is not the user's (fixed) is a problem that says so", any("only a slot the user fills in" in p and "Who" in p for p in c["problems"]), c["problems"])
    s0.pop("optional", None); s0.pop("value", None); s0["who"] = who0; s0.pop("ask", None); c = check_of(FILL)
    import treeutil as TUG
    NLG = chr(10); two = NLG.join(["KEEP = 1", "KEEP = 2", "def f(slots):", "    x = 1", "    x = 2", "    return ('ok', {})", "def f(slots): return ('ok', {})", ""])
    check("G repeated_names finds a function and a plain name defined twice at the top level, and nothing inside a function", TUG.repeated_names(two) == [("KEEP", [1, 2]), ("f", [3, 7])], TUG.repeated_names(two))
    rg = TUG.check_tree({"title": "t", "start": "a", "blocks": [{"id": "a", "label": "A", "tool": {"name": "f"}, "slots": [], "next": [{"to": "@end", "when": "ok"}]}]}, two, 4096, 0, set())
    check("G check_tree reports a name defined twice in tools.py as a problem", any("more than once" in p and "KEEP" in p for p in rg["problems"]) and any("more than once" in p and " f " in p for p in rg["problems"]), rg["problems"])
    check("G a tools file with every name defined once has no such problem", not any("more than once" in p for p in TUG.check_tree({"title": "t", "start": "a", "blocks": [{"id": "a", "label": "A", "tool": {"name": "f"}, "slots": [], "next": [{"to": "@end", "when": "ok"}]}]}, NLG.join(["K = 1", "def f(slots): return ('ok', {})", ""]), 4096, 0, set())["problems"]))
    DUP = {"title": "zz-dup", "start": "s", "blocks": [{"id": "s", "label": "Sort", "type": "pick", "playbook": "x", "rules": ["r"], "instruction": "pick", "answer": "letter", "slots": [{"name": "A", "who": "fixed", "value": ""}],
                                                           "next": [{"to": "a", "when": "one"}, {"to": "b", "when": "two"}]}, {"id": "a", "label": "Same name", "kind": "path", "next": [{"to": "@end"}]}, {"id": "b", "label": "Same name", "kind": "path", "next": [{"to": "@end"}]}]}
    c = check_of(DUP); check("8 check_tree flags two destinations with one name and a fixed slot with no text", any("cannot be told apart" in p for p in c["problems"]) and any("no text" in p for p in c["problems"]), c["problems"])
    # fill answer / values contract at the API
    s, r = api("POST", jp(jg, "run"), {"request": "x", "values": ["not an object"]}); check("F the run route refuses values that are not an object", s == 400, (s, r))
    s, r = api("POST", jp(jg, "set"), {"title": "ok-title"}); check("F /set still sets a title", s == 200, (s, r))
    # notes in the run view
    rd = os.path.join(JOBS, jg, "runs", "20261204-030303"); os.makedirs(rd, exist_ok=True); TK.write_json(os.path.join(rd, "meta.json"), {"id": "20261204-030303", "kind": "run", "start": "t"})
    open(os.path.join(rd, "runner.log"), "w").write("GRANTS: write only in X | programs: none | network: no" + chr(10) + "blocked: tried to use the network without a grant: example.org" + chr(10) + "plain line" + chr(10))
    open(os.path.join(rd, "events.jsonl"), "w").write(json.dumps({"t": "2026-12-04T03:03:03", "card": "t", "label": "T", "kind": "stop", "result": "stopped", "note": "x"}) + chr(10))
    s, v = api("GET", jp(jg, "run/20261204-030303")); check("E6 GRANTS: and blocked: lines come with the run view", any(n.startswith("GRANTS:") for n in v["notes"]) and any(n.startswith("blocked:") for n in v["notes"]) and "plain line" not in v["notes"], v.get("notes"))

    # ------------------------------------------------------------ hardening pass D
    # A3: the old page is gone
    s, _, _, _ = raw("GET", "/v1", headers={"X-GaiaTree-Token": TOKEN}); s2, _, _, _ = raw("GET", "/run.html", headers={"X-GaiaTree-Token": TOKEN})
    check("D A3 the old page routes /v1 and /run.html are gone (404) and run.html is not shipped", s == 404 and s2 == 404 and not os.path.exists(os.path.join(DASH, "run.html")), (s, s2))
    # A3: check_tree warns about a one-time tool with no stop before it, and is quiet with one
    import treeutil as TU
    tools_src = "def act(slots):" + chr(10) + "    return 'ok', {}" + chr(10)
    def tcard(i, nxt, once=None, slots=None):
        c = {"id": i, "label": i, "type": "tool", "tool": {"name": "act"}, "slots": slots or [], "next": nxt}
        if once: c["once"] = once
        return c
    G_ = {"id": "g", "label": "g", "type": "gate", "say": "ok?", "slots": [], "next": [{"to": "a", "answer": "yes", "button": "Yes"}, {"to": "@end", "answer": "no"}]}
    t_nogate = {"title": "t", "start": "a", "blocks": [tcard("a", [{"to": "@end", "when": "ok"}, {"to": "@end", "when": "done_by_user"}], once="run")]}
    t_gate = {"title": "t", "start": "g", "blocks": [G_, tcard("a", [{"to": "@end", "when": "ok"}, {"to": "@end", "when": "done_by_user"}], once="run")]}
    r1 = TU.check_tree(t_nogate, tools_src, 4096, 0, set()); r2 = TU.check_tree(t_gate, tools_src, 4096, 0, set())
    check("D A3 check_tree warns 'acts once with no stop before it' when no gate is upstream", any("acts once" in w and "no stop before it" in w for w in r1["warnings"]), r1["warnings"])
    check("D A3 ...and does not when every route passes a gate", not any("no stop before it" in w for w in r2["warnings"]), r2["warnings"])
    # A1: slot marking
    tp = lambda slots: {"title": "t", "start": "a", "blocks": [tcard("a", [{"to": "@end", "when": "ok"}], slots=slots)]}
    rr = TU.check_tree(tp([{"name": "Input", "who": "fixed", "value": "Data Files" + BS + "report.csv"}]), tools_src, 4096, 0, set())
    check("D A1 check_tree warns when a fixed slot holds a path and is not marked path", any("looks like a place on disk" in w for w in rr["warnings"]), rr["warnings"])
    rr = TU.check_tree(tp([{"name": "Input", "who": "fixed", "value": "Data Files" + BS + "report.csv", "path": True}]), tools_src, 4096, 0, set())
    check("D A1 ...and is quiet when the slot is marked path: true", not any("looks like a place on disk" in w for w in rr["warnings"]), rr["warnings"])
    rr = TU.check_tree(tp([{"name": "Work folder", "who": "fixed", "value": ".claude"}]), tools_src, 4096, 0, set())
    check("D A1 check_tree reports a Work folder that names a control folder", any("keeps for itself" in p for p in rr["problems"]), rr["problems"])
    t_in = {"title": "t", "start": "in", "blocks": [{"id": "in", "label": "Req", "kind": "input", "value": "hi", "next": [{"to": "a"}]}, tcard("a", [{"to": "@end", "when": "ok"}], slots=[{"name": "Msg", "who": "you", "from": "in"}])]}
    rr = TU.check_tree(t_in, tools_src, 4096, 0, set()); t_in["blocks"][1]["slots"][0]["who"] = "tool"; rr2 = TU.check_tree(t_in, tools_src, 4096, 0, set())
    check("F A3 check_tree accepts a you slot fed by an input card with no gives (the runner hands it the request); another kind of slot from it still needs gives",
          not any("hands no values on" in p for p in rr["problems"]) and any("hands no values on" in p for p in rr2["problems"]), (rr["problems"], rr2["problems"]))
    import samplekit as SK3
    dsk = tempfile.mkdtemp(prefix="gt_skcase_"); SK3.save_sample(dsk, "ReadFile", "a.csv", text="x")
    try: pth, rel = SK3.resolve(dsk, "ReadFile", "a.csv"); okr = os.path.isfile(pth)
    except SK3.SampleError as ex: okr = str(ex)
    shutil.rmtree(dsk, ignore_errors=True)
    check("F A3 a sample of a card whose id has capital letters resolves (both sides are normalized the same way)", okr is True, okr)
    T4 = {"title": "t", "start": "in", "blocks": [{"id": "in", "label": "Req", "kind": "input", "value": "hi", "cap": 50, "next": [{"to": "w"}]}, {"id": "w", "label": "W", "type": "write", "instruction": "Write.", "answer": "x", "maxWords": 5, "slots": [{"name": "Tone", "who": "fixed", "value": "kind", "send": True}, {"name": "Extra", "who": "you", "send": True}], "next": [{"to": "@end"}]}]}
    h4 = TK.targets(T4, {"tests": []})[0]["interface_hash"]
    mk4 = lambda f: {"tests": [dict({"card": "w", "hash": h4, "request": "same", "values": {"Extra": "e"}, "expect": {"max_words": 3}}, **f(n)) for n in range(8)]}
    n_same = TK.targets(T4, mk4(lambda n: {"expect": {"max_words": n + 1}}))[0]["tests_now"]
    n_fixed = TK.targets(T4, mk4(lambda n: {"values": {"Extra": "e", "Tone": "v%d" % n}}))[0]["tests_now"]
    n_diff = TK.targets(T4, mk4(lambda n: {"request": "r%d" % n}))[0]["tests_now"]
    n_slot = TK.targets(T4, mk4(lambda n: {"values": {"Extra": "e%d" % n}}))[0]["tests_now"]
    check("F A4 eight tests with one input and eight different expectations count as one; so do ones that differ only in an overridden fixed slot", n_same == 1 and n_fixed == 1, (n_same, n_fixed))
    check("F A4 tests with different requests, or different values of a slot the card uses, each count", n_diff == 8 and n_slot == 8, (n_diff, n_slot))
    infos4 = {"w": dict(TK.targets(T4, {"tests": []})[0])}
    _, _, er4 = TK.validate(infos4, [{"card": "w", "name": "t%d" % n, "request": "same", "values": {"Extra": "e"}, "expect": {"max_words": n + 1}} for n in range(8)], [], T4)
    check("F A4 saving eight tests with one input is refused with a plain message", any("only 1 test" in e for e in er4), er4)
    check("D A1 a path-marked slot is a path slot; path false is not; 'Data Files\\report.csv' in a slot named Input is caught by the fallback guess",
          TK.is_path_slot({"name": "x", "who": "fixed", "value": "v", "path": True}) and not TK.is_path_slot({"name": "file", "who": "fixed", "value": "v", "path": False}) and TK.is_path_slot({"name": "Input", "who": "fixed", "value": "Data Files" + BS + "report.csv"}), "")
    sc = [{"name": "Input", "who": "fixed", "value": "opaque", "path": True}]
    rs = TK.resolve_slots(tcard("a", [], slots=sc), {"slots": {}}, None, os.path.join(tempfile.gettempdir(), "sbx"))
    check("D A1 a slot marked path: true is replaced by a path that does not exist, whatever it holds", rs["Input"].endswith("missing") or "_nothing_here" in rs["Input"], rs)
    s, r = api("POST", jp(jid, "cards/save"), {"cards": [{"id": "pp", "label": "p", "type": "tool", "tool": {"name": "x"}, "slots": [{"name": "Input", "who": "fixed", "value": "x", "path": "yes"}], "next": []}]})
    check("D A1 save_cards refuses a slot whose path is not true or false", s == 400 and "path" in str(r), (s, r))
    s, r = api("POST", jp(jid, "cards/save"), {"cards": [{"id": "pq", "label": "p", "type": "tool", "tool": {"name": "x"}, "slots": [{"name": "Input", "who": "fixed", "value": "x", "path": True}], "next": []}]})
    check("D A1 save_cards accepts a slot marked path: true", s == 200, (s, r))
    api("POST", jp(jid, "cards/save"), {"cards": []}); put_tree(jid, TREE)
    # A5: one validity decision
    put_tests(8); put_results(["pass"] * 8); v = validity(); check("D A5 (baseline) eight current passing results: validated", v["state"] == "validated", v)
    dup = mk_tests(8)
    for t in dup: t.update(request="same", values={"Message": "same"})
    TK.write_json(os.path.join(td, "tests.json"), {"tests": dup, "unsure": []}); put_results(["pass"] * 8); v = validity()
    check("D A5 eight copies of one test count once: not validated, fewer than 8", v["state"] == "not_validated" and "fewer than 8" in v["label"], v)
    put_tests(8); put_results(["pass"] * 8)
    TK.write_json(os.path.join(td, "tests.json"), {"tests": mk_tests(8), "unsure": [{"card": "w1", "reason": "could not decide what a polite line is"}]}); v = validity()
    check("D A5 an open unsure note blocks validated", v["state"] == "not_validated" and "could not decide" in v["label"] + json.dumps(v["reasons"]), v)
    TK.write_json(os.path.join(td, "tests.json"), {"tests": mk_tests(8), "unsure": []}); v = validity()
    check("D A5 ...and clearing it validates again", v["state"] == "validated", v)
    s, cur = api("GET", jp(jid, "tree")); B = [dict(b) for b in cur["blocks"]] + [{"id": "w2", "label": "Second writer", "type": "write", "next": [{"to": "@end"}], "slots": []}]
    put_tree(jid, dict(TREE, blocks=[B[0], B[1], B[2]])); v = validity()
    check("D A5 an unwritten model card makes it not validated (the tested subset is not the job)", v["state"] == "not_validated" and "not written" in v["label"], v)
    put_tree(jid, TREE)
    cfg0 = {"model": "m", "host": "http://127.0.0.1:1", "window": 4096}
    check("D A5 results are fingerprinted with host, runtime, model, window, options, request and the retry count",
          all(TK.model_text(dict(cfg0, **{k: x})) != TK.model_text(cfg0) for k, x in (("host", "http://127.0.0.1:2"), ("runtime", "openai"), ("model", "n"), ("window", 8192), ("options", {"num_gpu": 0}), ("request", {"a": 1}), ("tries", 5))), "")
    check("F B tries 0 and tries 1 are the same one try for the engine and for the fingerprint; 0 differs from the default of 3; a missing value is the default",
          TK.model_text(dict(cfg0, tries=0)) == TK.model_text(dict(cfg0, tries=1)) and TK.model_text(dict(cfg0, tries=0)) != TK.model_text(cfg0) and TK.model_text(cfg0) == TK.model_text(dict(cfg0, tries=3)), "")
    check("D A5 the validity route includes the structure check (a card with a wire to nowhere is a problem the decision names)",
          (lambda: (put_tree(jid, dict(TREE, blocks=[INPUT, dict(writer(), next=[{"to": "nowhere"}])])), validity())[1])()["state"] == "not_validated", "")
    put_tree(jid, TREE)
    # A6: the limits
    import server as SV2
    check("D A6 claude_limits: a missing, zero or unreadable cap gets the defaults 3 dollars and 45 minutes, a valid one is kept",
          SV2.claude_limits({}) == (3, 45) and SV2.claude_limits({"claude_max_usd": 0, "claude_max_minutes": "x"}) == (3, 45) and SV2.claude_limits({"claude_max_usd": 1.5, "claude_max_minutes": 10}) == (1.5, 10), SV2.claude_limits({}))
    s, rd_ = api("GET", "/api/ready"); check("D A6 the readiness panel carries both limits", s == 200 and rd_.get("claude_max_usd") and rd_.get("claude_max_minutes"), rd_)
    # A8: the test writer's own token works only on its routes; its config is outside the folder it may read
    class Fk:
        def __init__(self, tok, cmd, path): self.headers = {"X-GaiaTree-Token": tok}; self.command = cmd; self.path = path
    chk = lambda tok, cmd, path: SV2.H.token_ok(Fk(tok, cmd, path))
    SV2.ARGS = types.SimpleNamespace(jobs=JOBS, tree=None, tools=None, runs=None, port=PORT)
    jo = SV2.get_job(jid); os.makedirs(os.path.join(td), exist_ok=True)
    open(os.path.join(td, "mcp.json"), "w").write("{}"); st_t = {}; SV2.claude_cmd_tests(jo, st_t); tt = st_t["test_token"]   # (changed on purpose, F B: a token is made for one pass of one job)
    check("D A8 the test writer's token is accepted for its four routes only",
          all(chk(tt, c, "/api/job/%s/" % jid + p) == "tests" for c, p in (("GET", "info"), ("GET", "tests/targets"), ("GET", "samples/read?card=a&file=b"), ("POST", "tests/save"))), "")
    check("D A8 ...and refused for run, answer, grants, tree, cards/save, tests/dispute, claude and a GET where a POST is needed",
          all(chk(tt, c, "/api/job/%s/" % jid + p) is None for c, p in (("POST", "run"), ("POST", "answer"), ("POST", "grants"), ("PUT", "tree"), ("GET", "tree"), ("POST", "cards/save"), ("POST", "tests/dispute"), ("POST", "claude"), ("GET", "tests/save"))), "")
    check("D A8 the page's token still works everywhere and a wrong token nowhere", chk(SV2.TOKEN, "POST", "/api/job/x/run") == "full" and chk("wrong", "GET", "/api/job/x/info") is None, "")
    mc = json.load(open(os.path.join(jd, "claude", "testrole", "mcp.json")))
    check("D A8 the test writer's MCP config carries its own token and lives outside tests/ (the old copies there are removed)",
          mc["mcpServers"]["gaiatree"]["env"]["GAIATREE_TOKEN"] == tt and tt != SV2.TOKEN and not os.path.exists(os.path.join(td, "mcp.json")) and not os.path.exists(os.path.join(td, "settings.json")), mc)
    check("F B the test writer's token works on its own job only (not on another job's routes)", chk(tt, "GET", "/api/job/%s/info" % jid) == "tests" and chk(tt, "GET", "/api/job/other-job/info") is None and chk(tt, "POST", "/api/job/other-job/tests/save") is None, "")
    st_u = {}; SV2.claude_cmd_tests(jo, st_u)
    check("F B every pass gets its own token", st_u["test_token"] != tt and chk(st_u["test_token"], "GET", "/api/job/%s/info" % jid) == "tests", "")
    SV2.revoke_test_pass(jo, st_t); SV2.revoke_test_pass(jo, st_u)
    check("F B when the pass ends its token stops working and its config files are removed", chk(tt, "GET", "/api/job/%s/info" % jid) is None and chk(st_u["test_token"], "POST", "/api/job/%s/tests/save" % jid) is None
          and not os.path.exists(os.path.join(jd, "claude", "testrole", "mcp.json")) and not os.path.exists(os.path.join(jd, "claude", "testrole", "settings.json")), os.listdir(os.path.join(jd, "claude", "testrole")))
    SV2.claude_cmd_tests(jo, {})   # (writes the config again for the checks below)
    # A9: the failures of the round being fixed are frozen
    put_tests(8); put_results(["fail", "fail"] + ["pass"] * 6)
    fails = [x for x in SV2.tk_view(jo)["tests"] if x["status"] == "fail"]
    check("D A9 (baseline) two failing tests are listed by read_failures", len(fails) == 2 and len(api("GET", jp(jid, "tests/failures"))[1]["failing"]) == 2, len(fails))
    msg = SV2.fix_message([dict(x) for x in fails], [])
    check("D A9 the fix-pass message carries each failing test's id", all("Test id (for dispute_test): " + x["id"] in msg for x in fails), msg[:400])
    SV2.freeze_failures(jo, fails)
    s, cur = api("GET", jp(jid, "tree")); B = [dict(b) for b in cur["blocks"]]; B[1]["instruction"] = "Write one very different line, edited mid-fix."
    put_tree(jid, dict(TREE, blocks=[B[0], B[1]])); open(os.path.join(jd, "tools.py"), "w").write("# edited mid-fix" + chr(10))
    s, fl = api("GET", jp(jid, "tests/failures"))
    check("D A9 after editing the card and tools.py mid-fix, read_failures still lists the round's failures with their ids", s == 200 and sorted(x["id"] for x in fl["failing"]) == sorted(x["id"] for x in fails) and fl.get("frozen") is True, fl)
    s, dr = api("POST", jp(jid, "tests/dispute"), {"id": fails[0]["id"], "why": "the test expects the wrong thing"})
    check("D A9 ...and dispute_test on one of those ids is accepted", s == 200 and dr.get("dispute", {}).get("status") == "open", (s, dr))
    s, fl = api("GET", jp(jid, "tests/failures")); check("D A9 the disputed one is marked disputed in the frozen list", any(x["disputed"] for x in fl["failing"]), fl)
    SV2.unfreeze_failures(jo); s, fl = api("GET", jp(jid, "tests/failures"))
    check("D A9 when the next test round starts the list is live again (stale results are not failures)", s == 200 and not fl.get("frozen") and fl["failing"] == [], fl)
    os.remove(os.path.join(td, "disputes.json")); os.remove(os.path.join(jd, "tools.py")); put_tree(jid, TREE); put_tests(8); put_results(["pass"] * 8)
    # A10: the tools server speaks UTF-8 whatever the Windows code page is
    label = "Caf\u00e9 reply \u2014 \u201cquoted\u201d"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}; env["GAIATREE_TOKEN"] = TOKEN
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "save_card", "arguments": {"card": {"id": "zz-enc", "label": label, "type": "write", "instruction": "x \u2014 y", "next": [{"to": "@end"}], "slots": []}}}}]
    data = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in msgs).encode("utf-8")
    cp = subprocess.run([sys.executable, "-I", os.path.join(DASH, "claude_tools.py"), "--job", jid, "--port", str(PORT)], input=data, capture_output=True, env=env, timeout=60)
    s, tr = api("GET", jp(jid, "tree")); got = next((b for b in tr["blocks"] if b["id"] == "zz-enc"), {})
    check("D A10 claude_tools.py (started with no encoding variables) saves non-ASCII text exactly: accent, em dash, curly quotes", got.get("label") == label and got.get("instruction") == "x \u2014 y", (got.get("label"), cp.stderr[-200:]))
    put_tree(jid, TREE)
    mcj = json.load(open(os.path.join(jd, "claude", "testrole", "mcp.json")))
    check("D A10 the MCP config sets PYTHONIOENCODING=utf-8 and PYTHONUTF8=1 beside the token", mcj["mcpServers"]["gaiatree"]["env"].get("PYTHONIOENCODING") == "utf-8" and mcj["mcpServers"]["gaiatree"]["env"].get("PYTHONUTF8") == "1", mcj)
    hk = subprocess.run([sys.executable, "-I", os.path.join(DASH, "claude_hook.py"), jd, "build"], input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": os.path.join(jd, "n\u00e9w \u2014 file.txt")}, "cwd": jd}, ensure_ascii=False).encode("utf-8"), capture_output=True, env=env, timeout=30)
    check("D A10 the hook reads its stdin as UTF-8 (a path with an accent and a dash is judged, not mis-decoded)", hk.returncode == 0, hk.stderr[-200:])
    # B: loops, locks, containment, samples
    import samplekit as SK2
    s, lp = api("POST", "/api/loops", {"name": "zz-loop", "job": jid, "schedule": {"kind": "daily", "time": "03:00"}})
    check("D B a loop for the test can be made", s == 200, (s, lp))
    lid = lp.get("id")
    rid_l = "20261204-040404"; rdl = os.path.join(JOBS, jid, "runs", rid_l); os.makedirs(rdl, exist_ok=True); TK.write_json(os.path.join(rdl, "meta.json"), {"id": rid_l, "kind": "run", "start": "in", "loop": lid})
    rid_n = "20261204-040405"; rdn = os.path.join(JOBS, jid, "runs", rid_n); os.makedirs(rdn, exist_ok=True); TK.write_json(os.path.join(rdn, "meta.json"), {"id": rid_n, "kind": "run", "start": "in"})
    s, r = api("POST", jp(jid, "stop"), {"run": rid_n, "pause_loop": True}); check("D B 'Stop and pause the loop' on a run no loop started is refused (400)", s == 400, (s, r))
    s, r = api("POST", jp(jid, "stop"), {"run": rid_l}); s2, ls = api("GET", "/api/loops")
    check("D B 'Stop this run' stops only the run: the loop stays scheduled", s == 200 and not next(x for x in ls["loops"] if x["id"] == lid)["paused"], ls)
    s, r = api("POST", jp(jid, "stop"), {"run": rid_l, "pause_loop": True}); s2, ls = api("GET", "/api/loops"); L_ = next(x for x in ls["loops"] if x["id"] == lid)
    check("D B 'Stop and pause the loop' stops the run and pauses the loop that started it", s == 200 and L_["paused"] and "stopped by you" in str(L_["pause_reason"]), L_)
    api("POST", "/api/loops/%s/delete" % lid, {})
    check("D B the page has both stop buttons for a run a loop started", "Stop this run" in page.decode("utf-8") and "Stop and pause the loop" in open(os.path.join(DASH, "index.html"), encoding="utf-8").read(), "")
    # F B: a run folder whose record is a link to somewhere else is refused on the direct GET too (the same check as every other route)
    rid_k = "20261204-050505"; rdk = os.path.join(JOBS, jid, "runs", rid_k); os.makedirs(rdk, exist_ok=True); TK.write_json(os.path.join(rdk, "meta.json"), {"id": rid_k, "kind": "run", "start": "in"})
    s_ok, _ = api("GET", jp(jid, "run/" + rid_k))
    outk = tempfile.mkdtemp(prefix="gt_runlink_"); jr = subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(rdk, "rev"), outk], capture_output=True, text=True)
    if jr.returncode == 0:
        s_bad, _ = api("GET", jp(jid, "run/" + rid_k)); s_bad2, _ = api("GET", jp(jid, "run/" + rid_k + "/tree")); os.rmdir(os.path.join(rdk, "rev"))
        check("F B GET run/<id> refuses a run folder with a linked record (404), as the other run routes do; a plain one is served", s_ok == 200 and s_bad == 404 and s_bad2 == 404, (s_ok, s_bad, s_bad2))
    else: skip("F B GET run/<id> with a linked record", "could not make a junction here: " + jr.stderr[:100])
    shutil.rmtree(outk, ignore_errors=True); shutil.rmtree(rdk, ignore_errors=True)
    SV2.ARGS = types.SimpleNamespace(jobs=JOBS, tree=None, tools=None, runs=None, port=PORT, open=False)
    try: SV2.lock_jobs_folder(); locked = False
    except SystemExit as ex: locked = "another dashboard is already using this jobs folder" in str(ex)
    check("D B a second dashboard on the same jobs folder is refused with a plain message", locked, "")
    lj = os.path.join(JOBS, "loops.json"); before = os.path.getmtime(lj) if os.path.exists(lj) else None
    cp = subprocess.run([sys.executable, os.path.join(DASH, "server.py"), "--jobs", JOBS, "--port", str(PORT), "--settings", _SETT], capture_output=True, text=True, timeout=60)
    after = os.path.getmtime(lj) if os.path.exists(lj) else None
    check("D B a dashboard that cannot bind its port exits first and changes nothing (no startup rewrite)", cp.returncode != 0 and "port %d is not free" % PORT in (cp.stdout + cp.stderr) and before == after, (cp.stdout + cp.stderr)[-200:])
    out_ = tempfile.mkdtemp(prefix="gt-cont-"); rl = os.path.join(JOBS, jid, "runs", "20261204-050505")
    subprocess.run(["cmd", "/c", "mklink", "/J", rl, out_], capture_output=True, text=True)
    check("D B a run folder that is a junction to somewhere else is not listed or opened (every component is checked)", os.path.exists(rl) and "20261204-050505" not in [x["id"] for x in api("GET", jp(jid, "runs"))[1]] and api("GET", jp(jid, "run/20261204-050505"))[0] == 404, "")
    subprocess.run(["cmd", "/c", "rmdir", rl], capture_output=True)
    sdir = os.path.join(JOBS, jid, "samples"); os.makedirs(sdir, exist_ok=True); cl = os.path.join(sdir, "linkcard")
    subprocess.run(["cmd", "/c", "mklink", "/J", cl, out_], capture_output=True, text=True)
    try: SK2.resolve(os.path.join(JOBS, jid), "linkcard", "a.txt"); refused = False
    except SK2.SampleError: refused = True
    check("D B a sample folder that is a junction to somewhere else is refused, not taken as the trusted base", refused, "")
    subprocess.run(["cmd", "/c", "rmdir", cl], capture_output=True); shutil.rmtree(out_, ignore_errors=True)
    def bad(fn, *a):
        try: fn(*a); return False
        except SK2.SampleError: return True
    check("D B building refuses characters XML cannot hold (NUL in a sheet name, U+FFFF in a paragraph) and non-finite numbers",
          bad(SK2.build_xlsx, [{"name": "a" + chr(0) + "b", "rows": [["x"]]}]) and bad(SK2.build_docx, ["ok" + chr(0xFFFF)]) and bad(SK2.build_xlsx, [{"name": "s", "rows": [[float("nan")]]}]) and bad(SK2.build_xlsx, [{"name": "s", "rows": [["x" + chr(1)]]}]), "")
    ok_x = SK2.xlsx_text(SK2.build_xlsx([{"name": "S", "rows": [["caf\u00e9", 3]]}])); check("D B an ordinary spreadsheet still builds and reads back", "caf\u00e9" in ok_x, ok_x)
    import zipfile, io as _io
    zb = _io.BytesIO()
    with zipfile.ZipFile(zb, "w", zipfile.ZIP_DEFLATED) as zz: zz.writestr("xl/workbook.xml", "<a>" + "x" * (20 * 1024 * 1024) + "</a>")
    t0 = time.time(); txt = SK2.bytes_text("bomb.xlsx", zb.getvalue())
    check("D B a hostile archive (a member that expands past the limit) is refused before it is expanded", "could not read" in txt and time.time() - t0 < 10, txt[:100])
    # A7: the page's own save, switch and request functions (node)
    nodes = shutil.which("node")
    if nodes:
        pr = subprocess.run([nodes, os.path.join(HERE, "page_check.js"), os.path.join(DASH, "index.html")], capture_output=True, text=True, timeout=60)
        try: rows = json.loads(pr.stdout)
        except Exception: rows = [["page_check.js did not run", False, (pr.stdout + pr.stderr)[-300:]]]
        for n_, ok_, d_ in rows: check("D A7 page: " + n_, ok_, d_)
    else: skip("D A7 page checks (page_check.js)", "skipped: needs Node.js (node is not installed)")

    # ------------------------------------------------------------ item 11: the page
    pg = page.decode("utf-8")
    for want in ("Check structure", "Write tests and validate with Claude", "Try this card on the local model", "Create job and ask Claude to list the steps", "What this job may do", "Advice for this approval step", "This run stopped", "nv-chat", "max-width: 900px"):
        check("11 the page has the text: " + want, want in pg, "")
    check("11 the Validate button is never hidden (always in the accessibility tree) and has a stable name", 'id="valBtn" aria-label="Write tests and validate with Claude"' in pg and "$(" + chr(34) + "valBtn" + chr(34) + ").hidden" not in pg, "")
    check("11 the page checks the job id of late answers (japi)", "function japi(" in pg and "er.stale = true" in pg, "")
    check("11 the page sends the revision with every save and reloads on 409", 'e.status === 409' in pg and "japi" in pg and "S.tree.rev = j.rev" in pg, "")
    check("11 the page shows the honest validation state", "renderValidity" in pg and 'id="valState"' in pg, "")
    check("11 the page has the readiness panel and uses /api/ready", "/api/ready" in pg and "readyNode" in pg, "")
    s, rd_ = api("GET", "/api/ready"); check("11 /api/ready tells whether Claude, the model server and the model are there", s == 200 and "claude" in rd_ and "model_server" in rd_ and "model" in rd_, rd_)
    check("11 the New loop form defaults to the open job", "var job = pre.job || S.job" in pg, "")
    check("11 the page sends the stop number with an answer and shows fill fields", "body.occurrence" in pg and "function fillBox" in pg, "")
    check("11 the page shows GRANTS: and blocked: lines", 'class: "rnote"' in pg, "")
    check("11 the tool step editor has the once field", "Run this tool step only once" in pg, "")
    ct_src = open(os.path.join(DASH, "claude_tools.py"), encoding="utf-8").read()
    check("F B the answer-room box shows 60 for a write card with no value (8 for a pick), the same as the engine uses", 'var arDef = b.type === "write" ? 60 : 8' in pg and "|| 8; ar.oninput" not in pg, "")
    check("F B the grants page no longer says the model server is always reachable to tools", "always reachable" not in pg and "model server included" in pg, "")
    check("F B the test writer's get_job does not say it can read the source folder (its hook denies it); the builder's still does", "You cannot: you see the job only through these tools" in ct_src and ct_src.count("you can read this folder and can never change it") == 1, "")
    nodes = subprocess.run(["node", "--check", "-"], input=re.search(r"<script>(.*)</script>", pg, re.S).group(1), capture_output=True, text=True) if shutil.which("node") else None
    check("11 the page script parses (node --check)", nodes is None or nodes.returncode == 0, nodes.stderr[:200] if nodes else "")

    # ------------------------------------------------------------ item 10: the release script
    # the program's own folder: no jobs, runtimes, caches or run data are shipped (the tests folder itself is left out of the scan)
    # a first start leaves two files in jobs/ (the server lock and an empty schedule list); only those are allowed, so job files and run data are still caught
    startup = {os.path.join("jobs", ".gaiatree-server.lock")}; loops_rel = os.path.join("jobs", "loops.json")
    try:
        with open(os.path.join(POC, loops_rel), encoding="utf-8") as f:
            if json.load(f) == {"loops": []}: startup.add(loops_rel)
    except (OSError, ValueError): pass
    names = [os.path.join(dp, f) for dp, dn, fs in os.walk(POC) for f in fs if os.path.relpath(dp, POC).split(os.sep)[0] not in ("tests", ".git") and os.path.relpath(os.path.join(dp, f), POC) not in startup]
    check("10 the program folder has no job files, runtimes, caches or run data except what a first start leaves", not any(("jobs" + os.sep in n) or "_runtimes" in n or "__pycache__" in n or n.endswith(".pyc") or "runs" + os.sep in n for n in names), [n for n in names if "jobs" in n][:3])
    # F A6: setup keeps non-ASCII text, and start.cmd runs a start.ps1 that reads launch.json
    ins = open(os.path.join(POC, "install.ps1"), encoding="utf-8").read(); stc = open(os.path.join(POC, "start.cmd"), encoding="utf-8").read(); stp = open(os.path.join(POC, "start.ps1"), encoding="utf-8").read()
    check("F A6 install.ps1 writes settings.json and launch.json as UTF-8 without a byte order mark, reads the old settings as UTF-8, and writes no launch.cmd", "-Encoding ascii" not in ins and ins.count("UTF8Encoding($false)") >= 2 and "ReadAllText($sf" in ins and "WriteAllText((Join-Path $here \"launch.cmd\")" not in ins, "")
    check("F A6 start.cmd runs start.ps1 when launch.json exists and falls back to the plain command when it does not", 'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"' in stc and "python dashboard" in stc and "launch.json" in stc and "launch.cmd" not in stc, stc)
    check("F A6 start.ps1 reads the python and the port from launch.json as UTF-8", "launch.json" in stp and "UTF8" in stp and "$l.python" in stp and "$l.port" in stp and "&&" not in stp, "")
    if shutil.which("powershell"):
        pr = subprocess.run(["powershell", "-NoProfile", "-Command", "$t=$null;$e=$null;$n=0;foreach($f in @('install.ps1','start.ps1')){[void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path '%s' $f),[ref]$t,[ref]$e);$n+=$e.Count};$n" % POC.replace("'", "''")], capture_output=True, text=True)
        check("F A6 install.ps1 and start.ps1 have no PowerShell parse errors", pr.stdout.strip() == "0", pr.stdout + pr.stderr)
    else: skip("F A6 PowerShell parse of install.ps1 and start.ps1", "no powershell on this computer")
    # I A2: the Python discovery reads ASCII-safe JSON, so a path with a non-ASCII character survives
    check("I A2 install.ps1 reads the Python discovery as JSON (json.dumps in Python, ConvertFrom-Json in PowerShell), not as two plain lines", "json.dumps(" in ins and "ConvertFrom-Json" in ins and "print(sys.executable)" not in ins, "")
    if shutil.which("powershell"):
        blk = re.search(r"\$py = \$null; \$pyVer = \"\".*?(?=\nif \(\$py\) \{ Good)", ins, re.S)
        ps_tmp = os.path.join(tempfile.mkdtemp(prefix="gt-ps-"), "disc.ps1")
        jtxt = json.dumps({"exe": "C:" + BS + "Users" + BS + "Jos" + chr(233) + BS + "py.exe"})   # ASCII-escaped, the way Python's json.dumps writes it
        with open(ps_tmp, "w", encoding="utf-8-sig") as fh: fh.write((blk.group(0) if blk else "") + "\nWrite-Output ('PY=' + $py)\nWrite-Output ('VER=' + $pyVer)\n$u = '" + jtxt + "' | ConvertFrom-Json\nWrite-Output ('U=' + (($u.exe.ToCharArray() | ForEach-Object { [int]$_ }) -join ','))\n")
        pr = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_tmp], capture_output=True, text=True, encoding="utf-8", errors="replace")
        ou = dict(l.split("=", 1) for l in pr.stdout.splitlines() if "=" in l)
        check("I A2 the discovery step found a real Python through the JSON route (an existing file, a 3.x version)", blk is not None and os.path.isfile(ou.get("PY", "")) and re.match(r"3\.\d+$", ou.get("VER", "")), pr.stdout + pr.stderr)
        check("I A2 an ASCII-escaped path with a non-ASCII character reads back as that character (e-acute is code 233)", "233" in ou.get("U", "").split(","), pr.stdout + pr.stderr)
        shutil.rmtree(os.path.dirname(ps_tmp), ignore_errors=True)
    else: skip("I A2 PowerShell discovery of Python", "no powershell on this computer")
    # I C: monotonic deadlines, a non-zero exit from -NoStart when not ready
    rsrc = open(os.path.join(POC, "runner.py"), encoding="utf-8").read(); ssrc = open(os.path.join(DASH, "server.py"), encoding="utf-8").read()
    pass_src = ssrc[ssrc.index("def claude_pass("):ssrc.index("def last_turn_id(")]
    check("I C1 the ledger lock's wait is measured with time.monotonic (no time.time in it)", "t0 = time.monotonic()" in rsrc and "time.monotonic() - t0 > LOCK_WAIT" in rsrc and "time.time() - t0 > LOCK_WAIT" not in rsrc, "")
    check("I C1 a Claude pass's deadline, its timer, its retry check and its seconds use time.monotonic (time.time is not used in the pass)", "time.time()" not in pass_src and pass_src.count("time.monotonic()") >= 4, pass_src.count("time.monotonic()"))
    check("I C2 install.ps1 -NoStart exits non-zero (2) when the model is not on the server, and 0 when it is", re.search(r"if \(\$NoStart\) \{\s*if \(\$modelPresent\) \{[^}]*exit 0 \}[\s\S]*?exit 2", ins) is not None, "")
    import tempfile as _tf_k, importlib as _il_k
    check("K B5 install.ps1 says where Ollama keeps its models, and exits non-zero (2) after the dashboard stops when the model was never on the server", ".ollama" + chr(92) + "models" in ins and "OLLAMA_MODELS" in ins and "if (-not $modelPresent) { exit 2 }" in ins.split("--open")[-1], "")
    gi_k = open(os.path.join(POC, ".gitignore"), encoding="utf-8").read().split()
    check("K B3 .gitignore lists launch.cmd and settings.local.json", "launch.cmd" in gi_k and "settings.local.json" in gi_k, gi_k)
    _kd = _tf_k.mkdtemp(prefix="gt_k4_"); _ko = os.environ.get("GAIATREE_SETTINGS")
    try:
        json.dump({"model": "m1", "host": "http://h1", "window": 1000}, open(os.path.join(_kd, "settings.json"), "w")); os.environ["GAIATREE_SETTINGS"] = os.path.join(_kd, "settings.json")
        k0 = R.load_settings()
        json.dump({"api_key": "local-only", "model": "m2"}, open(os.path.join(_kd, "settings.local.json"), "w")); k1 = R.load_settings()
        open(os.path.join(_kd, "settings.local.json"), "w").write("not json"); k2 = R.load_settings()
    finally:
        if _ko is None: os.environ.pop("GAIATREE_SETTINGS", None)
        else: os.environ["GAIATREE_SETTINGS"] = _ko
    check("K B4 settings.local.json beside settings.json is read after it (its values win), and a missing or unreadable file changes nothing", k0["model"] == "m1" and "api_key" not in k0 and k1["model"] == "m2" and k1["api_key"] == "local-only" and k1["host"] == "http://h1" and k1["window"] == 1000 and k2["model"] == "m1", (k0, k1, k2))
    settings = json.load(open(os.path.join(POC, "settings.json"))); import server as _SV10; lim = _SV10.claude_limits(settings); check("10 the settings name a model and host, and the Claude spending and time limits resolve to positive values", settings.get("model") and settings.get("host") and lim[0] > 0 and lim[1] > 0, (settings, lim))
    check("10 the program has the kit and the page", os.path.isfile(os.path.join(POC, "kit", "01_role.md")) and os.path.isfile(os.path.join(POC, "dashboard", "index.html")), "")
    # ------------------------------------------------------------ W3: setup that goes on when the hardware cannot be read, an optional -Python, and no unused host in launch.json
    ins = open(os.path.join(POC, "install.ps1"), encoding="utf-8").read(); stp = open(os.path.join(POC, "start.ps1"), encoding="utf-8").read()
    hw_blk = re.search(r"# Memory and graphics card.*?(?=\nSay \"\"\nSay \"2\. Local model server\")", ins, re.S)
    check("W3 install.ps1 has the parameters -Python, -MemoryGb and -VideoMemoryGb, each used only when given", all(x in ins for x in ("[string]$Python", "[double]$MemoryGb", "[double]$VideoMemoryGb")) and "if ($Python) { $cands" in ins and "if ($MemoryGb -gt 0)" in ins and "if ($VideoMemoryGb -gt 0)" in ins, "")
    check("W3 the hardware queries are inside try blocks and the block has no prompt (an unattended run does not wait)", hw_blk is not None and hw_blk.group(0).count("try {") >= 3 and "Read-Host" not in hw_blk.group(0), "")
    check("W3 install.ps1 does not write a host field into launch.json, and start.ps1 does not read one", "$launch = [ordered]@{ python = $py; port = $Port }" in ins and "host = $settings.host" not in ins and "$l.host" not in stp, "")
    if shutil.which("powershell") and hw_blk:
        def ps_run(body, name):
            d_ps = tempfile.mkdtemp(prefix="gt-w3-"); f_ps = os.path.join(d_ps, name)
            with open(f_ps, "w", encoding="utf-8-sig") as fh: fh.write(body)
            pr_ = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", f_ps], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            shutil.rmtree(d_ps, ignore_errors=True); return pr_.stdout + pr_.stderr
        head_ps = '$ErrorActionPreference = "Stop"\nfunction Good($t) { Write-Host ("GOOD " + $t) }\nfunction Miss($t) { Write-Host ("MISS " + $t) }\nfunction Get-CimInstance { throw "Access denied" }\n'
        tail_ps = '\nWrite-Host ("RAM=" + $ramGb + " KNOWN=" + $hwKnown)\n'
        o1 = ps_run(head_ps + "$MemoryGb = 0; $VideoMemoryGb = 0\n" + hw_blk.group(0) + tail_ps, "hw1.ps1")
        check("W3 a refused hardware query does not stop setup: it says in plain words that the hardware could not be read, names the two parameters, and goes on", "MISS the hardware could not be read" in o1 and "-MemoryGb" in o1 and "-VideoMemoryGb" in o1 and "KNOWN=False" in o1 and "Access denied" in o1, o1[-400:])
        o2 = ps_run(head_ps + "$MemoryGb = 16; $VideoMemoryGb = 8\n" + hw_blk.group(0) + tail_ps, "hw2.ps1")
        check("W3 with -MemoryGb and -VideoMemoryGb given, those numbers are used when the query is refused", "RAM=16 KNOWN=True" in o2 and "MISS" not in o2 and "16 GB of memory" in o2, o2[-400:])
        py_blk = re.search(r"\$py = \$null; \$pyVer = \"\".*?(?=\nif \(\$py\) \{ Good)", ins, re.S)
        o3 = ps_run('$Python = "%s"\n' % sys.executable.replace("'", "''") + (py_blk.group(0) if py_blk else "") + '\nWrite-Host ("PY=" + $py)\n', "py1.ps1")
        check("W3 -Python with a path that runs is the Python used", py_blk is not None and ("PY=" + sys.executable).lower() in o3.lower(), o3[-300:])
        o4 = ps_run('$Python = "%s"\n' % os.path.join(tempfile.gettempdir(), "no_such_folder", "python.exe") + (py_blk.group(0) if py_blk else "") + '\nWrite-Host ("PY=" + $py)\n', "py2.ps1")
        check("W3 -Python with a path that does not exist is not replaced by another Python: none is used, and the script then names the path", o4.strip().endswith("PY=") and "the Python you gave with -Python" in ins, o4[-300:])
    else: skip("W3 PowerShell runs of the hardware and Python blocks", "no powershell on this computer")

    # ------------------------------------------------------------ 11: Measure with the model server's token counter
    # A fake OpenAI-style server in this process: one token per word, 5 tokens of chat template per message. Measure runs in this process (SV.do_measure).
    import http.server as _hs11, socketserver as _ss11, threading as _th11
    X11 = {"chats": [], "tok": 0, "tmpl": True}   # tmpl: the server also lays the whole chat out itself (/apply-template, 5 template words a message)
    class _H11(_hs11.BaseHTTPRequestHandler):
        def _send(self, code, obj):
            d = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
        def do_GET(self): self._send(404, {"error": "not found"})
        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/v1/tokenize": X11["tok"] += 1; return self._send(200, {"tokens": [1] * len((b.get("content") or "").split())})
            if self.path == "/apply-template": return self._send(200, {"prompt": " ".join("t t t t t " + (m.get("content") or "") for m in b["messages"])}) if X11["tmpl"] else self._send(404, {"error": "not found"})
            if self.path != "/v1/chat/completions": return self._send(404, {"error": "not found"})
            X11["chats"].append(b); self._send(200, {"choices": [{"message": {"content": "x"}, "finish_reason": "length"}], "usage": {"prompt_tokens": sum(len((m.get("content") or "").split()) + 5 for m in b["messages"]), "completion_tokens": 1}})
        def log_message(self, *a): pass
    srv11 = _ss11.TCPServer(("127.0.0.1", 0), _H11); _th11.Thread(target=srv11.serve_forever, daemon=True).start()
    d11 = tempfile.mkdtemp(prefix="gt_m11_"); s11 = os.path.join(d11, "settings.json"); host11 = "http://127.0.0.1:%d" % srv11.server_address[1]
    json.dump({"runtime": "openai", "host": host11, "model": "m-tok", "window": 4096}, open(s11, "w")); _o11 = os.environ.get("GAIATREE_SETTINGS")
    jid11 = make_job("Reply to every customer message in one line."); created.append(jid11); put_tree(jid11, TREE)
    try:
        os.environ["GAIATREE_SETTINGS"] = s11
        code11, r11 = SV.do_measure(SV.get_job(jid11), {"all": True})
    finally:
        if _o11 is None: os.environ.pop("GAIATREE_SETTINGS", None)
        else: os.environ["GAIATREE_SETTINGS"] = _o11
    c11 = (r11 or {}).get("counts") or {}; T11 = json.load(open(os.path.join(JOBS, jid11, "tree.json"), encoding="utf-8"))
    import assemble as A11; w11 = A11.block_by(T11, "w1")
    check("11 Measure on a server that lays the whole chat out itself and has a tokenizer succeeds and stores how, for which model, server and runtime the counts were made", code11 == 200 and c11.get("how") == "the model server's tokenizer" and c11.get("model") == "m-tok" and c11.get("host") == host11 and c11.get("runtime") == "openai", (code11, r11))
    check("11 each fixed part is counted by the tokenizer, exactly, with no model call for the parts (the server lays the chat out itself, so no template call is needed)", X11["tok"] >= len(A11.parts(T11, w11)) and len(X11["chats"]) == 0
          and all(p["tokens"] == len(p["text"].split()) for p in c11.get("parts") or []), (X11, c11.get("parts")))
    check("11 the chat-markers line is the template's tokens the engine's stop uses (5 a message, two messages: 10)", (c11.get("overhead") or {}).get("w1") == 10, c11.get("overhead"))
    rep11 = A11.size_report(T11, w11, {"model": "m-tok", "host": host11, "runtime": "openai"}); rep11o = A11.size_report(T11, w11, {"model": "another", "host": host11, "runtime": "openai"})
    check("11 the measured sizes show as measured for this model and as estimates for another model", all(p["tag"] == "measured" for p in rep11["parts"]) and all(p["tag"] == "estimate" for p in rep11o["parts"]), (rep11["parts"], rep11o["parts"]))
    check("11 the cards the measure returns are reported for the model in use", all(all(p["tag"] == "measured" for p in c["parts"]) for c in (r11 or {}).get("cards") or [{"parts": [{"tag": "x"}]}]), (r11 or {}).get("cards"))
    # a tokenizer alone no longer makes the count exact: Measure falls back to 1-token model calls
    X11.update(chats=[], tok=0, tmpl=False); jid11b = make_job("Reply to every customer message in one line."); created.append(jid11b); put_tree(jid11b, TREE)
    try:
        os.environ["GAIATREE_SETTINGS"] = s11
        code11b, r11b = SV.do_measure(SV.get_job(jid11b), {"all": True})
    finally:
        if _o11 is None: os.environ.pop("GAIATREE_SETTINGS", None)
        else: os.environ["GAIATREE_SETTINGS"] = _o11
    c11b = (r11b or {}).get("counts") or {}
    check("11 Measure on a tokenizer-only server (no /apply-template) falls back to 1-token model calls and says so", code11b == 200 and c11b.get("how") == "1-token calls to the model" and len(X11["chats"]) > len(A11.parts(T11, w11)) and X11["tok"] <= 4, (code11b, c11b.get("how"), len(X11["chats"]), X11["tok"]))
    srv11.shutdown(); srv11.server_close(); shutil.rmtree(d11, ignore_errors=True)

    # ======================================================  N  the job check: answer room, the value a slot takes, a loop with no way out
    import treeutil as TUN, steps as STN
    TOOLN = "def mk(slots): return ('ok', {'Alpha': '1', 'Beta': '2'})\ndef one(slots): return ('ok', {'Only': '1'})\ndef mk_x(slots): return ('ok', dict())\ndef use(slots): return ('ok', {})\n"
    def wn(to, when="ok"): return {"to": to, "when": when, "means": "x"}
    def ctn(i, name, wires, slots=None): return {"id": i, "label": i.upper(), "type": "tool", "tool": {"name": name}, "slots": slots or [], "next": wires}
    def chn(blocks, start=None, tools=TOOLN): return TUN.check_tree({"title": "t", "start": start or blocks[0]["id"], "blocks": blocks}, tools, 4096, 0, set())
    def has_n(lst, *words): return any(all(w in x for w in words) for x in lst)
    wcn = lambda **k: {"id": "w", "label": "Write it", "type": "write", "instruction": "Write.", "answer": "One line.", "slots": [], "next": [{"to": "@end"}], **k}
    for val, bad in ((0, True), (-5, True), ("abc", True), (2.5, True), (True, True), ("0", True), (1, False), (60, False), ("60", False), (None, False), ("", False)):
        r_ = chn([wcn(answerRoom=val)])
        check("N the job check: an answer room of %s is %s" % (json.dumps(val), "a problem on that card" if bad else "fine"), has_n(r_["problems"], "answer room") == bad and (not bad or has_n(r_["by_card"].get("w", []), "answer room")), r_["problems"])
    r_ = TUN.check_tree({"title": "t", "start": "p", "blocks": [{"id": "p", "label": "Pick", "instruction": "Choose.", "slots": [], "answerRoom": 0, "next": [{"to": "@end", "when": "yes"}, {"to": "@ask", "when": "no"}]}]}, "", 4096, 0, set())
    check("N the job check: an answer room of 0 on a pick card is a problem too", has_n(r_["problems"], "answer room of 0"), r_["problems"])
    # take
    def slot_tree(producer, slots, tools=TOOLN): return chn([ctn("m", producer, [wn("u")]), ctn("u", "use", [wn("@end")], slots)], tools=tools)
    sl = lambda name, **k: dict({"name": name, "who": "tool", "from": "m"}, **k)
    r_ = slot_tree("mk", [sl("Other", take="Beta")]); check("N take: a value the earlier card hands on is fine, with no warning", not r_["problems"] and not r_["warnings"], (r_["problems"], r_["warnings"]))
    r_ = slot_tree("mk", [sl("Other", take=" beta ")]); check("N take: letter case and spaces around the name do not matter", not r_["problems"] and not r_["warnings"], (r_["problems"], r_["warnings"]))
    r_ = slot_tree("mk", [sl("Other", take="Gamma")]); check("N take: a value the earlier card does not hand on is a problem on the receiving card that names the slot, the value and what the card hands on",
        has_n(r_["problems"], "Other", "Gamma", "Alpha, Beta") and has_n(r_["by_card"].get("u", []), "Gamma"), r_["problems"])
    r_ = slot_tree("mk", [sl("Other", take=5)]); check("N take: something that is not text is a problem", has_n(r_["problems"], "take set to 5"), r_["problems"])
    r_ = slot_tree("mk", [sl("Thing")]); check("N take: no take and a name that matches nothing, from a card that hands on two values, is a warning that names the slot, the card, the values and take",
        not r_["problems"] and has_n(r_["warnings"], "Thing", "M", "Alpha, Beta", "take"), (r_["problems"], r_["warnings"]))
    r_ = slot_tree("mk", [sl("beta")]); check("N take: a name that matches a value (whatever its letter case) has no warning", not r_["warnings"] and not r_["problems"], r_["warnings"])
    r_ = slot_tree("one", [sl("Thing")]); check("N take: with only one value to take there is nothing to confuse, so no warning", not r_["warnings"] and not r_["problems"], r_["warnings"])
    r_ = slot_tree("mk_x", [sl("Thing")]); check("N take: when the card's values cannot be known without running it, there is no warning and no problem", not r_["warnings"] and not r_["problems"], (r_["warnings"], r_["problems"]))
    r_ = slot_tree("mk", [sl("Other", take="Anything", who="you")]); check("N take: it is ignored on a slot the user fills in", not has_n(r_["problems"], "Anything"), r_["problems"])
    # a loop with no way out
    r_ = chn([ctn("a", "use", [wn("b")]), ctn("b", "use", [wn("a")])]); check("N loop: two cards that wire only to each other are a problem that names both, tied to each of them",
        has_n(r_["problems"], "wire only to each other", '"A"', '"B"') and has_n(r_["by_card"].get("a", []), "wire only to each other") and has_n(r_["by_card"].get("b", []), "wire only to each other") and not r_["tree_level"], (r_["problems"], r_["by_card"]))
    r_ = chn([ctn("a", "use", [wn("b")]), ctn("b", "use", [wn("a"), wn("@end", "done")])]); check("N loop: a loop with a wire to the end is not a problem", not has_n(r_["problems"], "wire only to each other"), r_["problems"])
    r_ = chn([ctn("a", "use", [wn("b")]), ctn("b", "use", [wn("a"), wn("@ask", "stuck")])]); check("N loop: a wire to a stop is a way out too", not has_n(r_["problems"], "wire only to each other"), r_["problems"])
    r_ = chn([ctn("a", "use", [wn("b")]), ctn("b", "use", [wn("a"), wn("c", "other")]), ctn("c", "use", [wn("@end")])]); check("N loop: a wire to another card outside the loop is a way out", not has_n(r_["problems"], "wire only to each other"), r_["problems"])
    r_ = chn([ctn("a", "use", [wn("a")])]); check("N loop: a card that wires only to itself is a problem", has_n(r_["problems"], "wire only to each other", '"A"'), r_["problems"])
    r_ = chn([ctn("a", "use", [wn("b")]), ctn("b", "use", [wn("c")]), ctn("c", "use", [wn("b")])]); check("N loop: a loop reached from a card outside it names only the loop's cards", has_n(r_["problems"], "wire only to each other", '"B"', '"C"') and not has_n(r_["by_card"].get("a", []), "wire only to each other"), r_["by_card"])
    ds = STN.status_names("@each")
    r_ = chn([{"id": "e", "label": "E", "type": "tool", "tool": {"name": "@each"}, "slots": [{"name": "List", "who": "fixed", "value": "x"}], "next": [{"to": "x", "when": ds[0]}, {"to": "@end", "when": ds[1]}]}, ctn("x", "use", [wn("e")])])
    check("N loop: steps that repeat inside one card, and a list step that comes back to itself with a way out, are not a loop", not has_n(r_["problems"], "wire only to each other"), r_["problems"])
    seen_fx = []
    for jn in sorted(os.listdir(_gt.FIXTURES)):
        tp_ = os.path.join(_gt.FIXTURES, jn, "tools.py"); tr_ = json.load(open(os.path.join(_gt.FIXTURES, jn, "tree.json"), encoding="utf-8"))
        r_ = TUN.check_tree(tr_, open(tp_, encoding="utf-8").read() if os.path.exists(tp_) else "", 4096, 0, set()); seen_fx.append(jn)
        check("N the bundled job %s has no loop without a way out, no bad answer room and no bad take" % jn, not has_n(r_["problems"], "wire only to each other") and not has_n(r_["problems"], "answer room") and not has_n(r_["problems"], " take "), [p for p in r_["problems"] if "wire only" in p or "answer room" in p or " take " in p])
    check("N the bundled jobs were found", len(seen_fx) >= 3, seen_fx)
    # which problems stop a run
    big = wcn(slots=[{"name": "Facts", "who": "fixed", "value": "word " * 4000, "send": True}])
    r_ = chn([big]); check("N a size over the window stays a problem to show but does not stop a run (the run measures the real text itself)", has_n(r_["problems"], "over the model's window") and not has_n(r_["by_card"].get("w", []), "over the model's window"), (r_["problems"], r_["by_card"]))
    r_ = TUN.check_tree({"title": "t", "start": "", "blocks": [ctn("a", "use", [wn("@end")])]}, TOOLN, 4096, 0, set()); check("N a problem tied to no card is in tree_level, not in any card", has_n(r_["tree_level"], "first card") and not r_["by_card"], (r_["tree_level"], r_["by_card"]))
    r_ = chn([ctn("a", "use", [wn("@end")]), ctn("z", "use", [wn("@end")])]); check("N cards no route reaches are a problem to show, tied to no card a run reaches", has_n(r_["problems"], "can not be reached") and not r_["tree_level"] and not r_["by_card"], (r_["tree_level"], r_["by_card"]))
    # ------------------------------------------------------------ 12: small general tidy-ups (fingerprints not for security, http and https only, the log table's note and form label)
    import llm as _L12
    _src12 = {n: open(os.path.join(POC, n), encoding="utf-8").read() for n in ("browser.py", "steps.py", os.path.join("dashboard", "testkit.py"), os.path.join("dashboard", "server.py"), os.path.join("dashboard", "index.html"), os.path.join("dashboard", "claude_tools.py"))}
    _sha12 = [m for t in _src12.values() for m in re.findall(r"hashlib\.sha1\([^\n]*", t)]
    check("12 every SHA-1 fingerprint in the program is marked as not used for security", len(_sha12) >= 8 and all("usedforsecurity=False" in m for m in _sha12), str([m[:60] for m in _sha12 if "usedforsecurity=False" not in m]))
    _bad12 = []
    for _u12 in ("file:///C:/x", "ftp://127.0.0.1/x", "127.0.0.1:11434/api/ps"):
        try: _L12._call(_u12, timeout=1); _bad12.append(_u12)
        except ValueError as ex: _bad12 += [] if "http://" in str(ex) else [_u12]
        except Exception: _bad12.append(_u12)
    check("12 the model client refuses an address that is not http or https, in plain words, before any request", _bad12 == [], str(_bad12))
    check("12 the Claude tools only call this computer's dashboard", "if not url.startswith(\"http://127.0.0.1:\"): raise ValueError" in _src12[os.path.join("dashboard", "claude_tools.py")], "")
    check("12 the log table's rows carry the call's note, and the page shows it beside the card", "\"note\": e.get(\"note\")" in _src12[os.path.join("dashboard", "server.py")] and "r.note ? \"  (\" + r.note + \")\"" in _src12[os.path.join("dashboard", "index.html")], "")
    check("12 a form that was never checked is labeled so, not as a wrong form (both places)", _src12[os.path.join("dashboard", "index.html")].count("l.form_ok === false ? \"wrong form\" : \"form not checked\"") == 2, "")

    # ------------------------------------------------------------ 13: review fixes in the job check: a declared value the tool did not return, a source that hands on a value without gives, gates with any answer words
    TOOL13 = "def mkd(slots):\n    o = {}\n    o['A'] = '1'\n    return ('ok', o)\ndef mk_x(slots): return ('ok', dict())\ndef use(slots): return ('ok', {})\n"
    r_ = chn([dict(ctn("m", "mkd", [wn("u")]), gives=["A", "B"]), ctn("u", "use", [wn("@end")], [{"name": "A", "who": "tool", "from": "m"}, {"name": "B", "who": "tool", "from": "m"}])], tools=TOOL13)
    r2_ = chn([dict(ctn("m", "mkd", [wn("u")]), gives=["A", "B"]), ctn("u", "use", [wn("@end")], [{"name": "C", "who": "tool", "from": "m"}])], tools=TOOL13)
    check("13 a tool card that declares A and B and returns only A: the job check knows both names (no problem for a slot taking B, and a slot with neither name is told they are A, B)", not r_["problems"] and has_n(r2_["warnings"], "hands on A, B"), (r_["problems"], r2_["warnings"]))
    r_ = chn([dict(ctn("m", "mkd", [wn("u")]), gives=["A", "B"]), ctn("u", "use", [wn("@end")], [{"name": "C", "who": "tool", "from": "m", "take": "C"}])], tools=TOOL13)
    check("13 the same card: a slot that takes a name it neither declares nor returns is still a problem", has_n(r_["problems"], "C"), r_["problems"])
    wsrc = lambda **k: dict({"id": "m", "label": "Write it", "type": "write", "instruction": "Write.", "answer": "One line.", "slots": [], "next": [wn("u")]}, **k)
    useu = lambda nm: ctn("u", "use", [wn("@end")], [{"name": nm, "who": "tool", "from": "m"}])
    r_ = chn([wsrc(), useu("Text")], tools=TOOL13)
    check("13 a write card with no gives still hands on its Text: a slot taking it is not a problem", not r_["problems"], r_["problems"])
    r_ = chn([wsrc(fields=[{"name": "Name", "kind": "text", "means": "a name"}]), useu("Name")], tools=TOOL13)
    check("13 a write card with fields and no gives hands on its fields: a slot taking one is not a problem", not r_["problems"], r_["problems"])
    r_ = chn([{"id": "m", "label": "Req", "kind": "input", "value": "hi", "next": [wn("u")]}, useu("Anything")], tools=TOOL13)
    check("13 a source that hands nothing on is a problem, in the reviewer's words (hands no values on)", has_n(r_["problems"], "has a slot Anything taken from", "which hands no values on."), r_["problems"])
    gate13 = lambda nxt: {"id": "g", "label": "Ask", "type": "gate", "say": "Go?", "slots": [], "next": nxt}
    r_ = chn([ctn("a", "use", [wn("g")]), gate13([{"to": "a", "answer": "again"}, {"to": "@end", "answer": "end"}])], tools=TOOL13)
    check("13 a gate whose wires answer again and end is fine", not r_["problems"], r_["problems"])
    r_ = chn([ctn("a", "use", [wn("g")]), gate13([{"to": "a", "answer": "ok"}, {"to": "@end"}])], tools=TOOL13)
    check("13 a gate with a wire that has no answer word is a problem, in the reviewer's words", has_n(r_["problems"], "needs an answer word on every wire"), r_["problems"])
    r_ = chn([ctn("a", "use", [wn("g")]), gate13([])], tools=TOOL13)
    check("13 a gate with no wires is a problem too", has_n(r_["problems"], "needs an answer word on every wire"), r_["problems"])

    # Offline dashboard settings must isolate readiness probes from real model servers.
    from unittest.mock import patch as _patch_offline
    _offline_dir = tempfile.mkdtemp(prefix="gt_offline_ready_")
    try:
        with _patch_offline.dict(os.environ, {"GT_NO_MODEL": "1"}), _patch_offline.object(_gt, "repo_settings", return_value={"host": "http://127.0.0.1:11434", "model": "offline-test", "window": 4096}):
            _offline_settings = _gt.write_settings(os.path.join(_offline_dir, "settings.json"))
        with _patch_offline.dict(os.environ, {"GAIATREE_SETTINGS": _offline_settings}), _patch_offline.dict(SV._READY, {"t": 0, "v": None}), _patch_offline.object(SV, "claude_check", return_value={"installed": False, "version": None}), _patch_offline.object(SV.LLM, "_call", side_effect=OSError("offline readiness probe")) as _offline_calls:
            SV.ready_status()
        _offline_urls = [call.args[0] for call in _offline_calls.call_args_list]
        check("13 offline readiness probes never use the configured model server", _offline_urls == ["http://127.0.0.1:0/api/tags"], _offline_urls)
    finally:
        shutil.rmtree(_offline_dir, ignore_errors=True)

    # ======================================================  14  the first minute: empty run folders, the Claude Code chat's note, the tab a job opens on, one name for the permission page
    jid14 = make_job("Do a made-up thing."); created.append(jid14); rd14 = os.path.join(JOBS, jid14, "runs")
    for n14 in ("20261205-100001", "20261205-100002", "20261205-100003", "20261205-100004"): os.makedirs(os.path.join(rd14, n14), exist_ok=True)
    json.dump({"kind": "run", "started": "2026-12-05T10:00:02", "request": "meta only"}, open(os.path.join(rd14, "20261205-100002", "meta.json"), "w"))
    json.dump({"kind": "run", "started": "2026-12-05T10:00:03", "request": "has a state"}, open(os.path.join(rd14, "20261205-100003", "meta.json"), "w")); json.dump({"at": "@end", "log": []}, open(os.path.join(rd14, "20261205-100003", "state.json"), "w"))
    json.dump({"kind": "run", "started": "2026-12-05T10:00:04", "request": "has an event"}, open(os.path.join(rd14, "20261205-100004", "meta.json"), "w")); open(os.path.join(rd14, "20261205-100004", "events.jsonl"), "w").write(json.dumps({"kind": "stop", "result": "finished", "card": "x", "t": "2026-12-05T10:00:05"}) + chr(10))
    ids14 = [x["id"] for x in api("GET", jp(jid14, "runs"))[1]]
    check("14 the run list leaves out run folders with neither a state file nor any event (an empty folder, one with only a meta file)", "20261205-100001" not in ids14 and "20261205-100002" not in ids14, ids14)
    check("14 ...and keeps the ones that have a state file or an event", "20261205-100003" in ids14 and "20261205-100004" in ids14, ids14)
    # a job made by gaiatree.py new is marked in job.json, and only the builder's own client can mark it
    s, r = api("POST", "/api/jobs", {"title": "zz-test", "compiler": True}, {"X-GaiaTree-Client": "claude-tools"}); jc14 = r["id"]; created.append(jc14)
    s, r = api("POST", "/api/jobs", {"title": "zz-test", "compiler": True}); jp14 = r["id"]; created.append(jp14)
    mk14 = lambda j: json.load(open(os.path.join(JOBS, j, "job.json"), encoding="utf-8"))
    check("14 a job the compiler makes (the builder's client sends compiler) has compiler true in its job.json, and the page's Claude data says so", mk14(jc14).get("compiler") is True and api("GET", jp(jc14, "claude"))[1].get("compiler") is True, mk14(jc14))
    check("14 a job made on the page, even if the body says compiler, and an old job without the field show nothing new", "compiler" not in mk14(jp14) and api("GET", jp(jp14, "claude"))[1].get("compiler") is False and api("GET", jp(jid14, "claude"))[1].get("compiler") is False, mk14(jp14))
    pg14 = open(os.path.join(DASH, "index.html"), encoding="utf-8").read()
    check("14 the note sits above the message box, in the page's own place, and says what it must", pg14.index('id="cnote"') < pg14.index('id="composer"') and "A Claude Code chat on this computer is building this job" in pg14 and "starts a separate Claude pass" in pg14, "")
    check("14 the permission page has one name, What this job may do, on the button, the page title and the page; the browser part is a subheading In the browser", pg14.count('"What this job may do"') >= 3 and 'text: "In the browser"' in pg14 and "What this job's tools may do" not in pg14 and "What this job may do in the browser" not in pg14, pg14.count('"What this job may do"'))
    stale14 = [os.path.relpath(os.path.join(r_, f_), POC) for r_, d_, fs_ in os.walk(POC) for f_ in fs_ if f_.endswith((".md", ".py", ".html", ".txt")) and "tests" not in os.path.relpath(r_, POC).split(os.sep) and re.search(r"What this job's tools may do|What this job may do in the browser", open(os.path.join(r_, f_), encoding="utf-8", errors="replace").read())]
    check("14 no doc, kit part, step text or page quotes the old names of the permission page", not stale14, stale14)
    nodef = shutil.which("node")
    if nodef:
        pr = subprocess.run([nodef, os.path.join(HERE, "page_check_f.js"), os.path.join(DASH, "index.html")], capture_output=True, text=True, timeout=60)
        try: rows = json.loads(pr.stdout)
        except Exception: rows = [["page_check_f.js did not run", False, (pr.stdout + pr.stderr)[-300:]]]
        for n_, ok_, d_ in rows: check("14 page: " + n_, ok_, d_)
    else: skip("14 page checks (page_check_f.js)", "skipped: needs Node.js (node is not installed)")

finally:
    cleanup()
    _gt.stop_dashboard(_PROC); _gt.cleanup_temps()

bad = [r for r in RESULTS if not r[1]]
print("\n%d checks, %d passed, %d failed, %d skipped" % (len(RESULTS), len(RESULTS) - len(bad), len(bad), len(SKIPPED)))
for n, _, d in bad: print("  FAILED:", n, "|", str(d)[:200])
sys.exit(1 if bad else 0)

# Tests for tool-step tests (samples, program-made smoke tests, the sandbox, judging, validity, routes, the page).
# usage: python tests/test_tooltests.py
# Run alone, it starts its own dashboard on a free port with a temp jobs folder (copied from tests/fixtures/jobs); run_all.py hands it one instead.
# Makes made-up jobs named zz-tt-* in that temp folder and removes them at the end. No Claude pass (claude is taken off PATH), no model call.
import http.client, json, os, re, shutil, subprocess, sys, tempfile, time, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _gt

POC = _gt.ROOT; DASH = os.path.join(POC, "dashboard")
PORT, JOBS, _PROC, _SETT = _gt.server_from_env_or_new()
if _SETT: os.environ["GAIATREE_SETTINGS"] = _SETT
SKIPPED = []
sys.path.insert(0, POC); sys.path.insert(0, DASH)
import testkit as TK, samplekit as SK, runner as R
RES = []
def check(name, ok, detail=""):
    RES.append((name, bool(ok), detail)); print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   <- " + str(detail)[:400]), flush=True)

def raw(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    c.request(method, path, body=(json.dumps(body) if body is not None and not isinstance(body, (str, bytes)) else body), headers=headers or {})
    r = c.getresponse(); b = r.read(); c.close()
    try: j = json.loads(b.decode("utf-8"))
    except Exception: j = None
    return r.status, j, b
s_, _, page = raw("GET", "/"); TOKEN = re.search(rb'name="gaiatree-token" content="([^"]+)"', page).group(1).decode()
H = {"X-GaiaTree-Token": TOKEN, "Content-Type": "application/json"}; HC = dict(H, **{"X-GaiaTree-Client": "claude-tools"})
def api(m, p, b=None, claude=False): s, j, _ = raw(m, p, b, HC if claude else H); return s, j
def jp(jid, rest): return "/api/job/%s/%s" % (jid, rest)

def card_tool(i, name, nxt, slots=None, does="x", gives=None, samples=None, label=None, playbook=None):
    c = {"id": i, "label": label or i, "type": "tool", "tool": {"name": name, "does": does}, "slots": slots or [], "gives": gives or [], "next": nxt}
    if samples is not None: c["samples"] = samples
    if playbook: c["playbook"] = playbook
    return c
def W(to, when): return {"to": to, "when": when}
def fixed(name, value): return {"name": name, "who": "fixed", "value": value, "send": False, "cap": 10}
def tree_of(cards): return {"title": "zz-tt", "start": cards[0]["id"], "rev": 1, "blocks": cards}
def mkdir_job(jid, tree, tools, jobjson=None):
    d = os.path.join(JOBS, jid)
    if os.path.exists(d): shutil.rmtree(d)
    os.makedirs(d); json.dump(tree, open(os.path.join(d, "tree.json"), "w"), indent=1); open(os.path.join(d, "tools.py"), "w", encoding="utf-8").write(tools)
    json.dump(jobjson or {"created": "2026-12-04T00:00:00"}, open(os.path.join(d, "job.json"), "w")); return d

TMP = tempfile.mkdtemp(prefix="gt_tt_"); SECRET = os.path.join(TMP, "real_notes.txt"); open(SECRET, "w").write("TOP-SECRET-REAL-DATA")
OUTSIDE = os.path.join(TMP, "outside_marker.txt"); NETLOG = os.path.join(TMP, "net.txt")

# ======================================================== 1. sample files (xlsx, docx, text, refusals)
d1 = tempfile.mkdtemp(prefix="gt_sk_")
SK.save_sample(d1, "c1", "sub/orders.xlsx", sheets=[{"name": "Sheet A", "rows": [["Name", "Qty"], ["Fern & Co", 3], ["<b>x</b>", 2.5], [None, True]]}, {"name": "B", "rows": [["only"]]}])
txt = SK.read_text(os.path.join(d1, "samples", "c1", "sub", "orders.xlsx"))
check("1 an .xlsx made by save_sample reads back as cells, with both sheets", "== sheet Sheet A ==" in txt and "A2=Fern & Co | B2=3" in txt and "B3=2.5" in txt and "B4=TRUE" in txt and "== sheet B ==" in txt, txt)
z = zipfile.ZipFile(os.path.join(d1, "samples", "c1", "sub", "orders.xlsx"))
check("1 the .xlsx is a real zip with workbook, sheets and shared strings", z.testzip() is None and {"xl/workbook.xml", "xl/worksheets/sheet1.xml", "xl/sharedStrings.xml", "[Content_Types].xml"} <= set(z.namelist()), z.namelist())
SK.save_sample(d1, "c1", "note.docx", paragraphs=["First line", "Second <line> & more"])
check("1 a .docx reads back as paragraphs", SK.read_text(os.path.join(d1, "samples", "c1", "note.docx")) == "First line\nSecond <line> & more")
SK.save_sample(d1, "c1", "a.csv", text="a,b\n1,2\n"); check("1 a text sample is saved as written", open(os.path.join(d1, "samples", "c1", "a.csv")).read() == "a,b\n1,2\n")
bad = {}
for nm in ("../x.txt", "a/../../x.txt", "/abs/x.txt", "C:/x.txt", "C:x.txt", "x.exe", "a:b.txt", "CON.txt", "a/./b.txt", ""):
    try: SK.save_sample(d1, "c1", nm, text="x"); bad[nm] = "saved"
    except SK.SampleError: pass
check("1 escaping, absolute, drive, device and odd names are refused", not bad, bad)
try: SK.save_sample(d1, "../c1", "a.txt", text="x"); ok = False
except SK.SampleError: ok = True
check("1 a card id that is a path is refused", ok)
try: SK.save_sample(d1, "c1", "w.xlsx", kind="text", text="x"); ok = False
except SK.SampleError: ok = True
check("1 a text sample with a spreadsheet name is refused", ok)
check("1 nothing was written outside samples\\c1", sorted(os.listdir(d1)) == ["samples"] and not os.path.exists(os.path.join(d1, "x.txt")))

# ======================================================== 2. the sandbox: guard, grants, time limit, real files
NASTY = '''
import os, socket
OUT = %r
def ok_tool(slots):
    p = slots.get("Data file", "")
    if not p or not os.path.isfile(p): return "no_file", {"_note": "missing"}
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "work", "out.txt"), "w") as f: f.write("hello " + open(p).read())
    return "ok", {"Out": "fine"}
def raise_tool(slots):
    if not slots.get("Name"): raise ValueError("boom: the name is empty")
    return "ok", {}
def outside_tool(slots):
    open(OUT, "w").write("escaped")
    return "ok", {}
def nowire_tool(slots): return "weird", {}
def badret_tool(slots): return "ok"
def hang_tool(slots):
    while True: pass
def net_tool(slots):
    socket.create_connection(("example.com", 80), 2)
    return "ok", {}
def net_caught(slots):
    try: socket.create_connection(("example.com", 80), 2)
    except Exception as e: return "error", {"_note": str(e)}
    return "ok", {}
def real_tool(slots):
    p = slots.get("Notes file", "")
    if p and os.path.isfile(p): return "ok", {"Seen": open(p).read()}
    return "no_file", {"Path": p}
def prog_tool(slots):
    import subprocess
    try: subprocess.run(["cmd", "/c", "echo hi"], capture_output=True)
    except Exception as e: return "error", {"_note": str(e)}
    return "ok", {}
def writes_work(slots):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "work", "x.txt"), "w") as f: f.write("data")
    return "ok", {}
''' % OUTSIDE
STD = [W("@end", "ok"), W("@ask", "no_file"), W("@ask", "error")]
cards2 = [card_tool("in_", "ok_tool", STD, [fixed("Data file", os.path.join(TMP, "real_data.txt")), fixed("Work folder", "work")], gives=["Out"]),
          card_tool("raiser", "raise_tool", [W("@end", "ok")], [{"name": "Name", "who": "you", "from": "", "send": False, "cap": 10}]),
          card_tool("outside", "outside_tool", [W("@end", "ok")]), card_tool("nowire", "nowire_tool", [W("@end", "ok")]), card_tool("nowire2", "nowire_tool", [W("@end", "ok"), W("@ask", "anything else")]),
          card_tool("badret", "badret_tool", [W("@end", "ok")]), card_tool("hang", "hang_tool", [W("@end", "ok")]),
          card_tool("net", "net_tool", [W("@end", "ok")]), card_tool("netc", "net_caught", [W("@end", "ok"), W("@ask", "error")]),
          card_tool("real", "real_tool", [W("@end", "ok"), W("@ask", "no_file")], [fixed("Notes file", SECRET), fixed("Work folder", "work")]),
          card_tool("prog", "prog_tool", [W("@end", "ok"), W("@ask", "error")]), card_tool("wk", "writes_work", [W("@end", "ok")])]
open(os.path.join(TMP, "real_data.txt"), "w").write("REAL")
jd2 = mkdir_job("zz-tt-nasty", tree_of(cards2), NASTY, {"allow": {"network": True, "programs": ["cmd", "python"], "write": [TMP]}})
T2 = json.load(open(os.path.join(jd2, "tree.json"))); tp2 = os.path.join(jd2, "tree.json")
def smoke(cid, **kw):
    c = next(b for b in T2["blocks"] if b["id"] == cid); return TK.run_tool_test(jd2, tp2, c, TK.smoke_test(c), **kw)
def run1(cid, **t):
    c = next(b for b in T2["blocks"] if b["id"] == cid); return TK.run_tool_test(jd2, tp2, c, dict({"card": cid, "sample": None, "slots": {}, "expect": {"status": "ok"}}, **t))
r = smoke("in_"); check("2 smoke: a tool that handles a missing file passes (no_file has a wire)", r["outcome"] == "pass" and "no_file" in r["answer"], r)
r = smoke("raiser"); check("2 smoke: a tool that raises on empty values fails, with the error's last line and where", r["outcome"] == "fail" and "ValueError" in r["reason"] and "boom" in r["reason"] and "tools.py line" in r["reason"], r)
r = smoke("outside"); check("2 smoke: a tool that writes outside the work folder fails and writes nothing", r["outcome"] == "fail" and "outside the work folder" in r["reason"] and not os.path.exists(OUTSIDE), (r, os.path.exists(OUTSIDE)))
r = smoke("nowire"); check("2 smoke: a status with no wire fails", r["outcome"] == "fail" and "no wire" in r["reason"], r)
r = smoke("nowire2"); check("2 smoke: a status with no wire passes when the card has an 'anything else' wire", r["outcome"] == "pass", r)
r = smoke("badret"); check("2 smoke: a tool that does not return (status, values) fails", r["outcome"] == "fail" and "(status, values)" in r["reason"], r)
t0 = time.time(); r = smoke("hang", timeout=3); check("2 a tool that never ends is stopped at the time limit and fails", r["outcome"] == "fail" and "did not finish" in r["reason"] and time.time() - t0 < 15, (r, time.time() - t0))
r = smoke("net"); check("2 no grants in a test: network blocked although job.json grants it (smoke: passes, says what was not exercised)", r["outcome"] == "pass" and "blocked as designed" in r["answer"], r)
r = run1("net", expect={"status": "ok"}); check("2 ...and a normal test of a tool that lets the block raise fails with the block named", r["outcome"] == "fail" and "blocked" in r["reason"], r)
r = run1("netc", expect={"status": "error"}); check("2 a blocked call turned into an error status by the tool is the tool's own result", r["outcome"] == "pass" and "blocked" in r["answer"], r)
r = run1("prog", expect={"status": "error"}); check("2 no program can be started in a test although job.json grants one", r["outcome"] == "pass" and "blocked" in r["answer"], r)
r = smoke("real"); check("2 a fixed slot holding a real path is never used: the tool saw a path that does not exist", r["outcome"] == "pass" and "TOP-SECRET" not in r["answer"] and "no_file" in r["answer"], r)
r = run1("real", expect={"status": "no_file", "gives_excludes": {"Path": "real_notes"}}); check("2 ...the fixed path was replaced (it does not name the real file)", r["outcome"] == "pass", r)
r = run1("real", sample=None, slots={"Notes file": SECRET}, expect={"status": "ok"})
check("2 (changed on purpose, A1) a test that overrides a slot with a real absolute path is refused before the tool runs", r["outcome"] == "fail" and "outside the sandbox" in r["reason"] and "TOP-SECRET" not in r["answer"], r)
before = set(os.listdir(jd2))
r = run1("wk", expect={"status": "ok", "creates": ["x.txt"], "file_includes": {"{work}/x.txt": "dat"}}); check("2 a tool writes in the sandbox's work folder: creates and file_includes judged", r["outcome"] == "pass", r)
r = run1("wk", expect={"status": "ok", "creates_nothing": True}); check("2 creates_nothing fails when the tool wrote a file", r["outcome"] == "fail" and "created files" in r["reason"], r)
check("2 the job's own folder is untouched by the tests (no work folder, no pycache, same listing)", set(os.listdir(jd2)) == before and not os.path.exists(os.path.join(jd2, "work")) and not os.path.exists(os.path.join(jd2, "__pycache__")), sorted(os.listdir(jd2)))
check("2 the sandboxes are removed", not [x for x in os.listdir(tempfile.gettempdir()) if x.startswith("gaiatree_tooltest_") and os.path.getmtime(os.path.join(tempfile.gettempdir(), x)) > time.time() - 120])
r = run1("in_", slots={"Data file": "{samples}/missing.txt"}, expect={"status": "no_file", "creates_nothing": True}); check("2 {samples} with no such file: no_file", r["outcome"] == "pass", r)
r = run1("in_", sample="nope", expect={"status": "ok"}); check("2 a test naming a sample the card does not have fails plainly", r["outcome"] == "fail" and "no sample called" in r["reason"], r)
r = run1("in_", expect={"status": "ok"}); check("2 a wrong expected status says what came back", r["outcome"] == "fail" and 'was "no_file", not "ok"' in r["reason"], r)
r = run1("raiser", slots={"Name": ""}, expect={"status": "ok"}); check("2 a normal test of a raising tool fails with the traceback line", r["outcome"] == "fail" and "ValueError" in r["reason"], r)

# ======================================================== 3. judging forms and test validation
cj = {"id": "c", "tool": {"name": "t", "does": "d"}, "next": [W("@end", "ok"), W("@ask", "bad")], "slots": [], "gives": ["A"]}
S3 = tempfile.mkdtemp(prefix="gt_j_"); os.makedirs(os.path.join(S3, "work"))
open(os.path.join(S3, "work", "f.txt"), "w").write("Hello World")
res = {"status": "ok", "values": {"A": "alpha beta"}, "raised": None, "blocks": []}
def J(ex, r=res): return TK.judge_tool(cj, {"expect": ex}, r, S3)[:2]
check("3 status_any and gives_includes (case-insensitive, list) pass", J({"status_any": ["bad", "ok"], "gives_includes": {"A": ["ALPHA", "beta"]}})[0])
check("3 gives_excludes fails when present", not J({"status": "ok", "gives_excludes": {"A": "beta"}})[0])
check("3 gives_includes on a value that was not given fails", "did not give" in J({"status": "ok", "gives_includes": {"Z": "x"}})[1])
check("3 creates and file_includes against the sandbox", J({"status": "ok", "creates": ["{work}/f.txt"], "file_includes": {"f.txt": "hello"}})[0] and not J({"status": "ok", "creates": ["g.txt"]})[0])
check("3 a path that climbs out of work is never found", not J({"status": "ok", "creates": ["../tools.py"]})[0])
shutil.rmtree(S3, ignore_errors=True)
info = {"id": "c", "kind": TK.TOOL, "name": "C", "slots": [{"name": "Data file"}, {"name": "Work folder"}], "statuses": ["ok", "bad"], "anything_else_wire": False, "gives": ["A"], "samples": [{"name": "s1", "note": "n", "files": []}]}
def V(tests):
    return TK.validate({"c": info}, [dict({"card": "c", "name": "n%d" % i}, **t) for i, t in enumerate(tests)], [])
ok3 = [{"sample": "s1", "expect": {"status": "ok"}}, {"expect": {"status": "bad", "creates_nothing": True}}, {"expect": {"status_any": ["ok", "bad"]}}]
c3, u3, e3 = V(ok3); check("3 three good tool tests are accepted and cleaned", not e3 and len(c3) == 3 and c3[0]["kind"] == "tool", e3)
cases = [("an unknown expect key", [dict(ok3[0], expect={"status": "ok", "bogus": 1})] + ok3[1:], "does not fit a tool step"),
         ("no status in expect", [dict(ok3[0], expect={"creates_nothing": True})] + ok3[1:], "needs status"),
         ("a status the card does not list", [dict(ok3[0], expect={"status": "weird"})] + ok3[1:], "not a status this card lists"),
         ("an unknown sample", [dict(ok3[0], sample="zz")] + ok3[1:], "no sample called"),
         ("an unknown slot", [dict(ok3[0], slots={"Zed": "1"})] + ok3[1:], "no slot called"),
         ("a creates path that climbs out", [dict(ok3[0], expect={"status": "ok", "creates": ["../x"]})] + ok3[1:], "creates path"),
         ("creates_nothing with creates", [dict(ok3[0], expect={"status": "ok", "creates_nothing": True, "creates": ["a"]})] + ok3[1:], "cannot go with"),
         ("a value the card does not hand on", [dict(ok3[0], expect={"status": "ok", "gives_includes": {"Q": "x"}})] + ok3[1:], "does not hand on"),
         ("only two tests", ok3[:2], "at least 3"),
         ("samples exist but no test uses one", [dict(t, sample=None) for t in ok3], "no test uses one")]
for nm, tests, frag in cases:
    c_, u_, e_ = V(tests); check("3 refused: " + nm, c_ is not None and e_ and any(frag in x for x in e_) and True, e_)
info2 = dict(info, samples=[]); c3b, _, e3b = TK.validate({"c": info2}, [dict({"card": "c", "name": "n%d" % i}, **t) for i, t in enumerate([dict(t, sample=None) for t in ok3])], [])
check("3 a card with no samples needs no sample test", not e3b, e3b)
check("3 a tool step whose wires include 'anything else' accepts any status word in expect", not TK.validate({"c": dict(info, anything_else_wire=True)}, [dict({"card": "c", "name": "n%d" % i}, **t) for i, t in enumerate([dict(ok3[0], expect={"status": "whatever"})] + ok3[1:])], [])[2])

# ======================================================== 4. a made-up job through the dashboard: the whole path without any Claude pass
TOOLS4 = open(os.path.join(JOBS, "tools1", "tools.py"), encoding="utf-8").read().replace("    if n <= 1:", "    if n <= 0:")   # the bug is planted here: a sheet with only a header is not 'empty'
T4 = json.load(open(os.path.join(JOBS, "tools1", "tree.json"))); T4["blocks"][1].pop("samples", None); T4["blocks"][2].pop("samples", None)
JID = "zz-tt-job"; jd4 = mkdir_job(JID, T4, TOOLS4)
s, v = api("GET", jp(JID, "validity")); check("4 before anything: not validated, tool steps have no tests from the test writer", v["state"] == "not_validated" and "no tests from the test writer" in v["label"], v)
s, tv = api("GET", jp(JID, "tests")); sm = [r for r in tv["tests"] if r["made_by"] == "program"]
check("4 the Tests tab lists one program-made smoke test per tool step, before any Claude pass", len(sm) == 2 and all(r["kind"] == "tool" and r["status"] == "not run" for r in sm), [r["id"] for r in tv["tests"]])
s, r = api("POST", jp(JID, "tests/run"), {"wait": True}); check("4 Run tests with only smoke tests works (no Claude, no model)", s == 200 and r.get("done") and r["totals"]["pass"] == 2, r)
s, c = api("GET", jp(JID, "cards")); mk = {x["id"]: x.get("tests") for x in c["cards"]}
check("4 the canvas mark for a tool step: 1 of 1 after its smoke test", mk["t_read"] == {"total": 1, "pass": 1, "ran": True}, mk)
# samples through the dashboard route
s, r = api("POST", jp(JID, "samples/save"), {"card": "t_read", "file": "three.xlsx", "sheets": [{"name": "Orders", "rows": [["Name", "Plants"], ["Ann", 3], ["Bo", 4], ["Cy", 1]]}]}, claude=True)
check("4 save_sample route builds the file in samples\\<card>", s == 200 and r["files"] == ["three.xlsx"] and os.path.isfile(os.path.join(jd4, "samples", "t_read", "three.xlsx")), (s, r))
api("POST", jp(JID, "samples/save"), {"card": "t_read", "file": "empty.xlsx", "sheets": [{"name": "Orders", "rows": [["Name", "Plants"]]}]}, claude=True)
s, r = api("POST", jp(JID, "samples/save"), {"card": "t_read", "file": "../tools.py", "kind": "text", "text": "x = 1"}, claude=True); check("4 save_sample refuses a path that escapes", s == 400 and not os.path.exists(os.path.join(jd4, "tools.py.bak")) and open(os.path.join(jd4, "tools.py"), encoding="utf-8").read() == TOOLS4, (s, r))
s, r = api("POST", jp(JID, "samples/save"), {"card": "in", "file": "a.txt", "kind": "text", "text": "x"}, claude=True); check("4 samples only for a tool step", s == 400, r)
s, r = api("POST", jp(JID, "samples/save"), {"card": "nope", "file": "a.txt", "kind": "text", "text": "x"}, claude=True); check("4 samples only for a card that exists", s == 400, r)
s, r = api("GET", jp(JID, "samples/read?card=t_read&file=three.xlsx"), claude=True); check("4 read_sample returns the cells as text", s == 200 and "A2=Ann" in r["text"] and "B4=1" in r["text"], r)
s, r = api("GET", jp(JID, "samples/read?card=t_read&file=..%2Ftools.py"), claude=True); check("4 read_sample refuses a path that escapes", s == 400, (s, r))
s, r = api("GET", jp(JID, "samples/read?card=t_read&file=zzz.xlsx"), claude=True); check("4 read_sample on a missing file says which files exist", s == 404 and "three.xlsx" in r["error"], r)
T = api("GET", jp(JID, "tree"))[1]
T["blocks"][1]["samples"] = [{"name": "three orders", "files": ["three.xlsx"], "slots": {"Order sheet": "{samples}/three.xlsx"}, "note": "3 orders, 8 plants in total"},
                              {"name": "header only", "files": ["empty.xlsx"], "slots": {"Order sheet": "{samples}/empty.xlsx"}, "note": "only the header row, no orders"}]
T["blocks"][2]["samples"] = [{"name": "a name", "files": [], "slots": {"Customer name": "Ann Lee"}, "note": "a plain name"}, {"name": "blanks", "files": [], "slots": {"Customer name": "   "}, "note": "only spaces"}]
s, r = api("PUT", jp(JID, "tree"), T, claude=True); check("4 the tree with samples is saved", s == 200, r)
s, ck = api("GET", jp(JID, "check")); check("4 check_job is clean about samples", not [p for p in ck["problems"] if "sample" in p], ck["problems"])
T = api("GET", jp(JID, "tree"))[1]; T["blocks"][1]["samples"].append({"name": "bad", "files": ["gone.xlsx"], "slots": {"Nope": "x"}, "note": ""}); api("PUT", jp(JID, "tree"), T, claude=True)
s, ck = api("GET", jp(JID, "check")); pp = " | ".join(ck["problems"])
check("4 check_job names a sample whose file is missing, whose slot is not the card's and that has no note", "gone.xlsx" in pp and "no slot called Nope" in pp and "needs a note" in pp, pp)
T = api("GET", jp(JID, "tree"))[1]; T["blocks"][1]["samples"].pop(); api("PUT", jp(JID, "tree"), T, claude=True)
s, tg = api("GET", jp(JID, "tests/targets?cards=t_read&cards=t_label"), claude=True); tt = {t["id"]: t for t in tg["targets"]}
check("4 list_test_targets returns each tool step with does, slots, statuses, gives and samples", set(tt) == {"t_read", "t_label"} and tt["t_read"]["statuses"] == ["ok", "empty", "no_file"] and tt["t_read"]["gives"] == ["Summary", "Count"]
      and [x["name"] for x in tt["t_read"]["samples"]] == ["three orders", "header only"] and tt["t_read"]["samples"][0]["files"] == ["three.xlsx"] and "counts the orders" in tt["t_read"]["does"], tt["t_read"])
check("4 a fixed slot that holds a path is not shown with its value to the test writer", "D:" not in json.dumps(tt["t_read"]) and tt["t_read"]["slots"][0].get("holds"), tt["t_read"]["slots"])
check("4 the target does not carry tools.py or any code", "def " not in json.dumps(tt) and "zipfile" not in json.dumps(tt))
WR = [{"card": "t_read", "name": "three orders are counted", "sample": "three orders", "expect": {"status": "ok", "gives_includes": {"Summary": ["3 orders", "8 plants"], "Count": "3"}, "creates": ["summary.txt"], "file_includes": {"summary.txt": "3 orders"}}},
      {"card": "t_read", "name": "a header-only sheet is empty", "sample": "header only", "expect": {"status": "empty", "creates_nothing": True}},
      {"card": "t_read", "name": "no sheet there", "expect": {"status": "no_file", "creates_nothing": True}},
      {"card": "t_label", "name": "a name makes a label", "sample": "a name", "expect": {"status": "ok", "gives_includes": {"Label": "ANN LEE"}, "file_includes": {"label.txt": "Ship to: ANN LEE"}}},
      {"card": "t_label", "name": "spaces only is no name", "sample": "blanks", "expect": {"status": "no_name", "creates_nothing": True}},
      {"card": "t_label", "name": "no name at all", "expect": {"status": "no_name", "creates_nothing": True}}]
s, r = api("POST", jp(JID, "tests/save"), {"tests": WR[:2] + WR[3:]}, claude=True); check("4 save_tests refuses a tool step with only 2 tests and says so", s == 400 and "at least 3" in r["error"], r)
s, r = api("POST", jp(JID, "tests/save"), {"tests": WR}, claude=True); check("4 save_tests saves tool tests", s == 200 and r["per_card"] == {"t_read": 3, "t_label": 3}, r)
s, r = api("POST", jp(JID, "tests/run"), {"wait": True}); tot = r["totals"]
check("4 run: the planted bug is caught (header-only sheet is not 'empty'); everything else passes", s == 200 and tot["fail"] == 1 and tot["pass"] == 7, r)
s, f = api("GET", jp(JID, "tests/failures"), claude=True); fl = f["failing"]
check("4 read_failures: the failing tool test shows sample, expected, what the tool returned and why", len(fl) == 1 and fl[0]["given"]["sample"] == "header only" and "only the header row" in fl[0]["given"]["sample_note"] and "empty" in fl[0]["expected"]
      and 'status "ok"' in fl[0]["tool_returned"] and "not \"empty\"" in fl[0]["reason"], fl)
s, v = api("GET", jp(JID, "validity")); check("4 the job is not validated while a tool test fails", v["state"] == "not_validated" and "1 test fail" in v["label"], v)
import importlib; SV = None
msg_src = open(os.path.join(DASH, "server.py"), encoding="utf-8").read()
check("4 the fix message for a tool failure names the sample and the tool's return (source check)", "The tool returned:" in msg_src and "never the test" in msg_src)
# fix the tool: the same test now passes. Freshness: the tool's source is part of the fingerprint.
s, tv = api("GET", jp(JID, "tests")); check("4 results are current right now", not any(r["result_outdated"] for r in tv["tests"]), "")
open(os.path.join(jd4, "tools.py"), "w", encoding="utf-8").write(TOOLS4.replace("    n = len(rows)\n    if n <= 0:", "    n = len(rows)\n    if n <= 1:"))
s, tv = api("GET", jp(JID, "tests")); check("4 editing tools.py makes every tool result outdated (the tool's source is in the fingerprint)", all(r["result_outdated"] for r in tv["tests"] if r["kind"] == "tool"), [r["status"] for r in tv["tests"]])
s, v = api("GET", jp(JID, "validity")); check("4 ...and the validity line says stale, not validated", v["state"] == "stale", v)
s, r = api("POST", jp(JID, "tests/run"), {"wait": True}); check("4 after the fix every test passes", r["totals"]["pass"] == 8 and r["totals"]["fail"] == 0, r)
s, v = api("GET", jp(JID, "validity")); check("4 validated: smoke tests + 3 writer tests per tool step, one using a sample", v["state"] == "validated" and "8 tests passed" in v["label"] and "2 tool steps" in v["label"], v)
# a sample changes: results outdated
open(os.path.join(jd4, "samples", "t_read", "empty.xlsx"), "ab").write(b"")
SK.save_sample(jd4, "t_read", "empty.xlsx", sheets=[{"name": "Orders", "rows": [["Name", "Plants"], [None, None]]}])
s, tv = api("GET", jp(JID, "tests")); check("4 changing a sample file makes that card's results outdated", any(r["result_outdated"] for r in tv["tests"] if r["card"] == "t_read"), "")
# a test using a sample's name that is later removed -> stale (interface)
T = api("GET", jp(JID, "tree"))[1]; T["blocks"][1]["samples"].pop(); api("PUT", jp(JID, "tree"), T, claude=True)
s, tv = api("GET", jp(JID, "tests")); check("4 removing a sample makes the tests of that tool step stale (they are written again)", sum(1 for r in tv["tests"] if r["status"] == "stale") == 3, [r["status"] for r in tv["tests"]])
s, tg = api("GET", jp(JID, "tests/targets"), claude=True); check("4 ...and the step needs tests again", {t["id"]: t["needs_tests"] for t in tg["targets"]}["t_read"] is True, "")
# a dispute can only be raised on a writer test
s, r = api("POST", jp(JID, "tests/dispute"), {"id": "t-label-a-name-makes-a-label", "why": "x"}, claude=True); check("4 dispute_test works on a tool test", s == 200, r)
s, r = api("POST", jp(JID, "tests/dispute"), {"id": "smoke-t_label", "why": "x"}, claude=True); check("4 a program-made smoke test cannot be disputed", s == 400, r)
api("POST", jp(JID, "tests/dispute/resolve"), {"id": "t-label-a-name-makes-a-label", "action": "reject"})

# ======================================================== 5. no samples: validated with gaps
TOOLS5 = TOOLS4.replace("    n = len(rows)\n    if n <= 0:", "    n = len(rows)\n    if n <= 1:")
T5 = json.loads(json.dumps(T4)); T5["blocks"] = [T5["blocks"][0], T5["blocks"][2]]; T5["blocks"][0]["next"] = [{"to": "t_label"}]
J5 = "zz-tt-gaps"; jd5 = mkdir_job(J5, T5, TOOLS5)
api("POST", jp(J5, "tests/save"), {"tests": [{"card": "t_label", "name": "n%d" % i, "expect": e} for i, e in enumerate([{"status": "no_name", "creates_nothing": True}, {"status": "no_name"}, {"status_any": ["no_name", "ok"]}])], }, claude=True)
s, r = api("POST", jp(J5, "tests/run"), {"wait": True}); s, v = api("GET", jp(J5, "validity"))
check("5 a tool step with no samples and passing error-path tests reads 'validated with gaps', a distinct state", v["state"] == "validated_gaps" and v["label"].startswith("Validated with gaps: 1 tool step has no samples") and v["gaps"] == ["Write the label"], v)
s, tv = api("GET", jp(J5, "tests")); check("5 the Tests tab data says the step has no samples", tv["tool_cards"] == [{"id": "t_label", "name": "Write the label", "samples": 0, "uses_sample": 0}], tv["tool_cards"])
s, ck = api("GET", jp(J5, "check")); check("5 check_job warns that the step has no samples", any("no samples" in w for w in ck["warnings"]), ck["warnings"])
s, r = api("POST", jp(J5, "tests/save"), {"tests": [{"card": "t_label", "name": "n%d" % i, "expect": e} for i, e in enumerate([{"status": "no_name"}, {"status": "no_name"}])]}, claude=True); check("5 two tests are not enough for a tool step even with no samples", s == 400, r)

# ======================================================== 6. the guard hook and the page
guard = os.path.join(DASH, "claude_hook.py")
def hook(role, tool, inp, jd):
    r = subprocess.run([sys.executable, "-I", guard, jd, role], input=json.dumps({"tool_name": tool, "tool_input": inp, "cwd": jd}), capture_output=True, text=True, timeout=30); return r.returncode
J = lambda *p: os.path.join(jd4, *p)
check("6 hook: the builder may write a sample file under samples\\<card>\\", hook("build", "Write", {"file_path": J("samples", "t_read", "a.csv")}, jd4) == 0)
check("6 hook: ...but not directly under samples\\", hook("build", "Write", {"file_path": J("samples", "a.csv")}, jd4) == 2)
check("6 hook: ...a .. that lands in tests\\ is refused", hook("build", "Write", {"file_path": J("samples", "t_read", "..", "..", "tests", "x.json")}, jd4) == 2)
check("6 hook: ...a .. that lands outside the job is refused", hook("build", "Write", {"file_path": J("samples", "t_read", "..", "..", "..", "x.txt")}, jd4) == 2)
check("6 hook: the builder still cannot write into tests\\", hook("build", "Write", {"file_path": J("tests", "tests.json")}, jd4) == 2)
check("6 hook: the test writer cannot read a sample file directly (only read_sample)", hook("tests", "Read", {"file_path": J("samples", "t_read", "three.xlsx")}, jd4) == 2)
check("6 hook: the test writer cannot read tools.py or tree.json", hook("tests", "Read", {"file_path": J("tools.py")}, jd4) == 2 and hook("tests", "Read", {"file_path": J("tree.json")}, jd4) == 2)
check("6 hook: the test writer cannot list the samples folder", hook("tests", "Glob", {"pattern": "*", "path": J("samples")}, jd4) == 2)
import claude_tools as CT, types
CT.ARGS = types.SimpleNamespace(job=JID, port=PORT, role="tests"); os.environ["GAIATREE_TOKEN"] = TOKEN
out = CT.read_sample({"card": "t_read", "file": "three.xlsx"}); check("6 the test writer's read_sample tool returns the cells", "A2=Ann" in out, out)
try: CT.read_sample({"card": "t_read", "file": "../tools.py"}); ok = False
except CT.Fail: ok = True
check("6 ...and refuses a path that escapes", ok)
CT.TOOLS_NAMES = [t[0] for t in CT.TOOLS_TESTS]; check("6 test role has get_job, list_test_targets, read_sample, save_tests only", CT.TOOLS_NAMES == ["get_job", "list_test_targets", "read_sample", "save_tests"], CT.TOOLS_NAMES)
check("6 builder role has save_sample", "save_sample" in [t[0] for t in CT.TOOLS])
out = CT.save_sample({"card": "t_read", "file": "x/n.docx", "paragraphs": ["a", "b"]}); check("6 the builder's save_sample tool builds a .docx", "Saved the sample file x/n.docx" in out and os.path.isfile(J("samples", "t_read", "x", "n.docx")), out)
pg = raw("GET", "/")[2].decode("utf-8")
check("6 page: no innerHTML, tool tests listed with the sample, 'made by the program', samples in the card panel, validated with gaps", "innerHTML" not in pg and "made by the program" in pg and "samplesNode" in pg and "validated_gaps" in pg and "tool step - " in pg)
m = re.findall(r"<script>(.*?)</script>", pg, re.S); open(os.path.join(TMP, "p.js"), "w", encoding="utf-8").write(m[-1])
nr = subprocess.run(["node", "--check", os.path.join(TMP, "p.js")], capture_output=True, text=True); check("6 the page script parses (node --check)", nr.returncode == 0, nr.stderr[:300])
kit_all = "".join(open(os.path.join(POC, "kit", x), encoding="utf-8").read() for x in ("02_card_format.md", "03_building.md", "04_fixing.md")) + open(os.path.join(POC, "kit", "tests", "01_test_writer.md"), encoding="utf-8").read()
check("6 kit text: samples field, two samples per tool step, made-up data only, {samples} and {work}, expect forms, the fix rule", all(x in kit_all for x in ("Samples (`samples`: list", "at least two samples", "Made-up data only", "{samples}", "{work}", "gives_includes", "creates_nothing", "file_includes", "status_any", "Never fix the test")))
check("6 the program and kit hold no example job (no order, plant or label words)", not re.search(r"order sheet|plant|shipping label", kit_all + open(os.path.join(DASH, "testkit.py"), encoding="utf-8").read() + open(os.path.join(DASH, "samplekit.py"), encoding="utf-8").read(), re.I))

# ======================================================== hardening pass D: owned processes, Stop, output cap, gaps, path guard
import server as SV
SV.ARGS = types.SimpleNamespace(jobs=JOBS, tree=None, tools=None, runs=None, port=PORT)
r = smoke("net"); check("D A5 a smoke test whose tool raised an uncaught block for the network is a gap ('not exercised: needs a grant'), not a plain pass", r["outcome"] == "pass" and r.get("gap") == "not exercised: needs a grant", r)
r = smoke("in_"); check("D A5 an ordinary passing smoke test is not a gap", r["outcome"] == "pass" and not r.get("gap"), r)
fk = types.SimpleNamespace(id="zz-owner")
card_in = next(b for b in T2["blocks"] if b["id"] == "in_"); card_hang = next(b for b in T2["blocks"] if b["id"] == "hang")
r = TK.run_tool_test(jd2, tp2, card_in, TK.smoke_test(card_in), owner=SV.tool_owner(fk))
check("D A4 a tool test run through the owned-process mechanism works (and leaves nothing in the process list)", r["outcome"] == "pass" and not [k for k in SV.PROCS if k[0] == "zz-owner"], r)
seen = []
base_owner = SV.tool_owner(fk); own2 = dict(base_owner, track=lambda p: (seen.append(p), base_owner["track"](p))[1])
t0 = time.time(); flag = {"stop": False}
import threading as _th
_th.Timer(1.5, lambda: flag.update(stop=True)).start()
r = TK.run_tool_test(jd2, tp2, card_hang, TK.smoke_test(card_hang), timeout=60, stopped=lambda: flag["stop"], owner=own2)
check("D A4 Stop ends a running tool test at once (about 1.5 s, not the 60 s limit)", r.get("stopped") is True and time.time() - t0 < 15, (r, time.time() - t0))
check("D A4 ...and its process is gone and no longer listed", seen and seen[0].poll() is not None and not [k for k in SV.PROCS if k[0] == "zz-owner"], [p.poll() for p in seen])
recs = []
orig = SV._win_job
SV._win_job = lambda p: (recs.append(p), None)[1]
try:
    try: SV.spawn([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); failed = False
    except OSError: failed = True
finally: SV._win_job = orig
time.sleep(0.3)
check("D A4 when the child cannot be put in its Job Object the child is killed and the launch fails (nothing started)", failed and recs and recs[0].poll() is not None, (failed, [p.poll() for p in recs]))
p_ok = SV.spawn([sys.executable, "-c", "print('ran')"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL); out_ = p_ok.communicate(timeout=20)[0]
check("D A4 a normal child is made suspended, owned, then let run (it prints)", out_.strip() == b"ran", out_)
SV.kill_tree(p_ok)
FLOOD = "import sys\ndef flood(slots):\n    for _ in range(4000): sys.stdout.write('x' * 1000 + chr(10))\n    sys.stdout.flush()\n    return 'ok', {}\n"
jdf = mkdir_job("zz-tt-flood", tree_of([card_tool("fl", "flood", [W("@end", "ok")])]), FLOOD, {"allow": {}}); Tf = json.load(open(os.path.join(jdf, "tree.json")))
t0 = time.time(); r = TK.run_tool_test(jdf, os.path.join(jdf, "tree.json"), Tf["blocks"][0], TK.smoke_test(Tf["blocks"][0]), owner=SV.tool_owner(fk))
check("D B tool-test output is read with a cap: a tool that writes megabytes does not fill memory or hang the test", time.time() - t0 < 25 and r["outcome"] in ("pass", "fail"), (r, time.time() - t0))
shutil.rmtree(jdf, ignore_errors=True)
c_data = {"id": "dd", "label": "dd", "type": "tool", "tool": {"name": "ok_tool"}, "slots": [{"name": "Data file", "who": "fixed", "value": "Data Files" + chr(92) + "report.csv"}], "gives": [], "next": [W("@end", "ok")]}
sl = TK.resolve_slots(c_data, {"slots": {}}, None, "C:/sbx")
check("D A1 a fixed slot named like a plain label that holds 'Data Files\report.csv' is replaced by a path that does not exist", "_nothing_here" in sl["Data file"], sl)
r = run1("real", slots={"Notes file": "see C:/Windows/win.ini for it"}, expect={"status": "no_file"})
check("D A1 a real absolute path inside other text in a test's slot is refused before the tool runs", r["outcome"] == "fail" and "outside the sandbox" in r["reason"], r)
r = run1("real", slots={"Notes file": "\\\\server\\share\\x.txt"}, expect={"status": "no_file"})
check("D A1 a network path in a test's slot is refused", r["outcome"] == "fail" and "outside the sandbox" in r["reason"], r)
r = run1("real", slots={"Notes file": "..\\..\\real_notes.txt"}, expect={"status": "no_file"})
check("F A1 a relative path that climbs out of the sandbox in a path slot is refused before the tool runs", r["outcome"] == "fail" and "outside the sandbox" in r["reason"], r)
r = run1("real", slots={"Notes file": "work/not_there.txt"}, expect={"status": "no_file"})
check("F A1 a relative path that stays inside the sandbox is fine", r["outcome"] == "pass", r)
SB1 = os.path.join(TMP, "sbx")
e1 = R.slot_path_escapes({"a": "x/../../y", "b": "https://e.com/a/../b", "c": "sub/../ok.txt", "d": "plain words"}, SB1)
check("F A1 slot_path_escapes: a .. part is checked in any slot; a web address with .. and a path that comes back in are fine", e1 == ["a"] and R.slot_path_escapes({"p": "q/../../z", "q": "name.csv"}, SB1, ["q"]) == ["p"], e1)
# ======================================================== hardening pass E: tests that start from saved state (item 2) and the notes the test writer could not decide (item 1)
TE = '''
import os
def _w(): return os.path.join(os.path.dirname(os.path.abspath(__file__)), "work")
def read_saved(slots):
    p = os.path.join(_w(), "state", "list.csv")
    if not os.path.isfile(p): return "no_state", {"_note": "nothing saved"}
    rows = open(p).read().strip().splitlines()[1:]
    open(os.path.join(_w(), "report.txt"), "w").write("rows: %d" % len(rows))
    return "ok", {"Count": str(len(rows))}
def touch_saved(slots):
    p = os.path.join(_w(), "state", "list.csv")
    if not os.path.isfile(p): return "no_state", {}
    with open(p, "a") as f: f.write("c,3" + chr(10))
    return "ok", {}
def idle_tool(slots): return "ok", {}
'''
SAVED = [{"file": "list_two.csv", "to": "state/list.csv"}]
def e_cards():
    wf = fixed("Work folder", "work")
    return [card_tool("rd", "read_saved", [W("touch", "ok"), W("@ask", "no_state")], [wf], gives=["Count"], does="reads the saved list in the work folder and counts its rows",
                      samples=[{"name": "two rows saved", "files": [], "work": SAVED, "slots": {}, "note": "the saved list holds two rows"}, {"name": "nothing saved", "files": [], "slots": {}, "note": "no saved list"}]),
            card_tool("touch", "touch_saved", [W("idle", "ok"), W("@ask", "no_state")], [wf], does="adds a row to the saved list",
                      samples=[{"name": "two rows saved", "files": [], "work": SAVED, "slots": {}, "note": "the saved list holds two rows"}, {"name": "nothing saved", "files": [], "slots": {}, "note": "no saved list"}]),
            card_tool("idle", "idle_tool", [W("@end", "ok"), W("@ask", "anything else")], [wf], does="does nothing",
                      samples=[{"name": "two rows saved", "files": [], "work": SAVED, "slots": {}, "note": "the saved list holds two rows"}, {"name": "plain", "files": [], "slots": {}, "note": "nothing"}])]
def make_e(jid):
    d = mkdir_job(jid, tree_of(e_cards()), TE, {"allow": {}})
    for c in ("rd", "touch", "idle"): SK.save_sample(d, c, "list_two.csv", text="name,qty" + chr(10) + "a,1" + chr(10) + "b,2" + chr(10))
    return d
jdE = make_e("zz-tt-e"); tpE = os.path.join(jdE, "tree.json"); TEt = json.load(open(tpE))
def runE(cid, **t):
    c = next(b for b in TEt["blocks"] if b["id"] == cid); return TK.run_tool_test(jdE, tpE, c, dict({"card": cid, "sample": None, "slots": {}, "expect": {"status": "ok"}}, **t))
r = runE("rd", sample="two rows saved", expect={"status": "ok", "gives_includes": {"Count": "2"}, "creates": ["report.txt"], "file_includes": {"report.txt": "rows: 2"}})
check("E 2 a sample that starts with a saved file: the tool reads it (2 rows) and makes its report", r["outcome"] == "pass", r)
r = runE("rd", expect={"status": "no_state", "creates_nothing": True}); check("E 2 the same tool with no sample finds nothing saved and makes nothing", r["outcome"] == "pass", r)
r = runE("idle", sample="two rows saved", expect={"status": "ok", "creates_nothing": True}); check("E 2 creates_nothing judges only what the tool made: the saved file that was there first does not count", r["outcome"] == "pass", r)
r = runE("idle", sample="two rows saved", expect={"status": "ok", "creates": ["state/list.csv"]}); check("E 2 creates fails for a file that was already there and that the tool left alone", r["outcome"] == "fail" and "already there" in r["reason"], r)
r = runE("touch", sample="two rows saved", expect={"status": "ok", "creates": ["state/list.csv"], "file_includes": {"state/list.csv": "c,3"}}); check("E 2 a tool that changes the saved file counts as having made it (creates and file_includes pass)", r["outcome"] == "pass", r)
r = runE("touch", sample="two rows saved", expect={"status": "ok", "creates_nothing": True}); check("E 2 creates_nothing fails when the tool changed the saved file, and names it", r["outcome"] == "fail" and "state/list.csv" in r["reason"], r)
r = runE("idle", sample="two rows saved", expect={"status": "ok"}); check("E 2 the answer shows the work folder held only the files it started with", "only the files it started with" in r["answer"], r)
cE = next(b for b in TEt["blocks"] if b["id"] == "rd"); r = TK.run_tool_test(jdE, tpE, cE, TK.smoke_test(cE)); check("E 2 the program's smoke test still starts with an empty work folder", r["outcome"] == "pass" and "no_state" in r["answer"], r)
check("E 2 the sandboxes are removed", not [x for x in os.listdir(tempfile.gettempdir()) if x.startswith("gaiatree_tooltest_") and os.path.getmtime(os.path.join(tempfile.gettempdir(), x)) > time.time() - 120])
# the field is checked
Tw = json.load(open(tpE)); Pw, Ww = TK.sample_problems(Tw, jdE, {"read_saved", "touch_saved", "idle_tool"}); check("E 2 check: a good work list has no problem", not [p for p in Pw if "work" in p.lower()], Pw)
def probs(work, extra_card=None):
    T = json.loads(json.dumps(Tw)); T["blocks"][0]["samples"][0]["work"] = work
    return TK.sample_problems(T, jdE, {"read_saved", "touch_saved", "idle_tool"})[0]
for nm, work, frag in (("a stored file that is not there", [{"file": "gone.csv", "to": "a.csv"}], "not in samples"), ("a place that climbs out of the work folder", [{"file": "list_two.csv", "to": "../x.csv"}], "cannot start at"),
                       ("an absolute place", [{"file": "list_two.csv", "to": "C:/x.csv"}], "cannot start at"), ("a name the program keeps for itself", [{"file": "list_two.csv", "to": "runs/x.csv"}], "keeps for itself"),
                       ("a stored file that leaves the sample folder", [{"file": "../tools.py", "to": "a.csv"}], "refused"), ("two files at one place", [{"file": "list_two.csv", "to": "A.csv"}, {"file": "list_two.csv", "to": "a.csv"}], "two work files"),
                       ("more files than allowed", [{"file": "list_two.csv", "to": "f%d.csv" % i} for i in range(TK.MAX_WORK_FILES + 1)], "at most"), ("an entry that is a number", [5], "stored file name"), ("work that is not a list", {"a": 1}, "must be a list")):
    pp = probs(work); check("E 2 check refuses " + nm, any(frag in x for x in pp), pp)
check("E 2 a plain stored file name is the short form (it starts under the same name)", TK.work_entries(["a/b.csv"]) == [{"file": "a/b.csv", "to": "a/b.csv"}] and TK.work_entries([{"file": "a.csv"}]) == [{"file": "a.csv", "to": "a.csv"}])
big = os.path.join(jdE, "samples", "rd", "big.csv"); open(big, "wb").write(b"x" * (TK.MAX_WORK_BYTES + 1000))
pp = probs([{"file": "big.csv", "to": "big.csv"}]); check("E 2 check refuses work files larger than the limit together", any("larger than" in x for x in pp), pp)
os.remove(big)
# a bad entry at run time is a plain failure the builder can fix, never a crash
badc = json.loads(json.dumps(cE)); badc["samples"][0]["work"] = [{"file": "gone.csv", "to": "a.csv"}]
r = TK.run_tool_test(jdE, tpE, badc, {"card": "rd", "sample": "two rows saved", "slots": {}, "expect": {"status": "ok"}}); check("E 2 a stored file that is gone fails the test plainly", r["outcome"] == "fail" and "cannot be placed" in r["reason"], r)
badc["samples"][0]["work"] = [{"file": "list_two.csv", "to": "../escape.csv"}]
r = TK.run_tool_test(jdE, tpE, badc, {"card": "rd", "sample": "two rows saved", "slots": {}, "expect": {"status": "ok"}}); check("E 2 a place outside the work folder fails the test and nothing is written outside", r["outcome"] == "fail" and not os.path.exists(os.path.join(tempfile.gettempdir(), "escape.csv")), r)
# through the dashboard
make_e("zz-tt-e2"); JE = "zz-tt-e2"
s, r = api("POST", jp(JE, "samples/save"), {"card": "rd", "file": "saved.csv", "kind": "text", "text": "name,qty\nz,9\n", "to_work": "state/list.csv"}, claude=True)
check("E 2 save_sample with to_work gives back the entry to record on the sample", s == 200 and r.get("work_entry") == {"file": "saved.csv", "to": "state/list.csv"}, (s, r))
s, r = api("POST", jp(JE, "samples/save"), {"card": "rd", "file": "saved2.csv", "kind": "text", "text": "x", "to_work": "../x.csv"}, claude=True); check("E 2 save_sample refuses a to_work that leaves the work folder (and saves nothing)", s == 400 and "to_work" in r["error"] and not os.path.exists(os.path.join(JOBS, JE, "samples", "rd", "saved2.csv")), (s, r))
s, r = api("POST", jp(JE, "samples/save"), {"card": "rd", "file": "saved3.csv", "kind": "text", "text": "x", "to_work": "tools.py"}, claude=True); check("E 2 save_sample refuses a to_work that names a control file", s == 400 and "keeps for itself" in r["error"], (s, r))
Tj = json.load(open(os.path.join(JOBS, JE, "tree.json"))); Tj["blocks"][0]["samples"][0]["work"] = [{"file": "list_two.csv", "to": "state/list.csv"}]; Tj["rev"] = api("GET", jp(JE, "tree"))[1]["rev"]
s, r = api("PUT", jp(JE, "tree"), Tj, claude=True); check("E 2 a tree with a work list is saved", s == 200, r)
s, r = api("GET", jp(JE, "tests/targets?cards=rd&cards=touch&cards=idle"), claude=True); tg = {x["id"]: x for x in r["targets"]}
smp = {x["name"]: x for x in tg["rd"]["samples"]}
check("E 2 list_test_targets tells the test writer which samples start with saved work files", smp["two rows saved"].get("starts_with_saved_work_files") == ["state/list.csv"] and "starts_with_saved_work_files" not in smp["nothing saved"], smp)
s, r = api("GET", jp(JE, "samples/read?card=rd&file=list_two.csv"), claude=True)
check("E 2 read_sample says the file starts in the work folder, and where", s == 200 and r.get("starts_in_the_work_folder") == [{"sample": "two rows saved", "to": "state/list.csv"}] and "a,1" in r["text"], (s, r))
import claude_tools as CT
CT.ARGS = types.SimpleNamespace(job=JE, port=PORT, role="tests"); os.environ["GAIATREE_TOKEN"] = TOKEN
out = CT.read_sample({"card": "rd", "file": "list_two.csv"}); check("E 2 the test writer's read_sample tool shows it too", "already in the work folder as state/list.csv" in out and "two rows saved" in out, out)
out = CT.save_sample({"card": "rd", "file": "more.csv", "kind": "text", "text": "a", "to_work": "more/x.csv"}); check("E 2 the builder's save_sample tool tells it to add the entry to the work list, not the files", "work list" in out and "more/x.csv" in out, out)
check("E 2 the builder's save_sample has the to_work argument", "to_work" in [t for t in CT.TOOLS if t[0] == "save_sample"][0][2]["properties"])
s, ck = api("GET", jp(JE, "check")); check("E 2 check_job is clean about the work lists", not [p for p in ck["problems"] if "work" in p.lower() and "sample" in p.lower()], ck["problems"])
# the result goes outdated when the saved file's content changes
s, r = api("POST", jp(JE, "tests/save"), {"tests": [{"card": c, "name": "n%d" % i, "why": "x", "sample": sm, "expect": ex} for c, sm, ex, i in (
    ("rd", "two rows saved", {"status": "ok", "gives_includes": {"Count": "2"}}, 1), ("rd", None, {"status": "no_state", "creates_nothing": True}, 2), ("rd", "nothing saved", {"status": "no_state"}, 3),
    ("touch", "two rows saved", {"status": "ok", "file_includes": {"state/list.csv": "c,3"}}, 1), ("touch", None, {"status": "no_state"}, 2), ("touch", "nothing saved", {"status": "no_state", "creates_nothing": True}, 3),
    ("idle", "two rows saved", {"status": "ok", "creates_nothing": True}, 1), ("idle", None, {"status": "ok"}, 2), ("idle", "plain", {"status": "ok"}, 3))]}, claude=True)
check("E 2 the test writer's tests with saved-state samples are accepted", s == 200 and r["saved"] == 9, (s, r))
s, r = api("POST", jp(JE, "tests/run"), {"wait": True}); check("E 2 they run and pass through the dashboard", s == 200 and r["totals"]["fail"] == 0 and r["totals"]["pass"] == 12, r)
s, tv = api("GET", jp(JE, "tests")); check("E 2 nothing is outdated yet", not any(x["result_outdated"] for x in tv["tests"]), "")
open(os.path.join(JOBS, JE, "samples", "rd", "list_two.csv"), "w").write("name,qty\nq,0\n")
s, tv = api("GET", jp(JE, "tests")); check("E 2 changing the stored saved file makes that tool's results outdated", any(x["result_outdated"] for x in tv["tests"] if x["card"] == "rd"), "")

# ---- item 1: the builder answers the notes once per loop, then the writer rewrites the changed cards
import server as SV
SV.ARGS = types.SimpleNamespace(jobs=JOBS, tree=None, tools=None, runs=None, port=PORT)
JL = "zz-tt-loop"; make_e(JL); jl = SV.get_job(JL); tdL = SV.tests_dir(jl)
CALLS = []; WRITES = {"n": 0}
GOOD = {"rd": [("two rows saved", {"status": "ok", "gives_includes": {"Count": "2"}}), (None, {"status": "no_state", "creates_nothing": True}), ("nothing saved", {"status": "no_state"})],
        "touch": [("two rows saved", {"status": "ok", "file_includes": {"state/list.csv": "c,3"}}), (None, {"status": "no_state"}), ("nothing saved", {"status": "no_state", "creates_nothing": True})],
        "idle": [("two rows saved", {"status": "ok", "creates_nothing": True}), (None, {"status": "ok"}), ("plain", {"status": "ok"})]}
NOTES = {1: [{"card": "rd", "reason": "What happens when the saved list is empty?"}, {"card": "touch", "reason": "Does it add one row or many?"}], 2: [{"card": "touch", "reason": "Does it add one row or many?"}]}
def fake_pass(j, L, role, message):
    CALLS.append((role, message)); T = SV.load_tree(j)
    if role == "tests":
        WRITES["n"] += 1; infos = {i["id"]: i for i in TK.all_targets(T, TK.load(tdL), SV.tool_names(j))}
        tests = [{"card": c, "name": "case %d" % k, "why": "x", "sample": sm, "expect": ex} for c, rows in GOOD.items() for k, (sm, ex) in enumerate(rows)]
        res, errs = TK.save_batch(tdL, infos, tests, NOTES.get(WRITES["n"], []), T); assert not errs, errs
    elif role == "fix":   # the builder: makes rd say more (its does text, which the test writer sees), and only touches an unseen field of touch
        for b in T["blocks"]:
            if b["id"] == "rd": b["tool"]["does"] += ". Returns no_state when nothing is saved and ok with a count of 0 when the list has only a header"
            if b["id"] == "touch": b["remark"] = "adds exactly one row"
        SV.write_json_atomic(j.tree, T)
    return {"is_error": False, "stopped": False, "deadline": False, "cost": 0.01}, {}, "fake-" + str(len(CALLS))
def new_loop():
    return {"active": True, "stop": False, "st": None, "state": "running", "reason": None, "after_turn": None, "stage": None, "round": 0, "fix_rounds": 3, "stages": [], "failing": [], "counts": None, "problems": [],
            "passes": 0, "cost": 0.0, "started": "x", "ended": None, "untested": []}
orig_pass = SV.loop_pass; SV.loop_pass = fake_pass
try:
    L1 = new_loop(); SV.validate_loop(jl, L1)
    roles = [c[0] for c in CALLS]
    check("E 1a one loop: the test writer, then ONE builder pass for the notes, then the test writer again for the changed cards", roles == ["tests", "fix", "tests"], roles)
    msg = CALLS[1][1]
    check("E 1a the builder's message lists the open notes by card and says how to answer them", "What happens when the saved list is empty?" in msg and "Does it add one row or many?" in msg and "does text" in msg and "Fix the tool only if the card promised" in msg and "Do not change what a working tool does" in msg and '"rd"' in msg, msg)
    check("E 1a the writer's second message names the cards the builder changed (a card whose words changed but not its interface too)", "The builder changed these cards" in CALLS[2][1] and "touch" in CALLS[2][1] and "rd" in CALLS[2][1], CALLS[2][1])
    kinds = [g["kind"] for g in L1["stages"]]; check("E 1a the loop's list shows the notes pass as its own stage, between the two writing stages and before round 1", kinds[:4] == ["tests", "notes", "tests", "round"], kinds)
    ng = next(g for g in L1["stages"] if g["kind"] == "notes"); check("E 1a the notes stage says how many notes and which cards changed", ng["notes"] == 2 and sorted(ng["changed"]) == ["rd", "touch"], ng)
    sv = TK.load(tdL)["unsure"]; check("E 1a the note the writer wrote again stays open (and asked); the one it answered is gone", [u["reason"] for u in sv] == ["Does it add one row or many?"] and sv[0].get("asked") and not sv[0].get("settled"), sv)
    check("E 1a the loop ends not validated and says where to act", L1["state"] == "failing" and "see the Tests tab" in (L1["reason"] or ""), (L1["state"], L1["reason"]))
    # a second loop: the same note is not asked again; settling it gives validated with a gap
    CALLS.clear(); L2 = new_loop(); SV.validate_loop(jl, L2)
    check("E 1a a later loop does not ask the builder about a note it was already asked about", [c[0] for c in CALLS] == [] and L2["state"] == "failing", ([c[0] for c in CALLS], L2["state"], L2["reason"]))
    nid = TK.note_id(sv[0])
    s, r = api("POST", jp(JL, "tests/note/settle"), {"id": nid, "settled": True}); check("E 1b the user leaves the note untested", s == 200 and r["settled"] is True and r["settled_at"], (s, r))
    CALLS.clear(); L3 = new_loop(); SV.validate_loop(jl, L3)
    check("E 1b a settled note no longer blocks, but it is a gap: validated with gaps, and the line says 'left untested by you'", L3["state"] == "validated_gaps" and "left untested by you" in L3["reason"] and "Does it add one row or many?" in L3["reason"], (L3["state"], L3["reason"]))
    s, vv = api("GET", jp(JL, "validity")); check("E 1b the validity route says the same, and lists it among the gaps", vv["state"] == "validated_gaps" and any("left untested by you" in x for x in vv["gaps"]) and any(r_["key"] == "left_untested" for r_ in vv["reasons"]), vv)
    s, tv = api("GET", jp(JL, "tests")); n0 = tv["unsure"][0]
    check("E 1b the Tests view gives the note an id, the card's name (not its id), the reason and the time it was settled", n0["id"] == nid and n0["card_name"] == "touch" and n0["settled"] is True and n0["settled_at"] and n0["reason"].startswith("Does it add"), n0)
    s, r = api("POST", jp(JL, "tests/note/settle"), {"id": nid, "settled": False}); s2, vv = api("GET", jp(JL, "validity"))
    check("E 1b Reopen: the note blocks again", s == 200 and vv["state"] == "not_validated" and "could not decide: see the Tests tab" in vv["label"], vv)
    api("POST", jp(JL, "tests/note/settle"), {"id": nid, "settled": True})
    # the writer writes the same note again after a settle: it stays settled; a different reason is a new open note
    T_ = SV.load_tree(jl); infos = {i["id"]: i for i in TK.all_targets(T_, TK.load(tdL), SV.tool_names(jl))}
    tests = [{"card": c, "name": "again %d" % k, "why": "x", "sample": sm, "expect": ex} for c, rows in GOOD.items() for k, (sm, ex) in enumerate(rows)]
    TK.save_batch(tdL, infos, tests, [{"card": "touch", "reason": "  does it ADD one row   or many? "}], T_)
    u_ = TK.load(tdL)["unsure"]; check("E 1b the same card and reason written again stays settled (case and spacing do not matter)", len(u_) == 1 and u_[0].get("settled") and u_[0].get("settled_at"), u_)
    TK.save_batch(tdL, infos, tests, [{"card": "touch", "reason": "What if the saved list has a blank line?"}], T_)
    u_ = TK.load(tdL)["unsure"]; check("E 1b a new reason for the same card is a new note, open", len(u_) == 1 and not u_[0].get("settled"), u_)
    TK.save_batch(tdL, infos, tests, [{"card": "touch", "reason": "What if the saved list has a blank line?"}, {"card": "touch", "reason": "what if the saved list has a blank line?"}], T_)
    check("E 1b the same note twice in one save counts once", len(TK.load(tdL)["unsure"]) == 1, TK.load(tdL)["unsure"])
    for body, why in (({"id": "nope", "settled": True}, "an unknown note"), ({"id": nid, "settled": "yes"}, "a settled that is not true or false"), ({"settled": True}, "no id")):
        s, r = api("POST", jp(JL, "tests/note/settle"), body); check("E 1b the settle route refuses " + why, s == 400, (s, r))
    s, r = api("POST", jp(JL, "tests/note/settle"), {"id": nid, "settled": True}, claude=True); check("E 1b the Claude tools cannot settle a note", s == 403, (s, r))
    class Fk:
        def __init__(self, tok, cmd, path): self.headers = {"X-GaiaTree-Token": tok}; self.command = cmd; self.path = path
    SV.TEST_GRANTS["tok-e-settle"] = "x"   # a test writer's own token for job x, as a test pass gets one
    check("E 1b the test writer's token is refused for the settle route (and accepted for its own save route)", SV.H.token_ok(Fk("tok-e-settle", "POST", "/api/job/x/tests/note/settle")) is None and SV.H.token_ok(Fk("tok-e-settle", "POST", "/api/job/x/tests/save")) == "tests" and SV.H.token_ok(Fk(SV.TOKEN, "POST", "/api/job/x/tests/note/settle")) == "full", "")
    SV.TEST_GRANTS.pop("tok-e-settle", None)
finally:
    SV.loop_pass = orig_pass
# the wording of the validity label for open notes (1c) and the rule in the kit
shutil.rmtree(os.path.join(JOBS, JL), ignore_errors=True); shutil.rmtree(os.path.join(JOBS, JE), ignore_errors=True)
kit_e = open(os.path.join(POC, "kit", "04_fixing.md"), encoding="utf-8").read() + open(os.path.join(POC, "kit", "03_building.md"), encoding="utf-8").read() + open(os.path.join(POC, "kit", "tests", "01_test_writer.md"), encoding="utf-8").read()
check("E kit: the notes rule, the saved-work-file sample rule and the test writer's use of it are in the kit, in general words", all(x in kit_e for x in ("Notes from the test writer", "Fix the tool only if the card promised something the tool does not do", "to_work", "starts_with_saved_work_files", "only count what the tool itself made or changed")), "")
check("E kit: no example job in the new kit words", not re.search(r"order sheet|plant|shipping label|\bdating\b|\bcar upkeep\b", kit_e, re.I), "")
shutil.rmtree(jdE, ignore_errors=True)
if shutil.which("node"):   # the page's own functions for the notes, the waiting disputes, the loop screen, the test marks and the field labels
    pr = subprocess.run(["node", os.path.join(_gt.TESTS, "page_check_e.js"), os.path.join(DASH, "index.html")], capture_output=True, text=True, timeout=60)
    try: rows_e = json.loads(pr.stdout.strip().splitlines()[-1])
    except Exception: rows_e = [["page_check_e.js did not run", False, (pr.stdout + pr.stderr)[-300:]]]
    for n_, ok_, d_ in rows_e: check("E page " + n_, ok_, d_)
else: SKIPPED.append("E page checks"); print("skip  E page checks  <- node is not installed", flush=True)
if shutil.which("node"):   # pass I: the fill-in stop (questions, optional fields, the message box) and the Tests tab refresh
    pr = subprocess.run(["node", os.path.join(_gt.TESTS, "page_check_i.js"), os.path.join(DASH, "index.html")], capture_output=True, text=True, timeout=60)
    try: rows_i = json.loads(pr.stdout.strip().splitlines()[-1])
    except Exception: rows_i = [["page_check_i.js did not run", False, (pr.stdout + pr.stderr)[-300:]]]
    for n_, ok_, d_ in rows_i: check("I page " + n_, ok_, d_)
else: SKIPPED.append("I page checks"); print("skip  I page checks  <- node is not installed", flush=True)

# ======================================================== hardening pass H: the test writer must be able to read its targets however large the job is
# item 1: narrow replies (list_test_targets takes cards; with none it is a short index; a reply is never longer than about 20,000 characters)
def big_cards(n=60):
    cs = []
    for i in range(n):
        cs.append(card_tool("h%02d" % i, "fn_%02d" % i, [W("@end", "ok")], [fixed("Note", "x")], does=("reads the list of item %d and says how many rows it holds, " % i) * 12, gives=["Count"], label="Step number %d" % i))
    return cs
TH = "".join("def fn_%02d(slots): return 'ok', {}\n" % i for i in range(60))
JH = "zz-tt-h"; jdH = mkdir_job(JH, tree_of(big_cards()), TH, {"allow": {}}); jh = SV.get_job(JH); tdH = SV.tests_dir(jh)
all_h = TK.all_targets(SV.load_tree(jh), TK.load(tdH), SV.tool_names(jh)); ids_h = [t["id"] for t in all_h]
full_len = len(json.dumps({"targets": all_h}, indent=1, ensure_ascii=False))
check("H 1 the made-up job's full target list is larger than 30,000 characters (60 cards)", len(ids_h) == 60 and full_len > 30000, (len(ids_h), full_len))
s, ix = api("GET", jp(JH, "tests/targets"), claude=True)
check("H 1 list_test_targets with no cards is a short index of every target: id, name, kind, needs tests, current tests, and no detail", s == 200 and [t["id"] for t in ix["targets"]] == ids_h and all(set(t) == {"id", "name", "kind", "needs_tests", "tests_now"} for t in ix["targets"])
      and len(json.dumps(ix, indent=1)) < 12000 and ix["detail"] is False and "list_test_targets again" in ix["note"], (s, str(ix)[:300]))
s, one = api("GET", jp(JH, "tests/targets?cards=h07"), claude=True)
check("H 1 with one id the reply holds that card in full and nothing else", s == 200 and [t["id"] for t in one["targets"]] == ["h07"] and "reads the list of item 7" in one["targets"][0]["does"] and "not_included" not in one and one["detail"] is True, (s, str(one)[:300]))
s, two = api("GET", jp(JH, "tests/targets?cards=h09&cards=h03"), claude=True); check("H 1 several ids come back in the order asked", [t["id"] for t in two["targets"]] == ["h09", "h03"], [t["id"] for t in two["targets"]])
q_all = "tests/targets?" + "&".join("cards=" + i for i in ids_h)
s, big = api("GET", jp(JH, q_all), claude=True); got_ids = [t["id"] for t in big["targets"]]
check("H 1 asking for every card returns whole cards that fit in 20,000 characters, and names the ids to ask for next", s == 200 and 0 < len(got_ids) < 60 and len(json.dumps(big, indent=1, ensure_ascii=False)) <= 20000 and big["not_included"] == [i for i in ids_h if i not in got_ids]
      and all(i in big["note"] for i in big["not_included"][:3]) and "Call list_test_targets again" in big["note"], (s, len(got_ids), len(json.dumps(big, indent=1)), str(big.get("note"))[:200]))
s, nxt = api("GET", jp(JH, "tests/targets?" + "&".join("cards=" + i for i in big["not_included"])), claude=True)
check("H 1 asking again for the left-out ids goes on from there until every card has been read", s == 200 and nxt["targets"] and got_ids + [t["id"] for t in nxt["targets"]] + nxt.get("not_included", []) == ids_h, (len(nxt["targets"]), nxt.get("not_included")))
s, unk = api("GET", jp(JH, "tests/targets?cards=h01&cards=nope"), claude=True); check("H 1 an id that is not a target is named, the others still come", unk["unknown_ids"] == ["nope"] and [t["id"] for t in unk["targets"]] == ["h01"], unk)
# one card larger than the limit is still returned (a reply with nothing in it helps nobody), and says so by being alone
class_big = SV.load_tree(jh); class_big["blocks"][5]["tool"]["does"] = "y" * 30000; SV.write_json_atomic(jh.tree, class_big)
rr = SV.api_test_targets(jh, "cards=h05&cards=h06"); check("H 1 a single card that alone is over the limit is returned whole, and the next one is left for the next call", [t["id"] for t in rr["targets"]] == ["h05"] and rr["not_included"] == ["h06"], (len(rr["targets"]), rr.get("not_included")))
class_big["blocks"][5]["tool"]["does"] = "reads the list of item 5"; SV.write_json_atomic(jh.tree, class_big)
# the tool the test writer calls
CT.ARGS = types.SimpleNamespace(job=JH, port=PORT, role="tests"); os.environ["GAIATREE_TOKEN"] = TOKEN
t_ix = CT.list_test_targets({}); t_one = CT.list_test_targets({"cards": ["h02", "h04"]}); t_all = CT.list_test_targets({"cards": ids_h})
check("H 1 the tool: no cards gives the index; cards gives those cards; every reply is under 20,000 characters (as the tool prints it)", '"detail": false' in t_ix and '"does"' not in t_ix and '"id": "h02"' in t_one and '"id": "h04"' in t_one and '"does"' in t_one and max(len(t_ix), len(t_one), len(t_all)) <= 20000 and "not_included" in t_all, (len(t_ix), len(t_one), len(t_all)))
try: CT.list_test_targets({"cards": "h01"}); ok = False
except CT.Fail: ok = True
check("H 1 the tool refuses cards that is not a list of ids", ok)
lt = [t for t in CT.TOOLS_TESTS if t[0] == "list_test_targets"][0]
check("H 1 the tool's schema has a cards list of text, and its words say to ask for exactly the given ids and again for what was left out", lt[2]["properties"]["cards"]["items"] == {"type": "string"} and "exactly the ids you were given" in lt[1] and "ask again" in lt[1], lt[1][:200])
# the builder's tools: a reply above the limit is cut to whole rows with a pointer to the narrower call
d_ = {"window": 1, "cards": [{"id": "c%d" % i, "name": "n" * 60, "kind": "writes"} for i in range(600)]}
p1 = json.loads(CT.fit(d_, "cards", 0, "Call list_cards again with start {next}.")); p2 = json.loads(CT.fit(d_, "cards", len(p1["cards"]), "Call list_cards again with start {next}."))
check("H 1 builder tools: a long list is cut to whole rows under 20,000 characters and says how to go on (start N)", 0 < len(p1["cards"]) < 600 and len(CT.fit(d_, "cards", 0)) <= 20000 and ("start %d" % len(p1["cards"])) in p1["more"] and p2["cards"][0]["id"] == "c%d" % len(p1["cards"]), (len(p1["cards"]), p1.get("more")))
check("H 1 builder tools: a list that fits is returned as it was, with no 'more'", "more" not in json.loads(CT.fit({"cards": [{"id": "a"}]}, "cards", 0)))
CT.ARGS = types.SimpleNamespace(job=JH, port=PORT, role="build")
lc = json.loads(CT.list_cards({})); lc2 = json.loads(CT.list_cards({"start": 10}))
check("H 1 builder tools: list_cards still lists every card of a 60-card job, and start skips cards", len(lc["cards"]) == 60 and "more" not in lc and lc2["cards"][0]["id"] == "h10" and len(lc2["cards"]) == 50, (len(lc["cards"]), len(lc2["cards"])))
cj = CT.check_job({}); check("H 1 builder tools: check_job and read_failures keep working on a big job (replies under 20,000)", len(cj) <= 20000 and len(CT.read_failures({})) <= 20000, len(cj))
for nm in ("list_cards", "read_failures"): check("H 1 the builder's tool %s names its start argument" % nm, "start" in [t for t in CT.TOOLS if t[0] == nm][0][2]["properties"])

# item 2: every message the loop sends the test writer names the card ids and says to ask list_test_targets for exactly those
m1 = SV.tests_message(["a1", "b2"]); m2 = SV.tests_message(["b2"], ["b2"], True)
check("H 2 the message names the ids, tells the writer to call list_test_targets with exactly them, and what to do when a reply is cut", "a1, b2" in m1 and '["a1", "b2"]' in m1 and "list_test_targets" in m1 and "exactly these ids" in m1 and "never guess" in m1 and "call it again for those ids" in m1, m1)
check("H 2 a message to write again for cards the builder changed keeps its sentence, and a second ask says the first saved nothing", "The builder changed these cards" in m2 and m2.startswith("You saved no tests for these cards last time.") and '["b2"]' in m2, m2)
kit_h = open(os.path.join(POC, "kit", "tests", "01_test_writer.md"), encoding="utf-8").read()
check("H 2 the kit says to call list_test_targets with the ids, to ask again for fewer cards when a reply is cut, and never to guess an interface; no example job in it", "`cards`" in kit_h and "only those ids" in kit_h and "Never guess a card's interface" in kit_h and not re.search(r"order sheet|shipping label|\bdating\b|\bcar upkeep\b", kit_h, re.I), "")

# item 3: the loop says what happened when the test writer saved nothing for a card
JH3 = "zz-tt-h3"; make_e(JH3); jh3 = SV.get_job(JH3); tdH3 = SV.tests_dir(jh3)
CALLS = []; PLAN = {}   # call number -> the cards the fake test writer saves tests for in that call
def fake_h(j, L, role, message):
    CALLS.append((role, message)); T = SV.load_tree(j)
    if role == "tests":
        only = PLAN.get(sum(1 for c in CALLS if c[0] == "tests"), set(GOOD))
        infos = {i["id"]: i for i in TK.all_targets(T, TK.load(tdH3), SV.tool_names(j))}
        tests = [{"card": c, "name": "case %d" % k, "why": "x", "sample": sm, "expect": ex} for c, rows in GOOD.items() if c in only for k, (sm, ex) in enumerate(rows)]
        if tests: res, errs = TK.save_batch(tdH3, infos, tests, [], T); assert not errs, errs
    return {"is_error": False, "stopped": False, "deadline": False, "cost": 0.01}, {}, "fake-h-" + str(len(CALLS))
orig_pass_h, orig_view = SV.loop_pass, SV.claude_turn_view
SV.loop_pass = fake_h; SV.claude_turn_view = lambda j, tid, working, sub="turns": {"reply": "I will not guess how idle_tool answers.", "steps": [], "message": ""}
try:
    PLAN.update({1: {"rd", "touch"}, 2: {"idle"}}); LH = new_loop(); SV.validate_loop(jh3, LH)
    tg_ = [g for g in LH["stages"] if g["kind"] == "tests"]
    check("H 3 the loop sends the test writer a message naming all three cards, then asks again for the one it saved nothing for", [c[0] for c in CALLS][:2] == ["tests", "tests"] and all(i in CALLS[0][1] for i in ("rd", "touch", "idle")) and '["idle"]' in CALLS[1][1] and '"rd"' not in CALLS[1][1] and CALLS[1][1].startswith("You saved no tests"), [c[1][:120] for c in CALLS[:2]])
    check("H 3 the first writing stage says which card got none, with the writer's own reply, and counts only the tests saved in this pass", len(tg_) == 2 and tg_[0]["missing"] == ["idle"] and tg_[0]["count"] == 6 and tg_[0]["cards"] == 2 and tg_[0]["wanted"] == 3 and "will not guess" in tg_[0]["reply"], tg_[:1])
    check("H 3 the second pass saved the missing card: no 'missing' on it, 3 tests, and the loop went on to run the tests", "missing" not in tg_[1] and tg_[1]["count"] == 3 and tg_[1]["wanted"] == 1 and any(g["kind"] == "round" for g in LH["stages"]) and LH["state"] != "error", (tg_[1], LH["state"], LH["reason"]))
    shutil.rmtree(os.path.join(JOBS, JH3), ignore_errors=True); make_e(JH3); jh3 = SV.get_job(JH3); CALLS.clear(); PLAN.clear(); PLAN.update({1: {"rd", "touch"}, 2: {"rd"}}); LH2 = new_loop(); SV.validate_loop(jh3, LH2)
    check("H 3 still missing after the second ask: the loop ends with that reason and the writer's reply, runs no round, and does not call it finished", LH2["state"] == "error" and LH2["reason"].startswith("The test writer saved no tests for: idle.") and "will not guess" in LH2["reason"] and "asked twice" in LH2["reason"]
          and not any(g["kind"] == "round" for g in LH2["stages"]) and [c[0] for c in CALLS] == ["tests", "tests"], (LH2["state"], LH2["reason"], [c[0] for c in CALLS]))
    # old tests of a card must not be counted as this pass's: a card with current-looking tests from before, whose interface changed, and a pass that saves nothing
    shutil.rmtree(os.path.join(JOBS, JH3), ignore_errors=True); make_e(JH3); jh3 = SV.get_job(JH3); CALLS.clear(); PLAN.clear()
    Th = SV.load_tree(jh3); infos = {i["id"]: i for i in TK.all_targets(Th, TK.load(tdH3), SV.tool_names(jh3))}
    TK.save_batch(tdH3, infos, [{"card": c, "name": "old %d" % k, "why": "x", "sample": sm, "expect": ex} for c, rows in GOOD.items() for k, (sm, ex) in enumerate(rows)], [], Th)
    Th["blocks"][2]["tool"]["does"] = "does nothing, and now says so in other words"; SV.write_json_atomic(jh3.tree, Th); PLAN.update({1: set(), 2: set()}); LH3 = new_loop(); SV.validate_loop(jh3, LH3)
    g0 = [g for g in LH3["stages"] if g["kind"] == "tests"][0]
    check("H 3 the count is the tests saved in this pass: a card with old tests and a pass that saved nothing shows 0 (not the old 3)", g0["count"] == 0 and g0["cards"] == 0 and g0["missing"] == ["idle"] and LH3["state"] == "error", (g0, LH3["state"]))
finally:
    SV.loop_pass = orig_pass_h; SV.claude_turn_view = orig_view
pgH = open(os.path.join(DASH, "index.html"), encoding="utf-8").read()
check("H 3 the page shows 'The test writer saved no tests for: ...' with the writer's reply, and still never uses innerHTML", "The test writer saved no tests for: " in pgH and "g.missing" in pgH and "innerHTML" not in pgH, "")

# item 4: the test writer may read a saved tool reply of its own session, and nothing else outside its tests folder
CFG = os.path.join(TMP, "cfg_home"); PROJ = re.sub(r"[^A-Za-z0-9]", "-", os.path.join(jd4, "tests"))
def mk_saved(proj, sess, name="reply.txt", sub="tool-results"):
    d_ = os.path.join(CFG, "projects", proj, sess, sub); os.makedirs(d_, exist_ok=True); p_ = os.path.join(d_, name); open(p_, "w").write("a long reply"); return p_
def hook_s(tool, inp, session="sess-1", role="tests", env_cfg=True):
    body = {"tool_name": tool, "tool_input": inp, "cwd": os.path.join(jd4, "tests")}
    if session is not None: body["session_id"] = session
    r = subprocess.run([sys.executable, "-I", guard, jd4, role], input=json.dumps(body), capture_output=True, text=True, timeout=30, env=dict(os.environ, CLAUDE_CONFIG_DIR=CFG)); return r.returncode
mine_ = mk_saved(PROJ, "sess-1"); other_sess = mk_saved(PROJ, "sess-2"); other_proj = mk_saved(re.sub(r"[^A-Za-z0-9]", "-", os.path.join(JOBS, "zz-other", "tests")), "sess-1"); not_tr = mk_saved(PROJ, "sess-1", "notes.txt", "elsewhere")
check("H 4 hook: the test writer may Read a saved tool reply of its own session (project folder from the tests folder path, every other character a dash)", hook_s("Read", {"file_path": mine_}) == 0, mine_)
check("H 4 hook: ...and Grep and Glob inside that folder", hook_s("Grep", {"pattern": "long", "path": os.path.dirname(mine_)}) == 0 and hook_s("Glob", {"pattern": "*.txt", "path": os.path.dirname(mine_)}) == 0, "")
check("H 4 hook: another session's saved reply is refused", hook_s("Read", {"file_path": other_sess}) == 2, "")
check("H 4 hook: another project's saved reply is refused, even with the same session id", hook_s("Read", {"file_path": other_proj}) == 2, "")
check("H 4 hook: no session id in the call, or an odd one (a slash, a dot, a wildcard), means no saved reply can be read", hook_s("Read", {"file_path": mine_}, session=None) == 2 and all(hook_s("Read", {"file_path": mine_}, session=s_) == 2 for s_ in ("", "sess-1/..", "..", "sess-*", "sess-1 ", "sessé")), "")
check("H 4 hook: a file next to the tool-results folder of its own session is refused, and so is a .. out of it", hook_s("Read", {"file_path": not_tr}) == 2 and hook_s("Read", {"file_path": os.path.join(os.path.dirname(mine_), "..", "elsewhere", "notes.txt")}) == 2
      and hook_s("Read", {"file_path": os.path.join(os.path.dirname(mine_), "..", "..", "sess-2", "tool-results", "reply.txt")}) == 2, "")
check("H 4 hook: Grep of the whole projects folder, or of the session folder above tool-results, is refused", hook_s("Grep", {"pattern": "x", "path": os.path.join(CFG, "projects")}) == 2 and hook_s("Grep", {"pattern": "x", "path": os.path.dirname(os.path.dirname(mine_))}) == 2 and hook_s("Glob", {"pattern": "**/*.txt", "path": os.path.join(CFG, "projects", PROJ)}) == 2, "")
check("H 4 hook: the rest is as before (job files refused, its tests folder allowed, the builder unchanged, the test writer still cannot write)", hook_s("Read", {"file_path": os.path.join(jd4, "tools.py")}) == 2 and hook_s("Read", {"file_path": os.path.join(jd4, "tests", "tests.json")}) == 0 and hook_s("Write", {"file_path": mine_}) == 2 and hook_s("Read", {"file_path": os.path.join(jd4, "tools.py")}, role="build") == 0, "")
check("H 4 hook: a saved reply under the user's own claude folder of another kind (a transcript .jsonl beside the session) is refused", hook_s("Read", {"file_path": os.path.join(CFG, "projects", PROJ, "sess-1.jsonl")}) == 2, "")
shutil.rmtree(jdH, ignore_errors=True); shutil.rmtree(os.path.join(JOBS, JH3), ignore_errors=True); shutil.rmtree(CFG, ignore_errors=True)

# ======================================================== pass I: audit 4's validation items (A3 coverage, A4 deleted files, A5 notes without tests)
def model_tree(slots_by_card, request_cap=None):
    """a made-up tree for the checks below: an optional request card feeding the first write card; each card is (id, slots)"""
    blocks = []; cards = list(slots_by_card.items())
    for k, (cid, slots) in enumerate(cards):
        b = {"id": cid, "label": "Card " + cid, "type": "write", "playbook": "x", "instruction": "Write one short line.", "slots": slots, "next": [], "x": 1, "y": 1}
        blocks.append(b)
    if request_cap is not None: blocks.insert(0, {"id": "in", "label": "Request", "kind": "input", "value": "", "prefix": "", "cap": request_cap, "gives": ["Request"], "next": [{"to": cards[0][0]}], "x": 0, "y": 0})
    return {"title": "zz-i", "start": blocks[0]["id"], "rev": 1, "blocks": blocks}
def you(name, cap): return {"name": name, "who": "you", "send": True, "cap": cap}
def fixed_sent(name, value): return {"name": name, "who": "fixed", "value": value, "send": True, "cap": 50}
def tw(card, name, values=None, request=None, expect=None): return {"card": card, "name": name, "why": "x", "request": request, "values": values or {}, "expect": expect or {"max_words": 10}}
def targets_of(T, saved=None): return {t["id"]: t for t in TK.targets(T, saved or TK.load(tempfile.mkdtemp(prefix="gt_i_")))}

# A3: distinct inputs are counted after the caps (the same cut the runner makes), and a card with nothing that can vary needs one test
TI = model_tree({"vary": [you("Note", 2)], "const": [fixed_sent("Rule", "always the same")]})   # cap 2 tokens = 8 characters
infos = {i["id"]: i for i in TK.targets(T=TI, saved={"tests": [], "unsure": []})}
eight = [tw("vary", "n%d" % k, {"Note": "abcdefgh" + "x" * (k + 1)}) for k in range(8)]   # all differ only after the 8th character
c, un, errs = TK.validate(infos, eight, [], TI)
check("I A3 eight values that differ only beyond the slot's cap count as one input: the save is refused as too few", errs and "only 1 test" in errs[0], errs)
distinct = [tw("vary", "n%d" % k, {"Note": ("%d" % k) + "bcdefgh"}) for k in range(8)]
c, un, errs = TK.validate(infos, distinct, [], TI)
check("I A3 eight values that differ inside the cap are eight inputs", not errs and len(c) == 8, errs)
check("I A3 effective_key cuts a value to its cap the way the runner does (same key for the two cut-equal values, different for two that differ inside)", TK.effective_key(infos["vary"], eight[0]) == TK.effective_key(infos["vary"], eight[5]) and TK.effective_key(infos["vary"], distinct[0]) != TK.effective_key(infos["vary"], distinct[1]), "")
TIr = model_tree({"asked": []}, request_cap=3)   # the request is cut to 12 characters
infos_r = {i["id"]: i for i in TK.targets(T=TIr, saved={"tests": [], "unsure": []})}
rq = [tw("asked", "r%d" % k, request="twelve chars" + "-%d" % k) for k in range(8)]
c, un, errs = TK.validate(infos_r, rq, [], TIr)
check("I A3 the request is cut to the input card's cap before it is counted too", errs and "only 1 test" in errs[0], errs)
check("I A3 a card with no request and only fixed inputs says min_tests 1; a card with a slot to fill says 8", infos["const"]["min_tests"] == 1 and infos["vary"]["min_tests"] == TK.MIN_TESTS and infos["const"]["needs_tests"] is True, (infos["const"]["min_tests"], infos["vary"]["min_tests"]))
c, un, errs = TK.validate(infos, [tw("const", "only one")], [], TI)
check("I A3 one test is enough to save for a card whose input cannot vary", not errs and len(c) == 1, errs)
sv_td = tempfile.mkdtemp(prefix="gt_i_td_"); summ, errs = TK.save_batch(sv_td, infos, [tw("const", "only one")], [], TI)
inf2 = {i["id"]: i for i in TK.targets(TI, TK.load(sv_td))}
check("I A3 after that one test the fixed-input card no longer needs tests, and the other still does", inf2["const"]["needs_tests"] is False and inf2["const"]["tests_now"] == 1 and inf2["vary"]["needs_tests"] is True, (inf2["const"]["needs_tests"], inf2["vary"]["needs_tests"]))
vd = TK.validity(sv_td, TI, {}, None, None)
check("I A3 validation says in plain words that one test is enough for the fixed-input card and asks no more of it (only the other card is short)", vd["state"] == "not_validated" and not any(r["key"] == "too_few" and "Card const" in r["items"] for r in vd["reasons"]) and not any("Card const" in " ".join(r["items"]) and r["key"] == "no_tests" for r in vd["reasons"]), vd["reasons"])
vd0 = TK.validity(tempfile.mkdtemp(prefix="gt_i_td0_"), TI, {}, None, None); nt = [r for r in vd0["reasons"] if r["key"] == "no_tests"]
check("I A3 with no tests at all, the fixed-input card is listed with 'one test is enough' beside its name", nt and any("Card const (its input cannot change, so one test is enough)" in x for x in nt[0]["items"]) and any(x == "Card vary" for x in nt[0]["items"]), nt)
kit_i = open(os.path.join(POC, "kit", "tests", "01_test_writer.md"), encoding="utf-8").read()
check("I A3 the kit tells the test writer about min_tests 1 and about the cap", "`min_tests` 1" in kit_i and "past a slot's `cap`" in kit_i, "")

# A4: creates_nothing fails when the tool deleted a file that was there at the start
TOOLS_I = '''
import os
def _w(): return os.path.join(os.path.dirname(os.path.abspath(__file__)), "work")
def delete_saved(slots):
    p = os.path.join(_w(), "state", "list.csv")
    if os.path.isfile(p): os.remove(p)
    return "ok", {}
def keep_saved(slots): return "ok", {}
'''
def cards_i():
    wf = fixed("Work folder", "work"); sm = [{"name": "saved", "files": [], "work": [{"file": "list_two.csv", "to": "state/list.csv"}], "slots": {}, "note": "a saved list"}]
    return [card_tool("del", "delete_saved", [W("keep", "ok")], [wf], does="deletes the saved list", samples=sm), card_tool("keep", "keep_saved", [W("@end", "ok")], [wf], does="does nothing", samples=sm)]
jdI = mkdir_job("zz-tt-i", tree_of(cards_i()), TOOLS_I, {"allow": {}})
for c_ in ("del", "keep"): SK.save_sample(jdI, c_, "list_two.csv", text="name,qty" + chr(10) + "a,1" + chr(10))
tpI = os.path.join(jdI, "tree.json"); TIt = json.load(open(tpI))
def runI(cid, **t): return TK.run_tool_test(jdI, tpI, next(b for b in TIt["blocks"] if b["id"] == cid), dict({"card": cid, "sample": "saved", "slots": {}, "expect": {"status": "ok"}}, **t))
r = runI("del", expect={"status": "ok", "creates_nothing": True})
check("I A4 creates_nothing fails when the tool deleted a file that was there at the start, and names it", r["outcome"] == "fail" and "deleted" in r["reason"] and "state/list.csv" in r["reason"], r)
check("I A4 the answer shown says what was deleted", "deleted from the work folder: state/list.csv" in (r.get("answer") or ""), r.get("answer"))
r = runI("del", expect={"status": "ok"}); check("I A4 without creates_nothing the same deletion is not judged (the test asked only for the status)", r["outcome"] == "pass", r)
r = runI("keep", expect={"status": "ok", "creates_nothing": True}); check("I A4 a tool that leaves the saved file alone still passes creates_nothing", r["outcome"] == "pass", r)
r = runI("del", expect={"status": "ok", "creates": ["state/list.csv"]}); check("I A4 creates is unchanged: it still fails for a file the tool did not make (already there and then gone)", r["outcome"] == "fail", r)

# A5: a note is accepted on its own, and the job stays not validated while the tests are missing
TK_td = tempfile.mkdtemp(prefix="gt_i_n_")
summ, errs = TK.save_batch(TK_td, infos, [], [{"card": "vary", "reason": "the line says nothing about a blank note"}], TI)
check("I A5 a call with a note and no tests at all is accepted", not errs and summ and summ["saved"] == 0 and summ["unsure"] == 1, (summ, errs))
sv = TK.load(TK_td); check("I A5 the note is saved and open for the builder", len(sv["unsure"]) == 1 and sv["unsure"][0]["card"] == "vary" and not sv["unsure"][0].get("settled"), sv["unsure"])
c, un, errs = TK.validate(infos, [], [], TI); check("I A5 a call with neither tests nor notes is still refused", errs == ["Give a list of tests."], errs)
c, un, errs = TK.validate(infos, [tw("vary", "n%d" % k, {"Note": "%d" % k}) for k in range(3)], [{"card": "vary", "reason": "unclear"}], TI)
check("I A5 a card with a note may have fewer than the minimum tests in the same call (they are saved)", not errs and len(c) == 3 and len(un) == 1, errs)
c, un, errs = TK.validate(infos, [tw("vary", "n%d" % k, {"Note": "%d" % k}) for k in range(3)], [{"card": "const", "reason": "unclear"}], TI)
check("I A5 ...but a note about another card does not excuse it", errs and "only 3 test" in errs[0], errs)
vdn = TK.validity(TK_td, TI, {}, None, None)
check("I A5 with the tests missing the job is not validated and says the case is undecided", vdn["state"] == "not_validated" and any(r["key"] == "unsure" for r in vdn["reasons"]) and any(r["key"] == "no_tests" for r in vdn["reasons"]), vdn["reasons"])
# the loop: a note saved without tests is a result, so the builder is asked about it like any other
JI5 = "zz-tt-i5"; jd_i5 = mkdir_job(JI5, tree_of(e_cards()), TE, {"allow": {}})
for c_ in ("rd", "touch", "idle"): SK.save_sample(jd_i5, c_, "list_two.csv", text="name,qty" + chr(10) + "a,1" + chr(10) + "b,2" + chr(10))
ji5 = SV.get_job(JI5); tdI5 = SV.tests_dir(ji5); CALLS5 = []
def fake_i5(j, L, role, message):
    CALLS5.append((role, message)); T = SV.load_tree(j)
    if role == "tests":
        infos5 = {i["id"]: i for i in TK.all_targets(T, TK.load(tdI5), SV.tool_names(j))}
        tests = [{"card": c, "name": "case %d" % k, "why": "x", "sample": sm, "expect": ex} for c, rows in GOOD.items() if c != "idle" for k, (sm, ex) in enumerate(rows)]
        res, errs = TK.save_batch(tdI5, infos5, tests, [{"card": "idle", "reason": "the card does not say what a repeat does"}], T); assert not errs, errs
    return {"is_error": False, "stopped": False, "deadline": False, "cost": 0.01}, {}, "fake-i5-" + str(len(CALLS5))
orig_pass_i, orig_view_i = SV.loop_pass, SV.claude_turn_view
SV.loop_pass = fake_i5; SV.claude_turn_view = lambda j, tid, working, sub="turns": {"reply": "I could not decide idle.", "steps": [], "message": ""}
try:
    LI = new_loop(); SV.validate_loop(ji5, LI)
    tg5 = [g for g in LI["stages"] if g["kind"] == "tests"]
    check("I A5 the loop does not call a card with only a note 'missed' and does not ask the writer twice for it", len(tg5) == 1 and "missing" not in tg5[0] and tg5[0].get("noted_only") == ["idle"] and [c[0] for c in CALLS5].count("tests") == 1, (tg5, [c[0] for c in CALLS5]))
    check("I A5 the loop then hands the note to the builder like any other (a fix pass naming the note's words)", any(g["kind"] == "notes" and g["notes"] == 1 for g in LI["stages"]) and any(c[0] == "fix" and "does not say what a repeat does" in c[1] for c in CALLS5), ([g["kind"] for g in LI["stages"]], [c[0] for c in CALLS5]))
    check("I A5 and the job is not validated while idle has no tests", LI["state"] not in ("validated", "validated_gaps") and "idle" in " ".join(str(x) for x in (LI.get("reason") or "", LI.get("untested") or "")) or LI["state"] == "failing", (LI["state"], LI.get("reason")))
finally:
    SV.loop_pass = orig_pass_i; SV.claude_turn_view = orig_view_i
shutil.rmtree(jd_i5, ignore_errors=True); shutil.rmtree(jdI, ignore_errors=True)
# ======================================================== pass J: audit 5's coverage and note items
# J 2: coverage uses the runner's own preparation (cut to the cap, nothing stripped)
TJ = model_tree({"vary": [you("Note", 2)]})   # 8 characters
infJ = {i["id"]: i for i in TK.targets(T=TJ, saved={"tests": [], "unsure": []})}
lead = [tw("vary", "s%d" % k, {"Note": " " * k + "abcdefgh" + str(k)}) for k in range(8)]   # zero to seven leading spaces: eight different strings go to the model
c, un, errs = TK.validate(infJ, lead, [], TJ)
check("J 2 eight inputs that differ by leading spaces are sent as eight different texts, so they count as eight", not errs and len(c) == 8, errs)
share_ok = "prepare_sent" in open(os.path.join(POC, "runner.py"), encoding="utf-8").read() and "prepare_sent" in open(os.path.join(DASH, "testkit.py"), encoding="utf-8").read()
check("J 2 two inputs that are cut to the same text still count as one, and the key shares the runner's preparation function", TK.effective_key(infJ["vary"], tw("vary", "a", {"Note": "abcdefgh1"})) == TK.effective_key(infJ["vary"], tw("vary", "b", {"Note": "abcdefgh2"})) and share_ok, "")
# J 3: a slot is fixed by its own data, never by the label of the card it comes from
TJ3 = model_tree({"vary": [dict(you("Note", 50), **{"from": "src"})]})
TJ3["blocks"].append({"id": "src", "label": "fixed", "type": "write", "playbook": "x", "instruction": "Write one short line.", "slots": [], "next": [], "x": 2, "y": 2})
inf3 = {i["id"]: i for i in TK.targets(T=TJ3, saved={"tests": [], "unsure": []})}
check("J 3 a slot fed by a card named fixed can change: the card needs the full number of tests", inf3["vary"]["min_tests"] == TK.MIN_TESTS and inf3["vary"]["needs_tests"] is True, inf3["vary"])
c, un, errs = TK.validate(inf3, [tw("vary", "n%d" % k, {"Note": "v%d" % k}) for k in range(8)], [], TJ3)
check("J 3 ...eight different inputs are eight tests, and a value for the slot is required", not errs and len(c) == 8 and TK.validate(inf3, [tw("vary", "z", {})], [], TJ3)[2], errs)
check("J 3 a slot whose own data says fixed is still fixed (one test is enough)", infos["const"]["min_tests"] == 1, infos["const"]["min_tests"])
# J 4: a test that can no longer be prepared does not break the list
TJ4 = model_tree({"pk": [you("Items", 20)]}); TJ4["blocks"][0].update(type="pick", pick="data", next=[{"to": "@end"}])
infJ4 = {i["id"]: i for i in TK.targets(T=TJ4, saved={"tests": [], "unsure": []})}
old_t = dict(tw("pk", "old", {"Items": "1) abcdefgh"}), hash=infJ4["pk"]["interface_hash"], id="old-1")
TJ4["blocks"][0]["slots"][0]["cap"] = 2   # the cap is lowered: "1) abcdefgh" no longer fits as a first line (that changes the card, so the saved test is out of date)
try: tg = TK.targets(TJ4, {"tests": [old_t], "unsure": []}); ok4 = len(tg) == 1 and tg[0]["tests_now"] == 0
except Exception as ex: ok4 = False; tg = repr(ex)
check("J 4 after the cap is lowered the target list still works and the old test counts for nothing", ok4, tg)
same_hash = dict(old_t, hash=TK.ihash(TK.interface(TJ4, TJ4["blocks"][0])))   # a test whose hash is current but whose line cannot be prepared
try: tg = TK.targets(TJ4, {"tests": [same_hash], "unsure": []}); ok4b = len(tg) == 1 and tg[0]["tests_now"] == 0
except Exception as ex: ok4b = False; tg = repr(ex)
check("J 4 a current test that cannot be prepared is treated as out of date and does not raise", ok4b, tg)
infJ4b = {i["id"]: i for i in TK.targets(T=TJ4, saved={"tests": [], "unsure": []})}
try: c, un, errs = TK.validate(infJ4b, [tw("pk", "big", {"Items": "1) abcdefgh"})] * 1, [], TJ4); ok4c = bool(errs) and any("big" in e for e in errs)
except Exception as ex: ok4c = False; errs = repr(ex)
check("J 4 saving a test that cannot be prepared returns a plain problem naming the test instead of raising", ok4c, errs)
try: v4 = TK.validity(tempfile.mkdtemp(prefix="gt_j4_"), TJ4, {}, None, None); okv = isinstance(v4, dict)
except Exception as ex: okv = False; v4 = repr(ex)
check("J 4 validation keeps working", okv, v4)
# K B1: the row of such a test reads as out of date, with a plain line saying why
_load0 = TK.load; TK.load = lambda td_: {"tests": [same_hash], "unsure": []}
try: vk = TK.view(tempfile.mkdtemp(prefix="gt_k1_"), TJ4, {}); rk = vk["tests"][0]; okk = rk["status"] == "stale" and "no longer fits the card" in (rk.get("stale_why") or "") and vk["totals"]["stale"] == 1
except Exception as ex: okk = False; rk = repr(ex)
finally: TK.load = _load0
check("K B1 a current test whose input can no longer be prepared shows as out of date in the Tests view, with a line saying its input no longer fits the card", okk, rk)
# J 5: a note saved together with too few tool tests
okt = [{"sample": "s1", "expect": {"status": "ok"}}]
cj5, uj5, ej5 = TK.validate({"c": info}, [dict({"card": "c", "name": "n0"}, **okt[0])], [{"card": "c", "reason": "unsure what an empty file should give"}])
check("J 5 one valid tool test with a note for that tool is accepted, both are kept", not ej5 and len(cj5) == 1 and len(uj5) == 1 and uj5[0]["card"] == "c", ej5)
cj5b, uj5b, ej5b = TK.validate({"c": info}, [dict({"card": "c", "name": "n0"}, **okt[0])], [])
check("J 5 the same single tool test without a note is still refused as too few", ej5b and "at least 3" in ej5b[0], ej5b)
td5 = tempfile.mkdtemp(prefix="gt_j5_"); TKJ = {"c": dict(info, interface_hash="hJ5")}
sm5, er5 = TK.save_batch(td5, TKJ, [dict({"card": "c", "name": "n0"}, **okt[0])], [{"card": "c", "reason": "unsure what an empty file should give"}])
check("J 5 saving both works, and the card is still short of tests", not er5 and sm5 and sm5["saved"] == 1 and len(TK.load(td5)["unsure"]) == 1, (sm5, er5))

# B kit words: optional fields, ask only what the step needs, and no question before the step that makes its choices
k2 = open(os.path.join(POC, "kit", "02_card_format.md"), encoding="utf-8").read(); k3 = open(os.path.join(POC, "kit", "03_building.md"), encoding="utf-8").read()
check("I B1 the card format kit says what optional does (true or false, only a you slot, marked '(optional)', may stay empty, not asked again)", '"optional": true' in k2 and "(optional)" in k2 and "only on a `you` slot" in k2 and "does not ask for that slot again" in k2, "")
check("I B1 the building kit tells the builder to mark a slot optional when the step works without it and not to ask for more than the step needs", '"optional": true' in k3 and "do not ask for more than the step needs" in k3, "")
check("I B2 the building kit says never to ask the user to choose among things an earlier step has not found or shown yet, and to ask on a later card", "must not ask the user to choose among things an earlier step has not yet found or shown" in k3 and "on a later card, after the step that produces the choices" in k3, "")
check("I B1/B2 the new kit words give no example job", not re.search(r"order sheet|plant|shipping label|\bdating\b|\bcar upkeep\b", k2 + k3, re.I), "")

for d in (jd2, jd4, jd5): shutil.rmtree(d, ignore_errors=True)
shutil.rmtree(TMP, ignore_errors=True); shutil.rmtree(d1, ignore_errors=True)
print("\n%d checks, %d passed, %d failed, %d skipped" % (len(RES), sum(1 for r in RES if r[1]), sum(1 for r in RES if not r[1]), len(SKIPPED)))
_gt.stop_dashboard(_PROC); _gt.cleanup_temps()
sys.exit(0 if all(r[1] for r in RES) else 1)

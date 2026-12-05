# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Tests for the ready-made steps (steps.py): the three steps on their own, in a run (runner.py), in the tree check, in the test kit, on the dashboard and in the kit text.
# usage: python tests/test_steps.py
# Run alone, it starts its own dashboard on a free port with a temp jobs folder; run_all.py hands it one instead. No Claude pass, no model call, no phone.
import http.client, json, os, re, shutil, subprocess, sys, tempfile, threading, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _gt

POC = _gt.ROOT; DASH = os.path.join(POC, "dashboard")
PORT, JOBS, _PROC, _SETT = _gt.server_from_env_or_new()
if _SETT: os.environ["GAIATREE_SETTINGS"] = _SETT
sys.path.insert(0, POC); sys.path.insert(0, DASH)
import steps as ST, runner as R, treeutil as TU, testkit as TK
RES = []; SKIPPED = []
def check(name, ok, detail=""):
    RES.append((name, bool(ok), detail)); print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   <- " + str(detail)[:500]), flush=True)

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

TMP = tempfile.mkdtemp(prefix="gt_steps_")
def new_dir(name):
    d = os.path.join(TMP, name)
    if os.path.exists(d): shutil.rmtree(d)
    os.makedirs(d); return d

def ctx_for(jd, card="c1", state=None, today=None):
    c = R.step_ctx(jd, os.path.join(jd, "runs", "r"), card, state if state is not None else {})
    if today: c["today"] = today
    return c
def call(name, slots, settings, ctx): return ST.run(name, slots, settings, ctx)

# ======================================================== 1. the table, the kit and the code's own limits
src_steps = open(os.path.join(POC, "steps.py"), encoding="utf-8").read()
check("1 the ready-made steps are check_text, each, save_text and browser_read", list(ST.STEPS) == ["check_text", "each", "save_text", "browser_read"], list(ST.STEPS))
check("1 every step declares settings and statuses (and slots, except the web step, whose slots are the blanks of its address), each with a plain line", all((v["slots"] or v is ST.STEPS["browser_read"]) and v["settings"] and v["statuses"] and v["line"] and all(x["line"] for x in v["slots"] + v["settings"] + v["statuses"]) for v in ST.STEPS.values()))
check("1 every setting has a label, a known type and (for a choice) its choices", all(s["label"] and s["type"] in ("count", "text", "raw", "texts", "flag", "choice") and (s["type"] != "choice" or s["choices"]) for v in ST.STEPS.values() for s in v["settings"]))
check("1 the names the program keeps for itself match the engine's list (they cannot drift)", ST.RESERVED == R.CONTROL_NAMES, (ST.RESERVED ^ R.CONTROL_NAMES))
import ast
imports = {n.names[0].name.split(".")[0] for n in ast.walk(ast.parse(src_steps)) if isinstance(n, ast.Import)} | {n.module for n in ast.walk(ast.parse(src_steps)) if isinstance(n, ast.ImportFrom)}
check("1 steps.py uses the standard library only", imports <= {"datetime", "hashlib", "json", "os", "re", "urllib", "browser"}, imports)
check("1 steps.py has no em or en dash", "\u2014" not in src_steps and "\u2013" not in src_steps)
k2 = open(os.path.join(POC, "kit", "02_card_format.md"), encoding="utf-8").read(); k3 = open(os.path.join(POC, "kit", "03_building.md"), encoding="utf-8").read()
check("1 the kit's tables are the ones the table in steps.py makes (kit_markdown), so the two cannot drift", ST.kit_markdown() in k2 and "## Ready-made steps" in k2)
check("1 the kit still has its other sections after the tables (one-time steps, the ledger and limits; the form checks; what the tests see)", all(h in k2 for h in ("## One-time steps, the ledger and limits (enforced by the engine)", "## What the engine does", "## What the tests see")) and k2.index("## One-time steps") > k2.index(ST.kit_markdown()[:60]) and "done_by_user" in k2 and "max_steps" in k2, "")
check("1 every setting, status and slot name of every step is in the kit text", all(("`%s`" % x["name"]) in k2 for v in ST.STEPS.values() for x in v["slots"] + v["settings"] + v["statuses"]))
check("1 the building kit points to the ready-made steps before writing a tool, and for the hard rules, a list and saving text", all(x in k3 for x in ("@check_text", "@each", "@save_text", "see whether a ready-made step does it", "A ready-made step needs no samples", "a rule the settings cannot express", "`gave_up`")), "")
check("1 the kit still says a write card is never revisited without a counter and a limit", "never revisited without a counter and a fixed limit" in k3)
check("1 the new kit words give no example job and no dash", not re.search(r"order sheet|plant|shipping label|\bdating\b|\bcar upkeep\b", k2 + k3, re.I) and "\u2014" not in k2 + k3 and "\u2013" not in k2 + k3)
cat = ST.catalog()
check("1 the builder's list is made from the same table", [c["name"] for c in cat] == ["@check_text", "@each", "@save_text", "@browser_read"] and all(c["settings"] and c["statuses"] for c in cat))

# ======================================================== 2. @check_text on its own
J2 = new_dir("c2")
def ct(text, st=None, source=None, state=None):
    slots = {"Text": text}
    if source is not None: slots["Source"] = source
    return call("@check_text", slots, st or {}, ctx_for(J2, state=state if state is not None else {}))
check("2 text that breaks no rule is ok and handed on without the blank space around it", ct("  hello there \n", {"max_words": 5}) == ("ok", {"text": "hello there"}))
check("2 an empty text, or only blank space, is empty", ct("") == ("empty", {}) and ct("  \n ") == ("empty", {}) and call("@check_text", {}, {}, ctx_for(J2)) == ("empty", {}))
check("2 max_words names the count and the limit", ct("a b c d", {"max_words": 3}) == ("not_ok", {"reason": "it has 4 words and the most allowed is 3"}) and ct("a b c", {"max_words": 3})[0] == "ok")
check("2 max_chars", ct("abcdef", {"max_chars": 5}) == ("not_ok", {"reason": "it has 6 characters and the most allowed is 5"}) and ct("abcde", {"max_chars": 5})[0] == "ok")
check("2 max_lines", ct("a\nb\nc", {"max_lines": 2}) == ("not_ok", {"reason": "it has 3 lines and the most allowed is 2"}) and ct("a\nb", {"max_lines": 2})[0] == "ok")
check("2 must_contain: every text, capital letters count", ct("Hello world", {"must_contain": ["Hello", "world"]})[0] == "ok" and ct("hello world", {"must_contain": ["Hello"]}) == ("not_ok", {"reason": 'it does not contain "Hello"'}))
check("2 must_not_contain: any case, a text or a single character", ct("A DASH - here", {"must_not_contain": ["dash"]}) == ("not_ok", {"reason": 'it contains "dash", which is not allowed'}) and ct("a - b", {"must_not_contain": ["-"]})[0] == "not_ok" and ct("clean", {"must_not_contain": ["-", "dash"]})[0] == "ok")
check("2 must_start_with", ct("Dear x", {"must_start_with": "Dear"})[0] == "ok" and ct("x Dear", {"must_start_with": "Dear"}) == ("not_ok", {"reason": 'it must start with "Dear"'}))
check("2 must_not_end_with: a list", ct("end.", {"must_not_end_with": ["!", "."]}) == ("not_ok", {"reason": 'it must not end with "."'}) and ct("end", {"must_not_end_with": ["!", "."]})[0] == "ok")
check("2 numbers_from_source: a number not in the source is named", ct("It cost 45 and 12", {"numbers_from_source": True}, "paid 45") == ("not_ok", {"reason": "the number 12 is not in the source"}))
check("2 numbers_from_source: the same numbers pass, commas of thousands and decimals compare as written", ct("1,200 and 3.5 and 7", {"numbers_from_source": True}, "1200 then 3.5, also 7.")[0] == "ok")
SRC = "2) first note\n5) second note\n9) third note"
check("2 lines_match_source: one answer line for each numbered item, same numbers, same order, passes", ct("2) Dues, yes\n5) Events, no\n\n9) Other, no", {"lines_match_source": True}, SRC)[0] == "ok")
check("2 lines_match_source: a missing line, an extra line, a wrong number, a wrong order and an empty answer are each named", [ct(x, {"lines_match_source": True}, SRC) for x in ("2) a\n5) b", "2) a\n5) b\n9) c\n10) d", "2) a\n6) b\n9) c", "5) b\n2) a\n9) c", "2) a\n5)\n9) c")] == [("not_ok", {"reason": "it has 2 lines and the list has 3 items: answer one line for each item"}), ("not_ok", {"reason": "it has 4 lines and the list has 3 items: answer one line for each item"}), ("not_ok", {"reason": "line 2 must start with 5) and then the answer for that item"}), ("not_ok", {"reason": "line 1 must start with 2) and then the answer for that item"}), ("not_ok", {"reason": "line 2 must start with 5) and then the answer for that item"})])
check("2 lines_match_source: a source with no numbered lines, or no source, is refused and not passed", ct("1) a", {"lines_match_source": True}, "plain text")[0] == "not_ok" and ct("1) a", {"lines_match_source": True})[1] == {"reason": "the source has no numbered lines to answer"} and ct("1) a", {}, "plain text")[0] == "ok")
check("2 lines_match_source is a true-or-false setting", ST.setting_problems(ST.STEPS["check_text"], {"lines_match_source": True}) == [] and len(ST.setting_problems(ST.STEPS["check_text"], {"lines_match_source": "yes"})) == 1)
check("2 numbers_from_source: a number inside a longer number is not a match, and with no source every number is refused", ct("year 20", {"numbers_from_source": True}, "year 2024")[0] == "not_ok" and ct("only 3", {"numbers_from_source": True})[0] == "not_ok" and ct("no digits", {"numbers_from_source": True})[0] == "ok")
check("2 the first rule broken is the one named (the order of the table)", ct("one two three. Extra", {"max_words": 2, "must_not_contain": ["extra"]})[1]["reason"].startswith("it has 4 words"))
check("2 every status's values are plain text or numbers (they go in the ledger)", all(isinstance(v, (str, int)) for r in (ct("x y z", {"max_words": 2}), ct("x"), ct("")) for v in r[1].values()))
# the counter
stt = {}; got = [ct("a b c", {"max_words": 2}, state=stt)[0] for _ in range(4)]
check("2 tries defaults to 2: not_ok twice, then gave_up with the reason and the text, then the count starts again", got == ["not_ok", "not_ok", "gave_up", "not_ok"], got)
stt = {}; ct("a b c", {"max_words": 2}, state=stt); g = ct("a b c", {"max_words": 2}, state=stt); g = ct("a b c", {"max_words": 2}, state=stt)
check("2 gave_up gives reason and text", g == ("gave_up", {"reason": "it has 3 words and the most allowed is 2", "text": "a b c"}), g)
stt = {}; ct("a b c", {"max_words": 2}, state=stt); ok_ = ct("a b", {"max_words": 2}, state=stt)
check("2 ok resets the count", ok_[0] == "ok" and stt["fails"] == 0 and [ct("a b c", {"max_words": 2}, state=stt)[0] for _ in range(3)] == ["not_ok", "not_ok", "gave_up"], stt)
stt = {}; ct("a b c", {"max_words": 2}, state=stt); ct("", {"max_words": 2}, state=stt)
check("2 empty does not change the count", stt["fails"] == 1)
stt1, stt3 = {}, {}
check("2 tries 1 gives up on the second failure and tries 3 on the fourth", [ct("a b c", {"max_words": 2, "tries": 1}, state=stt1)[0] for _ in range(2)] == ["not_ok", "gave_up"] and [ct("a b c", {"max_words": 2, "tries": 3}, state=stt3)[0] for _ in range(4)] == ["not_ok", "not_ok", "not_ok", "gave_up"])
a1, a2 = {}, {}; ct("a b c", {"max_words": 2}, state=a1)
check("2 the count belongs to its card's state: another card's count is not touched", a2 == {} and a1["fails"] == 1)
# settings
spec = ST.STEPS["check_text"]
check("2 no settings at all is allowed (only the defaults)", ST.setting_problems(spec, None) == [] and ST.setting_problems(spec, {}) == [])
for nm, bad in (("unknown setting", {"max_word": 3}), ("count as text", {"max_words": "3"}), ("count as true", {"max_words": True}), ("count below 1", {"max_words": 0}), ("list as text", {"must_contain": "x"}), ("empty list", {"must_not_contain": []}),
                ("list with a number", {"must_contain": [1]}), ("flag as text", {"numbers_from_source": "yes"}), ("start as list", {"must_start_with": ["a"]}), ("tries too big", {"tries": 21}), ("set is not an object", [1])):
    p = ST.setting_problems(spec, bad)
    check("2 settings refused, in plain words: " + nm, len(p) >= 1 and all(isinstance(x, str) and x[0].islower() for x in p), p)
try: ct("x", {"max_words": "x"}); raised = False
except ST.StepError as e: raised = "max_words" in str(e)
check("2 running with a wrong setting raises StepError naming it", raised)

# ======================================================== 3. @each on its own
J3 = new_dir("c3")
def ea(items, st=None, state=None, card="e1", jd=None): return call("@each", {"List": items}, st or {}, ctx_for(jd or J3, card=card, state=state))
state = {}; seen = []
LST = "1) alpha\n2) beta\n\n  gamma  \n"
while True:
    r = ea(LST, state=state); seen.append(r)
    if r[0] != "item": break
check("3 items come one at a time, the number and its bracket are taken off, blank lines are ignored", seen[:3] == [("item", {"item": "alpha", "number": 1, "left": 2}), ("item", {"item": "beta", "number": 2, "left": 1}), ("item", {"item": "gamma", "number": 3, "left": 0})], seen)
check("3 after the last item the step says done, with the count handled and none left", seen[3] == ("done", {"count": 3, "left": 0}) and len(seen) == 4, seen)
check("3 an empty list, or only blank lines, is empty", ea("") == ("empty", {}) and ea("  \n\n 3) \n") == ("empty", {}) and call("@each", {}, {}, ctx_for(J3)) == ("empty", {}))
state = {}; r = [ea("a\nb\nc\nd\ne", {"max_items": 2}, state) for _ in range(3)]
check("3 max_items stops the walk and says how many were handed out and how many were not reached", [x[0] for x in r] == ["item", "item", "done"] and r[2] == ("done", {"count": 2, "left": 3}), r)
state = {}; ea("a\nb", state=state); r = ea("x\ny\nz", state=state)
check("3 a different list starts over", r == ("item", {"item": "x", "number": 1, "left": 2}), r)
state = {}; r = [ea("a\nb", state=state)[0] for _ in range(3)] + [ea("a\nb", state=state)[0]]
check("3 after done the walk can start again on the same list (with skip_done no)", r == ["item", "item", "done", "item"], r)
check("3 a list of a hundred and more is cut by max_items alone: 100 is the most allowed and 101 is refused", ST.setting_problems(ST.STEPS["each"], {"max_items": 100}) == [] and len(ST.setting_problems(ST.STEPS["each"], {"max_items": 101})) == 1 and len(ST.setting_problems(ST.STEPS["each"], {"max_items": 0})) == 1)
check("3 skip_done accepts no, run and job only", all(ST.setting_problems(ST.STEPS["each"], {"skip_done": v}) == [] for v in ("no", "run", "job")) and len(ST.setting_problems(ST.STEPS["each"], {"skip_done": "forever"})) == 1)
# hand_out all: several items together
state = {}; got = [ea("a\nbb\nccc", {"hand_out": "all"}, state) for _ in range(2)]
check("3 hand_out all: every item goes out together as numbered lines, then done with the count", got == [("item", {"item": "1) a\n2) bb\n3) ccc", "number": 1, "left": 0}), ("done", {"count": 3, "left": 0})], got)
big = "\n".join("item %02d %s" % (i, "x" * 90) for i in range(1, 8))
state = {}; got = []
for _ in range(9):
    r = ea(big, {"hand_out": "all", "max_chars": 200}, state); got.append(r)
    if r[0] != "item": break
check("3 hand_out all: a list that does not fit max_chars goes out in several hand-outs of whole items, in order, none cut and none twice", [x[0] for x in got] == ["item"] * 7 + ["done"] and [x[1]["number"] for x in got[:7]] == list(range(1, 8)) and all(x[1]["item"] == "%d) item %02d %s" % (n + 1, n + 1, "x" * 90) for n, x in enumerate(got[:7])) and got[7] == ("done", {"count": 7, "left": 0}), got)
state = {}; got = [ea("\n".join("n%d" % i for i in range(1, 11)), {"hand_out": "all", "max_chars": 200}, state) for _ in range(2)]
check("3 hand_out all: as many whole items as fit go together, and left counts what comes after the last of them", got[0][1]["item"].splitlines()[0] == "1) n1" and len(got[0][1]["item"].splitlines()) == 10 and got[0][1]["left"] == 0 and got[1][0] == "done", got)
state = {}; got = [ea("a\nb\nc\nd\ne", {"hand_out": "all", "max_items": 2}, state) for _ in range(2)]
check("3 hand_out all: max_items still counts items, not hand-outs", got[0] == ("item", {"item": "1) a\n2) b", "number": 1, "left": 3}) and got[1] == ("done", {"count": 2, "left": 3}), got)
state = {}; got = [ea("a\nb\na\nc", {"hand_out": "all", "skip_done": "run"}, state) for _ in range(2)]
check("3 hand_out all with skip_done run: an item listed twice is handed out once and the walk ends", got[0][1]["item"] == "1) a\n2) b\n4) c" and got[1] == ("done", {"count": 3, "left": 0}), got)
state = {}; r1 = ea("p\nq", {"hand_out": "all", "skip_done": "run"}, state); r2 = ea("p\nq", {"hand_out": "all", "skip_done": "run"}, state); r3 = ea("p\nq", {"hand_out": "all", "skip_done": "run"}, state)
check("3 hand_out all with skip_done run: once the run came back, every item of the hand-out counts as finished and is not handed out again", r1[0] == "item" and r2 == ("done", {"count": 2, "left": 0}) and r3 == ("done", {"count": 0, "left": 0}), [r1, r2, r3])
Jb = new_dir("c3b"); state = {}; r1 = ea("u\nv\nw", {"hand_out": "all", "skip_done": "job"}, state, "eb", Jb); r2 = ea("u\nv\nw", {"hand_out": "all", "skip_done": "job"}, state, "eb", Jb)
r3 = ea("u\nv\nw\nx", {"hand_out": "all", "skip_done": "job"}, {}, "eb", Jb)
check("3 hand_out all with skip_done job: every item of a finished hand-out is in the job's done-list, and a later run gets only the new one", r1[1]["item"] == "1) u\n2) v\n3) w" and r2[0] == "done" and r3 == ("item", {"item": "4) x", "number": 4, "left": 0}), [r1, r2, r3])
state = {}; r1 = ea("one\ntwo", state=state); st2 = dict(state)
check("3 hand_out one is the default and nothing about it changed: one item, its plain text, and no hand-out list kept in the state", r1 == ("item", {"item": "one", "number": 1, "left": 1}) and "batch" not in st2, [r1, st2])
check("3 hand_out accepts one and all only, and max_chars 200 to 200000", all(ST.setting_problems(ST.STEPS["each"], {"hand_out": v}) == [] for v in ("one", "all")) and len(ST.setting_problems(ST.STEPS["each"], {"hand_out": "some"})) == 1 and ST.setting_problems(ST.STEPS["each"], {"max_chars": 200}) == [] and len(ST.setting_problems(ST.STEPS["each"], {"max_chars": 199})) == 1 and len(ST.setting_problems(ST.STEPS["each"], {"max_chars": 200001})) == 1)
a96 = "a" * 96; b97 = "b" * 97   # "1) " and 96 letters, a line break, "2) " and 97 letters: exactly 200 characters
r = ea(a96 + "\n" + b97, {"hand_out": "all", "max_chars": 200}, {})
check("3 hand_out all: items that fill max_chars exactly go out together (no line break is counted after the last item)", r[0] == "item" and len(r[1]["item"]) == 200 and r[1]["left"] == 0, r)
r = ea(a96 + "\n" + b97 + "c", {"hand_out": "all", "max_chars": 200}, {})
check("3 hand_out all: one character more and the second item waits for the next hand-out, and left counts it", r == ("item", {"item": "1) " + a96, "number": 1, "left": 1}), r)
state = {}; r1 = ea("x" * 500 + "\nshort", {"hand_out": "all", "max_chars": 200}, state); r2 = ea("x" * 500 + "\nshort", {"hand_out": "all", "max_chars": 200}, state)
check("3 hand_out all: an item longer than max_chars goes out alone and whole, and the next hand-out carries on after it", r1 == ("item", {"item": "1) " + "x" * 500, "number": 1, "left": 1}) and r2 == ("item", {"item": "2) short", "number": 2, "left": 0}), [r1, r2])
state = {}; r1 = ea("a\nb\nc", {"hand_out": "all", "skip_done": "run"}, state); r2 = ea("a\nb\nc\nd", {"hand_out": "all", "skip_done": "run"}, state)
check("3 hand_out all: a list that changed before the run came back starts over, and the hand-out that was out is not counted as finished", r2 == ("item", {"item": "1) a\n2) b\n3) c\n4) d", "number": 1, "left": 0}), [r1, r2])
state = {}; got = [ea("\n".join("n%d" % i for i in range(1, 31)), {"hand_out": "all", "max_items": 30, "max_chars": 200}, state) for _ in range(2)]
check("3 hand_out all: a hand-out that holds part of the list says how many items come after its last one", got[0][0] == "item" and got[0][1]["number"] == 1 and got[0][1]["left"] == 30 - len(got[0][1]["item"].splitlines()) and 1 < len(got[0][1]["item"].splitlines()) < 30 and got[1][1]["number"] == len(got[0][1]["item"].splitlines()) + 1, got)
check("3 max_chars accepts 200000 and refuses 200001", ST.setting_problems(ST.STEPS["each"], {"max_chars": 200000}) == [] and len(ST.setting_problems(ST.STEPS["each"], {"max_chars": 200001})) == 1, "")
# skip_done run
state = {}; got = []
for _ in range(5):
    r = ea("a\nb\na\nc", {"skip_done": "run"}, state); got.append(r)
check("3 skip_done run: an item finished earlier in the run is not handed out again, and numbers keep their place", [x[1].get("item") for x in got[:3]] == ["a", "b", "c"] and got[1][1]["number"] == 2 and got[2][1]["number"] == 4 and got[3] == ("done", {"count": 3, "left": 0}), got)
# skip_done job
J3b = new_dir("c3b"); path = os.path.join(J3b, ST.EACH_DONE_FILE)
st1 = {}; r1 = ea("a\nb\nc", {"skip_done": "job"}, st1, jd=J3b)
check("3 skip_done job: handing out an item writes nothing (it is not finished yet)", r1[0] == "item" and not os.path.exists(path), os.listdir(J3b))
r2 = ea("a\nb\nc", {"skip_done": "job"}, st1, jd=J3b); lines = open(path, encoding="utf-8").read().splitlines()
check("3 skip_done job: when the run comes back the item is written to the job's own file, once, under the ledger's kind of lock", len(lines) == 1 and r2[1]["item"] == "b" and os.path.exists(path + ".lock"), lines)
rec = json.loads(lines[0])
check("3 the done-list holds the card and a hash, not the text of the item, and is in the job folder, not the work folder", rec["card"] == "e1" and rec["item"] == __import__("hashlib").sha256(b"a").hexdigest() and "work" not in os.listdir(J3b))
st2 = {}; r3 = ea("a\nb\nc", {"skip_done": "job"}, st2, jd=J3b)
check("3 skip_done job: a new run skips what an earlier run finished, and hands out the item that was only started", r3 == ("item", {"item": "b", "number": 2, "left": 1}), r3)
r4 = ea("a\nb\nc", {"skip_done": "job"}, st2, jd=J3b); r5 = ea("a\nb\nc", {"skip_done": "job"}, st2, jd=J3b); r6 = ea("a\nb\nc", {"skip_done": "job"}, {}, jd=J3b)
check("3 ...and after all three are finished any new run is done at once, with none handed out", r4[1]["item"] == "c" and r5 == ("done", {"count": 2, "left": 0}) and r6 == ("done", {"count": 0, "left": 0}), (r4, r5, r6))
r7 = call("@each", {"List": "a\nb\nc"}, {"skip_done": "job"}, ctx_for(J3b, card="e2", state={}))
check("3 the done-list is kept per card: another card sees none of it", r7[0] == "item" and r7[1]["item"] == "a", r7)
check("3 skip_done no ignores the done-list that is there", ea("a\nb\nc", {"skip_done": "no"}, jd=J3b)[1]["item"] == "a")
open(path, "a", encoding="utf-8").write('{"half written')
check("3 a half-written last line in the done-list is ignored", ea("a\nb\nc", {"skip_done": "job"}, {}, jd=J3b) == ("done", {"count": 0, "left": 0}))
# two processes finishing items at the same moment
J3c = new_dir("c3c"); runner_code = '''
import sys, json
sys.path.insert(0, %r); sys.dont_write_bytecode = True
import runner as R, steps as ST
who = sys.argv[1]; jd = sys.argv[2]; items = "\\n".join("%%s-%%d" %% (who, i) for i in range(40))
state = {}
while True:
    r = ST.run("@each", {"List": items}, {"skip_done": "job", "max_items": 100}, R.step_ctx(jd, jd, "e1", state))
    if r[0] != "item": break
''' % POC
open(os.path.join(TMP, "two.py"), "w").write(runner_code)
ps = [subprocess.Popen([sys.executable, os.path.join(TMP, "two.py"), w, J3c], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for w in "AB"]
outs = [p.communicate(timeout=120) for p in ps]
rows = [l for l in open(os.path.join(J3c, ST.EACH_DONE_FILE), encoding="utf-8").read().splitlines()]
ok_rows = []
for l in rows:
    try: ok_rows.append(json.loads(l))
    except Exception: pass
check("3 two processes writing the done-list at once: every line is whole and all 80 items are there", all(p.returncode == 0 for p in ps) and len(rows) == len(ok_rows) == 80 and len({r["item"] for r in ok_rows}) == 80, (outs, len(rows), len(ok_rows)))

# ======================================================== 4. @save_text on its own
J4 = new_dir("c4"); WK = os.path.join(J4, "work")
def sv(text, st, extra=None, wf="work", today="2026-12-04"):
    slots = dict({"Text": text, "Work folder": wf}, **(extra or {}))
    return call("@save_text", slots, st, ctx_for(J4, today=today))
def files(root=WK):
    out = []
    for dp, dn, fn in os.walk(root):
        for f in fn: out.append(os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/"))
    return sorted(out)
r = sv("first line", {"file": "notes/{Topic}-{date}.txt"}, {"Topic": "Q&A: a/b?  c_d-e"})
check("4 saved: the blank is cleaned to letters, digits, space, - and _, {date} is today, the folders are made and the path is relative to the work folder", r == ("saved", {"file": "notes/QA ab  c_d-e-2026-12-04.txt"}) and files() == ["notes/QA ab  c_d-e-2026-12-04.txt"], (r, files()))
p1 = os.path.join(WK, "notes", "QA ab  c_d-e-2026-12-04.txt")
check("4 the file holds the text and one line break (the default ending)", open(p1, "rb").read() == b"first line\n")
r = sv("second", {"file": "notes/{Topic}-{date}.txt"}, {"Topic": "Q&A: a/b?  c_d-e"})
check("4 mode new (the default) refuses when the file is there and writes nothing", r[0] == "exists" and r[1]["file"].startswith("notes/") and open(p1, "rb").read() == b"first line\n", r)
r = sv("more", {"file": "notes/{Topic}-{date}.txt", "mode": "append"}, {"Topic": "Q&A: a/b?  c_d-e"})
check("4 append adds the text as a new line at the end", r[0] == "saved" and open(p1, "rb").read() == b"first line\nmore\n", open(p1, "rb").read())
open(os.path.join(WK, "bare.txt"), "wb").write(b"no ending")
sv("tail", {"file": "bare.txt", "mode": "append"})
check("4 append to a file with no line break at its end starts a new line first", open(os.path.join(WK, "bare.txt"), "rb").read() == b"no ending\ntail\n")
r = sv("made", {"file": "fresh.txt", "mode": "append"})
check("4 append makes the file when it is not there", r == ("saved", {"file": "fresh.txt"}) and open(os.path.join(WK, "fresh.txt"), "rb").read() == b"made\n")
r = sv("whole new", {"file": "bare.txt", "mode": "replace"})
check("4 replace writes the file new, and leaves no temporary file behind", r[0] == "saved" and open(os.path.join(WK, "bare.txt"), "rb").read() == b"whole new\n" and not [f for f in files() if ".tmp" in f], files())
sv("x", {"file": "e.txt", "ending": ""}); sv("y", {"file": "e2.txt", "ending": "\r\n--\n"})
check("4 ending is whatever is set: empty, or several characters", open(os.path.join(WK, "e.txt"), "rb").read() == b"x" and open(os.path.join(WK, "e2.txt"), "rb").read() == b"y\r\n--\n")
txt = "caf\u00e9 \u4e2d\u6587 \u2603 one\ntwo"
sv(txt, {"file": "u.txt"})
check("4 it writes UTF-8 and reads back the same", open(os.path.join(WK, "u.txt"), "rb").read() == (txt + "\n").encode("utf-8"))
before = files()
for nm, text, st, ex in (("no text", "", {"file": "n1.txt"}, None), ("only blank space", "  \n", {"file": "n2.txt"}, None)):
    r = sv(text, st, ex); check("4 " + nm + " is empty and nothing is written", r == ("empty", {}) and files() == before, (r, files()))
bad = (("a blank that cleans to nothing", {"file": "{Topic}.txt"}, {"Topic": "?!*"}), ("a blank with no value", {"file": "{Nothing}.txt"}, None), ("climbing out with ..", {"file": "../x.txt"}, None), ("climbing out in the middle", {"file": "a/../../x.txt"}, None),
       ("an absolute path", {"file": "/tmp/x.txt"}, None), ("a drive path", {"file": "C:/x.txt"}, None), ("a backslash start", {"file": "\\\\server\\share\\x.txt"}, None), ("a name the program keeps", {"file": "tools.py"}, None), ("a kept name in a folder", {"file": "runs/x.txt"}, None),
       ("a character a file name cannot have", {"file": "a:b.txt"}, None), ("an empty name", {"file": "  "}, None), ("only dots", {"file": "./."}, None), ("a folder that is the work folder", {"file": "."}, None))
for nm, st, ex in bad:
    try: r = sv("text", st, ex); got = r[0]
    except ST.StepError: got = "refused"
    check("4 bad_name (or refused before it runs): " + nm, got in ("bad_name", "refused") and files() == before, (nm, got, files()))
os.makedirs(os.path.join(WK, "adir"), exist_ok=True)
r = sv("t", {"file": "adir"}); check("4 a name that is an existing folder is bad_name", r[0] == "bad_name", r)
r = sv("t", {"file": "x.txt"}, wf="../outside"); check("4 a work folder outside the job is bad_name and nothing is made", r[0] == "bad_name" and not os.path.exists(os.path.join(TMP, "outside")), r)
r = sv("t", {"file": "deep/er/x.txt"}, wf="work/sub"); check("4 a work folder given by the slot is used", r == ("saved", {"file": "deep/er/x.txt"}) and os.path.isfile(os.path.join(WK, "sub", "deep", "er", "x.txt")), r)
cut = sv("c", {"file": "{Topic}.txt"}, {"Topic": "x" * 100})
check("4 a blank's value is cut to 60 characters", cut == ("saved", {"file": "x" * 60 + ".txt"}), cut)
check("4 with no date given, {date} is today", sv("z", {"file": "{date}.txt"}, today=None) == ("saved", {"file": __import__("datetime").date.today().isoformat() + ".txt"}))
link = os.path.join(WK, "linkdir"); linked = False
try: os.symlink(TMP, link, target_is_directory=True); linked = True
except (OSError, NotImplementedError, AttributeError):
    if os.name == "nt": linked = subprocess.run(["cmd", "/c", "mklink", "/J", link, TMP], capture_output=True).returncode == 0   # a junction needs no special right
if linked:
    r = sv("t", {"file": "linkdir/x.txt"}); check("4 a folder that is a link to outside the work folder is bad_name", r[0] == "bad_name" and not os.path.exists(os.path.join(TMP, "x.txt")), r)
    os.rmdir(link)   # removes the link or junction, not what it points to
else: SKIPPED.append("4 symlink"); print("skip  4 symlink  <- links cannot be made here", flush=True)

# ======================================================== 5. the tree check
def card(i, name, nxt, slots=None, st=None, **k):
    c = {"id": i, "label": i, "type": "tool", "tool": {"name": name, "does": "x"}, "slots": slots or [], "next": nxt}
    if st is not None: c["set"] = st
    c.update(k); return c
def fixed(n, v): return {"name": n, "who": "fixed", "value": v, "send": False}
def frm(n, f, who="tool"): return {"name": n, "who": who, "from": f}
def W(to, when=None): return dict({"to": to}, **({"when": when} if when else {}))
INP = {"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("chk")]}
def probs(cards, tools=""):
    T = {"title": "t", "start": "in", "blocks": [INP] + cards}
    return TU.check_tree(T, tools, 4096, 3000, set())
def ok_chk(**k): return card("chk", "@check_text", [W("@end", "ok"), W("@end", "not_ok"), W("@end", "gave_up"), W("@end", "empty")], [frm("Text", "in", "you")], {"max_words": 5}, **k)
r = probs([ok_chk()])
check("5 a well-made check_text card has no problem and no warning", r["problems"] == [] and r["warnings"] == [], r)
def has(r, *words): return any(all(w in p for w in words) for p in r["problems"])
c = ok_chk(); c["tool"]["name"] = "@check_txt"; r = probs([c])
check("5 an unknown @ name is named, with the real ones", has(r, "@check_txt", "does not exist", "@check_text", "@each", "@save_text", "@browser_read"), r["problems"])
c = ok_chk(); c["set"] = {"max_wrds": 3}; r = probs([c]); check("5 an unknown setting is named, with the real ones", has(r, '"max_wrds"', "not one of this step", "max_words"), r["problems"])
c = ok_chk(); c["set"] = {"max_words": "5"}; r = probs([c]); check("5 a setting of the wrong type is named", has(r, "max_words must be a whole number"), r["problems"])
c = card("sv", "@save_text", [W("@end", "saved"), W("@end", "exists"), W("@end", "bad_name"), W("@end", "empty")], [frm("Text", "in", "you"), fixed("Work folder", "work")], {"mode": "new"})
INP2 = dict(INP, next=[W("sv")])
r = TU.check_tree({"title": "t", "start": "in", "blocks": [INP2, c]}, "", 4096, 3000, set()); check("5 a missing required setting is named", has(r, "the setting file is needed"), r["problems"])
c = ok_chk(); c["slots"] = []; r = probs([c]); check("5 a missing required slot is named", has(r, "it needs a slot called Text"), r["problems"])
c = ok_chk(); c["next"] = [W("@end", "ok"), W("@end", "not_ok")]; r = probs([c]); check("5 a status with no wire is named (and an anything else wire covers it)", has(r, '"gave_up"') and has(r, '"empty"') and not probs([dict(c, next=c["next"] + [W("@end", "anything else")])])["problems"], r["problems"])
c = ok_chk(); c["set"] = {"numbers_from_source": True}; r = probs([c]); check("5 numbers_from_source without a Source slot is named", has(r, "numbers_from_source needs a slot called Source"), r["problems"])
c = ok_chk(); c["set"] = {"numbers_from_source": True}; c["slots"].append(frm("Source", "in", "you"))
check("5 ...and with the slot it is fine", not probs([c])["problems"])
c = ok_chk(); c["set"] = {"lines_match_source": True}; r = probs([c]); check("5 lines_match_source without a Source slot is named", has(r, "lines_match_source needs a slot called Source"), r["problems"])
c = ok_chk(); c["set"] = {"lines_match_source": True}; c["slots"].append(frm("Source", "in", "you"))
check("5 ...and with the slot it is fine too", not probs([c])["problems"])
def svcard(st, slots=None, nxt=None):
    return card("sv", "@save_text", nxt or [W("@end", "saved"), W("@end", "exists"), W("@end", "bad_name"), W("@end", "empty")], [frm("Text", "in", "you"), fixed("Work folder", "work")] + (slots or []), st)
def probs2(c):
    return TU.check_tree({"title": "t", "start": "in", "blocks": [INP2, c]}, "", 4096, 3000, set())
check("5 a good save_text card (blanks are slots or {date}) is clean", probs2(svcard({"file": "out/{Topic}-{date}.txt", "mode": "append"}, [fixed("Topic", "x")]))["problems"] == [])
check("5 a blank that is not a slot is named", has(probs2(svcard({"file": "{Nope}.txt"})), "{Nope}", "not a slot"))
check("5 a file name that climbs out, starts at a drive or a slash, or uses a kept name is named", all(has(probs2(svcard({"file": f})), w) for f, w in (("../x.txt", "climb"), ("C:/x.txt", "path inside the work folder"), ("/x.txt", "path inside the work folder"), ("tools.py", "keeps for itself"), ("a?b", "character"))))
c = svcard({"file": "a.txt"}); c["slots"][1] = {"name": "Work folder", "who": "you", "from": "in"}; check("5 a Work folder slot that is not fixed is named", has(probs2(c), "Work folder must be a fixed slot"))
check("5 a bad mode is named", has(probs2(svcard({"file": "a.txt", "mode": "add"})), "mode must be one of: new, append, replace"))
def each_tree(set_, back=1, item_wire=True):
    """an @each card and a chain of back hand-written cards that leads back to it"""
    nxt = ([W("h1", "item")] if item_wire else []) + [W("@end", "done"), W("@end", "empty")]
    cards = [card("each", "@each", nxt, [frm("List", "in", "you")], set_)]
    for k in range(1, back + 1): cards.append(card("h%d" % k, "handle", [dict(W("each" if k == back else "h%d" % (k + 1), "ok"), means="the item was handled; nothing is written")], [frm("item", "each")]))   # a hand-written tool's wire says what its status means; the ready-made card's wires need not
    return {"title": "t", "start": "in", "blocks": [dict(INP, next=[W("each")])] + cards}
TOOLS_H = "def handle(slots):\n    return 'ok', {}\n"
r = TU.check_tree(each_tree({"max_items": 20}), TOOLS_H, 4096, 3000, set()); check("5 a good @each loop is clean", r["problems"] == [] and r["warnings"] == [], r)
r = TU.check_tree(each_tree({"max_items": 20}, item_wire=False), TOOLS_H, 4096, 3000, set()); check("5 an @each with no item wire is named", has(r, '"item"'), r["problems"])
lim = int(R.load_settings().get("max_steps") or 200)
rw = TU.check_tree(each_tree({"max_items": 100}, back=3), TOOLS_H, 4096, 3000, set())["warnings"]
check("5 an @each loop whose items times cards on the way back pass the run's step limit is warned about, with the numbers (100 items on 4 cards in each round is 400 steps; the limit here is %d)" % lim, (400 > lim) == any("100 items times 4 cards in each round is 400 steps" in w and "max_steps" in w and "Lower max_items" in w for w in rw), rw)
rw = TU.check_tree(each_tree({"max_items": 2}, back=3), TOOLS_H, 4096, 3000, set())["warnings"]
check("5 a short loop is not warned about", rw == [], rw)
T4 = each_tree({"max_items": 5}); T4["blocks"][2]["next"] = [W("@end", "ok")]; rw = TU.check_tree(T4, TOOLS_H, 4096, 3000, set())
check("5 an item wire that never leads back to the @each card is warned about", any("never leads back" in w for w in rw["warnings"]), rw["warnings"])
c = ok_chk(); r = probs([c], "def check_text(slots):\n    return 'ok', {}\n")
check("5 a function in tools.py with the same word is not used for an @ card, and an @ card never needs tools.py", r["problems"] == [], r["problems"])
check("5 a hand-written tool still gets the old checks", has(probs([card("chk", "nothing_here", [W("@end", "ok")])], ""), "nothing_here", "not in tools.py"))
check("5 the tool check's 'not run yet' note still covers a ready-made card (it has not run)", any("has not run yet" in n for n in probs([ok_chk()])["notes"]))

# ======================================================== 6. runs (the engine, with the guard, the ledger and the saved state)
SETT = os.path.join(TMP, "settings_steps.json"); json.dump({"model": "fake", "host": "http://127.0.0.1:1", "window": 4096, "max_steps": 60}, open(SETT, "w"))
RUNNER = os.path.join(POC, "runner.py")
def mkjob(name, tree, tools=None, job=None):
    d = new_dir(name)
    json.dump(tree, open(os.path.join(d, "tree.json"), "w"), indent=1)
    if tools is not None: open(os.path.join(d, "tools.py"), "w", encoding="utf-8").write(tools)
    if job is not None: json.dump(job, open(os.path.join(d, "job.json"), "w"))
    return d
def run(d, rid, *args, start=None):
    rd = os.path.join(d, "runs", rid); os.makedirs(rd, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", GAIATREE_SETTINGS=SETT)
    cmd = [sys.executable, RUNNER, os.path.join(d, "tree.json"), d, os.path.join(rd, "state.json"), start or json.load(open(os.path.join(d, "tree.json")))["start"]] + list(args) + ["--events", os.path.join(rd, "events.jsonl")]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=POC, timeout=300)
    return r.returncode, r.stdout + r.stderr
def state(d, rid): return json.load(open(os.path.join(d, "runs", rid, "state.json"), encoding="utf-8"))
def events(d, rid):
    p = os.path.join(d, "runs", rid, "events.jsonl")
    return [json.loads(l) for l in open(p, encoding="utf-8")] if os.path.exists(p) else []
def ledger(d, rid=None):
    p = os.path.join(d, "runs", rid, "ledger.jsonl") if rid else os.path.join(d, "ledger.jsonl")
    return [json.loads(l) for l in open(p, encoding="utf-8")] if os.path.exists(p) else []
def gate(i, nxt): return {"id": i, "label": i, "type": "gate", "say": "again?", "slots": [], "next": nxt}
def tree(*cards): return {"title": "t", "start": "in", "blocks": list(cards)}
def pycache(): return [dp for dp, dn, fn in os.walk(POC) if "__pycache__" in dn and os.path.basename(dp) != "tests"]   # the tests folder's own cache is made by this script's own start-up when run alone

# 6a. @check_text: ok hands the text on, not_ok with the count kept over a stop and resume, gave_up, empty
SHOW = "import os\nHERE = os.path.dirname(os.path.abspath(__file__))\ndef show(slots):\n    os.makedirs(os.path.join(HERE, 'work'), exist_ok=True)\n    open(os.path.join(HERE, 'work', 'shown.txt'), 'w').write(slots['text'])\n    return 'ok', {}\n"
TA = tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("chk")]},
          card("chk", "@check_text", [W("show", "ok"), W("g", "not_ok"), W("@end", "gave_up"), W("@end", "empty")], [frm("Text", "in", "you")], {"max_words": 3, "tries": 2}),
          card("show", "show", [W("@end", "ok")], [frm("text", "chk")]), gate("g", [dict(W("chk"), answer="yes", button="Again"), dict(W("@end"), answer="no")]))
dA = mkjob("a", TA, SHOW)
rc, out = run(dA, "r1", "--request", "  fine words here\n"); sA = state(dA, "r1")
check("6a ok: the run reaches the end and the next card gets the text, trimmed, by its name", rc == 0 and sA["at"] == "@end" and open(os.path.join(dA, "work", "shown.txt")).read() == "fine words here", out[-400:])
check("6a the step's own state is kept under the card's id in the run's saved state (the count is 0 after ok)", sA.get("steps") == {"chk": {"fails": 0}}, sA.get("steps"))
rc, out = run(dA, "r2", "--request", "one two three four five"); sB = state(dA, "r2")
check("6a not_ok follows its wire, the count is saved in the run's state, and the run waits at the stop", rc == 0 and sB["steps"]["chk"]["fails"] == 1 and (sB.get("gate") or {}).get("card") == "g", (out[-300:], sB.get("steps")))
occ = sB["gate"]["occurrence"]; rc, out = run(dA, "r2", "--answer", "yes", "--gate-occurrence", str(occ), "--request", "one two three four five"); sB = state(dA, "r2")
check("6a the count survives the stop and the resume: the second not_ok is 2 and the run waits again", rc == 0 and sB["steps"]["chk"]["fails"] == 2 and (sB.get("gate") or {}).get("card") == "g", (out[-300:], sB.get("steps")))
occ = sB["gate"]["occurrence"]; rc, out = run(dA, "r2", "--answer", "yes", "--gate-occurrence", str(occ), "--request", "one two three four five"); sB = state(dA, "r2")
check("6a after tries not_ok the next try is gave_up, and it follows the gave_up wire to the end", rc == 0 and sB["at"] == "@end" and sB["steps"]["chk"]["fails"] == 0 and any("status gave_up" in l for l in sB["log"]), (out[-300:], sB["log"][-3:]))
rc, out = run(dA, "r3", "--request", "   ")
check("6a empty follows its wire", rc == 0 and any("status empty" in l for l in state(dA, "r3")["log"]), out[-300:])
lg = ledger(dA, "r2")
check("6a every call is in the run's ledger, started then done, under the step's own name", [x["rec"] for x in lg if x["tool"] == "@check_text"].count("started") == 3 and [x["rec"] for x in lg if x["tool"] == "@check_text"].count("done") == 3 and all(x["tool"] == "@check_text" for x in lg), lg)
ev = [e for e in events(dA, "r2") if e["kind"] == "tool"]
check("6a every call is in the event log with its status", [e["result"] for e in ev] == ["not_ok", "not_ok", "gave_up"], [e["result"] for e in ev])
check("6a it ran with the guard on although the job has no grants (the GRANTS line is in the log)", any(l.startswith("GRANTS:") for l in sB["log"]))

# 6b. no tools.py at all, and a bad setting stops before anything runs
dB = mkjob("b", tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("chk")]}, card("chk", "@check_text", [W("@end", "anything else")], [frm("Text", "in", "you")], {"max_words": "ten"})))
rc, out = run(dB, "r1", "--request", "x"); sBB = state(dB, "r1")
check("6b a bad setting stops the run in plain words (the job check, before the card), runs nothing and writes no ledger record", rc == 1 and sBB["at"] == "@ask" and "max_words must be a whole number" in str(sBB.get("why")) and "nothing was run for this card" in str(sBB.get("why")) and not ledger(dB, "r1"), (sBB.get("why"), out[-300:]))
dB2 = mkjob("b2", tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("chk")]}, card("chk", "@no_such_step", [W("@end", "anything else")], [frm("Text", "in", "you")])))
rc, out = run(dB2, "r1", "--request", "x"); sB2 = state(dB2, "r1")
check("6b an unknown @ name stops the run and names it", sB2["at"] == "@ask" and "@no_such_step" in str(sB2.get("why")), sB2.get("why"))
dB3 = mkjob("b3", tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("chk")]}, card("chk", "@check_text", [W("@end", "anything else")], [frm("Text", "in", "you")], {"max_words": 3})), tools="def check_text(slots):\n    return 'ok', {'text': 'hand-written'}\n")
rc, out = run(dB3, "r1", "--request", "a b c d e"); sB3 = state(dB3, "r1")
check("6b a function named like the step in tools.py is never used for an @ card", any("status not_ok" in l or "anything else" in l for l in sB3["log"]) and "hand-written" not in json.dumps(sB3["given"]), sB3["log"][-2:])

# 6c. @each in a loop, with a hand-written tool handling each item, and skip_done job across runs
HANDLE = ("import os\nHERE = os.path.dirname(os.path.abspath(__file__))\n"
          "def handle(slots):\n    os.makedirs(os.path.join(HERE, 'work'), exist_ok=True)\n"
          "    if slots['item'] == 'b' and not os.path.exists(os.path.join(HERE, 'flag.txt')): raise RuntimeError('the handling of b stopped half way')\n"
          "    open(os.path.join(HERE, 'work', 'handled.txt'), 'a').write('%s|%s\\n' % (slots['item'], slots['number']))\n    return 'ok', {}\n")
def each_job(name, set_):
    return mkjob(name, tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("each")]},
        card("each", "@each", [W("h", "item"), W("@end", "done"), W("@end", "empty")], [frm("List", "in", "you")], set_),
        card("h", "handle", [W("each", "ok")], [frm("item", "each"), frm("number", "each")])), HANDLE)
def handled(d):
    p = os.path.join(d, "work", "handled.txt"); return open(p).read().split() if os.path.exists(p) else []
dC = each_job("c", {"max_items": 10}); open(os.path.join(dC, "flag.txt"), "w").write("go")
rc, out = run(dC, "r1", "--request", "1) a\n2) b\n3) c"); sC = state(dC, "r1")
check("6c a loop through @each: every item is handled once in list order, then done, and the run ends", rc == 0 and handled(dC) == ["a|1", "b|2", "c|3"] and sC["at"] == "@end" and sC["given"]["each"] == {"count": 3, "left": 0}, (handled(dC), sC["given"].get("each"), out[-300:]))
check("6c the hand-written handler got the values by name (item, number) from the step", handled(dC) == ["a|1", "b|2", "c|3"])
rc, out = run(dC, "r2", "--request", "a\nb\nc")
check("6c with skip_done no a second run walks the whole list again", handled(dC)[3:] == ["a|1", "b|2", "c|3"] and not os.path.exists(os.path.join(dC, ST.EACH_DONE_FILE)), handled(dC))
dD = each_job("d", {"max_items": 10, "skip_done": "job"})
rc, out = run(dD, "r1", "--request", "1) a\n2) b\n3) c"); sD = state(dD, "r1")
check("6c skip_done job: an item whose handling stopped half way is not recorded, the run stops and says so", sD["at"] == "@ask" and any("stopped half way" in l for l in sD["log"]) and handled(dD) == ["a|1"], (sD["log"][-2:], handled(dD)))
dn = [json.loads(l) for l in open(os.path.join(dD, ST.EACH_DONE_FILE), encoding="utf-8")]
check("6c ...the done-list holds the one item that was finished (a), in the job's folder", len(dn) == 1 and dn[0]["card"] == "each", dn)
open(os.path.join(dD, "flag.txt"), "w").write("go")
rc, out = run(dD, "r2", "--request", "1) a\n2) b\n3) c"); sD2 = state(dD, "r2")
check("6c a new run hands out the unfinished item first, skips the finished one, and keeps each item's place in the list", handled(dD) == ["a|1", "b|2", "c|3"] and sD2["at"] == "@end" and sD2["given"]["each"] == {"count": 2, "left": 0}, (handled(dD), sD2["given"].get("each")))
rc, out = run(dD, "r3", "--request", "a\nb\nc"); sD3 = state(dD, "r3")
check("6c once all are finished a new run is done at once and handles nothing", handled(dD) == ["a|1", "b|2", "c|3"] and sD3["given"]["each"] == {"count": 0, "left": 0}, (handled(dD), sD3["given"].get("each")))
check("6c the done-list is not in the work folder", ST.EACH_DONE_FILE not in os.listdir(os.path.join(dD, "work")))
dE = each_job("e", {"max_items": 2}); open(os.path.join(dE, "flag.txt"), "w").write("go")
rc, out = run(dE, "r1", "--request", "a\nb\nc\nd"); sE = state(dE, "r1")
check("6c max_items ends the walk with the count handled and the count not reached", handled(dE) == ["a|1", "b|2"] and sE["given"]["each"] == {"count": 2, "left": 2}, (handled(dE), sE["given"].get("each")))
dF = each_job("f", {"max_items": 100}); open(os.path.join(dF, "flag.txt"), "w").write("go")
many = "\n".join("item%d" % i for i in range(40))
rc, out = run(dF, "r1", "--request", many); sF = state(dF, "r1")
check("6c the run's own step limit still holds: 40 items on 2 cards pass max_steps 60 and the run stops with that message", sF["at"] == "@ask" and "after 60 steps" in out and len(handled(dF)) < 40, (out[-200:], len(handled(dF))))
dG = each_job("g", {"max_items": 3}); open(os.path.join(dG, "flag.txt"), "w").write("go")
rc, out = run(dG, "r1", "--request", "")
check("6c an empty list ends the loop at once with the empty status", rc == 0 and any("status empty" in l for l in state(dG, "r1")["log"]) and handled(dG) == [], state(dG, "r1")["log"][-2:])

# 6d. @save_text in a run, once, the guard
TS = tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("sv")]},
          card("sv", "@save_text", [W("@end", "saved"), W("@end", "exists"), W("@end", "bad_name"), W("@end", "empty"), W("@ask", "anything else")], [frm("Text", "in", "you"), fixed("Work folder", "work"), fixed("Topic", "Plan: one/two")], {"file": "notes/{Topic}-{date}.txt", "mode": "new"}, once="job"))
dS = mkjob("s", TS)
today = __import__("datetime").date.today().isoformat(); fp = os.path.join(dS, "work", "notes", "Plan onetwo-%s.txt" % today)
rc, out = run(dS, "r1", "--request", "the note"); sS = state(dS, "r1")
check("6d @save_text in a run writes the file in the work folder and the run's value is the relative path", rc == 0 and open(fp, "rb").read() == b"the note\n" and sS["given"]["sv"] == {"file": "notes/Plan onetwo-%s.txt" % today}, (out[-300:], sS["given"]))
rc, out = run(dS, "r2", "--request", "the note")
check("6d once job: the same input in a new run is not run again, the recorded result is used (the file is untouched)", any("already done earlier" in l for l in state(dS, "r2")["log"]) and open(fp, "rb").read() == b"the note\n", state(dS, "r2")["log"])
rc, out = run(dS, "r3", "--request", "a different note")
check("6d a different input is a different step: it runs, finds the file there and says exists, writing nothing", any("status exists" in l for l in state(dS, "r3")["log"]) and open(fp, "rb").read() == b"the note\n", state(dS, "r3")["log"])
json.dump(dict(TS, blocks=[TS["blocks"][0], dict(TS["blocks"][1], set={"file": "notes/{Topic}-{date}.txt", "mode": "append"})]), open(os.path.join(dS, "tree.json"), "w"))
rc, out = run(dS, "r4", "--request", "the note")
check("6d the settings are part of the one-time key: a changed setting runs again (append adds a line)", open(fp, "rb").read() == b"the note\nthe note\n", open(fp, "rb").read())
dS2 = mkjob("s2", dict(TS, blocks=[TS["blocks"][0], dict(TS["blocks"][1], set={"file": "{Topic}.txt"}, slots=[frm("Text", "in", "you"), fixed("Work folder", "work"), fixed("Topic", "?!*")])]))
rc, out = run(dS2, "r1", "--request", "x")
wk2 = os.path.join(dS2, "work")
check("6d a name that is empty after cleaning is bad_name and nothing is written", any("status bad_name" in l for l in state(dS2, "r1")["log"]) and ((not os.path.exists(wk2)) or os.listdir(wk2) == []), os.listdir(dS2))
dS3 = mkjob("s3", dict(TS, blocks=[TS["blocks"][0], dict(TS["blocks"][1], set={"file": "../escape-{date}.txt"})]))
rc, out = run(dS3, "r1", "--request", "x")
check("6d a name that climbs out stops the run before the step, in plain words, and nothing is written outside the work folder", "must not climb out of the work folder" in str(state(dS3, "r1").get("why")) and not [f for f in os.listdir(dS3) if f.startswith("escape")] and not ledger(dS3, "r1"), os.listdir(dS3))

# 6e. a tree with no ready-made step runs and hashes as before
TP = tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("t1")]}, card("t1", "show2", [W("@end", "ok"), W("@ask", "anything else")], [frm("text", "in", "you")], once="run"))
dP = mkjob("p", TP, "def show2(slots):\n    return 'ok', {'text': slots['text']}\n")
rc, out = run(dP, "r1", "--request", "hello"); sP = state(dP, "r1"); lg = ledger(dP, "r1")
import hashlib
want = hashlib.sha256(json.dumps(["t1", "show2", {"text": "hello"}], sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:20]
check("6e a tree with no ready-made step: no steps key in the state, the ledger key is exactly the old one, the run ends", rc == 0 and "steps" not in sP and lg[0]["key"] == want and sP["at"] == "@end", (sP.keys(), lg, want))

# 6f. the tool test (runner --tool-test) for ready-made steps, with no tools.py in the sandbox, and the smoke test through the test kit
JD = mkjob("k", tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("chk")]},
    card("chk", "@check_text", [W("each", "ok"), W("each", "not_ok"), W("each", "gave_up"), W("each", "empty")], [frm("Text", "in", "you")], {"max_words": 5}),
    card("each", "@each", [W("sv", "item"), W("sv", "done"), W("sv", "empty")], [frm("List", "in", "you")], {}),
    card("sv", "@save_text", [W("@end", "saved"), W("@end", "exists"), W("@end", "bad_name"), W("@end", "empty")], [frm("Text", "in", "you"), fixed("Work folder", "work")], {"file": "x.txt"})))
T = json.load(open(os.path.join(JD, "tree.json")))
for cid in ("chk", "each", "sv"):
    cd = next(b for b in T["blocks"] if b["id"] == cid); t = TK.smoke_test(cd)
    r = TK.run_tool_test(JD, os.path.join(JD, "tree.json"), cd, t)
    check("6f the program-made smoke test of %s passes with no tools.py in the job" % cid, r["outcome"] == "pass" and "empty" in r["answer"], r)
check("6f the smoke test left nothing in the job folder", sorted(os.listdir(JD)) == ["tree.json"], os.listdir(JD))

# ======================================================== 7. the test kit
vtree = json.load(open(os.path.join(JD, "tree.json")))
check("7 ready_cards are the three @ cards, and tool_cards (functions in tools.py) are none of them", [b["id"] for b in TK.ready_cards(vtree)] == ["chk", "each", "sv"] and TK.tool_cards(vtree, {"chk", "each", "sv"}) == [])
tt = TK.all_targets(vtree, None, set())
check("7 the test writer is not asked for tests of a ready-made step: no target for any of them", tt == [], [t["id"] for t in tt])
td = os.path.join(JD, "tests"); v = TK.view(td, vtree, None, JD, set())
check("7 the view lists one program-made smoke test per ready-made card and says what covers each", sorted(r["card"] for r in v["tests"]) == ["chk", "each", "sv"] and all(r["made_by"] == "program" and r["status"] == "not run" for r in v["tests"]) and [x["covered"] for x in v["ready_cards"]] == ["ready-made step, tested with the program"] * 3, v["tests"])
check("7 nothing needs tests from the test writer", v["needs_tests"] == [] and v["tool_cards"] == [], v["needs_tests"])
check("7 unwritten does not list a known ready-made step, and does list an unknown one", TK.unwritten(vtree, set()) == [] and TK.unwritten({"blocks": [card("z", "@nope", [W("@end", "ok")])]}, set()) == ["z"])
va = TK.validity(td, vtree, None, JD, set())
check("7 before the smoke tests run: not validated, because they have not run (a ready-made step needs no more than its smoke test)", va["state"] == "not_validated" and "3 tests not run yet" in va["label"] and "tests from the test writer" not in va["label"], va["label"])
check("7 an empty job with only ready-made cards is not 'nothing to validate'", va["state"] != "nothing_to_test")
check("7 a job with no cards at all is still nothing to validate", TK.validity(td, {"blocks": []}, None, JD, set())["state"] == "nothing_to_test")
fp1 = TK.tool_impl_text(vtree["blocks"][1], JD); fp2 = TK.tool_impl_text(dict(vtree["blocks"][1], set={"max_words": 9}), JD)
check("7 a result is outdated when the card's settings change, and the code of the step is part of what a result counts for", fp1 != fp2 and ST.source_hash() in fp1 and len(ST.source_hash()) == 40)

# ======================================================== 8. the dashboard (check_job, cards, tests, validity) and the builder's tools
J8 = "zz-steps-1"; d8 = os.path.join(JOBS, J8)
if os.path.exists(d8): shutil.rmtree(d8)
os.makedirs(d8); T8 = json.load(open(os.path.join(JD, "tree.json"))); T8["title"] = "zz-steps"; T8["rev"] = 1
json.dump(T8, open(os.path.join(d8, "tree.json"), "w"), indent=1); json.dump({"created": "2026-12-04T00:00:00"}, open(os.path.join(d8, "job.json"), "w"))
s, ck = api("GET", jp(J8, "check")); check("8 check_job: a job of only ready-made cards, no tools.py, is clean", s == 200 and ck["problems"] == [], ck)
s, cd = api("GET", jp(J8, "cards")); cm = {c["id"]: c for c in cd["cards"]}
check("8 the cards reply says each ready-made card is written, and describes it in plain words with its settings", all(cm[i]["written"] for i in ("chk", "each", "sv")) and cm["chk"]["ready"]["title"] == "Check text" and cm["chk"]["ready"]["settings"] == [{"label": "Most words", "value": "5"}] and cm["each"]["ready"]["settings"] == [], cm["chk"])
check("8 the cards reply lists the ready-made steps for the builder, from the table", [x["name"] for x in cd["ready_steps"]] == ["@check_text", "@each", "@save_text", "@browser_read"] and "settings" in cd["ready_steps"][0])
s, tg = api("GET", jp(J8, "tests/targets"), claude=True)
check("8 the test writer's targets hold none of the ready-made cards", s == 200 and not json.dumps(tg).count('"chk"') and not json.dumps(tg).count('"sv"'), tg)
s, tv = api("GET", jp(J8, "tests")); check("8 the Tests tab data: one smoke test for each, a ready_cards list saying what covers them", s == 200 and len(tv["tests"]) == 3 and len(tv["ready_cards"]) == 3 and tv["validity"]["state"] == "not_validated", tv["validity"])
s, r = api("POST", jp(J8, "tests/run"), {"wait": True}); check("8 Run tests runs the three smoke tests of the ready-made steps and they pass (no Claude, no model, no tools.py)", s == 200 and r.get("done") and r["totals"]["pass"] == 3 and r["totals"]["fail"] == 0, r)
s, v8 = api("GET", jp(J8, "validity"))
check("8 the job is validated, and the line says the ready-made steps were tested with the program", v8["state"] == "validated" and "3 ready-made steps (tested with the program)" in v8["label"] and v8["counts"]["ready_steps"] == 3, v8)
s, c2 = api("GET", jp(J8, "cards")); check("8 the little test marks on the canvas count the smoke test (1 of 1)", {c["id"]: c["tests"] for c in c2["cards"] if c["id"] in ("chk", "sv")} == {"chk": {"total": 1, "pass": 1, "ran": True}, "sv": {"total": 1, "pass": 1, "ran": True}}, c2["cards"])
T9 = json.load(open(os.path.join(d8, "tree.json"))); T9["blocks"][1]["set"] = {"max_words": 0, "tries": "x"}; T9["rev"] = 2; json.dump(T9, open(os.path.join(d8, "tree.json"), "w"))
s, ck = api("GET", jp(J8, "check")); check("8 check_job reports a bad setting in plain words with the card's name", any("max_words must be between 1 and 100000" in p and "(chk)" in p for p in ck["problems"]) and any("tries must be a whole number" in p for p in ck["problems"]), ck["problems"])
s, v9 = api("GET", jp(J8, "validity")); check("8 ...and the job is not validated while the check finds a problem", v9["state"] == "not_validated", v9["label"])
import claude_tools as CT
CT.ARGS = types.SimpleNamespace(job=J8, port=PORT, role="build"); os.environ["GAIATREE_TOKEN"] = TOKEN
out = json.loads(CT.list_cards({}))
check("8 the builder's list_cards says which ready-made steps there are and how to use them", [x["name"] for x in out["ready_steps"]] == ["@check_text", "@each", "@save_text", "@browser_read"] and "kit part" in out["ready_steps_note"] and all(x["line"] for x in out["ready_steps"]), out.get("ready_steps"))
shutil.rmtree(d8, ignore_errors=True)

# ======================================================== 9. the page
pg = raw("GET", "/")[2].decode("utf-8")
check("9 page: no innerHTML, the ready-made card is named, shown with its settings and covered in the Tests tab", "innerHTML" not in pg and "readyStepNode" in pg and "Ready-made step: " in pg and "ready_cards" in pg and "isReadyCard(b) ? readyStepNode(b) : samplesNode(b)" in pg)
check("9 page: no em or en dash in what was added", "\u2014" not in pg.split("function isReadyCard")[1][:2500] and "\u2013" not in pg.split("function isReadyCard")[1][:2500])
if shutil.which("node"):
    pr = subprocess.run(["node", os.path.join(_gt.TESTS, "page_check_m.js"), os.path.join(DASH, "index.html")], capture_output=True, text=True, timeout=60)
    try: rows_m = json.loads(pr.stdout.strip().splitlines()[-1])
    except Exception: rows_m = [["page_check_m.js did not run", False, (pr.stdout + pr.stderr)[-300:]]]
    for n_, ok_, d_ in rows_m: check("9 page " + n_, ok_, d_)
else: SKIPPED.append("9 page checks"); print("skip  9 page checks  <- node is not installed", flush=True)

# ======================================================== 9b. a fuller @check_text (hardening pass O, item 4)
check("9b min_words names the count and the limit", ct("a b", {"min_words": 3}) == ("not_ok", {"reason": "it has 2 words and the fewest allowed is 3"}) and ct("a b c", {"min_words": 3})[0] == "ok")
check("9b exact_lines: too few and too many lines are broken, the exact number passes", ct("a\nb", {"exact_lines": 3}) == ("not_ok", {"reason": "it has 2 lines and it must have exactly 3"}) and ct("a\nb\nc\nd", {"exact_lines": 3})[0] == "not_ok" and ct("a\nb\nc", {"exact_lines": 3})[0] == "ok")
check("9b exact_lines counts the text after the blank space around it is taken off", ct("\n\na\nb\n\n", {"exact_lines": 2})[0] == "ok")
check("9b must_not_contain_words finds a whole word whatever its capitals", ct("Then He left", {"must_not_contain_words": ["he"]}) == ("not_ok", {"reason": 'it contains the word "he", which is not allowed'}))
check("9b must_not_contain_words never matches inside a longer word", ct("The other shell is there", {"must_not_contain_words": ["he", "her", "hell"]})[0] == "ok")
check("9b must_not_contain_words matches a word next to punctuation, at either end, and a phrase", ct("Well, (he) went", {"must_not_contain_words": ["he"]})[0] == "not_ok" and ct("he went", {"must_not_contain_words": ["he"]})[0] == "not_ok" and ct("went he", {"must_not_contain_words": ["he"]})[0] == "not_ok" and ct("it is one of a kind", {"must_not_contain_words": ["one of"]})[0] == "not_ok")
check("9b must_not_contain_words treats a regex character in a word as plain text", ct("a.b c", {"must_not_contain_words": ["a.b"]})[0] == "not_ok" and ct("axb c", {"must_not_contain_words": ["a.b"]})[0] == "ok")
check("9b must_not_start_with ignores capital letters and only looks at the start", ct("DEAR Sam, hello", {"must_not_start_with": ["dear", "hi "]}) == ("not_ok", {"reason": 'it must not start with "dear"'}) and ct("Hello, dear Sam", {"must_not_start_with": ["dear", "hi "]})[0] == "ok" and ct("  Hi there", {"must_not_start_with": ["hi "]})[0] == "not_ok")
ALL_BAD = {"min_words": 5, "must_not_start_with": ["dear"], "must_not_contain_words": ["he"]}
rs = lambda t, st: ct(t, st)[1]["reason"]
check("9b the rules are tried in the documented order: the first one broken is the one named", "fewest" in rs("Dear he", ALL_BAD) and "the word" in rs("x Dear he y z", ALL_BAD) and "must not start" in rs("Dear sam x y z", ALL_BAD) and "exactly" in rs("Dear he", dict(ALL_BAD, min_words=1, exact_lines=2)), [rs("Dear he", ALL_BAD), rs("x Dear he y z", ALL_BAD), rs("Dear sam x y z", ALL_BAD)])
check("9b the documented order is in the table's notes and the kit has the same tables", "max_words, min_words, max_chars, max_lines, exact_lines, must_contain, must_not_contain, must_not_contain_words, must_start_with, must_not_start_with, must_not_end_with, numbers_from_source" in " ".join(ST.STEPS["check_text"]["notes"]) and ST.kit_markdown() in k2)
def cc(st): return ST.run_problems({"tool": {"name": "@check_text"}, "slots": [{"name": "Text", "who": "from"}], "set": st})
check("9b the new settings are accepted with the right types", cc({"min_words": 2, "exact_lines": 3, "must_not_contain_words": ["he"], "must_not_start_with": ["dear"]}) == [], cc({"min_words": 2, "exact_lines": 3, "must_not_contain_words": ["he"], "must_not_start_with": ["dear"]}))
check("9b exact_lines together with max_lines is refused in plain words", any("exact_lines and max_lines cannot go together" in x for x in cc({"exact_lines": 3, "max_lines": 5})), cc({"exact_lines": 3, "max_lines": 5}))
check("9b a fewest-words limit above the most-words limit is refused (no text could pass)", any("min_words (5) is more than max_words (3)" in x for x in cc({"min_words": 5, "max_words": 3})), cc({"min_words": 5, "max_words": 3}))
check("9b wrong types are refused: min_words 0, exact_lines as text, a words setting that is not a list, an empty list", all(cc(x) for x in ({"min_words": 0}, {"exact_lines": "3"}, {"must_not_contain_words": "he"}, {"must_not_start_with": []})))
check("9b the builder's list of ready-made steps shows the new settings", all(n in [x["name"] for x in ST.catalog()[0]["settings"]] for n in ("min_words", "exact_lines", "must_not_contain_words", "must_not_start_with")))
k3b = open(os.path.join(POC, "kit", "03_building.md"), encoding="utf-8").read()
check("9b the kit says house-style rules are settings of @check_text, with the forbidden words listed on the card", all(x in k3b for x in ("House-style rules", "no greeting", "exactly N lines", "must_not_contain_words", "must_not_start_with", "exact_lines", "min_words")), "")
check("9b the kit says to save the card first, then its samples", "Order of saving: save the tool step's card first" in k3b and "only then its samples" in k3b, "")

# ======================================================== 6e. hardening: the done-list and the other engine files are reserved everywhere; Windows device names are refused
import ast
check("6e one list: the ledger, the done-list and the lock beside each are reserved, and the reserved names are the engine's control names", {"ledger.jsonl", "each_done.jsonl", "ledger.jsonl.lock", "each_done.jsonl.lock"} <= ST.RESERVED and R.CONTROL_NAMES is ST.RESERVED and set(ST.ENGINE_RECORDS) <= ST.RESERVED, ST.RESERVED)
_hook = open(os.path.join(DASH, "claude_hook.py"), encoding="utf-8").read()
_hf = ast.literal_eval(re.search(r"^ENGINE_FILES = (\{.*?\})", _hook, re.M).group(1))
check("6e the builder's hook lists the same engine files (ledger, done-list, locks)", _hf == set(ST.ENGINE_RECORDS) | {n + ST.LOCK_SUFFIX for n in ST.ENGINE_RECORDS}, _hf)
TOUCH = "import os\nHERE = os.path.dirname(os.path.abspath(__file__))\ndef touch(slots):\n    open(os.path.join(HERE, slots['Name']), 'w').close()\n    return 'ok', {}\ndef rm(slots):\n    os.remove(os.path.join(HERE, slots['Name']))\n    return 'ok', {}\n"
def work_target_refused(nm):
    try: TK.work_target("{work}/x/" + nm); return False
    except Exception as e: return "keeps for itself" in str(e) or nm.endswith(" ")   # a name with a space at its end is refused for that reason first
for nm in ("each_done.jsonl", "each_done.jsonl.lock", "ledger.jsonl.lock", "Each_Done.JSONL", "each_done.jsonl. "):
    T6 = {"title": "t", "start": "in", "blocks": [INP, card("chk", "touch", [W("@end", "ok")], [fixed("Name", "x"), fixed("Work folder", nm)])]}
    check("6e check_tree refuses a Work folder slot that names %r" % nm, has(TU.check_tree(T6, TOUCH, 4096, 3000, set()), "keeps for itself"), TU.check_tree(T6, TOUCH, 4096, 3000, set())["problems"])
    check("6e @save_text and the tree check refuse a file named %r" % nm, sv("t", {"file": nm})[0] == "bad_name" and has(probs2(svcard({"file": nm})), "keeps for itself"), nm)
    check("6e the test sandbox refuses a work target that ends in %r" % nm, work_target_refused(nm), nm)
_pre = '{"t": "2026-12-04T00:00:00", "card": "each", "item": "x"}\n'
def guard_job(name, fn, victim, wf=None, grant=False):
    slots = [fixed("Name", victim)] + ([fixed("Work folder", wf)] if wf else [])
    d = mkjob(name, tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("t")]}, card("t", fn, [W("@end", "ok"), W("@ask", "anything else")], slots)), TOUCH, {"created": "2026-12-04T00:00:00"})
    if grant: json.dump({"created": "2026-12-04T00:00:00", "allow": {"write": [d]}}, open(os.path.join(d, "job.json"), "w"))
    for f in ("each_done.jsonl", "ledger.jsonl", "each_done.jsonl.lock", "ledger.jsonl.lock"): open(os.path.join(d, f), "w").write(_pre)
    rc, out = run(d, "r1"); s = state(d, "r1")
    return d, " ".join(s["log"]) + " " + " ".join(str(e.get("note")) for e in events(d, "r1"))
for fn in ("touch", "rm"):
    for k, victim in enumerate(("each_done.jsonl", "each_done.jsonl.lock", "ledger.jsonl.lock", "Each_Done.JSONL")):
        for j, (wf, grant, why) in enumerate(((None, False, "no grant"), ("each_done.jsonl", False, "a Work folder slot that names the done-list"), (None, True, "the whole job folder granted for writing"))):
            d, note = guard_job("g_%s_%d_%d" % (fn, k, j), fn, victim, wf, grant)
            real = "each_done.jsonl" if victim.lower() == "each_done.jsonl" else victim
            kept = os.path.exists(os.path.join(d, real)) and open(os.path.join(d, real), encoding="utf-8").read() == _pre
            check("6e the tool's %s of %s is blocked and the file is untouched (%s)" % ("clearing" if fn == "touch" else "deleting", victim, why), ("tried to write outside the work folder (a file or folder the program keeps for itself)" in note or (wf and "which the program keeps for itself" in note and "nothing was run for this card" in note)) and kept, (note[-200:], kept))
TOUCH_KEEP = TOUCH
TOUCH = TOUCH + "def att(slots):\n    import sqlite3\n    c = sqlite3.connect(':memory:')\n    c.execute(\"attach database '%s' as o\" % os.path.join(HERE, slots['Name']).replace(\"'\", \"''\"))\n    c.execute('create table o.t(a)'); c.commit(); c.close()\n    return 'ok', {}\n"
for k, victim in enumerate(("each_done.jsonl", "each_done.jsonl.lock", "ledger.jsonl.lock", "Each_Done.JSONL")):
    for j, (wf, grant, why) in enumerate(((None, False, "no grant"), (None, True, "the whole job folder granted for writing"))):
        d, note = guard_job("g_att_%d_%d" % (k, j), "att", victim, wf, grant)
        real = "each_done.jsonl" if victim.lower() == "each_done.jsonl" else victim
        check("6e attaching %s as a SQLite database is blocked and the file is untouched (%s)" % (victim, why), "tried to write outside the work folder" in note and (not grant or "keeps for itself" in note) and open(os.path.join(d, real), encoding="utf-8").read() == _pre, note[-300:])
# the reviewer's second story: an empty done-list turned into a database made the next run hand an item out again
dQ = mkjob("g_att_empty", tree({"id": "in", "label": "in", "kind": "input", "value": "", "next": [W("t")]}, card("t", "att", [W("@end", "ok"), W("@ask", "anything else")], [fixed("Name", "each_done.jsonl")])), TOUCH, {"created": "2026-12-04T00:00:00"})
json.dump({"created": "2026-12-04T00:00:00", "allow": {"write": [dQ]}}, open(os.path.join(dQ, "job.json"), "w")); open(os.path.join(dQ, "each_done.jsonl"), "w").close()
rc, out = run(dQ, "r1")
check("6e an empty done-list cannot be turned into a database by a tool, even with the whole job folder granted", os.path.getsize(os.path.join(dQ, "each_done.jsonl")) == 0 and "keeps for itself" in " ".join(state(dQ, "r1")["log"]) + " ".join(str(e.get("note")) for e in events(dQ, "r1")), os.path.getsize(os.path.join(dQ, "each_done.jsonl")))
TOUCH = TOUCH_KEEP
d, note = guard_job("g_stream", "touch", "each_done.jsonl::$DATA", None, True)
check("6e clearing the done-list through its data stream name is blocked too (the whole job folder granted for writing)", "keeps for itself" in note and open(os.path.join(d, "each_done.jsonl"), encoding="utf-8").read() == _pre, note[-300:])
# the reviewer's story: two runs with skip_done job; the done-list is the engine's alone, so each item is handled once
dK = each_job("k", {"max_items": 10, "skip_done": "job"}); open(os.path.join(dK, "flag.txt"), "w").write("go")
rc, out = run(dK, "r1", "--request", "a\nb"); n1 = open(os.path.join(dK, ST.EACH_DONE_FILE), encoding="utf-8").read()
rc, out = run(dK, "r2", "--request", "a\nb")
check("6e two runs with skip_done job handle each item once and the done-list is the engine's own record", handled(dK) == ["a|1", "b|2"] and open(os.path.join(dK, ST.EACH_DONE_FILE), encoding="utf-8").read() == n1 and n1.count("\n") == 2, (handled(dK), n1))
bef = files()
DEV = ("CON", "con", "PRN", "AUX", "NUL", "Nul", "COM1", "com9", "LPT1", "lpt9", "COM¹", "COM²", "LPT³", "CON.txt", "nul.tar.gz", "com1.log", "AUX.", "CON ", "nul .txt", "a/CON", "a/b/nul.txt", "CONIN$", "CONOUT$")
for nm in DEV:
    try: r = sv("text", {"file": nm})[0]
    except ST.StepError: r = "refused"
    check("6e a Windows device name %r is bad_name and nothing is opened" % nm, r == "bad_name" and files() == bef, (nm, r))
    if nm != "CON ":
        check("6e check_tree reports a fixed file %r that can only be a device name" % nm, has(probs2(svcard({"file": nm})), "device name"), probs2(svcard({"file": nm}))["problems"])
for nm in ("console.txt", "COM0", "COM10", "LPT0", "aux_notes.txt", "nulled", "com1x", "xcon", "notes/context.txt"):
    r = sv("text", {"file": nm})[0]
    check("6e an ordinary name %r that only looks like a device name is still saved" % nm, r == "saved", (nm, r))

# ======================================================== 10. nothing left behind
check("10 no __pycache__ was made in the program folder", not pycache(), pycache())
# ======================================================== 11. small items from the first audits: the source lines of the numbered-answer check, and regressions for the hand-out of several items
LMS = {"lines_match_source": True}
r = ct("1) a\n2) b", LMS, "1) first\n2 ] second")
check("11 lines_match_source: a source line that is not a numbered line fails the check and the reason names that source line (it is not skipped)", r[0] == "not_ok" and r[1]["reason"].startswith('source line 2 ("2 ] second")') and "no answer line can be matched" in r[1]["reason"], r)
r = ct("1) a\n2) b", LMS, "Items:\n1) first\n2) second")
check("11 lines_match_source: a heading line in the source is named too, by its place among the source's lines without the blank ones", r[0] == "not_ok" and r[1]["reason"].startswith('source line 1 ("Items:")'), r)
r = ct("1) a", LMS, "1) first\n\n   \n" + "x" * 90)
check("11 lines_match_source: a long source line is cut in the reason and blank source lines do not count", r[0] == "not_ok" and r[1]["reason"].startswith('source line 2 ("' + "x" * 37 + '...")'), r)
check("11 lines_match_source: a source of correctly numbered lines (and blank lines between them) still passes as before", ct("1) a\n2) b", LMS, "1) first\n\n2) second\n")[0] == "ok" and ct("7) a\n9) b", LMS, " 7) first\n 9) second")[0] == "ok")
check("11 lines_match_source: the table's line for the setting says that a source line without a number fails the check", "does not start with a number and a bracket makes the check fail" in [s for s in ST.STEPS["check_text"]["settings"] if s["name"] == "lines_match_source"][0]["line"])
src20 = "\n".join("%d) item %d" % (i, i) for i in range(1, 21)); src100 = "\n".join("%d) item %d" % (i, i) for i in range(1, 101))
check("11 lines_match_source: more than twelve answers (20, and the most a hand-out can hold, 100) pass one line each, and one line short is named", ct("\n".join("%d) ok" % i for i in range(1, 21)), LMS, src20)[0] == "ok" and ct("\n".join("%d) ok" % i for i in range(1, 101)), LMS, src100)[0] == "ok" and ct("\n".join("%d) ok" % i for i in range(1, 100)), LMS, src100) == ("not_ok", {"reason": "it has 99 lines and the list has 100 items: answer one line for each item"}))
import assemble as _AS11
check("11 a write card may have 100 answer lines and no more (the most a hand-out of 100 items needs)", _AS11.lines_of({"type": "write", "lines": 100}) == 100 and _AS11.lines_of({"type": "write", "lines": 101}) == 1 and _AS11.lines_of({"type": "write", "lines": 20}) == 20)
# the hand-out of several items
def walk11(items, st, state=None, n=60):
    state = {} if state is None else state; out = []
    for _ in range(n):
        r = ea(items, st, state); out.append(r)
        if r[0] != "item": break
    return out
L12 = "\n".join(["1) " + "a" * 96, "2) " + "b" * 97, "3) c"])
got = walk11("\n".join(["a" * 96, "b" * 97, "c"]), {"hand_out": "all", "max_chars": 200})
check("11 hand_out all: a hand-out of exactly 200 characters at max_chars 200 holds the two items, and the third waits and goes out next, with left counting it", [g[0] for g in got] == ["item", "item", "done"] and len(got[0][1]["item"]) == 200 and got[0][1]["left"] == 1 and got[1][1]["item"] == "3) c" and got[1][1]["number"] == 3 and got[2] == ("done", {"count": 3, "left": 0}), got)
many = [("w%d" % i) for i in range(1, 101)]
got = walk11("\n".join(many), {"hand_out": "all", "max_items": 100, "max_chars": 200000})
check("11 hand_out all: max_chars 200000 holds a list of 100 items in one hand-out of 100 numbered lines, then done with the count 100", got[0][0] == "item" and got[0][1]["item"].splitlines() == ["%d) %s" % (i + 1, m) for i, m in enumerate(many)] and got[0][1]["left"] == 0 and got[1] == ("done", {"count": 100, "left": 0}), [g[0] for g in got])
twenty = ["t%d" % i for i in range(1, 21)]
got = walk11("\n".join(twenty), {"hand_out": "all"})
check("11 hand_out all: twenty short items with only hand_out all go out together as twenty lines, and the answer of twenty lines passes the numbered-answer check", got[0][0] == "item" and len(got[0][1]["item"].splitlines()) == 20 and ct("\n".join("%d) ok" % i for i in range(1, 21)), LMS, got[0][1]["item"])[0] == "ok", got[0])
big = "z" * 500
got = walk11("\n".join(["s1", big, "s2", "s3"]), {"hand_out": "all", "max_chars": 200})
check("11 hand_out all: an oversized item in the middle goes out alone and whole, the items before and after it go out in their own hand-outs, in order, none lost and none twice", [g[1].get("item") for g in got[:3]] == ["1) s1", "2) " + big, "3) s2\n4) s3"] and got[3] == ("done", {"count": 4, "left": 0}), got)
got = walk11("\n".join("n%02d %s" % (i, "y" * 40) for i in range(1, 11)), {"hand_out": "all", "max_chars": 200})
sizes = [len(g[1]["item"].splitlines()) for g in got if g[0] == "item"]; lefts = [g[1]["left"] for g in got if g[0] == "item"]
check("11 hand_out all: a partly filled batch counts what remains after its last item, hand-out after hand-out, down to 0, and the items add up to the whole list", sum(sizes) == 10 and 1 < sizes[0] < 10 and lefts[0] == 10 - sizes[0] and lefts[-1] == 0 and all(lefts[k] == 10 - sum(sizes[:k + 1]) for k in range(len(sizes))) and all(len(g[1]["item"]) <= 200 for g in got if g[0] == "item"), (sizes, lefts))
state = {}; r1 = ea("a\nb\nc", {"hand_out": "all", "max_chars": 200}, state); r2 = ea("a\nb\nc\nd", {"hand_out": "all", "max_chars": 200}, state)
r3 = ea("", {"hand_out": "all", "max_chars": 200}, state); r4 = ea("a\nb\nc", {"hand_out": "all", "max_chars": 200}, state)
check("11 hand_out all: a list that changed between rounds starts over; an empty list between rounds gives empty and forgets everything, and the first list then starts over from its first item", r1[1]["item"] == "1) a\n2) b\n3) c" and r2[1]["item"] == "1) a\n2) b\n3) c\n4) d" and r3 == ("empty", {}) and r4[1]["item"] == "1) a\n2) b\n3) c" and r4[1]["number"] == 1, [r1, r2, r3, r4])
state = {}; r1 = ea("a\nb", {"skip_done": "run"}, state); r2 = ea("", {"skip_done": "run"}, state); r3 = ea("a\nb", {"skip_done": "run"}, state)
check("11 an empty list between rounds is empty with one item at a time too, and the same list afterwards is walked from its first item (the item handed out before was never finished)", r1[1]["item"] == "a" and r2 == ("empty", {}) and r3[1]["item"] == "a", [r1, r2, r3])
# the default (one item at a time) over a whole list, not only its first hand-out
lst = "1) alpha\n\n2) beta\ngamma\n  delta  \n5) epsilon"; state = {}; got = walk11(lst, {}, state)
check("11 hand_out one (the default) over a whole list: every item once, in order, with its number and what is left, and done with the count", [g[1].get("item") for g in got[:5]] == ["alpha", "beta", "gamma", "delta", "epsilon"] and [g[1]["number"] for g in got[:5]] == [1, 2, 3, 4, 5] and [g[1]["left"] for g in got[:5]] == [4, 3, 2, 1, 0] and got[5] == ("done", {"count": 5, "left": 0}) and "batch" not in state, got)
state = {}; got = walk11("a\nb\nc\nd", {"max_items": 2}, state)
check("11 hand_out one over a whole list with max_items 2: two items, then done with the count 2 and what is left", [g[0] for g in got] == ["item", "item", "done"] and got[2] == ("done", {"count": 2, "left": 2}), got)
# saved state from before the hand-out setting existed, or damaged: no crash, and the walk goes on
oldstate = {"sig": ST._sha("a\nb\nc"), "pos": 0, "n": 1, "pending": True, "done_run": []}
r = ea("a\nb\nc", {"skip_done": "run"}, oldstate)
check("11 a saved state with no hand-out list (written before hand_out existed) counts its one item as finished and the walk goes on with the next", r == ("item", {"item": "b", "number": 2, "left": 1}) and ST._sha("a") in oldstate["done_run"], (r, oldstate))
badstate = {"sig": ST._sha("a\nb\nc"), "pos": 0, "n": 1, "pending": True, "batch": "junk", "done_run": []}
r = ea("a\nb\nc", {"hand_out": "all"}, badstate)
check("11 a damaged hand-out list in the saved state is replaced by the one item at the saved place, and nothing crashes", r[0] == "item" and r[1]["item"] == "2) b\n3) c", r)

# a guard against job-specific words: the words the kit must not hold are also kept out of the engine, the dashboard source, the kit's other files and the two scripts (not the tests, which hold the made-up fixtures)
WORDS11 = re.compile(r"order sheet|plant|shipping label|\bdating\b|\bcar upkeep\b", re.I)
scan11 = [os.path.join(POC, n) for n in sorted(os.listdir(POC)) if n.endswith(".py")] + [os.path.join(POC, "install.ps1"), os.path.join(POC, "start.ps1")]
for base11, _d11, fs11 in os.walk(os.path.join(POC, "dashboard")): scan11 += [os.path.join(base11, f) for f in sorted(fs11) if f.endswith((".py", ".html", ".js", ".css", ".json", ".md"))]
for base11, _d11, fs11 in os.walk(os.path.join(POC, "kit")): scan11 += [os.path.join(base11, f) for f in sorted(fs11) if f.endswith((".md", ".json", ".txt"))]
hits11 = []
for f11 in scan11:
    if os.sep + "__pycache__" in f11: continue
    for n11, l11 in enumerate(open(f11, encoding="utf-8", errors="replace"), 1):
        m11 = WORDS11.search(l11)
        if m11: hits11.append("%s:%d %s" % (os.path.relpath(f11, POC), n11, m11.group(0)))
check("11 no job-specific example word (order sheet, plant, shipping label, dating, car upkeep) is in the engine, the dashboard, the kit, install.ps1 or start.ps1", len(scan11) >= 20 and not hits11, hits11[:5])
check("11 the scan reads the files it should (the engine, the dashboard server and page, the kit's four files and the scripts)", all(os.path.join(POC, x) in scan11 for x in ("runner.py", "steps.py", "install.ps1", "start.ps1", os.path.join("dashboard", "server.py"), os.path.join("dashboard", "index.html"), os.path.join("kit", "01_role.md"), os.path.join("kit", "04_fixing.md"))), len(scan11))
check("11 the scan does find a word when one is there", WORDS11.search("Dating profile") is not None and WORDS11.search("a power plant") is not None and WORDS11.search("an update of the data") is None)
# example addresses: every address in the tests is on a reserved example domain (example.org, example.com, example.net, or a .test, .example, .invalid, .localhost name)
RESERVED11 = re.compile(r"(^|\.)(example\.(org|com|net)|[a-z0-9-]+\.(test|example|invalid|localhost)|test|example|invalid|localhost)$", re.I)
odd11 = []
for f11 in sorted(os.listdir(_gt.TESTS)):
    if not f11.endswith(".py"): continue
    for n11, l11 in enumerate(open(os.path.join(_gt.TESTS, f11), encoding="utf-8", errors="replace"), 1):
        for m11 in re.finditer(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", l11):
            if not RESERVED11.search(m11.group(1)): odd11.append("%s:%d %s" % (f11, n11, m11.group(0)))
        for m11 in re.finditer(r"https?://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", l11):
            h11 = m11.group(1)
            if not (RESERVED11.search(h11) or re.match(r"^(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+))*$", h11, re.I) or h11 in ("schemas.openxmlformats.org", "www.w3.org", "www.apache.org")) and "a.example" not in h11: odd11.append("%s:%d %s" % (f11, n11, m11.group(0)))
check("11 every address in the tests is on a reserved example domain (no made-up address on a name someone could own)", not odd11, odd11[:5])
# the test helpers: an offline run, and a dashboard that is really ended
from unittest.mock import patch
before11 = os.environ.get("GT_NO_MODEL")
with patch.dict(os.environ), patch.object(_gt.urllib.request, "urlopen", side_effect=OSError("offline probe")) as net11:
    os.environ["GT_NO_MODEL"] = "1"; off11 = _gt.model_status(); calls_off11 = net11.call_count
    os.environ["GT_NO_MODEL"] = "0"; zero11 = _gt.model_status()
check("11 the offline switch check leaves the environment as it found it, and GT_NO_MODEL=1 asks no model server at all", os.environ.get("GT_NO_MODEL") == before11 and calls_off11 == 0, (before11, os.environ.get("GT_NO_MODEL"), calls_off11))
check("11 GT_NO_MODEL=1 makes model_status say no with its own reason whatever server runs, and GT_NO_MODEL=0 does not turn it on", off11[0] is False and "GT_NO_MODEL" in off11[1] and "GT_NO_MODEL" not in zero11[1], (off11, zero11))
rd11 = open(os.path.join(_gt.TESTS, "README.md"), encoding="utf-8").read()
check("11 tests/README.md documents GT_NO_MODEL and says how totals are counted", "GT_NO_MODEL" in rd11 and "Totals are counted the same way" in rd11)
child11 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]); _gt.stop_dashboard(child11)
check("11 stop_dashboard ends the process it is given and checks that it is gone", child11.poll() is not None)
class _Stuck11:   # a process whose taskkill did nothing: the first wait times out, so the known process is ended directly
    pid = 2147000000; calls = []; _dead = False
    def poll(self): return 0 if self._dead else None
    def kill(self): self.calls.append("kill"); self._dead = True
    def wait(self, timeout=None):
        if not self._dead: raise subprocess.TimeoutExpired("x", timeout)
sk11 = _Stuck11(); _gt.stop_dashboard(sk11)
check("11 stop_dashboard falls back to ending the known process directly when the first attempt left it running", sk11._dead and "kill" in sk11.calls)

shutil.rmtree(TMP, ignore_errors=True)
print("\n%d checks, %d passed, %d failed, %d skipped" % (len(RES), sum(1 for r in RES if r[1]), sum(1 for r in RES if not r[1]), len(SKIPPED)))
for r in RES:
    if not r[1]: print("  FAILED:", r[0])
_gt.stop_dashboard(_PROC); _gt.cleanup_temps()
sys.exit(0 if all(r[1] for r in RES) else 1)

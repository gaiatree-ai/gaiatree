# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree guard for Claude's passes: a PreToolUse hook. Stdlib only, knows no job.
# usage (set by the dashboard in the pass's settings): python -I claude_hook.py <job folder> [build|tests]
# Claude Code sends the tool call as JSON on stdin. The guard fails closed: a tool it does not know, input it cannot read, a path it cannot make sense of
# or any error at all is refused (exit code 2 plus a deny answer). The dashboard also runs this file on a call it must refuse before it starts a pass.
#  build (the builder, and its fix passes): a file change may only touch a path inside the job folder, never inside its tests folder or its claude folder
#        (they hold the test writer's work, the MCP config, the guard's own settings and the kit), never a .claude folder, a CLAUDE.md or an .mcp.json
#        (a job-local config could switch this guard off on the next pass), never job.json (the user's original request) or tree.json (saved through the dashboard tools).
#  tests (the test writer): no file changes at all, and it may read, list or search only inside the job's tests folder (not mcp.json or settings.json there):
#        it cannot see the cards, the tools, the builder's transcripts or any other folder, however it spells the path. The rest comes through its MCP tools.
# Paths are literal: a Read or an Edit path is never read as a pattern. Only the pattern of a Glob (and the glob filter of a Grep) is, and only from its first wildcard on.
# Network (UNC) and Windows device paths (\\server\share, \\?\..., \\.\...) and paths with a stream colon, a control character or a ~ are refused.
import json, os, sys

WRITERS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READERS = {"Read", "Glob", "Grep"}
MCP_PREFIX = "mcp__gaiatree__"
WILD = "*?[{"
CRED_NAMES = {"mcp.json", "settings.json"}   # compared after normcase
BAD_NAMES = {".claude", "claude.md", ".mcp.json"}   # lower case: names compared after normcase
ENGINE_FILES = {"ledger.jsonl", "each_done.jsonl", "ledger.jsonl.lock", "each_done.jsonl.lock"}   # the files only the engine writes (a test keeps this equal to steps.ENGINE_RECORDS and their locks)

def real(p):
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))

def inside(path, folder):
    try: return os.path.commonpath([path, folder]) == folder
    except ValueError: return False   # another drive

def deny(why):
    try: sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}})); sys.stdout.flush()
    except Exception: pass
    try: sys.stderr.write(why + "\n"); sys.stderr.flush()
    except Exception: pass
    os._exit(2)   # no cleanup that could fail and change the exit code

def clean(text):
    """the text of a path, refused when it is odd: -> text with the separators of this system"""
    if not isinstance(text, str): deny("GaiaTree: a path must be text.")
    s = text.strip()
    if not s: deny("GaiaTree: an empty path is refused.")
    if any(ord(c) < 32 for c in s): deny("GaiaTree: a path with control characters is refused.")
    s = s.replace("/", os.sep)
    if s.startswith(os.sep * 2): deny("GaiaTree: network (UNC) and device paths (\\\\server, \\\\?\\, \\\\.\\) are refused.")
    if s.startswith("~") or "%" in s: deny("GaiaTree: a path that starts with ~ or holds a % variable is refused: write the full path.")
    if os.name == "nt":
        drive, rest = os.path.splitdrive(s)
        if drive and not rest.startswith(os.sep): deny("GaiaTree: a drive-relative path (C:name) is refused.")
        if ":" in rest: deny("GaiaTree: a path with a stream colon is refused.")
    for part in s.split(os.sep):
        if part not in ("", ".", "..") and (part.endswith(".") or part.endswith(" ")): deny("GaiaTree: a name that ends in a dot or a space is refused (Windows drops them).")
    return s

def literal(text, cwd):
    """a path taken exactly as written (no wildcards), made absolute, with junctions and symlinks resolved"""
    s = clean(text)
    if not os.path.isabs(s): s = os.path.join(cwd, s)
    return real(s)

def pattern_base(pat, root):
    """the folder a Glob pattern starts from: its text up to the first wildcard (the whole text when it has none), made absolute against root"""
    s = clean(pat)
    if ".." in s.split(os.sep): deny("GaiaTree: the test writer cannot use .. in a pattern.")
    cut = min([s.find(c) for c in WILD if c in s] or [len(s)])
    head = s[:cut]
    if cut < len(s): head = head[:head.rfind(os.sep) + 1] if os.sep in head else ""
    if not os.path.isabs(head): head = os.path.join(root, head)
    return real(head)

def control_name(rp, job):
    rel = os.path.relpath(rp, job).split(os.sep)
    if rel[0] == "runs" or rel[-1].rstrip(". ").lower() in ENGINE_FILES: return "GaiaTree: the runs folder, the ledger files and the done-list are the program's own record; they cannot be changed from a pass."
    if rel[0] in ("tests", "claude"): return "GaiaTree: the tests folder belongs to the test writer and the claude folder holds the guard's own files. Neither can be changed from a pass. If a test is wrong, say so with dispute_test."
    if rel[0] == "samples" and len(rel) < 3: return "GaiaTree: a sample file goes in samples/<card id>/<file name>. Use save_sample for spreadsheets and Word files."
    if len(rel) == 1 and rel[0] in ("job.json", "tree.json"): return "GaiaTree: job.json and tree.json are kept by the dashboard. Change cards with the dashboard tools (save_card, delete_card)."
    if any(x in BAD_NAMES for x in rel): return "GaiaTree: a .claude folder, a CLAUDE.md or an .mcp.json inside the job could switch the guard off, so they cannot be changed from a pass."
    return None

def saved_replies(job_folder, session):
    """the folders where Claude Code keeps a long tool reply of THIS test-writer session (it saves a reply too long to show, and the test writer may read that file, nothing else outside tests):
    <config>\\projects\\<the tests folder path with every character that is not a letter or a digit made a dash>\\<session id>\\tool-results. No session id, or an odd one: none."""
    if not isinstance(session, str) or not session or not session.isascii() or not session.replace("-", "").isalnum(): return []
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    tests = os.path.abspath(os.path.join(job_folder, "tests")); names = {"".join(c if (c.isascii() and c.isalnum()) else "-" for c in p) for p in (tests, os.path.realpath(tests))}
    return [real(os.path.join(cfg, "projects", n, session, "tool-results")) for n in sorted(names)]

def check(argv, raw):
    if len(argv) < 2: deny("GaiaTree: the guard was started without a job folder.")
    role = argv[2] if len(argv) > 2 else "build"
    if role not in ("build", "tests"): deny("GaiaTree: unknown role.")
    job = real(argv[1])
    d = json.loads(raw or "")
    if not isinstance(d, dict): deny("GaiaTree: the guard could not read the call.")
    tool = d.get("tool_name"); inp = d.get("tool_input"); cwd = d.get("cwd") or job
    if not isinstance(tool, str) or not tool: deny("GaiaTree: the call has no tool name.")
    if not isinstance(inp, dict): deny("GaiaTree: the call has no readable input.")
    if not isinstance(cwd, str) or not os.path.isabs(clean(cwd)): deny("GaiaTree: the call has no working folder.")
    cwd = real(cwd); tests = real(os.path.join(job, "tests"))
    if tool.startswith(MCP_PREFIX): return   # the dashboard's own tools; the dashboard checks what they do
    if tool in WRITERS:
        if role == "tests": deny("GaiaTree: the test writer cannot change files.")
        ps = [inp[k] for k in ("file_path", "notebook_path", "path") if k in inp]
        if not ps: deny("GaiaTree: a file change without a path is refused.")
        for p in ps:
            rp = literal(p, cwd)
            if not inside(rp, job): deny("GaiaTree: Claude may only change files inside this job's own folder. Other folders, including the source folder, are read-only.")
            why = control_name(rp, job) if rp != job else "GaiaTree: the job folder itself cannot be changed."
            if why: deny(why)
    elif tool in READERS:
        if role != "tests": return
        # the test writer: every place the call reads or searches, as literal paths and pattern bases
        spots = []
        if tool == "Read":
            if "file_path" not in inp: deny("GaiaTree: a read without a path is refused.")
            spots.append((literal(inp["file_path"], cwd), False))
        else:
            root = literal(inp["path"], cwd) if inp.get("path") else cwd
            spots.append((root, True))
            if tool == "Glob" and inp.get("pattern"): spots.append((pattern_base(inp["pattern"], root), True))
            if tool == "Grep" and inp.get("glob"): spots.append((pattern_base(inp["glob"], root), True))
        for b, searching in spots:
            # the one approved read root is the job's tests folder; nothing else (the cards, the tools, the builder's transcripts, other folders), and none of its credential files
            if not inside(b, tests) and not any(inside(b, r) for r in saved_replies(argv[1], d.get("session_id"))): deny("GaiaTree: the test writer may only read inside its own tests folder. Everything else it needs comes through its tools (get_job, list_test_targets, read_sample).")
            if os.path.basename(b) in CRED_NAMES: deny("GaiaTree: that file holds a credential and cannot be read.")
    else:
        deny("GaiaTree: the tool %s is not one this guard knows, so it is refused." % tool[:60])

def main():
    try:
        check(sys.argv, sys.stdin.buffer.read().decode("utf-8", "replace"))   # Claude Code sends UTF-8, whatever the code page is
    except SystemExit: raise
    except BaseException as ex: deny("GaiaTree: the guard could not check this call (%s), so it was refused." % type(ex).__name__)

def _top(et, ev, tb): deny("GaiaTree: the guard failed (%s), so the call was refused." % getattr(et, "__name__", "error"))
sys.excepthook = _top

main()

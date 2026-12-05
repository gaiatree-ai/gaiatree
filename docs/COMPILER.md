# GaiaTree compiler: build a job from a program, in your own Claude Code

Back to the [README](../README.md).

## What it is

The dashboard is one way to build a job. The compiler is the other: a Claude Code skill plus a command line, `gaiatree.py`, for people who already work in Claude Code. You point your own Claude at a program you have; it reads the program and rebuilds it as a GaiaTree job, a tree of small cards (tested Python tool steps for the parts a program can do, and small cards a local model answers for the judgment). The job then runs on your local model with no dashboard and no Claude.

It is the same build as the dashboard's. `gaiatree.py` starts the dashboard's own server with no browser, calls the same builder tools (`dashboard/claude_tools.py`) and serves the same build kit (`kit/`), with one part swapped: the role part (`kit/cli/01_role.md`) says it works in your Claude Code through the command line. History, the job check, measuring, the tests and the validation all stay in the server, as for a job built on the page.

## Install

1. Set up GaiaTree as the README says (Python, a local model server, `settings.json`).
2. Copy the skill into your Claude Code:

```
python gaiatree.py install-skill
```

It goes into your own Claude Code skills folder (`%USERPROFILE%\.claude\skills\gaiatree-compile`), with the path of this `gaiatree.py` written into it. Add `--project <folder>` to install it in one project only (`<folder>\.claude\skills`). It will not overwrite a copy you changed unless you add `--force`.

## One session, in general words

In Claude Code, in any project:

```
/gaiatree-compile C:\path\to\a\program  read the new files each morning and keep a short list of what changed
```

Your Claude then:
1. runs `gaiatree.py serve` (the server starts in the background, or the running one is reused) and `gaiatree.py new --source <program folder>`, which makes the job with that folder read-only;
2. reads the kit (`gaiatree.py kit`) and the program, and shows you the list of things the job does, as the dashboard's ticked list does; you say which to build;
3. builds them with the builder tools (`gaiatree.py tool <job id> <tool name> <JSON>`): tool steps in the job's `tools.py`, cards through `save_cards`, samples, then measures and tests every card the local model answers on your local model, and keeps the job check clean;
4. runs `gaiatree.py validate <job id>`: the separate test writer (its own Claude pass, started by the server under its guard, which never sees how the cards are worded) writes tests, and the tests run. Your Claude fixes failures as the kit says and validates again, at most `fix_rounds` times;
5. on request, `gaiatree.py export <job id> <empty folder>`;
6. tells you what was built (cards by name), the measured sizes, the test results, what it could not check, and the command to run the job.

The job sits in GaiaTree's jobs folder like any other: it opens on the dashboard page (start.cmd, or the page address `serve` prints).

## The commands

| Command | What it does |
|---|---|
| `serve` | Starts the dashboard's server for the jobs folder with no browser, on a free port on 127.0.0.1, or reuses the one it started before. Its port and token go in a file in your own profile folder (`%LOCALAPPDATA%\GaiaTree\cli`), which it limits to your account with `icacls` (it refuses to save the token if that fails). Prints the page address. |
| `stop` | Ends that server and anything it started. |
| `new --source <folder> --title <text> [--request <text>]` | Makes a job through the dashboard's own create route; the source folder is read-only. Prints the job id. |
| `kit` | Prints the compiler's kit. |
| `tools`, `tool <job> <name> [JSON, - or @file]` | Lists the builder tools; calls one with JSON arguments (`-` reads them from standard input) and prints its reply. These are the functions the dashboard's builder calls, sent to the server the same way. |
| `validate <job>` | Starts the validation and waits (9 minutes by default; run it again to keep waiting). Here the server starts no builder pass of its own: no fix rounds and no notes pass. It prints the result, the failures, the notes and the next step. |
| `export <job> <folder>` | Writes a stand-alone folder (below). Refuses a folder that is not empty. |
| `run <job> --request <text>` | For you: one run, as the page's Run starts it. Prints where its log is. |
| `install-skill [--project <folder>] [--force]` | Copies the skill (above). |
| `guard <job> [--project <folder>]`, `guard --off` | Adds or removes the optional guard (below). |

Every command takes `--jobs <folder>` (default: the `jobs` folder next to `gaiatree.py`) and `--settings <file>`. Another dashboard on the same jobs folder (the page started with start.cmd) blocks `serve`; close it first. The server `serve` starts is a full dashboard, so you can open its page to watch the build.

## What it does not do

- Your Claude never starts a run of the job and never answers a stop. Runs can act outside your computer; they are yours. The skill and the kit say so, and the builder tools have no way to start one. `gaiatree.py run` is there for you; the skill tells Claude never to use it, but nothing in the command line can tell who typed it.
- It never changes what a job may do (folders to write in, programs, the network, browser sites). The builder tools refuse it; you set it on the dashboard page, on the job's What this job may do. Your Claude tells you when the job needs a grant.
- It does not limit your Claude. In your own Claude Code session, your own Claude Code permissions apply. The skill tells Claude to write only inside the job folder and to change cards only through the tools, but nothing enforces that unless you add the guard. The dashboard's builder passes always run under the guard; the compiler cannot impose a hook on your session by itself.
- The server trusts programs that run as you on this computer, as the dashboard always has: anything that can read the page from 127.0.0.1, or your state file, can use its API.

## The guard

```
python gaiatree.py guard <job id> --project <your project folder>
```

adds the dashboard builder's own guard (`dashboard/claude_hook.py`, a PreToolUse hook) to that project's `.claude\settings.local.json`, for Claude Code's file tools (Edit, Write, MultiEdit, NotebookEdit). With it, those tools may change files only inside that job's folder, and never its `tree.json`, `job.json`, `tests`, `claude` or `runs`. It checks the hook answers right before it installs it, and keeps the project's other settings. It does not cover commands Claude runs (Bash and the like): those follow your own Claude Code permissions. Claude Code reads hooks when a session starts, so start a new session (or check `/hooks`). Remove it with `guard --off --project <folder>`.

## Export

```
python gaiatree.py export <job id> <new or empty folder>
```

writes a folder that runs the job with no dashboard and no Claude:
- the engine files a run needs (`runner.py`, `assemble.py`, `llm.py`, `steps.py`, `browser.py`, `treecheck.py`, `phone.py`), `LICENSE` and `NOTICE`;
- `job\`: the job's `tree.json`, `tools.py`, samples, tests (as a record; the folder cannot run them), and a `job.json` with the job's grants only. The job's one-time run records are left out (nothing is deleted in the job), so the copy starts with none: a step marked once may run again for inputs the dashboard's job already handled;
- `settings.json`: your settings with every key, token, secret or password left out (put a key, if your model server needs one, in a `settings.local.json` beside it);
- `run_export.py`, which checks the run name, uses this export's settings and passes arguments directly to the runner, with `--values <file>` for the values the job asks you for (a JSON object of slot name to text);
- `run.cmd`, one line, run in the export folder: in PowerShell `python -I -B .\run_export.py <run name> "<request>"` (or `python -I -B '<export folder>\run_export.py' <run name> "<request>"` from anywhere; double each ASCII apostrophe and each U+2018, U+2019, U+201A or U+201B character inside the quoted path), in Command Prompt `run.cmd <run name> "<request>"`; and to answer a stop, the same name and request with `--answer <word> --gate-occurrence <n>`;
- `README.txt`: what it needs, how to run it, and every value the job asks you for (the slot's name, the card that asks and its question) with an example values file. A run started without a value it needs stops and prints `WAITING` and `NEEDS` with the names; answer it with `--answer fill --gate-occurrence <n> --values <file>`.

It needs Python 3.10 or newer as `python`, and a local model server as in `settings.json`. Files the job saved in its work folder are not copied. Linked job artifacts are refused. The tests copy includes only saved test definitions, disputes, validation, frozen failures and result JSON files; local configuration files are omitted. Settings filtering removes entries by name, recursively. It does not detect credentials or private text embedded in code, cards, samples, grants or other values; review those before sharing an export.

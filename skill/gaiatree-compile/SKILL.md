---
name: gaiatree-compile
description: Rebuild an existing program or project folder as a GaiaTree job, a tree of small tested cards that a small local model runs later with no Claude and no dashboard. Use when the user asks to compile, port or turn a program or folder into GaiaTree cards, or types /gaiatree-compile followed by a folder.
---

# GaiaTree compile

This is the procedure. The rules are in GaiaTree's builder kit (step 3): follow the kit wherever it says more than this page.

Use PowerShell for these commands. GaiaTree's command line, written `GT` below, is:

```powershell
python {{GAIATREE}}
```

If that file does not exist, ask the user once for the folder that holds `gaiatree.py` and use `python '<that folder>/gaiatree.py'`. For every substituted path, use single quotes and double each ASCII apostrophe and each U+2018, U+2019, U+201A or U+201B character inside the path. This applies to source, export, project, jobs, settings and argument-file paths; keep the @ prefix inside the quoted argument-file path.

The user's arguments: the first is the program folder (the source). Anything after it is what the job should do, in the user's own words.

## Steps
1. Start GaiaTree's server: `GT serve`. It starts in the background, or reuses the one already running, and prints its page address. If it says another dashboard is using the jobs folder, tell the user what it says and stop.
2. Make the job: `GT new --source '<program folder>' --title "<a short name>"`, adding `--request "<the user's words, exactly as typed>"` when the user said what the job should do. It prints the job id and the job folder. Use that id in every later command.
3. Read the kit: `GT kit`. It is the builder's rules (your role, the card format, how to build, how to fix). Follow it as written. `GT tools` lists the builder tools. Call one as `GT tool <job id> <tool name> '<JSON arguments>'`; for long arguments or text with quotes, pass `-` and give the JSON on standard input (a heredoc), or `@<file>`.
4. Read the program, read-only, in the order the kit gives. Never change, run or import anything in it.
5. The list (kit part 3, Step 1): save it with `save_plan`, show it to the user in a few lines, and ask which things to build. Wait for the answer. Build only what the user picks.
6. Build each picked thing as kit part 3 says: tools in the job folder's `tools.py` with your file tools, cards with `save_cards`, samples with `save_sample`, then `measure` and `test_card` for every card the local model answers, `check_job` until it is clean, and `mark_built`. `measure` and `test_card` call the user's local model: give those commands a Bash timeout of 10 minutes.
7. Validate: `GT validate <job id>`, with a Bash timeout of 10 minutes. It runs the separate test writer and then the tests. If it says it is still running, run the same command again: it waits for the same validation. When tests fail or the test writer left notes, fix them as kit part 4 says and validate again, at most as many times as it says the settings allow.
8. Export, only when the user asked for a stand-alone copy: `GT export <job id> '<a new or empty folder>'`. It writes a folder that runs on any local model with no dashboard and no Claude.
9. Report to the user, in plain words: what was built (the cards by name), the biggest measured card against the window, the test results, what you could not check, any grant the job needs, and the exact command to run the job that `validate` printed for the user (and the printed PowerShell export command, if you exported).

## While you work
- Write only inside the job folder, and change cards only through the tools. Never write in the program folder.
- Never start a run of the job and never answer a stop. Runs can act outside and belong to the user; the run command is for the user to type.
- Never change what the job may do (folders to write in, programs, the network, browser sites). Only the user can, on the dashboard page at the address `GT serve` printed (the job's page, What this job may do). If the job needs a grant, tell the user which one and where.
- Your file changes are limited only by the user's own Claude Code permissions. If the user wants them held to the job folder, the user can run `GT guard <job id>` in this project (see GaiaTree's docs/COMPILER.md); do not run it for them.
- Leave the server running when you finish; the user can end it with `GT stop`.

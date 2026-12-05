# GaiaTree

**Build it once with Claude, run it forever on the computer you already own.**

Status: **alpha**. It works end to end on the author's Windows PC. Expect rough edges.

## What it does

- You describe a job in plain words, or point GaiaTree at a folder a Claude Code session already works out of.
- Claude Code builds a tree of small steps (cards) for the job, plus the small tools those steps call, and tests them.
- From then on a small local model on your own PC runs the job. It never handles the whole job at once: on each card it only picks the next allowed step or writes one short piece of text. A fixed program does everything else.
- Jobs can repeat on a schedule (loops). A local model is slower than the cloud but costs nothing per run, so the work that suits it is the work that repeats.

## What you can check before you trust it

- **Every card shows its size before it runs.** The dashboard shows an estimate of each card's tokens next to the count measured on your model.
- **The model can only choose a listed move.** On a pick card the local model answers with one letter or one line number, and code checks it. On a card that fills fields, the model server is asked to hold the answer to the named fields, and code checks each one. Anything else is asked again or stops. Its answer is never run as code.
- **Cards the model answers can be tested on your own model, and tool steps in a sandbox.** A job can be run before it is validated, so check the state the page shows (validated, stale, validated with gaps, or not validated) and any gaps it lists before you run it.
- **The numbers are published per runtime and per machine**, processor-only included (below).

## Why

Small local models invent facts when you hand them a whole job, but they pass narrow, checked steps. So the trust moves from the model to the structure around it: Claude builds and tests the steps once, and the local model only chooses among moves the card allows. A finished tree runs with no Claude. It also runs with no cloud when your model server and the tools you grant are local; a remote server address or a tool you let use the network does reach out.

## Runs on

- Runtimes: **Lemonade** (AMD's local AI server) and **Ollama**. To switch, set `runtime`, `host` and `model` together (see Settings).
- Windows 10 and 11. Linux and macOS are not tested yet.
- Python 3.10 or newer. No packages to install: the program uses only the standard library.
- Your own Claude Code sign-in, for building and fixing jobs only. GaiaTree needs no Claude API key and no account. A model server that wants a key can be given one in `settings.local.json` (see Settings).

## Measured so far

| Local model | Runtime | Runs on | Tests passed (of 75) | Seconds per card: pick / write | Memory it took |
|---|---|---|---|---|---|
| Qwen 3.5 9B (q4) | Ollama | graphics card, TITAN V 12 GB | 75 | 0.4 / 0.5 | 5.6 GB on the card |
| Qwen 3.5 9B (q4) | Lemonade, CUDA | graphics card, RTX 3070 8 GB | 69 | 0.15 / 0.34 | 5.3 GB on the card, 5.7 GB RAM |
| Qwen 3.5 9B (q4) | Lemonade, Vulkan | graphics card, TITAN V 12 GB | 71 | 0.28 / 0.49 | 5.1 GB on the card, 10.5 GB RAM |
| Qwen 3.5 9B (q4) | Lemonade, CPU | processor only, 20 threads | 71 | 1.2 / 3.6 | 8.6 GB RAM |
| Qwen 3.5 9B (q4) | Ollama | processor only, 4 threads | 74 | 6.4 / 5.4 | 6.2 GB RAM |
| Qwen 3.5 4B | Ollama | graphics card | 70 | 0.25 / 0.52 | 3.1 GB on the card |
| Qwen 3.5 4B | Ollama | processor only, 4 threads | 69 | 3.5 / 3.9 | 3.2 GB RAM |
| Qwen 3.5 2B | Ollama | processor only, 20 threads | 59 | 2.1 / 1.8 | 2.4 GB RAM |

Measured December 4, 2026 on one desktop (Intel i7-12700KF, 64 GB RAM). Processor-only timings were noisy, because the machine was doing other work; the four-thread rows are clean reruns. Times are the median per test. They leave out the time to load the model and include up to three tries at an answer.

**No graphics card and 16 GB of RAM:** the 4B (3.2 GB) and the 9B (6.2 GB) should both fit. We did not run on a 16 GB PC: the fit comes from memory use measured on this 64 GB PC. Held to 4 processor threads, a card takes about 3.5 to 6.5 seconds, so a job should run in minutes where a graphics card takes seconds (job times are estimates from the per-card times). The 9B kept its accuracy on the processor (74 of 75). The 4B passed 69 to 70. The 2B passed 59 and got 10 of 26 picks wrong on the graphics card and 11 of 26 on the processor, so the 4B is the smallest model we would run a job on.

**Lemonade and Ollama:** the same 9B weights passed 69 to 71 on Lemonade and 75 on Ollama. The misses are write cards (and one pick on CUDA). We have not found the cause yet; the two runtimes format the chat differently. A tree's tests run on your own runtime before it is called validated, so a card that misses on your setup shows up there.

How to read it: 75 saved tests from two made-up jobs, each test one card answered by the local model and judged by fixed rules (did it pick an allowed move, the right line, a short enough text). Same tests, same settings, every row. Times are the median per test on the machine named.

## Quick start

```
git clone https://github.com/gaiatree-ai/gaiatree
cd gaiatree
powershell -ExecutionPolicy Bypass -File install.ps1
```

No git? Download the zip from the [Releases page](https://github.com/gaiatree-ai/gaiatree/releases), unzip it, open PowerShell in the extracted folder that contains `install.ps1` and run the last line only. The dashboard uses port 8940; if that port is busy, add `-Port 8951` (any free port) to that line. To check a fresh copy, run `python tests/run_all.py` (about five minutes on the author's PC with the model checks skipped; two checks call a real model, and they are skipped when your model server does not answer, or when it lists models and the one named in `settings.json` is not among them). Run it before you add jobs: one check confirms the program folder holds no job data.

The setup script checks that Python really runs, whether Claude Code is installed and signed in, your memory and graphics card, and finds Lemonade or Ollama (on this computer, or at the address you give with `-ModelHost`). It makes a rough pick of a model from your memory (a starting point, not a measurement of fit), asks before it runs `ollama pull`, and checks that the model name it saved is on the server. It writes `settings.json` (merging into one you already have and keeping your spending and step limits), `launch.json` (the exact Python and port it found; `start.cmd` runs `start.ps1`, which reads it), creates the `jobs` folder, then starts the dashboard and opens http://127.0.0.1:8940 (or the port you chose) once the server answers. It says separately whether you are ready to run a finished job and ready to build one (Claude Code installed and signed in). It installs nothing else and needs no administrator rights. Afterwards, start it with `start.cmd`.

## How it works

1. **Add a job.** Describe it, or pick a folder a Claude Code session works out of. A source folder is read-only to GaiaTree.
2. **Claude lists what the job does.** You tick the things you want built.
3. **Claude builds each thing as cards**: steps the local model answers (a pick, a short piece of writing, or a few named fields filled in one answer), tool steps (small Python functions Claude writes, or ready-made steps it only sets up: check a text against limits, go through a list one item at a time, save text, read a web page), and stops that wait for your yes.

   The web step, `@browser_read`, reads a page in a browser window of its own (Microsoft Edge or Google Chrome, with its own profile folder), where you sign in to your sites yourself with the button "Open the GaiaTree browser". It is read only by default, only the sites you allow for each job: on the page "What this job may do in the browser" you list the sites, and the switches "May click and type", "May submit or send" and "May sign in for you" are off and cannot be turned on in this version, which only reads. When the step sees a sign-in page (a password field the page shows, or an address that looks like a sign-in page; not every kind of sign-in screen), it gives the result `sign_in`, and the build rules tell Claude to wire that result to a stop that asks you to sign in yourself. The step never types a password.
4. **A separate Claude pass writes tests** from the cards' descriptions only, without seeing how they were built. For tool steps the builder supplies small made-up sample files, the test writer says what should come out, and each tool test runs in a throwaway sandbox. Your local model runs the card tests. Failures go back to the builder, up to three rounds. The first batch of disputed tests in a build goes back to the test writer once; any dispute after that, and any the test writer keeps, waits for you.
5. **Run it.** Type a request, or set a loop. The local model picks the path and the next step on each card. A step that needs something from you stops and asks: a value to fill in, or a yes. Claude is told to put a stop that asks for your yes before any step that changes something outside your PC; the program warns about a missing one but does not force it.
6. **Something breaks later?** The run stops at that card. Try the step again, start over, or call Claude back to fix just that card.

## What keeps it safe

- The dashboard listens on this computer only (127.0.0.1) and refuses requests from other sites.
- The local model's answer can only select a move the card already allows. It is never run as code.
- A guard stops mistakes in built tools: a tool may write only inside the job's work folder (and folders you grant), and is blocked from starting programs, changing the Windows registry, using the network, or reading a network share (written as \\server\share, whether it is opened as a file or listed as a folder) unless you grant it for that job. A database a tool attaches to another database is held to the same write rule. It is a guard against honest mistakes, not a sandbox: a tool can still read files anywhere on the computer (a share mapped to a drive letter looks like a local folder and is not caught), and hostile code can get around it.
- Steps marked one-time are recorded in a ledger. The same input is not run again in the same run (or, with `once: "job"`, in any run of the job), and a step that failed part way asks you whether it was done instead of repeating itself. A new run may do a `once: "run"` step again, and changing any slot value counts as a new input.
- A run uses the cards and tools it started with (a saved copy that is checked every time it continues; a run started by an older version has none, so it is pinned to the files as they are when it first continues, and says so), and a yes is tied to the stop it was given for, so it cannot approve a different one. A permission you take back is gone when the run continues; one you add later does not reach a run already started.
- The browser step reads, it does not click or type, and it works only on the sites you grant for that job. Its window has its own profile folder and stays signed in to whatever you sign in to there, so any job you allow a site for can read pages on that site as you. Read only does not stop the text of a page from steering the model: a page can hold text written to mislead a model, and that text reaches later steps through the model's answer; what limits the damage is that the browser step cannot click, type or send anything. Beyond that, the build rules tell Claude to hand page text only to cards whose answer has a forced form (a pick or named fields) and to put a stop for your yes before any step that changes something outside; these two are rules for the build, not something the engine enforces on every tree. The engine ties a yes to the stop it was given for.
- Claude Code, while building, can change files only inside the job's folder, has no command line, and cannot start or answer a run.

This is an alpha: the tool boundary stops mistakes in honestly written tools, not hostile code. Read a job's `tools.py` before you run a job you did not build. See `SECURITY.md`.

## Settings

`settings.json`. A model-server key (`api_key`) or any personal setting belongs in a `settings.local.json` beside it: it is read after `settings.json`, its values win, and it is never committed.

| Setting | Meaning |
|---|---|
| `runtime` | `ollama`, or `openai` for any server that speaks the OpenAI chat API, such as Lemonade |
| `host` | The server's address, for example `http://127.0.0.1:13305` (Lemonade) or `http://127.0.0.1:11434` (Ollama) |
| `model` | The model's name on that server |
| `window` | Context window in tokens (default 4096). Cards are sized to aim for it and the dashboard shows each card's size, but a full request is not guaranteed to fit |
| `options` | Ollama only, optional: for example `{"num_gpu": 0}` to run on processor and memory only |
| `request` | OpenAI-style servers only, optional: extra request fields |
| `claude_model` | The Claude model used for building (default `sonnet`) |
| `fix_rounds` | How many times failures go back to the builder (default 3) |
| `claude_max_usd` | The spending cap for one Claude pass, in dollars (default 3; a missing or zero value means 3). A pass cut off before it reports its cost is marked cost unknown and is not retried by itself |
| `claude_max_minutes` | Longest one Claude pass may run (default 45); a pass past it is stopped and reported |
| `max_steps` | Most cards one run may walk (default 200) |
| `tries` | How many times a card's answer is asked again when it is in the wrong form (default 3) |

## Built with Lemonade

This alpha is our entry for AMD's Lemonade Developer Challenge. Lemonade serves the local model for every card, and the engine switches between Lemonade and Ollama through `runtime`, `host` and `model`. The same saved tests run on both, and the table above reports each runtime separately. Lemonade: https://github.com/lemonade-sdk/lemonade

## Layout

| Path | What |
|---|---|
| `runner.py`, `assemble.py`, `llm.py` | The engine: walks the cards, builds each card's text, talks to the local model |
| `steps.py` | The ready-made steps (check text, go through a list, save text, read a web page): the code that runs for a tool step whose tool name starts with @ |
| `browser.py` | The web step's browser code: finds Edge or Chrome, keeps its own profile folder, reads a page over the browser's local control port (127.0.0.1) |
| `dashboard/` | The local web page and its server, the tools Claude Code is given, the write guard, the test kit |
| `kit/` | The instructions Claude Code follows when it builds cards and when it writes tests |
| `jobs/` | Your jobs, on your computer only (not in the repository) |

## Contributing, security, license

Bug reports and test results from your own hardware are welcome: see `CONTRIBUTING.md`. Security issues: see `SECURITY.md`.

Apache License 2.0 (see `LICENSE` and `NOTICE`). Copyright 2026 GaiaMP Holdings LLC. GaiaTree is a trademark of GaiaMP Holdings LLC; forks must use a different name and logo (see `TRADEMARKS.md`).

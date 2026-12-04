# Security

## Reporting a problem privately

Please do not open a public issue for a security problem. Use GitHub's private vulnerability reporting: on this repository, open the Security tab and choose "Report a vulnerability". Include what you found, the steps to reproduce it, and the version or commit.

We will acknowledge a report as soon as we can and keep you updated until it is fixed. GaiaTree is alpha software maintained by a small team, so please be patient.

## In scope

- The engine (the runner, the done-list, the step checks and the browser step).
- The dashboard (the local web page and its server).
- The install script.

Examples: a way to make a step run without the user's yes, a way to run a finished step twice, a way to reach files outside a job's folder, or a way to make the dashboard reachable from another machine.

## Out of scope

- Problems in the local model itself, in Ollama, in Lemonade or in Claude Code (report those to their own projects).
- Attacks that need an attacker who already controls the user's PC.

## Design rules that keep users safe

1. The builder is told that every step that would send, post, buy or change something outside the PC must come after a stop that asks first. That is an instruction to the builder, and the program only warns (in the job check) about a one-time tool with no stop before it; it does not force one. What the program does enforce: tools built for a job are blocked from using the network, starting a program, changing the Windows registry, reading a network share (written as \\server\share, opened as a file or listed as a folder) or writing outside the job's work folder (and folders the user grants; a database attached to another database counts as a write) unless the user grants it for that job, and a stop's answer is tied to that stop. This guard stops mistakes in honestly written tools; it is not a sandbox against hostile code (a tool can read any file, a share mapped to a drive letter looks like a local folder, a tool that reaches Python's low-level sqlite module directly is not covered, and code that sets out to get around the guard can), so read a job's `tools.py` before running a job you did not build.
2. No open add-on store at launch. Cards and trees come from the user's own Claude Code build or from reviewed code in this repository.
3. Local model calls go to the address in `settings.json`, which is this computer by default (the setup script can be given another address with `-ModelHost`, and then every card's text is sent there). The dashboard listens on 127.0.0.1 only.
4. Claude is used only to build and repair. A run uses its saved copy of the tree and tools and never calls Claude. A job can be run before it is validated; the page says which state it is in.
5. A step marked one-time is recorded in a ledger kept by the program. With `once: "run"` the same input is not run again in the same run (a new run may run it again); with `once: "job"` not in any run of the job. The input is the whole set of the step's slot values. If the program was cut off in the middle of such a step, or the step failed after it started, the run stops and asks whether it was done instead of guessing. Two runs starting together cannot both start the step: the second waits for the first's lock, which the operating system holds and frees when that process ends (never because of the file's age). If it cannot get the lock in 30 seconds, the run stops with a message and the step is not run.
6. New runs keep the cards and tools they started with, as a checked copy; a run started by an older version has no copy, so it is pinned the first time it continues. An answer must name the stop it is for, so a yes approves the stop that was shown. A permission the user takes back stops applying when the run continues.
7. The browser step reads web pages in a browser window of its own, read only by default and only on the sites you allow for each job. It cannot click, type, submit or sign in, and the switches for those are fixed off in this version. Read only does not stop the text of a page from steering the model: a page can contain text written to mislead a model, that text reaches the model as part of what a card sends, and through the model's answer it can reach later steps of the job. What limits the damage is that the browser step cannot click, type or send anything. Beyond that, the build rules tell Claude to hand page text only to cards whose answer has a forced form (a pick or named fields) and to put a stop for your yes before any step that would change something outside; these two are rules for the build, not something the engine enforces on every tree, and the engine ties a yes to the stop it was given for. Also, the site list limits which pages are opened and is not a guarantee about what those pages say. The window has its own profile folder and stays signed in to whatever you sign in to there, so any job you allow a site for can read pages on that site as the signed-in you.

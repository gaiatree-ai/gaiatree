<p align="center"><img src="docs/assets/gaiatree-logo.svg" width="120" alt="GaiaTree logo"></p>

# GaiaTree

**An open-source compiler for running agentic workflows locally on any machine.**

## What it is

- You describe a job in plain words, or point the compiler to an existing project or chat folder.
- The Claude Code Wrapper builds it into a tree of small, tested steps.
- From then on, a small local model served by Lemonade runs those steps on your own computer. No external LLM needed.

Use it for work that repeats, on a schedule if you like, for example:
- read the new files in a folder each morning and pull out the facts you track
- read a list of web pages you allow and write a short dated summary
- sort what comes in and draft the replies, with a stop for your yes before anything is sent

## How it uses Lemonade

- GaiaTree checks your PC and suggests a model. Lemonade sets up the engine to run it fast on your hardware.
- Every step the model handles goes through Lemonade, one small question at a time, and code checks that each answer is an allowed move or the right form.

This alpha is our entry for AMD's Lemonade Developer Challenge. Lemonade: https://github.com/lemonade-sdk/lemonade

## Why it matters

- Perplexity's and OpenClaw's local agent setups for RTX PCs ask for 24 GB of graphics memory, unattainable for most people. GaiaTree is built for the cards people already have, and for PCs with no graphics card.
- Tested on an 8 GB graphics card and on the processor alone, and built to fit PCs with 16 GB of RAM.
- Open source under Apache 2.0.

Status: **alpha**. It works end to end on the author's Windows PC; other systems come later. Expect rough edges.

## Runs on

- Runtimes: **Lemonade** (AMD's local AI server) and **Ollama**. To switch, set `runtime`, `host` and `model` together (see [Settings](docs/SETTINGS.md)).
- Windows 10 and 11. Linux and macOS are not tested yet.
- Python 3.10 or newer. No packages to install: the program uses only the standard library.
- Your own Claude Code sign-in, for building and fixing jobs only. GaiaTree needs no Claude API key and no account. A model server that wants a key can be given one in `settings.local.json` (see [Settings](docs/SETTINGS.md)).

## Quick start

```
git clone https://github.com/gaiatree-ai/gaiatree
cd gaiatree
powershell -ExecutionPolicy Bypass -File install.ps1
```

No git? Download the zip from the [Releases page](https://github.com/gaiatree-ai/gaiatree/releases), unzip it, open PowerShell in the extracted folder that contains `install.ps1` and run the last line only. The dashboard uses port 8940; if that port is busy, add `-Port 8951` (any free port) to that line.

Afterwards, start it with `start.cmd`. What the setup script checks and writes, and how to check a fresh copy: [docs/INSTALL.md](docs/INSTALL.md).

## Learn more

- [How it works](docs/HOW_IT_WORKS.md): what you can check before you trust it, why small steps work, the steps from a job to a run, and the layout of the program
- [Setup and checking a fresh copy](docs/INSTALL.md)
- [Settings](docs/SETTINGS.md)
- [What keeps it safe](docs/SAFETY.md)
- [Measured so far](docs/MEASUREMENTS.md): the saved tests on a graphics card and on the processor alone, piece by piece against the whole task, the method and the limits
- [The compiler](docs/COMPILER.md): build a job from an existing program in your own Claude Code, with a skill and `gaiatree.py`, and export it to run with no dashboard

## Contributing, security, license

Bug reports and test results from your own hardware are welcome: see [`CONTRIBUTING.md`](CONTRIBUTING.md). Security issues: see [`SECURITY.md`](SECURITY.md).

Apache License 2.0 (see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE)). Copyright 2026 GaiaMP Holdings LLC. GaiaTree is a trademark of GaiaMP Holdings LLC; forks must use a different name and logo (see [`TRADEMARKS.md`](TRADEMARKS.md)).

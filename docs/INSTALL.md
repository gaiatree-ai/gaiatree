# GaiaTree: setup and checking a fresh copy

Back to the [README](../README.md).

## Setup

The setup script checks that Python really runs, whether Claude Code is installed and signed in, your memory and graphics card, and finds Lemonade or Ollama (on this computer, or at the address you give with `-ModelHost`). It makes a rough pick of a model from your memory (a starting point, not a measurement of fit), asks before it runs `ollama pull`, and checks that the model name it saved is on the server. It writes `settings.json` (merging into one you already have and keeping your spending and step limits), `launch.json` (the exact Python and port it found; `start.cmd` runs `start.ps1`, which reads it), creates the `jobs` folder, then starts the dashboard and opens http://127.0.0.1:8940 (or the port you chose) once the server answers. It says separately whether you are ready to run a finished job and ready to build one (Claude Code installed and signed in). It installs nothing else and needs no administrator rights. Afterwards, start it with `start.cmd`.

## Checking a fresh copy

To check a fresh copy, run `python tests/run_all.py` (about five minutes on the author's PC with the model checks skipped; two checks call a real model, and they are skipped when your model server does not answer, or when it lists models and the one named in `settings.json` is not among them). Run it before you add jobs: one check confirms the program folder holds no job data.

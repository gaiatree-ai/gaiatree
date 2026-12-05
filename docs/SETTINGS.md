# GaiaTree: settings

Back to the [README](../README.md).

## Settings

`settings.json`. A model-server key (`api_key`) or any personal setting belongs in a `settings.local.json` beside it: it is read after `settings.json`, its values win, and it is never committed.

| Setting | Meaning |
|---|---|
| `runtime` | `ollama`, or `openai` for any server that speaks the OpenAI chat API, such as Lemonade |
| `host` | The server's address, for example `http://127.0.0.1:13305` (Lemonade) or `http://127.0.0.1:11434` (Ollama) |
| `model` | The model's name on that server |
| `window` | Context window in tokens (default 4096). Cards are sized to aim for it and the dashboard shows each card's size. A size is an estimate (about four characters a token): a card whose text counts above the window is stopped before it is sent, and a run stops when the model server counts more than the window, but a full request is not guaranteed to fit |
| `options` | Ollama only, optional: for example `{"num_gpu": 0}` to run on processor and memory only |
| `request` | OpenAI-style servers only, optional: extra request fields |
| `claude_model` | The Claude model used for building (default `sonnet`) |
| `fix_rounds` | How many times failures go back to the builder (default 3) |
| `auto_validate` | `true` (the default): a build started from the list of things you ticked goes straight on to the tests, and failures go back to the builder without you asking. That can start more Claude passes, up to `fix_rounds` rounds, each under the two caps below. `false`: you start the tests yourself |
| `claude_max_usd` | The spending cap for one Claude pass, in dollars (default 3; a missing or zero value means 3). A pass cut off before it reports its cost is marked cost unknown and is not retried by itself |
| `claude_max_minutes` | Longest one Claude pass may run (default 45); a pass past it is stopped and reported |
| `max_steps` | Most cards one run may walk (default 200) |
| `tries` | How many times a card's answer is asked again when it is in the wrong form (default 3) |
| `browser` | The browser the web step uses: `auto` (the default: Microsoft Edge, then Google Chrome) or the full path of a Chromium browser |
| `browser_profile` | The folder that browser keeps its own profile in (default `%LOCALAPPDATA%\GaiaTree\browser`) |
| `browser_headless` | `true` starts the web step's browser without a window (default `false`: a window you can see). A GaiaTree browser that is already running is used as it is |

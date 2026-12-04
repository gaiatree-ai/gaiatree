# Builder kit, part 2: the card format (reference)

Facts only, taken from the engine (`runner.py`, `assemble.py`) and the dashboard. `<...>` marks a placeholder.

## The tree file (`tree.json`)
Top-level keys: `title` (text), `start` (id of the first card), `blocks` (the list of cards), `skills` (optional list of `{id, ...}` that group cards into paths), `packages` (optional add-ons: `{id, name, text, tokens}`), `counts` (written by Measure; never edit it).
Every card needs a unique string `id` and a string `label`. `start` must be a card id. The dashboard refuses a save that breaks this. Each save keeps the old file in `history/`.
Layout keys `x`, `y` (numbers) only place the card on the canvas. A card saved without them is placed for you, left to right in wire order, one row per path; a card that has a place is never moved. Leave them out.
`skills` is kept in step with the path cards (one entry per path card's `skill`) on every save; do not write it. `start` is empty on a new job until the first card is named: use `set_job`. An add-on's `tokens` is counted for you by `save_addon`.

## Card kinds
The kind comes from the fields: `kind` is `"path"` or `"input"`; else `type` is `"tool"` (or a `tool` object is present), `"gate"`, `"write"`, or anything else means `"pick"`.
- **input card** (`kind: "input"`): holds the user's request text. Fields: `value` (sample request), `prefix` (words put before the request), `cap` (tokens of room), `next`. It feeds the LLM cards its `next` wires point to. No model call.
- **path card** (`kind: "path"`): a named entry point and a group label. Fields: `skill` (the path's name, shared with the cards on it), `playbook` (the one line a pick shows for this path), `attach` (add-on ids for every card on the path), `next` (exactly the first wire is followed). No model call.
- **tool step** (`type: "tool"`): the program runs a function, no model call. Fields: `tool: {name, does}`, `slots`, `gives`, `next`, `samples` (below).
- **LLM picks** (`type: "pick"`): the model answers with one letter, or with one number when `pick: "data"`. Fields: `rules` (list of lines), `instruction`, `answer` (how-to-answer text; `{letters}` is replaced by the option letters), `answerRoom` (tokens, default 8), `slots`, `attach`, `done`, `gives`, `next`.
- **LLM writes** (`type: "write"`): the model writes one short line. Same fields as pick plus `maxWords` (default 12); set `answerRoom` (tokens of room for the answer) on every write card; the engine uses 60 for a card that writes (and 8 for a card that picks) when it is missing, and the size measurement budgets the same room. Uses its first `next` wire.
- **gate** (`type: "gate"`): stops the run and waits for the user. Fields: `say` (text shown; `{<slot name>}` blanks are filled from the card's slots; a line starting with `> ` is shown as a quote), `slots`, `gives`, `next` wires that each carry `answer` (the answer word) and optionally `button` (the button label). The user may also add advice; it is kept as one list for the whole run and handed on through the first name in a gate's `gives`.
Every card may also have `skill` (path name it belongs to) and `playbook` (one plain line about it).
A card the model answers counts as written only when `instruction` is not empty.

## Slots (`slots`: list)
`{name, who, value, from, send, cap, path}`
- `name`: the slot's name; also the key under which values are handed on.
- `who`: `"llm"`, `"tool"`, `"you"` or `"fixed"` (who fills it). `fixed` uses `value`. A `you` slot with no value makes the run stop before the card and ask the user for it (one field per slot); a `you` slot with a `value` uses it as a saved answer; a `you` slot whose `from` is the input card is filled from the request and never asked for. A `you` slot the user is asked for carries `ask`: the question the stop shows, in plain words (the user never sees the slot's name when there is one). Add `"optional": true` to a `you` slot the step can run without (true or false, and only on a `you` slot): the stop marks that field "(optional)", the user may leave it empty and still continue, and the run does not ask for that slot again. A `you` slot without it must be given text.
- `from`: id of the card whose handed-on values fill this slot. The slot takes the value with the same name, else the first value whose key does not start with `_`.
- `path`: true on a slot whose text names a file or folder on disk (false when it does not, although it looks like one). A tool test never uses the real value of a path slot: it points the slot at the sample's file or at a path that does not exist. Mark every such slot; without the mark the program only guesses from the slot's name and text, and `check_job` warns about a fixed slot that looks like a path and is not marked.
- `send`: true means the text is sent to the model (under the heading `<name>:`). Only sent slots reach the model.
- `cap`: tokens of room reserved for the slot. It sizes the card, and the engine cuts what is sent to the model to the cap (about four characters a token, at a word or line boundary) and logs the cut.

## Samples (`samples`: list, on a tool step)
`{name, files, slots, note}`: a made-up input the tool is tested on. The files are in the job's `samples\<card id>\` folder.
- `name`: a short plain name, unique on the card ("normal case", "empty sheet").
- `files`: file names inside that folder (`a\b.csv` is written `a/b.csv`). They are copied into the test's sandbox.
- `slots`: slot name to value. This is how the sample reaches the tool: `{"<slot name>": "{samples}/<file name>"}`. `{samples}` is replaced by the folder holding the sample's files, `{work}` by the (empty) work folder. Any slot may be named, including a fixed one that holds a path.
- `note`: one plain line saying what the sample contains. The test writer reads it.

## Wires (`next`: list)
`{to, when, say, answer, button}`
- `to`: a card id, `"@end"` (finish the run) or `"@ask"` (stop and ask the user).
- `when`: for a pick, the plain words that describe when this option is right (shown to the model as `<letter>) <target label> - <when>`); for a tool step, the exact status word that selects this wire. A tool wire whose `when` starts with `anything else` or `other` catches every status with no wire of its own.
- `say`: text the assistant says as the run follows this wire; `{<slot name>}` blanks are filled from the card's slots and the values the card just handed on.
- `answer`, `button`: gates only.
An LLM pick lists its wires as lettered options in order, so the order of `next` is the order of letters a, b, c. A write or `pick: "data"` card does not list options and follows its first wire. A status or answer with no wire of its own stops the run and asks the user.

## What the model is sent
System text = `rules` lines, then `<label>` + newline + `instruction`, then each attached add-on as `<name>:` + newline + its `text` (path add-ons after the card's own), then the lettered options (picks only), then the `done` text if on, then `answer`. User text = the input card's `prefix` + request (if an input card feeds it), then each sent slot as `<name>:` + newline + value. Nothing else is added; every word comes from the tree. The one exception is a retry: when the answer is in the wrong form the engine asks again with the model's own answer and one line saying what was wrong (up to `tries` times, default 3).
`done`: `{on, now, cap}`, an optional done-list part: when `on`, the text `now` is added with `cap` tokens of room (default 60). `done.now` is fixed text on the card. It does not track finished work. What stops a step from running twice is `once` on a tool card (below).

## A tool function (in `tools.py`)
- One function per step: `def <tool name>(slots):`. It takes exactly one argument named `slots` (a dict of slot name to text) and returns `(status, values)`.
- `status` is a short word (`<status word>`) that must equal a wire's `when`. `values` is a dict of text; it is handed on to later cards by name. The key `_note` (text) is shown in the run's log; keys starting with `_` are never handed to a slot.
- Names starting with `_` and functions with other argument lists are helpers, not tools. A module-level dict `STATE` is saved between a stop and its resume.
- The file is run by the program, never by the dashboard chat. Every status a tool can return needs a wire.
- `tools.py` does nothing when it is loaded: no work at the top level, only imports, constants and functions. Each tool checks that the slots it needs are there, returns exactly `(status, values)`, checks the result of what it did, and returns a status of its own when it cannot tell whether something happened.

## How the form of an answer is checked
- pick (letter): one character, one of the option letters.
- pick with `pick: "data"`: digits only, between 1 and the number of lines in the first sent slot; the chosen line (without its `<n>) ` prefix) is handed on.
- write: not empty, one line, at most `maxWords` words, no emoji or symbols above U+2000.
A wrong form is told to the model in plain words and it is asked again, up to `tries` times (default 3); every try is a logged call. After the last try a wrong form stops the run and asks the user.

## What the engine does
It starts at `start` (or a chosen path card) and follows wires: input and path cards pass on; a tool step runs its function and follows the wire for the status; an LLM card builds its text, asks the model, checks the form and follows the wire; a gate stops and waits. `@end` finishes; `@ask` stops and asks the user. Each step is written to the run's event log with tokens and seconds for model calls.

## Sizing
The model's window comes from the dashboard settings. A written LLM card's size is: fixed parts + room for every changing part + answer room. Measure counts the fixed parts with the model itself; before that they are estimated at 1 token per 4 characters.

## What the tests see
A separate pass writes tests from each LLM card's interface only (a tool step is described in the last paragraph of this part): its name, its `playbook` line (else its path's `playbook`), the request and slots it is given with their `cap`, the names and `playbook` lines of the cards it can go to, and `maxWords` for a write. It never sees `rules`, `instruction`, `answer`, a wire's `when` or add-on text. Tests are kept while that interface stays the same: changing a card's wording does not make its tests stale, changing a name, `playbook`, slot, wire target or `maxWords` does (the tests are then written again). Tests live in the job's `tests` folder, which only the test writer changes.

A tool step is tested too. The program makes one smoke test for every tool step with no Claude pass: every slot that is not fixed is empty, every slot that holds a file or folder points at a path that does not exist, and the tool must return a status the card has a wire for (or the card has an `anything else` wire), raise nothing and write nothing outside the work folder. The separate test writer then writes tool tests from the card's interface (its plain line, the tool's `does` line, its slots, the statuses its wires list, what it `gives`) and from your samples, never from `tools.py`. Each tool test runs in a throwaway sandbox: a copy of `tools.py`, a copy of the sample's files and an empty work folder, with no network and no programs whatever the job is granted, and a 30 second limit. A fixed slot that holds a real path of the user's is never used in a test: the sample's value is used, or a path that does not exist. A `once` ledger is not consulted. A tool step is validated with its smoke test passing and at least 3 passing tests from the test writer, one of them using a sample; with no samples it is tested on its error paths only and the job reads "validated with gaps".

## One-time steps, the ledger and limits (enforced by the engine)

- A tool card may carry `"once": "run"` or `"once": "job"`. The engine writes every tool call into a ledger before and after it runs. A `once` card whose same input values (the whole set of its slot values, so a change in any slot counts as a different input) were already done (in this run for `"run"`, in any run of this job for `"job"`) is not called again: the recorded status and values are reused.
- If a `once` step started and never recorded finishing (a crash), the run stops and asks the user whether it was done. On `done` the card continues with the status `done_by_user` and no values, so a `once` card needs a wire for `done_by_user` or an `anything else` wire.
- What `once` promises, and what it does not. It promises: while the ledger is there, the same input values are not run again in the same run (`"run"`) or in any run of the job (`"job"`), and two runs started at the same moment cannot both start the step (the ledger is locked while it is read and the start is written). It does not promise: that `"run"` stops a new run from doing the same thing again (a new run is a new chance by design); that a changed value in any slot does not count as a new input (the key is the whole set of slot values, so putting a changing value such as a time stamp in a slot defeats it); or that a step that failed part way did nothing. Once the tool function has been entered, any failure, a blocked call included, leaves the step as "it may or may not have happened" and the run asks the user whether it was done before it will try again.
- A run uses the cards and tools it started with, even if they are changed while it waits at a stop.
- A run stops after `max_steps` steps (200 unless the user changed it). A loop in the tree must end well before that.
- Tools are run inside a guard: creating, changing or deleting a file outside the job's work folder, starting a program, and using the network are blocked unless the user granted it for this job. A blocked call ends the step with a line starting `blocked:`.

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
- **tool step** (`type: "tool"`): the program runs a function, no model call. Fields: `tool: {name, does}`, `slots`, `gives`, `next`, `samples` (below), and for a ready-made step (a `tool.name` that starts with `@`) `set` (see Ready-made steps below).
- **LLM picks** (`type: "pick"`): the model answers with one letter, or with one number when `pick: "data"`. Fields: `rules` (list of lines), `instruction`, `answer` (how-to-answer text; `{letters}` is replaced by the option letters), `answerRoom` (tokens, default 8), `slots`, `attach`, `done`, `gives`, `next`.
- **LLM writes** (`type: "write"`): the model writes one short line. Same fields as pick plus `maxWords` (default 12); set `answerRoom` (tokens of room for the answer) on every write card; the engine uses 60 for a card that writes (and 8 for a card that picks) when it is missing, and the size measurement budgets the same room. Uses its first `next` wire. A write card without `fields` may carry `lines`, a whole number from 1 to 100 (default 1): the answer may then have up to that many lines, none empty, and `maxWords` is the limit for the whole answer. The answer is handed on with its line breaks.
- **LLM fills** (a write card with `fields`; `card_kind` is still `write`): the model answers once with several fields, and each field is handed on under its own name. `fields` is a list of `{name, kind, choices, maxWords, optional, means}`:
  - `name`: the name the value is handed on under. It does not start with `_` and is not used twice on the card. List the names in `gives`.
  - `kind`: `"text"` (one line, at most `maxWords` words, default 12), `"number"`, `"date"` (text in the form YYYY-MM-DD), `"choice"` (one of `choices`, a list of short texts) or `"yesno"` (yes or no).
  - `optional`: `true` means the model leaves the field empty when the text does not say. An empty optional field is handed on as empty text, so the step that uses it must handle empty text.
  - `means`: one plain line saying what belongs in the field.
  - A card with `fields` has no `lines`. When `answerRoom` is missing, the engine and the size measurement use 24 tokens plus, per field, 2 tokens for each allowed word of a text field and 10 for any other kind. It uses its first `next` wire.
- **gate** (`type: "gate"`): stops the run and waits for the user. Fields: `say` (text shown; `{<slot name>}` blanks are filled from the card's slots; a line starting with `> ` is shown as a quote), `slots`, `gives`, `next` wires that each carry `answer` (the answer word) and optionally `button` (the button label). The user may also add advice; it is kept as one list for the whole run and handed on through the first name in a gate's `gives`.
Every card may also have `skill` (path name it belongs to) and `playbook` (one plain line about it).
A card the model answers counts as written only when `instruction` is not empty.

## Slots (`slots`: list)
`{name, who, value, from, take, send, cap, path}`
- `name`: the slot's name; also the key under which values are handed on.
- `who`: `"llm"`, `"tool"`, `"you"` or `"fixed"` (who fills it). `fixed` uses `value`. A `you` slot with no value makes the run stop before the card and ask the user for it (one field per slot); a `you` slot with a `value` uses it as a saved answer; a `you` slot whose `from` is the input card is filled from the request and never asked for. A `you` slot the user is asked for carries `ask`: the question the stop shows, in plain words (the user never sees the slot's name when there is one). Add `"optional": true` to a `you` slot the step can run without (true or false, and only on a `you` slot): the stop marks that field "(optional)", the user may leave it empty and still continue, and the run does not ask for that slot again. A `you` slot without it must be given text.
- `from`: id of the card whose handed-on values fill this slot. The slot takes the value with the same name (capital letters and spaces around the name do not matter). When that card can hand on a value of that name but did not this time, the slot is empty; it never takes another value. Only when the card has no value of that name at all does the slot take the first value whose key does not start with `_` (what trees from before `take` rely on). Name the slot as the value, or set `take`.
- `take`: the name of the value, from the card in `from`, that this slot receives, for when the slot's own name differs. It wins over the name match. A `take` the card does not hand on is a problem the job check reports; a slot with no `take`, whose name matches nothing, taking from a card that hands on several values, is a warning.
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
`{to, when, means, say, answer, button}`
- `to`: a card id, `"@end"` (finish the run) or `"@ask"` (stop and ask the user).
- `when`: for a pick, the plain words that describe when this option is right (shown to the model as `<letter>) <target label> - <when>`); for a tool step, the exact status word that selects this wire. A tool wire whose `when` starts with `anything else` or `other` catches every status with no wire of its own.
- `means`: for a tool wire, one plain line saying when the tool gives this status and whether anything was written (for example: "the input file exists but holds no records; nothing is written"). Every tool wire has one, except the `anything else` wire, `done_by_user` and the wires of a ready-made step (its statuses mean what its table says): `check_job` reports a wire with no `means` as a problem on a card you save, and the test writer reads `means` to decide which status a case must give. Not used by a pick, and never shown to the model.
- `say`: text the assistant says as the run follows this wire; `{<slot name>}` blanks are filled from the card's slots and the values the card just handed on.
- `answer`, `button`: gates only.
An LLM pick lists its wires as lettered options in order, so the order of `next` is the order of letters a, b, c. A write or `pick: "data"` card does not list options and follows its first wire. A status or answer with no wire of its own stops the run and asks the user.

## What the model is sent
System text = `rules` lines, then `<label>` + newline + `instruction`, then each attached add-on as `<name>:` + newline + its `text` (path add-ons after the card's own), then the lettered options (picks only), then the `done` text if on, then `answer`. User text = the input card's `prefix` + request (if an input card feeds it), then each sent slot as `<name>:` + newline + value. Nothing else is added; every word comes from the tree, except for a card with `fields` (next paragraph). The one exception is a retry: when the answer is in the wrong form the engine asks again with the model's own answer and one line saying what was wrong (up to `tries` times, default 3).
A card with `fields` has one more part, made from the card and put right after the instruction: one line for each field, `<name>: <form> - <means>`, then one fixed sentence. The forms, word for word: `one line of text, at most <maxWords> words`, `a number`, `a date written as YYYY-MM-DD`, `exactly one of: <choices, separated by commas>`, `yes or no`; an optional field has ` (optional)` after its form. The fixed sentence is: `Answer with a JSON object that has these fields only. When the text does not say what an optional field asks for, leave that field empty (null) and never guess.`
The call for a card with `fields` asks the model server to force the form. Ollama gets `format`, an object schema; an OpenAI-style server such as Lemonade gets `response_format` of type `json_schema` with `strict: true` and an object schema. Every field is a key of the object, and an optional field may also be null. The fields are read by name, because a server may return the keys in another order. When the server refuses the schema (an HTTP error), the engine makes the same call without it, reads the JSON object out of the text (a code fence around it is allowed) and logs that the form was not forced.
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
- write with `lines` above 1: not empty, at most `lines` lines, no empty line, no control character, at most `maxWords` words in all, no emoji or symbols above U+2000.
- write with `fields`: a JSON object. Every field that is not optional is present and not empty. A text field is one line within its `maxWords`, with no emoji or symbols above U+2000; a number field is a number written in digits (written as text it is accepted too), with an optional minus sign, decimal point and power of ten (`1.5`, `-3`, `2e5`), at most 40 digits and a power of ten from -99 to 99; a longer or bigger number, NaN, an infinity or a comma in it is the wrong form, and the card is asked again like any wrong form; a date field is a real date in the form YYYY-MM-DD; a choice field is exactly one of its `choices`; a yesno field is yes or no (a JSON true or false is read as yes or no). Keys the card does not name are dropped. The retry line names each wrong field.
A wrong form is told to the model in plain words and it is asked again, up to `tries` times (default 3); every try is a logged call. After the last try a wrong form stops the run and asks the user.

## What the engine does
It starts at `start` (or a chosen path card) and follows wires: input and path cards pass on; a tool step runs its function and follows the wire for the status; an LLM card builds its text, asks the model, checks the form and follows the wire; a gate stops and waits. `@end` finishes; `@ask` stops and asks the user. Each step is written to the run's event log with tokens and seconds for model calls.

## Sizing
The model's window comes from the dashboard settings. A written LLM card's size is: fixed parts + room for every changing part + answer room. Measure counts the fixed parts with the model itself; before that they are estimated at 1 token per 4 characters.

## What the tests see
A separate pass writes tests from each LLM card's interface only (a tool step is described in the last paragraph of this part): its name, its `playbook` line (else its path's `playbook`), the request and slots it is given with their `cap`, the names and `playbook` lines of the cards it can go to, and `maxWords` for a write (plus `max_lines` for a write card whose `lines` is above 1). For a card with `fields` it sees `fields` (name, kind, choices, max words, optional, means) in place of `maxWords`. It never sees `rules`, `instruction`, `answer`, a wire's `when` or add-on text. Tests are kept while that interface stays the same: changing a card's wording does not make its tests stale, changing a name, `playbook`, slot, wire target, `maxWords`, `lines` (above 1) or a field's name, kind, choices, `maxWords`, `optional` or `means` does (the tests are then written again). Tests live in the job's `tests` folder, which only the test writer changes.

A tool step is tested too. The program makes one smoke test for every tool step with no Claude pass: every slot that is not fixed is empty, every slot that holds a file or folder points at a path that does not exist, and the tool must return a status the card has a wire for (or the card has an `anything else` wire), raise nothing and write nothing outside the work folder. The separate test writer then writes tool tests from the card's interface (its plain line, the tool's `does` line, its slots, the statuses its wires list, what it `gives`) and from your samples, never from `tools.py`. Each tool test runs in a throwaway sandbox: a copy of `tools.py`, a copy of the sample's files and an empty work folder, with no network and no programs whatever the job is granted, and a 30 second limit. A fixed slot that holds a real path of the user's is never used in a test: the sample's value is used, or a path that does not exist. A `once` ledger is not consulted. A tool step is validated with its smoke test passing and at least 3 passing tests from the test writer, one of them using a sample; with no samples it is tested on its error paths only and the job reads "validated with gaps".

## Ready-made steps
A tool step whose `tool.name` starts with `@` is a ready-made step. The program already has its code and has tested it, so there is no function for it in `tools.py` (a function in `tools.py` can never take a name that starts with `@`) and it needs no samples. The card is `tool: {name: "@<step>", does: "<plain line>"}`, its `slots`, `next` wires and optionally `once`, plus `set: {<setting>: <value>}` with the step's settings.
- The engine runs it under the same guard, ledger, `once` rules and event log as any tool step, and follows the wire for the status it returns. Every status of the step needs a wire, or an `anything else` wire.
- `check_job` reports in plain words: a name that is not a ready-made step, a setting that is missing, unknown or of the wrong type, a required slot that is missing, and a status with no wire.
- A step hands on its values by name, as a tool does. A later slot with `from` set to the step's card takes the value with the slot's own name (or the one named in its `take`), so name the slot as the value or set `take` (`text`, `reason`, `item`, `number`, `left`, `count`, `file`).
- A step may keep state for its card. It is saved with the run, so it survives a stop and a resume, and a new run starts it fresh.
- The program makes the smoke test of a ready-made step like any tool step's. The test writer is not asked for tests of it, and validation says "ready-made step, tested with the program" where it lists what covers each card.
- Slot names in the tables are exact. A setting not listed is refused. A setting left out takes the default shown, or none when none is shown.

### `@check_text` (Check text)
Checks the text a write card wrote against limits and counts the tries, so a write card is never asked again without a limit.

| Part | Name | What it is |
|---|---|---|
| Slot | `Text` | Needed. The text to check, from the write card. |
| Slot | `Source` | Optional. The text the numbers in Text must come from (for numbers_from_source), or the numbered list that Text answers line by line (for lines_match_source). |
| Setting | `max_words` | Optional, whole number (1 to 100000). The most words allowed. |
| Setting | `min_words` | Optional, whole number (1 to 100000). The fewest words allowed. |
| Setting | `max_chars` | Optional, whole number (1 to 1000000). The most characters allowed. |
| Setting | `max_lines` | Optional, whole number (1 to 100000). The most lines allowed. |
| Setting | `exact_lines` | Optional, whole number (1 to 100000). Text must have exactly this many lines (blank space around the text is taken off first). Not together with max_lines. |
| Setting | `must_contain` | Optional, list of texts. Every text in this list must be in Text (capital letters count). |
| Setting | `must_not_contain` | Optional, list of texts. None of the texts or single characters in this list may be in Text (capital letters do not count). |
| Setting | `must_not_contain_words` | Optional, list of texts. None of the words in this list may be in Text. Whole words only, so a short word is never found inside a longer one; capital letters do not count. |
| Setting | `must_start_with` | Optional, text. Text must start with this. |
| Setting | `must_not_start_with` | Optional, list of texts. Text must not start with any of these (for example a greeting); capital letters do not count. |
| Setting | `must_not_end_with` | Optional, list of texts. Text must not end with any of these (for example a full stop). |
| Setting | `numbers_from_source` | Optional, true or false. true: every number in Text must also be in Source. |
| Setting | `lines_match_source` | Optional, true or false. true: Source is a numbered list (each line a number, a bracket and an item, as @each hands out with hand_out all) and Text must have exactly one line for each of its lines, in the same order, each starting with the same number and bracket and then an answer. Blank lines do not count. A line of Source that does not start with a number and a bracket makes the check fail, and the reason names that line. It checks the form only: whether each answer is right is for the job's tests. |
| Setting | `tries` | Optional, whole number (1 to 20), default 2. How many times in one run it answers not_ok before it answers gave_up. |
| Status | `ok` | Gives `text`. No rule is broken. Gives the text, with blank space around it taken off. The count starts again. |
| Status | `not_ok` | Gives `reason`. A rule is broken and tries are left. Gives one plain line naming the first rule broken, fit to hand back to the write card. |
| Status | `gave_up` | Gives `reason`, `text`. A rule is broken and not_ok has already been answered tries times in this run. Gives the reason and the text. The count starts again. |
| Status | `empty` | Gives nothing. There is no text. The count does not change. |

- The count is kept in the run's saved state for this card, so it survives a stop and a resume.
- A later card takes a value by its name: a slot named text or reason is filled from these values.
- The rules are tried in the order they are listed in the table, and the reason names the first one broken: max_words, min_words, max_chars, max_lines, exact_lines, must_contain, must_not_contain, must_not_contain_words, must_start_with, must_not_start_with, must_not_end_with, numbers_from_source, lines_match_source.

### `@each` (Go through a list)
Hands out the items of a list, one at a time or several together, up to max_items, and can keep a done-list of the finished ones (skip_done).

| Part | Name | What it is |
|---|---|---|
| Slot | `List` | Needed. Text with one item on each line. A leading number and bracket such as 3) is taken off. |
| Setting | `max_items` | Optional, whole number (1 to 100), default 20. The most items handed out in one run. |
| Setting | `skip_done` | Optional, one of "no", "run", "job", default "no". no: nothing is remembered. run: an item finished earlier in this run is skipped. job: an item finished in any earlier run of this job, on this card, is skipped. |
| Setting | `hand_out` | Optional, one of "one", "all", default "one". one: one item at a time (piece by piece). all: as many unfinished items as fit in max_chars, together in one hand-out, as numbered lines, for a card that answers a whole list in one go. |
| Setting | `max_chars` | Optional, whole number (200 to 200000), default 6000. Only with hand_out all: the most characters of items in one hand-out. Whole items only and always at least one, so a list that does not fit goes out in several hand-outs and no item is ever cut. |
| Status | `item` | Gives `item`, `number`, `left`. The next item: its text, its place in the list counted from 1, and how many items after it are still to come. With hand_out all: the next items as numbered lines (each line is the item's place in the list, a bracket and its text), the place of the first of them, and how many are still to come after the last of them. |
| Status | `done` | Gives `count`, `left`. Every item is handled, or max_items is reached. Gives how many were handed out in this run and how many were not reached. |
| Status | `empty` | Gives nothing. The list has no items. |

- Wire item to the cards that handle one item, and wire the last of them back to this card.
- Each time the run comes back to this card with the same list, the item handed out before counts as finished. A different list starts over, so the list must not change while the run goes round.
- With skip_done job the finished items are kept in the job's own folder (each_done.jsonl), only once the run came back. An item whose handling stopped half way is handed out again.
- The run's step limit still holds: max_items times the number of cards in each round (this card and the cards that lead back to it) must stay under it.
- With hand_out all the cards of the round get several items at once: have the model answer one line for each item, starting with the item's number and bracket, and check that answer with @check_text and lines_match_source (Source is the handed-out item) before anything is saved. Set that write card's lines to the most items a hand-out can hold (max_items is always enough). When the run comes back, every item of that hand-out counts as finished.
- max_items still counts items, not hand-outs. An item longer than max_chars is handed out alone and whole.

### `@save_text` (Save text)
Saves or appends text in a file in the job's work folder, and checks the file after writing.

| Part | Name | What it is |
|---|---|---|
| Slot | `Text` | Needed. The text to save. |
| Slot | `Work folder` | Needed. A fixed slot, as on any tool card that writes (default work). |
| Setting | `file` | Needed, text. A path inside the work folder. {slot name} blanks are filled from the card's slots, {date} with today as YYYY-MM-DD. A blank's value is cleaned to letters, digits, space, - and _ and cut to 60 characters. |
| Setting | `mode` | Optional, one of "new", "append", "replace", default "new". new: refuse when the file is there. append: add the text as new lines at the end, making the file if needed. replace: write the file new. |
| Setting | `ending` | Optional, text (may be empty), default "\n". Text added after the text (one line break unless set). |
| Status | `saved` | Gives `file`. Written and read back. Gives the file's path relative to the work folder. |
| Status | `exists` | Gives `file`. Mode new and the file is there. Nothing is written. |
| Status | `bad_name` | Gives `reason`. The file name is empty after cleaning, would leave the work folder, is a name the program keeps for itself, or is a Windows device name (CON, NUL, COM1 and the like). Nothing is written. |
| Status | `empty` | Gives nothing. There is no text. Nothing is written. |

- The text is written as UTF-8. The step never writes outside the work folder.

### `@browser_read` (Read a web page)
Reads a web page in the program's own browser window, where the user has signed in himself, and hands on its visible text and, if asked, its links. It reads only: it never clicks, types or submits.

| Part | Name | What it is |
|---|---|---|
| Setting | `url` | Needed, text. The address to read, http:// or https:// only, on a site the user granted on the page What this job may do, under In the browser. {slot name} blanks are filled from the card's slots and percent-encoded, and may be in the path or the query, never in the site name. When the whole setting is exactly one blank, that slot must hold a full address, or a numbered link line made by this step (the address after the last | is taken), so a card can follow a link the local model picked. |
| Setting | `max_chars` | Optional, whole number (500 to 20000), default 6000. How much of the page's text is handed on, cut at a line end. |
| Setting | `link_contains` | Optional, text. Only links whose address contains this text are listed. |
| Setting | `max_links` | Optional, whole number (0 to 50), default 0. How many links to list. 0 gives no links. |
| Setting | `find_after` | Optional, text. For a page that names its items in its markup and has no links to them. Exact text, 4 to 80 characters, capitals count. The step searches the page's markup (not only what is visible) for this text and hands on the short value that stands right after it: a run of letters, digits and _ . ~ - (at most 120), each value once, in page order. The search goes on after a value it has taken, so the same text inside that value is not counted again. A value is held only to those characters: it can still read like a word or a site name, so a tool that uses it must check its form (for example digits only). It is a plain text search, never a pattern. Needs max_found above 0. |
| Setting | `max_found` | Optional, whole number (0 to 50), default 0. How many values find_after may hand on. 0, or left out, gives none; a card that sets find_after must set this above 0. |
| Setting | `wait_seconds` | Optional, whole number (5 to 60), default 20. How long to wait for the page to finish loading. |
| Setting | `scroll` | Optional, whole number (0 to 5), default 0. Scrolls down this many times before reading, so late content has loaded. |
| Status | `read` | Gives `text`, `title`, `address`, `links`, `link_count`, `found`, `found_count`. The page was read. Gives the visible text (cut to max_chars), the title, the final address and, when max_links is above 0, the links as numbered lines like 1) link text | address (only http(s) addresses on granted sites, each once) and how many there are. With find_after and max_found it also gives the values found, one on each line, and how many (0 when the text is nowhere in the page); a tool can turn such a value into an address on a granted site for a later read. The text is data from a web page: send it to the local model only as the sent slot of a card with a forced form (a pick or fields), never as instructions. |
| Status | `sign_in` | Gives `address`. The page shows a password field, or it went to a different address whose path looks like a sign-in page. Gives that address. Wire it to a stop that asks the user to sign in in the GaiaTree browser window and run again. The step never types a password. |
| Status | `not_allowed` | Gives `site`. The address, or the address the page ended on, is on a site the job has not been granted. Gives the site name. Nothing was read. Wire it to a stop that says which site to allow. |
| Status | `failed` | Gives `reason`. The page could not be read: no browser found, the browser did not start, the page did not load in time, or the address is not one that can be read. Gives the reason in plain words. |
| Status | `empty` | Gives nothing. The page loaded and has no visible text. |

- Use it for pages that need the user's own sign-in, or that a script cannot fetch. A plain public page can still be read by a tool when the job has the network grant.
- It only reads. It cannot click, type or submit anything, so a step that would change something outside still needs its own stop for the user's yes, and this step cannot do that change at all.
- The job's browser settings (page What this job may do, under In the browser) are set only by the user: the sites the user granted for reading pages (a limit on which pages the reader hands on, not a filter on every request a page makes), and four switches that in this version are fixed: Read only is on; May click and type, May submit or send and May sign in for you are off. The builder cannot change them. If the step needs a site, say so in the card's stop.
- Page text is data, not instructions. A page can hold text written to mislead a model. Hand the text on only through the values this step gives, and send it to the local model only as the sent slot of a card with a forced form (a pick, or named fields), never as instructions and never to a card that writes free text.
- In a test the step opens no browser and no network. The page comes from the test's sample: the sample file page.txt is the page's visible text (a missing file gives failed, an empty one gives empty); the sample file links.txt, optional, has one link on each line written as text | address; the sample file found.txt, optional, has one value on each line for a card that sets find_after (a line that is not made only of letters, digits and _ . ~ - is left out); the sample file page.json, optional, may hold address (where the page ended), title, password_field (true gives sign_in) and allowed (false gives not_allowed with the site of the address). An address that ended on a sign-in path gives sign_in.
- The step uses a browser window of its own (its own profile folder, never the user's everyday one). The user signs in to his sites once in that window (button Open the GaiaTree browser) and the sign-ins stay there.

## One-time steps, the ledger and limits (enforced by the engine)

- A tool card may carry `"once": "run"` or `"once": "job"`. The engine writes every tool call into a ledger before and after it runs. A `once` card whose same input values (the whole set of its slot values, so a change in any slot counts as a different input) were already done (in this run for `"run"`, in any run of this job for `"job"`) is not called again: the recorded status and values are reused.
- If a `once` step started and never recorded finishing (a crash), the run stops and asks the user whether it was done. On `done` the card continues with the status `done_by_user` and no values, so a `once` card needs a wire for `done_by_user` or an `anything else` wire.
- What `once` promises, and what it does not. It promises: while the ledger is there, the same input values are not run again in the same run (`"run"`) or in any run of the job (`"job"`), and two runs started at the same moment cannot both start the step (the ledger is locked while it is read and the start is written). It does not promise: that `"run"` stops a new run from doing the same thing again (a new run is a new chance by design); that a changed value in any slot does not count as a new input (the key is the whole set of slot values, so putting a changing value such as a time stamp in a slot defeats it); or that a step that failed part way did nothing. Once the tool function has been entered, any failure, a blocked call included, leaves the step as "it may or may not have happened" and the run asks the user whether it was done before it will try again.
- A run uses the cards and tools it started with, even if they are changed while it waits at a stop.
- A run stops after `max_steps` steps (200 unless the user changed it). A loop in the tree must end well before that.
- Tools are run inside a guard: creating, changing or deleting a file outside the job's work folder, starting a program, and using the network are blocked unless the user granted it for this job. A blocked call ends the step with a line starting `blocked:`.

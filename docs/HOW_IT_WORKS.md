# GaiaTree: how it works

Back to the [README](../README.md).

## What you can check before you trust it

- **Piece by piece by default, several items together when useful.** A list step hands out one item at a time by default. Claude can set it to hand out several whole items together. A longer list then takes several rounds, up to `max_items` items in a run; an item larger than `max_chars` goes out alone and whole. The build rules tell Claude to add a check for one correctly numbered answer line per item. That check tests form; the job's tests must judge whether the answers are right.
- **Every card shows its size before it runs.** The dashboard shows an estimate of each card's tokens next to the count measured on your model. Before a card is sent, the engine counts the whole rendered chat exactly when the server can render and tokenize it. Tokenized messages plus learned template overhead are an estimate, including on Lemonade without /apply-template.
- **The model can only choose a listed move.** On a pick card the local model answers with one letter or one line number, and code checks it. On a card that fills fields, the model server is asked to hold the answer to the named fields, and code checks each one. Anything else is asked again or stops. Its answer is never run as code.
- **The job is checked at the start of every run.** The same check the dashboard shows (cards that cannot be reached, a tool that is missing, a slot that takes a value its card does not hand on, a loop of cards with no way out) runs before the first card. A problem on one card stops the run when it reaches that card, with the words and a note that nothing was run for it; the cards before it run as usual. Warnings never stop a run. It reads the job; it does not prove the tools do what they should.
- **Cards the model answers can be tested on your own model, and tool steps in a sandbox.** A job can be run before it is validated, so check the state the page shows (validated, stale, validated with gaps, or not validated) and any gaps it lists before you run it.
- **The numbers are published per runtime and per machine**, processor-only included (see [MEASUREMENTS.md](MEASUREMENTS.md)).

## Why small steps work

Small local models invent facts when you hand them a whole job, but they pass narrow, checked steps. So the trust moves from the model to the structure around it: Claude builds and tests the steps once, and the local model only chooses among moves the card allows. A finished tree runs with no Claude. It also runs with no cloud when your model server and the tools you grant are local; a remote server address or a tool you let use the network does reach out.

## How it works

1. **Add a job.** Describe it, or pick a folder a Claude Code session works out of. A source folder is read-only to GaiaTree.
2. **Claude lists what the job does.** You tick the things you want built.
3. **Claude builds each thing as cards**: steps the local model answers (a pick, a short piece of writing, or a few named fields filled in one answer), tool steps (small Python functions Claude writes, or ready-made steps it only sets up: check a text against limits, go through a list one item at a time, save text, read a web page), and stops that wait for your yes.

   The web step, `@browser_read`, reads a page in a browser window of its own (Microsoft Edge or Google Chrome, with its own profile folder), where you sign in to your sites yourself with the button "Open the GaiaTree browser". It only reads, and it hands on pages only from the sites you allow for each job ([What keeps it safe](SAFETY.md) says what that does and does not stop): on the page "What this job may do", under "In the browser", you list the sites, and the switches "May click and type", "May submit or send" and "May sign in for you" are off and cannot be turned on in this version, which only reads. When the step sees a sign-in page (a password field the page shows, or an address that looks like a sign-in page; not every kind of sign-in screen), it gives the result `sign_in`, and the build rules tell Claude to wire that result to a stop that asks you to sign in yourself. The step never types a password.
4. **A separate Claude pass writes tests** from the cards' descriptions only, without seeing how they were built. For tool steps the builder supplies small made-up sample files, the test writer says what should come out, and each tool test runs in a throwaway sandbox. Your local model runs the card tests. Failures go back to the builder, up to three rounds. The first batch of disputed tests in a build goes back to the test writer once; any dispute after that, and any the test writer keeps, waits for you.
5. **Run it.** Type a request, or set a loop. The local model picks the path and the next step on each card. A step that needs something from you stops and asks: a value to fill in, or a yes. Claude is told to put a stop that asks for your yes before any step that changes something outside your PC; the program warns about a missing one but does not force it.
6. **Something breaks later?** The run stops at that card. Try the step again, start over, or call Claude back to fix just that card.

## Layout

| Path | What |
|---|---|
| `runner.py`, `assemble.py`, `llm.py` | The engine: walks the cards, builds each card's text, talks to the local model |
| `treecheck.py` | The job check: reads a job and says what is wrong in plain words. The dashboard shows it and the engine runs it at the start of every run |
| `steps.py` | The ready-made steps (check text, go through a list, save text, read a web page): the code that runs for a tool step whose tool name starts with @ |
| `browser.py` | The web step's browser code: finds Edge or Chrome, keeps its own profile folder, reads a page over the browser's local control port (127.0.0.1) |
| `phone.py` | Optional helper a job's tools can import: reads an Android phone's screen and can tap, swipe and type over adb. Needs Android's platform tools (`adb`) on this computer, USB debugging turned on on the phone, and your grant for that job to start the program `adb`. No job uses it unless its tools import it; it can also be run by hand to look at the phone's screen |
| `dashboard/` | The local web page and its server, the tools Claude Code is given, the write guard, the test kit |
| `kit/` | The instructions Claude Code follows when it builds cards and when it writes tests |
| `jobs/` | Your jobs, on your computer only (not in the repository) |
| `gaiatree.py`, `skill/` | The compiler: a command line and a Claude Code skill that build a job from an existing program in your own Claude Code, with the dashboard's server, tools and kit (see [the compiler](COMPILER.md)) |

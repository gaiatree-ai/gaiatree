# Measurements

Everything here was measured on one desktop (Intel i7-12700KF, 64 GB RAM, an RTX 3070 with 8 GB and a TITAN V with 12 GB) on December 4, 2026. It is a first measurement, not a benchmark: one PC, one family of models, made-up jobs.

## In short

On one desktop, a 9B model passes 69 to 75 of 75 saved tests on a graphics card (Lemonade and Ollama) at 0.15 to 0.5 seconds a card, and 71 to 74 on the processor alone. A second measurement runs the same model on an 8 GB card through four made-up tasks both ways: piece by piece, and the whole task in one request. The tables, the method and the limits are below.

## The saved tests, by model and runtime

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

## Piece by piece against the whole task in one request

The same model (Qwen 3.5 9B, q4) on the same card (RTX 3070, 8 GB), every run started from the dashboard. A made-up job with an answer key: a club's inbox of 12 short notes and a dues list of 30 rows.
- **Piece by piece**: the step tree the program built. Code does the dates, the counting and the table work; the model answers small cards. Context 4,096.
- **Whole**: one model card, called once, gets the raw input and all the rules and writes the complete result. Context 8,192, so everything fits with room to spare.

Five rounds each way (three on Lemonade, two on Ollama); every run finished. The table shows the scores and the range of seconds seen.

| Task | Piece by piece | Whole | Seconds on Lemonade, piece / whole |
|---|---|---|---|
| Dues list, 30 rows: what is due this week and what is overdue | 14 of 14 right, none wrong | 10 to 11 of 14 right, and 14 wrong ones added | 2 / 3 to 4 |
| Weekly summary with 4 counts | 3 of 4 counts right | 0 of 4 | 5 to 6 / 6 to 9 |
| Sort 12 notes (category, needs a reply) | 21 of 24 | 21 of 24 | 6 to 7 / 3 |
| Pull 4 facts from each of 12 notes | 47 of 48 | 47 of 48 | 6 / 6 to 7 |

How to read it:
- Where the task needs dates, counting or a table, piece by piece did better although the whole request fit in memory easily: 14 of 14 against 10 to 11 with wrong ones added on the dues list, and 3 of 4 counts against 0 of 4 on the weekly summary. The gain comes from the structure: code does the arithmetic and the model answers small questions.
- Where the task is only reading short items, the two ways scored the same here. The whole request was faster for sorting (3 seconds against 6 to 7) and about the same for pulling facts. That is what the list step's setting `hand_out: all` is for; `one` stays the default, and a job's own tests have to show that grouping costs no accuracy there.
- On a real job with a table of about 39,000 tokens the whole request could not be loaded at all below a 65,536 context: Lemonade refuses it, and Ollama cuts it without saying so. Piece by piece never sent more than about 2,200 tokens in one call.

Limits: one PC, one model, one made-up job; five rounds a way show that the result repeats, not how it spreads. The piece-by-piece tree is not perfect either: it said 7 notes need a reply where the answer key says 8.

## How close a card's size is

The dashboard's card size is the fixed text plus the room set aside for the text that changes and for the answer. The table below measures something narrower. An independent audit counted the message text actually sent at four characters a token, rounded up, plus 20 for the chat markers, without the answer room, and compared that count with the input tokens the model server reported. It covers 638 calls in 198 runs on Qwen 3.5 9B, Q4_K_M, on December 4, 2026. This count of the sent text was within 20% on 79% of the calls; the saved card size, which also holds the reserved room, was within 20% of the tokens used on 22%.

| Kind of text sent | Calls | Count against the server's count (median) | Furthest under |
|---|---:|---:|---:|
| Plain prose and short requests | 407 | 2% over | 4% |
| Web page text | 153 | 21% over | none |
| Transcripts | 10 | 3% over | 2% |
| Mixed documents | 14 | 1% over | 18% |
| Table rows full of numbers, dates and names | 54 | 22% under | 44% |

- In these calls the largest ratio of server-reported input tokens to the count of the sent text was about 1.8, on table text. That is what was seen on one model, not an upper bound for other text or models. The build rules tell Claude to leave extra room on a card that sends such text and to test it.
- The table above measures the older four-characters-per-token estimate, not the tokenized-message estimate described below.
- Exact counts require the server to render and tokenize the whole chat with the same template settings. Tokenized message contents plus learned template overhead are estimates: trimming, token boundaries and content-dependent templates can change the total. This includes Lemonade when /apply-template is unavailable. Measure uses the whole-chat counter where available, otherwise 1-token model calls. Counts from another model are treated as estimates.
- What stays an estimate: tokenized messages plus learned template overhead when the whole chat cannot be rendered. When tokenization or calibration is unavailable, the fallback is about four characters a token plus 20 for chat markers, or measured fixed text plus that character estimate for the rest. The room a card reserves for changing text is a cap set in tokens of about four characters, so the card size shown before a run is still an estimate of the largest request, not the request itself.
- The window: the engine reads the context the model is loaded with where the server says so (Lemonade's health list, llama-server's /props, Ollama's list of loaded models) and holds each card to the smaller of that and the window setting, saying so once in the run's log when they differ. Before a card is sent, the run stops if the count plus the answer room is above that window; the stop says whether the count was exact or an estimate. After a call, it stops without using the answer if the server's input plus output count is above it.
- Server refusals: a server's "request exceeds the available context" answer (llama-server and Lemonade, and Ollama when the request carries truncate false, which the engine always sends) stops the run with the server's two numbers, and the answer is not used. Ollama honoring truncate false was seen on Ollama 0.40.16; it is not in Ollama's chat documentation, so on a server that ignores it a request that counts as shorter than it is can still be cut without notice.
- One model family on one PC. Other models split text differently.

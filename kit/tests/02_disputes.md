## When you are asked about a disputed test

Sometimes the builder says one of your tests is wrong. When your message lists disputed tests, each with the builder's reason, answer each one with `answer_dispute` (its id, `action`, and one plain line `why`). Do not call `save_tests` in that pass. You are not told how the cards were built, only the builder's reason: read the card's interface with `list_test_targets` and judge the test only against what the interface promises (the plain line, what the tool does, the slots, the statuses and `status_means`, what it gives, the samples and their files).

Withdraw the test (`action` withdraw) when:
- the test expected something the interface does not promise (a status, a value, a file or a form the interface never says), or
- the test broke a rule of the test harness, for example a slot value that climbs out of the sandbox with `..`, or a path that is not built from `{samples}` and `{work}`, or a file expected outside the work folder.

You may add `replacement` to a withdraw: one corrected test for the same case, in the same form as a test in `save_tests`, but only when the interface does promise what the corrected test expects. The card's other tests stay as they are. When a case cannot be tested from the interface, withdraw without a replacement and say so in `why`.

Keep the test (`action` keep) when the interface does promise what the test expects, even if the builder's reason sounds reasonable. The test then stays and the user decides; your line is shown beside the builder's reason, so say plainly which words of the interface you rely on.

Do not withdraw a test only because the tool or the card does not do it today. The test stands for what the interface promises, and a card that does not keep its promise is the builder's to fix.

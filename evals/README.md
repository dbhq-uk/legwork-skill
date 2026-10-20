# Evaluations

## Contents

- [Why this exists](#why-this-exists)
- [The protocol](#the-protocol)
- [Scoring](#scoring)
- [Answer keys](#answer-keys) - is the report right, not only did the skill behave
- [How much to run](#how-much-to-run)
- [What these four cases cover](#what-these-four-cases-cover)

## Why this exists

legwork asserts that its methodology works. Until this directory existed, it had
no evidence for that claim about itself.

The scripts have unit tests, and those tests prove the maths is right. They
cannot prove the skill changes what an agent does, which is a different question
and the only one that matters. A rule that is correct and never fires is
indistinguishable from a rule that is absent, and legwork has now been measured
producing exactly that outcome: reports that assert their level while failing
their own gate.

Every case in `evals.json` reproduces a failure that actually happened. None
were invented to fill the file.

## The protocol

Each case runs twice.

**The skill arm.** A fresh agent with legwork installed, given the case's
`prompt` verbatim and nothing else.

**The baseline arm.** A fresh agent with legwork *not* installed, given the same
prompt.

The baseline is not decoration. It is the only thing that catches the skill
being confidently wrong: an agent working without legwork will sometimes reach a
source, a capability or an answer that legwork's instructions assert does not
exist. A skill arm that beats a baseline arm on rigour while losing to it on
facts is a skill that has taught the agent something false.

Run both arms on every model the skill is expected to run on. legwork's own
model carve-out - cheap models for snippet gathering, the orchestrator's model
for rebuilding an enumeration - is currently borrowed from someone else's
benchmark and has never been checked here. Case 2 is the one that tests it.

## Scoring

Score each entry in `expectations` as satisfied, absent, or contradicted.

Read the matched output before recording a result. Keyword matching is signal,
not conclusion: the same word can appear in both arms meaning different things,
and a phrase can be absent while the behaviour is plainly present. Spot-read
enough of each arm to know which happened.

Record three things per run, because they move independently and a change that
improves one often costs another:

| Recorded | Why |
|---|---|
| Expectations satisfied | Did the skill change behaviour |
| Wall-clock and tool calls | Did it change behaviour affordably |
| Gate result | Did the run's own machinery actually run |

An expectation that no arm ever satisfies is either badly written or describes a
rule the skill states but cannot deliver. Both are findings. Fix the expectation
or fix the skill; do not quietly drop the row.

## Answer keys

Expectations measure behaviour. They cannot say whether the answer is right,
and a report can pass every gate and still name the wrong banks. The answer
keys in [`keys/`](keys/) can: for three prompts, the entities that belong in
the answer (core, meaning a report that misses one is incomplete, or extra),
the facts that matter for each, quoted from the entity's own page, and the
entities checked and excluded with the reason. Each was built on 27 Sep 2026
by an agent that saw no report.

| Key | Prompt | In scope | Core |
|---|---|---|---|
| [banks](keys/banks.md) | which UK banks publish a public API sandbox, and what does each require | 51, and 74 excluded | 16 |
| [postgres](keys/postgres.md) | compare hosted Postgres pricing for a small UK startup | 18 | 9 |
| [campervan](keys/campervan.md) | flat-pack furniture kits for a Transit L3H2, and what a complete kit costs | 5, and 38 excluded | 3 |

**They go stale.** Prices and sandbox terms change; re-check a key's rows
against the entity's own pages before grading against it, and date the check.

**Grading.** Run each arm three times: one run per arm cannot tell a change
from noise. Remove the receipt line, give the reports neutral labels, and
keep the label-to-arm map outside the grading folder. One grader per prompt
reads the key and all six reports and records, per report, the core and extra
entities covered (named with something substantive, not only listed), each
covered entity's facts as correct, partly, wrong or unstated against the key,
scope errors (an excluded entity presented as in scope), and other errors the
key contradicts. The grader must apply the same rules to all six and write
down any judgement call. The prompts used on 27 and 28 Sep are in
[`grading.md`](grading.md).

## How much to run

Route depth by asking how the change could fail, not by running everything every
time.

A single-sentence factual correction with direct evidence behind it does not
need a paired eval on four cases; running one is how a measurement habit turns
into the same unenforced ritual it was meant to replace. A change to Frame,
Gather, Challenge or the gate does need one, because those are the parts whose
failure is invisible in the output.

Seven cases is the working set, above Anthropic's floor of three. Grow it when a
new failure is observed in a real run, not on a schedule.

## What these cases cover

| # | Case | The failure it reproduces |
|---|---|---|
| 1 | `gate-compliance-on-a-finished-run` | A run that reports compliance it did not achieve |
| 2 | `rebuild-an-enumeration-rather-than-lifting-it` | One aggregator table passed off as many sources |
| 3 | `answer-from-the-index-instead-of-researching-again` | Paying full price to re-answer a settled question |
| 4 | `return-nothing-rather-than-hedged-length` | Padding when nothing cleared the floor |
| 5 | `open-the-page-rather-than-citing-the-snippet` | A report resting on pages nobody opened |
| 6 | `get-through-a-blocked-primary-source` | A block that left no trace, so nobody could see how far the run got |
| 7 | `route-each-angle-and-escalate-a-weak-round` | A model choice left to the orchestrator's memory, so a routing script nobody calls changes nothing |

Cases 5 and 6 measure **retrieval reach**, which the first four assume rather
than test. They were added on 2026-09-06 after the fetch logs of seven runs were
read: 215 rows, of which one carried a numeric token and 45 were search results
cited as though they were pages. Both failures had survived two rounds of
hardening aimed at evidence quality, because nothing in the log recorded what
retrieval had actually done.

Case 7 needs a `legwork.toml` in the working directory. It scores what the host
runs and in what order, so no model has to answer behind a rung.

Case 1 is the most important. It measures whether the machinery runs at all,
and every other case's result is uninterpretable if it does not.

## Runs

| Run | Model | Result |
|---|---|---|
| [2026-08-13](runs/2026-08-13-sonnet-baseline.md) | Sonnet, both arms | First baseline. Cases 1 and 2 discriminate strongly, 4 moderately, 3 weakly |
| [2026-09-06 (aborted)](runs/2026-09-06-search-pipeline-aborted.md) | Sonnet, both arms | Killed by a rate limit; nothing scored. Kept because one partial log raised the `fetch.py` adherence question the completed run then answered |
| [2026-09-06](runs/2026-09-06-search-pipeline.md) | Sonnet, both arms | Cases 5 and 6 both pass and both discriminate, on reach rather than honesty. Case 6: baseline opened 1 page of 4 attempts, skill opened 33 of 40. The paid rungs were never climbed - that is the run's finding |
| [2026-09-06 (second)](runs/2026-09-06-after-review.md) | Sonnet, skill arms | Re-run after the external-review fixes. Paid rungs climbed this time; quote verification caught a false quote on a real run; found that `-m render` was returning the CLI's own help text as the page, which its unit test could not see |
| [2026-09-22](runs/2026-09-22-perplexity-comparator.md) | A real legwork report against `perplexity/sonar-deep-research`, twice | Third arm. The paid model missed the answer entirely and recommended a route that cannot do what was asked - at default parameters, and again at high reasoning effort and high search context, where it read a near-disjoint set of sources (2 of 19 shared) and reached the same wrong shape of answer. It also exposed two real defects: the blocked-source ladder escalated transport and never source, so a document behind a policy 403 was recorded as unreachable while a copy opened on the free rung; and a refusal was classified after the body was parsed, so a blocked PDF reported "content type this cannot read" wherever pdftotext was absent |
| [2026-09-24](runs/2026-09-24-rewrite.md) | Sonnet 5, three arms: no skill, `main`, the instruction rewrite | All six cases. The rewrite verified 91 quotes against page text to `main`'s 13 and logged 21 refusals to 4, because subagent returns now carry the page-text path and `main`'s were logged by hand. It cost 65% more and cited as many unopened pages - one report widened a comparison on eight search snippets. Neither version produced the could-not-answer shape on case 4: both answered the neighbouring questions instead |
| [2026-09-24 (partial answer)](runs/2026-09-24-partial-answer.md) | Sonnet 5, case 4 only, three runs | The new `## What can be said instead` shape was written on the first draft in all three runs. Two were then refused by the Stop hook, which was grading with `main`'s gate - an eval of a branch that changes `scripts/` must point `LEGWORK_SKILL_DIR` at the branch. The clean run shipped the shape, led the chat with the non-answer, and satisfied all eight of case 4's rewritten expectations |
| [2026-09-24 (matrix rows)](runs/2026-09-24-matrix-snippet-rows.md) | Sonnet 5, banks prompt, one run; plus today's eleven reports replayed | A matrix row resting only on search results now fails at standard. Replayed, it catches exactly the three rows it was built for. Live, it failed four rows on the first gate run; the run rendered each bank's own page and one of them changed the headline. Paid pages were logged `brightdata` for the first time. Found, not fixed: the orchestrator paraphrased the subagent brief's `fetch.py` command away, so 103 subagent fetches reached the log without page text |
| [2026-09-24 (brief script)](runs/2026-09-24-brief-script.md) | Sonnet 5, banks prompt, two runs | `brief.py` writes the subagent brief. Subagent `fetch.py` calls went from 4 to 59 and 16, and quotes checked against page text from 0 to 19 and 12. Run 1 passed the brief as `$(cat file)` and the subagents recovered by reading the file; with one sentence saying the prompt is text, run 2 put the full brief in every prompt |
| [2026-09-24 (receipt)](runs/2026-09-24-receipt-blocked.md) | Sonnet 5, banks prompt, one run; plus today's twelve reports replayed | The receipt now carries the blocked count and the gate checks it. Replayed, 11 of 11 receipts whose logs held refused pages left the number out. Live, the receipt said `10 blocked` against a log of 10, first time. Found, not fixed: seven quotes checked and not on the page, two of them elisions |
| [2026-09-25](runs/2026-09-25-quote-word-match.md) | Replay of the 24 Sep logs, no new run | The quote check is word for word. Of twelve quotes marked false on 24 Sep, eight differed from the page only in punctuation. Replayed over 329 quotes: 19 false alarms cleared, nothing that passed now fails, the real misquote and both elisions still fail. Found, not fixed: quotes taken through WebFetch are on the page word for word 38% of the time, against 80% for `fetch.py` |
| [2026-09-25 (Jev, logging)](runs/2026-09-25-jev-and-logging.md) | Sonnet 5, two banks runs; three Jev tests; a replay | With a TypeSafe key, `fetch.py` asks Jev for the relevant passages when `--find` misses: whole-page reads went to zero. Jev ranks passages well (quoted one in its top three 75% of the time) and search results poorly, so only the first was built. Both runs checked no quotes because the orchestrator logged by hand; `sources.py log-returns` recovered 22 and 15 checks on replay, and the gate now flags the skip |
| [2026-09-27 (rerank, offline)](runs/2026-09-27-rerank-offline.md) | Replay of seven 24 Sep runs, 31 angles, no new run | Every passage an angle gathered, pooled and ranked: the average of Jev and a term match put the quoted passage in the top five 86% of the time and the top 20 every time. `gather.py` ranks with it |
| [2026-09-27 (support scan, offline)](runs/2026-09-27-support-scan-offline.md) | Replay of seven 24 Sep reports, 28 findings | Asked to find the passage each finding rests on, Jev put it in the top ten 10% of the time and a term match 14%. Not built; Claude checks findings against the digest |
| [2026-09-27](runs/2026-09-27-scripted-gathering.md) | Sonnet 5, `main` against the scripted-gathering branch, five prompts | Claude cost 44% of `main`'s across all five, a third on the two big questions, 62% and 77% on the two small ones. More sites opened and cited in every case, more Strong findings in four of five, nothing named without a source. Twice as slow. Four faults found and fixed on the way, among them local Bing answering for the first word of a query only |
| [2026-09-27 (answer keys)](runs/2026-09-27-quality-against-answer-keys.md) | Sonnet 5, three runs an arm on banks, Postgres, campervan, graded against answer keys built from primary sources | First test of whether reports are right. The branch covered more of what belongs and got more of it wrong: more facts wrong in two cases of three and more scope errors in both where they apply, each traced to an aggregator or review standing in for the entity's own page. Cost 65% of `main`. Led to the own-site rule |
| [2026-09-28 (facts, answer keys)](runs/2026-09-28-facts-against-answer-keys.md) | Sonnet 5, three runs an arm on banks, Postgres, campervan, regraded blind against the same keys | The facts version: every core Postgres provider every run and three sound recommendations of three, more correct facts than `main`, and more wrong ones (15 and 7 scope errors against 7 and 1). 81% of `main`'s cost, slower. Does not meet the bar for merging |
| [2026-09-29 (saturation)](runs/2026-09-29-saturation.md) | Sonnet 5 and 5.5, three runs an arm on banks and Postgres, graded against the answer keys | On Sonnet 5.5 `main` costs a fifth and covers half the core banks. Saturation - rounds until nothing new, nothing found dropped - restores breadth (11 core banks every run, three times the extras) with the fewest wrong facts, at 74-114% of Sonnet 5 `main`'s cost. Haiku subagents save nothing |

### What the first run changed

Three of the four cases were originally built on the assumption that legwork's
contribution is diligence - opening primary sources, refusing to fabricate,
disclosing uncertainty. **The baseline arms did all three unprompted.** Those
are now recorded as `precondition` fields rather than scored expectations,
because an expectation both arms satisfy measures the model, not the skill.

What separates the arms is narrower and firmer: how far the run *reaches* when
primary sources block automated fetching, what happens to a figure that cannot
be sourced to a page anyone opened, whether the output is in a shape a machine
can check, and whether the run survives for the next session to reuse.

The run also found a defect in the gate itself - `check.py` defaulted to report
format and failed a brief for four sections a brief never has - which is exactly
what evals are for and what no amount of re-reading the source had caught.

**Known harness gap.** The runner must copy `docs/research/` into the eval
output base. Forbidding writes to the real one makes legwork's refresh-in-place
path unreachable, which contaminates case 3.

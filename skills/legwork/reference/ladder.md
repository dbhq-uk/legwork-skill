# The model ladder and legwork.toml

## Contents

- [What it is](#what-it-is)
- [The example](#the-example)
- [Every key and its default](#every-key-and-its-default)
- [Profiles](#profiles)
- [Routing and escalation](#routing-and-escalation)
- [Running an openai rung](#running-an-openai-rung)
- [Plug-in providers and trust](#plug-in-providers-and-trust)
- [Exit codes](#exit-codes)

## What it is

Retrieval does not need the strongest model on every angle. A ladder of models, cheapest first, lets a narrow
question run on a small one and sends list-building, primary-source and comparison angles higher. A weak result is
re-run one rung up.

**The core checks are not configurable.** The source log, the quote check, the independence check, the gate and
the receipt line always run. A `[core]` table, a key named for one of them, or any `skip_`, `disable_` or `no_`
key is refused. The config chooses which model does the work and how much to spend, never how much checking happens.

With no `legwork.toml` everything runs on the built-in ladder: rungs 1 to 3 (Haiku, Sonnet, Opus), simple rules, no
budget. Version 1 behaviour, the report format and the research index are unchanged.

`config.py` finds the file in this order: `--config PATH`, `$LEGWORK_CONFIG`, then `legwork.toml` in the working
directory or any parent up to the git root. Outside a git repository only the working directory is searched.

```
python3 ${CLAUDE_SKILL_DIR}/scripts/config.py check [--config PATH]   # exit 0 valid, 2 not
python3 ${CLAUDE_SKILL_DIR}/scripts/config.py show  [--config PATH]   # resolved config as JSON
```

Validation fails closed. An unknown key, a bad value, a duplicate or missing rung, a role naming a rung that does
not exist, a credential written in the file, or an attempt to configure a core check is an error that names the
key. A secret never goes in the file: `api_key_env` names an environment variable, and `show` prints that name and
whether it is set, never the value.

Treat `legwork.toml` like code. A `[[rungs]]` endpoint receives task text and page passages, and a provider
`command` is run, which is why plug-ins have a [trust gate](#plug-in-providers-and-trust). Read a config you did not
write before you use it.

## The example

```toml
# legwork.toml - one file per project. Everything here is optional.
profile = "default"

[roles]
framing = "rung:3"
retrieval = "ladder"
challenge = "rung:2"
synthesis = "rung:3"

# Rung 0 is a local model on any OpenAI-compatible endpoint.
[[rungs]]
number = 0
name = "local"
kind = "openai"
model = "local-model"
endpoint = "http://127.0.0.1:8000/v1"
api_key_env = "LOCAL_MODEL_API_KEY"
price_in = 0.0
price_out = 0.0
max_concurrency = 2

[[rungs]]
number = 1
name = "haiku"
kind = "claude"
model = "haiku"
price_in = 0.1
price_out = 0.5

[[rungs]]
number = 2
name = "sonnet"
kind = "claude"
model = "sonnet"
price_in = 2.0
price_out = 10.0

[[rungs]]
number = 3
name = "opus"
kind = "claude"
model = "opus"
price_in = 4.0
price_out = 20.0

[routing]
list_start = 2
primary_start = 2
comparison_start = 2
narrow_start = "lowest"
unsure_probability = 0.6
deep_floor_bonus = 1

[escalation]
min_checked_quotes = 2
min_entities = 3
weak_below = 0.4
max_escalations_per_angle = 1

[budget]
max_tokens = 2_000_000
max_cash = 5.0

[[providers.plugin]]
name = "registry-lookup"
kind = "search"
command = ["python3", "registry_lookup.py"]
local = true

[profiles.quiet]
extends = "cheap"
jev = false
max_escalation_rung = 2
```

The prices in the example are examples, in dollars per million tokens: check them against the provider's pricing page before you rely on them (last checked 22 October 2026 against the Anthropic API pricing page).

## Every key and its default

Top level: `profile` (`"default"`), `roles`, `rungs`, `routing`, `escalation`, `budget`, `providers`, `profiles`.

| Key | Default | Meaning |
|---|---|---|
| `profile` | `"default"` | A built-in or custom profile, see below |
| `roles.framing` | `rung:<top>` | Model for the Frame phase |
| `roles.retrieval` | `ladder` | `ladder` lets `route.py` pick the rung per task |
| `roles.challenge` | `rung:<top>` | Model for the Challenge phase |
| `roles.synthesis` | `rung:<top>` | Model for the write-up |
| `[[rungs]]` | Haiku 1, Sonnet 2, Opus 3 | The ladder, see below |
| `routing.list_start` | `2` | Start rung for an angle that needs a complete list |
| `routing.primary_start` | `2` | Start rung for an angle that needs a primary source |
| `routing.comparison_start` | `2` | Start rung for a comparison |
| `routing.narrow_start` | `"lowest"` | Start rung for one narrow fact: a rung number or `"lowest"` |
| `routing.unsure_probability` | `0.6` | Jev's best shape below this is "unsure": start one rung higher |
| `routing.deep_floor_bonus` | `1` | Rungs added at level deep to list and primary angles |
| `escalation.min_checked_quotes` | `2` | Quotes that must appear in their saved page text |
| `escalation.min_entities` | `3` | Entities a list angle must name |
| `escalation.weak_below` | `0.4` | Mean Jev relevance (0 to 1) of the verified quotes below which a result is weak |
| `escalation.max_escalations_per_angle` | `1` | Times one angle may be sent up a rung |
| `budget.max_tokens` | none | Tokens per run, input plus output; none is unlimited |
| `budget.max_cash` | none | Spend per run in dollars; none is unlimited |
| `[[providers.plugin]]` | none | `name`, `kind` (`search` or `fetch`), `command` (string or list), `local` (default `false`), `timeout` (seconds, default `60`). See [plug-in providers](#plug-in-providers-and-trust) |
| `[profiles.NAME]` | none | A custom profile, see below |

A role is `ladder`, `rung:N` or the name of a rung.

A `[[rungs]]` entry has: `number` (required), `name` (default `rung<N>`, `local` for 0), `kind` (required: `claude`,
`openai` or `codex`), `model` (required), `endpoint` (required for `openai`, not allowed otherwise), `api_key_env`
(`openai` only, an UPPER_CASE variable name), `price_in` and `price_out` (dollars per million tokens, default `0.0`,
not negative), `local` (default: true for an `openai` rung whose endpoint is loopback, private, link-local, in
the shared range 100.64.0.0/10 or `localhost`; a hostname needs `local = true` set by hand), `max_concurrency` (default `1`).

- `claude` rungs are run by the host agent as subagents with the model alias. `codex` rungs are run by the host too.
  `openai` rungs are run by scripts against an OpenAI-compatible endpoint.
- Rung numbers run without gaps from 0 or from 1. Rung 0 must be local. Define only a rung 0 and the built-in
  rungs 1 to 3 are kept; define any rung from 1 up and the ladder is exactly what you wrote.
- The built-in prices are list prices when this was written. They drive the cash budget and the receipt line.

## Profiles

| Profile | Effect |
|---|---|
| `default` | Routing as configured |
| `cheap` | Start one rung lower than routed, never below the lowest rung of the ladder. Escalation stops at rung 2 |
| `thorough` | Start no lower than rung 2. Escalation may go to the top |
| `local_only` | Only local rungs. Jev, Bright Data, Exa and every hosted model are off. Nothing leaves the local network except page fetches |

`local_only` is an error if no rung is local, or if a role names a rung it excludes. Jev sends task text and page
passages to TypeSafe, which is why `local_only` switches it off. Each user supplies their own key:
`TYPESAFE_API_KEY`, or the file `fetch.py` reads.

A custom profile sets the same knobs under `[profiles.NAME]`: `extends` (a built-in profile, default `default`),
`start_offset` (whole number, rungs to move the start), `min_start`, `max_escalation_rung`, `local_only`, `jev` and
`network_search` (booleans). A custom profile cannot reuse a built-in name, and cannot turn `jev` or
`network_search` on while `local_only` is on.

Every optional part falls back to the careful path when it is off or unsure: a higher rung, more checking, or stopping.

## Routing and escalation

`route.py` reads the wording of the angle. Without Jev:

- list: every, all, each, complete list, list of, enumerate, which vendors/suppliers/banks
- primary: official, regulation, regulator, filing, specification, standard, statute, datasheet, legal text,
  primary source
- comparison: compare, versus, vs, difference between, which of, how do X and Y differ, or `--effort comparison`
- otherwise narrow

Two shapes matching is "unsure". With Jev (a key is set and the profile allows it) one typed question asks what the
angle mainly requires and the answer is a probability for each shape. The start rung comes from `routing`, then
deep adds `deep_floor_bonus` for list and primary angles, unsure adds one, and the profile is applied last. A start
rung the ladder lacks rounds up to the next one that exists. If Jev is down or errors, the rules decide and the
output says `"judge": "rules"`.

`escalate.py` calls a result weak when fewer than `min_checked_quotes` quotes appear in their saved page text, a list
angle names fewer than `min_entities` entities, every opened source on a list angle is one independence party,
no gaps came back, or (with Jev) the verified quotes score below `weak_below`. A weak result goes one rung up unless it
is at the top of the ladder, at the profile's limit, or at `max_escalations_per_angle`. Then it is accepted with
`"weak": true`, and the report says the angle is not saturated and why.

Each call is recorded in `<run>.components.jsonl` beside the fetch log. The host records the subagents it runs with
`components.py add`, and `components.py line` prints the routing spread for the receipt.

## Running an openai rung

The host cannot run an `openai` rung as a subagent, so `localrun.py` does. It writes the brief with `brief.py`, then
loops against the rung's chat completions endpoint. Every model turn is one JSON object, so no native tool calling
is needed: `{"tool": "search" | "fetch" | "platform" | "final", "args": {...}}`. The tools are `search.py` (and any
search plug-in), `fetch.py` and `platforms.py`; `final` carries the objects the brief asks for, and ends the run.

```
python3 ${CLAUDE_SKILL_DIR}/scripts/localrun.py --angle "..." --effort narrow --tsv "$OUT/$BASE.tsv" \
  --rung 0 --out /tmp/legwork-returns-1.txt
```

- A malformed turn gets one correction. A second in a row costs a step. At `--max-steps` (30) the model is asked once
  for its final answer. `--timeout` (900 seconds) and the config `budget` also stop the run, and what exists is written.
- Tool output is cut to `--max-output` characters (6000) before it goes back. Old output is dropped when the
  conversation passes `--context-chars`.
- The output is JSON lines in the shape `sources.py log-returns` reads and always ends with a gaps object. The runner
  does not take the model's word for what it opened: a URL is marked opened only if this run fetched it, a search
  result goes back as a lead, and a URL no tool returned is dropped and noted in the gaps.
- The key is read only from the variable named by `api_key_env`. It is never printed, logged, written, or passed to
  the tool scripts or plug-ins. In `local_only` a rung that is not local is refused.
- A local model is expected to be weaker on list angles. The runner does not try to make up for that:
  `escalate.py` judges the result like any other and sends a weak one up.

## Plug-in providers and trust

A `[[providers.plugin]]` entry adds a source of leads or pages. `command` is a list, or a string split with `shlex`.
`{query}` (search) or `{url}` (fetch) is replaced inside one argument and nothing runs through a shell, so a query
holding `;` or `$(...)` is only text. A relative path is read from the config's directory. The plug-in prints JSON lines:

```
search  {"url": "...", "title": "...", "snippet": "..."}
fetch   {"url": "...", "status": 200, "text": "..."}
```

What a plug-in returns is still only what it is. A search result is a lead: open the page with `fetch.py` before you
quote it. A fetched page is saved by `fetch.py`'s own writer under the URL that was asked for, logged as `direct`,
and its quotes are checked against that saved text. A plug-in cannot mark anything opened or verified, and a
failed or slow one (past its `timeout`, or printing more than 200 KB) is a gap in the run, not an error.
`localrun.py` asks search plug-ins alongside `search.py`, with up to four wordings, and tries fetch plug-ins when
`fetch.py` fails. `providers.py list | search | fetch` runs them by hand.

**Trust.** A `legwork.toml` in a cloned repository could name any command. Plug-ins run only when the config was
passed with `--config`, or when its sha256 is a line in `~/.dbhq/legwork/trusted-configs`. Otherwise the script exits
2 and says so. `config.py trust --config PATH` prints the file, asks nothing, and appends the hash. Any later edit
changes the hash and withdraws the trust. `$LEGWORK_CONFIG` and discovery from the working directory are not
"passed". In `local_only` only a plug-in with `local = true` runs.

## Exit codes

| Script | Code | Meaning |
|---|---|---|
| `config.py` | 0 / 2 | valid / invalid or unreadable |
| `route.py` | 0 | routed, one JSON object on stdout |
| | 2 | bad arguments or invalid config |
| | 3 | budget spent: `{"budget": "exhausted", ...}`. Stop gathering and report a partial answer |
| `escalate.py` | 0 | judged: verdict `accept` or `escalate` |
| | 2 | bad arguments, unreadable returns or invalid config |
| `components.py` | 0 / 2 | ok / bad input |
| `localrun.py` | 0 | done: a final answer, or the step or time cap with what it had |
| | 2 | bad arguments or config, not an `openai` rung, `local_only` refusing a hosted rung, or untrusted plug-ins |
| | 3 | budget spent. What exists is written. Stop gathering |
| | 4 | the model is unreachable. Run the angle one rung up |
| `providers.py` | 0 | done, gaps included |
| | 1 / 3 / 4 / 5 | fetch: error / blocked / unusable content / address refused |
| | 2 | untrusted config, bad config or no such plug-in |
| `config.py trust` | 0 / 2 | hash added / invalid or no config |

# Keiro first: search.py asks Keiro Lite, with Google as the fallback

**Date:** 2026-12-31
**Status:** approved by Dan and built, 31 December 2026. The eval did not meet the merge bar as written: coverage up slightly, scope errors up (`evals/runs/2026-12-31-keiro-first-against-answer-key.md`). Dan chose to merge with the bar missed, 31 December 2026.
**Scope:** `search.py`, `bd_search.py`, their tests, the wordings rule in `SKILL.md`, `README.md`, `SECURITY.md`, `AGENTS.md`, one eval

## Why

`search.py` sends every wording to Google through Bright Data. On 31 December 2026 that route was failing about a quarter of calls and hiding most destinations behind `google.com/goto` redirects (#49), so leads could not be merged or recognised by site. Keiro Lite returns real addresses and costs very little.

Fifteen wordings over three questions (UK business accounts, managed Postgres, letter APIs), same day. "Relevant" is Jev's score, a ranking aid and not a human judgement.

| | Keiro Lite | Keiro Search | Google |
|---|---|---|---|
| Calls that worked | 15 of 15 | 15 of 15 | 11 of 15 |
| Leads, after merging | 222 | 143 | 97 (76 redirects) |
| Scoring 0.5 or more | 46 | 39 | 31 |
| Scoring 0.7 or more | 6 | 4 | 9 |
| Seconds a call | 0.3 to 10.7 | 3.4 to 6.1 | not compared |
| Credits a call, paid plan | 0.0375 | 0.5 | - |

Google still finds the strongest few. More leads is not a better report either: the October eval showed that. So the merge depends on the eval below, not on this table.

## Goals

- Every wording goes to Keiro Lite when a key is set.
- A wording Keiro cannot answer goes to Google in the same call.
- A Google lead carries its real address.

**Not goals:** reading pages with Keiro, its Answer or Deep endpoints, replacing Exa or WebSearch, a shared rate limiter across projects.

**Would make it a failure:** legwork needing a Keiro key, a failure hidden from the status line, or reports that get wider and less right.

## Approaches

1. **Keiro first, Google as fallback. Chosen by Dan, 31 December 2026.** Fast, cheap, one set of leads to read. Loses some of Google's strongest leads.
2. **Both on every wording.** Widest, and keeps those leads. More to read, and every call waits for Google.
3. **Keiro behind a flag.** Safest, but the default stays degraded.

## Design

### Keiro provider

- `POST https://api.keirolabs.cloud/api/v2/search/lite`, `count` 20, standard library only, our own `User-Agent`.
- Key: `KEIRO_API_KEY`, else `~/.dbhq/legwork/keiro-api-key`, handled exactly as Exa's is, including scrubbing it from recorded reasons. An executable key file is run and its output is the key, so a password manager can hold it.
- One ranked list per wording, labelled `k1`, `k2` and so on.
- Language is sent when given, joined with the country (`en-GB`). Lite has no country setting, so the wordings rule gains one sentence: name the country in the wording when place matters.

### Search operators

Keiro read `-crypto` as a request for crypto pages. Its filter fields work, so the wording is translated first:

| In the wording | Sent as |
|---|---|
| `site:example.com` | `includeDomains` |
| `-site:example.com` | `excludeDomains` |
| `-word`, `-"two words"` | `excludeTerms` |
| `filetype:` | the wording goes to Google instead; Keiro ignored it. With no Google, it goes to Keiro without the operator |

The record keeps the original wording and what was sent.

### Fallback

`--engine` gains `auto` (the new default) and `keiro`. `google`, `bing` and `both` keep their meanings.

| Case under `auto` | Behaviour |
|---|---|
| No Keiro key | Every wording to Google, as today; status says `keiro: no key` |
| 401, 402 or 403 | Not retried; the wording goes to Google |
| 429 or 503 | Waits `Retry-After` and retries once if time allows, else Google |
| Timeout, 5xx or bad JSON | Retried once if time allows, else Google |
| Zero results | A success; no fallback |
| Bright Data missing too | Recorded as failed; exit 4 only if no provider answered |

The status line shows both, for example `keiro 7/8 ok (1 failed) · google 1/1 ok (fallback)`. The deadline contract is unchanged.

### Google redirects (#49)

`bd_search.py` keeps `display_link` as `display_url` and adds `domain`. It resolves each `google.com/goto` link by reading the redirect's `Location` header, without opening the destination. This is best effort: in testing Google answered some links with a "Verifying your request" page, and retrying those did not help. A link that does not resolve keeps its redirect, and the lead names its site before the link. This helps everyone who has no Keiro key.

### Documents

`SECURITY.md` says wordings go to Keiro when a key is set. `README.md` and `AGENTS.md` name it as optional. The rule stays in `SKILL.md` only.

## Testing

- Offline unit tests, network patched: operator mapping, each fallback row, key handling, the deadline, redirect resolution and its failure.
- The whole existing suite and the MUST-fail fixtures.
- One live check of `auto`, and one with the key removed.

## Eval before merging

UK banks, two runs on `main` and two on this branch, graded blind against `evals/keys/banks.md` as in October. Merge if core coverage is no lower, and wrong facts and scope errors are no higher. If core coverage falls, try approach 2 next. Two runs an arm is a small sample and will be reported as such.

## Left to the builder

Function names, whether the fallback runs inside the worker or as a second pass, and the exact timeouts.

# Keiro-first search implementation plan

> **For agentic workers:** use superpowers:executing-plans, one task at a time, tests first.

**Goal:** `search.py` sends every wording to Keiro Lite, and to Google when Keiro cannot answer.

**Architecture:** Keiro is one more per-wording entry in `PROVIDERS`. Under `--engine auto` a first pass runs Exa and Keiro, then a second pass sends failed or unsupported wordings to Google. `bd_search.py` resolves Google's redirects itself, so every caller gains.

**Tech stack:** Python 3.9, standard library.

**Spec:** `docs/superpowers/specs/2026-12-31-keiro-first-search-design.md`

## Global constraints

- Standard library only; `from __future__ import annotations`; no network in tests.
- Key: `KEIRO_API_KEY`, else `~/.dbhq/legwork/keiro-api-key`; never in a recorded reason.
- The whole call still ends inside `--time-limit`.
- British English, plain hyphens.

## Review focus

1. A Keiro call that hangs must leave time for Google: the first pass is capped at 45 seconds.
2. A wording that is only operators (`site:acme.com`) must not send an empty query.
3. An operator inside a quoted phrase is text, not an operator.
4. A long `Retry-After` must go to Google, not sleep.
5. A redirect that resolves to something other than an http address keeps the original link.

### Task 1: real addresses from Google

**Files:** `scripts/bd_search.py`, `tests/test_bd_search.py`
**Produces:** each SERP result gains `display_url` and `domain`; `_resolve_goto(url) -> str`, `_resolve_links(results) -> None`.

- [x] Tests: a redirect is replaced; a failure keeps the link and shows the domain; an ordinary link makes no request
- [x] Implement, run the file's tests

### Task 2: the Keiro provider

**Files:** `scripts/search.py`, `tests/test_search.py`
**Produces:** `keiro_key() -> str`; `keiro_query(wording) -> (query, filters, supported)`; `search_keiro(wording, number, key, opts, clock) -> provider_result`.

- [x] Tests: request shape, operator table, retry table, key scrubbing
- [x] Implement, run the file's tests

### Task 3: `auto` and the fallback

**Files:** the same
**Produces:** `--engine auto|keiro|google|bing|both`, default `auto`; Google results carry `fallback: True`.

- [x] Tests: each row of the spec's fallback table, a hung Keiro, the status line, exit 4
- [x] Implement, run the file's tests

### Task 4: documents and checks

**Files:** `SKILL.md`, `README.md`, `SECURITY.md`, `AGENTS.md`

- [x] Update the text; run the whole suite, the MUST-fail fixtures and `claude plugin validate`
- [x] Live check with and without the key
- [x] The banks eval in the spec

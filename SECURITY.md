# Security

## Reporting a vulnerability

Email <dan@dbhq.uk> rather than opening a public issue. Include what you found,
how to reproduce it, and what an attacker could do with it. You will get a first
response within 48 hours.

## What this skill does

legwork researches a question and produces a cited memo. Research means reading
the public web, so unlike the other skills in this collection it makes outbound
requests by design.

### Network

**Yes, and that is the point.** Four paths, in this order:

1. **Your agent's built-in `WebSearch` and `WebFetch`.** Preferred, and used for
   the overwhelming majority of work. No setup, no key, no per-request cost. The
   requests go wherever the research leads - arbitrary public sites
2. **`fetch.py`, a direct request from your machine.** One page per invocation,
   on explicit instruction, with a browser user agent. No cookies are sent or
   stored, no credentials are read, and no JavaScript is executed. It does
   **not** consult `robots.txt`: it opens a single named page the way a browser
   would, rather than crawling. That is a deliberate choice, stated here so you
   can disagree with it - if you need robots-respecting behaviour, remove
   `fetch.py` from the ladder in `SKILL.md` and the run falls back to
   `WebFetch`

   **Where it will not go.** The URL comes off the open web - a search result,
   or a link on somebody else's page - so it is not an address you vouched for.
   Every hostname is resolved before connecting and refused if any of its
   addresses is private, loopback, link-local, multicast or reserved. That
   covers cloud instance metadata (`169.254.169.254`), anything on your LAN, and
   anything listening on localhost. Redirects are checked the same way at every
   hop, because a public page is free to redirect somewhere private. Only
   `http` and `https` are dialled. Response bodies are capped on the wire and
   again on what they decompress to, so a small payload cannot expand into
   gigabytes of memory
3. **`platforms.py`, public APIs that need no key.** Hacker News, Stack
   Exchange, GitHub, npm, PyPI, Wikipedia, Google News, a site's own RSS feed,
   and the Internet Archive. Your query reaches those services. `GITHUB_TOKEN`
   is used if it is already in your environment; it is never required, never
   logged, and never written to disk
4. **Bright Data, optionally, as a fallback.** `bd_search.py` is used only when
   the paths above genuinely cannot do the job: bot-blocked, paywalled or
   JS-heavy pages, Reddit threads, and geo-specific or vertical SERPs

Bright Data is a third party, billed per record, and requires an API key **you**
supply. If you never configure one, that path is simply unavailable and the
skill uses the built-in tools alone.

### What leaves your machine

Search queries and the URLs being fetched. The research question itself reaches
the search provider as a query string. Do not run legwork on a question whose
wording is itself confidential - the question is the thing most likely to leak.

**When `search.py` runs:** each wording goes to Keiro at `api.keirolabs.cloud`,
only if a Keiro key is set, and to Bright Data as search text, as with
`bd_search.py`, when there is no Keiro key or Keiro cannot answer it; the angle's text goes to Exa at `api.exa.ai`, only if an
Exa key is set; and, only if a TypeSafe key is set, each lead's title and
snippet and the angle go to TypeSafe to order the leads.

**When a Google search returns a redirect:** `bd_search.py` asks Google where
each `google.com/goto` link leads, from your own address. It does not request
the destination.

**Only if you provide a TypeSafe key** (`TYPESAFE_API_KEY`, or
`~/.dbhq/legwork/typesafe-api-key`): when `fetch.py --relevant` is used and
`--find` matched nothing, the text of that page (already public, since it was
just fetched from the open web) and the `--relevant` question are sent to
TypeSafe's System One API at `api.typesafe.ai` to rank the page's passages.
Without the key nothing is sent there.

### On disk

- Installs into `~/.claude/skills/legwork` or `~/.codex`, depending on the agent
- Writes the findings memo where you ask it to
- Writes page text to a temporary directory during a run, so figures and quotes
  can be checked against the page. The directory is namespaced per run
  (`$TMPDIR/legwork/<run>/`, from `LEGWORK_RUN_ID` or the process id), so one
  run never reads back another run's pages. It is scratch: it never enters the
  output folder, and the fetch log stores only the quote and the numeric
  tokens. Nothing deletes it for you - clear `$TMPDIR/legwork/` if the pages
  themselves are sensitive
- Writes one search record per `search.py` call beside the run's fetch log
  (`<run>.searches/`), or under `/tmp/legwork/searches/` without one: the
  wordings, every provider's results and Exa's answer
- Stores no cache of fetched pages between runs

### Credentials

Only a Bright Data API key, a Keiro API key, an Exa API key and a TypeSafe API
key, and each only if you choose to use that option. Each is read from the
environment; the Keiro, Exa and TypeSafe keys may instead sit alone in
`~/.dbhq/legwork/keiro-api-key`, `~/.dbhq/legwork/exa-api-key` and
`~/.dbhq/legwork/typesafe-api-key`, which you create (keep them mode 600). If the
Keiro or Exa file is executable, `search.py` runs it and reads the key from its
output, so the key need not be on disk. The
skill writes none of them to disk.

## Evidence handling

Every claim in the output states how well it is supported, and the skill says
when the evidence cannot settle a question. That matters for security review
too: it does not launder a single blog post into a confident assertion.

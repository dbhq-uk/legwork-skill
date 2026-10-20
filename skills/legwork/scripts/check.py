#!/usr/bin/env python3
"""
check.py - the shippability gate. One question, three layers of answer.

Replaces three scripts that each answered part of "is this report fit to send".

  Structural (every level)
      Sections, placeholders, truncation markers, bibliography completeness,
      inline citations, internal links.

  Evidence (standard and deep)
      Every cited URL was actually fetched. Every figure quoted next to a
      citation actually appeared on a page that was fetched. Every finding
      states its confidence.

  Independence (standard and deep)
      A finding claiming strong support has corroboration from genuinely
      independent sources reached by different angles.

The anti-fabrication check is the important one and it needs no heuristics: a
citation to a URL that never appears in the run's fetch log is fabricated. Its
predecessor tried to catch invented citations by pattern-matching titles that
sounded like fake academic papers, which never once fired on real research and
could only ever produce false positives on a legitimately titled vendor page.

Problems are warnings at standard and errors at deep, except structural ones,
which are always errors. Exit status is 0 when there are no errors.

CLI:
    check.py --report PATH [--tsv PATH] [--format report|brief] [--level quick|standard|deep]

Stdlib only, no network. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from independence import canonicalize, corroboration, portfolio  # noqa: E402
from index import read_index  # noqa: E402
import components  # noqa: E402
import ledger  # noqa: E402
from matrix import check_matrix, parse_matrix  # noqa: E402
from sources import SNIPPET_VIA, read_rows, retrieval_receipt  # noqa: E402

LEVELS = ('quick', 'standard', 'deep')
FORMATS = ('report', 'brief')


def discover_tsv(report_path):
    """The run's fetch log, matched on the base name or failing that on being
    the only one there.

    Base-name matching alone is silently fragile: a run that names its log
    anything else loses the entire evidence layer without saying so, because a
    missing log is only a warning below deep. Measured 2026-08-13 - a run wrote
    `sources.tsv`, the gate never found it, and the report passed with every
    citation unchecked.
    """
    candidate = os.path.splitext(report_path)[0] + '.tsv'
    if os.path.exists(candidate):
        return candidate
    folder = os.path.dirname(os.path.abspath(report_path))
    found = sorted(f for f in os.listdir(folder) if f.endswith('.tsv')) if os.path.isdir(folder) else []
    # Only when there is exactly one. Two logs beside a report is ambiguous, and
    # guessing which one is the run's would be worse than reporting none.
    return os.path.join(folder, found[0]) if len(found) == 1 else None


def infer_format(content):
    """A report carries an Executive Summary; a brief does not.

    The default used to be 'report', which meant gating a brief without the flag
    failed it for four sections a brief is never supposed to have. Measured in
    an eval run on 2026-08-13: the agent hit the spurious failure, then passed
    --format brief and passed clean. A gate whose default verdict is wrong
    teaches people to argue with it.
    """
    return 'report' if '## Executive Summary' in content else 'brief'

REQUIRED_SECTIONS = {
    'report': ('Executive Summary', 'Introduction', 'Findings', 'Synthesis',
               'Limitations', 'Recommendations', 'Bibliography'),
    'brief': ('Findings', 'Limitations', 'Bibliography'),
    'partial': ('Could not answer', 'What can be said instead', 'Limitations', 'Bibliography'),
}

# The honest-empty outcome is a different document shape, not a failed report.
COULD_NOT_ANSWER_RE = re.compile(r'^##\s+Could not answer\b', re.M | re.I)
CLOSEST_RE = re.compile(r'^\s*\*{0,2}Closest\b', re.M | re.I)

# The partial answer: the question as asked has no answer, and a neighbouring
# one does. Measured on 2026-09-24 (eval case 4): with only the empty shape
# available, both skill arms answered the neighbouring questions as findings and
# buried the non-answer under two thousand words. This heading is where those
# findings go, so a reader meets the non-answer first and cannot mistake what
# follows for it. Its findings are gated exactly like a report's.
INSTEAD_RE = re.compile(r'^##\s+What can be said instead\b', re.M | re.I)

RECEIPT_RE = re.compile(r'^\s*\*(quick|standard|deep)\b[^*]*\*\s*$', re.M | re.I)
FINDING_RE = re.compile(r'^#{2,3}\s+Finding\s+(\d+)\s*[:.]\s*(.+)$', re.M)
# House style is a plain hyphen, but the separator class accepts an en dash too:
# parsing should be forgiving of a report someone wrote by hand. Do not "tidy"
# this to a bare hyphen - it would silently stop recognising those findings.
CONFIDENCE_RE = re.compile(r'^\*\*Confidence:\s*(Strong|Moderate|Weak)\*\*\s*[-–]\s*(\S.*)$', re.M | re.I)

PLACEHOLDERS = ('TBD', 'TODO', 'FIXME', '[citation needed]', '[needs citation]', '[placeholder]')

TRUNCATION_PATTERNS = (
    (r'\[\d+\s*-\s*\d+\]', 'a citation range such as [8-75] instead of individual entries'),
    (r'Additional\s+citations', '"Additional citations"'),
    (r'would be included', '"would be included"'),
    (r'\[\s*\.\.\.\s*continue', '"[...continue"'),
    (r'\[Continue with', '"[Continue with"'),
    (r'Content continues', '"Content continues"'),
    (r'Due to length', '"Due to length"'),
    (r'\[Sections?\s+\d+\s*-\s*\d+', '"[Sections X-Y"'),
    (r'Additional sections', '"Additional sections"'),
)

# Figures below this are almost always prose counts ("three of the five"), not
# claims worth tracing. Decimals and percentages are always traced.
MIN_TRACED_NUMBER = 10

CONFIDENCE_CORROBORATION = {'strong': 2, 'moderate': 1, 'weak': 0}

# Below this, a run is small rather than lopsided, and reporting concentration
# would be noise a quick run cannot act on.
MIN_ROWS_FOR_PORTFOLIO = 6


class Problems:
    def __init__(self, level):
        self.level = level
        self.errors = []
        self.warnings = []

    def structural(self, message):
        self.errors.append(message)

    def graded(self, message):
        """An error at deep, a warning at standard, ignored at quick."""
        if self.level == 'deep':
            self.errors.append(message)
        elif self.level == 'standard':
            self.warnings.append(message)

    def warn(self, message):
        self.warnings.append(message)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def split_bibliography(content):
    """(body, bibliography). Citation checks must never count the bibliography's
    own [N] markers, or a report with no inline citations passes on the strength
    of having a bibliography."""
    parts = re.split(r'^##\s*Bibliography\s*$', content, maxsplit=1, flags=re.M | re.I)
    return (parts[0], parts[1]) if len(parts) == 2 else (content, '')


def parse_bibliography(bibliography):
    """{number: {'raw': str, 'url': str}} from '[N] ... https://...' lines.

    file:// locators count, so local evidence is citable.
    """
    entries = {}
    current = None
    for line in bibliography.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = re.match(r'^\[(\d+)\]\s+(.*)$', stripped)
        if match:
            current = int(match.group(1))
            entries[current] = {'raw': match.group(2), 'url': ''}
        elif current is not None:
            entries[current]['raw'] += ' ' + stripped
    for entry in entries.values():
        # file:// is accepted so evidence read from disk can be cited like any
        # other source. A finding about the working copy is still a finding, and
        # without a locator it could be logged but never referenced.
        url = re.search(r'(?:https?|file)://[^\s)\]>]+', entry['raw'])
        entry['url'] = url.group(0).rstrip('.,;') if url else ''
    return entries


def finding_sections(content):
    """[{'number', 'title', 'text'}] for each '## Finding N: ...' section."""
    matches = list(FINDING_RE.finditer(content))
    sections = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
        next_heading = re.search(r'^#{1,3}\s+(?!Finding\b)', content[start:end], re.M)
        if next_heading:
            end = start + next_heading.start()
        sections.append({'number': int(match.group(1)), 'title': match.group(2).strip(),
                         'text': content[start:end]})
    return sections


def citations_in(text):
    return {int(n) for n in re.findall(r'\[(\d+)\]', text)}


_SENTENCE_SPLIT = re.compile(r'(?<=[.!?])\s+')
_NUMBER_TOKEN = re.compile(r'(?<![\w.[])\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.[])\d+(?:\.\d+)?')


def traced_figures(text):
    """Figures stated in a sentence that also carries a citation.

    Bracketed citation markers are excluded, and bare integers below
    MIN_TRACED_NUMBER are skipped as prose counts. Percentages and decimals are
    always traced however small, because those are the figures that get
    transposed.
    """
    figures = set()
    for sentence in _SENTENCE_SPLIT.split(text):
        if '[' not in sentence or not re.search(r'\[\d+\]', sentence):
            continue
        stripped = re.sub(r'\[\d+\]', ' ', sentence)
        for raw in _NUMBER_TOKEN.findall(stripped):
            token = raw.replace(',', '')
            try:
                value = float(token)
            except ValueError:
                continue
            is_decimal = value != int(value)
            followed_by_percent = re.search(re.escape(raw) + r'\s*%', stripped) is not None
            if not is_decimal and not followed_by_percent and value < MIN_TRACED_NUMBER:
                continue
            figures.add(str(int(value)) if value == int(value) else repr(value))
    return figures


# ---------------------------------------------------------------------------
# Layers
# ---------------------------------------------------------------------------


def check_structure(content, fmt, problems, report_path):
    body, bibliography = split_bibliography(content)

    for section in REQUIRED_SECTIONS[fmt]:
        if not re.search(r'^##\s+.*' + re.escape(section), content, re.M | re.I):
            problems.structural('missing section: {}'.format(section))

    # Word-boundary match on the bare-word placeholders. A plain substring test
    # fires on ordinary vocabulary that happens to contain one - Italian
    # "metodo" contains "todo", and any URL slug carrying it trips the gate.
    found = []
    for p in PLACEHOLDERS:
        pattern = re.escape(p)
        if p.isalpha():
            pattern = r'\b' + pattern + r'\b'
        if re.search(pattern, content, re.I):
            found.append(p)
    if found:
        problems.structural('placeholder text present: {}'.format(', '.join(found)))

    for pattern, description in TRUNCATION_PATTERNS:
        if re.search(pattern, content, re.I):
            problems.structural(
                'truncation marker present ({}) - the report looks finished but is not'.format(description))

    if not re.search(r'\[\d+\]', body):
        problems.structural('no inline [N] citations in the body; a bibliography alone is not an evidence trail')

    if not bibliography.strip():
        problems.structural('no Bibliography section')
        return {}

    entries = parse_bibliography(bibliography)
    if not entries:
        problems.structural('Bibliography section has no [N] entries')
        return {}

    numbers = sorted(entries)
    gaps = [n for n in range(1, numbers[-1] + 1) if n not in entries]
    if gaps:
        problems.structural('Bibliography numbering has gaps: {}'.format(gaps))

    cited = citations_in(body)
    dangling = sorted(cited - set(entries))
    if dangling:
        problems.structural('cited in the body but absent from the bibliography: {}'.format(dangling))
    orphaned = sorted(set(entries) - cited)
    if orphaned:
        problems.warn('in the bibliography but never cited: {}'.format(orphaned))

    missing_url = sorted(n for n, entry in entries.items() if not entry['url'])
    if missing_url:
        problems.graded('bibliography entries with no URL: {}'.format(missing_url))

    for link in re.findall(r'\[[^\]]*\]\((\.{1,2}/[^)]+)\)', content):
        target = os.path.join(os.path.dirname(os.path.abspath(report_path)), link.split('#')[0])
        if not os.path.exists(target):
            problems.structural('broken internal link: {}'.format(link))

    return entries


def check_evidence(content, entries, rows, problems):
    """Fetched-URL and figure tracing. Requires a fetch log."""
    by_url = {}
    quotes_by_url = {}
    unverified = {}
    opened = set()
    for row in rows:
        if (row.get('status') or 'ok').lower() == 'ok':
            key = canonicalize(row.get('url', ''))
            by_url.setdefault(key, []).extend(row.get('numbers') or [])
            if (row.get('quote') or '').strip():
                # A quote checked against the page and not found on it is not
                # evidence. Recording it and then counting it would be worse
                # than not checking at all.
                if (row.get('verified') or '').strip().lower() == 'false':
                    unverified.setdefault(key, row['quote'].strip())
                else:
                    quotes_by_url[key] = row['quote'].strip()
            if (row.get('via') or '').strip().lower() not in SNIPPET_VIA:
                opened.add(key)

    unfetched = sorted(
        number for number, entry in entries.items()
        if entry['url'] and canonicalize(entry['url']) not in by_url
    )
    if unfetched:
        problems.graded(
            'cited but never fetched in this run - a citation to a page nobody opened: {}'.format(unfetched))

    # Seen in a search result is not opened. Measured on a run filed on
    # 2026-08-16: 18 of its 29 cited sources were search results nobody opened,
    # and it passed this gate, because every ok row counted as fetched whatever
    # transport produced it. Quick is snippet-first by design, so the grading
    # (ignored at quick, warning at standard, error at deep) is the whole rule.
    snippet_only = sorted(
        number for number, entry in entries.items()
        if entry['url']
        and canonicalize(entry['url']) in by_url
        and canonicalize(entry['url']) not in opened
    )
    if snippet_only:
        problems.graded(
            'cited from a search snippet, page never opened: {}'.format(snippet_only))

    misquoted = sorted(
        number for number, entry in entries.items()
        if entry['url'] and canonicalize(entry['url']) in unverified
    )
    if misquoted:
        problems.graded(
            'quote recorded against a page that does not contain it - the page text was '
            'checked and the sentence is not on it: {}'.format(misquoted))

    for finding in finding_sections(content):
        cited = citations_in(finding['text'])
        figures = traced_figures(finding['text'])

        available = set()
        quoted = False
        for number in cited:
            entry = entries.get(number)
            if entry and entry['url']:
                key = canonicalize(entry['url'])
                available.update(by_url.get(key, []))
                quoted = quoted or key in quotes_by_url

        # Roughly half of real findings carry no figure at all, so figure tracing
        # alone leaves them checked only by "somebody opened the page". A recorded
        # quote is what a qualitative claim rests on, and it is also the only part
        # of the evidence that survives the page changing or going dead.
        if cited and not figures and not quoted:
            problems.graded(
                'Finding {} rests on no recorded evidence: it quotes no figure, and none of '
                'its cited sources carries a quote in the fetch log'.format(finding['number']))

        if not figures or not available:
            continue
        untraceable = sorted(figures - available)
        if untraceable:
            problems.graded(
                'Finding {}: figures not found on any cited page that was fetched: {}'.format(
                    finding['number'], ', '.join(untraceable)))


RECEIPT_OPENED_RE = re.compile(r'(\d+)\s+opened\b', re.I)
RECEIPT_BLOCKED_RE = re.compile(r'(\d+)\s+blocked\b', re.I)


def check_receipt(content, rows, problems):
    """Does the receipt's opened count agree with the log?

    The receipt is written by hand at the end of a long run, which is when a
    model has least attention left for arithmetic, and the observed failure mode
    of this whole skill is a run reporting compliance it did not achieve. A
    warning rather than an error at every level: the log is the record, and a
    report that simply predates the count is not disagreeing with anything.
    """
    line = RECEIPT_RE.search(content)
    match = RECEIPT_OPENED_RE.search(line.group(0)) if line else None
    if not match:
        return
    counts = retrieval_receipt(rows)
    claimed = int(match.group(1))
    if claimed != counts['opened']:
        problems.warn(
            'receipt says {} opened, the log has {} - run '
            '`sources.py receipt --tsv <log>` and paste what it prints'.format(claimed, counts['opened']))

    # The blocked count is how a reader sees what the run could not reach.
    # Measured on 2026-09-24: of the day's eleven eval reports whose logs held
    # refused pages - up to eleven of them - not one receipt gave the number,
    # because the example receipt the skill showed had no place for it. Asked only of a receipt that already
    # carries counts, so a report that predates them is left alone.
    blocked = RECEIPT_BLOCKED_RE.search(line.group(0))
    if blocked and int(blocked.group(1)) != counts['blocked']:
        problems.warn(
            'receipt says {} blocked, the log has {} - copy the blocked count from '
            '`sources.py receipt --tsv <log>`'.format(int(blocked.group(1)), counts['blocked']))
    elif not blocked and counts['blocked']:
        problems.warn(
            'the log has {} blocked page{} and the receipt does not say so - add "{} blocked" '
            'beside the opened count, so a reader can see what the run could not reach'.format(
                counts['blocked'], '' if counts['blocked'] == 1 else 's', counts['blocked']))


ROUTING_RE = re.compile(r'\brouting:', re.I)


def check_routing(content, tsv_path, problems):
    """A run that routed work across a ladder says so in its receipt.

    components.py records the routing as the run goes; finish.py prints the
    one-line summary to paste. A warning only, never at quick, and never a change
    to what the receipt checks above: the routing is an account of cost, not
    evidence for a finding.
    """
    if problems.level == 'quick' or not tsv_path or not os.path.exists(components.path_for(tsv_path)):
        return
    receipt = RECEIPT_RE.search(content)
    if not receipt:
        return    # a missing receipt line is reported on its own
    under = next((line for line in content[receipt.end():].splitlines() if line.strip()), '')
    if not ROUTING_RE.search(receipt.group(0)) and not ROUTING_RE.search(under):
        problems.warn('the run has a components file and the receipt carries no routing summary - add the '
                      '"routing: ..." line `finish.py` prints, in the receipt or on the line under it')


def check_unchecked_fetch_quotes(rows, problems):
    """fetch.py always keeps the page text, so a fetch.py row whose quote was
    never checked is a row logged without it - by hand, not with --from-fetch or
    `sources.py log-returns`. Measured on 2026-09-24/25: two runs logged every
    row that way, no quote in either was checked against its page, and both
    passed. WebFetch never yields text, so its rows are not asked.
    """
    unchecked = [row for row in rows
                 if (row.get('via') or '').strip().lower() == 'direct'
                 and (row.get('status') or 'ok').lower() == 'ok'
                 and (row.get('quote') or '').strip()
                 and not (row.get('verified') or '').strip()]
    if unchecked:
        problems.graded(
            '{} row{} opened with fetch.py carry no page text, so their quotes were never checked - '
            'log subagent returns with `sources.py log-returns`, or single pages with --from-fetch'.format(
                len(unchecked), '' if len(unchecked) == 1 else 's'))


def check_confidence(content, entries, rows, problems, run_independence):
    findings = finding_sections(content)
    if not findings:
        problems.structural('no "## Finding N: ..." sections found')
        return

    by_url = {canonicalize(row.get('url', '')): row for row in rows}

    for finding in findings:
        match = CONFIDENCE_RE.search(finding['text'])
        if not match:
            problems.graded(
                'Finding {} has no "**Confidence: Strong|Moderate|Weak** - ..." line'.format(finding['number']))
            continue
        band = match.group(1).lower()

        if not run_independence:
            continue

        cited_rows = []
        for number in citations_in(finding['text']):
            entry = entries.get(number)
            if entry and entry['url']:
                row = by_url.get(canonicalize(entry['url']))
                if row:
                    cited_rows.append(row)
        if not cited_rows:
            continue

        required = CONFIDENCE_CORROBORATION[band]
        if required == 0:
            continue
        result = corroboration(cited_rows)
        if result['corroboration'] < required:
            problems.graded(
                'Finding {} claims {} confidence but has corroboration {} (needs {}): '
                '{} sources collapse to {} independent group(s) across {} angle(s)'.format(
                    finding['number'], band, result['corroboration'], required,
                    result['sources'], result['groups'], result['angles']))


def check_dates(content, entries, rows, problems):
    """Can this finding's age be judged at all?

    Deliberately not a staleness threshold: the gate does not know what claim
    kind a finding makes, and guessing would be exactly the tunable heuristic the
    rest of this file avoids. It asks the one question that needs no threshold -
    is there a date anywhere behind this finding. Staleness proper is
    `sources.py stale --claim-kind`, run during Challenge where the claim kind is
    known.
    """
    by_url = {canonicalize(row.get('url', '')): row for row in rows}
    for finding in finding_sections(content):
        cited_rows = []
        for number in citations_in(finding['text']):
            entry = entries.get(number)
            if entry and entry['url']:
                row = by_url.get(canonicalize(entry['url']))
                if row:
                    cited_rows.append(row)
        if not cited_rows:
            continue
        if not any((row.get('date') or '').strip() for row in cited_rows):
            problems.graded(
                'Finding {}: no cited source carries a publication date, so how old this '
                'finding is cannot be judged'.format(finding['number']))


def check_portfolio(rows, problems):
    """Concentration across the run, not within a finding."""
    if len(rows) < MIN_ROWS_FOR_PORTFOLIO:
        return
    for failure in portfolio(rows)['failures']:
        problems.graded(failure)


def opened_urls(rows):
    """Canonical URLs of pages actually read: an ok row on a transport that
    returns the page or the record, never a search result."""
    return {
        canonicalize(row.get('url', '')) for row in rows
        if (row.get('status') or 'ok').lower() == 'ok'
        and (row.get('via') or '').strip().lower() not in SNIPPET_VIA
    }


def check_matrix_section(content, problems, entries=None, rows=None, tsv_path=None):
    """A comparison matrix, if the report carries one.

    Table cells are not sentences, so none of the sentence-level checks above can
    see inside a matrix. Without this, a grid of confident-looking values citing
    nothing passes a gate that would reject the same claim written as prose.
    """
    parsed = parse_matrix(content)
    if parsed is None:
        return
    result = check_matrix(parsed)
    uncited = set(result.get('uncited_rows', ()))
    for problem in result['problems']:
        # A row with values and no citation at all is not a weak claim, it is an
        # unevidenced one, and the prose equivalent is already structural. Left
        # graded, it passes at standard - which is how a matrix citing nothing
        # shipped and was gated green.
        (problems.structural if problem in uncited else problems.graded)(problem)

    # A row whose every citation is a page nobody opened. In prose that is a
    # warning at standard; in a matrix it is an error at standard and deep,
    # because a cell reads as settled and a reader cannot tell a snippet from a
    # page. Measured on 2026-09-24: a banks run widened its matrix from twelve
    # rows to sixteen on eight search snippets and shipped through the warning.
    # Quick is snippet-first by design and is not asked.
    if problems.level not in ('standard', 'deep') or not entries or not rows:
        return
    opened = opened_urls(rows)
    unrendered = unrendered_rows(parsed, entries, rows, tsv_path)
    for index, row in enumerate(parsed['rows']):
        if index in unrendered:
            continue  # the render message below says what to do; this one would send the run the other way
        cited = sorted({int(n) for n in re.findall(r'\[(\d+)\]', ' '.join(row['cells'].values()))})
        urls = [entries[n]['url'] for n in cited if n in entries and entries[n]['url']]
        if urls and not any(canonicalize(url) in opened for url in urls):
            problems.structural(
                '{}: every citation in this row is a search result or a page nobody opened ({}) - '
                'open one of them, or mark the cells [unknown]'.format(
                    row['entity'], ', '.join('[{}]'.format(n) for n in cited)))
    check_rows_on_own_site(parsed, entries, rows, tsv_path, problems)


def _bright_data_installed():
    return bool(shutil.which('brightdata') or shutil.which('bdata'))


def _row_urls(row, entries):
    cited = sorted({int(n) for n in re.findall(r'\[(\d+)\]', ' '.join(row['cells'].values()))})
    return [entries[n]['url'] for n in cited if n in (entries or {}) and entries[n]['url']]


def _opened_on_own_site(urls, keys, opened):
    return any(canonicalize(url) in opened and any(ledger.site_belongs(url, key) for key in keys) for url in urls)


def unrendered_rows(parsed, entries, rows, tsv_path):
    """{row index: (url, status)} for each matrix row that fails the render rule:
    no cited page opened on its entity's own sites, and on one of them a logged
    page that came back blocked or as a shell but was never rendered. Empty
    without a ledger, without Bright Data, or without recorded sites."""
    if not tsv_path or not parsed or not _bright_data_installed():
        return {}
    sites = ledger.entity_sites(tsv_path)
    if not sites:
        return {}
    opened = opened_urls(rows or [])
    out = {}
    for index, row in enumerate(parsed['rows']):
        keys = sites.get(ledger.full_name(row['entity']))
        if keys and not _opened_on_own_site(_row_urls(row, entries), keys, opened):
            found = unrendered_own_page(rows or [], keys)
            if found:
                out[index] = found
    return out


def check_rows_on_own_site(parsed, entries, rows, tsv_path, problems):
    """A matrix row about an entity cites a page opened on that entity's own site.

    Graded against answer keys on 2026-09-27, wide runs covered more of the right
    entities than main and got more of them wrong: a pre-built supplier sold as
    flat-pack, a bank's sandbox as open when its own page limits it, a free tier
    out of date. Each came from an aggregator or a review. Those find entities;
    only an entity's own page settles what it offers and what it costs. Rebuilt
    from b8a90a4 for main: the sites come from what subagents recorded in the
    run's ledger, not from plan files.

    Graded again on 2026-10-17: cores were lost because their own pages came back
    blocked or as shells and nobody rendered them. A row in that state fails with
    the render message instead (spec L).
    """
    if not tsv_path:
        return
    sites = ledger.entity_sites(tsv_path)
    if not sites or not parsed:
        return
    opened = opened_urls(rows or [])
    unrendered = unrendered_rows(parsed, entries, rows, tsv_path)
    for index, row in enumerate(parsed['rows']):
        keys = sites.get(ledger.full_name(row['entity']))
        if not keys:
            continue
        urls = _row_urls(row, entries)
        if _opened_on_own_site(urls, keys, opened):
            continue
        if index in unrendered:
            url, status = unrendered[index]
            problems.structural(
                '{}: its own page {} came back {} and was never rendered - run bd_search.py "{}" -m render, '
                'log it --via brightdata and cite it, or cite a page you opened on its own site; if the '
                'render fails or comes back a shell again, mark the cells [unknown] and log it by hand: '
                'sources.py log --url {} --via brightdata --status blocked'.format(
                    row['entity'], url, status, url, url))
            continue
        values = [value.strip().lower() for value in row['cells'].values()]
        if (values and all(value == '[unknown]' for value in values)) or not urls:
            continue
        problems.structural(
            '{}: no citation in this row is a page you opened on its own site ({}) - an aggregator or a '
            'review found it, but only its own page settles what it offers and costs. Cite a page you '
            'opened on its own site, or mark the cells [unknown]. If the page you opened is its own on '
            'another domain, record that domain too.'.format(row['entity'], ', '.join(sorted(keys))))


def _is_render_attempt(row):
    """A row that went through Bright Data and is not a shell. A scrape that
    returns a shell has rendered nothing, and the log does not say which mode
    produced a row, so a brightdata shell never counts. A render that fails, or
    comes back a shell again, is logged by hand with --status blocked."""
    return ((row.get('via') or '').strip().lower() == 'brightdata'
            and (row.get('status') or '').strip().lower() != 'shell')


def unrendered_own_page(rows, keys):
    """(url, status) of the first logged row, in log order, on one of the entity's
    sites that came back blocked or as a shell, where that same site has no row
    through Bright Data that tried to render (a failed render counts as tried).
    Per site: a render on one domain does not excuse a blocked page on another."""
    tried = {key for key in keys
             if any(_is_render_attempt(row) and ledger.site_belongs(row.get('url', ''), key) for row in rows)}
    for row in rows:
        status = (row.get('status') or '').strip().lower()
        if status not in ('blocked', 'shell'):
            continue
        if any(key not in tried and ledger.site_belongs(row.get('url', ''), key) for key in keys):
            return row.get('url', ''), status
    return None


def check_breadth(tsv_path, content, problems):
    """Wide enough, measured (ledger.py). Graded against answer keys on
    29 Sep 2026, runs that skipped their retrieval rounds covered half the
    core entities, and nothing in the gate could see it.

    - Standard and deep must have recorded rounds: one per subagent reply,
      logged with `sources.py log-returns`.
    - No angle may be left open - still finding new things under its cap.
    - An angle stopped by the cap must be reported as not saturated.
    - Every entity any round found is named in the report, researched or
      under "Found, not researched" with its reason.
    """
    level = problems.level
    strict = problems.structural if level in ('standard', 'deep') else problems.warn
    if not tsv_path:
        return
    rows = ledger.status(tsv_path, level)
    if not rows:
        if level in ('standard', 'deep'):
            problems.structural('no retrieval rounds recorded - at {} each angle is searched by subagents, '
                                'round by round, and each reply logged with sources.py log-returns'.format(level))
        return
    lowered = content.lower()
    for row in rows:
        if row['state'] == 'open':
            strict('{}: still finding new {} after {} round{} - run another round (brief.py --tsv passes '
                   'what is already found)'.format(row['angle'], row['unit'], row['rounds'],
                                                   '' if row['rounds'] == 1 else 's'))
        elif row['state'] == 'capped' and 'not saturated' not in lowered:
            strict('{}: stopped at the round limit while still finding new {} - say "not saturated" for '
                   'this angle in the receipt or limitations'.format(row['angle'], row['unit']))
    missing = [name for name in ledger.all_entities(tsv_path) if not ledger.named_in(name, content)]
    if missing:
        strict('found and not in the report: {} - research each, or list it under "Found, not researched" '
               'with the reason it is left out'.format(', '.join(missing)))


def check_registered(report_path, problems):
    """Is this run findable by the next one?

    Only fires when an index already exists. The index is opt-in, and nagging a
    user who never made one would be noise. Always a warning, never an error:
    filing is housekeeping and must not block a sound deliverable.
    """
    run_dir = os.path.dirname(os.path.abspath(report_path))
    base = os.path.dirname(run_dir)
    if not os.path.exists(os.path.join(base, 'index.md')):
        return
    folder = os.path.basename(run_dir)
    if not any(entry.get('folder') == folder for entry in read_index(base)):
        problems.warn(
            'not registered in the research index at {}/index.md - the next run will not find '
            'this one and will repeat it. Add it with: index.py add --base {} --folder {} '
            '--topic "..." --one-liner "..."'.format(base, base, folder))


def check_could_not_answer(content, problems):
    if not CLOSEST_RE.search(content):
        problems.structural(
            'a "could not answer" report must name the closest thing found, on a line starting "Closest"')
    instead = INSTEAD_RE.search(content)
    if not instead:
        if FINDING_RE.search(content):
            problems.structural(
                'a "could not answer" report must not also ship findings - findings that answer '
                'a neighbouring question go under "## What can be said instead"')
        return
    if instead.start() < COULD_NOT_ANSWER_RE.search(content).start():
        problems.structural(
            '"## Could not answer" must come first, before "## What can be said instead", '
            'so the reader meets the non-answer before anything that could be mistaken for one')
    if not FINDING_RE.search(content, instead.end()):
        problems.structural(
            '"## What can be said instead" carries no findings - if nothing clears the floor, '
            'drop the heading and use the plain "could not answer" shape')
    misplaced = [m.group(1) for m in FINDING_RE.finditer(content) if m.start() < instead.start()]
    if misplaced:
        problems.structural(
            'finding {} sits outside "## What can be said instead", where it reads as an answer '
            'to the question that has none'.format(', '.join(misplaced)))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run(report_path, tsv_path, fmt, level):
    with open(report_path, encoding='utf-8') as handle:
        content = handle.read()

    problems = Problems(level)

    outcome = 'report'
    if COULD_NOT_ANSWER_RE.search(content):
        check_could_not_answer(content, problems)
        if not INSTEAD_RE.search(content):
            return problems, {'outcome': 'could-not-answer'}
        # A partial answer carries findings, so it gets every check a report
        # gets, against its own required sections. Never fewer checks than a
        # full report: otherwise the shape becomes the way round the gate.
        fmt, outcome = 'partial', 'partial-answer'

    if not RECEIPT_RE.search(content):
        problems.graded('no receipt line under the title, e.g. *standard - 4 angles, 9 sources, 3 fetched directly*')

    entries = check_structure(content, fmt, problems, report_path)

    rows = read_rows(tsv_path) if tsv_path else []
    evidence_layers = level in ('standard', 'deep')

    if evidence_layers and entries:
        if not rows:
            problems.graded('no fetch log supplied, so cited URLs cannot be checked against what was retrieved')
        else:
            check_evidence(content, entries, rows, problems)
            check_dates(content, entries, rows, problems)
            check_unchecked_fetch_quotes(rows, problems)

    if rows:
        check_receipt(content, rows, problems)

    check_routing(content, tsv_path, problems)

    if evidence_layers:
        check_confidence(content, entries, rows, problems, run_independence=bool(rows))
        check_portfolio(rows, problems)

    # Runs at every level, unlike the rest of the evidence layer. A grid of
    # confident values citing nothing is unusable whatever depth was asked for,
    # and the body-text equivalent - "no inline [N] citations" - has always been
    # checked at quick. Only the uncited-row problem is an error at quick; blank
    # cells and column counts stay graded.
    check_matrix_section(content, problems, entries, rows, tsv_path=tsv_path)

    check_breadth(tsv_path, content, problems)
    check_registered(report_path, problems)

    return problems, {'outcome': outcome, 'sources': len(entries), 'fetched': len(rows)}


def main():
    parser = argparse.ArgumentParser(prog='check', description=__doc__.split('\n')[1])
    parser.add_argument('--report', required=True)
    parser.add_argument('--tsv', default=None, help='The run fetch log; defaults to the report path with .tsv')
    parser.add_argument('--format', default='auto', choices=['auto'] + list(FORMATS))
    parser.add_argument('--level', default='standard', choices=list(LEVELS))
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    if not os.path.exists(args.report):
        print('error: report not found: {}'.format(args.report), file=sys.stderr)
        sys.exit(2)

    tsv = args.tsv
    if tsv is None:
        tsv = discover_tsv(args.report)

    fmt = args.format
    if fmt == 'auto':
        with open(args.report, encoding='utf-8') as handle:
            fmt = infer_format(handle.read())

    problems, summary = run(args.report, tsv, fmt, args.level)
    passed = not problems.errors

    if args.json:
        print(json.dumps({'passed': passed, 'errors': problems.errors,
                          'warnings': problems.warnings, **summary}, indent=2))
    else:
        print('checking {} ({} format, {} level)'.format(
            os.path.basename(args.report), fmt, args.level))
        if tsv:
            print('fetch log: {} ({} rows)'.format(os.path.basename(tsv), summary.get('fetched', 0)))
        print()
        for message in problems.errors:
            print('  ERROR    {}'.format(message))
        for message in problems.warnings:
            print('  warning  {}'.format(message))
        if not problems.errors and not problems.warnings:
            print('  all checks passed')
        print()
        print('PASS' if passed else 'FAIL')

    sys.exit(0 if passed else 1)


if __name__ == '__main__':
    main()

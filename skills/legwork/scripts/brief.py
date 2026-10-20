#!/usr/bin/env python3
"""
brief.py - write the brief for one retrieval subagent.

    brief.py --angle "SUB-QUESTION" --effort narrow|comparison
             [--wordings N-M] [--tsv PATH] [--date YYYY-MM-DD]

Prints the filled brief and nothing else. Pass that output to the subagent
unchanged, as its whole prompt.

The template lives in reference/subagent-brief.md, beside the reason for every
line in it; this script only fills it. It exists because a written instruction
to paste the template verbatim was not enough. Measured on 2026-09-24: an
orchestrator retyped the brief and turned its fetch.py command into "a fetch
tool or WebFetch", so its nine subagents made 103 WebFetch calls and 4 fetch.py
calls, and nearly every source reached the log without its page text - no
figure to trace and no quote to check. Output from a script leaves nothing to
paraphrase: the date, the angle and the real path to the skill's own scripts
are filled in here.

If the template in subagent-brief.md changes shape - a placeholder renamed or
removed - this exits 2 rather than print a brief with a hole in it.

Stdlib only. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from datetime import datetime, timezone

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_FILE = os.path.join(SKILL_DIR, 'reference', 'subagent-brief.md')
SKILL_FILE = os.path.join(SKILL_DIR, 'SKILL.md')
RULE_START = '<!-- wordings-rule -->'
RULE_END = '<!-- /wordings-rule -->'

DATE = '{YYYY-MM-DD}'
ANGLE = '{the single sub-question this agent is answering, verbatim from Frame}'
RETURN_ANGLE = '{the angle above, unchanged}'
BUDGET = '{n} to {m} wordings.'
SKILL = '{SKILL_DIR}'
EFFORT = ('{"This is one narrow fact - stop once you have it, from two\n'
          'independent sources." | "This is a multi-option comparison - spread the effort\n'
          'across the options rather than going deep on the first one."}')

KNOWN = '{what earlier rounds on this angle found}'
WORDINGS_RULE = '{WORDINGS_RULE}'
TSV_ARG = '{TSV_ARG}'
ANGLE_ARG = '{ANGLE_ARG}'

PLACEHOLDERS = (DATE, ANGLE, RETURN_ANGLE, BUDGET, SKILL, EFFORT, KNOWN, WORDINGS_RULE,
                TSV_ARG, ANGLE_ARG)

FIRST_ROUND = 'Nothing yet - this is the first round on this angle.'
LATER_ROUND = ('Earlier rounds on this angle found these. Look for the ones they missed - other\n'
               'phrasings, registers and directories, smaller and newer players - and do not\n'
               'spend your budget finding these again:\n')

EFFORT_TEXT = {
    'narrow': 'This is one narrow fact - stop once you have it, from two\nindependent sources.',
    'comparison': ('This is a multi-option comparison - spread the effort\n'
                   'across the options rather than going deep on the first one.'),
}
DEFAULT_WORDINGS = {'narrow': (6, 8), 'comparison': (8, 10)}


class TemplateChanged(Exception):
    """The template no longer has a placeholder this script fills."""


def read_template(path=TEMPLATE_FILE):
    """The fenced block under '## The brief' in subagent-brief.md."""
    with open(path, encoding='utf-8') as handle:
        text = handle.read()
    # The template has headings of its own, so the section cannot be cut at the
    # next '## '. Take the first fenced block after the heading instead.
    heading = re.search(r'^## The brief\s*$', text, re.M)
    if not heading:
        raise TemplateChanged('no "## The brief" section in {}'.format(path))
    block = re.search(r'^```[^\n]*\n(.*?)^```\s*$', text[heading.end():], re.M | re.S)
    if not block:
        raise TemplateChanged('no fenced template under "## The brief" in {}'.format(path))
    return block.group(1)


def known_text(known):
    if not known:
        return FIRST_ROUND
    return LATER_ROUND + '\n'.join('- ' + name for name in known)


def read_wordings_rule(path=SKILL_FILE):
    """The wording rule, from between its markers in SKILL.md. It lives there
    once; the brief carries a copy, so the orchestrator and the subagent read
    the same words and there is one place to change them."""
    with open(path, encoding='utf-8') as handle:
        text = handle.read()
    start, end = text.find(RULE_START), text.find(RULE_END)
    if start < 0 or end < start:
        raise TemplateChanged('no {} ... {} block in {}'.format(RULE_START, RULE_END, path))
    return text[start + len(RULE_START):end].strip()


def fill(template, angle, effort, date, wordings, known=(), rule=None, tsv=None):
    missing = [marker for marker in PLACEHOLDERS if marker not in template]
    if missing:
        raise TemplateChanged(
            'the template in subagent-brief.md no longer has {} - update brief.py to match '
            'rather than hand-writing the brief'.format(', '.join(repr(m) for m in missing)))
    low, high = wordings or DEFAULT_WORDINGS[effort]
    # Three values reach a shell, so they are quoted for it (the skill's own
    # directory too, which may hold a space): an angle such as
    # 'Does Acme cost $20 per user?', or one holding a quote, $(...) or a
    # backtick, arrives as one argument and runs nothing. The angle in the JSON
    # return shape sits inside the template's own quotes, so it is escaped for
    # JSON instead. Everywhere else it is prose and stays as written.
    values = {
        EFFORT: EFFORT_TEXT[effort],
        BUDGET: '{} to {} wordings.'.format(low, high),
        WORDINGS_RULE: read_wordings_rule() if rule is None else rule,
        TSV_ARG: shlex.quote(tsv or 'RUN.tsv'),
        ANGLE_ARG: shlex.quote(angle),
        DATE: date,
        RETURN_ANGLE: json.dumps(angle, ensure_ascii=False)[1:-1],
        ANGLE: angle,
        SKILL: shlex.quote(SKILL_DIR),
        KNOWN: known_text(known),
    }
    # One pass over the template, so a value is never read again: an angle, a
    # path or a known item that happens to hold a marker stays literal, and
    # cannot undo another value's quoting. Every marker in the template is
    # substituted by that pass, so there is no unfilled-marker check after it;
    # the one before it refuses a template that has lost a marker.
    pattern = re.compile('|'.join(re.escape(m) for m in sorted(values, key=len, reverse=True)))
    return pattern.sub(lambda match: values[match.group(0)], template)


def build_brief(angle, effort, date, wordings=None, tsv=None):
    """The filled brief for one angle, including what earlier rounds in `tsv`
    found. main() and localrun.py both call this, so there is one way to write it."""
    known = ()
    if tsv:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import ledger
        known = sorted(((ledger.load(tsv).get(angle) or {}).get('entities') or {}).values())
    return fill(read_template(), angle, effort, date, wordings, known, tsv=tsv)


def _date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        raise argparse.ArgumentTypeError('expected YYYY-MM-DD, got {!r}'.format(value))


def _wordings(value):
    match = re.fullmatch(r'\s*(\d+)\s*-\s*(\d+)\s*', value)
    if not match or int(match.group(1)) > int(match.group(2)):
        raise argparse.ArgumentTypeError('expected N-M, got {!r}'.format(value))
    return int(match.group(1)), int(match.group(2))


def main():
    parser = argparse.ArgumentParser(prog='brief.py', description=__doc__.split('\n')[1].strip())
    parser.add_argument('--angle', required=True,
                        help='The one sub-question this subagent answers, as written in Frame')
    parser.add_argument('--effort', required=True, choices=sorted(EFFORT_TEXT),
                        help='narrow: one fact from one party. comparison: several options')
    parser.add_argument('--wordings', type=_wordings, default=None,
                        help='Wordings budget as N-M. Default 6-8 for narrow, 8-10 for comparison')
    parser.add_argument('--date', type=_date, default=None,
                        help='Defaults to today in UTC. Pass the run date so every brief agrees')
    parser.add_argument('--tsv', default=None,
                        help='The run fetch log: the brief lists what earlier rounds on this angle found, '
                             'and its search.py command records its searches beside it')
    args = parser.parse_args()

    angle = ' '.join(args.angle.split())
    if not angle:
        parser.error('--angle is empty')
    date = args.date or datetime.now(timezone.utc).strftime('%Y-%m-%d')

    try:
        text = build_brief(angle, args.effort, date, args.wordings, args.tsv)
    except (OSError, TemplateChanged) as exc:
        print('brief.py: {}'.format(exc), file=sys.stderr)
        sys.exit(2)
    sys.stdout.write(text)


if __name__ == '__main__':
    main()

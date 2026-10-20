#!/usr/bin/env python3
"""
escalate.py - judge a returned task and decide whether to re-run it a rung up.

    escalate.py --angle "SUB-QUESTION" --returns FILE --tsv PATH --rung N
                [--effort narrow|comparison] [--shape list|primary|comparison|narrow]
                [--config PATH]

Reads one angle's returned objects (the JSON the subagent brief asks for, read
the way `sources.py log-returns` reads them) and prints ONE JSON object:

    {"angle", "verdict": "accept"|"escalate", "next_rung", "next", "weak",
     "reasons", "judge"}

A result is WEAK when any of these holds:
  - fewer than escalation.min_checked_quotes returned quotes appear in the
    saved page text (a quote with no page text does not count);
  - a list angle names fewer than escalation.min_entities entities;
  - a list angle drew every opened source from one independence party - the
    known failure of a small model filling a list from one aggregator;
  - no non-empty gaps object came back;
  - Jev is available and the mean relevance of the verified quotes to the angle
    is below escalation.weak_below.

A weak result is re-run one rung up ("escalate") unless it is already at the top
of the ladder or the profile's escalation limit, or this angle has used up
escalation.max_escalations_per_angle. Then it is "accept" with weak true: the
report must say the angle is not saturated, and why.

This is the weakness check, not the quote check. The quote check, the gate and
the independence check run later regardless of what this decides.

Exit codes: 0 judged (either verdict), 2 bad arguments, unreadable input or an
invalid config. No network except Jev (see jevclient.py).

Stdlib only. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import components
import config as configmod
import fetch
import jevclient
import route
from independence import canonicalize, party_of
from sources import SNIPPET_VIA, normalise_for_match, parse_entities, parse_returns, quote_appears_in, read_rows


def page_text(item):
    """The saved page text a returned object points at, or None."""
    candidates = []
    if item.get('text_file'):
        candidates.append(str(item['text_file']))
    sidecar = str(item.get('fetch_json') or '').strip()
    if sidecar and os.path.exists(sidecar):
        try:
            with open(sidecar, encoding='utf-8') as handle:
                payload = json.load(handle)
            if isinstance(payload, dict) and payload.get('text_file'):
                candidates.append(str(payload['text_file']))
        except (OSError, ValueError):
            pass
        candidates.append(os.path.splitext(sidecar)[0] + '.txt')
    for path in candidates:
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                return handle.read()
        except OSError:
            continue
    return None


def verified_quotes(found, tsv, angle):
    """The returned quotes that really appear in their saved page text, as
    (url, quote). A quote already verified in the fetch log for this angle
    counts too: it was checked against the same page text when it was logged."""
    logged = {(canonicalize(r.get('url', '')), normalise_for_match(r.get('quote', '')))
              for r in read_rows(tsv)
              if (r.get('angle') or '').strip() == angle and (r.get('verified') or '').lower() == 'true'}
    out = []
    for item in found:
        quote = str(item.get('quote') or '').strip()
        if not quote or str(item.get('status') or 'ok').lower() != 'ok':
            continue
        text = page_text(item)
        key = (canonicalize(item.get('url', '')), normalise_for_match(quote))
        if (text is not None and quote_appears_in(quote, text)) or key in logged:
            out.append((item['url'], quote))
    return out


def opened_parties(found):
    """The independence parties behind the pages that were actually opened."""
    parties = set()
    for item in found:
        via = str(item.get('via') or '').strip().lower()
        if item.get('opened') is False or via in SNIPPET_VIA or str(item.get('status') or 'ok').lower() != 'ok':
            continue
        party = party_of(item.get('url', ''))
        if party:
            parties.add(party)
    return parties


def relevance(cfg, angle, quotes, tsv):
    """Mean Jev relevance of the verified quotes to the angle, 0 to 1, or None."""
    if not quotes or not jevclient.available(cfg):
        return None
    state = {'question': angle, 'quotes': {'q{}'.format(i): quote for i, (_, quote) in enumerate(quotes)}}
    questions = {'q{}'.format(i): ('How well does passage `quotes.q{}` help answer `question`?'.format(i),
                                   fetch.JEV_LEVELS) for i in range(len(quotes))}
    scored = jevclient.score_questions(state, questions, config=cfg, tsv=tsv, angle=angle)
    if scored is None:
        return None
    return sum(jevclient.expected(p) for p in scored.values()) / len(scored)


def judge(cfg, angle, text, tsv, rung, shape):
    found, gaps = parse_returns(text)
    esc = cfg.escalation
    reasons, notes = [], []

    quotes = verified_quotes(found, tsv, angle)
    if len(quotes) < esc.min_checked_quotes:
        reasons.append('{} of {} returned quotes appear in the saved page text; at least {} needed'.format(
            len(quotes), len(found), esc.min_checked_quotes))

    if shape == 'list':
        names = {n.lower() for a, n in parse_entities(text) if a in ('', angle)}
        if len(names) < esc.min_entities:
            reasons.append('the list angle names {} entities; at least {} needed'.format(
                len(names), esc.min_entities))
        parties = opened_parties(found)
        if len(parties) <= 1:
            reasons.append('every opened source on a list angle belongs to one party ({}); the list was '
                           'not rebuilt from independent sources'.format(next(iter(parties), 'none')))

    if not any(g.strip() for g in gaps):
        reasons.append('no gaps came back; the negative case was never looked for')

    judged_by = 'rules'
    score = relevance(cfg, angle, quotes, tsv)
    if score is not None:
        judged_by = 'jev'
        if score < esc.weak_below:
            reasons.append('Jev scores the verified quotes {:.2f} on relevance to the angle; below {}'.format(
                score, esc.weak_below))
    elif quotes and jevclient.available(cfg):
        notes.append('note: Jev did not answer, so relevance was not scored')
    return bool(reasons), reasons + notes, judged_by


def decide(cfg, angle, text, tsv, rung, shape):
    weak, reasons, judged_by = judge(cfg, angle, text, tsv, rung, shape)
    following = cfg.next_rung(rung)
    prior = components.escalation_count(tsv, angle)
    cap = cfg.escalation.max_escalations_per_angle
    verdict, why_not = 'accept', None
    if weak:
        if following is None:
            limit = cfg.profile_knobs.get('max_escalation_rung')
            why_not = ('rung {} is the top of the ladder'.format(rung) if rung >= cfg.top else
                       'profile {} stops escalation at rung {}'.format(cfg.profile, limit))
        elif prior >= cap:
            why_not = 'this angle has already been escalated {} time(s); the cap is {}'.format(prior, cap)
        else:
            verdict = 'escalate'
    if why_not:
        reasons = reasons + ['not escalated: ' + why_not]
    current = cfg.rung(rung)
    if verdict == 'escalate':
        note, at, name = 'escalated from {}'.format(rung), following.number, following.name
    else:
        note = 'accepted weak' if weak else 'accepted'
        at, name = rung, current.name if current else None
    components.try_record(tsv, component='escalate', role='retrieval', rung=at, model=name, angle=angle,
                          note=note)
    return {
        'angle': angle, 'verdict': verdict,
        'next_rung': following.number if verdict == 'escalate' else None,
        'next': ({'name': following.name, 'kind': following.kind, 'model': following.model,
                  'endpoint': following.endpoint} if verdict == 'escalate' else None),
        'weak': weak, 'reasons': reasons, 'judge': judged_by,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description='Score a returned task and decide whether to re-run it higher.')
    parser.add_argument('--angle', required=True)
    parser.add_argument('--returns', required=True, help="the returned JSON objects; '-' reads stdin")
    parser.add_argument('--tsv', required=True)
    parser.add_argument('--rung', type=int, required=True, help='the rung this return came from')
    parser.add_argument('--effort', choices=('narrow', 'comparison'), default=None)
    parser.add_argument('--shape', choices=configmod.SHAPES, default=None,
                        help="the shape route.py reported; default: read from the angle's wording")
    parser.add_argument('--config', default=None)
    args = parser.parse_args(argv)
    angle = args.angle.strip()
    try:
        cfg = configmod.load(args.config)
        with (sys.stdin if args.returns == '-' else open(args.returns, encoding='utf-8')) as handle:
            text = handle.read()
    except configmod.ConfigError as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2
    except OSError as exc:
        print('error: cannot read --returns: {}'.format(exc), file=sys.stderr)
        return 2
    shape = args.shape or route.detect_shape(angle, args.effort)[0]
    print(json.dumps(decide(cfg, angle, text, args.tsv, args.rung, shape), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())

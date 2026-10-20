#!/usr/bin/env python3
"""
route.py - pick the rung a retrieval task starts on.

    route.py --angle "SUB-QUESTION" [--effort narrow|comparison]
             [--level quick|standard|deep] [--config PATH] [--tsv PATH]
             [--cash-spent X --tokens-spent N]

Prints ONE JSON object:

    {"angle", "shape", "rung", "name", "kind", "model", "endpoint",
     "judge", "unsure", "reason"}

shape is what the angle asks for: "list" (a complete enumeration), "primary" (a
primary source), "comparison", or "narrow" (one fact). Narrow tasks start low.
The others start higher, because a small model fills a list from one aggregator
and reports success. The judge is Jev where a TypeSafe key is configured and
the profile allows it, else simple rules over the wording. If the judge is
unsure the task starts one rung higher. Jev failing is the rules, not an error.

The endpoint is the rung's URL. Keys are never printed.

Exit codes:
  0  routed
  2  bad arguments or an invalid config (the message names the key)
  3  the budget is spent: prints {"budget": "exhausted", ...}. Stop gathering
     and report a partial answer.

No network except Jev (see jevclient.py). Stdlib only, python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import json
import re
import sys

import components
import config as configmod
import jevclient

SHAPES = configmod.SHAPES   # in priority order when more than one fits

# Wordings that say what an angle asks for. Matched on whole words.
PATTERNS = {
    'list': [r'every', r'all', r'each', r'complete list', r'lists? of', r'enumerate',
             r'which (?:(?!of\b)\w+ ){0,2}?(?:vendors|suppliers|banks|providers|companies|products|tools|'
             r'competitors|platforms|firms|players)'],
    'primary': [r'official', r'regulations?', r'regulators?', r'regulatory', r'filings?',
                r'specifications?', r'standards?', r'statutes?', r'datasheets?', r'legal text',
                r'primary sources?'],
    'comparison': [r'compare[sd]?', r'comparing', r'comparison', r'versus', r'vs\.?',
                   r'differences? between', r'which of', r'how do .{1,80}? and .{1,80}? differ'],
}
_COMPILED = {shape: [re.compile(r'(?<![\w-])' + p + r'(?![\w-])', re.IGNORECASE) for p in patterns]
             for shape, patterns in PATTERNS.items()}

# What Jev is asked: one typed question whose criteria are the four shapes, so
# the answer is a probability for each. Measured on five sample angles, this
# separated them far better than four yes/no questions: an angle that is both
# a price and a source question came back 0.53/0.46, which the unsure
# threshold turns into one rung higher.
JEV_QUESTION = 'What does answering `angle` mainly require?'
JEV_CRITERIA = {
    'list': 'A complete list of every item in a category',
    'primary': 'A primary source such as an official document, regulation, filing or specification',
    'comparison': 'A comparison of several options against each other',
    'narrow': 'One narrow fact',
}


def detect_shape(angle, effort=None):
    """(shape, matched shapes, matched words) from the wording alone."""
    matched, words = [], []
    for shape in ('list', 'primary', 'comparison'):
        hits = [m.group(0) for rx in _COMPILED[shape] for m in [rx.search(angle or '')] if m]
        if hits or (shape == 'comparison' and effort == 'comparison'):
            matched.append(shape)
            words += hits or ['--effort comparison']
    if not matched:
        return 'narrow', [], []
    return matched[0], matched, words


def judge_with_jev(angle, effort, cfg, tsv):
    """(shape, unsure, detail) from Jev, or None when Jev is off or fails."""
    if not jevclient.available(cfg):
        return None
    probabilities = jevclient.score_question({'angle': angle}, JEV_QUESTION,
                                             [JEV_CRITERIA[s] for s in SHAPES],
                                             config=cfg, tsv=tsv, angle=angle)
    if probabilities is None:
        return None
    best = max(probabilities)
    shape = SHAPES[probabilities.index(best)]   # a tie goes to the more demanding shape
    unsure = best < cfg.routing.unsure_probability
    detail = 'jev {}={:.2f}'.format(shape, best)
    if effort == 'comparison' and shape != 'comparison':
        unsure = True   # the caller says comparison, Jev says otherwise: two shapes fit
        shape = _higher_start(cfg, [shape, 'comparison'])
        detail += ', --effort comparison'
    return shape, unsure, detail


def _higher_start(cfg, shapes):
    """The shape that starts highest; a tie goes to the earlier shape."""
    def start(shape):
        return 0 if shape == 'narrow' else cfg.routing['{}_start'.format(shape)]
    return max(shapes, key=lambda s: (start(s), -SHAPES.index(s)))


def start_rung(cfg, shape, unsure, level):
    """(rung, steps): the rung number to start on and how it was reached."""
    steps = []
    if shape == 'narrow':
        wanted = cfg.routing.narrow_start
        index = 0 if wanted == 'lowest' else cfg.index_at_or_above(wanted)
    else:
        index = cfg.index_at_or_above(cfg.routing['{}_start'.format(shape)])
    steps.append('{} starts at rung {}'.format(shape, cfg.rungs[index].number))
    top = len(cfg.rungs) - 1
    if level == 'deep' and shape in ('list', 'primary') and cfg.routing.deep_floor_bonus:
        index = min(top, index + cfg.routing.deep_floor_bonus)
        steps.append('deep +{}'.format(cfg.routing.deep_floor_bonus))
    if unsure:
        index = min(top, index + 1)
        steps.append('unsure +1')
    knobs = cfg.profile_knobs
    if knobs['start_offset']:
        index = max(0, min(top, index + knobs['start_offset']))
        steps.append('profile {} {:+d}'.format(cfg.profile, knobs['start_offset']))
    if knobs['min_start'] is not None:
        floor = cfg.index_at_or_above(knobs['min_start'])
        if index < floor:
            index = floor
            steps.append('profile {} floor rung {}'.format(cfg.profile, knobs['min_start']))
    return cfg.rungs[index].number, steps


def route(cfg, angle, effort=None, level='standard', tsv=None):
    shape, unsure, detail, judge = None, False, '', 'rules'
    jev = judge_with_jev(angle, effort, cfg, tsv)
    if jev is not None:
        shape, unsure, detail = jev
        judge = 'jev'
    else:
        shape, matched, words = detect_shape(angle, effort)
        unsure = len(matched) > 1
        if unsure:
            shape = _higher_start(cfg, matched)
        detail = ('matched {}: {}'.format('+'.join(matched), ', '.join(words)) if matched
                  else 'no list, primary or comparison wording')
    number, steps = start_rung(cfg, shape, unsure, level)
    rung = cfg.rung(number)
    return {
        'angle': angle, 'shape': shape, 'rung': rung.number, 'name': rung.name, 'kind': rung.kind,
        'model': rung.model, 'endpoint': rung.endpoint, 'judge': judge, 'unsure': unsure,
        'reason': '{}; {} -> rung {}'.format(detail, ', '.join(steps), rung.number),
    }


def budget_exhausted(cfg, cash, tokens):
    budget = cfg.budget
    over = []
    if budget.max_cash is not None and cash >= budget.max_cash:
        over.append('cash')
    if budget.max_tokens is not None and tokens >= budget.max_tokens:
        over.append('tokens')
    return over


def main(argv=None):
    parser = argparse.ArgumentParser(description='Choose the starting rung for one retrieval task.')
    parser.add_argument('--angle', required=True)
    parser.add_argument('--effort', choices=('narrow', 'comparison'), default=None)
    parser.add_argument('--level', choices=('quick', 'standard', 'deep'), default='standard')
    parser.add_argument('--config', default=None)
    parser.add_argument('--tsv', default=None, help='the run\'s fetch log: records the event and, '
                        'unless --cash-spent/--tokens-spent are given, supplies what is spent so far')
    parser.add_argument('--cash-spent', type=float, default=None)
    parser.add_argument('--tokens-spent', type=int, default=None)
    args = parser.parse_args(argv)
    angle = args.angle.strip()
    if not angle:
        parser.error('--angle must not be empty')
    try:
        cfg = configmod.load(args.config)
    except configmod.ConfigError as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2

    cash, tokens = args.cash_spent, args.tokens_spent
    if args.tsv and (cash is None or tokens is None):
        logged_cash, logged_tokens = components.spent(args.tsv)
        cash = logged_cash if cash is None else cash
        tokens = logged_tokens if tokens is None else tokens
    cash, tokens = cash or 0.0, tokens or 0
    over = budget_exhausted(cfg, cash, tokens)
    if over:
        print(json.dumps({'budget': 'exhausted', 'angle': angle, 'exceeded': over,
                          'cash_spent': cash, 'tokens_spent': tokens,
                          'max_cash': cfg.budget.max_cash, 'max_tokens': cfg.budget.max_tokens}))
        if args.tsv:
            components.try_record(args.tsv, component='route', role='retrieval', angle=angle,
                                  note='budget exhausted: {}'.format(', '.join(over)))
        return 3

    result = route(cfg, angle, args.effort, args.level, args.tsv)
    if args.tsv:
        components.try_record(args.tsv, component='route', role='retrieval', rung=result['rung'],
                              model=result['name'], angle=angle,
                              note='shape={} judge={} unsure={}'.format(result['shape'], result['judge'],
                                                                        str(result['unsure']).lower()))
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""
components.py - what each part of a run did and what it cost.

One JSON line per event, in <tsv stem>.components.jsonl beside the run's fetch
log. The fetch log's path is how every script finds the run, so it is how they
find this file too.

    components.py add --tsv T --component subagent --rung 1 --model haiku \\
                      --angle A --tokens-in N --tokens-out N --cash X
    components.py summary --tsv T      per component calls, cash and tokens; the
                                       routing spread; checked findings per rung
    components.py line --tsv T         one receipt-style line

`add` is for the host agent: scripts cannot see the Claude subagents it runs, so
it records each one itself.

An event has: ts (UTC), component (route, escalate, jev, subagent, localrun,
search, fetch ...), role, rung, model, angle, tokens_in, tokens_out, cash, note.

Attribution in the summary: a finding counts as checked when its row in the
fetch log has a verified quote. It is credited to the rung of the LAST
escalation for its angle (the rung the angle was re-run on), or to the routed
rung when the angle never escalated. An escalation is an event whose note
starts "escalated from".

Exit codes: 0 ok, 2 bad input.

Stdlib only. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from sources import read_rows

FIELDS = ('ts', 'component', 'role', 'rung', 'model', 'angle', 'tokens_in', 'tokens_out', 'cash', 'note')
ESCALATED = 'escalated from'


def path_for(run):
    """The components file for a run, given its .tsv or its folder."""
    run = str(run)
    if os.path.isdir(run):
        tsvs = sorted(f for f in os.listdir(run) if f.endswith('.tsv'))
        if len(tsvs) == 1:
            return os.path.join(run, os.path.splitext(tsvs[0])[0] + '.components.jsonl')
        return os.path.join(run, 'components.jsonl')
    return os.path.splitext(run)[0] + '.components.jsonl'


def record(run, **event):
    """Append one event. Unknown fields are refused, so a typo cannot hide a cost."""
    extra = set(event) - set(FIELDS)
    if extra:
        raise TypeError('unknown component field: {}'.format(', '.join(sorted(extra))))
    if not event.get('component'):
        raise TypeError('a component event needs a component name')
    row = {
        'ts': event.get('ts') or datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'component': str(event['component']),
        'role': event.get('role'),
        'rung': event.get('rung'),
        'model': event.get('model'),
        'angle': event.get('angle'),
        'tokens_in': int(event.get('tokens_in') or 0),
        'tokens_out': int(event.get('tokens_out') or 0),
        'cash': float(event.get('cash') or 0.0),
        'note': str(event.get('note') or ''),
    }
    target = path_for(run)
    parent = os.path.dirname(os.path.abspath(target))
    os.makedirs(parent, exist_ok=True)
    with open(target, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    return row


def try_record(run, **event):
    """record(), except that a failure to write is a warning, not a crash: the
    record is an account of the run, and must not be the thing that stops it."""
    try:
        return record(run, **event)
    except (OSError, TypeError, ValueError) as exc:
        print('warning: could not record a component event: {}'.format(exc), file=sys.stderr)
        return None


def read(run):
    """Every event, in the order written. Unreadable lines are skipped."""
    target = path_for(run)
    if not os.path.exists(target):
        return []
    events = []
    with open(target, encoding='utf-8') as handle:
        for line in handle:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                events.append(item)
    return events


def spent(run):
    """(cash, tokens) so far, for the budget check."""
    events = read(run)
    return (sum(float(e.get('cash') or 0) for e in events),
            sum(int(e.get('tokens_in') or 0) + int(e.get('tokens_out') or 0) for e in events))


def escalation_count(run, angle):
    """How many times this angle has been sent up a rung."""
    return sum(1 for e in read(run)
               if (e.get('angle') or '').strip() == angle.strip()
               and e.get('component') == 'escalate' and str(e.get('note') or '').startswith(ESCALATED))


def _angle(value):
    return (value or '').strip()


def final_rungs(events):
    """{angle: (rung, model, escalated)}: the rung each angle ended on."""
    routed, escalated, models = {}, {}, {}
    for event in events:
        angle, rung = _angle(event.get('angle')), event.get('rung')
        if not angle or rung is None:
            continue
        if event.get('model'):
            models[rung] = event['model']
        if event.get('component') == 'escalate' and str(event.get('note') or '').startswith(ESCALATED):
            escalated[angle] = rung
        elif event.get('component') == 'route':
            routed[angle] = rung
        elif event.get('component') == 'subagent' and angle not in routed:
            routed[angle] = rung
    final = {}
    for angle in set(routed) | set(escalated):
        final[angle] = (escalated.get(angle, routed.get(angle)), angle in escalated)
    return final, models


def summary(run):
    """The per-component totals, the routing spread and the yield per rung."""
    events = read(run)
    tsv = str(run)
    rows = read_rows(tsv) if tsv.endswith('.tsv') else []

    components = {}
    for event in events:
        entry = components.setdefault(event.get('component') or 'unknown',
                                      {'calls': 0, 'cash': 0.0, 'tokens_in': 0, 'tokens_out': 0})
        entry['calls'] += 1
        entry['cash'] += float(event.get('cash') or 0)
        entry['tokens_in'] += int(event.get('tokens_in') or 0)
        entry['tokens_out'] += int(event.get('tokens_out') or 0)
    for entry in components.values():
        entry['cash'] = round(entry['cash'], 6)
        entry['tokens'] = entry['tokens_in'] + entry['tokens_out']

    final, models = final_rungs(events)
    by_rung = {}
    for rung, _ in final.values():
        slot = by_rung.setdefault(rung, {'angles': 0, 'checked_findings': 0, 'cash': 0.0})
        slot['angles'] += 1
    unattributed = 0
    checked = 0
    for row in rows:
        if (row.get('verified') or '').strip().lower() != 'true':
            continue
        checked += 1
        angle = _angle(row.get('angle'))
        if angle in final:
            by_rung[final[angle][0]]['checked_findings'] += 1
        else:
            unattributed += 1
    for event in events:
        rung = event.get('rung')
        if rung in by_rung:
            by_rung[rung]['cash'] += float(event.get('cash') or 0)
    for rung, slot in by_rung.items():
        slot['name'] = models.get(rung) or 'rung {}'.format(rung)
        slot['cash'] = round(slot['cash'], 6)
        slot['checked_per_cash'] = round(slot['checked_findings'] / slot['cash'], 2) if slot['cash'] > 0 else None

    cash = round(sum(c['cash'] for c in components.values()), 6)
    return {
        'components': components,
        'routing': {
            'angles': len(final),
            'escalated_angles': sum(1 for _, was in final.values() if was),
            'by_rung': {str(r): by_rung[r] for r in sorted(by_rung)},
            'unattributed_checked_findings': unattributed,
        },
        'checked_findings': checked,
        'cash': cash,
        'checked_per_cash': round(checked / cash, 2) if cash > 0 else None,
    }


def line(data):
    """One receipt-style line from summary(): angles per rung they ended on, how
    many were escalated, checked findings and cash."""
    routing = data['routing']
    if not routing['angles']:
        return 'routing: no routed tasks recorded'
    parts = ['{} {}'.format(slot['angles'], str(slot['name']).capitalize())
             for _, slot in routing['by_rung'].items()]
    if routing['escalated_angles']:
        parts.append('{} escalated'.format(routing['escalated_angles']))
    text = 'routing: {} - {} checked findings'.format(', '.join(parts), data['checked_findings'])
    if data['cash'] > 0:
        text += ', ${:.2f}'.format(data['cash'])
    return text


def _cmd_add(args):
    row = record(args.tsv, component=args.component, role=args.role, rung=args.rung, model=args.model,
                 angle=args.angle, tokens_in=args.tokens_in, tokens_out=args.tokens_out, cash=args.cash,
                 note=args.note)
    print(json.dumps(row, ensure_ascii=False))


def _cmd_summary(args):
    print(json.dumps(summary(args.tsv), indent=2))


def _cmd_line(args):
    print(line(summary(args.tsv)))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Record and summarise the components of a run.')
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('add', help='record one component event')
    add.add_argument('--tsv', required=True)
    add.add_argument('--component', required=True)
    add.add_argument('--role')
    add.add_argument('--rung', type=int)
    add.add_argument('--model')
    add.add_argument('--angle')
    add.add_argument('--tokens-in', type=int, default=0)
    add.add_argument('--tokens-out', type=int, default=0)
    add.add_argument('--cash', type=float, default=0.0)
    add.add_argument('--note', default='')
    add.set_defaults(func=_cmd_add)
    for name, func in (('summary', _cmd_summary), ('line', _cmd_line)):
        p = sub.add_parser(name)
        p.add_argument('--tsv', required=True)
        p.set_defaults(func=func)
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except (OSError, TypeError, ValueError) as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())

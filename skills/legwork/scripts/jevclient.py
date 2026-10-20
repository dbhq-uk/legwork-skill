#!/usr/bin/env python3
"""
jevclient.py - ask Jev typed questions, or do without it.

Jev is TypeSafe's System One model. It is optional here, as it is in fetch.py:
this module reuses fetch.py's key lookup and request, and nothing it does can
fail a run.

    available(config)                         a key is set AND the profile allows Jev
    score_question(state, text, criteria, config=cfg)
                                              one probability per criterion, or None
    score_questions(state, {name: (text, criteria)}, config=cfg)
                                              the same, several questions in one call

Jev sends the task text and page passages to TypeSafe. The profile local_only
sends nothing off the local network, so with config.jev_allowed false these
functions return None without opening a socket. A call with no config is
refused the same way: privacy fails closed.

Every function here returns None on any failure and never raises. Each records
a component event (note starting "jev") when given the run's .tsv, so the
receipt can say what Jev was asked.

Stdlib only. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import components
import fetch


def available(config):
    """True when a TypeSafe key is configured and the profile allows Jev."""
    if config is None or not getattr(config, 'jev_allowed', False):
        return False
    try:
        return bool(fetch.typesafe_key())
    except Exception:  # noqa: BLE001 - a key lookup must not fail a run
        return False


def _probabilities(answer, count):
    """A list of `count` non-negative numbers from one answer, or None."""
    answer = answer or {}
    raw = answer.get('probabilities')
    if isinstance(raw, dict) and raw:
        out = [0.0] * count
        for level, p in raw.items():
            index = int(level)
            if not 0 <= index < count:
                return None
            out[index] = float(p)
    elif 'score' in answer:
        index = int(answer['score'])
        if not 0 <= index < count:
            return None
        out = [1.0 if i == index else 0.0 for i in range(count)]
    else:
        return None
    return out if all(p >= 0 for p in out) else None


def expected(probabilities):
    """Probability-weighted level, 0 to 1. For a yes/no question this is P(yes)."""
    if not probabilities or len(probabilities) < 2:
        return 0.0
    return sum(i * p for i, p in enumerate(probabilities)) / (len(probabilities) - 1)


def _note(tsv, note, angle):
    if tsv:
        components.try_record(tsv, component='jev', role='judge', model=fetch.JEV_MODEL, angle=angle,
                              note=note)


def score_questions(state, questions, config=None, tsv=None, angle=None):
    """{name: probabilities} for {name: (question_text, criteria)}, or None."""
    try:
        if not available(config):
            _note(tsv, 'jev: skipped (no key, or the profile does not allow it)', angle)
            return None
        body = {name: {'type': 'score', 'criteria': list(criteria), 'instructions': text}
                for name, (text, criteria) in questions.items()}
        answers = (fetch._jev_request(state, body, fetch.typesafe_key()) or {}).get('answers') or {}
        out = {}
        for name, (_, criteria) in questions.items():
            probabilities = _probabilities(answers.get(name), len(criteria))
            if probabilities is None:
                raise ValueError('no usable answer for {}'.format(name))
            out[name] = probabilities
        _note(tsv, 'jev', angle)
        return out
    except Exception as exc:  # noqa: BLE001 - Jev is an aid, never a dependency
        _note(tsv, 'jev: failed ({})'.format(str(exc)[:80]), angle)
        return None


def score_question(state, question_text, criteria, config=None, tsv=None, angle=None):
    """One probability per criterion for one question, or None."""
    result = score_questions(state, {'q': (question_text, criteria)}, config=config, tsv=tsv, angle=angle)
    return None if result is None else result['q']

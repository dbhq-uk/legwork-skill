"""Shared by the ladder tests: no test may reach Jev, and none may read a real key."""

import json
import os

import pytest

import fetch
import toml_lite
import config as configmod

EXAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'legwork_example.toml')


@pytest.fixture(autouse=True)
def no_real_jev(monkeypatch, tmp_path):
    """A developer's own TypeSafe key must never make a test call out. The key
    lookup finds nothing and the transport raises, unless a test patches them."""
    monkeypatch.delenv('TYPESAFE_API_KEY', raising=False)
    monkeypatch.delenv('LEGWORK_CONFIG', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setattr(fetch, 'typesafe_key', lambda: '')

    def refuse(*args, **kwargs):
        raise AssertionError('a test tried to reach the network')

    monkeypatch.setattr(fetch, '_jev_request', refuse)
    monkeypatch.setattr(fetch, 'urlopen', refuse)


def cfg_of(text='', source='test'):
    """A validated Config from TOML text, using the strict fallback parser so
    the tests behave the same on every Python."""
    return configmod.build(toml_lite.parse_subset(text), source)


def with_jev(monkeypatch, answers=None, error=None):
    """Give Jev a key and a canned transport. `answers` maps a question name to
    its probabilities dict, or is a function of (state, questions) -> answers.
    Returns the list of calls made."""
    calls = []
    monkeypatch.setattr(fetch, 'typesafe_key', lambda: 'test-key')

    def fake(state, questions, key, timeout=60):
        calls.append((state, questions))
        if error:
            raise error
        if callable(answers):
            return {'answers': answers(state, questions)}
        return {'answers': {name: {'probabilities': answers[name]} for name in questions}}

    monkeypatch.setattr(fetch, '_jev_request', fake)
    return calls


def jsonl(*objects):
    return '\n'.join(json.dumps(o) for o in objects) + '\n'

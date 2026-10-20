"""jevclient: never raises, never calls out when the profile forbids it, always records."""

import json

import components
import fetch
import jevclient
from helpers_ladder import cfg_of, no_real_jev, with_jev  # noqa: F401 - autouse

CRITERIA = ['No', 'Yes']
LOCAL_ONLY = ('profile = "local_only"\n[[rungs]]\nnumber = 0\nkind = "openai"\nmodel = "m"\n'
              'endpoint = "http://127.0.0.1:8000/v1"\n')


def events(tsv):
    return components.read(str(tsv))


def test_available_needs_a_key_and_a_profile_that_allows_jev(monkeypatch):
    assert jevclient.available(cfg_of()) is False                  # allowed, but no key
    with_jev(monkeypatch, {})
    assert jevclient.available(cfg_of()) is True
    assert jevclient.available(cfg_of(LOCAL_ONLY)) is False        # key, but local_only
    assert jevclient.available(cfg_of('profile = "q"\n[profiles.q]\njev = false\n')) is False
    assert jevclient.available(None) is False


def test_score_question_returns_one_probability_per_criterion(monkeypatch, tmp_path):
    calls = with_jev(monkeypatch, {'q': {'0': 0.25, '1': 0.75}})
    tsv = tmp_path / 'run.tsv'
    got = jevclient.score_question({'angle': 'a'}, 'Is `angle` narrow?', CRITERIA, config=cfg_of(), tsv=str(tsv),
                                   angle='a')
    assert got == [0.25, 0.75]
    state, questions = calls[0]
    assert state == {'angle': 'a'}
    assert questions['q'] == {'type': 'score', 'criteria': CRITERIA, 'instructions': 'Is `angle` narrow?'}


def test_a_score_only_answer_becomes_one_hot(monkeypatch):
    monkeypatch.setattr(fetch, 'typesafe_key', lambda: 'k')
    monkeypatch.setattr(fetch, '_jev_request', lambda s, q, k, timeout=60: {'answers': {'q': {'score': 1}}})
    assert jevclient.score_question({}, 'x', CRITERIA, config=cfg_of()) == [0.0, 1.0]


def test_several_questions_go_in_one_call(monkeypatch):
    calls = with_jev(monkeypatch, {'a': {'0': 1.0, '1': 0.0}, 'b': {'0': 0.1, '1': 0.9}})
    got = jevclient.score_questions({}, {'a': ('A?', CRITERIA), 'b': ('B?', CRITERIA)}, config=cfg_of())
    assert got == {'a': [1.0, 0.0], 'b': [0.1, 0.9]}
    assert len(calls) == 1


def test_it_records_a_component_event_with_note_jev(monkeypatch, tmp_path):
    with_jev(monkeypatch, {'q': {'0': 0.5, '1': 0.5}})
    tsv = tmp_path / 'run.tsv'
    jevclient.score_question({}, 'x', CRITERIA, config=cfg_of(), tsv=str(tsv), angle='the angle')
    (event,) = events(tsv)
    assert event['component'] == 'jev' and event['note'] == 'jev' and event['angle'] == 'the angle'


def test_it_returns_none_and_records_when_the_call_fails(monkeypatch, tmp_path):
    with_jev(monkeypatch, error=OSError('connection refused'))
    tsv = tmp_path / 'run.tsv'
    assert jevclient.score_question({}, 'x', CRITERIA, config=cfg_of(), tsv=str(tsv)) is None
    (event,) = events(tsv)
    assert event['component'] == 'jev' and event['note'].startswith('jev: failed')
    assert 'connection refused' in event['note']


def test_it_never_raises_whatever_goes_wrong(monkeypatch, tmp_path):
    cfg = cfg_of()
    tsv = str(tmp_path / 'run.tsv')
    for error in (OSError('x'), ValueError('x'), KeyError('x'), RuntimeError('x'), json.JSONDecodeError('x', '', 0),
                  TimeoutError('x')):
        with_jev(monkeypatch, error=error)
        assert jevclient.score_question({}, 'x', CRITERIA, config=cfg, tsv=tsv) is None


def test_malformed_answers_are_none(monkeypatch):
    cfg = cfg_of()
    monkeypatch.setattr(fetch, 'typesafe_key', lambda: 'k')
    for reply in (None, {}, {'answers': None}, {'answers': {}}, {'answers': {'q': {}}},
                  {'answers': {'q': {'probabilities': {'0': 0.5, '7': 0.5}}}},
                  {'answers': {'q': {'probabilities': {'0': -1, '1': 2}}}},
                  {'answers': {'q': {'probabilities': {'x': 1}}}},
                  {'answers': {'q': {'score': 9}}}, 'not a dict', []):
        monkeypatch.setattr(fetch, '_jev_request', lambda s, q, k, timeout=60, reply=reply: reply)
        assert jevclient.score_question({}, 'x', CRITERIA, config=cfg) is None, reply


def test_a_failure_to_write_the_record_does_not_raise(monkeypatch, tmp_path):
    with_jev(monkeypatch, {'q': {'0': 0, '1': 1}})
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    got = jevclient.score_question({}, 'x', CRITERIA, config=cfg_of(), tsv=str(blocker / 'run.tsv'))
    assert got == [0.0, 1.0]


def test_local_only_never_opens_a_connection(monkeypatch, tmp_path):
    calls = with_jev(monkeypatch, {'q': {'0': 0, '1': 1}})
    tsv = tmp_path / 'run.tsv'
    assert jevclient.score_question({}, 'x', CRITERIA, config=cfg_of(LOCAL_ONLY), tsv=str(tsv)) is None
    assert calls == []
    assert events(tsv)[0]['note'].startswith('jev: skipped')


def test_a_call_without_a_config_is_refused(monkeypatch):
    calls = with_jev(monkeypatch, {'q': {'0': 0, '1': 1}})
    assert jevclient.score_question({}, 'x', CRITERIA) is None
    assert calls == []


def test_without_a_key_nothing_is_sent():
    assert jevclient.score_question({}, 'x', CRITERIA, config=cfg_of()) is None   # the autouse refuses the network


def test_expected_is_the_probability_weighted_level():
    assert jevclient.expected([0.25, 0.75]) == 0.75
    assert jevclient.expected([0.0, 0.0, 0.0, 1.0]) == 1.0
    assert abs(jevclient.expected([0.5, 0.0, 0.0, 0.5]) - 0.5) < 1e-9
    assert jevclient.expected(None) == 0.0 and jevclient.expected([1.0]) == 0.0

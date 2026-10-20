"""route: the starting rung, by rules and by a stubbed Jev, and the budget stop."""

import json
import os
import subprocess
import sys

import pytest

import components
import fetch
import route
from helpers_ladder import EXAMPLE, cfg_of, no_real_jev, with_jev  # noqa: F401 - autouse

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts', 'route.py')

NARROW = 'what does the incumbent charge per seat'
LIST = 'which vendors sell managed hosting'
PRIMARY = 'what does the regulator require for record keeping'
COMPARISON = 'compare the free tiers of the two leading tools'

WITH_LOCAL = ('[[rungs]]\nnumber = 0\nkind = "openai"\nmodel = "m"\nendpoint = "http://127.0.0.1:8000/v1"\n')


def go(angle, text='', **kwargs):
    return route.route(cfg_of(text), angle, **kwargs)


# ---------------------------------------------------------------------------
# Rules: shapes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('angle,shape', [
    (NARROW, 'narrow'),
    ('when was the company founded', 'narrow'),
    ('list every supplier of flat-pack kitchens', 'list'),
    ('all banks offering business accounts', 'list'),
    ('each plan the incumbent sells', 'list'),
    ('give a complete list of integrations', 'list'),
    ('enumerate the release channels', 'list'),
    ('a list of certified resellers', 'list'),
    (LIST, 'list'),
    ('which suppliers stock oak boards', 'list'),
    ('which UK banks accept crypto firms', 'list'),
    (PRIMARY, 'primary'),
    ('the official pricing page', 'primary'),
    ('the regulation on data retention', 'primary'),
    ('the latest filing', 'primary'),
    ('the datasheet for the controller', 'primary'),
    ('the statute text', 'primary'),
    ('the legal text of the licence', 'primary'),
    ('find a primary source for market size', 'primary'),
    (COMPARISON, 'comparison'),
    ('Acme versus Beta on support', 'comparison'),
    ('Acme vs Beta on support', 'comparison'),
    ('difference between the two plans', 'comparison'),
    ('which of these tools has an API', 'comparison'),
    ('how do Acme and Beta differ on security', 'comparison'),
])
def test_rules_detect_the_shape(angle, shape):
    assert route.detect_shape(angle)[0] == shape


def test_effort_comparison_makes_any_angle_a_comparison():
    assert route.detect_shape(NARROW, 'comparison')[0] == 'comparison'
    assert route.detect_shape(NARROW, 'narrow')[0] == 'narrow'


def test_words_inside_other_words_do_not_match():
    assert route.detect_shape('what is the overall mood in Alliance forums')[0] == 'narrow'
    assert route.detect_shape('the vsync setting')[0] == 'narrow'


def test_two_shapes_matching_is_unsure():
    shape, matched, words = route.detect_shape('compare every vendor on official pricing')
    assert matched == ['list', 'primary', 'comparison'] and len(words) >= 3
    assert go('compare every vendor on official pricing')['unsure'] is True
    assert go(NARROW)['unsure'] is False and go(LIST)['unsure'] is False


# ---------------------------------------------------------------------------
# Rules: rungs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('angle,rung', [(NARROW, 1), (LIST, 2), (PRIMARY, 2), (COMPARISON, 2)])
def test_each_shape_without_a_local_rung(angle, rung):
    result = go(angle)
    assert result['rung'] == rung and result['judge'] == 'rules'


@pytest.mark.parametrize('angle,rung', [(NARROW, 0), (LIST, 2), (PRIMARY, 2), (COMPARISON, 2)])
def test_each_shape_with_a_local_rung(angle, rung):
    result = go(angle, WITH_LOCAL)
    assert result['rung'] == rung


def test_narrow_starts_on_the_local_model_and_names_it():
    result = go(NARROW, WITH_LOCAL)
    assert (result['rung'], result['name'], result['kind'], result['model']) == (0, 'local', 'openai', 'm')
    assert result['endpoint'] == 'http://127.0.0.1:8000/v1'


def test_a_claude_rung_has_no_endpoint():
    assert go(LIST)['endpoint'] == '' and go(LIST)['kind'] == 'claude' and go(LIST)['model'] == 'sonnet'


def test_unsure_starts_one_rung_higher():
    assert go('compare every vendor on official pricing')['rung'] == 3
    # unsure never goes past the top
    assert go('compare every vendor on official pricing', level='deep')['rung'] == 3


def test_deep_adds_the_bonus_to_list_and_primary_only():
    assert go(LIST, level='deep')['rung'] == 3
    assert go(PRIMARY, level='deep')['rung'] == 3
    assert go(COMPARISON, level='deep')['rung'] == 2
    assert go(NARROW, level='deep')['rung'] == 1
    assert go(LIST, level='quick')['rung'] == 2 and go(LIST, level='standard')['rung'] == 2


def test_the_thresholds_are_read_from_the_config():
    text = '[routing]\nlist_start = 1\nnarrow_start = 2\ndeep_floor_bonus = 0\n'
    assert go(LIST, text)['rung'] == 1
    assert go(NARROW, text)['rung'] == 2
    assert go(LIST, text, level='deep')['rung'] == 1


def test_a_start_rung_the_ladder_lacks_rounds_up_to_the_top():
    text = ('[routing]\nlist_start = 3\n[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\n'
            '[[rungs]]\nnumber = 2\nkind = "claude"\nmodel = "b"\n')
    assert go(LIST, text)['rung'] == 2


def test_effort_comparison_routes_a_narrow_wording_as_a_comparison():
    assert go(NARROW, effort='comparison') ['shape'] == 'comparison'
    assert go(NARROW, effort='comparison')['rung'] == 2


def test_the_reason_says_how_the_rung_was_reached():
    reason = go('compare every vendor on official pricing', level='deep')['reason']
    assert 'matched' in reason and 'unsure +1' in reason


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

def test_cheap_starts_one_lower_but_not_below_the_lowest_rung():
    cheap = 'profile = "cheap"\n'
    assert go(LIST, cheap)['rung'] == 1
    assert go(NARROW, cheap)['rung'] == 1                       # no local rung: rung 1 is the floor
    assert go(NARROW, cheap + WITH_LOCAL)['rung'] == 0
    assert go(LIST, cheap + WITH_LOCAL)['rung'] == 1
    assert go(PRIMARY, cheap, level='deep')['rung'] == 2


def test_thorough_never_starts_below_rung_two():
    thorough = 'profile = "thorough"\n'
    assert go(NARROW, thorough)['rung'] == 2
    assert go(NARROW, thorough + WITH_LOCAL)['rung'] == 2
    assert go(LIST, thorough, level='deep')['rung'] == 3


def test_local_only_routes_only_among_local_rungs():
    text = 'profile = "local_only"\n' + WITH_LOCAL
    for angle in (NARROW, LIST, PRIMARY, COMPARISON):
        result = go(angle, text)
        assert result['rung'] == 0 and result['kind'] == 'openai' and result['judge'] == 'rules'


def test_a_custom_profile_offset_applies_after_unsure():
    text = 'profile = "x"\n[profiles.x]\nstart_offset = 1\n'
    assert go(NARROW, text)['rung'] == 2
    assert go(LIST, text)['rung'] == 3
    assert go('compare every vendor on official pricing', text)['rung'] == 3


# ---------------------------------------------------------------------------
# Jev
# ---------------------------------------------------------------------------

def jev_answer(list_=0.0, primary=0.0, comparison=0.0, narrow=0.0):
    return {'q': {'0': list_, '1': primary, '2': comparison, '3': narrow}}


def test_jev_picks_the_shape_with_the_highest_probability(monkeypatch):
    with_jev(monkeypatch, jev_answer(list_=0.9, narrow=0.1))
    result = go(NARROW)               # the wording says narrow; Jev says list
    assert (result['shape'], result['rung'], result['judge'], result['unsure']) == ('list', 2, 'jev', False)
    with_jev(monkeypatch, jev_answer(narrow=0.95, list_=0.05))
    assert go(LIST)['shape'] == 'narrow' and go(LIST)['rung'] == 1


def test_jev_asks_one_typed_question_about_the_four_shapes(monkeypatch):
    calls = with_jev(monkeypatch, jev_answer(narrow=1.0))
    go(NARROW)
    (state, questions), = calls
    assert state == {'angle': NARROW}
    (question,) = questions.values()
    assert question['type'] == 'score' and len(question['criteria']) == 4
    assert 'list' in question['criteria'][0] and 'primary source' in question['criteria'][1]
    assert 'comparison' in question['criteria'][2] and 'narrow' in question['criteria'][3]


def test_jev_unsure_below_the_threshold_starts_one_rung_higher(monkeypatch):
    with_jev(monkeypatch, jev_answer(narrow=0.53, primary=0.46))
    result = go(NARROW)
    assert result['unsure'] is True and result['rung'] == 2 and result['judge'] == 'jev'
    with_jev(monkeypatch, jev_answer(narrow=0.7, primary=0.3))
    assert go(NARROW)['unsure'] is False and go(NARROW)['rung'] == 1


def test_the_unsure_threshold_is_configurable(monkeypatch):
    with_jev(monkeypatch, jev_answer(narrow=0.7, primary=0.3))
    assert go(NARROW, '[routing]\nunsure_probability = 0.8\n')['unsure'] is True


def test_a_tie_goes_to_the_more_demanding_shape(monkeypatch):
    with_jev(monkeypatch, jev_answer(list_=0.5, narrow=0.5))
    assert go(NARROW)['shape'] == 'list'


def test_effort_comparison_with_a_different_jev_shape_is_unsure(monkeypatch):
    with_jev(monkeypatch, jev_answer(narrow=0.99))
    result = go(NARROW, effort='comparison')
    assert result['shape'] == 'comparison' and result['unsure'] is True and result['rung'] == 3


@pytest.mark.parametrize('error', [OSError('down'), ValueError('bad json'), TimeoutError('slow'), KeyError('x')])
def test_jev_failing_falls_back_to_the_rules(monkeypatch, error):
    with_jev(monkeypatch, error=error)
    result = go(LIST)
    assert result['judge'] == 'rules' and result['rung'] == 2 and result['shape'] == 'list'


def test_a_malformed_jev_answer_falls_back_to_the_rules(monkeypatch):
    monkeypatch.setattr(fetch, 'typesafe_key', lambda: 'k')
    monkeypatch.setattr(fetch, '_jev_request', lambda s, q, k, timeout=60: {'answers': {}})
    assert go(NARROW)['judge'] == 'rules'


def test_local_only_never_calls_jev(monkeypatch):
    calls = with_jev(monkeypatch, jev_answer(list_=1.0))
    result = go(NARROW, 'profile = "local_only"\n' + WITH_LOCAL)
    assert calls == [] and result['judge'] == 'rules' and result['shape'] == 'narrow'


def test_a_profile_with_jev_off_uses_the_rules(monkeypatch):
    calls = with_jev(monkeypatch, jev_answer(list_=1.0))
    assert go(NARROW, 'profile = "q"\n[profiles.q]\njev = false\n')['judge'] == 'rules'
    assert calls == []


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def run_main(capsys, *argv):
    code = route.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_main_prints_one_json_object(capsys, tmp_path):
    code, out, _ = run_main(capsys, '--angle', LIST, '--config', EXAMPLE)
    assert code == 0
    result = json.loads(out)
    assert set(result) == {'angle', 'shape', 'rung', 'name', 'kind', 'model', 'endpoint', 'judge', 'unsure',
                           'reason'}
    assert result['rung'] == 2 and result['angle'] == LIST


def test_main_never_prints_a_key(capsys, monkeypatch):
    monkeypatch.setenv('LOCAL_MODEL_API_KEY', 'super-secret-value-12345')
    _, out, err = run_main(capsys, '--angle', NARROW, '--config', EXAMPLE)
    assert json.loads(out)['rung'] == 0                        # the example has a local rung 0
    assert 'super-secret' not in out + err and 'api_key' not in out


def test_main_records_a_route_event(capsys, tmp_path):
    tsv = str(tmp_path / 'run.tsv')
    run_main(capsys, '--angle', LIST, '--tsv', tsv)
    (event,) = components.read(tsv)
    assert (event['component'], event['rung'], event['model'], event['angle']) == ('route', 2, 'sonnet', LIST)
    assert 'shape=list' in event['note'] and 'judge=rules' in event['note']


def test_main_with_an_invalid_config_exits_2(capsys, tmp_path):
    broken = tmp_path / 'legwork.toml'
    broken.write_text('skip_gate = true\n')
    code, out, err = run_main(capsys, '--angle', LIST, '--config', str(broken))
    assert code == 2 and out == '' and 'cannot be configured' in err


def test_main_rejects_bad_arguments():
    with pytest.raises(SystemExit) as caught:
        route.main(['--angle', LIST, '--level', 'extreme'])
    assert caught.value.code == 2
    with pytest.raises(SystemExit) as caught:
        route.main(['--angle', '   '])
    assert caught.value.code == 2


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

def budgeted(tmp_path, body):
    path = tmp_path / 'legwork.toml'
    path.write_text('[budget]\n' + body)
    return str(path)


def test_an_unspent_budget_routes(capsys, tmp_path):
    cfg = budgeted(tmp_path, 'max_cash = 5.0\nmax_tokens = 1000\n')
    code, out, _ = run_main(capsys, '--angle', LIST, '--config', cfg, '--cash-spent', '4.99', '--tokens-spent', '999')
    assert code == 0 and json.loads(out)['rung'] == 2


@pytest.mark.parametrize('flags,exceeded', [
    (['--cash-spent', '5.0'], ['cash']),
    (['--cash-spent', '9'], ['cash']),
    (['--tokens-spent', '1000'], ['tokens']),
    (['--cash-spent', '9', '--tokens-spent', '5000'], ['cash', 'tokens']),
])
def test_a_spent_budget_exits_3_with_a_stop_message(capsys, tmp_path, flags, exceeded):
    cfg = budgeted(tmp_path, 'max_cash = 5.0\nmax_tokens = 1000\n')
    code, out, _ = run_main(capsys, '--angle', LIST, '--config', cfg, *flags)
    assert code == 3
    result = json.loads(out)
    assert result['budget'] == 'exhausted' and result['exceeded'] == exceeded and result['angle'] == LIST
    assert 'rung' not in result


def test_the_spend_comes_from_the_components_file_unless_flags_say_otherwise(capsys, tmp_path):
    cfg = budgeted(tmp_path, 'max_cash = 1.0\n')
    tsv = str(tmp_path / 'run.tsv')
    components.record(tsv, component='subagent', rung=2, angle='A', cash=0.6)
    components.record(tsv, component='subagent', rung=2, angle='B', cash=0.5)
    code, out, _ = run_main(capsys, '--angle', LIST, '--config', cfg, '--tsv', tsv)
    assert code == 3
    code, out, _ = run_main(capsys, '--angle', LIST, '--config', cfg, '--tsv', tsv, '--cash-spent', '0.1')
    assert code == 0
    assert components.read(tsv)[-1]['note'].startswith('shape=')


def test_an_exhausted_budget_is_recorded_and_makes_no_jev_call(capsys, tmp_path, monkeypatch):
    calls = with_jev(monkeypatch, jev_answer(narrow=1.0))
    cfg = budgeted(tmp_path, 'max_cash = 1.0\n')
    tsv = str(tmp_path / 'run.tsv')
    code, _, _ = run_main(capsys, '--angle', LIST, '--config', cfg, '--tsv', tsv, '--cash-spent', '2')
    assert code == 3 and calls == []
    assert components.read(tsv)[-1]['note'].startswith('budget exhausted')


def test_no_budget_is_never_exhausted(capsys):
    code, _, _ = run_main(capsys, '--angle', LIST, '--cash-spent', '1000000', '--tokens-spent', '999999999')
    assert code == 0


def test_exit_codes_as_a_process(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != 'TYPESAFE_API_KEY'}
    env['HOME'] = str(tmp_path)
    cfg = budgeted(tmp_path, 'max_cash = 1.0\n')
    run = lambda *a: subprocess.run([sys.executable, SCRIPT, '--angle', LIST, '--config', cfg, *a],   # noqa: E731
                                    capture_output=True, text=True, env=env, cwd=str(tmp_path))
    assert run().returncode == 0
    stopped = run('--cash-spent', '2')
    assert stopped.returncode == 3 and json.loads(stopped.stdout)['budget'] == 'exhausted'

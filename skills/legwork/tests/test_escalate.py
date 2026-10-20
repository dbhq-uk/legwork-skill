"""escalate: weak results go up a rung; strong ones, and capped ones, are accepted."""

import json
import os
import subprocess
import sys

import pytest

import components
import escalate
import sources
from helpers_ladder import cfg_of, jsonl, no_real_jev, with_jev  # noqa: F401 - autouse

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts', 'escalate.py')

LIST_ANGLE = 'which vendors sell managed hosting'
NARROW_ANGLE = 'what does the incumbent charge per seat'
NAMES = ['Alpha Hosting', 'Beta Cloud', 'Gamma Servers', 'Delta Net']


class Run:
    """One angle's return, built on disk the way fetch.py and a subagent leave it."""

    def __init__(self, tmp_path, angle):
        self.dir = tmp_path
        self.angle = angle
        self.objects = []
        self.tsv = str(tmp_path / 'run.tsv')
        self.count = 0

    def source(self, url, quote='the plan costs 30 dollars per seat', in_page=True, with_page=True, **extra):
        """A returned source. `in_page` False means the quote is not on the saved page."""
        self.count += 1
        item = {'url': url, 'kind': 'vendor_pricing', 'angle': self.angle, 'quote': quote, 'opened': True,
                'via': 'direct', 'status': 'ok', 'date': '2026-09-01', 'title': 't', 'query': 'q'}
        if with_page:
            text = self.dir / 'page{}.txt'.format(self.count)
            text.write_text('Pricing.\n' + (quote if in_page else 'something else entirely') + '\nMore text.\n')
            sidecar = self.dir / 'page{}.json'.format(self.count)
            sidecar.write_text(json.dumps({'url': url, 'text_file': str(text)}))
            item['fetch_json'] = str(sidecar)
        item.update(extra)
        self.objects.append(item)
        return item

    def entities(self, names):
        self.objects.append({'entities': names, 'angle': self.angle})

    def gaps(self, gaps):
        self.objects.append({'gaps': gaps})

    def text(self):
        return jsonl(*self.objects)

    def judge(self, cfg=None, rung=1, shape=None, **_):
        from route import detect_shape
        cfg = cfg or cfg_of()
        return escalate.decide(cfg, self.angle, self.text(), self.tsv, rung,
                               shape or detect_shape(self.angle)[0])


def strong_list(tmp_path, hosts):
    run = Run(tmp_path, LIST_ANGLE)
    for i, host in enumerate(hosts):
        run.source('https://{}/plans/{}'.format(host, i), quote='plan {} costs {} dollars'.format(i, 10 + i))
    run.entities(NAMES)
    run.gaps(['no public price for Delta Net'])
    return run


# ---------------------------------------------------------------------------
# The known failure: a list filled from one aggregator
# ---------------------------------------------------------------------------

def test_a_list_angle_whose_sources_are_all_one_party_escalates(tmp_path):
    run = strong_list(tmp_path, ['roundup.example'] * 3)
    verdict = run.judge(rung=1)
    assert verdict['verdict'] == 'escalate' and verdict['next_rung'] == 2 and verdict['weak'] is True
    assert any('one party' in r and 'roundup.example' in r for r in verdict['reasons'])
    assert verdict['next']['name'] == 'sonnet' and verdict['next']['kind'] == 'claude'


def test_the_same_list_from_three_parties_is_accepted(tmp_path):
    run = strong_list(tmp_path, ['alpha.example', 'beta.example', 'gamma.example'])
    verdict = run.judge(rung=1)
    assert verdict['verdict'] == 'accept' and verdict['weak'] is False and verdict['reasons'] == []
    assert verdict['next_rung'] is None and verdict['judge'] == 'rules'


def test_subdomains_of_one_site_are_still_one_party(tmp_path):
    run = strong_list(tmp_path, ['www.roundup.example', 'blog.roundup.example', 'roundup.example'])
    assert run.judge()['verdict'] == 'escalate'


def test_search_leads_from_other_hosts_do_not_make_an_aggregator_list_independent(tmp_path):
    run = strong_list(tmp_path, ['roundup.example'] * 3)
    for host in ('alpha.example', 'beta.example', 'gamma.example'):
        run.source('https://{}/'.format(host), quote='', with_page=False, opened=False, via='serp')
    verdict = run.judge()
    assert verdict['verdict'] == 'escalate' and any('one party' in r for r in verdict['reasons'])


def test_a_blocked_page_is_not_a_party(tmp_path):
    run = strong_list(tmp_path, ['roundup.example'] * 3)
    run.source('https://alpha.example/', quote='', with_page=False, opened=False, status='blocked')
    assert run.judge()['verdict'] == 'escalate'


def test_one_party_is_fine_for_a_narrow_angle(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    run.source('https://vendor.example/pricing', quote='the plan costs 30 dollars per seat')
    run.source('https://vendor.example/pricing/team', quote='team seats cost 30 dollars')
    run.gaps(['no enterprise price published'])
    verdict = run.judge()
    assert verdict['verdict'] == 'accept' and verdict['weak'] is False


def test_the_shape_can_be_passed_in_from_route(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    run.source('https://vendor.example/a')
    run.source('https://vendor.example/b', quote='another quoted sentence here')
    run.gaps(['x'])
    assert run.judge(shape='narrow')['weak'] is False
    assert run.judge(shape='list')['weak'] is True


# ---------------------------------------------------------------------------
# The other weaknesses
# ---------------------------------------------------------------------------

def test_quotes_that_are_not_in_the_page_text_do_not_count(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    run.source('https://a.example/p', in_page=False)
    run.source('https://b.example/p', in_page=False)
    run.gaps(['x'])
    verdict = run.judge()
    assert verdict['verdict'] == 'escalate'
    assert any('0 of 2 returned quotes appear' in r for r in verdict['reasons'])


def test_a_quote_with_no_page_text_does_not_count(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    run.source('https://a.example/p', with_page=False)
    run.source('https://b.example/p', with_page=False)
    run.gaps(['x'])
    assert run.judge()['weak'] is True


def test_a_sidecar_pointing_at_a_missing_text_file_does_not_count(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    for host in ('a.example', 'b.example'):
        item = run.source('https://{}/p'.format(host))
        (tmp_path / 'page{}.txt'.format(run.count)).unlink()
        assert item['fetch_json']
    run.gaps(['x'])
    assert run.judge()['weak'] is True


def test_one_checked_quote_is_below_the_default_of_two(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    run.source('https://a.example/p')
    run.source('https://b.example/p', in_page=False)
    run.gaps(['x'])
    assert run.judge()['weak'] is True
    assert run.judge(cfg_of('[escalation]\nmin_checked_quotes = 1\n'))['weak'] is False


def test_a_quote_the_log_already_verified_counts(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    for host in ('a.example', 'b.example'):
        run.source('https://{}/p'.format(host), with_page=False)
        sources.append_row(run.tsv, {'url': 'https://{}/p'.format(host), 'kind': 'vendor_pricing',
                                     'angle': NARROW_ANGLE, 'via': 'direct', 'status': 'ok', 'verified': 'true',
                                     'quote': 'the plan costs 30 dollars per seat'})
    run.gaps(['x'])
    assert run.judge()['weak'] is False


def test_a_quote_the_log_marked_false_does_not_count(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    run.source('https://a.example/p', with_page=False)
    sources.append_row(run.tsv, {'url': 'https://a.example/p', 'kind': 'vendor_pricing', 'angle': NARROW_ANGLE,
                                 'via': 'direct', 'status': 'ok', 'verified': 'false',
                                 'quote': 'the plan costs 30 dollars per seat'})
    run.gaps(['x'])
    assert run.judge()['weak'] is True


@pytest.mark.parametrize('gaps', [None, [], [''], ['  ']])
def test_a_missing_or_empty_gaps_object_is_weak(tmp_path, gaps):
    run = strong_list(tmp_path, ['alpha.example', 'beta.example', 'gamma.example'])
    run.objects = [o for o in run.objects if 'gaps' not in o]
    if gaps is not None:
        run.gaps(gaps)
    verdict = run.judge()
    assert verdict['weak'] is True and verdict['verdict'] == 'escalate'
    assert any('no gaps' in r for r in verdict['reasons'])


def test_a_list_angle_needs_enough_entities(tmp_path):
    run = strong_list(tmp_path, ['alpha.example', 'beta.example', 'gamma.example'])
    run.objects = [o for o in run.objects if 'entities' not in o]
    run.entities(['Alpha Hosting', 'Beta Cloud'])
    verdict = run.judge()
    assert verdict['weak'] is True and any('2 entities' in r for r in verdict['reasons'])
    run.entities(['alpha hosting', 'Gamma Servers'])               # case is folded, not double counted
    assert run.judge()['weak'] is False


def test_several_weaknesses_are_all_reported(tmp_path):
    run = Run(tmp_path, LIST_ANGLE)
    run.source('https://roundup.example/a', in_page=False)
    verdict = run.judge()
    assert len(verdict['reasons']) == 4


# ---------------------------------------------------------------------------
# Whether to go up
# ---------------------------------------------------------------------------

def weak_run(tmp_path):
    return Run(tmp_path, NARROW_ANGLE)        # no sources, no gaps: weak


def test_weak_at_the_top_is_accepted_and_flagged(tmp_path):
    verdict = weak_run(tmp_path).judge(rung=3)
    assert verdict['verdict'] == 'accept' and verdict['weak'] is True and verdict['next_rung'] is None
    assert any('top of the ladder' in r for r in verdict['reasons'])


def test_weak_at_the_escalation_cap_is_accepted_and_flagged(tmp_path):
    run = weak_run(tmp_path)
    components.record(run.tsv, component='escalate', rung=2, angle=NARROW_ANGLE, note='escalated from 1')
    verdict = run.judge(rung=2)
    assert verdict['verdict'] == 'accept' and verdict['weak'] is True
    assert any('cap is 1' in r for r in verdict['reasons'])


def test_a_higher_cap_allows_a_second_escalation(tmp_path):
    run = weak_run(tmp_path)
    components.record(run.tsv, component='escalate', rung=2, angle=NARROW_ANGLE, note='escalated from 1')
    verdict = run.judge(cfg_of('[escalation]\nmax_escalations_per_angle = 2\n'), rung=2)
    assert verdict['verdict'] == 'escalate' and verdict['next_rung'] == 3


def test_a_cap_of_zero_never_escalates(tmp_path):
    verdict = weak_run(tmp_path).judge(cfg_of('[escalation]\nmax_escalations_per_angle = 0\n'), rung=1)
    assert verdict['verdict'] == 'accept' and verdict['weak'] is True


def test_the_cap_is_per_angle(tmp_path):
    run = weak_run(tmp_path)
    components.record(run.tsv, component='escalate', rung=2, angle='another angle', note='escalated from 1')
    assert run.judge(rung=1)['verdict'] == 'escalate'


def test_a_cheap_profile_stops_escalating_at_rung_two(tmp_path):
    cheap = cfg_of('profile = "cheap"')
    assert weak_run(tmp_path).judge(cheap, rung=1)['next_rung'] == 2
    verdict = Run(tmp_path, NARROW_ANGLE).judge(cheap, rung=2)
    assert verdict['verdict'] == 'accept' and any('profile cheap' in r for r in verdict['reasons'])


def test_rungs_missing_from_the_ladder_are_skipped(tmp_path):
    cfg = cfg_of()
    cfg.rungs = [r for r in cfg.rungs if r.number != 2]
    verdict = weak_run(tmp_path).judge(cfg, rung=1)
    assert verdict['next_rung'] == 3 and verdict['next']['name'] == 'opus'


def test_a_local_rung_escalates_to_the_first_hosted_rung(tmp_path):
    cfg = cfg_of('[[rungs]]\nnumber = 0\nkind = "openai"\nmodel = "m"\nendpoint = "http://127.0.0.1:8000/v1"\n')
    verdict = weak_run(tmp_path).judge(cfg, rung=0)
    assert verdict['next_rung'] == 1 and verdict['next']['kind'] == 'claude'


def test_local_only_has_nowhere_to_escalate_to(tmp_path):
    cfg = cfg_of('profile = "local_only"\n[[rungs]]\nnumber = 0\nkind = "openai"\nmodel = "m"\n'
                 'endpoint = "http://127.0.0.1:8000/v1"\n')
    verdict = weak_run(tmp_path).judge(cfg, rung=0)
    assert verdict['verdict'] == 'accept' and verdict['weak'] is True


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

def test_an_escalation_is_recorded_with_the_rung_it_goes_to(tmp_path):
    run = weak_run(tmp_path)
    run.judge(rung=1)
    (event,) = components.read(run.tsv)
    assert (event['component'], event['rung'], event['model'], event['angle'], event['note']) == (
        'escalate', 2, 'sonnet', NARROW_ANGLE, 'escalated from 1')
    assert components.escalation_count(run.tsv, NARROW_ANGLE) == 1


def test_an_acceptance_is_recorded_on_the_rung_judged(tmp_path):
    run = strong_list(tmp_path, ['alpha.example', 'beta.example', 'gamma.example'])
    run.judge(rung=2)
    (event,) = components.read(run.tsv)
    assert (event['rung'], event['note']) == (2, 'accepted')
    weak_run(tmp_path).judge(rung=3)
    assert components.read(run.tsv)[-1]['note'] == 'accepted weak'


# ---------------------------------------------------------------------------
# Jev
# ---------------------------------------------------------------------------

def good_run(tmp_path):
    run = Run(tmp_path, NARROW_ANGLE)
    run.source('https://a.example/p')
    run.source('https://b.example/p', quote='another quoted sentence here')
    run.gaps(['x'])
    return run


def relevance(level):
    """A Jev reply that puts every quote on one of the four relevance levels."""
    def answers(state, questions):
        return {name: {'probabilities': {str(i): 1.0 if i == level else 0.0 for i in range(4)}}
                for name in questions}
    return answers


def test_low_jev_relevance_makes_a_result_weak(monkeypatch, tmp_path):
    with_jev(monkeypatch, relevance(0))
    verdict = good_run(tmp_path).judge()
    assert verdict['weak'] is True and verdict['judge'] == 'jev'
    assert any('Jev scores' in r for r in verdict['reasons'])


def test_high_jev_relevance_leaves_it_alone(monkeypatch, tmp_path):
    calls = with_jev(monkeypatch, relevance(3))
    verdict = good_run(tmp_path).judge()
    assert verdict['weak'] is False and verdict['judge'] == 'jev'
    state, questions = calls[0]
    assert state['question'] == NARROW_ANGLE and len(questions) == 2          # one per verified quote
    assert 'the plan costs 30 dollars per seat' in state['quotes'].values()


def test_the_jev_threshold_is_configurable(monkeypatch, tmp_path):
    with_jev(monkeypatch, relevance(1))                                       # relevance 1/3 = 0.33
    assert good_run(tmp_path).judge()['weak'] is True
    assert good_run(tmp_path).judge(cfg_of('[escalation]\nweak_below = 0.3\n'))['weak'] is False


def test_only_verified_quotes_are_scored(monkeypatch, tmp_path):
    calls = with_jev(monkeypatch, relevance(3))
    run = good_run(tmp_path)
    run.source('https://c.example/p', quote='a made up sentence', in_page=False)
    run.judge()
    assert len(calls[0][1]) == 2


def test_jev_failing_is_noted_not_treated_as_weak(monkeypatch, tmp_path):
    with_jev(monkeypatch, error=OSError('down'))
    verdict = good_run(tmp_path).judge()
    assert verdict['weak'] is False and verdict['judge'] == 'rules'
    assert any('Jev did not answer' in r for r in verdict['reasons'])


def test_local_only_never_calls_jev(monkeypatch, tmp_path):
    calls = with_jev(monkeypatch, relevance(0))
    cfg = cfg_of('profile = "local_only"\n[[rungs]]\nnumber = 0\nkind = "openai"\nmodel = "m"\n'
                 'endpoint = "http://127.0.0.1:8000/v1"\n')
    verdict = good_run(tmp_path).judge(cfg, rung=0)
    assert calls == [] and verdict['judge'] == 'rules'


def test_without_jev_the_relevance_check_is_skipped(tmp_path):
    verdict = good_run(tmp_path).judge()
    assert verdict['judge'] == 'rules' and verdict['reasons'] == []


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def test_main_prints_one_json_object_and_exits_0_for_either_verdict(tmp_path, capsys):
    run = weak_run(tmp_path)
    returns = tmp_path / 'returns.jsonl'
    returns.write_text(run.text())
    code = escalate.main(['--angle', NARROW_ANGLE, '--returns', str(returns), '--tsv', run.tsv, '--rung', '1'])
    assert code == 0
    verdict = json.loads(capsys.readouterr().out)
    assert set(verdict) == {'angle', 'verdict', 'next_rung', 'next', 'weak', 'reasons', 'judge'}
    assert verdict['verdict'] == 'escalate'
    code = escalate.main(['--angle', NARROW_ANGLE, '--returns', str(returns), '--tsv', run.tsv, '--rung', '3'])
    assert code == 0 and json.loads(capsys.readouterr().out)['verdict'] == 'accept'


def test_main_reads_a_reply_wrapped_in_prose(tmp_path, capsys):
    run = good_run(tmp_path)
    returns = tmp_path / 'reply.txt'
    returns.write_text('Here is what I found:\n```json\n' + run.text() + '```\nDone.')
    escalate.main(['--angle', NARROW_ANGLE, '--returns', str(returns), '--tsv', run.tsv, '--rung', '1'])
    assert json.loads(capsys.readouterr().out)['weak'] is False


def test_main_exit_2_on_an_unreadable_returns_file(tmp_path, capsys):
    code = escalate.main(['--angle', 'a', '--returns', str(tmp_path / 'nope'), '--tsv', str(tmp_path / 'r.tsv'),
                          '--rung', '1'])
    assert code == 2 and 'cannot read' in capsys.readouterr().err


def test_main_exit_2_on_an_invalid_config(tmp_path, capsys):
    bad = tmp_path / 'legwork.toml'
    bad.write_text('[core]\n')
    returns = tmp_path / 'r.jsonl'
    returns.write_text('')
    code = escalate.main(['--angle', 'a', '--returns', str(returns), '--tsv', str(tmp_path / 'r.tsv'),
                          '--rung', '1', '--config', str(bad)])
    assert code == 2 and 'cannot be configured' in capsys.readouterr().err


def test_main_runs_as_a_process(tmp_path):
    run = strong_list(tmp_path, ['roundup.example'] * 3)
    returns = tmp_path / 'returns.jsonl'
    returns.write_text(run.text())
    env = {k: v for k, v in os.environ.items() if k != 'TYPESAFE_API_KEY'}
    env['HOME'] = str(tmp_path)
    done = subprocess.run([sys.executable, SCRIPT, '--angle', LIST_ANGLE, '--returns', str(returns),
                           '--tsv', run.tsv, '--rung', '1'], capture_output=True, text=True, env=env,
                          cwd=str(tmp_path))
    assert done.returncode == 0
    assert json.loads(done.stdout)['verdict'] == 'escalate'

"""components: the per-component record, the routing spread and the yield per rung."""

import json
import os
import subprocess
import sys

import pytest

import components
import sources
from helpers_ladder import no_real_jev  # noqa: F401 - autouse

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts', 'components.py')


def tsv_in(tmp_path, name='run'):
    return str(tmp_path / (name + '.tsv'))


def finding(tsv, angle, n, verified='true'):
    sources.append_row(tsv, {'url': 'https://p{}.example/{}'.format(n, angle[:3]), 'kind': 'vendor_pricing',
                             'angle': angle, 'via': 'direct', 'status': 'ok', 'verified': verified,
                             'quote': 'q{}'.format(n)})


def test_record_appends_one_json_line_beside_the_tsv(tmp_path):
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='route', role='retrieval', rung=1, model='haiku', angle='A',
                      tokens_in=10, tokens_out=5, cash=0.01, note='n')
    components.record(tsv, component='jev')
    path = tmp_path / 'run.components.jsonl'
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert list(first) == list(components.FIELDS)
    assert first['rung'] == 1 and first['model'] == 'haiku' and first['cash'] == 0.01
    assert first['ts'].endswith('+00:00')
    second = json.loads(lines[1])
    assert second['rung'] is None and second['tokens_in'] == 0 and second['cash'] == 0.0 and second['note'] == ''


def test_record_refuses_unknown_fields_and_a_missing_component(tmp_path):
    with pytest.raises(TypeError):
        components.record(tsv_in(tmp_path), component='x', colour='red')
    with pytest.raises(TypeError):
        components.record(tsv_in(tmp_path), role='x')


def test_record_accepts_a_run_folder(tmp_path):
    (tmp_path / 'Topic_20261020.tsv').write_text('url\n')
    components.record(str(tmp_path), component='fetch')
    assert (tmp_path / 'Topic_20261020.components.jsonl').exists()


def test_try_record_warns_instead_of_raising(tmp_path, capsys):
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    assert components.try_record(str(blocker / 'run.tsv'), component='x') is None
    assert 'warning' in capsys.readouterr().err


def test_add_cli_records_a_subagent(tmp_path, capsys):
    tsv = tsv_in(tmp_path)
    code = components.main(['add', '--tsv', tsv, '--component', 'subagent', '--rung', '1', '--model', 'haiku',
                            '--angle', 'A', '--tokens-in', '1200', '--tokens-out', '300', '--cash', '0.02'])
    assert code == 0
    (event,) = components.read(tsv)
    assert (event['component'], event['rung'], event['model'], event['angle']) == ('subagent', 1, 'haiku', 'A')
    assert (event['tokens_in'], event['tokens_out'], event['cash']) == (1200, 300, 0.02)
    assert json.loads(capsys.readouterr().out)['component'] == 'subagent'


def test_the_cli_runs_as_a_process(tmp_path):
    tsv = tsv_in(tmp_path)
    run = lambda *a: subprocess.run([sys.executable, SCRIPT, *a], capture_output=True, text=True)   # noqa: E731
    assert run('add', '--tsv', tsv, '--component', 'subagent', '--rung', '2', '--angle', 'A',
               '--cash', '0.5').returncode == 0
    summary = json.loads(run('summary', '--tsv', tsv).stdout)
    assert summary['components']['subagent']['calls'] == 1
    assert run('line', '--tsv', tsv).stdout.startswith('routing:')
    assert run('add', '--tsv', tsv).returncode == 2        # argparse: --component is required


def test_summary_totals_per_component(tmp_path):
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='subagent', rung=1, model='haiku', angle='A', tokens_in=100,
                      tokens_out=50, cash=0.25)
    components.record(tsv, component='subagent', rung=2, model='sonnet', angle='B', tokens_in=10,
                      tokens_out=5, cash=0.75)
    components.record(tsv, component='jev')
    out = components.summary(tsv)
    assert out['components']['subagent'] == {'calls': 2, 'cash': 1.0, 'tokens_in': 110, 'tokens_out': 55,
                                             'tokens': 165}
    assert out['components']['jev']['calls'] == 1 and out['components']['jev']['cash'] == 0.0
    assert out['cash'] == 1.0


def build_run(tmp_path):
    """Three angles. A routed to rung 1 and stayed. B routed to 1, was weak, and was
    re-run on 2. C routed to 2 and stayed."""
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='route', rung=1, model='haiku', angle='A')
    components.record(tsv, component='subagent', rung=1, model='haiku', angle='A', cash=0.10)
    components.record(tsv, component='route', rung=1, model='haiku', angle='B')
    components.record(tsv, component='subagent', rung=1, model='haiku', angle='B', cash=0.10)
    components.record(tsv, component='escalate', rung=2, model='sonnet', angle='B', note='escalated from 1')
    components.record(tsv, component='subagent', rung=2, model='sonnet', angle='B', cash=0.40)
    components.record(tsv, component='escalate', rung=2, model='sonnet', angle='B', note='accepted')
    components.record(tsv, component='route', rung=2, model='sonnet', angle='C')
    components.record(tsv, component='subagent', rung=2, model='sonnet', angle='C', cash=0.40)
    for n in range(2):
        finding(tsv, 'A', n)
    finding(tsv, 'A', 9, verified='false')
    for n in range(3):
        finding(tsv, 'B', n)
    finding(tsv, 'B', 8, verified='')
    finding(tsv, 'C', 0)
    finding(tsv, 'elsewhere', 0)      # an angle nothing routed: counted, not attributed
    return tsv


def test_findings_are_credited_to_the_rung_the_angle_ended_on(tmp_path):
    out = components.summary(build_run(tmp_path))
    routing = out['routing']
    assert routing['angles'] == 3 and routing['escalated_angles'] == 1
    rung1, rung2 = routing['by_rung']['1'], routing['by_rung']['2']
    assert (rung1['angles'], rung1['checked_findings']) == (1, 2)         # A only: B moved up
    assert (rung2['angles'], rung2['checked_findings']) == (2, 4)         # B (3) and C (1)
    assert routing['unattributed_checked_findings'] == 1
    assert out['checked_findings'] == 7
    assert rung1['name'] == 'haiku' and rung2['name'] == 'sonnet'


def test_cash_and_yield_per_cash(tmp_path):
    out = components.summary(build_run(tmp_path))
    routing = out['routing']['by_rung']
    assert routing['1']['cash'] == pytest.approx(0.20)
    assert routing['2']['cash'] == pytest.approx(0.80)
    assert routing['1']['checked_per_cash'] == pytest.approx(10.0)       # 2 / 0.20
    assert routing['2']['checked_per_cash'] == pytest.approx(5.0)        # 4 / 0.80
    assert out['cash'] == pytest.approx(1.0)
    assert out['checked_per_cash'] == pytest.approx(7.0)


def test_no_yield_per_cash_when_nothing_was_spent(tmp_path):
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='route', rung=1, model='haiku', angle='A')
    finding(tsv, 'A', 1)
    out = components.summary(tsv)
    assert out['routing']['by_rung']['1']['checked_per_cash'] is None
    assert out['checked_per_cash'] is None


def test_an_angle_escalated_twice_ends_on_the_last_rung(tmp_path):
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='route', rung=1, model='haiku', angle='A')
    components.record(tsv, component='escalate', rung=2, model='sonnet', angle='A', note='escalated from 1')
    components.record(tsv, component='escalate', rung=3, model='opus', angle='A', note='escalated from 2')
    finding(tsv, 'A', 1)
    out = components.summary(tsv)
    assert list(out['routing']['by_rung']) == ['3']
    assert out['routing']['by_rung']['3']['checked_findings'] == 1


def test_an_angle_with_only_a_subagent_event_falls_back_to_that_rung(tmp_path):
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='subagent', rung=2, model='sonnet', angle='A')
    finding(tsv, 'A', 1)
    assert components.summary(tsv)['routing']['by_rung']['2']['checked_findings'] == 1


def test_the_line_arithmetic(tmp_path):
    tsv = tsv_in(tmp_path)
    angle = 0

    def route(rung, model, escalate_to=None):
        nonlocal angle
        angle += 1
        name = 'angle {}'.format(angle)
        components.record(tsv, component='route', rung=rung, model=model, angle=name)
        if escalate_to:
            components.record(tsv, component='escalate', rung=escalate_to[0], model=escalate_to[1], angle=name,
                              note='escalated from {}'.format(rung))
        return name

    names = [route(1, 'haiku') for _ in range(12)]            # stay on Haiku
    names += [route(1, 'haiku', (2, 'sonnet')) for _ in range(2)]   # climb to Sonnet
    names += [route(2, 'sonnet') for _ in range(4)]           # start on Sonnet
    names += [route(3, 'opus')]                               # start on Opus
    for i in range(31):
        finding(tsv, names[i % len(names)], i)
    components.record(tsv, component='subagent', rung=1, model='haiku', angle=names[0], cash=0.84)
    data = components.summary(tsv)
    routing = data['routing']
    assert routing['angles'] == 19
    assert [s['angles'] for s in routing['by_rung'].values()] == [12, 6, 1]
    assert sum(s['angles'] for s in routing['by_rung'].values()) == routing['angles']
    assert routing['escalated_angles'] == 2
    assert data['checked_findings'] == 31
    assert components.line(data) == 'routing: 12 Haiku, 6 Sonnet, 1 Opus, 2 escalated - 31 checked findings, $0.84'


def test_the_line_omits_cash_and_escalations_when_there_are_none(tmp_path):
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='route', rung=1, model='haiku', angle='A')
    finding(tsv, 'A', 1)
    assert components.line(components.summary(tsv)) == 'routing: 1 Haiku - 1 checked findings'


def test_the_line_with_nothing_routed(tmp_path):
    assert components.line(components.summary(tsv_in(tmp_path))) == 'routing: no routed tasks recorded'


def test_spent_and_escalation_count(tmp_path):
    tsv = build_run(tmp_path)
    cash, tokens = components.spent(tsv)
    assert cash == pytest.approx(1.0) and tokens == 0
    assert components.escalation_count(tsv, 'B') == 1
    assert components.escalation_count(tsv, 'A') == 0
    assert components.spent(tsv_in(tmp_path, 'none')) == (0, 0)


def test_unreadable_lines_are_skipped(tmp_path):
    tsv = tsv_in(tmp_path)
    components.record(tsv, component='route', rung=1, angle='A')
    with open(components.path_for(tsv), 'a') as handle:
        handle.write('not json\n[1, 2]\n')
    assert len(components.read(tsv)) == 1

"""The ladder wired into the skill: the receipt, the gate's one warning, and the docs that point at the scripts."""

import ast
import json
import os
import re
import shutil
import sys

import pytest

import check
import components
import finish
import localrun
import providers
from conftest import SKILL_ROOT, fixture
from helpers_ladder import no_real_jev  # noqa: F401 - autouse

REPO_ROOT = os.path.dirname(os.path.dirname(SKILL_ROOT))
NEW_SCRIPTS = ('providers', 'localrun')
LADDER_SCRIPTS = ('route', 'escalate', 'localrun', 'components', 'config', 'providers')


def read(*parts):
    with open(os.path.join(REPO_ROOT, *parts), encoding='utf-8') as handle:
        return handle.read()


# ---------------------------------------------------------------------------
# finish.py prints the routing line
# ---------------------------------------------------------------------------


@pytest.fixture
def run_dir(tmp_path):
    folder = tmp_path / 'research' / 'Topic_Research_20260812'
    folder.mkdir(parents=True)
    report = folder / 'Topic_Research_20260812.md'
    shutil.copy(fixture('valid_report.md'), report)
    shutil.copy(fixture('valid_report.tsv'), folder / 'Topic_Research_20260812.tsv')
    return str(report), str(folder / 'Topic_Research_20260812.tsv')


def finish_with(monkeypatch, capsys, report, *extra):
    monkeypatch.setattr(sys, 'argv', ['finish', '--report', report, '--level', 'deep'] + list(extra))
    with pytest.raises(SystemExit) as exit_info:
        finish.main()
    return exit_info.value.code, capsys.readouterr().out


def record_routing(tsv):
    components.record(tsv, component='route', role='retrieval', rung=1, model='haiku', angle='a', note='x')
    components.record(tsv, component='subagent', rung=1, model='haiku', angle='a', cash=0.02)


def test_finish_prints_the_routing_line_when_a_components_file_exists(run_dir, monkeypatch, capsys):
    report, tsv = run_dir
    record_routing(tsv)
    code, out = finish_with(monkeypatch, capsys, report)
    assert code == 0
    assert 'receipt - add this line to it, or under it: routing: 1 Haiku' in out
    assert out.index('fetch log:') < out.index('routing: 1 Haiku') < out.index('PASS')


def test_finish_json_carries_the_line_only_when_there_is_one(run_dir, monkeypatch, capsys):
    report, tsv = run_dir
    _, out = finish_with(monkeypatch, capsys, report, '--json')
    assert 'routing' not in json.loads(out)
    record_routing(tsv)
    _, out = finish_with(monkeypatch, capsys, report, '--json')
    assert json.loads(out)['routing'].startswith('routing: 1 Haiku')


def test_finish_prints_nothing_extra_without_a_components_file(run_dir, monkeypatch, capsys):
    report, _ = run_dir
    code, out = finish_with(monkeypatch, capsys, report)
    assert code == 0 and 'routing' not in out and 'receipt -' not in out


def test_a_broken_components_record_never_changes_the_verdict(run_dir, monkeypatch, capsys):
    report, tsv = run_dir
    record_routing(tsv)

    def explode(run):
        raise ValueError('unreadable')

    monkeypatch.setattr(components, 'summary', explode)
    code, out = finish_with(monkeypatch, capsys, report)
    assert code == 0 and 'PASS' in out and 'receipt - add this line' not in out


def test_a_failing_run_is_still_not_filed_with_a_components_file(tmp_path, monkeypatch, capsys):
    folder = tmp_path / 'research' / 'Bad_Research_20260812'
    folder.mkdir(parents=True)
    report = folder / 'Bad_Research_20260812.md'
    shutil.copy(fixture('invalid_report.md'), report)
    components.record(str(folder / 'Bad_Research_20260812.tsv'), component='route', rung=1, model='haiku', angle='a')
    code, out = finish_with(monkeypatch, capsys, str(report), '--topic', 't', '--one-liner', 'o')
    assert code == 1 and 'index: not filed' in out


# ---------------------------------------------------------------------------
# check.py warns, never errors
# ---------------------------------------------------------------------------

ROUTING = 'routing: 1 Haiku - 4 checked findings'


@pytest.fixture
def checked(tmp_path):
    """check.run on a copy of the valid report, with the receipt line changed as asked."""
    def run(level='standard', receipt=None, under=None, components_file=True):
        body = read_fixture('valid_report.md')
        line = re.search(r'^\*deep[^\n]*\*$', body, re.M).group(0)
        if receipt is not None:
            body = body.replace(line, receipt)
        if under is not None:
            body = body.replace(receipt or line, (receipt or line) + '\n\n' + under, 1)
        folder = tmp_path / ('r' + str(len(list(tmp_path.iterdir()))))
        folder.mkdir()
        report = folder / 'r.md'
        report.write_text(body, encoding='utf-8')
        shutil.copy(fixture('valid_report.tsv'), folder / 'r.tsv')
        if components_file:
            components.record(str(folder / 'r.tsv'), component='route', rung=1, model='haiku', angle='a')
        problems, _ = check.run(str(report), str(folder / 'r.tsv'), 'report', level)
        return problems
    return run


def read_fixture(name):
    with open(fixture(name), encoding='utf-8') as handle:
        return handle.read()


def routing_warnings(problems):
    return [w for w in problems.warnings if 'routing summary' in w]


@pytest.mark.parametrize('level', ['standard', 'deep'])
def test_a_components_file_and_no_routing_in_the_receipt_is_a_warning(checked, level):
    problems = checked(level)
    assert len(routing_warnings(problems)) == 1
    assert not [e for e in problems.errors if 'routing' in e]


def test_never_at_quick(checked):
    assert routing_warnings(checked('quick')) == []


def test_never_when_there_is_no_components_file(checked):
    assert routing_warnings(checked(components_file=False)) == []


def test_the_routing_line_in_the_receipt_or_under_it_clears_it(checked):
    assert routing_warnings(checked(receipt='*deep · 4 angles · 6 sources (2 via Bright Data) · ' + ROUTING + '*')) == []
    base = read_fixture('valid_report.md')
    receipt = re.search(r'^\*deep[^\n]*\*$', base, re.M).group(0)
    assert routing_warnings(checked(receipt=receipt, under=ROUTING)) == []


def test_the_core_receipt_checks_are_unchanged_by_it(checked):
    # a receipt that disagrees with the log still warns, whatever the routing says
    problems = checked(receipt='*deep · 4 angles · 99 sources (99 opened) · ' + ROUTING + '*')
    assert any('receipt says 99 opened' in w for w in problems.warnings)
    assert routing_warnings(problems) == []


def test_the_fixtures_without_a_components_file_are_untouched(tmp_path):
    for name in ('valid_report', 'valid_brief'):
        problems, _ = check.run(fixture(name + '.md'), fixture(name + '.tsv'),
                                'report' if name == 'valid_report' else 'brief', 'deep')
        assert routing_warnings(problems) == [] and problems.errors == []


# ---------------------------------------------------------------------------
# The docs point at the scripts, once
# ---------------------------------------------------------------------------


def test_skill_md_routes_through_the_scripts_and_the_old_bullet_is_gone():
    skill = read('skills', 'legwork', 'SKILL.md')
    assert 'Choose the model by the shape of the angle' not in skill
    bullet = skill[skill.index('- **Route each angle'):skill.index('- **Log what comes back')]
    for needle in ('route.py', 'components.py add', 'localrun.py', 'escalate.py', 'ladder.md', 'built-in ladder'):
        assert needle in bullet, needle
    assert 'claude' in bullet and 'openai' in bullet
    assert len(bullet.splitlines()) <= 12


def test_skill_md_lists_every_ladder_script_in_its_table():
    skill = read('skills', 'legwork', 'SKILL.md')
    table = skill[skill.index('## Scripts'):]
    for name in LADDER_SCRIPTS:
        assert name + '.py' in table, name


def test_the_model_rule_is_stated_once():
    brief_doc = read('skills', 'legwork', 'reference', 'subagent-brief.md')
    section = brief_doc[brief_doc.index('## Which model'):brief_doc.index('## The brief')]
    assert 'route.py' in section and len(section.split()) < 40
    assert 'orchestrator' not in section and 'cheap' not in section
    assert 'cheap model' not in read('skills', 'legwork', 'SKILL.md')


def test_agents_md_lists_the_scripts_and_states_the_trust_convention():
    agents = read('AGENTS.md')
    for name in LADDER_SCRIPTS:
        assert name + '.py' in agents, name
    assert 'legwork.toml' in agents and 'trusted-configs' in agents
    assert 'cannot be configured' in agents


def test_readme_has_the_section_and_points_at_the_reference():
    readme = read('README.md')
    section = readme[readme.index('## Routing and local models'):]
    section = section[:section.index('\n## ', 5)]
    assert 'reference/ladder.md' in section and 'local_only' in section


def test_design_notes_say_why():
    notes = read('docs', 'design-notes.md')
    section = ' '.join(notes[notes.index('## Routing is decided by a script'):].split())
    for needle in ('one aggregator', 'escalate.py', 'cannot choose how much checking', 'cloned repository'):
        assert needle in section, needle


def test_ladder_doc_covers_the_runner_the_plugins_and_the_trust_file():
    ladder = read('skills', 'legwork', 'reference', 'ladder.md')
    for needle in ('localrun.py', 'providers.py', 'trusted-configs', 'config.py trust', 'timeout', 'local = true'):
        assert needle in ladder, needle
    assert 'no script runs a provider yet' not in ladder


def test_the_eval_case_checks_the_host_runs_the_scripts():
    suite = json.loads(read('evals', 'evals.json'))
    [case] = [c for c in suite['evals'] if c['name'] == 'route-each-angle-and-escalate-a-weak-round']
    text = ' '.join(case['expectations'])
    assert 'route.py' in text and 'escalate.py' in text and 'components.py' in text


# ---------------------------------------------------------------------------
# House rules for the new files
# ---------------------------------------------------------------------------

NEW_FILES = [os.path.join('skills', 'legwork', 'scripts', n + '.py') for n in NEW_SCRIPTS] + [
    os.path.join('skills', 'legwork', 'tests', n) for n in ('test_providers.py', 'test_localrun.py',
                                                              'test_routing_wiring.py')]
EDITED_DOCS = ['AGENTS.md', 'README.md', os.path.join('docs', 'design-notes.md'),
               os.path.join('skills', 'legwork', 'SKILL.md'), os.path.join('skills', 'legwork', 'reference', 'ladder.md'),
               os.path.join('skills', 'legwork', 'reference', 'subagent-brief.md'),
               os.path.join('evals', 'README.md'), os.path.join('evals', 'evals.json')]


@pytest.mark.parametrize('path', NEW_FILES + EDITED_DOCS)
def test_plain_hyphens_and_no_absolute_home_paths(path):
    text = read(path)
    assert '\u2014' not in text and '\u2013' not in text, 'em or en dash in ' + path
    assert '/' + 'home' + '/' not in text, 'absolute home path in ' + path


@pytest.mark.parametrize('name', NEW_SCRIPTS)
def test_new_scripts_keep_the_python_39_floor(name):
    tree = ast.parse(read('skills', 'legwork', 'scripts', name + '.py'))
    assert any(isinstance(n, ast.ImportFrom) and n.module == '__future__' for n in tree.body)


@pytest.mark.skipif(not hasattr(sys, 'stdlib_module_names'), reason='needs Python 3.10 for the module list')
@pytest.mark.parametrize('name', NEW_SCRIPTS)
def test_new_scripts_import_only_the_standard_library_and_each_other(name):
    local = {f[:-3] for f in os.listdir(os.path.join(SKILL_ROOT, 'scripts')) if f.endswith('.py')}
    for node in ast.walk(ast.parse(read('skills', 'legwork', 'scripts', name + '.py'))):
        modules = []
        if isinstance(node, ast.Import):
            modules = [a.name.split('.')[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules = [node.module.split('.')[0]]
        for module in modules:
            assert module in sys.stdlib_module_names or module in local, module


def test_the_protocol_names_exactly_the_tools_the_runner_has():
    for tool in localrun.TOOLS:
        assert '"tool": "{}"'.format(tool) in localrun.PROTOCOL
    assert providers.PLACEHOLDER == {'search': '{query}', 'fetch': '{url}'}

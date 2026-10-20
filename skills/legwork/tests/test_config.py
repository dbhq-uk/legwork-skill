"""config: discovery, fail-closed validation, profiles, and what `show` prints."""

import json
import os
import subprocess
import sys

import pytest

import config as configmod
import toml_lite
from config import ConfigError
from helpers_ladder import EXAMPLE, cfg_of, no_real_jev  # noqa: F401 - autouse

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts', 'config.py')

LOCAL = '''
[[rungs]]
number = 0
kind = "openai"
model = "m"
endpoint = "http://127.0.0.1:8000/v1"
'''


def example():
    with open(EXAMPLE, encoding='utf-8') as handle:
        return handle.read()


def bad(text, fragment):
    with pytest.raises(ConfigError) as caught:
        cfg_of(text)
    assert fragment in str(caught.value), str(caught.value)


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

def test_the_built_in_default_is_rungs_one_to_three_with_rules_and_no_budget():
    cfg = configmod.load(start_dir='/nonexistent-legwork-dir')
    assert cfg.source == 'built-in'
    assert cfg.profile == 'default'
    assert [(r.number, r.name, r.kind) for r in cfg.rungs] == [(1, 'haiku', 'claude'), (2, 'sonnet', 'claude'),
                                                               (3, 'opus', 'claude')]
    assert cfg.roles == {'framing': 'rung:3', 'retrieval': 'ladder', 'challenge': 'rung:3',
                         'synthesis': 'rung:3'}
    assert dict(cfg.routing) == {'list_start': 2, 'primary_start': 2, 'comparison_start': 2,
                                 'narrow_start': 'lowest', 'unsure_probability': 0.6, 'deep_floor_bonus': 1}
    assert dict(cfg.escalation) == {'min_checked_quotes': 2, 'min_entities': 3, 'weak_below': 0.4,
                                    'max_escalations_per_angle': 1}
    assert cfg.routing.list_start == 2 and cfg.routing['list_start'] == 2
    assert cfg.budget.max_tokens is None and cfg.budget.max_cash is None
    assert cfg.providers == []
    assert cfg.jev_allowed is True and cfg.network_search_allowed is True
    assert cfg.lowest == 1 and cfg.top == 3


def test_the_example_loads():
    cfg = configmod.load(EXAMPLE)
    assert cfg.source == EXAMPLE
    assert cfg.numbers() == [0, 1, 2, 3]
    local = cfg.rung(0)
    assert local.local is True and local.kind == 'openai' and local.max_concurrency == 2
    assert local.api_key_env == 'LOCAL_MODEL_API_KEY'
    assert cfg.budget.max_tokens == 2000000 and cfg.budget.max_cash == 5.0
    assert [p.name for p in cfg.providers] == ['registry-lookup']
    assert cfg.resolve_role('retrieval') is None
    assert cfg.resolve_role('challenge').name == 'sonnet'


def test_the_same_config_comes_out_of_tomllib_and_the_fallback(monkeypatch):
    first = configmod.load(EXAMPLE).to_dict()
    monkeypatch.setattr(toml_lite, 'tomllib', None)
    assert configmod.load(EXAMPLE).to_dict() == first


def test_a_file_with_only_a_local_rung_keeps_the_built_in_hosted_rungs():
    cfg = cfg_of(LOCAL)
    assert cfg.numbers() == [0, 1, 2, 3]
    assert cfg.rung(0).name == 'local' and cfg.rung(0).local is True


def test_defining_a_hosted_rung_replaces_the_built_in_ladder():
    cfg = cfg_of('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "haiku"\n'
                 '[[rungs]]\nnumber = 2\nkind = "claude"\nmodel = "sonnet"\n')
    assert cfg.numbers() == [1, 2]


# ---------------------------------------------------------------------------
# Fail-closed validation
# ---------------------------------------------------------------------------

REJECTED = [
    ('mystery = 1', 'mystery'),
    ('[routing]\nlist_strat = 2', 'routing.list_strat'),
    ('[escalation]\nbogus = 1', 'escalation.bogus'),
    ('[budget]\nmax_dollars = 1', 'budget.max_dollars'),
    ('[roles]\nplanning = "ladder"', 'roles.planning'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "m"\ncolour = "red"', 'rungs[0].colour'),
    ('[[rungs]]\nnumber = 1\nkind = "gemini"\nmodel = "m"', 'rungs[0].kind'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\n[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "b"',
     'duplicate rung number 1'),
    ('[[rungs]]\nnumber = 1\nname = "x"\nkind = "claude"\nmodel = "a"\n'
     '[[rungs]]\nnumber = 2\nname = "x"\nkind = "claude"\nmodel = "b"', 'duplicate rung name'),
    ('[[rungs]]\nnumber = 2\nkind = "claude"\nmodel = "a"\n[[rungs]]\nnumber = 3\nkind = "claude"\nmodel = "b"',
     'without gaps'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\n[[rungs]]\nnumber = 3\nkind = "claude"\nmodel = "b"',
     'without gaps'),
    ('[[rungs]]\nnumber = -1\nkind = "claude"\nmodel = "a"', 'rungs[0].number'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nprice_in = -1', 'rungs[0].price_in'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nprice_out = -0.5', 'rungs[0].price_out'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nprice_in = "1"', 'rungs[0].price_in'),
    ('[[rungs]]\nkind = "claude"\nmodel = "a"', 'rungs[0].number: required'),
    ('[[rungs]]\nnumber = 1\nmodel = "a"', 'rungs[0].kind: required'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"', 'rungs[0].model: required'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nmax_concurrency = 0', 'max_concurrency'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nname = "ladder"', 'rungs[0].name'),
    ('[[rungs]]\nnumber = true\nkind = "claude"\nmodel = "a"', 'rungs[0].number'),
    ('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"', 'rungs[0].endpoint: required'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nendpoint = "http://127.0.0.1:1/v1"',
     'endpoint and api_key_env'),
    ('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nlocal = true', 'rungs[0].local'),
    ('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "ftp://127.0.0.1/v1"', 'endpoint'),
    ('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://user:pw@127.0.0.1/v1"',
     'endpoint'),
    ('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1?x=1"', 'endpoint'),
    ('[[rungs]]\nnumber = 0\nkind = "claude"\nmodel = "a"', 'rung 0 is the local rung'),
    ('[[rungs]]\nnumber = 0\nkind = "openai"\nmodel = "a"\nendpoint = "https://api.example.com/v1"',
     'rung 0 is the local rung'),
    ('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1"\n'
     'api_key_env = "lowercase_name"', 'rungs[0].api_key_env'),
    ('[roles]\nretrieval = "rung:9"', 'roles.retrieval: rung 9 does not exist'),
    ('[roles]\nsynthesis = "nosuchrung"', 'roles.synthesis'),
    ('[roles]\nframing = 3', 'roles.framing'),
    ('profile = "nosuchprofile"', 'unknown profile'),
    ('profile = 1', 'profile'),
    ('[routing]\nunsure_probability = 1.5', 'routing.unsure_probability'),
    ('[routing]\nlist_start = -1', 'routing.list_start'),
    ('[routing]\nnarrow_start = "highest"', 'routing.narrow_start'),
    ('[routing]\ndeep_floor_bonus = 1.5', 'routing.deep_floor_bonus'),
    ('[escalation]\nweak_below = 2', 'escalation.weak_below'),
    ('[escalation]\nmin_entities = "3"', 'escalation.min_entities'),
    ('[budget]\nmax_cash = 0', 'budget.max_cash'),
    ('[budget]\nmax_cash = -3', 'budget.max_cash'),
    ('[budget]\nmax_tokens = 0', 'budget.max_tokens'),
    ('[budget]\nmax_tokens = 1.5', 'budget.max_tokens'),
    ('[profiles.cheap]\njev = false', 'built-in profile cannot be redefined'),
    ('[profiles.mine]\nextends = "nosuch"', 'profiles.mine.extends'),
    ('[profiles.mine]\nspeed = 1', 'profiles.mine.speed'),
    ('[profiles.mine]\njev = "yes"', 'profiles.mine.jev'),
    ('[profiles.mine]\nlocal_only = true\njev = true', 'cannot be on while local_only is on'),
    ('[profiles.mine]\nlocal_only = true\nnetwork_search = true', 'cannot be on while local_only is on'),
    ('providers = 1', 'providers'),
    ('[providers]\nother = 1', 'providers.other'),
    ('[[providers.plugin]]\nname = "a"\nkind = "search"', 'providers.plugin[0].command: required'),
    ('[[providers.plugin]]\nname = "a"\nkind = "search"\ncommand = []', 'command'),
    ('[[providers.plugin]]\nname = "a"\nkind = "search"\ncommand = "x"\nlocal = "yes"', 'local'),
    ('[[providers.plugin]]\nname = "a"\nkind = "search"\ncommand = "x"\n'
     '[[providers.plugin]]\nname = "a"\nkind = "search"\ncommand = "y"', 'duplicate provider name'),
    ('[[providers.plugin]]\nname = "a"\nkind = "search"\ncommand = "x"\nflavour = 1', 'flavour'),
]


@pytest.mark.parametrize('text,fragment', REJECTED, ids=[f for _, f in REJECTED])
def test_invalid_config_fails_closed_and_names_the_key(text, fragment):
    bad(text, fragment)


@pytest.mark.parametrize('text', [
    'api_key = "sk-abc"',
    '[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1"\napi_key = "sk-abc"',
    '[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1"\napiKey = "x"',
    '[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1"\ntoken = "x"',
    '[routing]\nsecret = "x"',
    '[budget]\npassword = "x"',
    '[[providers.plugin]]\nname = "a"\nkind = "k"\ncommand = "x"\napi-key = "x"',
    '[profiles.mine]\nbearer = "x"',
    '[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1"\nkey = "x"',
    '[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1"\nclient_secret = "x"',
], ids=lambda t: t.split('\n')[-1])
def test_a_credential_in_the_file_is_refused(text):
    bad(text, 'must never be written in the config')


def test_a_key_value_in_api_key_env_is_refused():
    bad('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "a"\nendpoint = "http://127.0.0.1/v1"\n'
        'api_key_env = "sk-1234567890abcdef"', 'NAME of an environment variable')


def test_budget_and_threshold_key_names_are_not_mistaken_for_secrets():
    cfg = cfg_of('[budget]\nmax_tokens = 5\n[escalation]\nmin_checked_quotes = 1\n')
    assert cfg.budget.max_tokens == 5 and cfg.escalation.min_checked_quotes == 1


CORE_ATTEMPTS = [
    '[core]\nsource_log = true',
    '[core]',
    'source_log = true',
    'source_log = false',
    'quote_check = false',
    'quote_check = "off"',
    'independence = false',
    'independence = 0',
    'gate = false',
    'gate = "warn"',
    'receipt = false',
    'receipt = ""',
    'skip_gate = true',
    'skip_quote_check = false',
    'disable_independence = true',
    'disable_receipt = 1',
    'no_gate = true',
    'no_quote_check = true',
    'skip_anything = true',
    'sourceLog = false',
    'quoteCheck = false',
    '[routing]\nskip_gate = true',
    '[routing]\nindependence = false',
    '[escalation]\nquote_check = false',
    '[budget]\ngate = false',
    '[roles]\nreceipt = "ladder"',
    '[profiles.mine]\ndisable_gate = true',
    '[profiles.mine]\nsource_log = true',
    '[profiles.gate]\njev = false',
    '[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\nskip_quote_check = true',
    '[[providers.plugin]]\nname = "a"\nkind = "k"\ncommand = "x"\ndisable_independence = true',
]


@pytest.mark.parametrize('text', CORE_ATTEMPTS, ids=lambda t: t.replace('\n', ' | '))
def test_the_core_checks_cannot_be_configured_under_any_spelling(text):
    with pytest.raises(ConfigError) as caught:
        cfg_of(text)
    assert 'core checks' in str(caught.value) and 'cannot be configured' in str(caught.value)


def test_the_core_check_error_names_the_key():
    bad('[routing]\nskip_gate = true', 'routing.skip_gate')


def test_a_config_file_that_tries_to_switch_off_a_check_exits_2(tmp_path):
    path = tmp_path / 'legwork.toml'
    path.write_text('[core]\nquote_check = false\n')
    result = subprocess.run([sys.executable, SCRIPT, 'check', '--config', str(path)],
                            capture_output=True, text=True, env=dict(os.environ, HOME=str(tmp_path)))
    assert result.returncode == 2
    assert 'cannot be configured' in result.stderr


def test_a_syntax_error_is_a_config_error_with_the_line(tmp_path):
    path = tmp_path / 'legwork.toml'
    path.write_text('profile = "default"\nthis is not toml\n')
    with pytest.raises(ConfigError) as caught:
        configmod.load(str(path))
    assert 'line 2' in str(caught.value) and str(path) in str(caught.value)


# ---------------------------------------------------------------------------
# show never prints a key
# ---------------------------------------------------------------------------

def test_show_names_the_environment_variable_and_never_prints_its_value(monkeypatch, capsys):
    monkeypatch.setenv('LOCAL_MODEL_API_KEY', 'super-secret-value-12345')
    assert configmod.main(['show', '--config', EXAMPLE]) == 0
    out = capsys.readouterr().out
    assert 'super-secret-value-12345' not in out
    shown = json.loads(out)
    local = shown['rungs'][0]
    assert local['api_key_env'] == 'LOCAL_MODEL_API_KEY' and local['api_key_present'] is True
    monkeypatch.delenv('LOCAL_MODEL_API_KEY')
    configmod.main(['show', '--config', EXAMPLE])
    assert json.loads(capsys.readouterr().out)['rungs'][0]['api_key_present'] is False


def test_show_and_check_exit_codes(tmp_path, capsys):
    assert configmod.main(['check', '--config', EXAMPLE]) == 0
    assert 'ok:' in capsys.readouterr().out
    broken = tmp_path / 'legwork.toml'
    broken.write_text('mystery = 1\n')
    assert configmod.main(['check', '--config', str(broken)]) == 2
    assert 'mystery' in capsys.readouterr().err
    assert configmod.main(['show', '--config', str(broken)]) == 2
    assert configmod.main(['check', '--config', str(tmp_path / 'missing.toml')]) == 2


def test_check_exits_2_as_a_process(tmp_path):
    broken = tmp_path / 'legwork.toml'
    broken.write_text('mystery = 1\n')
    env = dict(os.environ, HOME=str(tmp_path))
    assert subprocess.run([sys.executable, SCRIPT, 'check', '--config', str(broken)], env=env,
                          capture_output=True).returncode == 2
    assert subprocess.run([sys.executable, SCRIPT, 'check', '--config', EXAMPLE], env=env,
                          capture_output=True).returncode == 0


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

def test_local_only_keeps_local_rungs_and_switches_off_jev_and_network_search():
    text = example().replace('profile = "default"', 'profile = "local_only"')
    text = ''.join(l for l in text.splitlines(True) if not l.startswith(('framing', 'challenge', 'synthesis')))
    cfg = cfg_of(text)
    assert cfg.profile == 'local_only'
    assert cfg.numbers() == [0]
    assert cfg.excluded_rungs == [1, 2, 3]
    assert cfg.jev_allowed is False
    assert cfg.network_search_allowed is False
    assert all(r.local for r in cfg.rungs)
    assert cfg.roles['framing'] == 'rung:0' and cfg.roles['synthesis'] == 'rung:0'
    assert cfg.top == 0


def test_local_only_drops_providers_that_are_not_local():
    cfg = cfg_of('profile = "local_only"\n' + LOCAL +
                 '[[providers.plugin]]\nname = "far"\nkind = "search"\ncommand = "x"\n'
                 '[[providers.plugin]]\nname = "near"\nkind = "search"\ncommand = "x"\nlocal = true\n')
    assert [p.name for p in cfg.providers] == ['near']


def test_local_only_without_a_local_rung_is_an_error():
    bad('profile = "local_only"', 'needs at least one local rung')


def test_local_only_refuses_a_role_on_a_hosted_rung():
    bad('profile = "local_only"\n[roles]\nsynthesis = "rung:2"\n' + LOCAL, 'excludes')
    bad('profile = "local_only"\n[roles]\nsynthesis = "opus"\n' + LOCAL, 'excludes')


def test_local_only_excludes_an_endpoint_that_is_not_on_a_private_network():
    cfg = cfg_of('profile = "local_only"\n' + LOCAL +
                 '[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "x"\nendpoint = "https://api.example.com/v1"\n')
    assert cfg.numbers() == [0]


@pytest.mark.parametrize('host,private', [
    ('127.0.0.1', True), ('localhost', True), ('[::1]', True), ('10.1.2.3', True), ('192.168.0.9', True),
    ('172.16.5.5', True), ('169.254.1.1', True), ('100.100.1.5', True),
    ('8.8.8.8', False), ('api.example.com', False), ('gpu-box.lan', False), ('100.128.0.1', False),
])
def test_which_endpoints_count_as_local(host, private):
    cfg = cfg_of('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "x"\n'
                 'endpoint = "http://{}:8000/v1"\n'.format(host))
    assert cfg.rung(1).local is private


def test_a_hostname_is_local_only_when_the_file_says_so():
    cfg = cfg_of('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "x"\nendpoint = "http://gpu-box.lan/v1"\n'
                 'local = true\n')
    assert cfg.rung(1).local is True
    cfg = cfg_of('[[rungs]]\nnumber = 1\nkind = "openai"\nmodel = "x"\nendpoint = "http://127.0.0.1/v1"\n'
                 'local = false\n')
    assert cfg.rung(1).local is False


def test_cheap_starts_lower_and_stops_escalating_at_rung_two():
    cfg = cfg_of('profile = "cheap"')
    assert cfg.profile_knobs['start_offset'] == -1
    assert cfg.next_rung(1).number == 2
    assert cfg.next_rung(2) is None and cfg.next_rung(3) is None


def test_thorough_sets_a_floor_and_escalates_to_the_top():
    cfg = cfg_of('profile = "thorough"')
    assert cfg.profile_knobs['min_start'] == 2
    assert cfg.next_rung(2).number == 3 and cfg.next_rung(3) is None


def test_a_custom_profile_extends_a_built_in_one():
    cfg = cfg_of('profile = "frugal"\n[profiles.frugal]\nextends = "cheap"\njev = false\nmax_escalation_rung = 1\n')
    assert cfg.profile == 'frugal'
    assert cfg.profile_knobs['start_offset'] == -1
    assert cfg.jev_allowed is False and cfg.network_search_allowed is True
    assert cfg.next_rung(1) is None


def test_a_custom_local_only_profile_switches_off_jev_and_search():
    cfg = cfg_of('profile = "private"\n[profiles.private]\nlocal_only = true\n' + LOCAL)
    assert cfg.numbers() == [0] and cfg.jev_allowed is False and cfg.network_search_allowed is False


def test_a_profile_that_is_defined_but_unused_is_still_validated():
    bad('[profiles.mine]\nspeed = 1', 'profiles.mine.speed')


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def write(path, text='profile = "cheap"\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


def test_an_explicit_path_beats_the_environment_and_the_tree(tmp_path):
    (tmp_path / '.git').mkdir()
    write(tmp_path / 'legwork.toml', 'profile = "thorough"\n')
    env = {'LEGWORK_CONFIG': write(tmp_path / 'env.toml', 'profile = "default"\n')}
    explicit = write(tmp_path / 'explicit.toml', 'profile = "cheap"\n')
    assert configmod.load(explicit, str(tmp_path), env).profile == 'cheap'
    assert configmod.load(None, str(tmp_path), env).profile == 'default'
    assert configmod.load(None, str(tmp_path), {}).profile == 'thorough'


def test_a_missing_explicit_or_environment_path_is_an_error(tmp_path):
    with pytest.raises(ConfigError):
        configmod.load(str(tmp_path / 'nope.toml'), str(tmp_path), {})
    with pytest.raises(ConfigError):
        configmod.load(None, str(tmp_path), {'LEGWORK_CONFIG': str(tmp_path / 'nope.toml')})


def test_discovery_walks_up_to_the_git_root(tmp_path):
    (tmp_path / '.git').mkdir()
    write(tmp_path / 'legwork.toml')
    deep = tmp_path / 'a' / 'b'
    deep.mkdir(parents=True)
    cfg = configmod.load(None, str(deep), {})
    assert cfg.source == str(tmp_path / 'legwork.toml') and cfg.profile == 'cheap'


def test_the_nearest_file_wins(tmp_path):
    (tmp_path / '.git').mkdir()
    write(tmp_path / 'legwork.toml', 'profile = "cheap"\n')
    write(tmp_path / 'a' / 'legwork.toml', 'profile = "thorough"\n')
    assert configmod.load(None, str(tmp_path / 'a'), {}).profile == 'thorough'


def test_discovery_stops_at_the_git_root(tmp_path):
    write(tmp_path / 'legwork.toml')           # above the repository: must not be read
    repo = tmp_path / 'repo'
    (repo / '.git').mkdir(parents=True)
    (repo / 'src').mkdir()
    assert configmod.load(None, str(repo / 'src'), {}).source == 'built-in'


def test_a_git_file_marks_the_root_too(tmp_path):
    write(tmp_path / 'legwork.toml')
    repo = tmp_path / 'worktree'
    repo.mkdir()
    (repo / '.git').write_text('gitdir: elsewhere\n')
    assert configmod.load(None, str(repo), {}).source == 'built-in'


def test_outside_a_repository_only_the_start_directory_is_searched(tmp_path, monkeypatch):
    monkeypatch.setattr(configmod, '_git_root', lambda start: None)
    write(tmp_path / 'legwork.toml')
    child = tmp_path / 'child'
    child.mkdir()
    assert configmod.load(None, str(child), {}).source == 'built-in'
    assert configmod.load(None, str(tmp_path), {}).profile == 'cheap'


def test_a_broken_discovered_file_is_an_error_not_a_silent_default(tmp_path):
    (tmp_path / '.git').mkdir()
    write(tmp_path / 'legwork.toml', 'mystery = 1\n')
    with pytest.raises(ConfigError):
        configmod.load(None, str(tmp_path), {})


# ---------------------------------------------------------------------------
# Ladder helpers
# ---------------------------------------------------------------------------

def test_a_start_rung_the_ladder_lacks_rounds_up():
    cfg = cfg_of('[[rungs]]\nnumber = 1\nkind = "claude"\nmodel = "a"\n[[rungs]]\nnumber = 2\nkind = "claude"\nmodel = "b"\n')
    assert cfg.rungs[cfg.index_at_or_above(0)].number == 1
    assert cfg.rungs[cfg.index_at_or_above(2)].number == 2
    assert cfg.rungs[cfg.index_at_or_above(9)].number == 2


# ---------------------------------------------------------------------------
# reference/ladder.md is the one place the config is described
# ---------------------------------------------------------------------------

LADDER_DOC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'reference', 'ladder.md')


def test_the_documented_example_is_the_tested_example():
    with open(LADDER_DOC, encoding='utf-8') as handle:
        doc = handle.read()
    block = doc.split('```toml\n', 1)[1].split('\n```', 1)[0]
    assert block == example().rstrip('\n')


def test_the_doc_names_every_key_and_its_default():
    with open(LADDER_DOC, encoding='utf-8') as handle:
        doc = handle.read()
    for section, defaults in (('routing', configmod.ROUTING_DEFAULTS), ('escalation', configmod.ESCALATION_DEFAULTS)):
        for key, value in defaults.items():
            shown = '"lowest"' if value == 'lowest' else str(value)
            assert '| `{}.{}` | `{}` |'.format(section, key, shown) in doc, key
    for key in ('max_tokens', 'max_cash'):
        assert '`budget.{}`'.format(key) in doc
    for key in configmod.RUNG_KEYS + configmod.PROVIDER_KEYS + configmod.PROFILE_KEYS:
        assert '`{}`'.format(key) in doc, key
    for profile in configmod.BUILTIN_PROFILES:
        assert '| `{}` |'.format(profile) in doc, profile

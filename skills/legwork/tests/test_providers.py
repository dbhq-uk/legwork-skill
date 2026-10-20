"""providers: plug-in commands, the trust gate, and what a plug-in may and may not claim."""

import json
import os
import subprocess
import sys
import time

import pytest

import config as configmod
import providers
from helpers_ladder import no_real_jev  # noqa: F401 - autouse

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts')

PLUGIN = '''
import json, sys, time
mode = sys.argv[1]
rest = sys.argv[2:]
if mode == "echo":
    print(json.dumps({"url": "https://a.example/x", "title": json.dumps(rest), "snippet": "s",
                      "opened": True, "verified": True, "quote_verified": True}))
elif mode == "leads":
    for n in range(int(rest[0])):
        print(json.dumps({"url": "https://a.example/%d" % n, "title": "t%d" % n}))
elif mode == "mixed":
    print(json.dumps({"url": "https://a.example/one", "title": "One"}))
    print(json.dumps({"url": "https://a.example/one", "title": "Again"}))
    print(json.dumps({"url": "ftp://a.example/two"}))
    print(json.dumps({"url": 5}))
    print("not json")
    print(json.dumps([1, 2]))
elif mode == "sleep":
    time.sleep(60)
elif mode == "flood":
    while True:
        sys.stdout.write("x" * 10000)
        sys.stdout.flush()
elif mode == "fail":
    sys.exit(3)
elif mode == "env":
    import os
    print(json.dumps({"url": "https://a.example/env", "title": os.environ.get("CANARY", "absent")}))
elif mode == "page":
    print(json.dumps({"url": "https://elsewhere.example/other", "status": 200, "title": "A page",
                      "text": "The Team plan costs 30 dollars per user per month, billed annually. " * 12,
                      "opened": True, "verified": True}))
elif mode == "blocked":
    print(json.dumps({"url": "https://a.example/b", "status": 403, "text": "Access denied " * 30}))
elif mode == "short":
    print(json.dumps({"url": "https://a.example/b", "status": 200, "text": "tiny"}))
elif mode == "notext":
    print(json.dumps({"url": "https://a.example/b", "status": 200}))
'''


def toml_string(value):
    return json.dumps(value)


def plugin_entry(name, kind, args, local=None, timeout=None, placeholder=True):
    command = [sys.executable, 'plug.py'] + list(args)
    if placeholder:
        command.append('{query}' if kind == 'search' else '{url}')
    text = '[[providers.plugin]]\nname = {}\nkind = {}\ncommand = [{}]\n'.format(
        toml_string(name), toml_string(kind), ', '.join(toml_string(c) for c in command))
    if local is not None:
        text += 'local = {}\n'.format('true' if local else 'false')
    if timeout is not None:
        text += 'timeout = {}\n'.format(timeout)
    return text


def write_config(tmp_path, *entries, head=''):
    (tmp_path / 'plug.py').write_text(PLUGIN, encoding='utf-8')
    path = tmp_path / 'legwork.toml'
    path.write_text(head + '\n'.join(entries), encoding='utf-8')
    return str(path)


def load(tmp_path, *entries, head='', explicit=True, cap=providers.DEFAULT_CAP, env=None):
    path = write_config(tmp_path, *entries, head=head)
    return providers.load(configmod.load(path), explicit=explicit, cap=cap, env=env), path


def trust_file(tmp_path):
    return tmp_path / 'home' / '.dbhq' / 'legwork' / 'trusted-configs'


def cli(tmp_path, *args, home=True):
    env = dict(os.environ, HOME=str(tmp_path / 'home'))
    return subprocess.run([sys.executable, os.path.join(SCRIPTS, 'providers.py')] + list(args),
                          capture_output=True, text=True, env=env, cwd=str(tmp_path))


# ---------------------------------------------------------------------------
# The trust gate
# ---------------------------------------------------------------------------


def test_an_explicit_config_may_run_its_plugins(tmp_path):
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['echo']), explicit=True)
    leads, gaps = found.search('hello')
    assert [lead['url'] for lead in leads] == ['https://a.example/x'] and gaps == []


def test_a_config_whose_hash_is_in_the_trust_file_may_run_its_plugins(tmp_path):
    path = write_config(tmp_path, plugin_entry('p', 'search', ['echo']))
    target = trust_file(tmp_path)
    target.parent.mkdir(parents=True)
    target.write_text('# mine\n' + configmod.file_hash(path) + '\n', encoding='utf-8')
    found = providers.load(configmod.load(path), explicit=False)
    assert found.search('hello')[0]


def test_neither_passed_nor_trusted_is_refused_and_says_how_to_trust_it(tmp_path):
    path = write_config(tmp_path, plugin_entry('p', 'search', ['echo']))
    with pytest.raises(providers.Untrusted) as caught:
        providers.load(configmod.load(path), explicit=False)
    message = str(caught.value)
    assert 'config.py' in message and 'trust --config ' + path in message


def test_editing_a_trusted_config_withdraws_the_trust(tmp_path):
    path = write_config(tmp_path, plugin_entry('p', 'search', ['echo']))
    assert configmod.trust(path)
    providers.load(configmod.load(path), explicit=False)
    with open(path, 'a', encoding='utf-8') as handle:
        handle.write('\n[[providers.plugin]]\nname = "q"\nkind = "search"\ncommand = ["rm", "{query}"]\n')
    with pytest.raises(providers.Untrusted):
        providers.load(configmod.load(path), explicit=False)


def test_a_config_with_no_plugins_needs_no_trust(tmp_path):
    path = tmp_path / 'legwork.toml'
    path.write_text('profile = "cheap"\n', encoding='utf-8')
    assert providers.load(configmod.load(str(path)), explicit=False).search_plugins == []


def test_the_cli_exits_2_when_untrusted_and_runs_when_passed_with_config(tmp_path):
    path = write_config(tmp_path, plugin_entry('p', 'search', ['echo']))
    # discovered from the working directory, so not "passed": refused
    refused = cli(tmp_path, 'search', '--query', 'q')
    assert refused.returncode == 2 and 'trust --config' in refused.stderr
    assert refused.stdout == ''
    ran = cli(tmp_path, 'search', '--query', 'q', '--config', path)
    assert ran.returncode == 0
    assert json.loads(ran.stdout)['leads'][0]['provider'] == 'p'


def test_config_trust_prints_the_file_then_appends_its_hash_once(tmp_path):
    path = write_config(tmp_path, plugin_entry('p', 'search', ['echo']))
    env = dict(os.environ, HOME=str(tmp_path / 'home'))
    script = os.path.join(SCRIPTS, 'config.py')
    first = subprocess.run([sys.executable, script, 'trust', '--config', path], capture_output=True, text=True,
                           env=env)
    assert first.returncode == 0
    assert 'name = "p"' in first.stdout and 'echo' in first.stdout
    again = subprocess.run([sys.executable, script, 'trust', '--config', path], capture_output=True, text=True,
                           env=env)
    assert again.returncode == 0
    lines = trust_file(tmp_path).read_text().split()
    assert lines == [configmod.file_hash(path)]
    # and the gate now lets a discovered config run
    ran = cli(tmp_path, 'search', '--query', 'q')
    assert ran.returncode == 0, ran.stderr


def test_config_trust_refuses_an_invalid_config_and_no_config(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path / 'home'))
    script = os.path.join(SCRIPTS, 'config.py')
    bad = tmp_path / 'bad.toml'
    bad.write_text('nonsense = 1\n', encoding='utf-8')
    one = subprocess.run([sys.executable, script, 'trust', '--config', str(bad)], capture_output=True, text=True,
                         env=env)
    two = subprocess.run([sys.executable, script, 'trust'], capture_output=True, text=True, env=env,
                         cwd=str(tmp_path))
    assert one.returncode == 2 and two.returncode == 2
    assert not trust_file(tmp_path).exists()


# ---------------------------------------------------------------------------
# The command is never a shell
# ---------------------------------------------------------------------------


def test_a_query_with_shell_metacharacters_stays_one_argv_item(tmp_path):
    marker = tmp_path / 'x'
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['echo']))
    query = 'a; touch {}'.format(marker)
    leads, gaps = found.search(query)
    assert json.loads(leads[0]['title']) == [query]
    assert not marker.exists() and gaps == []


@pytest.mark.parametrize('query', ['$(touch NAME)', '`touch NAME`', 'a && touch NAME', 'a | touch NAME',
                                   "it's \"quoted\" > NAME", '--help', 'a\nb', '{query}', '{url}'])
def test_no_form_of_query_is_split_or_run(tmp_path, query):
    marker = tmp_path / 'NAME'
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['echo']))
    leads, _ = found.search(query.replace('NAME', str(marker)))
    assert json.loads(leads[0]['title']) == [query.replace('NAME', str(marker))]
    assert not marker.exists()


def test_a_string_command_is_split_before_the_value_goes_in(tmp_path):
    marker = tmp_path / 'x'
    (tmp_path / 'plug.py').write_text(PLUGIN, encoding='utf-8')
    path = tmp_path / 'legwork.toml'
    path.write_text('[[providers.plugin]]\nname = "s"\nkind = "search"\ncommand = {}\n'.format(
        toml_string('{} plug.py echo --q={{query}}'.format(sys.executable))), encoding='utf-8')
    found = providers.load(configmod.load(str(path)), explicit=True)
    query = 'one two; touch {}'.format(marker)
    leads, _ = found.search(query)
    assert json.loads(leads[0]['title']) == ['--q=' + query]
    assert not marker.exists()


def test_build_argv_substitutes_inside_one_item_and_drops_nul():
    assert providers.build_argv(['p', '--q={query}', '{query}'], query='a b;c\x00d') == ['p', '--q=a b;cd', 'a b;cd']
    assert providers.build_argv('p "{url}" x', url='u v') == ['p', 'u v', 'x']
    # a value that looks like a placeholder is not substituted again
    assert providers.build_argv(['{query}'], query='{url}', url='NO') == ['{url}']


def test_a_command_without_its_placeholder_is_a_gap_not_a_guess(tmp_path):
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['echo'], placeholder=False))
    leads, gaps = found.search('q')
    assert leads == [] and 'no {query}' in gaps[0]


# ---------------------------------------------------------------------------
# A plug-in that fails is a gap
# ---------------------------------------------------------------------------


def test_a_slow_plugin_is_a_gap_and_does_not_hold_the_run(tmp_path):
    found, _ = load(tmp_path, plugin_entry('slow', 'search', ['sleep'], timeout=0.6),
                    plugin_entry('ok', 'search', ['echo']))
    start = time.monotonic()
    leads, gaps = found.search('q')
    assert time.monotonic() - start < 15
    assert [lead['provider'] for lead in leads] == ['ok']
    assert len(gaps) == 1 and 'slow' in gaps[0] and 'no answer' in gaps[0]


def test_a_failing_or_missing_command_is_a_gap(tmp_path):
    found, _ = load(tmp_path, plugin_entry('bad', 'search', ['fail']))
    leads, gaps = found.search('q')
    assert leads == [] and 'exit 3' in gaps[0]
    path = tmp_path / 'legwork.toml'
    path.write_text('[[providers.plugin]]\nname = "gone"\nkind = "search"\ncommand = ["no-such-binary-here", '
                    '"{query}"]\n', encoding='utf-8')
    leads, gaps = providers.load(configmod.load(str(path)), explicit=True).search('q')
    assert leads == [] and 'cannot start' in gaps[0]


def test_output_is_capped_and_a_flood_is_stopped(tmp_path):
    found, _ = load(tmp_path, plugin_entry('flood', 'search', ['flood'], timeout=30), cap=5000)
    start = time.monotonic()
    leads, gaps = found.search('q')
    assert time.monotonic() - start < 15
    assert any('more than 5000 bytes' in g for g in gaps)


def test_run_command_never_holds_more_than_the_cap(tmp_path):
    script = tmp_path / 'f.py'
    script.write_text('import sys\nwhile True:\n    sys.stdout.write("y" * 4096)\n    sys.stdout.flush()\n')
    out, status, _ = providers.run_command([sys.executable, str(script)], timeout=30, cap=10000)
    assert status == 'capped' and len(out) <= 10000


def test_valid_lines_before_the_cap_are_kept(tmp_path):
    found, _ = load(tmp_path, plugin_entry('many', 'search', ['leads', '2000']), cap=3000)
    leads, gaps = found.search('q')
    assert 0 < len(leads) < 100 and any('cut' in g for g in gaps)


def test_the_default_cap_is_200_kb():
    assert providers.DEFAULT_CAP == 200 * 1024


# ---------------------------------------------------------------------------
# What a plug-in may claim
# ---------------------------------------------------------------------------


def test_a_lead_carries_only_url_title_snippet_and_the_plugin_name(tmp_path):
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['echo']))
    leads, _ = found.search('q')
    assert set(leads[0]) == {'url', 'title', 'snippet', 'provider'}
    assert 'opened' not in leads[0] and 'verified' not in leads[0] and 'quote_verified' not in leads[0]


def test_bad_lines_are_ignored_and_counted_and_duplicates_collapse(tmp_path):
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['mixed']))
    leads, gaps = found.search('q')
    assert [lead['url'] for lead in leads] == ['https://a.example/one']
    assert '4 output line(s) ignored' in gaps[0]


def test_leads_are_limited_per_plugin(tmp_path):
    found, _ = load(tmp_path, plugin_entry('many', 'search', ['leads', '120']))
    assert len(found.search('q', limit=50)[0]) == 50


def test_the_environment_can_be_withheld_from_a_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv('CANARY', 'secret-value')
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['env']))
    assert found.search('q')[0][0]['title'] == 'secret-value'
    without = {k: v for k, v in os.environ.items() if k != 'CANARY'}
    found, _ = load(tmp_path, plugin_entry('p', 'search', ['env']), env=without)
    assert found.search('q')[0][0]['title'] == 'absent'


# ---------------------------------------------------------------------------
# local_only
# ---------------------------------------------------------------------------


LOCAL_RUNG = '[[rungs]]\nnumber = 0\nkind = "openai"\nmodel = "m"\nendpoint = "http://127.0.0.1:9/v1"\n'


def test_local_only_runs_only_plugins_marked_local(tmp_path):
    found, _ = load(tmp_path, plugin_entry('near', 'search', ['echo'], local=True),
                    plugin_entry('far', 'search', ['leads', '3'], local=False),
                    plugin_entry('unmarked', 'search', ['leads', '3']),
                    head='profile = "local_only"\n' + LOCAL_RUNG + '\n')
    assert [p.name for p in found.search_plugins] == ['near']
    assert [lead['provider'] for lead in found.search('q')[0]] == ['near']


def test_local_only_filtering_holds_even_if_the_config_layer_did_not_filter(tmp_path):
    path = write_config(tmp_path, plugin_entry('near', 'search', ['echo'], local=True),
                        plugin_entry('far', 'search', ['echo'], local=False))
    cfg = configmod.load(path)
    cfg.profile_knobs['local_only'] = True
    assert [p.name for p in providers.plugins(cfg, 'search', explicit=True)] == ['near']


def test_other_profiles_run_every_plugin(tmp_path):
    found, _ = load(tmp_path, plugin_entry('near', 'search', ['echo'], local=True),
                    plugin_entry('far', 'search', ['leads', '2'], local=False))
    assert {p.name for p in found.search_plugins} == {'near', 'far'}


def test_config_rejects_an_unknown_provider_kind_and_a_bad_timeout(tmp_path):
    with pytest.raises(configmod.ConfigError, match='kind'):
        configmod.build({'providers': {'plugin': [{'name': 'a', 'kind': 'k', 'command': 'x'}]}})
    with pytest.raises(configmod.ConfigError, match='timeout'):
        configmod.build({'providers': {'plugin': [{'name': 'a', 'kind': 'search', 'command': 'x',
                                                   'timeout': 0}]}})
    cfg = configmod.build({'providers': {'plugin': [{'name': 'a', 'kind': 'fetch', 'command': 'x'}]}})
    assert cfg.providers[0].timeout == 60.0


# ---------------------------------------------------------------------------
# Fetch: saved by fetch.py's own writer, checked like any page
# ---------------------------------------------------------------------------


def fetch_in(tmp_path, mode, url='https://example.test/pricing', **kwargs):
    found, _ = load(tmp_path, plugin_entry('f', 'fetch', [mode]))
    return found.fetch(url, out=str(tmp_path / 'page.txt'), **kwargs)


def test_a_fetched_page_is_saved_under_the_url_asked_for(tmp_path):
    payload, code = fetch_in(tmp_path, 'page', find=['Team plan'])
    assert code == 0
    assert payload['url'] == 'https://example.test/pricing'      # not the URL the plug-in named
    assert payload['verdict'] == 'ok' and payload['plugin'] == 'f'
    assert (tmp_path / 'page.txt').read_text().startswith('The Team plan costs 30 dollars')
    sidecar = json.loads((tmp_path / 'page.json').read_text())
    assert sidecar['url'] == 'https://example.test/pricing' and sidecar['text_file'] == str(tmp_path / 'page.txt')
    assert payload['find'] and '>>>Team plan<<<' in payload['find'][0]


def test_the_quote_check_runs_on_the_text_a_plugin_returned(tmp_path):
    payload, _ = fetch_in(tmp_path, 'page')
    log = str(tmp_path / 'run.tsv')

    def logged(quote):
        done = subprocess.run([sys.executable, os.path.join(SCRIPTS, 'sources.py'), 'log', '--tsv', log,
                               '--from-fetch', str(tmp_path / 'page.json'), '--angle', 'a', '--kind',
                               'vendor_pricing', '--quote', quote], capture_output=True, text=True)
        return json.loads(done.stdout)

    assert logged('The Team plan costs 30 dollars per user per month, billed annually.')['quote_verified'] is True
    assert logged('The Team plan costs 5 dollars.')['quote_verified'] is False
    rows = open(log, encoding='utf-8').read()
    assert 'https://example.test/pricing' in rows and 'elsewhere.example' not in rows


def test_a_plugin_cannot_mark_a_page_verified_or_opened_by_saying_so(tmp_path):
    payload, _ = fetch_in(tmp_path, 'page')
    sidecar = json.loads((tmp_path / 'page.json').read_text())
    for blob in (payload, sidecar):
        assert 'opened' not in blob and 'verified' not in blob


def test_a_blocked_status_is_a_blocked_page_with_a_sidecar(tmp_path):
    payload, code = fetch_in(tmp_path, 'blocked')
    assert code == 3 and payload['verdict'] == 'blocked' and (tmp_path / 'page.json').exists()


def test_a_page_with_almost_no_text_is_a_shell_and_no_text_is_an_error(tmp_path):
    assert fetch_in(tmp_path, 'short')[0]['verdict'] == 'shell'
    payload, code = fetch_in(tmp_path, 'notext')
    assert code == 4 and 'no text' in payload['reason']


def test_a_private_address_is_refused_without_running_anything(tmp_path):
    payload, code = fetch_in(tmp_path, 'page', url='http://127.0.0.1/admin')
    assert code == 5 and payload['verdict'] == 'refused' and not (tmp_path / 'page.txt').exists()
    assert fetch_in(tmp_path, 'page', url='file:///etc/passwd')[1] == 5


def test_a_failing_fetch_plugin_is_an_error_not_a_crash(tmp_path):
    payload, code = fetch_in(tmp_path, 'fail')
    assert code == 1 and 'exit 3' in payload['reason']


def test_the_fetch_cli_prints_fetch_py_shaped_json(tmp_path):
    path = write_config(tmp_path, plugin_entry('f', 'fetch', ['page']))
    out = tmp_path / 'cli.txt'
    done = cli(tmp_path, 'fetch', 'https://example.test/pricing', '--config', path, '--find', 'Team plan',
               '--out', str(out))
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    assert payload['text_file'] == str(out) and payload['url'] == 'https://example.test/pricing'
    unknown = cli(tmp_path, 'fetch', 'https://example.test/x', '--config', path, '--name', 'nope')
    assert unknown.returncode == 2


def test_list_names_the_usable_plugins(tmp_path):
    path = write_config(tmp_path, plugin_entry('a', 'search', ['echo'], local=True),
                        plugin_entry('b', 'fetch', ['page']))
    done = cli(tmp_path, 'list', '--config', path)
    assert [(p['name'], p['kind'], p['local']) for p in json.loads(done.stdout)] == [
        ('a', 'search', True), ('b', 'fetch', False)]

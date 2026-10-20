"""localrun: one angle on an `openai` rung, against a stub endpoint on 127.0.0.1.

No test reaches a real model or the internet. The endpoint is a thread in this
process, and the three tool scripts are replaced by a fake that returns canned
output and writes page text where fetch.py would.
"""

import hashlib
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import brief
import components
import config as configmod
import escalate
import fetch
import localrun
import sources
from helpers_ladder import no_real_jev  # noqa: F401 - autouse

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts')

CANARY = 'sk-canary-7f3a9c1e5b2d4086'
ANGLE = 'what does the incumbent charge per seat'
QUOTE = 'The Team plan costs 30 dollars per user per month, billed annually.'
PAGE = (QUOTE + ' ') * 6
URL = 'https://acme.example/pricing'


# ---------------------------------------------------------------------------
# The stub endpoint
# ---------------------------------------------------------------------------


class Stub:
    """An OpenAI-compatible chat endpoint. `replies` are answered in order, the
    last one repeating; a reply is a string or a function of the request body."""

    def __init__(self, replies=(), usage=(10, 5), status=200, raw=None):
        self.replies, self.usage, self.status, self.raw = list(replies), usage, status, raw
        self.requests, self.headers = [], []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                stub.requests.append(body)
                stub.headers.append(dict(self.headers))
                if stub.status != 200:
                    self.send_response(stub.status)
                    self.end_headers()
                    return
                if stub.raw is not None:
                    payload = stub.raw
                else:
                    index = min(len(stub.requests) - 1, len(stub.replies) - 1)
                    reply = stub.replies[index]
                    content = reply(body) if callable(reply) else reply
                    message = {'choices': [{'message': {'role': 'assistant', 'content': content}}]}
                    if stub.usage:
                        message['usage'] = {'prompt_tokens': stub.usage[0], 'completion_tokens': stub.usage[1]}
                    payload = json.dumps(message)
                data = payload.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def endpoint(self):
        return 'http://127.0.0.1:{}/v1'.format(self.port)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def make_stub():
    made = []

    def make(*args, **kwargs):
        made.append(Stub(*args, **kwargs))
        return made[-1]

    yield make
    for stub in made:
        stub.close()


def act(tool, **args):
    return json.dumps({'tool': tool, 'args': args})


def final(*objects):
    return act('final', results=list(objects))


def source(url=URL, **extra):
    item = {'url': url, 'kind': 'vendor_pricing', 'angle': ANGLE, 'date': '2026-10-01', 'title': 'Pricing',
            'quote': QUOTE, 'query': 'acme pricing', 'opened': True, 'via': 'direct', 'status': 'ok',
            'fetch_json': ''}
    item.update(extra)
    return item


# ---------------------------------------------------------------------------
# The fake tool scripts
# ---------------------------------------------------------------------------


class Tools:
    def __init__(self, scratch):
        self.scratch = scratch
        self.calls = []
        self.search_out = ('search: 1 wording - google ok - 2 leads - 1s\n'
                           ' 1. Acme pricing\n    https://acme.example/pricing\n    "Team plan"   [google 1]\n'
                           ' 2. A roundup\n    https://roundup.example/best\n    [exa 1]\n'
                           '+8 more: search.py --more /x/y.json --from 3\n\n'
                           "Exa's written answer - UNVERIFIED, NOT A SOURCE.\n    Acme costs thirty dollars.")
        self.search_code = 0
        self.pages = {URL: PAGE}
        self.blocked = set()
        self.platform = {'platform': 'hn', 'query': 'q', 'results': [
            {'url': 'https://news.example/item?id=1', 'title': 'A thread', 'date': '2026-10-01',
             'snippet': 'users say it costs 30', 'kind': 'community'}]}

    def names(self):
        return [os.path.basename(argv[1]) for argv, _ in self.calls]

    def __call__(self, argv, timeout=120, env=None):
        self.calls.append((list(argv), env))
        script = os.path.basename(argv[1])
        if script == 'search.py':
            return self.search_code, self.search_out, ''
        if script == 'platforms.py':
            if argv[2] == 'list':
                return 0, 'hn      Hacker News\npypi    PyPI\n', ''
            return 0, json.dumps(self.platform), ''
        return self.fetch(argv, env)

    def fetch(self, argv, env):
        folder = os.path.join(self.scratch, 'legwork', env['LEGWORK_RUN_ID'])
        os.makedirs(folder, exist_ok=True)
        terms = [argv[i + 1] for i, a in enumerate(argv) if a == '--find']
        if '--saved' in argv:
            path = argv[argv.index('--saved') + 1]
            with open(path, encoding='utf-8') as handle:
                text = handle.read()
            return 0, json.dumps({'url': '', 'text_file': path, 'chars': len(text),
                                  'find': fetch.find_windows(text, terms)}), ''
        url = argv[2]
        digest = hashlib.sha1(url.encode()).hexdigest()[:12]  # noqa: S324
        path = os.path.join(folder, digest + '.txt')
        if url in self.blocked:
            payload = {'url': url, 'verdict': 'blocked', 'reason': 'HTTP 403', 'text_file': path, 'chars': 0}
            fetch.write_outputs(path, '', payload)
            return 3, '', json.dumps(payload)
        if url not in self.pages:
            return 1, '', json.dumps({'url': url, 'verdict': 'error', 'reason': 'name not known'})
        text = self.pages[url]
        payload = {'url': url, 'final_url': url, 'canonical': '', 'title': 'Pricing', 'date': '2026-10-01',
                   'chars': len(text), 'text_file': path, 'verdict': 'ok', 'reason': '',
                   'find': fetch.find_windows(text, terms)}
        if not payload['find']:
            payload['outline'] = ['Pricing', 'Team']
        fetch.write_outputs(path, text, dict(payload, outline=[]))
        return 0, json.dumps(payload), ''


@pytest.fixture
def tools(tmp_path, monkeypatch):
    scratch = str(tmp_path / 'tmp')
    os.makedirs(scratch)
    monkeypatch.setenv('TMPDIR', scratch)
    monkeypatch.delenv('LEGWORK_RUN_ID', raising=False)
    fake = Tools(scratch)
    monkeypatch.setattr(localrun, 'run_tool', fake)
    return fake


# ---------------------------------------------------------------------------
# Running it
# ---------------------------------------------------------------------------


RUNG = ('[[rungs]]\nnumber = 0\nname = "local"\nkind = "openai"\nmodel = "tiny"\nendpoint = "{endpoint}"\n'
        'api_key_env = "LOCALRUN_TEST_KEY"\nprice_in = {price_in}\nprice_out = {price_out}\n')


def write_config(tmp_path, endpoint, extra='', price_in=0.0, price_out=0.0, head=''):
    path = tmp_path / 'legwork.toml'
    path.write_text(head + RUNG.format(endpoint=endpoint, price_in=price_in, price_out=price_out) + extra,
                    encoding='utf-8')
    return str(path)


class Ran:
    def __init__(self, code, out, err, out_text, tsv):
        self.code, self.stdout, self.stderr, self.tsv = code, out, err, tsv
        self.text = out_text
        self.objects = [json.loads(line) for line in out_text.splitlines() if line.strip()]

    @property
    def gaps(self):
        return self.objects[-1]['gaps']

    @property
    def sources(self):
        return [o for o in self.objects if o.get('url')]


def run(tmp_path, capsys, endpoint, *extra_args, config_text=None, rung=0, use_out=True, monkeypatch=None,
        **config_kwargs):
    path = write_config(tmp_path, endpoint, **config_kwargs) if config_text is None else config_text
    tsv = str(tmp_path / 'run.tsv')
    out = str(tmp_path / 'returns.jsonl')
    argv = ['--angle', ANGLE, '--effort', 'narrow', '--tsv', tsv, '--rung', str(rung), '--config', path,
            '--date', '2026-10-20'] + list(extra_args)
    if use_out:
        argv += ['--out', out]
    code = localrun.main(argv)
    captured = capsys.readouterr()
    text = open(out, encoding='utf-8').read() if use_out and os.path.exists(out) else captured.out
    return Ran(code, captured.out, captured.err, text, tsv)


@pytest.fixture(autouse=True)
def the_key(monkeypatch):
    monkeypatch.setenv('LOCALRUN_TEST_KEY', CANARY)


def events(tsv):
    return components.read(tsv)


# ---------------------------------------------------------------------------
# A normal run
# ---------------------------------------------------------------------------


def test_a_normal_run_searches_fetches_and_returns_what_log_returns_reads(tmp_path, capsys, make_stub, tools):
    stub = make_stub([
        act('search', wordings=['acme pricing', 'acme cost per seat']),
        act('fetch', url=URL, find=['Team plan'], relevant='price'),
        final(source(), {'entities': ['Acme'], 'out_of_scope': []}, {'gaps': ['no second vendor page found']}),
    ], usage=(100, 20))
    ran = run(tmp_path, capsys, stub.endpoint)
    assert ran.code == 0, ran.stderr
    assert len(stub.requests) == 3

    # the brief is the brief.py brief, and the protocol comes first
    first = stub.requests[0]['messages']
    assert first[0]['role'] == 'system' and '"tool": "final"' in first[0]['content']
    assert first[1]['content'] == brief.build_brief(ANGLE, 'narrow', '2026-10-20', None, ran.tsv)
    assert stub.requests[0]['temperature'] == 0

    # the tool results went back to the model
    assert 'https://acme.example/pricing' in stub.requests[1]['messages'][-1]['content']
    assert 'passages:' in stub.requests[2]['messages'][-1]['content']

    # what is written
    sourced = ran.sources[0]
    assert sourced['opened'] is True and sourced['via'] == 'direct' and sourced['status'] == 'ok'
    assert sourced['fetch_json'].endswith('.json') and os.path.exists(sourced['fetch_json'])
    assert ran.objects[1]['entities'] == ['Acme'] and ran.objects[1]['angle'] == ANGLE
    assert ran.gaps == ['no second vendor page found']
    assert list(ran.objects[-1]) == ['gaps']

    # and sources.py reads it, with the page text, so the quote is checked
    logged = subprocess.run([sys.executable, os.path.join(SCRIPTS, 'sources.py'), 'log-returns', '--tsv', ran.tsv,
                             '--returns', str(tmp_path / 'returns.jsonl'), '--angle', ANGLE],
                            capture_output=True, text=True)
    summary = json.loads(logged.stdout)
    assert logged.returncode == 0, logged.stderr
    assert summary['logged'] == 1 and summary['with_page_text'] == 1 and summary['quotes']['true'] == 1
    assert summary['gaps'] == ['no second vendor page found']

    # one component event with the tokens and the steps
    [event] = [e for e in events(ran.tsv) if e['component'] == 'localrun']
    assert event['tokens_in'] == 300 and event['tokens_out'] == 60 and event['rung'] == 0
    assert event['angle'] == ANGLE and event['note'] == 'steps=3 status=done'
    assert 'localrun: done - 3 step(s)' in ran.stderr


def test_the_output_goes_to_stdout_without_out(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint, use_out=False)
    assert ran.code == 0
    assert all(json.loads(line) for line in ran.stdout.splitlines()) and ran.objects[-1] == {'gaps': ['g']}


def test_search_prints_at_most_twenty_leads_and_drops_the_exa_answer_and_more_line(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('search', wordings=['a']), final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint)
    result = stub.requests[1]['messages'][-1]['content']
    assert 'Exa' not in result and '+8 more' not in result and 'Acme pricing' in result
    search_call = next(argv for argv, _ in tools.calls if argv[1].endswith('search.py'))
    assert search_call[search_call.index('--show') + 1] == '20'
    assert '--wording' in search_call and ANGLE in search_call


def test_platform_and_list_tools(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('platform', on='list'), act('platform', on='hn', query='acme price'),
                      final(source('https://news.example/item?id=1', opened=False, via='serp'), {'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint)
    assert 'Hacker News' in stub.requests[1]['messages'][-1]['content']
    assert 'A thread' in stub.requests[2]['messages'][-1]['content']
    # a platform record is returned as the record: opened, via api
    assert ran.sources[0]['via'] == 'api' and ran.sources[0]['opened'] is True


# ---------------------------------------------------------------------------
# The runner does not take the model's word for what it opened
# ---------------------------------------------------------------------------


def test_opened_means_this_run_fetched_it(tmp_path, capsys, make_stub, tools):
    tools.blocked.add('https://blocked.example/p')
    stub = make_stub([
        act('search', wordings=['a']),
        act('fetch', url='https://blocked.example/p', find=['x']),
        act('fetch', url=URL, find=['Team plan']),
        final(source(opened=False, via='serp'),                                            # fetched OK: really opened
              source('https://blocked.example/p', opened=True, status='ok'),               # refused: not opened
              source('https://roundup.example/best', opened=True, via='direct', fetch_json='/x.json'),  # a lead only
              source('https://invented.example/x'),                                        # no tool returned it
              {'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint)
    by_url = {s['url']: s for s in ran.sources}
    assert by_url[URL]['opened'] is True and by_url[URL]['via'] == 'direct'
    blocked = by_url['https://blocked.example/p']
    assert blocked['opened'] is False and blocked['status'] == 'blocked' and blocked['fetch_json'].endswith('.json')
    lead = by_url['https://roundup.example/best']
    assert lead['opened'] is False and lead['via'] == 'serp' and lead['fetch_json'] == ''
    assert 'https://invented.example/x' not in by_url
    assert any('1 returned URL(s) were dropped' in g for g in ran.gaps) and 'g' in ran.gaps
    assert len(ran.objects[-1]['gaps']) == 2


def test_the_angle_is_forced_onto_every_object(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('fetch', url=URL, find=['Team']),
                      final(source(angle='a reworded angle'), {'entities': ['A']}, {'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint)
    assert ran.sources[0]['angle'] == ANGLE and ran.objects[1]['angle'] == ANGLE


# ---------------------------------------------------------------------------
# Malformed turns, the step cap, wall-clock
# ---------------------------------------------------------------------------


def test_a_malformed_turn_gets_one_correction_then_the_run_recovers(tmp_path, capsys, make_stub, tools):
    stub = make_stub(['I will now search for the price.', final({'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint)
    assert ran.code == 0 and len(stub.requests) == 2
    correction = stub.requests[1]['messages'][-1]
    assert correction['role'] == 'user' and correction['content'].startswith('Your last reply was not one JSON object')
    [event] = [e for e in events(ran.tsv) if e['component'] == 'localrun']
    assert event['note'] == 'steps=1 status=done'          # the first malformed turn was free


@pytest.mark.parametrize('reply', [act('delete', path='/'), '{"tool": "search", "args": 5}', '{"no": "tool"}',
                                   '', '[1, 2]', '{"tool": "final", "args": {"results": "nonsense"}}'])
def test_each_kind_of_bad_turn_is_corrected(tmp_path, capsys, make_stub, tools, reply):
    stub = make_stub([reply, final({'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint)
    assert ran.code == 0 and stub.requests[1]['messages'][-1]['content'].startswith('Your last reply')


def test_a_reply_with_prose_or_a_fence_around_the_object_is_read(tmp_path, capsys, make_stub, tools):
    stub = make_stub(['Sure!\n```json\n' + act('search', wordings=['a']) + '\n```', final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint)
    assert 'Acme pricing' in stub.requests[1]['messages'][-1]['content']


def test_repeated_malformed_turns_count_against_the_step_cap(tmp_path, capsys, make_stub, tools):
    stub = make_stub(['nonsense'])
    ran = run(tmp_path, capsys, stub.endpoint, '--max-steps', '2')
    # free, step 1, step 2, then the cap: three malformed calls and one request for a final
    assert ran.code == 0 and len(stub.requests) == 4
    assert any('step cap (2) without a final answer' in g for g in ran.gaps)
    assert ran.gaps[0] == 'local run ended without reporting gaps'


def test_the_step_cap_asks_once_for_a_final_and_keeps_it(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('search', wordings=['a']), act('search', wordings=['b']),
                      final(source('https://roundup.example/best', quote='x'), {'gaps': ['ran out of steps']})])
    ran = run(tmp_path, capsys, stub.endpoint, '--max-steps', '2')
    assert ran.code == 0 and len(stub.requests) == 3
    assert 'out of steps' in stub.requests[2]['messages'][-1]['content']
    assert ran.sources and ran.sources[0]['opened'] is False
    assert ran.gaps == ['ran out of steps', 'local run stopped at the step cap (2)']
    assert tools.names().count('search.py') == 2


def test_the_wall_clock_limit_ends_the_run_with_what_it_has(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint, '--timeout', '0.0001')
    assert ran.code == 0 and stub.requests == []
    assert any('wall-clock limit' in g for g in ran.gaps)


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


def test_the_token_budget_stops_the_run_with_exit_3_and_writes_what_it_has(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('fetch', url=URL, find=['Team plan']), act('search', wordings=['a'])], usage=(80, 80))
    ran = run(tmp_path, capsys, stub.endpoint, extra='[budget]\nmax_tokens = 100\n')
    assert ran.code == 3 and len(stub.requests) == 1
    assert 'budget spent' in ran.stderr and 'tokens' in ran.stderr
    assert any('budget is spent' in g for g in ran.gaps)
    assert any('1 page(s) were fetched and saved but never reported' in g for g in ran.gaps)
    [event] = [e for e in events(ran.tsv) if e['component'] == 'localrun']
    assert event['note'].endswith('status=budget') and event['tokens_in'] == 80


def test_the_cash_budget_uses_the_rungs_prices(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('search', wordings=['a'])], usage=(1000, 1000))
    ran = run(tmp_path, capsys, stub.endpoint, extra='[budget]\nmax_cash = 0.01\n', price_in=2.0, price_out=8.0)
    # one call is 1000 x $2/M + 1000 x $8/M = $0.01, which meets the limit
    assert ran.code == 3 and len(stub.requests) == 1
    [event] = [e for e in events(ran.tsv) if e['component'] == 'localrun']
    assert event['cash'] == pytest.approx(0.01)


def test_money_already_spent_on_the_run_counts_before_the_first_call(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'gaps': ['g']})])
    tsv = str(tmp_path / 'run.tsv')
    components.record(tsv, component='subagent', rung=2, model='sonnet', angle='other', tokens_in=900, tokens_out=200)
    ran = run(tmp_path, capsys, stub.endpoint, extra='[budget]\nmax_tokens = 1000\n')
    assert ran.code == 3 and stub.requests == []
    assert ran.objects == [{'gaps': ['local run ended without reporting gaps',
                                      'local run stopped: the tokens budget is spent']}]


def test_a_final_that_crosses_the_budget_is_kept_and_still_exits_3(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'gaps': ['g']})], usage=(500, 500))
    ran = run(tmp_path, capsys, stub.endpoint, extra='[budget]\nmax_tokens = 100\n')
    assert ran.code == 3 and ran.gaps == ['g']


def test_a_missing_usage_field_is_estimated(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'gaps': ['g']})], usage=None)
    ran = run(tmp_path, capsys, stub.endpoint)
    [event] = [e for e in events(ran.tsv) if e['component'] == 'localrun']
    assert event['tokens_in'] > 100 and event['tokens_out'] > 0


# ---------------------------------------------------------------------------
# The model cannot be reached
# ---------------------------------------------------------------------------


def closed_port():
    import socket
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return 'http://127.0.0.1:{}/v1'.format(port)


def test_an_unreachable_model_exits_4_and_says_to_escalate(tmp_path, capsys, tools):
    ran = run(tmp_path, capsys, closed_port())
    assert ran.code == 4
    assert 'Escalate' in ran.stderr and 'one rung up' in ran.stderr and 'rung 0' in ran.stderr
    assert any('unreachable' in g for g in ran.gaps) and ran.gaps[0] == 'local run ended without reporting gaps'
    [event] = [e for e in events(ran.tsv) if e['component'] == 'localrun']
    assert event['note'].endswith('status=unreachable')


def test_a_server_error_and_a_garbage_answer_are_unreachable_too(tmp_path, capsys, make_stub, tools):
    assert run(tmp_path, capsys, make_stub(status=500).endpoint).code == 4
    assert run(tmp_path, capsys, make_stub(raw='<html>not json</html>').endpoint).code == 4
    assert run(tmp_path, capsys, make_stub(raw='{"choices": []}').endpoint).code == 4


def test_the_model_going_away_mid_run_keeps_the_steps_it_took(tmp_path, capsys, make_stub, tools):
    stub = make_stub([])

    def first_then_fail(body):
        stub.status = 503             # the next request will fail
        return act('fetch', url=URL, find=['Team plan'])

    stub.replies = [first_then_fail]
    ran = run(tmp_path, capsys, stub.endpoint)
    assert ran.code == 4 and any('after 1 step(s)' in g for g in ran.gaps)
    assert any('1 page(s) were fetched and saved but never reported' in g for g in ran.gaps)


# ---------------------------------------------------------------------------
# Configuration and local_only
# ---------------------------------------------------------------------------


HOSTED = ('[[rungs]]\nnumber = 1\nname = "hosted"\nkind = "openai"\nmodel = "big"\n'
          'endpoint = "https://models.example.test/v1"\napi_key_env = "LOCALRUN_TEST_KEY"\n')


def test_local_only_refuses_a_hosted_rung(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'gaps': ['g']})])
    local = RUNG.format(endpoint=stub.endpoint, price_in=0, price_out=0)
    path = tmp_path / 'legwork.toml'
    path.write_text('profile = "local_only"\n' + local + HOSTED, encoding='utf-8')
    ran = run(tmp_path, capsys, stub.endpoint, config_text=str(path), rung=1)
    assert ran.code == 2 and 'refuses rung 1' in ran.stderr and 'local' in ran.stderr
    assert stub.requests == [] and not (tmp_path / 'returns.jsonl').exists()
    # the local rung still runs
    assert run(tmp_path, capsys, stub.endpoint, config_text=str(path), rung=0).code == 0


def test_local_only_refuses_a_rung_with_a_hostname_endpoint_that_is_not_marked_local(tmp_path, capsys, make_stub,
                                                                                    tools):
    stub = make_stub([final({'gaps': ['g']})])
    path = tmp_path / 'legwork.toml'
    path.write_text('profile = "local_only"\n' + RUNG.format(endpoint=stub.endpoint, price_in=0, price_out=0) +
                    HOSTED.replace('"https://models.example.test/v1"', '"http://models.internal/v1"'),
                    encoding='utf-8')
    assert run(tmp_path, capsys, stub.endpoint, config_text=str(path), rung=1).code == 2


def test_a_host_run_rung_and_a_missing_rung_are_not_for_localrun(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'gaps': ['g']})])
    assert 'subagent' in run(tmp_path, capsys, stub.endpoint, rung=2).stderr
    assert run(tmp_path, capsys, stub.endpoint, rung=2).code == 2
    missing = run(tmp_path, capsys, stub.endpoint, rung=9)
    assert missing.code == 2 and 'does not exist' in missing.stderr
    assert stub.requests == []


def test_an_invalid_config_exits_2(tmp_path, capsys, make_stub, tools):
    bad = tmp_path / 'bad.toml'
    bad.write_text('nonsense = 1\n', encoding='utf-8')
    ran = run(tmp_path, capsys, 'http://127.0.0.1:1/v1', config_text=str(bad))
    assert ran.code == 2 and 'nonsense' in ran.stderr


def test_localrun_needs_a_config_with_the_rung_even_with_no_file(tmp_path, capsys, monkeypatch, tools):
    monkeypatch.chdir(tmp_path)
    code = localrun.main(['--angle', ANGLE, '--effort', 'narrow', '--tsv', str(tmp_path / 'r.tsv'), '--rung', '0'])
    assert code == 2 and 'does not exist' in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The key
# ---------------------------------------------------------------------------


def everything_written(root):
    for folder, _, names in os.walk(str(root)):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, 'rb') as handle:
                yield path, handle.read()


def test_the_key_is_sent_to_the_model_and_nowhere_else(tmp_path, capsys, make_stub, tools):
    tools.pages[URL] = PAGE + ' The key is ' + CANARY + ' in this page.'
    stub = make_stub([act('fetch', url=URL, find=['key']), act('search', wordings=['a']),
                      final(source(quote='The key is ' + CANARY), {'entities': [CANARY]},
                            {'gaps': ['leaked ' + CANARY]})])
    ran = run(tmp_path, capsys, stub.endpoint)
    assert ran.code == 0
    assert all(h.get('Authorization') == 'Bearer ' + CANARY for h in stub.headers)    # it is used...
    needle = CANARY.encode()
    assert needle not in ran.stdout.encode() and needle not in ran.stderr.encode()
    assert needle not in ran.text.encode()
    for path, data in everything_written(tmp_path):                                  # ...and never written
        if path.startswith(str(tmp_path / 'tmp')):
            continue                                                                  # fetch.py's page store
        assert needle not in data, path
    for argv, env in tools.calls:
        assert 'LOCALRUN_TEST_KEY' not in (env or {}) and CANARY not in ' '.join(argv)
        assert CANARY not in (env or {}).values()
    # what went back to the model from tools is scrubbed too
    for body in stub.requests[1:]:
        for message in body['messages']:
            if message['role'] == 'user' and message['content'].startswith('TOOL RESULT'):
                assert CANARY not in message['content']


def test_the_key_is_absent_from_error_output(tmp_path, capsys, make_stub, tools):
    for stub in (make_stub(status=401), make_stub(raw=CANARY)):
        ran = run(tmp_path, capsys, stub.endpoint)
        assert ran.code == 4 and CANARY not in ran.stderr + ran.stdout + ran.text
    assert 'HTTP 401' in run(tmp_path, capsys, make_stub(status=401).endpoint).stderr


def test_no_key_is_sent_when_the_variable_is_unset(tmp_path, capsys, make_stub, tools, monkeypatch):
    monkeypatch.delenv('LOCALRUN_TEST_KEY')
    stub = make_stub([final({'gaps': ['g']})])
    assert run(tmp_path, capsys, stub.endpoint).code == 0
    assert 'Authorization' not in stub.headers[0]


# ---------------------------------------------------------------------------
# Gaps and truncation
# ---------------------------------------------------------------------------


def test_the_output_always_ends_with_a_gaps_object(tmp_path, capsys, make_stub, tools):
    for reply in (final(), final(source()), final(source(), {'gaps': []}), final({'gaps': ['one']}, {'gaps': ['two']})):
        tools.pages = {URL: PAGE}
        stub = make_stub([act('fetch', url=URL, find=['Team']), reply])
        ran = run(tmp_path, capsys, stub.endpoint)
        assert ran.code == 0
        assert list(ran.objects[-1]) == ['gaps'] and ran.objects[-1]['gaps']
        assert sum(1 for o in ran.objects if 'gaps' in o) == 1
    assert ran.gaps == ['one', 'two']
    stub = make_stub([final()])
    assert run(tmp_path, capsys, stub.endpoint).gaps == ['local run ended without reporting gaps']


def test_tool_output_is_truncated_before_it_goes_back_to_the_model(tmp_path, capsys, make_stub, tools):
    tools.search_out = '\n'.join(' {}. {}\n    https://e.example/{}'.format(n, 'long title ' * 30, n)
                                 for n in range(60))
    stub = make_stub([act('search', wordings=['a']), final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint)
    sent = stub.requests[1]['messages'][-1]['content']
    assert len(sent) < 6000 + 200 and '[cut: ' in sent

    tools.pages[URL] = ('Team plan ' + 'x' * 50) * 400
    stub = make_stub([act('fetch', url=URL, find=['Team plan']), final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint, '--max-output', '120')
    sent = stub.requests[1]['messages'][-1]['content']
    assert len(sent) < 120 + 100 and '[cut: ' in sent


def test_old_tool_output_is_dropped_when_the_conversation_outgrows_the_context(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('search', wordings=['a']), act('search', wordings=['b']), act('search', wordings=['c']),
                      final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint, '--context-chars', '1000')
    messages = stub.requests[-1]['messages']
    assert messages[0]['role'] == 'system' and 'Today' in messages[1]['content']
    assert any('earlier output removed' in m['content'] for m in messages)
    assert messages[-1]['content'].startswith('TOOL RESULT (search)')


# ---------------------------------------------------------------------------
# fetch: saved pages, Jev, plug-in fallback
# ---------------------------------------------------------------------------


def test_saved_only_reads_pages_this_run_fetched(tmp_path, capsys, make_stub, tools):
    secret = tmp_path / 'private.txt'
    secret.write_text('private notes', encoding='utf-8')
    stub = make_stub([act('fetch', url=URL, find=['Team plan']), act('fetch', saved=str(secret), find=['private']),
                      final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint)
    assert 'must be a text_file that an earlier fetch' in stub.requests[2]['messages'][-1]['content']
    assert not any('--saved' in argv for argv, _ in tools.calls)

    def saved_after(body):
        path = body['messages'][-1]['content'].split('text_file: ')[1].split('\n')[0]
        return act('fetch', saved=path, find=['billed'])

    stub = make_stub([act('fetch', url=URL, find=['Team plan']), saved_after, final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint)
    assert any('--saved' in argv for argv, _ in tools.calls)
    assert 'billed' in stub.requests[2]['messages'][-1]['content']


def test_relevant_is_passed_only_where_jev_is_allowed(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('fetch', url=URL, find=['Team plan'], relevant='the price'), final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint)
    call = next(argv for argv, _ in tools.calls if argv[1].endswith('fetch.py'))
    assert call[call.index('--relevant') + 1] == 'the price'

    tools.calls.clear()
    stub = make_stub([act('fetch', url=URL, find=['Team plan'], relevant='the price'), final({'gaps': ['g']})])
    path = tmp_path / 'legwork.toml'
    path.write_text('profile = "local_only"\n' + RUNG.format(endpoint=stub.endpoint, price_in=0, price_out=0),
                    encoding='utf-8')
    assert run(tmp_path, capsys, stub.endpoint, config_text=str(path)).code == 0
    call = next(argv for argv, _ in tools.calls if argv[1].endswith('fetch.py'))
    assert '--relevant' not in call


def test_a_failed_fetch_is_reported_to_the_model(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('fetch', url='https://nowhere.example/x', find=['a']), act('fetch', url='ftp://x'),
                      final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint)
    assert 'fetch failed (exit 1)' in stub.requests[1]['messages'][-1]['content']
    assert 'error: give "url"' in stub.requests[2]['messages'][-1]['content']


PLUGIN = '''
import json, sys
if sys.argv[1] == "search":
    print(json.dumps({"url": "https://registry.example/entry", "title": "Registry entry", "snippet": "listed"}))
else:
    print(json.dumps({"url": sys.argv[2], "status": 200, "title": "Via plug-in",
                      "text": "The Team plan costs 30 dollars per user per month, billed annually. " * 8}))
'''


def plugin_config(tmp_path, endpoint, local=True, head=''):
    (tmp_path / 'plug.py').write_text(PLUGIN, encoding='utf-8')
    entries = ''
    for kind, placeholder in (('search', '{query}'), ('fetch', '{url}')):
        entries += ('[[providers.plugin]]\nname = "{k}-plug"\nkind = "{k}"\nlocal = {l}\n'
                    'command = [{py}, "plug.py", "{k}", "{ph}"]\n').format(
                        k=kind, l='true' if local else 'false', py=json.dumps(sys.executable), ph=placeholder)
    return write_config(tmp_path, endpoint, extra=entries, head=head)


def test_a_search_plugin_leads_come_first_and_are_only_leads(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('search', wordings=['registry lookup']),
                      final(source('https://registry.example/entry', opened=True, via='direct'), {'gaps': ['g']})])
    path = plugin_config(tmp_path, stub.endpoint)
    ran = run(tmp_path, capsys, stub.endpoint, config_text=path)
    result = stub.requests[1]['messages'][-1]['content']
    assert result.index('Registry entry') < result.index('Acme pricing')
    assert ran.sources[0]['opened'] is False and ran.sources[0]['via'] == 'serp'


def test_local_only_never_calls_the_network_search_script(tmp_path, capsys, make_stub, tools):
    stub = make_stub([act('search', wordings=['registry lookup']), final({'gaps': ['g']})])
    path = plugin_config(tmp_path, stub.endpoint, head='profile = "local_only"\n')
    assert run(tmp_path, capsys, stub.endpoint, config_text=path).code == 0
    assert 'search.py' not in tools.names()
    assert 'Registry entry' in stub.requests[1]['messages'][-1]['content']

    stub = make_stub([act('search', wordings=['x']), final({'gaps': ['g']})])
    plain = tmp_path / 'plain.toml'
    plain.write_text('profile = "local_only"\n' + RUNG.format(endpoint=stub.endpoint, price_in=0, price_out=0),
                     encoding='utf-8')
    run(tmp_path, capsys, stub.endpoint, config_text=str(plain))
    assert 'search is off' in stub.requests[1]['messages'][-1]['content']
    assert 'search.py' not in tools.names()


def test_a_fetch_plugin_is_tried_when_fetch_py_fails(tmp_path, capsys, make_stub, tools):
    url = 'https://walled.example/page'
    tools.blocked.add(url)
    stub = make_stub([act('fetch', url=url, find=['Team plan']),
                      final(source(url, opened=False, status='blocked'), {'gaps': ['g']})])
    path = plugin_config(tmp_path, stub.endpoint)
    ran = run(tmp_path, capsys, stub.endpoint, config_text=path)
    assert 'via plug-in fetch-plug' in stub.requests[1]['messages'][-1]['content']
    page = ran.sources[0]
    assert page['opened'] is True and page['status'] == 'ok' and os.path.exists(page['fetch_json'])
    assert json.load(open(page['fetch_json']))['url'] == url


def test_plugins_in_an_untrusted_discovered_config_stop_the_run(tmp_path, capsys, make_stub, tools, monkeypatch):
    stub = make_stub([final({'gaps': ['g']})])
    plugin_config(tmp_path, stub.endpoint)
    monkeypatch.chdir(tmp_path)
    argv = ['--angle', ANGLE, '--effort', 'narrow', '--tsv', str(tmp_path / 'r.tsv'), '--rung', '0']
    assert localrun.main(argv) == 2
    err = capsys.readouterr().err
    assert 'trust --config' in err and stub.requests == []
    configmod.trust(str(tmp_path / 'legwork.toml'))
    assert localrun.main(argv + ['--out', str(tmp_path / 'o.jsonl')]) == 0


def test_the_model_key_is_not_handed_to_plugins(tmp_path, capsys, make_stub, tools, monkeypatch):
    seen = {}
    real = localrun.providers.load

    def spy(cfg, explicit=False, cap=0, env=None):
        seen['env'] = env
        return real(cfg, explicit=explicit, env=env)

    monkeypatch.setattr(localrun.providers, 'load', spy)
    stub = make_stub([final({'gaps': ['g']})])
    run(tmp_path, capsys, stub.endpoint, config_text=plugin_config(tmp_path, stub.endpoint))
    assert 'LOCALRUN_TEST_KEY' not in seen['env']


# ---------------------------------------------------------------------------
# Reading a turn
# ---------------------------------------------------------------------------


def test_parse_turn_takes_the_first_object_that_names_a_tool():
    turn, why = localrun.parse_turn('thinking {"x": 1} then {"tool": "fetch", "args": {"url": "u"}} and more')
    assert turn == {'tool': 'fetch', 'args': {'url': 'u'}} and why == ''
    assert localrun.parse_turn('{"tool": "search"}')[0] == {'tool': 'search', 'args': {}}
    assert localrun.parse_turn('no json at all')[0] is None
    assert 'does not exist' in localrun.parse_turn('{"tool": "rm", "args": {}}')[1]


def test_result_objects_accepts_a_list_one_object_or_json_lines():
    assert localrun.result_objects([{'a': 1}]) == [{'a': 1}]
    assert localrun.result_objects({'a': 1}) == [{'a': 1}]
    assert localrun.result_objects('{"a": 1}\n{"b": 2}') == [{'a': 1}, {'b': 2}]
    assert localrun.result_objects('[{"a": 1}]') == [{'a': 1}]
    assert localrun.result_objects(['text']) is None and localrun.result_objects(None) is None


def test_the_return_shape_is_the_one_the_gate_pipeline_reads(tmp_path):
    objects = [source(), {'entities': ['A']}, {'gaps': ['g']}]
    found, gaps = sources.parse_returns('\n'.join(json.dumps(o) for o in objects))
    assert [f['url'] for f in found] == [URL] and gaps == ['g']


def test_a_url_that_is_not_text_is_dropped_not_a_crash(tmp_path, capsys, make_stub, tools):
    stub = make_stub([final({'url': 5, 'quote': 'x'}, {'url': '  '}, {'gaps': ['g']})])
    ran = run(tmp_path, capsys, stub.endpoint)
    assert ran.code == 0 and ran.sources == []
    assert any('2 returned URL(s) were dropped' in g for g in ran.gaps)


def test_escalate_judges_a_local_run_like_any_other(tmp_path, capsys, make_stub, tools):
    other = 'https://other.example/p'
    tools.pages[other] = PAGE
    one = make_stub([act('fetch', url=URL, find=['Team plan']), final(source(), {'gaps': ['g']})])
    ran = run(tmp_path, capsys, one.endpoint)
    cfg = configmod.load(str(tmp_path / 'legwork.toml'))
    weak = escalate.decide(cfg, ANGLE, ran.text, ran.tsv, 0, 'narrow')
    # one checked quote is fewer than the two the escalation rules ask for: a rung up
    assert weak['verdict'] == 'escalate' and weak['next_rung'] == 1 and weak['weak'] is True

    two = make_stub([act('fetch', url=URL, find=['Team plan']), act('fetch', url=other, find=['Team plan']),
                     final(source(), source(other), {'gaps': ['g']})])
    ran = run(tmp_path, capsys, two.endpoint)
    sound = escalate.decide(cfg, ANGLE, ran.text, ran.tsv, 0, 'narrow')
    assert sound['verdict'] == 'accept' and sound['weak'] is False, sound

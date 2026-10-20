#!/usr/bin/env python3
"""
localrun.py - run ONE retrieval angle on an `openai` rung and write what a
subagent would have returned.

    localrun.py --angle A --effort narrow|comparison --tsv RUN.tsv --rung N
                [--config PATH] [--date YYYY-MM-DD] [--max-steps 30]
                [--timeout 900] [--max-output 6000] [--out FILE]

An `openai` rung is a model behind an OpenAI-compatible chat endpoint: a local
model, or any other. The host agent cannot run it as a subagent, so this script
is its subagent. It writes the brief with brief.py, then loops. Every turn the
model sends is ONE JSON object, so any model works and none needs native tool
calling:

    {"tool": "search",   "args": {"wordings": ["...", "..."]}}
    {"tool": "fetch",    "args": {"url": "...", "find": ["term"], "relevant": "..."}}
    {"tool": "fetch",    "args": {"saved": "TEXT_FILE", "find": ["term"]}}
    {"tool": "platform", "args": {"on": "NAME", "query": "..."}}
    {"tool": "final",    "args": {"results": [ ...the brief's return objects... ]}}

The tools are the skill's own scripts: search.py (or a search plug-in), fetch.py
(page text is saved by fetch.py as always) and platforms.py. Tool output is cut
before it goes back to the model. The output file is JSON lines in the shape
`sources.py log-returns` reads, and always ends with a gaps object.

The runner does not trust the model's account of what it opened. A returned URL
is marked opened only when this run fetched it; a URL it only saw in a search
result goes back as a lead; a URL no tool ever returned is dropped and said so
in the gaps. It does not try to make a weak model's list complete: a local model
is expected to be weaker on list angles, and escalate.py catches that.

Exit codes:
  0  done: the model sent its final answer, or ran out of steps or time and what
     it had is written. escalate.py judges the result.
  2  bad arguments or config, a rung that is not an `openai` rung, local_only
     refusing a hosted rung, or an untrusted config that names plug-ins
  3  the budget in legwork.toml is spent. What exists is written. Stop gathering.
  4  the model could not be reached or answered with nothing usable. Escalate:
     run this angle one rung up (the host does, as it does after a weak result)

The API key is read only from the environment variable the rung names. It is not
printed, logged or written, and it is not passed to the tool scripts or plug-ins.

Stdlib only. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import brief  # noqa: E402
import components  # noqa: E402
import config as configmod  # noqa: E402
import providers  # noqa: E402
import route  # noqa: E402
import search as search_module  # noqa: E402
from independence import canonicalize  # noqa: E402

TOOLS = ('search', 'fetch', 'platform', 'final')
MAX_LEADS = 20
PLUGIN_WORDINGS = 4          # a search plug-in is asked with at most this many wordings
MAX_RESPONSE = 4 * 1024 * 1024

PROTOCOL = '''You are a retrieval worker. You cannot run commands. You work through four tools. Every reply you send is ONE JSON object and nothing else - no prose, no code fence:

{"tool": "search", "args": {"wordings": ["wording 1", "wording 2"]}}
{"tool": "fetch", "args": {"url": "https://...", "find": ["term"], "relevant": "your question"}}
{"tool": "fetch", "args": {"saved": "<text_file from an earlier fetch>", "find": ["term"]}}
{"tool": "platform", "args": {"on": "<platform>", "query": "..."}}
{"tool": "final", "args": {"results": [ ...the JSON objects the brief says to return, the gaps object last... ]}}

Where the brief shows a command, use the matching tool. "platform" with {"on": "list"} names the platforms. A search result is a lead: fetch the page before you quote it. You may leave "fetch_json" empty, it is filled in for you. Send "final" when you are done; nothing after it is read.'''

CORRECTION = ('Your last reply was not one JSON object of the form {"tool": NAME, "args": {...}} with NAME one '
              'of search, fetch, platform or final. {why} Reply with exactly one such object and nothing else.')


class Unreachable(Exception):
    """The model could not be reached, or answered with nothing usable."""


def run_tool(argv, timeout=120, env=None):
    """(exit code, stdout, stderr) of one tool script. Tests replace this."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                              stdin=subprocess.DEVNULL, errors='replace')
        return done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired:
        return 124, '', 'timed out after {}s'.format(timeout)
    except OSError as exc:
        return 127, '', str(exc)


def clip(text, limit):
    text = text or ''
    if len(text) <= limit:
        return text
    return text[:limit] + '\n[cut: {} more characters]'.format(len(text) - limit)


def parse_turn(text):
    """(turn, why): the first JSON object in a reply that names a tool, or why not."""
    decoder = json.JSONDecoder()
    text = text or ''
    at, problem = 0, 'It held no JSON object with a "tool" key.'
    while True:
        start = text.find('{', at)
        if start < 0:
            return None, problem
        try:
            value, end = decoder.raw_decode(text, start)
        except ValueError:
            at = start + 1
            continue
        at = end
        if not isinstance(value, dict) or 'tool' not in value:
            continue
        if value['tool'] not in TOOLS:
            problem = 'The tool {!r} does not exist.'.format(str(value['tool'])[:40])
            continue
        if not isinstance(value.get('args', {}), dict):
            problem = '"args" must be an object.'
            continue
        return {'tool': value['tool'], 'args': value.get('args') or {}}, ''


def as_list(value):
    if value is None:
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def result_objects(value):
    """The list of objects a `final` carries, or None when it carries none."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            items = []
            for line in value.splitlines():
                if line.strip().startswith('{'):
                    try:
                        items.append(json.loads(line))
                    except ValueError:
                        return None
            value = items or None
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(o, dict) for o in value):
        return None
    return value


class Runner:
    def __init__(self, cfg, rung, args, key, found, env, scratch, started):
        self.cfg, self.rung, self.args, self.key = cfg, rung, args, key
        self.providers, self.env, self.scratch = found, env, scratch
        self.angle = ' '.join(args.angle.split())
        self.deadline = started + args.timeout
        self.steps = 0
        self.tokens_in = self.tokens_out = 0
        self.pages, self.page_records = {}, []
        self.lead_keys, self.platform_keys = set(), set()
        self.plugin_gaps = []
        self.base_cash, self.base_tokens = components.spent(args.tsv)
        self.messages = []
        self.opener = build_opener(ProxyHandler({})) if configmod.host_is_private(
            urlparse(rung.endpoint).hostname) else build_opener()

    # -- bookkeeping ----------------------------------------------------------

    @property
    def cash(self):
        return (self.tokens_in * self.rung.price_in + self.tokens_out * self.rung.price_out) / 1e6

    def over_budget(self):
        return route.budget_exhausted(self.cfg, self.base_cash + self.cash,
                                      self.base_tokens + self.tokens_in + self.tokens_out)

    def redact(self, text):
        if self.key and len(self.key) >= 4:
            return text.replace(self.key, '[redacted]')
        return text

    # -- the model --------------------------------------------------------------

    def trim_context(self):
        """Drop the oldest tool output once the conversation outgrows the model's
        context. The brief and the protocol stay."""
        total = sum(len(m['content']) for m in self.messages)
        for message in self.messages[2:-1]:        # the newest message is the one to answer
            if total <= self.args.context_chars:
                break
            if message['role'] == 'user' and message['content'].startswith('TOOL RESULT') \
                    and len(message['content']) > 80:
                total -= len(message['content']) - 40
                message['content'] = 'TOOL RESULT: [earlier output removed]'

    def chat(self):
        self.trim_context()
        body = json.dumps({'model': self.rung.model, 'messages': self.messages, 'temperature': 0,
                           'stream': False}).encode('utf-8')
        headers = {'Content-Type': 'application/json'}
        if self.key:
            headers['Authorization'] = 'Bearer ' + self.key
        request = Request(self.rung.endpoint.rstrip('/') + '/chat/completions', data=body, headers=headers,
                          method='POST')
        wait = max(1.0, min(300.0, self.deadline - time.monotonic()))
        try:
            with self.opener.open(request, timeout=wait) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except HTTPError as exc:
            raise Unreachable('the endpoint answered HTTP {}'.format(exc.code))
        except (URLError, OSError, ValueError, socket.timeout) as exc:
            reason = getattr(exc, 'reason', exc)
            raise Unreachable('{}'.format(type(reason).__name__ if not isinstance(reason, str) else reason))
        try:
            data = json.loads(raw[:MAX_RESPONSE].decode('utf-8', errors='replace'))
            content = data['choices'][0]['message']['content']
        except (ValueError, KeyError, IndexError, TypeError):
            raise Unreachable('the endpoint did not answer in the chat completions shape')
        content = content if isinstance(content, str) else ''
        usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        used_in, used_out = usage.get('prompt_tokens'), usage.get('completion_tokens')
        if not isinstance(used_in, int) or not isinstance(used_out, int):
            # An endpoint that reports no usage is estimated at four characters a token.
            used_in = sum(len(m['content']) for m in self.messages) // 4
            used_out = len(content) // 4
        self.tokens_in += max(0, used_in)
        self.tokens_out += max(0, used_out)
        return content

    # -- the tools --------------------------------------------------------------

    def tool_timeout(self, wanted):
        return max(5, min(wanted, int(self.deadline - time.monotonic())))

    def remember_leads(self, text):
        for url in re.findall(r'^\s+(https?://\S+)\s*$', text, re.M):
            self.lead_keys.add(canonicalize(url))

    def tool_search(self, args):
        wordings = [' '.join(w.split()) for w in as_list(args.get('wordings') or args.get('query')) if w.strip()]
        if not wordings:
            return 'error: give "wordings", a list of 1 to 12 search wordings'
        wordings = wordings[:12]
        blocks, seen = [], set()
        for lead in self.plugin_leads(wordings)[:MAX_LEADS]:
            if lead['url'] in seen:
                continue
            seen.add(lead['url'])
            blocks.append('{:>2}. {}\n    {}\n    "{}"   [{}]'.format(
                len(blocks) + 1, lead['title'] or lead['url'], lead['url'], lead['snippet'], lead['provider']))
        room = MAX_LEADS - len(blocks)
        text = '\n'.join(blocks)
        if room > 0 and self.cfg.network_search_allowed:
            argv = [sys.executable, os.path.join(HERE, 'search.py'), '--angle', self.angle, '--tsv',
                    self.args.tsv, '--show', str(room)]
            for wording in wordings:
                argv += ['--wording', wording]
            code, out, err = run_tool(argv, self.tool_timeout(150), self.env)
            out = out.split(search_module.ANSWER_HEADING[:20])[0]
            out = '\n'.join(line for line in out.splitlines() if not re.match(r'^\+\d+ more:', line))
            text = (text + '\n' + out).strip() if text else (out.strip() or 'search: ' + (err.strip()[:300] or
                                                                                       'no answer'))
            if code == 4:
                text += '\nsearch: no search provider answered; try platform, or fetch a URL you know'
        elif not blocks:
            text = ('search is off: the profile allows no network search and no search plug-in answered. '
                    'Use platform, or fetch a URL you already know.')
        self.remember_leads(text)
        return text

    def plugin_leads(self, wordings):
        leads = []
        if not self.providers or not self.providers.search_plugins:
            return leads
        for wording in wordings[:PLUGIN_WORDINGS]:
            found, gaps = self.providers.search(wording)
            leads += found
            self.plugin_gaps += [g for g in gaps if g not in self.plugin_gaps]
        for lead in leads:
            self.lead_keys.add(canonicalize(lead['url']))
        return leads

    def sidecar(self, text_file):
        path = os.path.splitext(text_file or '')[0] + '.json'
        return path if text_file and os.path.exists(path) else ''

    def note_page(self, payload, ok, sidecar):
        record = {'ok': ok, 'fetch_json': sidecar}
        self.page_records.append(record)
        for url in (payload.get('url'), payload.get('final_url'), payload.get('canonical')):
            if url:
                self.pages[canonicalize(url)] = record

    def tool_fetch(self, args):
        find = as_list(args.get('find'))
        argv = [sys.executable, os.path.join(HERE, 'fetch.py')]
        if args.get('saved'):
            saved = os.path.realpath(str(args['saved']))
            if not saved.startswith(os.path.realpath(self.scratch) + os.sep):
                return 'error: "saved" must be a text_file that an earlier fetch in this run returned'
            argv += ['--saved', saved]
        else:
            url = str(args.get('url') or '').strip()
            if not url.lower().startswith(('http://', 'https://')):
                return 'error: give "url" (an http or https address) or "saved" (a text_file)'
            argv.append(url)
        for term in find:
            argv += ['--find', term]
        if self.cfg.jev_allowed:
            argv += ['--relevant', str(args.get('relevant') or self.angle)]
        code, out, err = run_tool(argv, self.tool_timeout(90), self.env)
        if args.get('saved'):
            return self.render_fetch(code, out, err, None)
        if code != 0 and code != 5 and self.providers and self.providers.fetch_plugins:
            payload, pcode = self.providers.fetch(url, find, out=os.path.join(
                self.scratch, hashlib.sha1(url.encode('utf-8')).hexdigest()[:12] + '.txt'))  # noqa: S324
            if pcode == 0:
                self.note_page(payload, True, self.sidecar(payload.get('text_file')))
                return self.render_fetch(0, json.dumps(payload), '', payload.get('plugin'))
        return self.render_fetch(code, out, err, None, url)

    def render_fetch(self, code, out, err, plugin, url=None):
        raw = out if code == 0 else err
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if url is not None and plugin is None:
            ok = code == 0
            if payload.get('text_file') or not ok:
                self.note_page(dict(payload, url=payload.get('url') or url), ok, self.sidecar(payload.get('text_file')))
        if code != 0:
            verdict = payload.get('verdict') or 'error'
            reason = payload.get('reason') or (raw.strip()[:200] if not payload else '')
            return 'fetch failed (exit {}): {} - {}'.format(code, verdict, reason).strip(' -')
        lines = ['fetched: {}{}'.format(payload.get('url', ''), ' (via plug-in {})'.format(plugin) if plugin else '')]
        for key in ('title', 'date', 'chars', 'text_file'):
            if payload.get(key):
                lines.append('{}: {}'.format(key, payload[key]))
        for label in ('find', 'relevant'):
            if payload.get(label):
                lines.append('{}:'.format('passages' if label == 'find' else 'most relevant'))
                lines += ['- ' + (p if isinstance(p, str) else json.dumps(p, ensure_ascii=False))
                          for p in payload[label]]
        if payload.get('outline'):
            lines.append('headings (nothing matched your terms):')
            lines += ['- ' + (h if isinstance(h, str) else json.dumps(h, ensure_ascii=False))
                      for h in payload['outline'][:25]]
        if payload.get('next') and 'saved' in str(payload['next']):
            lines.append('next: ' + str(payload['next']))
        return '\n'.join(lines)

    def tool_platform(self, args):
        name = str(args.get('on') or '').strip()
        if name == 'list':
            code, out, err = run_tool([sys.executable, os.path.join(HERE, 'platforms.py'), 'list'], 30, self.env)
            return out.strip() or err.strip()[:300]
        query = str(args.get('query') or '').strip()
        if not name or not query:
            return 'error: give "on" (a platform name, or "list") and "query"'
        limit = args.get('limit') if isinstance(args.get('limit'), int) else 10
        argv = [sys.executable, os.path.join(HERE, 'platforms.py'), 'search', '--on', name, '--query', query,
                '--limit', str(max(1, min(limit, MAX_LEADS)))]
        if args.get('since'):
            argv += ['--since', str(args['since'])]
        code, out, err = run_tool(argv, self.tool_timeout(60), self.env)
        if code != 0:
            return 'platform failed (exit {}): {}'.format(code, (err.strip() or 'no output')[:300])
        try:
            results = json.loads(out).get('results') or []
        except (ValueError, AttributeError):
            return 'platform failed: unreadable output'
        lines = []
        for number, item in enumerate(results[:MAX_LEADS], 1):
            if not isinstance(item, dict) or not item.get('url'):
                continue
            self.platform_keys.add(canonicalize(item['url']))
            head = '{:>2}. {}'.format(number, ' '.join(str(item.get('title') or item['url']).split())[:160])
            if item.get('date'):
                head += ' ({})'.format(item['date'])
            lines += [head, '    ' + item['url']]
            if item.get('snippet'):
                lines.append('    "{}"'.format(' '.join(str(item['snippet']).split())[:300]))
        return '\n'.join(lines) or 'platform: no results'

    def call_tool(self, turn):
        handler = {'search': self.tool_search, 'fetch': self.tool_fetch, 'platform': self.tool_platform}
        text = handler[turn['tool']](turn['args'])
        return clip(self.redact(text), self.args.max_output)

    # -- what comes back ----------------------------------------------------------

    def source(self, item):
        """The returned object with what this run knows put over what the model
        says, or None when no tool ever returned the URL."""
        key = canonicalize(item['url'])
        page = self.pages.get(key)
        item = dict(item, angle=self.angle)
        if page:
            item.update(opened=bool(page['ok']), status='ok' if page['ok'] else 'blocked', via='direct',
                        fetch_json=page['fetch_json'])
        elif key in self.platform_keys:
            item.update(opened=True, via='api', fetch_json='')
            item['status'] = item.get('status') if item.get('status') in ('ok', 'blocked') else 'ok'
        elif key in self.lead_keys:
            item.update(opened=False, via='serp', status='ok', fetch_json='')
        else:
            return None
        return item

    def finalise(self, objects, notes):
        sources, others, gaps, dropped = [], [], [], 0
        for item in objects:
            if isinstance(item.get('gaps'), list):
                gaps += [str(g) for g in item['gaps'] if str(g).strip()]
            elif 'url' in item:
                kept = self.source(item) if isinstance(item['url'], str) and item['url'].strip() else None
                if kept is None:
                    dropped += 1
                else:
                    sources.append(kept)
            else:
                others.append(dict(item, angle=self.angle))
        if dropped:
            notes.append('{} returned URL(s) were dropped: no tool in this run had returned them'.format(dropped))
        if not gaps:
            gaps = ['local run ended without reporting gaps']
        return sources + others + [{'gaps': gaps + notes}]

    def forced_final(self):
        self.messages.append({'role': 'user', 'content': 'You are out of steps. Reply now with the final tool, '
                              'using only what you have found. Put what you could not establish in gaps.'})
        reply = self.chat()
        turn, _ = parse_turn(reply)
        if turn and turn['tool'] == 'final':
            return result_objects(turn['args'].get('results'))
        return None

    def loop(self):
        """(status, detail, objects or None). Status: done, steps, timeout, budget, unreachable."""
        self.messages = [{'role': 'system', 'content': PROTOCOL},
                         {'role': 'user', 'content': brief.build_brief(
                             self.angle, self.args.effort, self.args.date, None, self.args.tsv)}]
        streak = False
        while True:
            if self.over_budget():
                return 'budget', ', '.join(self.over_budget()), None
            if time.monotonic() >= self.deadline:
                return 'timeout', '{}s'.format(self.args.timeout), None
            if self.steps >= self.args.max_steps:
                try:
                    objects = self.forced_final() if not self.over_budget() and \
                        time.monotonic() < self.deadline else None
                except Unreachable:
                    objects = None
                return 'steps', str(self.args.max_steps), objects
            try:
                reply = self.chat()
            except Unreachable as exc:
                return 'unreachable', str(exc), None
            self.messages.append({'role': 'assistant', 'content': reply})
            turn, why = parse_turn(reply)
            if turn is not None and turn['tool'] == 'final':
                objects = result_objects(turn['args'].get('results'))
                if objects is not None:
                    self.steps += 1
                    return 'done', '', objects
                turn, why = None, '"results" must be a list of JSON objects.'
            if turn is None:
                if streak:
                    self.steps += 1       # the second malformed turn in a row costs a step
                streak = True
                self.messages.append({'role': 'user', 'content': CORRECTION.replace('{why}', why)})
                continue
            streak = False
            self.steps += 1
            self.messages.append({'role': 'user', 'content': 'TOOL RESULT ({}):\n{}'.format(
                turn['tool'], self.call_tool(turn))})


def scratch_for(run_id):
    folder = os.path.join(os.environ.get('TMPDIR', '/tmp'), 'legwork', run_id)
    os.makedirs(folder, exist_ok=True)
    return folder


def _date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        raise argparse.ArgumentTypeError('expected YYYY-MM-DD, got {!r}'.format(value))


def parse_args(argv):
    parser = argparse.ArgumentParser(prog='localrun.py', description=__doc__.split('\n')[1].strip())
    parser.add_argument('--angle', required=True)
    parser.add_argument('--effort', required=True, choices=('narrow', 'comparison'))
    parser.add_argument('--tsv', required=True, help="the run's fetch log")
    parser.add_argument('--rung', required=True, type=int, help='an `openai` rung of the ladder')
    parser.add_argument('--config', default=None)
    parser.add_argument('--date', type=_date, default=None, help='defaults to today in UTC')
    parser.add_argument('--max-steps', dest='max_steps', type=int, default=30)
    parser.add_argument('--timeout', type=float, default=900.0, help='wall-clock seconds for the whole run')
    parser.add_argument('--max-output', dest='max_output', type=int, default=6000,
                        help='characters of tool output sent back to the model')
    parser.add_argument('--context-chars', dest='context_chars', type=int, default=60000,
                        help='older tool output is removed above this much conversation')
    parser.add_argument('--out', default=None, help='where to write the returns (default: stdout)')
    args = parser.parse_args(argv)
    if not ' '.join(args.angle.split()):
        parser.error('--angle must not be empty')
    for name in ('max_steps', 'max_output', 'context_chars'):
        if getattr(args, name) < 1:
            parser.error('--{} must be at least 1'.format(name.replace('_', '-')))
    if args.timeout <= 0:
        parser.error('--timeout must be above 0')
    args.date = args.date or datetime.now(timezone.utc).strftime('%Y-%m-%d')
    return args


def pick_rung(cfg, number):
    """(rung, error message)."""
    if number in cfg.excluded_rungs:
        return None, ('profile {} refuses rung {}: it is not a local rung, and nothing may leave the local '
                      'network'.format(cfg.profile, number))
    rung = cfg.rung(number)
    if rung is None:
        return None, 'rung {} does not exist (the ladder has {})'.format(
            number, ', '.join(str(n) for n in cfg.numbers()))
    if rung.kind != 'openai':
        return None, ('rung {} is kind "{}": the host agent runs it as a subagent. localrun.py runs '
                      '"openai" rungs only'.format(number, rung.kind))
    if cfg.profile_knobs.get('local_only') and not rung.local:
        return None, 'profile {} refuses rung {}: it is not a local rung'.format(cfg.profile, number)
    return rung, ''


def main(argv=None):
    args = parse_args(argv)
    started = time.monotonic()
    try:
        cfg = configmod.load(args.config)
    except configmod.ConfigError as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2
    rung, problem = pick_rung(cfg, args.rung)
    if rung is None:
        print('error: {}'.format(problem), file=sys.stderr)
        return 2

    key = os.environ.get(rung.api_key_env, '') if rung.api_key_env else ''
    run_id = os.environ.get('LEGWORK_RUN_ID') or 'localrun-{}'.format(os.getpid())
    env = dict(os.environ, LEGWORK_RUN_ID=run_id)
    if rung.api_key_env:
        env.pop(rung.api_key_env, None)
    try:
        found = providers.load(cfg, explicit=args.config is not None, env=env)
    except providers.Untrusted as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2
    runner = Runner(cfg, rung, args, key, found, env, scratch_for(run_id), started)

    status, detail, objects = 'error', '', None
    try:
        status, detail, objects = runner.loop()
    except (OSError, brief.TemplateChanged) as exc:
        print('error: {}'.format(runner.redact(str(exc))), file=sys.stderr)
        return 2
    finally:
        components.try_record(
            args.tsv, component='localrun', role='retrieval', rung=rung.number, model=rung.name,
            angle=runner.angle, tokens_in=runner.tokens_in, tokens_out=runner.tokens_out,
            cash=round(runner.cash, 6), note='steps={} status={}'.format(runner.steps, status))

    notes = list(runner.plugin_gaps)
    reported = sum(1 for page in runner.page_records if page['ok'])
    if status == 'steps':
        notes.append('local run stopped at the step cap ({}){}'.format(
            detail, '' if objects else ' without a final answer'))
    elif status == 'timeout':
        notes.append('local run stopped at the wall-clock limit ({}) without a final answer'.format(detail))
    elif status == 'budget':
        notes.append('local run stopped: the {} budget is spent'.format(detail))
    elif status == 'unreachable':
        notes.append('local model unreachable ({}) after {} step(s)'.format(detail, runner.steps))
    if objects is None and reported:
        notes.append('{} page(s) were fetched and saved but never reported'.format(reported))
    output = runner.finalise(objects or [], notes)
    text = runner.redact('\n'.join(json.dumps(o, ensure_ascii=False) for o in output) + '\n')

    if args.out:
        with open(args.out, 'w', encoding='utf-8') as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)

    summary = 'localrun: {} - {} step(s), {} tokens, ${:.4f}'.format(
        status, runner.steps, runner.tokens_in + runner.tokens_out, runner.cash)
    over = runner.over_budget()
    if status == 'unreachable':
        print('{}\nerror: the model on rung {} could not be reached ({}). Escalate: run this angle one rung '
              'up.'.format(summary, rung.number, runner.redact(detail)), file=sys.stderr)
        return 4
    if over or status == 'budget':
        print('{}\nbudget spent ({}): what exists is written. Stop gathering and report a partial '
              'answer.'.format(summary, ', '.join(over) or detail), file=sys.stderr)
        return 3
    print(summary, file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())

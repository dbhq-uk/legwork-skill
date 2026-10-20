#!/usr/bin/env python3
"""
providers.py - search and fetch plug-ins named in legwork.toml.

    providers.py list   [--config PATH]
    providers.py search --query Q [--name N] [--config PATH]
    providers.py fetch  URL [--name N] [--find TERM ...] [--config PATH]

    import providers
    found = providers.load(cfg, explicit=False)     # raises Untrusted
    leads, gaps = found.search('query')
    payload, code = found.fetch('https://...', find=['term'])

A plug-in is a command, from a [[providers.plugin]] entry. It prints JSON lines:

    search   {"url": "...", "title": "...", "snippet": "..."}
    fetch    {"url": "...", "status": 200, "text": "..."}

`{query}` or `{url}` in the command is replaced inside ONE argv item. The command
runs with shell=False, so a query holding `;` or `$(...)` is only text.

What a plug-in returns is not trusted further than that:

  - A search result is a lead. Whatever else a line carries ("opened", "verified")
    is dropped. The caller opens a page with fetch.py before quoting it.
  - A fetched page is saved to disk by fetch.py's own writer, under the URL that
    was asked for, and logged like any page; the quote check runs on that text.
    The plug-in cannot mark a page opened or a quote verified.
  - A plug-in that fails, hangs or prints too much is a gap in the run, never a
    crash. Output beyond --max-bytes (default 200 KB) is cut.

Trust gate: a legwork.toml in a cloned repository could name any command. Plug-ins
run only when the config was passed with --config, or its sha256 is a line in
~/.dbhq/legwork/trusted-configs (`config.py trust --config PATH` adds it).
Otherwise: exit 2 with that instruction. In the local_only profile only a plug-in
marked `local = true` runs.

Exit codes: 0 done (gaps included), 1 fetch error, 2 not trusted / bad config /
no such plug-in, 3 fetch blocked, 4 fetch content unusable, 5 address refused.

Stdlib only. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config as configmod  # noqa: E402
import fetch  # noqa: E402

DEFAULT_CAP = 200 * 1024     # bytes of stdout read from one plug-in
MAX_LEADS = 50               # leads kept from one plug-in
PLACEHOLDER = {'search': '{query}', 'fetch': '{url}'}
_TOKEN = re.compile(r'\{(query|url)\}')


class Untrusted(Exception):
    """The config names commands and has not been trusted. The message says how."""


def trust_message(source):
    return ('{} names provider commands, and it is neither passed with --config nor trusted. Read it, then '
            'run: python3 {} trust --config {}   (or pass --config {} to this command)'.format(
                source, os.path.join(HERE, 'config.py'), source, source))


def check_trust(cfg, explicit):
    """Raise Untrusted unless plug-ins from this config may run."""
    if not cfg.providers or explicit or cfg.source == configmod.BUILTIN:
        return
    if not configmod.is_trusted(cfg.source):
        raise Untrusted(trust_message(cfg.source))


def plugins(cfg, kind, explicit=False):
    """The plug-ins of one kind that may run now. Raises Untrusted."""
    check_trust(cfg, explicit)
    local_only = bool(cfg.profile_knobs.get('local_only'))
    return [p for p in cfg.providers if p.kind == kind and (p.local or not local_only)]


# ---------------------------------------------------------------------------
# Running a command
# ---------------------------------------------------------------------------


def build_argv(command, **values):
    """The argv for a command template. The command is a list, or a string split
    with shlex BEFORE any value goes in, so a value is never re-split or parsed
    by a shell. Each value lands inside the one item that held its placeholder."""
    parts = shlex.split(command) if isinstance(command, str) else list(command)
    clean = {key: str(value).replace('\x00', '') for key, value in values.items()}
    return [_TOKEN.sub(lambda m: clean.get(m.group(1), m.group(0)), part) for part in parts]


def _kill(proc):
    try:
        if os.name == 'posix':
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (OSError, ProcessLookupError):
        pass


def run_command(argv, cwd=None, timeout=60.0, cap=DEFAULT_CAP, env=None):
    """(stdout bytes, status, detail). status: ok, timeout, capped or error.

    stdin is closed and stderr is dropped. The read is bounded, so a plug-in
    that prints without end is stopped at `cap` bytes rather than held in memory.
    """
    kwargs = {'start_new_session': True} if os.name == 'posix' else {}
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, shell=False, cwd=cwd, env=env, **kwargs)
    except (OSError, ValueError) as exc:
        return b'', 'error', 'cannot start: {}'.format(getattr(exc, 'strerror', None) or type(exc).__name__)
    chunks, size, flags = [], [0], {'capped': False}

    def pump():
        fd = proc.stdout.fileno()
        while True:
            try:
                data = os.read(fd, 65536)
            except OSError:
                return
            if not data:
                return
            room = cap - size[0]
            if len(data) > room:
                chunks.append(data[:max(room, 0)])
                flags['capped'] = True
                _kill(proc)
                return
            chunks.append(data)
            size[0] += len(data)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    reader.join(timeout)
    timed_out = reader.is_alive()
    if not timed_out and not flags['capped']:
        try:
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
    if timed_out or flags['capped']:
        _kill(proc)
    reader.join(5)
    proc.wait()
    try:
        proc.stdout.close()
    except OSError:
        pass
    out = b''.join(chunks)
    if timed_out:
        return out, 'timeout', 'no answer in {:g}s'.format(timeout)
    if flags['capped']:
        return out, 'capped', 'output cut at {} bytes'.format(cap)
    if proc.returncode != 0:
        return out, 'error', 'exit {}'.format(proc.returncode)
    return out, 'ok', ''


# ---------------------------------------------------------------------------
# What a plug-in may return
# ---------------------------------------------------------------------------


def _lines(raw):
    """(objects, bad): each JSON-object line of the output, and how many lines were not."""
    objects, bad = [], 0
    for line in raw.decode('utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(value, dict):
            objects.append(value)
        else:
            bad += 1
    return objects, bad


def _text(value, limit):
    return ' '.join(str(value or '').split())[:limit]


def parse_search(raw, name, limit=MAX_LEADS):
    """(leads, bad). A lead is exactly url, title, snippet and the plug-in's name;
    every other field a line carries is dropped, "opened" and "verified" included."""
    objects, bad = _lines(raw)
    leads, seen = [], set()
    for item in objects:
        url = item.get('url')
        if not isinstance(url, str) or not url.lower().startswith(('http://', 'https://')):
            bad += 1
            continue
        if url in seen:
            continue
        seen.add(url)
        leads.append({'url': url, 'title': _text(item.get('title'), 200),
                      'snippet': _text(item.get('snippet'), 400), 'provider': name})
    return leads[:limit], bad


def _verdict(status, text):
    """(verdict, reason) from a plug-in's status, through fetch.py's own judgement."""
    if isinstance(status, str) and status.strip().isdigit():
        status = int(status)
    if isinstance(status, bool):
        status = None
    if isinstance(status, str):
        word = status.strip().lower()
        if word == 'ok':
            return fetch.classify(text, 200)
        if word in ('blocked', 'missing', 'shell'):
            return word, 'reported by the plug-in'
        return 'error', 'the plug-in reported status {!r}'.format(word[:40])
    if isinstance(status, int):
        return fetch.classify(text, status)
    return 'error', 'the plug-in gave no status'


# ---------------------------------------------------------------------------
# The configured plug-ins
# ---------------------------------------------------------------------------


class Providers:
    def __init__(self, cfg, explicit=False, cap=DEFAULT_CAP, env=None):
        self.cap = cap
        self.env = env   # None: the plug-in inherits this process's environment
        self.cwd = os.path.dirname(os.path.abspath(cfg.source)) if cfg.source != configmod.BUILTIN else None
        self.search_plugins = plugins(cfg, 'search', explicit)
        self.fetch_plugins = plugins(cfg, 'fetch', explicit)

    def _run(self, plugin, kind, value):
        parts = shlex.split(plugin.command) if isinstance(plugin.command, str) else list(plugin.command)
        if not any(PLACEHOLDER[kind] in part for part in parts):
            return b'', 'error', 'the command has no {}'.format(PLACEHOLDER[kind])
        argv = build_argv(plugin.command, **{PLACEHOLDER[kind][1:-1]: value})
        return run_command(argv, self.cwd, plugin.timeout, self.cap, self.env)

    def search(self, query, name=None, limit=MAX_LEADS):
        """(leads, gaps) from every search plug-in, or the one called `name`."""
        leads, gaps = [], []
        for plugin in self.search_plugins:
            if name and plugin.name != name:
                continue
            raw, status, detail = self._run(plugin, 'search', query)
            if status in ('timeout', 'error'):
                gaps.append('search plug-in {} failed ({}); its results are missing'.format(plugin.name, detail))
                continue
            found, bad = parse_search(raw, plugin.name, limit)
            leads += found
            if status == 'capped':
                gaps.append('search plug-in {} printed more than {} bytes; the rest was cut'.format(
                    plugin.name, self.cap))
            if bad:
                gaps.append('search plug-in {}: {} output line(s) ignored (not a url, title, snippet '
                            'lead)'.format(plugin.name, bad))
        return leads, gaps

    def fetch(self, url, find=(), name=None, out=None, window=300, max_hits=5):
        """(payload, exit code): fetch.py's own result shape, for a page a plug-in returned.

        The text is written by fetch.write_outputs under the requested URL, so the
        caller logs it with `sources.py log --from-fetch` and the quote is checked
        against it like any other page.
        """
        if urlsplit(url).scheme not in ('http', 'https') or configmod.host_is_private(urlsplit(url).hostname):
            return {'url': url, 'verdict': 'refused', 'reason': 'not a public http(s) address',
                    'next': 'nothing - do not fetch this address by any route'}, 5
        chosen = [p for p in self.fetch_plugins if not name or p.name == name]
        if not chosen:
            return {'url': url, 'verdict': 'error', 'reason': 'no fetch plug-in{}'.format(
                ' called ' + name if name else '')}, 1
        last = ({'url': url, 'verdict': 'error', 'reason': 'no fetch plug-in answered'}, 1)
        for plugin in chosen:
            raw, status, detail = self._run(plugin, 'fetch', url)
            if status != 'ok':
                last = ({'url': url, 'verdict': 'error', 'plugin': plugin.name,
                         'reason': 'fetch plug-in {} failed ({})'.format(plugin.name, detail)}, 1)
                continue
            objects, _ = _lines(raw)
            page = next((o for o in objects if isinstance(o.get('text'), str)), None)
            if page is None:
                last = ({'url': url, 'verdict': 'error', 'plugin': plugin.name,
                         'reason': 'fetch plug-in {} returned no text'.format(plugin.name)}, 4)
                continue
            text = fetch._tidy(page['text'])
            verdict, reason = _verdict(page.get('status'), text)
            out_path = out or fetch.default_out_path(url)
            payload = {
                'url': url, 'final_url': url, 'http_status': page.get('status') if isinstance(
                    page.get('status'), int) else None, 'content_type': 'text/plain',
                'title': _text(page.get('title'), 200), 'date': '', 'last_modified': '', 'canonical': '',
                'chars': len(text), 'text_file': out_path, 'numbers': len(fetch.extract_numbers(text)),
                'verdict': verdict, 'reason': reason, 'plugin': plugin.name,
                'find': fetch.find_windows(text, list(find), window, max_hits) if find else [],
            }
            fetch.write_outputs(out_path, text, dict(payload, outline=[]))
            if verdict == 'ok':
                return payload, 0
            payload['next'] = 'try another plug-in, or WebFetch'
            last = (payload, 3)
        return last


def load(cfg, explicit=False, cap=DEFAULT_CAP, env=None):
    """The usable plug-ins of a config. Raises Untrusted."""
    return Providers(cfg, explicit, cap, env)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(prog='providers.py', description=__doc__.split('\n')[1].strip())
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('list', 'search', 'fetch'):
        p = sub.add_parser(name)
        p.add_argument('--config', default=None, help='path to legwork.toml (default: discover). '
                       'Passing it is what makes its plug-ins trusted')
        p.add_argument('--max-bytes', type=int, default=DEFAULT_CAP, help='stdout read from one plug-in')
        if name != 'list':
            p.add_argument('--name', default=None, help='run only the plug-in with this name')
    sub.choices['search'].add_argument('--query', required=True)
    sub.choices['fetch'].add_argument('url')
    sub.choices['fetch'].add_argument('--find', action='append', default=[], metavar='TERM')
    sub.choices['fetch'].add_argument('--out', default=None, help='where to write the page text')
    args = parser.parse_args(argv)
    try:
        cfg = configmod.load(args.config)
        found = load(cfg, explicit=args.config is not None, cap=max(1, args.max_bytes))
    except configmod.ConfigError as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2
    except Untrusted as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2
    if args.command == 'list':
        print(json.dumps([{'name': p.name, 'kind': p.kind, 'local': p.local, 'timeout': p.timeout}
                          for p in found.search_plugins + found.fetch_plugins]))
        return 0
    if args.name and args.name not in [p.name for p in found.search_plugins + found.fetch_plugins]:
        print('error: no usable plug-in called {!r}'.format(args.name), file=sys.stderr)
        return 2
    if args.command == 'search':
        leads, gaps = found.search(args.query, args.name)
        print(json.dumps({'leads': leads, 'gaps': gaps}, ensure_ascii=False))
        return 0
    payload, code = found.fetch(args.url, args.find, args.name, args.out)
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())

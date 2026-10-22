#!/usr/bin/env python3
"""
config.py - the one project config file, legwork.toml, read and validated.

    config.py show  [--config PATH]    the resolved config as JSON (no key values)
    config.py check [--config PATH]    exit 0 if it is valid, 2 if not
    config.py trust [--config PATH]    print the file, then trust its hash (see below)

    import config
    cfg = config.load()                # explicit path, $LEGWORK_CONFIG,
                                       # legwork.toml up to the git root, else built-in

The file is described in reference/ladder.md and nowhere else.

Two promises, enforced here rather than written down:

  - The core checks (source log, quote check, independence check, gate, receipt
    line) cannot be configured. Any key that tries - a [core] table, a key named
    for one of them, or a skip_/disable_/no_ prefix - is refused.
  - Validation fails closed. An unknown key, a bad value, a rung that does not
    exist or a secret written into the file raises ConfigError, and the CLI
    exits 2. A typo never becomes a quiet default.

A provider plug-in names a command. A legwork.toml that arrives in a cloned
repository must not be able to run one, so providers.py runs plug-ins only from a
config passed with --config, or one whose sha256 is a line in the user's trust
file. `trust` appends that line. It asks nothing: the file is printed first, so
the reader sees what they are trusting, and any later edit changes the hash.

Exit codes: 0 valid, 2 invalid or unreadable.

Stdlib only. Runs on any python3 >= 3.9.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from urllib.parse import urlparse

import toml_lite

FILE_NAME = 'legwork.toml'
BUILTIN = 'built-in'
KINDS = ('claude', 'openai', 'codex')
ROLES = ('framing', 'retrieval', 'challenge', 'synthesis')
SHAPES = ('list', 'primary', 'comparison', 'narrow')


class ConfigError(Exception):
    """The config is not valid. The message names the key."""


class Section(dict):
    """A dict that also answers to attribute access: cfg.routing.list_start."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)


@dataclass(frozen=True)
class Rung:
    number: int
    name: str
    kind: str
    model: str
    endpoint: str = ''
    api_key_env: str = ''
    price_in: float = 0.0     # per million input tokens
    price_out: float = 0.0    # per million output tokens
    local: bool = False
    max_concurrency: int = 1


# Prices are list prices per million tokens, checked 22 October 2026. They only
# drive the cash budget and the receipt line; set your own in the file.
BUILTIN_RUNGS = (
    Rung(1, 'haiku', 'claude', 'haiku', price_in=0.1, price_out=0.5),
    Rung(2, 'sonnet', 'claude', 'sonnet', price_in=2.0, price_out=10.0),
    Rung(3, 'opus', 'claude', 'opus', price_in=4.0, price_out=20.0),
)

ROUTING_DEFAULTS = {
    'list_start': 2, 'primary_start': 2, 'comparison_start': 2, 'narrow_start': 'lowest',
    'unsure_probability': 0.6, 'deep_floor_bonus': 1,
}
ESCALATION_DEFAULTS = {
    'min_checked_quotes': 2, 'min_entities': 3, 'weak_below': 0.4, 'max_escalations_per_angle': 1,
}

# A profile is a set of knobs. start_offset moves the routed start rung along the
# ladder; min_start raises it to at least that rung; max_escalation_rung stops
# escalation there. local_only keeps only local rungs and switches off Jev, Bright
# Data and Exa.
PROFILE_DEFAULT = {'start_offset': 0, 'min_start': None, 'max_escalation_rung': None,
                   'local_only': False, 'jev': True, 'network_search': True}
BUILTIN_PROFILES = {
    'default': {},
    'cheap': {'start_offset': -1, 'max_escalation_rung': 2},
    'thorough': {'min_start': 2},
    'local_only': {'local_only': True, 'jev': False, 'network_search': False},
}
PROFILE_KEYS = tuple(PROFILE_DEFAULT) + ('extends',)

TOP_KEYS = ('profile', 'roles', 'rungs', 'routing', 'escalation', 'budget', 'providers', 'profiles')
RUNG_KEYS = ('number', 'name', 'kind', 'model', 'endpoint', 'api_key_env', 'price_in', 'price_out',
             'local', 'max_concurrency')
PROVIDER_KEYS = ('name', 'kind', 'command', 'local', 'timeout')
PROVIDER_KINDS = ('search', 'fetch')

CORE_MESSAGE = ('the core checks (source log, quote check, independence check, gate, receipt line) '
                'cannot be configured')

_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]*\Z')
_ENV_NAME = re.compile(r'[A-Z_][A-Z0-9_]*\Z')
_SECRET_KEY = re.compile(r'(?:^|_)(?:api_?key|apikey|key|token|secret|password|passwd|credentials?|'
                         r'bearer|auth|authorization)\Z')
_CORE_TOKENS = frozenset(('gate', 'gates', 'receipt', 'receipts', 'independence', 'core'))
_CORE_PREFIXES = frozenset(('skip', 'disable', 'disabled', 'no', 'without'))
_SHARED_ADDRESS_SPACE = ipaddress.ip_network('100.64.0.0/10')


# ---------------------------------------------------------------------------
# Key scan - the two rules that apply to every key in the file
# ---------------------------------------------------------------------------


def _normal(key):
    return re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', str(key)).lower().replace('-', '_')


def _is_core_key(key):
    k = _normal(key)
    tokens = k.split('_')
    squashed = k.replace('_', '')
    return bool(set(tokens) & _CORE_TOKENS or tokens[0] in _CORE_PREFIXES
                or 'sourcelog' in squashed or 'quotecheck' in squashed)


def _scan_keys(node, where=''):
    """Refuse core-check keys and credentials anywhere in the file."""
    if isinstance(node, dict):
        for key, value in node.items():
            path = '{}.{}'.format(where, key) if where else str(key)
            if _is_core_key(key):
                raise ConfigError('{}: {}'.format(path, CORE_MESSAGE))
            if _SECRET_KEY.search(_normal(key)):
                raise ConfigError('{}: a key or token must never be written in the config; name an '
                                  'environment variable with api_key_env instead'.format(path))
            _scan_keys(value, path)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _scan_keys(value, '{}[{}]'.format(where, index))


# ---------------------------------------------------------------------------
# Value validators
# ---------------------------------------------------------------------------


def _table(value, where):
    if not isinstance(value, dict):
        raise ConfigError('{}: must be a table'.format(where))
    return value


def _only(table, allowed, where):
    for key in table:
        if key not in allowed:
            raise ConfigError('{}: unknown key (allowed: {})'.format(
                '{}.{}'.format(where, key) if where else key, ', '.join(allowed)))


def _string(value, where, allow_empty=False):
    if not isinstance(value, str) or (not value.strip() and not allow_empty):
        raise ConfigError('{}: must be a non-empty string'.format(where))
    return value


def _boolean(value, where):
    if not isinstance(value, bool):
        raise ConfigError('{}: must be true or false'.format(where))
    return value


def _integer(value, where, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError('{}: must be a whole number'.format(where))
    if value < minimum:
        raise ConfigError('{}: must be at least {}'.format(where, minimum))
    return value


def _number(value, where, minimum=0.0, maximum=None, exclusive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError('{}: must be a number'.format(where))
    if exclusive and value <= minimum:
        raise ConfigError('{}: must be above {}'.format(where, minimum))
    if value < minimum:
        raise ConfigError('{}: must not be below {}'.format(where, minimum))
    if maximum is not None and value > maximum:
        raise ConfigError('{}: must be at most {}'.format(where, maximum))
    return float(value)


def host_is_private(host):
    """Loopback, private, link-local or shared-address-space (100.64.0.0/10) address, or localhost. A name
    other than localhost cannot be judged without DNS, so it is not private."""
    host = (host or '').strip('[]').lower()
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.version == 4 and address in _SHARED_ADDRESS_SPACE:
        return True
    return address.is_loopback or address.is_private or address.is_link_local


def _endpoint(value, where):
    _string(value, where)
    parsed = urlparse(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ConfigError('{}: must be an http or https URL such as http://127.0.0.1:8000/v1'.format(where))
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ConfigError('{}: must not carry a user, password or query; a key goes in the environment '
                          'variable named by api_key_env'.format(where))
    return value


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


def _rung(entry, index):
    where = 'rungs[{}]'.format(index)
    _table(entry, where)
    _only(entry, RUNG_KEYS, where)
    for required in ('number', 'kind', 'model'):
        if required not in entry:
            raise ConfigError('{}.{}: required'.format(where, required))
    number = _integer(entry['number'], where + '.number')
    kind = entry['kind']
    if kind not in KINDS:
        raise ConfigError('{}.kind: unknown kind {!r} (one of: {})'.format(where, kind, ', '.join(KINDS)))
    model = _string(entry['model'], where + '.model')
    name = _string(entry.get('name', 'local' if number == 0 else 'rung{}'.format(number)), where + '.name')
    if not _NAME.match(name) or name == 'ladder':
        raise ConfigError('{}.name: must be a plain name (letters, digits, - and _) and not "ladder"'.format(where))
    endpoint = ''
    if kind == 'openai':
        if 'endpoint' not in entry:
            raise ConfigError('{}.endpoint: required for kind "openai"'.format(where))
        endpoint = _endpoint(entry['endpoint'], where + '.endpoint')
    elif 'endpoint' in entry or 'api_key_env' in entry:
        raise ConfigError('{}: endpoint and api_key_env belong to kind "openai" only'.format(where))
    api_key_env = ''
    if 'api_key_env' in entry:
        api_key_env = _string(entry['api_key_env'], where + '.api_key_env')
        if not _ENV_NAME.match(api_key_env):
            raise ConfigError('{}.api_key_env: must be the NAME of an environment variable (UPPER_CASE), '
                              'not the key itself'.format(where))
    price_in = _number(entry.get('price_in', 0.0), where + '.price_in')
    price_out = _number(entry.get('price_out', 0.0), where + '.price_out')
    if 'local' in entry:
        local = _boolean(entry['local'], where + '.local')
        if local and kind != 'openai':
            raise ConfigError('{}.local: only an "openai" rung can be local; "{}" is hosted'.format(where, kind))
    else:
        local = kind == 'openai' and host_is_private(urlparse(endpoint).hostname)
    concurrency = _integer(entry.get('max_concurrency', 1), where + '.max_concurrency', minimum=1)
    return Rung(number, name, kind, model, endpoint, api_key_env, price_in, price_out, local, concurrency)


def _rungs(raw):
    if raw is None:
        return list(BUILTIN_RUNGS)
    if not isinstance(raw, list) or not all(isinstance(e, dict) for e in raw):
        raise ConfigError('rungs: must be written as [[rungs]] tables')
    rungs = [_rung(entry, index) for index, entry in enumerate(raw)]
    numbers = [r.number for r in rungs]
    if len(set(numbers)) != len(numbers):
        dup = sorted(n for n in set(numbers) if numbers.count(n) > 1)
        raise ConfigError('rungs: duplicate rung number {}'.format(dup[0]))
    names = [r.name for r in rungs]
    if len(set(names)) != len(names):
        dup = sorted(n for n in set(names) if names.count(n) > 1)
        raise ConfigError('rungs: duplicate rung name {!r}'.format(dup[0]))
    # A file that defines only a local rung 0 keeps the built-in hosted rungs 1-3.
    if not any(n >= 1 for n in numbers):
        rungs += list(BUILTIN_RUNGS)
        numbers = [r.number for r in rungs]
    ordered = sorted(numbers)
    if ordered not in (list(range(0, len(ordered))), list(range(1, len(ordered) + 1))):
        raise ConfigError('rungs: rung numbers must run without gaps from 0 or from 1, got {}'.format(ordered))
    rung_zero = [r for r in rungs if r.number == 0]
    if rung_zero and not rung_zero[0].local:
        raise ConfigError('rungs[0]: rung 0 is the local rung; give it an endpoint on this machine or '
                          'network, or set local = true')
    return sorted(rungs, key=lambda r: r.number)


def _thresholds(raw, defaults, where, checks):
    table = _table(raw if raw is not None else {}, where)
    _only(table, tuple(defaults), where)
    out = Section(defaults)
    for key, value in table.items():
        out[key] = checks[key](value, '{}.{}'.format(where, key))
    return out


def _narrow_start(value, where):
    if value == 'lowest':
        return value
    return _integer(value, where)


def _routing(raw):
    return _thresholds(raw, ROUTING_DEFAULTS, 'routing', {
        'list_start': _integer, 'primary_start': _integer, 'comparison_start': _integer,
        'narrow_start': _narrow_start,
        'unsure_probability': lambda v, w: _number(v, w, 0.0, 1.0),
        'deep_floor_bonus': _integer,
    })


def _escalation(raw):
    return _thresholds(raw, ESCALATION_DEFAULTS, 'escalation', {
        'min_checked_quotes': _integer, 'min_entities': _integer,
        'weak_below': lambda v, w: _number(v, w, 0.0, 1.0),
        'max_escalations_per_angle': _integer,
    })


def _budget(raw):
    table = _table(raw if raw is not None else {}, 'budget')
    _only(table, ('max_tokens', 'max_cash'), 'budget')
    return Section(
        max_tokens=_integer(table['max_tokens'], 'budget.max_tokens', 1) if 'max_tokens' in table else None,
        max_cash=_number(table['max_cash'], 'budget.max_cash', 0.0, exclusive=True) if 'max_cash' in table else None)


def _profile_knobs(name, raw, known):
    where = 'profiles.{}'.format(name)
    table = _table(raw, where)
    _only(table, PROFILE_KEYS, where)
    parent = table.get('extends', 'default')
    if parent not in BUILTIN_PROFILES:
        raise ConfigError('{}.extends: must be a built-in profile ({})'.format(where, ', '.join(BUILTIN_PROFILES)))
    knobs = dict(known[parent])
    for key, value in table.items():
        if key == 'extends':
            continue
        if key in ('local_only', 'jev', 'network_search'):
            knobs[key] = _boolean(value, '{}.{}'.format(where, key))
        elif key == 'start_offset':
            if isinstance(value, bool) or not isinstance(value, int):
                raise ConfigError('{}.start_offset: must be a whole number'.format(where))
            knobs[key] = value
        else:
            knobs[key] = _integer(value, '{}.{}'.format(where, key))
    return knobs


def _profiles(raw):
    known = {name: dict(PROFILE_DEFAULT, **knobs) for name, knobs in BUILTIN_PROFILES.items()}
    table = _table(raw if raw is not None else {}, 'profiles')
    for name, entry in table.items():
        if name in BUILTIN_PROFILES:
            raise ConfigError('profiles.{}: a built-in profile cannot be redefined; pick another name'.format(name))
        if not _NAME.match(name):
            raise ConfigError('profiles.{}: not a plain name'.format(name))
        knobs = _profile_knobs(name, entry, known)
        if knobs['local_only']:
            for key in ('jev', 'network_search'):
                if entry.get(key) is True:
                    raise ConfigError('profiles.{}.{}: cannot be on while local_only is on; nothing may '
                                      'leave the local network'.format(name, key))
            knobs.update(jev=False, network_search=False)
        known[name] = knobs
    return known


def _providers(raw, local_only):
    if raw is None:
        return []
    table = _table(raw, 'providers')
    _only(table, ('plugin',), 'providers')
    entries = table.get('plugin', [])
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ConfigError('providers.plugin: must be written as [[providers.plugin]] tables')
    out, seen = [], set()
    for index, entry in enumerate(entries):
        where = 'providers.plugin[{}]'.format(index)
        _only(entry, PROVIDER_KEYS, where)
        for required in ('name', 'kind', 'command'):
            if required not in entry:
                raise ConfigError('{}.{}: required'.format(where, required))
        name = _string(entry['name'], where + '.name')
        if name in seen:
            raise ConfigError('{}.name: duplicate provider name {!r}'.format(where, name))
        seen.add(name)
        command = entry['command']
        if isinstance(command, list):
            if not command or not all(isinstance(c, str) and c.strip() for c in command):
                raise ConfigError('{}.command: must be a non-empty list of strings'.format(where))
        else:
            _string(command, where + '.command')
        kind = _string(entry['kind'], where + '.kind')
        if kind not in PROVIDER_KINDS:
            raise ConfigError('{}.kind: unknown kind {!r} (one of: {})'.format(
                where, kind, ', '.join(PROVIDER_KINDS)))
        provider = Section(name=name, kind=kind, command=command,
                           local=_boolean(entry.get('local', False), where + '.local'),
                           timeout=_number(entry.get('timeout', 60), where + '.timeout', 0.0, exclusive=True))
        if not (local_only and not provider.local):
            out.append(provider)
    return out


def _role_target(spec, where, by_number, by_name):
    """The rung a role spec names: None for "ladder"."""
    _string(spec, where)
    if spec == 'ladder':
        return None
    match = re.fullmatch(r'rung:(\d+)', spec)
    if match:
        if int(match.group(1)) not in by_number:
            raise ConfigError('{}: rung {} does not exist'.format(where, match.group(1)))
        return by_number[int(match.group(1))]
    if spec in by_name:
        return by_name[spec]
    raise ConfigError('{}: {!r} is not "ladder", "rung:N" or the name of a rung'.format(where, spec))


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


@dataclass
class Config:
    profile: str
    roles: dict
    rungs: list
    routing: Section
    escalation: Section
    budget: Section
    providers: list
    jev_allowed: bool
    network_search_allowed: bool
    source: str
    profile_knobs: Section
    excluded_rungs: list

    # -- the ladder ---------------------------------------------------------

    def numbers(self):
        return [r.number for r in self.rungs]

    @property
    def lowest(self):
        return self.rungs[0].number

    @property
    def top(self):
        return self.rungs[-1].number

    def rung(self, number):
        for r in self.rungs:
            if r.number == number:
                return r
        return None

    def index_at_or_above(self, number):
        """Ladder index of the first rung numbered `number` or more; the top
        when there is none. Rounding up is the careful direction."""
        for index, r in enumerate(self.rungs):
            if r.number >= number:
                return index
        return len(self.rungs) - 1

    def next_rung(self, number):
        """The rung an escalation from `number` goes to, or None at the top or
        at the profile's escalation limit."""
        limit = self.profile_knobs.get('max_escalation_rung')
        for r in self.rungs:
            if r.number > number:
                return None if limit is not None and r.number > limit else r
        return None

    def resolve_role(self, role):
        """The Rung a role runs on, or None when the role follows the ladder."""
        spec = self.roles[role]
        if spec == 'ladder':
            return None
        match = re.fullmatch(r'rung:(\d+)', spec)
        if match:
            return self.rung(int(match.group(1)))
        return next((r for r in self.rungs if r.name == spec), None)

    def to_dict(self, env=None):
        """Plain data for `show`. Names the environment variable behind a key
        and says whether it is set; never the value."""
        env = os.environ if env is None else env
        rungs = []
        for r in self.rungs:
            entry = asdict(r)
            if r.api_key_env:
                entry['api_key_present'] = bool(env.get(r.api_key_env))
            rungs.append(entry)
        return {
            'source': self.source, 'profile': self.profile, 'profile_knobs': dict(self.profile_knobs),
            'roles': dict(self.roles), 'rungs': rungs, 'excluded_rungs': list(self.excluded_rungs),
            'routing': dict(self.routing), 'escalation': dict(self.escalation),
            'budget': dict(self.budget), 'providers': [dict(p) for p in self.providers],
            'jev_allowed': self.jev_allowed, 'network_search_allowed': self.network_search_allowed,
        }


def build(data, source=BUILTIN):
    """A validated Config from parsed TOML. Raises ConfigError."""
    data = _table(data, 'the config')
    _scan_keys(data)
    _only(data, TOP_KEYS, '')

    profiles = _profiles(data.get('profiles'))
    name = _string(data.get('profile', 'default'), 'profile')
    if name not in profiles:
        raise ConfigError('profile: unknown profile {!r} (one of: {})'.format(name, ', '.join(sorted(profiles))))
    knobs = Section(profiles[name])
    local_only = knobs['local_only']

    defined = _rungs(data.get('rungs'))
    by_number = {r.number: r for r in defined}
    by_name = {r.name: r for r in defined}
    if local_only:
        kept = [r for r in defined if r.local]
        if not kept:
            raise ConfigError('profile: local_only needs at least one local rung (a [[rungs]] entry with an '
                              'endpoint on this machine or network); none is configured')
    else:
        kept = defined
    excluded = [r.number for r in defined if r not in kept]
    kept_numbers = {r.number for r in kept}

    raw_roles = _table(data.get('roles', {}), 'roles')
    _only(raw_roles, ROLES, 'roles')
    roles = {}
    for role in ROLES:
        if role in raw_roles:
            target = _role_target(raw_roles[role], 'roles.' + role, by_number, by_name)
            if target is not None and target.number not in kept_numbers:
                raise ConfigError('roles.{}: names rung {} ({}), which profile {!r} excludes'.format(
                    role, target.number, target.name, name))
            roles[role] = raw_roles[role]
        else:
            roles[role] = 'ladder' if role == 'retrieval' else 'rung:{}'.format(kept[-1].number)

    return Config(
        profile=name, roles=roles, rungs=kept,
        routing=_routing(data.get('routing')), escalation=_escalation(data.get('escalation')),
        budget=_budget(data.get('budget')), providers=_providers(data.get('providers'), local_only),
        jev_allowed=bool(knobs['jev']) and not local_only,
        network_search_allowed=bool(knobs['network_search']) and not local_only,
        source=source, profile_knobs=knobs, excluded_rungs=excluded)


def _git_root(start):
    here = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(here, '.git')):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def find(path=None, start_dir=None, env=None):
    """The config file to read, or None for the built-in default.

    Order: the explicit path, $LEGWORK_CONFIG, then legwork.toml in start_dir or
    any parent up to the git root. Outside a git repository only start_dir is
    searched, so a stray file in a home directory is never picked up.
    """
    env = os.environ if env is None else env
    for label, given in (('path', path), ('LEGWORK_CONFIG', env.get('LEGWORK_CONFIG'))):
        if given:
            if not os.path.isfile(given):
                raise ConfigError('{}: no such config file: {}'.format(label, given))
            return given
    start = os.path.abspath(start_dir or os.getcwd())
    root = _git_root(start)
    here = start
    while True:
        candidate = os.path.join(here, FILE_NAME)
        if os.path.isfile(candidate):
            return candidate
        if root is None or here == root:
            return None
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def load(path=None, start_dir=None, env=None):
    """The resolved Config. Raises ConfigError."""
    found = find(path, start_dir, env)
    if found is None:
        return build({}, BUILTIN)
    try:
        with open(found, encoding='utf-8') as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError('cannot read {}: {}'.format(found, exc))
    try:
        data = toml_lite.loads(text)
    except toml_lite.TomlError as exc:
        raise ConfigError('{}: {}'.format(found, exc))
    try:
        return build(data, found)
    except ConfigError as exc:
        raise ConfigError('{}: {}'.format(found, exc))


# ---------------------------------------------------------------------------
# Trust - a config in a cloned repository may name a command
# ---------------------------------------------------------------------------


def trust_path():
    """The user's trust file: one sha256 per line. HOME is read at call time."""
    return os.path.join(os.path.expanduser('~'), '.dbhq', 'legwork', 'trusted-configs')


def file_hash(path):
    with open(path, 'rb') as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def trusted_hashes():
    try:
        with open(trust_path(), encoding='utf-8') as handle:
            return {line.split()[0].lower() for line in handle if line.split() and not line.startswith('#')}
    except OSError:
        return set()


def is_trusted(path):
    """True when the file's current contents are in the trust file."""
    try:
        return file_hash(path) in trusted_hashes()
    except OSError:
        return False


def trust(path):
    """Append the file's hash to the trust file. Returns the hash."""
    digest = file_hash(path)
    if digest not in trusted_hashes():
        target = trust_path()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, 'a', encoding='utf-8') as handle:
            handle.write(digest + '\n')
    return digest


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(description='Show or check the legwork config.')
    sub = parser.add_subparsers(dest='command', required=True)
    for name, text in (('show', 'print the resolved config as JSON'), ('check', 'exit 0 if valid, 2 if not'),
                       ('trust', 'print the file and add its hash to the trust file')):
        p = sub.add_parser(name, help=text)
        p.add_argument('--config', default=None, help='path to legwork.toml (default: discover)')
    args = parser.parse_args(argv)
    try:
        cfg = load(args.config)
    except ConfigError as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 2
    if args.command == 'trust':
        if cfg.source == BUILTIN:
            print('error: there is no legwork.toml to trust', file=sys.stderr)
            return 2
        with open(cfg.source, encoding='utf-8') as handle:
            print(handle.read().rstrip('\n'))
        print('---')
        try:
            digest = trust(cfg.source)
        except OSError as exc:
            print('error: cannot write {}: {}'.format(trust_path(), exc), file=sys.stderr)
            return 2
        print('trusted: sha256 {} added to {}'.format(digest, trust_path()))
        return 0
    if args.command == 'check':
        print('ok: {} (profile {})'.format(cfg.source, cfg.profile))
    else:
        print(json.dumps(cfg.to_dict(), indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())

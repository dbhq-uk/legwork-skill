#!/usr/bin/env python3
"""
toml_lite.py - read legwork.toml on any python3 >= 3.9.

    from toml_lite import loads, TomlError
    data = loads(text)

`tomllib` ships with Python 3.11 and later, and is used whenever it can be
imported. Below that this small strict parser reads the subset the config
documents (reference/ladder.md):

  - comments, blank lines
  - [table], [a.b] and [[array.of.tables]] headers
  - key = value, with bare or quoted keys
  - strings (basic "..." with escapes, literal '...'), single line
  - integers, floats, booleans
  - arrays of those scalars, on one line or several, with comments and a
    trailing comma

Anything else raises TomlError with the line number: inline tables, nested
arrays, dates, dotted keys, multi-line strings, hex or octal numbers. A parser
that guessed would let a typo in a config file become a quiet default, and the
config is the one place a typo must not do that.

Stdlib only.
"""

from __future__ import annotations

import re

try:
    import tomllib
except ImportError:  # Python 3.9 and 3.10
    tomllib = None


class TomlError(ValueError):
    """The text is not valid TOML in the supported subset."""

    def __init__(self, message, line=None):
        self.line = line
        super().__init__('line {}: {}'.format(line, message) if line else message)


_BARE_KEY = re.compile(r'[A-Za-z0-9_-]+')
_INT = re.compile(r'[+-]?(?:0|[1-9](?:_?[0-9])*)\Z')
_FLOAT = re.compile(r'[+-]?(?:0|[1-9](?:_?[0-9])*)'
                    r'(?:\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?|[eE][+-]?[0-9](?:_?[0-9])*)\Z')
_TOKEN = re.compile(r'[^\s,\]\[{}#=]+')
_ESCAPES = {'b': '\b', 't': '\t', 'n': '\n', 'f': '\f', 'r': '\r', '"': '"', '\\': '\\'}


def loads(text):
    """Parse TOML text into a dict. Raises TomlError."""
    if tomllib is not None:
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise TomlError(str(exc))
    return parse_subset(text)


def parse_subset(text):
    """The strict parser, used when tomllib is missing. Public so tests can run
    it on any Python."""
    return _Parser(text).parse()


class _Parser:
    def __init__(self, text):
        self.text = (text or '').replace('\r\n', '\n')
        self.pos = 0
        self.root = {}
        self.current = self.root
        self.explicit = set()   # id() of tables a header defined
        self.table_arrays = set()  # id() of lists made by [[...]]

    # -- helpers ------------------------------------------------------------

    def line(self, pos=None):
        return self.text.count('\n', 0, self.pos if pos is None else pos) + 1

    def fail(self, message, pos=None):
        raise TomlError(message, self.line(pos))

    def skip_blank(self):
        while self.pos < len(self.text) and self.text[self.pos] in ' \t':
            self.pos += 1

    def end_of_line(self):
        """Only spaces and a comment may follow a statement on its line."""
        self.skip_blank()
        if self.pos < len(self.text) and self.text[self.pos] == '#':
            while self.pos < len(self.text) and self.text[self.pos] != '\n':
                self.pos += 1
        if self.pos < len(self.text):
            if self.text[self.pos] != '\n':
                self.fail('unexpected text after the statement')
            self.pos += 1

    # -- keys ---------------------------------------------------------------

    def key(self):
        self.skip_blank()
        if self.pos >= len(self.text):
            self.fail('expected a key')
        ch = self.text[self.pos]
        if ch == '"':
            return self.basic_string()
        if ch == "'":
            return self.literal_string()
        match = _BARE_KEY.match(self.text, self.pos)
        if not match:
            self.fail('expected a key')
        self.pos = match.end()
        return match.group(0)

    def key_path(self):
        parts = [self.key()]
        while True:
            self.skip_blank()
            if self.pos < len(self.text) and self.text[self.pos] == '.':
                self.pos += 1
                parts.append(self.key())
            else:
                return parts

    # -- values -------------------------------------------------------------

    def basic_string(self):
        start = self.pos
        if self.text.startswith('"""', self.pos):
            self.fail('multi-line strings are not supported')
        self.pos += 1
        out = []
        while True:
            if self.pos >= len(self.text) or self.text[self.pos] == '\n':
                self.fail('unterminated string', start)
            ch = self.text[self.pos]
            if ch == '"':
                self.pos += 1
                return ''.join(out)
            if ch == '\\':
                self.pos += 1
                esc = self.text[self.pos:self.pos + 1]
                if esc in _ESCAPES:
                    out.append(_ESCAPES[esc])
                    self.pos += 1
                elif esc in ('u', 'U'):
                    width = 4 if esc == 'u' else 8
                    digits = self.text[self.pos + 1:self.pos + 1 + width]
                    if len(digits) != width or not re.fullmatch(r'[0-9A-Fa-f]+', digits):
                        self.fail('bad unicode escape')
                    try:
                        out.append(chr(int(digits, 16)))
                    except (ValueError, OverflowError):
                        self.fail('bad unicode escape')
                    self.pos += 1 + width
                else:
                    self.fail('unknown escape \\{}'.format(esc))
                continue
            if (ord(ch) < 0x20 and ch != '\t') or ord(ch) == 0x7f:
                self.fail('control character in a string')
            out.append(ch)
            self.pos += 1

    def literal_string(self):
        start = self.pos
        if self.text.startswith("'''", self.pos):
            self.fail('multi-line strings are not supported')
        end = self.text.find("'", self.pos + 1)
        newline = self.text.find('\n', self.pos + 1)
        if end < 0 or (0 <= newline < end):
            self.fail('unterminated string', start)
        value = self.text[self.pos + 1:end]
        if any((ord(c) < 0x20 and c != '\t') or ord(c) == 0x7f for c in value):
            self.fail('control character in a string')
        self.pos = end + 1
        return value

    def scalar(self):
        ch = self.text[self.pos] if self.pos < len(self.text) else ''
        if ch == '"':
            return self.basic_string()
        if ch == "'":
            return self.literal_string()
        if ch == '{':
            self.fail('inline tables are not supported; use a [table]')
        if ch == '[':
            self.fail('nested arrays are not supported')
        match = _TOKEN.match(self.text, self.pos)
        if not match:
            self.fail('expected a value')
        token = match.group(0)
        self.pos = match.end()
        if token == 'true':
            return True
        if token == 'false':
            return False
        if _INT.match(token):
            return int(token.replace('_', ''))
        if _FLOAT.match(token):
            return float(token.replace('_', ''))
        self.fail('unsupported value {!r}: use a string, number, boolean or array of those'.format(token))

    def array(self):
        self.pos += 1
        items = []
        while True:
            self.skip_space_comments_newlines()
            if self.pos >= len(self.text):
                self.fail('unterminated array')
            if self.text[self.pos] == ']':
                self.pos += 1
                return items
            items.append(self.scalar())
            self.skip_space_comments_newlines()
            if self.pos >= len(self.text):
                self.fail('unterminated array')
            if self.text[self.pos] == ',':
                self.pos += 1
            elif self.text[self.pos] != ']':
                self.fail('expected "," or "]" in an array')

    def skip_space_comments_newlines(self):
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch in ' \t\n':
                self.pos += 1
            elif ch == '#':
                while self.pos < len(self.text) and self.text[self.pos] != '\n':
                    self.pos += 1
            else:
                return

    def value(self):
        self.skip_blank()
        if self.pos < len(self.text) and self.text[self.pos] == '[':
            return self.array()
        return self.scalar()

    # -- tables -------------------------------------------------------------

    def descend(self, parts, header_line):
        """The table that holds the last part of a header path, creating any
        parent the header implies. A parent that is an array of tables means
        its latest element."""
        node = self.root
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if isinstance(child, list):
                if id(child) not in self.table_arrays or not child:
                    raise TomlError('{!r} is not a table'.format(part), header_line)
                child = child[-1]
            if not isinstance(child, dict):
                raise TomlError('{!r} is not a table'.format(part), header_line)
            node = child
        return node

    def header(self):
        header_line = self.line()
        is_array = self.text.startswith('[[', self.pos)
        self.pos += 2 if is_array else 1
        parts = self.key_path()
        self.skip_blank()
        closing = ']]' if is_array else ']'
        if not self.text.startswith(closing, self.pos):
            self.fail('expected "{}" to close the header'.format(closing))
        self.pos += len(closing)
        parent = self.descend(parts, header_line)
        name = parts[-1]
        if is_array:
            existing = parent.get(name)
            if existing is None:
                existing = parent[name] = []
                self.table_arrays.add(id(existing))
            elif not isinstance(existing, list) or id(existing) not in self.table_arrays:
                raise TomlError('{!r} is already defined and is not an array of tables'.format(name), header_line)
            table = {}
            existing.append(table)
        else:
            table = parent.get(name)
            if table is None:
                table = parent[name] = {}
            elif not isinstance(table, dict):
                raise TomlError('{!r} is already defined and is not a table'.format(name), header_line)
            if id(table) in self.explicit:
                raise TomlError('table [{}] is defined twice'.format('.'.join(parts)), header_line)
            self.explicit.add(id(table))
        self.current = table
        self.end_of_line()

    def pair(self):
        key_line = self.line()
        parts = self.key_path()
        if len(parts) > 1:
            raise TomlError('dotted keys are not supported; use a [table]', key_line)
        self.skip_blank()
        if self.pos >= len(self.text) or self.text[self.pos] != '=':
            self.fail('expected "=" after the key')
        self.pos += 1
        value = self.value()
        if parts[0] in self.current:
            raise TomlError('key {!r} is set twice'.format(parts[0]), key_line)
        self.current[parts[0]] = value
        self.end_of_line()

    def parse(self):
        while self.pos < len(self.text):
            self.skip_blank()
            if self.pos >= len(self.text):
                break
            ch = self.text[self.pos]
            if ch == '\n':
                self.pos += 1
            elif ch == '#':
                self.end_of_line()
            elif ch == '[':
                self.header()
            else:
                self.pair()
        return self.root

"""toml_lite: the strict fallback parser, and that it agrees with tomllib."""

import pytest

import toml_lite
from helpers_ladder import EXAMPLE, no_real_jev  # noqa: F401 - autouse

try:
    import tomllib
except ImportError:  # Python 3.9 and 3.10
    tomllib = None


def example_text():
    with open(EXAMPLE, encoding='utf-8') as handle:
        return handle.read()


def test_the_example_parses_to_the_same_dict_on_both_paths(monkeypatch):
    text = example_text()
    fallback = toml_lite.parse_subset(text)
    monkeypatch.setattr(toml_lite, 'tomllib', None)
    assert toml_lite.loads(text) == fallback
    if tomllib is not None:
        assert tomllib.loads(text) == fallback


def test_loads_uses_tomllib_when_it_can_be_imported(monkeypatch):
    if tomllib is None:
        pytest.skip('tomllib needs Python 3.11')
    monkeypatch.setattr(toml_lite, 'tomllib', tomllib)
    monkeypatch.setattr(toml_lite, 'parse_subset', lambda text: pytest.fail('fallback used'))
    assert toml_lite.loads('a = 1') == {'a': 1}


def test_example_values():
    data = toml_lite.parse_subset(example_text())
    assert data['profile'] == 'default'
    assert [r['number'] for r in data['rungs']] == [0, 1, 2, 3]
    assert data['rungs'][0]['endpoint'] == 'http://127.0.0.1:8000/v1'
    assert data['budget'] == {'max_tokens': 2000000, 'max_cash': 5.0}
    assert data['providers']['plugin'][0]['command'] == ['python3', 'registry_lookup.py']
    assert data['providers']['plugin'][0]['local'] is True


def test_scalars():
    data = toml_lite.parse_subset('''
a = "plain"
b = 'literal \\n stays'
c = "tab\\there \\u00e9 \\"q\\" \\\\"
d = 42
e = -7
f = 1_000
g = 3.5
h = -0.25
i = 1e3
j = true
k = false
"quoted key" = 1
'single' = 2
''')
    assert data['a'] == 'plain'
    assert data['b'] == 'literal \\n stays'
    assert data['c'] == 'tab\there é "q" \\'
    assert (data['d'], data['e'], data['f']) == (42, -7, 1000)
    assert (data['g'], data['h'], data['i']) == (3.5, -0.25, 1000.0)
    assert data['j'] is True and data['k'] is False
    assert data['quoted key'] == 1 and data['single'] == 2
    assert isinstance(data['d'], int) and not isinstance(data['d'], bool)


def test_comments_and_blank_lines():
    data = toml_lite.parse_subset('# top\n\n[t] # trailing\nx = 1 # note\ns = "a # not a comment"\n')
    assert data == {'t': {'x': 1, 's': 'a # not a comment'}}


def test_tables_and_array_of_tables():
    data = toml_lite.parse_subset('''
[a.b]
x = 1
[a]
y = 2
[[r]]
n = 1
[[r]]
n = 2
[[p.q]]
name = "one"
[p.q.sub]
deep = true
[[p.q]]
name = "two"
''')
    assert data['a'] == {'b': {'x': 1}, 'y': 2}
    assert data['r'] == [{'n': 1}, {'n': 2}]
    assert data['p']['q'] == [{'name': 'one', 'sub': {'deep': True}}, {'name': 'two'}]


def test_arrays_single_and_multi_line():
    data = toml_lite.parse_subset('''
one = [1, 2, 3]
empty = []
words = ["a", 'b']
mixed = [1, "x", true, 2.5]
many = [
  "first", # a note
  "second",

  "third",
]
''')
    assert data['one'] == [1, 2, 3]
    assert data['empty'] == []
    assert data['words'] == ['a', 'b']
    assert data['mixed'] == [1, 'x', True, 2.5]
    assert data['many'] == ['first', 'second', 'third']


def test_crlf_line_endings():
    assert toml_lite.parse_subset('a = 1\r\n[t]\r\nb = 2\r\n') == {'a': 1, 't': {'b': 2}}


@pytest.mark.parametrize('text,line', [
    ('a = {x = 1}', 1),                       # inline table
    ('\n\na = [[1], [2]]', 3),                # nested array
    ('a = 1979-05-27', 1),                    # date
    ('a.b = 1', 1),                           # dotted key
    ('a = """multi\nline"""', 1),             # multi-line string
    ("a = '''multi'''", 1),
    ('a = 1\na = 2', 2),                      # duplicate key
    ('[t]\n[t]', 2),                          # duplicate table
    ('a = "open', 1),                         # unterminated string
    ('a = "bad \\q escape"', 1),
    ('a = 1 b = 2', 1),                       # text after the value
    ('a', 1),                                 # no value
    ('a =', 1),
    ('x = 1\na = [1, 2', 2),                  # unterminated array
    ('a = [1 2]', 1),                         # missing comma
    ('a = 0x1F', 1),                          # hex
    ('a = inf', 1),
    ('a = 01', 1),                            # leading zero
    ('a = yes', 1),
    ('[a\nb = 1', 1),                         # unclosed header
    ('[[r]]\n[r]', 2),                        # array of tables redefined as a table
    ('r = 1\n[[r]]', 2),
    ('a = 1\n[a]', 2),
    ('= 1', 1),
    ('a = "tab\x01"', 1),                     # control character
])
def test_unsupported_or_invalid_input_raises_with_the_line(text, line):
    with pytest.raises(toml_lite.TomlError) as caught:
        toml_lite.parse_subset(text)
    assert caught.value.line == line
    assert 'line {}'.format(line) in str(caught.value)


def test_loads_wraps_tomllib_errors_when_it_is_used(monkeypatch):
    if tomllib is None:
        pytest.skip('tomllib needs Python 3.11')
    monkeypatch.setattr(toml_lite, 'tomllib', tomllib)
    with pytest.raises(toml_lite.TomlError):
        toml_lite.loads('a = = 1')


def test_loads_raises_the_same_error_class_without_tomllib(monkeypatch):
    monkeypatch.setattr(toml_lite, 'tomllib', None)
    with pytest.raises(toml_lite.TomlError):
        toml_lite.loads('a = {x = 1}')

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass

import pytest

from isles import quote, raw
from isles._shell import script


@dataclass
class Part:
    value: object
    conversion: str | None = None
    format_spec: str = ""


@dataclass
class Fake:
    strings: tuple[str, ...]
    interpolations: tuple[Part, ...]


def test_quote():
    assert quote("plain-word_1.txt") == "plain-word_1.txt"
    assert quote("") == "''"
    assert quote("a b") == "'a b'"
    assert quote("it's") == "'it'\"'\"'s'"
    assert quote(42) == "42"
    assert quote("A=1") == "'A=1'"
    assert quote("-n") == "'-n'"
    assert quote("done") == "'done'"
    assert quote(raw("*.log")) == "*.log"
    with pytest.raises(TypeError):
        quote(None)


def test_script_quotes_each_value_as_one_word():
    nasty = 'it\'s "quoted" $(touch /tmp/pwned) ; rm -rf / \n second line'
    built = script(Fake(("printf %s ", ""), (Part(nasty),)))
    if sys.platform != "win32":
        assert subprocess.run(["sh", "-c", built], capture_output=True, text=True).stdout == nasty
    assert built == "printf %s " + quote(nasty)


def test_script_escapes_values_inside_quotes():
    nasty = '$(touch /tmp/pwned) `id` "quoted" it\'s \\'
    for strings in (('printf %s "', '"'), ("printf %s '", "'"), ('printf %s "$(printf %s ', ')"')):
        built = script(Fake(strings, (Part(nasty),)))
        if sys.platform != "win32":
            assert subprocess.run(["sh", "-c", built], capture_output=True, text=True).stdout == nasty
    assert script(Fake(('echo "', '"'), (Part('a"$b'),))) == 'echo "a\\"\\$b"'
    assert script(Fake(("echo '", "'"), (Part("it's"),))) == "echo 'it'\"'\"'s'"
    with pytest.raises(ValueError):
        script(Fake(('echo "', '"'), (Part(["a", "b"]),)))


def test_script_refuses_places_where_no_escaping_is_safe():
    places = [
        ("echo \\", ""),
        ("echo $", ""),
        ("echo `echo ", "`"),
        ("# ", "\n"),
        ("cat <<EOF\n", "\nEOF"),
        ("echo $'a' ", ""),
        ('echo "${X:-', '}"'),
        ('echo "`echo "', '"`"'),
        ('echo "$(case x in x) echo "', '";; esac)"'),
        ("echo ${X:", "}"),
        ("echo $((", "))"),
        ('echo "$((1 + ', '))"'),
        ("echo $(( '", "' ))"),
        ("((", "))"),
        ("echo $[", "]"),
        ("arr[", "]=1"),
        ("x=(a (b)); echo ", ""),
        ("x=(a [ ) b ]; echo ", ""),
        ("echo $(x=(a\\ b ", "))"),
        ('echo "${x:}', '"'),
    ]
    for strings in places:
        with pytest.raises(ValueError, match="cannot go"):
            script(Fake(strings, (Part("x"),)))
    with pytest.raises(ValueError, match="inside a comment"):
        script(Fake(("echo ", "#", ""), (Part([]), Part("x"))))
    assert script(Fake(("i=$((1<<2)); echo ", ""), (Part("a b"),))) == "i=$((1<<2)); echo 'a b'"
    assert script(Fake(("x=(a ", "); echo ", ""), (Part("b c"), Part("d")))) == "x=(a 'b c'); echo d"
    with pytest.raises(ValueError):
        quote("a\0b")
    with pytest.raises(ValueError, match="surrogate"):
        quote("a\ud800b")


def test_script_keeps_a_value_apart_from_the_text_around_it():
    assert script(Fake(('echo "$HOME', '"'), (Part("abc"),))) == 'echo "$HOME""abc"'
    assert script(Fake(("echo $HOME", ""), (Part("abc"),))) == "echo $HOME'abc'"
    assert script(Fake(("", "=1 env"), (Part("PATH"),))) == "'PATH'=1 env"
    assert script(Fake(("echo ", ">out"), (Part("2"),))) == "echo '2'>out"
    assert script(Fake(("echo {a,$x}", ""), (Part("b"),))) == "echo {a,$x}'b'"
    assert script(Fake(("ls ~", ""), (Part("root"),))) == "ls ~'root'"
    assert script(Fake(("ls ~/", ""), (Part("docs"),))) == "ls ~/docs"


def test_script_lists_raw_and_formats():
    assert script(Fake(("ls ", ""), (Part(["a b", "c"]),))) == "ls 'a b' c"
    assert script(Fake(("ls ", ""), (Part(raw("*.log")),))) == "ls *.log"
    assert script(Fake(("n=", ""), (Part(7, format_spec="03d"),))) == "n=007"
    assert script(Fake(("x ", ""), (Part("a", conversion="r"),))) == "x " + quote("'a'")


@pytest.mark.skipif(sys.version_info < (3, 14), reason="template strings need Python 3.14")
def test_real_template_strings():
    namespace: dict[str, object] = {"raw": raw}
    source = 'pattern = "a b"\nfiles = ["x", "y z"]\nresult = t"grep {pattern} {files} {raw(\'| wc -l\')}"\n'
    exec(compile(source, "<t-string>", "exec"), namespace)
    assert script(namespace["result"]) == "grep 'a b' x 'y z' | wc -l"  # type: ignore[arg-type]

"""A secret masked as a text carries it: as it is, and as JSON writes it inside a string, however many times over. The reference
is JSON's own writing: the secret is written into a value by `json.dumps`, masked, read back by `json.loads`, and what comes
back is the value with the secret replaced."""

import json
import re

import pytest

from galaius.diagnostics.redaction import WRITTEN_DEPTH, Written

SECRETS = ["plain-fixture-0001", 'quo"te-fixture-0001', "back\\slash-fixture-01", "line-one\nline-two", "accentué-fixture-01", "tab\tand\u2028odd-\U0001f600-01",
           '"edge-fixture-0001\\', "sl/ash<&>'-fixture-01", "/x/", "\\\\end\\", "\n\n", 'é"\\\n', '\\"tail-fixture']
#: What stands right before and after the secret in its value: text, the characters JSON escapes, nothing.
NEIGHBOURS = [("x ", " y"), ("\\", '"'), ('"', "\\"), ("\\\\", "\\\\"), ("\n", "\n"), ("", ""), ("\\n", "u00e9")]


def beside(text: str) -> str:
    """`text` without the backslashes next to a mask: one next to a secret that starts or ends with a backslash or a quote may go with it."""
    return re.sub(r"\\*•••\\*", "•••", text)


@pytest.mark.parametrize("secret", SECRETS)
def test_a_secret_written_by_json_any_number_of_times_over_is_masked_and_the_text_reads_as_before(secret):
    written = Written.of([secret])
    for before, after in NEIGHBOURS:
        value = before + secret + after
        wanted = value.replace(secret, "•••")
        for deep in range(1, WRITTEN_DEPTH + 1):
            for ascii_only in (True, False):
                text = value
                for _ in range(deep - 1):
                    text = json.dumps({"k": text}, ensure_ascii=ascii_only)
                read = json.loads(written.mask(json.dumps({"key": text, "after": [text]}, ensure_ascii=ascii_only)))["after"][0]
                for _ in range(deep - 1):
                    read = json.loads(read)["k"]   # a text that was JSON, at each depth, is JSON still
                assert read == wanted or (secret[0] in '"\\' or secret[-1] == "\\") and beside(read) == beside(wanted), (before, after, deep)
    assert written.mask(f"got {secret} and\\{secret}\"") == "got ••• and\\•••\"", "as it is, in a text that is no JSON"


def test_a_value_json_never_carries_as_it_is_is_not_taken_across_two_strings_of_a_json_text():
    written = Written.of(['a","b-fixture'])
    assert written.mask('["a","b-fixture"]') == '["a","b-fixture"]', "two strings of a JSON text: not that value"
    assert written.mask('say a","b-fixture now') == "say ••• now", "in a text that is no JSON, that value"
    assert json.loads(written.mask(json.dumps(['a","b-fixture', "a", "b-fixture"]))) == ["•••", "a", "b-fixture"]


def test_what_holds_no_secret_comes_back_as_it_was_and_only_the_secret_s_own_place_is_read():
    written = Written.of([f"token-{n:04d}-abcdefghijklmnop" for n in range(30)] + ['quo"te-fixture-0001', "accentué-fixture-01"])
    text = ("x" * 99 + "\n") * 20_000 + ' "use quo\\"te-fixture-0001 now" accentu\\u00e9-fixture-01 '
    assert written.mask(text[:-60]) is text[:-60] or written.mask(text[:-60]) == text[:-60]
    assert written.mask(text).endswith(' "use ••• now" ••• ')

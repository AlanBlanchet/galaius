"""A secret masked as a text carries it: as it is, and as JSON writes it inside a string, however many times over. The reference
is JSON's own writing: the secret is written into a value by `json.dumps`, masked, read back by `json.loads`, and what comes
back is the value with the secret replaced."""

import json
import re
import time

import pytest

from galaius.diagnostics.redaction import WRITTEN_DEPTH, Written, _Shaped

SECRETS = ["plain-fixture-0001", 'quo"te-fixture-0001', "back\\slash-fixture-01", "line-one\nline-two", "accentué-fixture-01", "tab\tand\u2028odd-\U0001f600-01",
           '"edge-fixture-0001\\', "sl/ash<&>'-fixture-01", "/x/", "\\\\end\\", "\n\n", 'é"\\\n', '\\"tail-fixture', "édge-fixture-0001", "\U0001f600-led-fixture"]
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


def test_a_secret_that_is_json_itself_is_masked_where_a_command_prints_it_whole():
    """A service account's file kept in a variable. Printed whole, it stands in a text that is JSON, as it is, quotes and
    all: taken for a value no JSON text carries so, it was left readable there."""
    key = "-----BEGIN " + "PRIVATE KEY-----\\nFIXTUREfixture0123456789\\n-----END " + "PRIVATE KEY-----\\n"   # in parts, a made-up body: no key of anyone
    secret = '{"type": "service_account", "project_id": "p", "private_key": "' + key + '"}'
    assert json.loads(secret)["private_key"].count("\n") == 3
    written = Written.of([secret])
    texts = {"alone": secret, "with a line end": secret + "\n", "inside another JSON": '{"config": ' + secret + ', "after": [' + secret + "]}",
             "beside words": "got " + secret + " back", "as a string of a JSON text": json.dumps({"k": secret}), "twice over": json.dumps([json.dumps({"k": secret})])}
    for where, text in texts.items():
        for said in (None, True):   # found out by reading it, or said by the caller (a run's line)
            masked = written.mask(text, said)
            assert "FIXTURE" not in masked and "service_account" not in masked, where
            if where != "beside words":
                json.loads(masked)   # a text that was JSON is JSON still
    assert written.mask(secret) == '"•••"' and json.loads(written.mask(texts["inside another JSON"])) == {"config": "•••", "after": ["•••"]}
    assert "FIXTURE" not in written.mask('{"cut": ' + secret, True), "said to be JSON and cut short: masked as any text"
    quoted = Written.of(['"quoted-fixture-01"'])   # a string, quotes and all: that value as a whole string only
    assert json.loads(quoted.mask('{"a": "quoted-fixture-01", "b": ["x \\"quoted-fixture-01"]}')) == {"a": "•••", "b": ['x "quoted-fixture-01']}


def test_a_key_and_the_file_that_holds_it_both_secrets_leave_nothing_of_the_file_readable():
    """The key was masked first, as the file writes it: the file was then no longer found as it is, and the rest of it (who it
    belongs to) stayed readable. The longest value is masked in all its forms before the next one."""
    key = "-----BEGIN " + "PRIVATE KEY-----\nFIXTUREfixture0123456789\n-----END " + "PRIVATE KEY-----\n"   # in parts, a made-up body: no key of anyone
    held = json.dumps({"type": "service_account", "client_email": "fixture-mail@example.invalid", "private_key": key})
    for secrets in ([key, held], [held, key]):
        written = Written.of(secrets)
        for where, text in {"alone": held, "beside words": f"got {held} back", "in a JSON text": json.dumps({"out": held, "then": [key]}), "as a value": '{"file": ' + held + "}"}.items():
            masked = written.mask(text)
            assert not [left for left in ("FIXTURE", "fixture-mail", "service_account") if left in masked], (where, masked[:200])
    assert Written.of([key, held]).mask(held) == '"•••"' and Written.of([key, held]).mask(f"key {key} end") == "key ••• end"


def test_a_text_nested_too_deep_to_read_as_json_is_masked_as_any_text():
    """Thousands of levels deep, reading it as JSON failed and so did the mask (no answer at all for that step)."""
    secret = 'quo"te-fixture-0001'
    deep = "[" * 100_000 + secret + "]" * 100_000
    for said in (None, True):
        assert Written.of([secret]).mask(deep, said) == "[" * 100_000 + "•••" + "]" * 100_000


WORDS = "plain words of a run, \\\"quoted\\\" and C:\\\\x\\\\y é \\u00e9 "
#: A secret, a text its longest plain part (or what it begins with) stands all over, and the secret as that text carries it
#: once, at its end.
ALL_OVER = {
    "a common word and a quote": ('pass "word"', "pass " * 20_000, 'pass \\"word\\"'),
    "a common word first": ('admin"2024!', "the admin page of the site was read and written again " * 1_900, 'admin\\"2024!'),
    "an accent after a common word": ("motdepassé!2024", "motdepass is asked here again and " * 9_000, "motdepass\\u00e9!2024"),
    "one letter between quotes": ('a"b"c"d"e', WORDS * 10_000, 'a\\"b\\"c\\"d\\"e'),
    "an accent first": ("éwords of a runé", WORDS * 5_000, "\\u00e9words of a run\\u00E9"),
    "accents only": ("éàüéàüéà", WORDS * 5_000, "é\\u00e0üé\\u00e0üéà"),
    "quotes against backslashes": ('"' * 8, "\\" * 300_000 + " ", '\\"' * 8),
    "backslashes in a text": ("\\" * 8, WORDS * 5_000 + " ", "\\" * 16),
    "backslashes against backslashes": ("\\" * 8, "", "\\" * 20_000),
}


@pytest.mark.parametrize("case", ALL_OVER)
def test_a_secret_whose_plain_part_stands_all_over_a_text_costs_no_more_than_reading_it(case):
    """A secret with a quote or an accent was read over a window around each place its longest plain part stood, and the
    backslashes before a form were counted again at each one: 100 kB took 4 to over 40 s. Processor time, bounded far above
    what it takes (hundredths of a second), and the place that holds the secret is masked all the same."""
    secret, text, carried = ALL_OVER[case]
    written = Written.of([secret])
    began = time.process_time()
    masked = written.mask(text + carried + " end")
    spent = time.process_time() - began
    assert masked.replace("•••" * 2, "•••") == text + "••• end" or not text and set(masked.removesuffix(" end")) == set("•"), masked[-80:]
    assert spent < 2.0, f"{spent:.1f} s for {len(text + carried) // 1000} kB"


def test_a_place_of_a_text_is_tried_once_and_a_run_of_backslashes_at_a_handful_of_places(monkeypatch):
    tried: list[int] = []
    starts = _Shaped._starts
    monkeypatch.setattr(_Shaped, "_starts", lambda self, text, first, last: (tried.append(place) or place for place in starts(self, text, first, last)))
    Written.of(["éwords of a runé"]).mask(WORDS * 2_000)
    assert tried and len(tried) == len(set(tried)) <= len(WORDS) * 2_000, "each place once, however many times its plain part stands near it"
    tried.clear()
    assert Written.of(['"' * 8]).mask("\\" * 300_000 + '"') == "\\" * 300_000 + '"'
    assert len(tried) <= 2 * WRITTEN_DEPTH, "by what a written form begins with, not once per backslash"

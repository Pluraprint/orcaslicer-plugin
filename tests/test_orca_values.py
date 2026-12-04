from __future__ import annotations

import pytest

from pluraprint_orcaslicer.orca_values import item_at, parse_list, parse_number, parse_strings


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", []),
        ("PLA", ["PLA"]),
        ("PLA;PETG", ["PLA", "PETG"]),
        ('"Generic PLA";"Generic PETG"', ["Generic PLA", "Generic PETG"]),
        ('"a;b";c', ["a;b", "c"]),
        ('"say \\"hi\\""', ['say "hi"']),
        ('"line\\nbreak\\ttab\\r"', ["line\nbreak\ttab\r"]),
        ('"back\\\\slash"', ["back\\slash"]),
        ('"unknown \\q escape"', ["unknown q escape"]),
        ('"";x', ["", "x"]),
        ("a;;b", ["a", "", "b"]),
        ("a;", ["a", ""]),
    ],
)
def test_parse_strings(value: str, expected: list[str]) -> None:
    assert parse_strings(value) == expected


@pytest.mark.parametrize("value", ['"open', '"ends in escape\\', '"x"y', '"a";"b"c'])
def test_parse_strings_rejects_malformed_values(value: str) -> None:
    with pytest.raises(ValueError, match=r"unterminated|unexpected"):
        parse_strings(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", []), ("0.4", ["0.4"]), ("0.4,0.6", ["0.4", "0.6"]), ("1, 0 ,1", ["1", "0", "1"])],
)
def test_parse_list(value: str, expected: list[str]) -> None:
    assert parse_list(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.2", 0.2), (" 15 ", 15.0), ("15%", 15.0), ("-1", -1.0), ("nil", None), ("", None)],
)
def test_parse_number(value: str, expected: float | None) -> None:
    assert parse_number(value) == expected


def test_item_at_repeats_the_last_item_past_the_end() -> None:
    values = ["220", "240"]
    assert item_at(values, 0) == "220"
    assert item_at(values, 1) == "240"
    assert item_at(values, 5) == "240"
    assert item_at([], 0) is None

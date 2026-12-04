"""Read OrcaSlicer's serialized configuration values.

Orca hands plugins every setting as the string it writes to a project. Lists of strings are
joined with ``;`` and quoted C-style when an item needs it (``escape_strings_cstyle``); lists
of numbers and booleans are joined with ``,``. Percentages keep their ``%``.
"""

from __future__ import annotations

_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}


def parse_strings(value: str) -> list[str]:
    """Split a serialized list of strings, as ``unescape_strings_cstyle`` does."""
    items: list[str] = []
    if value == "":
        return items
    index = 0
    length = len(value)
    while True:
        if index < length and value[index] == '"':
            index += 1
            item: list[str] = []
            while index < length and value[index] != '"':
                char = value[index]
                if char == "\\" and index + 1 < length:
                    index += 1
                    item.append(_ESCAPES.get(value[index], value[index]))
                else:
                    item.append(char)
                index += 1
            if index >= length:
                raise ValueError("unterminated quoted string")
            index += 1
            items.append("".join(item))
        else:
            end = value.find(";", index)
            end = length if end < 0 else end
            items.append(value[index:end])
            index = end
        if index >= length:
            return items
        if value[index] != ";":
            raise ValueError(f"unexpected character {value[index]!r} at {index}")
        index += 1


def parse_list(value: str) -> list[str]:
    """Split a serialized list of numbers or booleans (``0.4,0.4``)."""
    return [] if value == "" else [item.strip() for item in value.split(",")]


def parse_number(value: str) -> float | None:
    """A number, ignoring a trailing ``%``; None when the value is not numeric (``nil``)."""
    text = value.strip().removesuffix("%")
    try:
        return float(text)
    except ValueError:
        return None


def item_at(values: list[str], index: int) -> str | None:
    """The item for a 0-based slot; Orca repeats the last item for slots past the end."""
    if not values:
        return None
    return values[index] if index < len(values) else values[-1]

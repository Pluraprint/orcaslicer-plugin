"""The rules a Pluraprint slice must pass.

The same rules run in two places: inside OrcaSlicer's slicing (the slicing check, which fails
a slice and so blocks Print and Send, wherever a process preset names it) and before sending
(which explains why **Send to Pluraprint** is disabled). Both read resolved settings through a
``ConfigReader``. The server applies its own checks again; these only catch mistakes early,
with a sentence a person can act on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pluraprint_orcaslicer import origins
from pluraprint_orcaslicer.constants import CHECK_CAPABILITY
from pluraprint_orcaslicer.manifest import Limit, Manifest, PresetInfo
from pluraprint_orcaslicer.orca_values import item_at, parse_list, parse_number, parse_strings
from pluraprint_orcaslicer.selection import ConfigReader

ProblemCode = Literal[
    "printer_not_pluraprint",
    "process_not_pluraprint",
    "filament_not_pluraprint",
    "printer_unavailable",
    "process_unavailable",
    "filament_unavailable",
    "process_not_for_printer",
    "filament_not_for_printer",
    "limit_exceeded",
    "check_removed",
]


@dataclass(frozen=True, slots=True)
class Problem:
    code: ProblemCode
    message: str
    #: For filament problems: the 1-based slot.
    slot: int | None = None


def check(read: ConfigReader, manifest: Manifest, *, require_check: bool = True) -> list[Problem]:
    """Every problem with the resolved settings, most fundamental first.

    The printer must be a Pluraprint printer, and each filament a Pluraprint filament or a copy
    a person saved from one. Any process preset will do: one that isn't Pluraprint's is
    compared with the printer's default (``origins``). Limits are those of the Pluraprint
    preset each one comes from.
    """
    problems: list[Problem] = []

    machine = origins.machine_origin(manifest, read("printer_settings_id"))
    printer = machine.preset if machine else None
    if printer is None:
        problems.append(
            Problem(
                "printer_not_pluraprint",
                "Choose a Pluraprint printer. This one isn't set up in Pluraprint.",
            )
        )
    elif not printer.available:
        problems.append(Problem("printer_unavailable", _unavailable(printer)))

    process_origin = origins.process_origin(
        manifest, read("print_settings_id"), read(origins.NOTES_KEY["process"]), printer
    )
    process = process_origin.preset if process_origin else None
    if process is None:
        if printer is not None:
            problems.append(
                Problem("process_not_pluraprint", "Choose a Pluraprint process (quality) preset.")
            )
    elif process_origin is not None and process_origin.how != "default":
        if not process.available:
            problems.append(Problem("process_unavailable", _unavailable(process)))
        elif printer is not None and printer.ref not in process.machines:
            problems.append(
                Problem(
                    "process_not_for_printer",
                    f"{process.name} isn't offered for {printer.name}. "
                    "Choose another process preset.",
                )
            )

    filament_names = _strings(read("filament_settings_id"))
    filament_notes = _strings(read(origins.NOTES_KEY["filament"]))
    filaments: list[PresetInfo | None] = []
    for index, name in enumerate(filament_names):
        slot = index + 1
        notes = filament_notes[index] if index < len(filament_notes) else None
        origin = origins.filament_origin(manifest, name, notes)
        filament = origin.preset if origin else None
        filaments.append(filament)
        if filament is None:
            problems.append(
                Problem(
                    "filament_not_pluraprint",
                    f"Filament {slot}: choose a Pluraprint filament, or one you saved from one.",
                    slot,
                )
            )
        elif not filament.available:
            problems.append(
                Problem("filament_unavailable", f"Filament {slot}: {_unavailable(filament)}", slot)
            )
        elif printer is not None and printer.ref not in filament.machines:
            problems.append(
                Problem(
                    "filament_not_for_printer",
                    f"Filament {slot}: {filament.name} isn't loaded on any {printer.name}.",
                    slot,
                )
            )

    if process is not None:
        problems.extend(_limits(read, process.limits, slot=None))
    for index, filament in enumerate(filaments):
        if filament is not None:
            problems.extend(_limits(read, filament.limits, slot=index + 1))

    # A Pluraprint process names this check; one that stopped naming it was edited to skip it.
    if require_check and process_origin is not None and process_origin.how == "preset":
        references = _strings(read("slicing_pipeline_plugin"))
        if CHECK_CAPABILITY not in references:
            problems.append(
                Problem(
                    "check_removed",
                    f"The process preset no longer runs “{CHECK_CAPABILITY}”. "
                    "Choose the Pluraprint process preset again to restore it.",
                )
            )
    return problems


def failure_message(problems: list[Problem]) -> str:
    """One message for Orca's slicing error notification."""
    first = problems[0].message
    more = len(problems) - 1
    return first if more == 0 else f"{first} ({more} more in the Pluraprint panel)"


def _unavailable(preset: PresetInfo) -> str:
    reason = preset.unavailable_reason or "It's no longer offered."
    return f"{preset.name} can't be used now. {reason}"


def _strings(value: str | None) -> list[str]:
    if not value:
        return []
    try:
        return parse_strings(value)
    except ValueError:
        return [value]


def _limits(read: ConfigReader, limits: tuple[Limit, ...], slot: int | None) -> list[Problem]:
    problems: list[Problem] = []
    for limit in limits:
        raw = read(limit.key)
        if raw is None:
            continue
        value = _value_for_slot(raw, slot, enumerated=limit.allowed is not None)
        if value is None:
            continue
        problem = _limit_problem(limit, value)
        if problem is not None:
            where = f"Filament {slot}: " if slot is not None else ""
            problems.append(Problem("limit_exceeded", where + problem, slot))
    return problems


def _value_for_slot(raw: str, slot: int | None, *, enumerated: bool) -> str | None:
    if slot is None:
        return raw
    values = _strings(raw) if enumerated else parse_list(raw)
    return item_at(values, slot - 1)


def _limit_problem(limit: Limit, value: str) -> str | None:
    if limit.allowed is not None:
        if value in limit.allowed:
            return None
        return f"{limit.label} “{value}” isn't allowed here."
    number = parse_number(value)
    if number is None:
        return None
    unit = f" {limit.unit}" if limit.unit and limit.unit != "%" else (limit.unit or "")
    if limit.max is not None and number > limit.max:
        return f"{limit.label} above {_format(limit.max)}{unit} isn't allowed."
    if limit.min is not None and number < limit.min:
        return f"{limit.label} below {_format(limit.min)}{unit} isn't allowed."
    return None


def _format(value: float) -> str:
    return f"{value:g}"

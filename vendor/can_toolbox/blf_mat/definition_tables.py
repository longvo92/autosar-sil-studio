"""Signal definitions as a table: the Excel workbook and the CSV file share one column model.

Excel has one sheet per side, ``Inputs`` and ``Outputs``; a CSV file is one table with a ``Side`` column.
Row 1 names the columns, in any order; a column that is not one of them (notes) is ignored. openpyxl loads
on the first Excel file.
"""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from can_toolbox.blf_mat.definitions import (
    DTYPES,
    FIELD_NOTES,
    FIELD_RULES,
    Builder,
    ConfigError,
    Definitions,
    plain_number,
    value_map_text,
)

SHEETS = {"Inputs": "input", "Outputs": "output"}
# Column title -> element key.
COLUMNS = (
    ("Interface", "interface"),
    ("Data Element", "element"),
    ("CAN Signal", "can_signal"),
    ("Message", "message"),
    ("Datatype", "dtype"),
    ("Formula", "formula"),
    ("Value Map", "value_map"),
    ("Constant", "constant"),
    ("Enabled", "enabled"),
)
SIDE_COLUMN = ("Side", "side")
_WIDTHS = (22, 24, 26, 22, 12, 14, 22, 12, 10)
EXCEL_MAX_ROWS = 1_048_576
# What a failed Excel formula leaves in a cell. Read as blank it would turn a signal into a silent 0.
_EXCEL_ERRORS = frozenset({"#N/A", "#NA", "#NAME?", "#REF!", "#VALUE!", "#DIV/0!", "#NUM!", "#NULL!"})


def cell(value: Any) -> str:
    """A cell as the text the user sees."""
    if value is None:
        return ""
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _add_rows(builder: Builder, rows: list[list[Any]], side: str, where: str) -> None:
    """Add the rows under the header ``rows[0]``; ``side`` is "" when a Side column says it."""
    expected = (*(SIDE_COLUMN,) * (not side), *COLUMNS)
    known = {title.casefold(): (title, key) for title, key in expected}
    columns: dict[str, int] = {}
    for index, title in enumerate(rows[0] if rows else ()):
        found = known.get(cell(title).casefold())
        if found is None:
            continue
        if found[1] in columns:
            raise ConfigError(f"{where}: row 1 names the column '{found[0]}' twice.")
        columns[found[1]] = index
    required = [title for title, key in expected if key in ("side", "interface", "element")]
    if any(known[title.casefold()][1] not in columns for title in required):
        raise ConfigError(f"{where}: row 1 needs the columns {', '.join(required)}. "
                          "Use Export example… for a file with the right columns.")
    for number, row in enumerate(rows[1:], start=2):
        values = {key: cell(row[index]) if index < len(row) else "" for key, index in columns.items()}
        if not any(values.values()):
            continue
        place = f"{where}:{number}"
        for title, key in expected:
            if values.get(key, "").upper() in _EXCEL_ERRORS:
                raise ConfigError(f"{place}: the column '{title}' holds the Excel error {values[key]}; fix the cell.")
        row_side = side or SHEETS.get(values["side"].title(), values["side"].lower())
        if row_side not in ("input", "output"):
            raise ConfigError(f"{place}: Side must be 'input' or 'output', got {values['side']!r}.")
        values.pop("side", None)
        interface = values.pop("interface")
        builder.add(row_side, interface, {key: value for key, value in values.items() if value != ""}, place)


def read_xlsx(path: Path) -> Definitions:
    from openpyxl import load_workbook

    try:
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except OSError:
        raise
    except Exception as exc:  # a file that is not a workbook fails in many ways
        raise ConfigError(f"{path.name}: not an Excel workbook: {exc}") from exc
    builder = Builder()
    try:
        names = {name.casefold(): name for name in book.sheetnames}
        present = [(names[title.casefold()], side) for title, side in SHEETS.items() if title.casefold() in names]
        if not present:
            raise ConfigError(f"{path.name}: the workbook needs an 'Inputs' or an 'Outputs' sheet. "
                              "Use Export example… to create one.")
        for name, side in present:
            sheet = book[name]
            if hasattr(sheet, "reset_dimensions"):
                sheet.reset_dimensions()  # read-only sheets may carry wrong stored dimensions
            rows = [list(row) for row in sheet.iter_rows(values_only=True)]
            if rows:
                _add_rows(builder, rows, side, f"{path.name}[{name}]")
    finally:
        book.close()
    return builder.build(path)


def read_csv(path: Path) -> Definitions:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path.name}: save the file as CSV UTF-8.") from exc
    header = text.split("\n", 1)[0]
    # Excel writes ';' where the list separator of Windows is ';', as on a Vietnamese one.
    delimiter = ";" if header.count(";") > header.count(",") else ","
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error as exc:
        raise ConfigError(f"{path.name}: invalid CSV: {exc}") from exc
    builder = Builder()
    _add_rows(builder, rows, "", path.name)
    return builder.build(path)


def _rows(definitions: Definitions, side: str) -> list[list[Any]]:
    """One row per element of ``side``, in :data:`COLUMNS` order."""
    rows = []
    for interface in definitions.side(side):
        for element in interface.elements:
            rows.append([
                interface.name, element.name, element.can_signal, element.message, element.dtype,
                element.formula, value_map_text(element.value_map),
                "" if element.constant is None else plain_number(element.constant), "TRUE",
            ])
    return rows


def _write_help(book, tr: Callable[[str], str]) -> None:
    """A sheet the reader ignores: what each column means and the rules between them."""
    from openpyxl.styles import Alignment, Font

    sheet = book.create_sheet("Help")
    sheet.append([tr("Column"), tr("Meaning")])
    for title, _key, note in FIELD_NOTES:
        sheet.append([title, tr(note)])
    sheet.append([])
    sheet.append([tr("Rules")])
    for rule in FIELD_RULES:
        sheet.append([None, tr(rule)])
    sheet.column_dimensions["A"].width = 16
    sheet.column_dimensions["B"].width = 100
    for row in sheet.iter_rows():
        for item in row:
            item.alignment = Alignment(wrap_text=True, vertical="top")
    for item in (*sheet[1], sheet.cell(row=len(FIELD_NOTES) + 3, column=1)):
        item.font = Font(bold=True)


def write_xlsx(path: Path, definitions: Definitions, tr: Callable[[str], str] = str) -> Path:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    sheets = {title: _rows(definitions, side) for title, side in SHEETS.items()}
    if any(len(rows) + 1 > EXCEL_MAX_ROWS for rows in sheets.values()):
        raise ConfigError(f"{path.name}: more elements than the Excel row limit; write CSV instead.")
    titles = [title for title, _key in COLUMNS]
    notes = {title: note for title, _key, note in FIELD_NOTES}
    letters = {title: get_column_letter(index) for index, title in enumerate(titles, start=1)}
    # Text cells stay text while the user edits: "+5" is not a number. The column too, for rows added later.
    text_columns = [titles.index("Formula"), titles.index("Value Map")]
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        sheet.append(titles)
        for index, title in enumerate(titles, start=1):
            header = sheet.cell(row=1, column=index)
            header.font = Font(bold=True)
            header.fill = PatternFill("solid", fgColor="EEF2FB")
            header.comment = Comment(tr(notes[title]), "CAN Toolbox", width=260, height=90)
            sheet.column_dimensions[letters[title]].width = _WIDTHS[index - 1]
        for column in text_columns:
            sheet.column_dimensions[letters[titles[column]]].number_format = "@"
        for row in rows:
            sheet.append([value if value != "" else None for value in row])
            for column in text_columns:
                sheet.cell(row=sheet.max_row, column=column + 1).number_format = "@"
        last = max(len(rows) + 1, 1000)
        for title, choices in (("Datatype", DTYPES), ("Enabled", ("TRUE", "FALSE"))):
            validation = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', allow_blank=True)
            sheet.add_data_validation(validation)
            validation.add(f"{letters[title]}2:{letters[title]}{last}")
        sheet.freeze_panes = "A2"
    _write_help(book, tr)
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)
    book.close()
    return path


def write_csv(path: Path, definitions: Definitions) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # With a byte order mark Excel reads the file as UTF-8.
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([SIDE_COLUMN[0], *(title for title, _key in COLUMNS)])
        for side in SHEETS.values():
            writer.writerows([side, *row] for row in _rows(definitions, side))
    return path

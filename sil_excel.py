"""Explicit workbook profiles for importing written test cases. No Excel installation is needed."""
import csv
import io
import math
from pathlib import Path
import tempfile

from sil_casetable import STEP_HEADING, case_bytes, heading_of, parse_heading, plain, read_case
from sil_contract import check
from sil_testcase import write_test_dataset


def cell_text(cell):
    value = cell.value
    if cell.data_type in ('f', 'e') or cell.is_date:
        raise ValueError(f'{cell.coordinate}: formulas, Excel errors and dates are not allowed')
    if value is None:
        return ''
    if isinstance(value, str):
        return plain(value)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)) and math.isfinite(value):
        check(abs(value) < 10**15, f'{cell.coordinate}: enter large numbers as text to preserve precision')
        return str(int(value)) if int(value) == value else str(value)
    raise ValueError(f'{cell.coordinate}: unsupported cell value')


def steps_v1(book):
    """Use the CSV grammar, including metadata and tolerance notation, without a temporary CSV file."""
    check(book.sheetnames == ['Test case'] and len(book.worksheets) == 1,
          'expected exactly one sheet named "Test case"')
    sheet = book.worksheets[0]
    check(sheet.sheet_state == 'visible' and not sheet.merged_cells.ranges, 'use a visible sheet without merged cells')
    check(sheet.max_row * sheet.max_column <= 1_000_000, 'table exceeds one million cells')
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    heading, empty = None, set()
    for line, cells in enumerate(sheet.rows, 1):
        row = [cell_text(cell) for cell in cells]
        if not any(value.strip() for value in row):
            continue
        if heading is None:
            if tuple(value.strip().casefold() for value in row[:2]) == STEP_HEADING:
                heading = row
                for index, name in enumerate(row[2:], 2):
                    column = parse_heading(index + 1, name)
                    if column and column[1]:
                        empty.add(index)
            else:
                check(heading_of(row[0]) and len(row) > 1 and row[1].strip(),
                      f'row {line}: expected metadata with a value or Step and Time (ms)')
        else:
            empty.difference_update(i for i, value in enumerate(row) if value.strip())
        writer.writerow(row)
    check(heading is not None, 'missing Step and Time (ms) heading')
    spec = read_case(stream.getvalue().encode('utf-8'))
    if empty:
        raise ValueError(f'no values in column "{heading[min(empty)]}"')
    return spec


PROFILES = {'steps-v1': steps_v1}


def read_workbook(source, profile):
    check(source.suffix.lower() == '.xlsx', 'expected an .xlsx workbook')
    check(profile in PROFILES, f'unknown Excel profile: {profile}')
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError('Excel import requires openpyxl 3.1 or later') from exc
    with source.open('rb') as stream:
        try:
            book = load_workbook(stream, data_only=False, keep_links=False)
        except Exception as exc:
            # ZIP, XML and spreadsheet decoding errors vary across openpyxl versions.
            raise ValueError(f'cannot open workbook {source}: {exc}') from exc
        try:
            return PROFILES[profile](book)
        finally:
            book.close()


def import_case(source, profile, target, fields, model, tick):
    spec = read_workbook(source, profile)
    with tempfile.TemporaryDirectory(prefix='sil-excel-') as folder:
        data = write_test_dataset(spec, Path(folder) / 'case.bin', fields, model, tick, {})
    check(data.checks, 'the workbook has no expected values')
    content = case_bytes(spec, target)
    with target.open('xb') as stream:
        stream.write(content)
    return f'Imported {source} ({profile}) into {target}: {len(spec["steps"])} steps, {len(data.checks)} checks'

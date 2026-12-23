"""Write mapping.xlsx and drive.blf of examples/mapping from mapping.csv and a synthetic drive."""
import csv
from pathlib import Path
import struct


FOLDER = Path(__file__).resolve().parents[1] / 'examples' / 'mapping'
WIDTHS = {'Interface': 16, 'Data Element': 20, 'CAN Signal': 16, 'Message': 16, 'Value Map': 18, 'Note': 110}


def write_workbook(source, target):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    with source.open(newline='', encoding='utf-8') as stream:
        titles, *rows = csv.reader(stream)
    book = Workbook()
    book.remove(book.active)
    for sheet_name, side in (('Inputs', 'input'), ('Outputs', 'output')):
        sheet = book.create_sheet(sheet_name)
        sheet.append(titles[1:])
        for row in rows:
            if row[0] == side:
                sheet.append([cell or None for cell in row[1:]])
        for index, title in enumerate(titles[1:], start=1):
            head = sheet.cell(row=1, column=index)
            head.font, head.fill = Font(bold=True), PatternFill('solid', fgColor='EEF2FB')
            letter = get_column_letter(index)
            sheet.column_dimensions[letter].width = WIDTHS.get(title, 11)
            if title in ('Formula', 'Value Map'):
                # Text, so that Excel does not turn an entry into a number or a formula of its own.
                sheet.column_dimensions[letter].number_format = '@'
                for number in range(2, sheet.max_row + 1):
                    sheet.cell(row=number, column=index).number_format = '@'
        sheet.freeze_panes = 'A2'
    book.save(target)


def write_log(target):
    import can

    with can.BLFWriter(str(target)) as writer:
        for step in range(101):
            time_ms = step * 10
            speed = min(120.0, 0.15 * time_ms)
            plug, fault = time_ms >= 700, 400 <= time_ms < 500
            for identifier, data in ((0x100, struct.pack('<HB5x', round(speed * 100), 4)),
                                     (0x200, bytes([plug | fault << 1, *bytes(7)])),
                                     (0x300, struct.pack('<H6x', 0 if plug or fault else round(min(speed, 80.0) * 10)))):
                writer.on_message_received(can.Message(timestamp=1_750_000_000 + time_ms / 1000, data=data,
                                                       arbitration_id=identifier, is_extended_id=False, channel=0))


if __name__ == '__main__':
    write_workbook(FOLDER / 'mapping.csv', FOLDER / 'mapping.xlsx')
    write_log(FOLDER / 'drive.blf')

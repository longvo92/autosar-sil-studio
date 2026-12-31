"""Exercise the public workbook import and replay commands with synthetic data only."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sil_casetable import load_case


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / 'examples/composition/project.json'
BOOK = PROJECT.with_name('report-calls.xlsx')


@unittest.skipUnless(importlib.util.find_spec('openpyxl'), 'Excel import needs openpyxl')
class TestExcel(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / 'case.xlsx'
        self.target = self.folder / 'case.json'

    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(PROJECT), *args],
                                cwd=self.folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors='replace')
        self.assertEqual(result.returncode == 0, success, result.stdout)
        self.assertNotIn('Traceback', result.stdout)
        return result.stdout

    def convert(self, source, target, success=True):
        return self.cli('--import-excel', source, '--excel-profile', 'steps-v1', '--output', target, success=success)

    def change(self, edit):
        from openpyxl import load_workbook

        book = load_workbook(BOOK)
        try:
            if isinstance(edit, dict):
                for address, value in edit.items():
                    book.active[address] = value
            else:
                edit(book.active)
            book.save(self.source)
        finally:
            book.close()

    def test_both_formats_and_native_replay(self):
        table = self.target.with_suffix('.csv')
        for path in (self.target, table):
            self.assertIn('12 checks', self.convert(BOOK, path))
            self.assertIn('VALID', self.cli('--check-test', path))
        spec = load_case(self.target)
        self.assertEqual(spec, load_case(table))
        self.assertEqual(spec['requirement'], 'SYN-REPORT-01')
        self.assertEqual(spec['steps'][1]['set'], {'sample': 9})
        work = self.folder / 'native'
        trace = self.cli('--work-dir', work, '--scenario', table)
        self.assertIn('5 ms call beta.Report.Send begin count=2 value.in=5', trace)
        self.assertIn('PASS 12 checks', trace)
        self.change({'M6': 273})
        wrong = self.folder / 'wrong.json'
        self.convert(self.source, wrong)
        failed = self.cli('--stage', 'replay', '--work-dir', work, '--scenario', wrong, success=False)
        self.assertIn('betaResult', failed)
        self.assertIn('273', failed)

    def test_profile_and_output_are_explicit(self):
        for options in ([], ['--excel-profile', 'unknown']):
            self.cli('--import-excel', BOOK, '--output', self.target, *options, success=False)
            self.assertFalse(self.target.exists())
        self.source.write_bytes(b'not a zip')
        self.assertIn('cannot open workbook', self.convert(self.source, self.target, False))
        self.assertFalse(self.target.exists())
        self.target.write_bytes(b'keep')
        self.assertIn('exists already', self.convert(BOOK, self.target, False))
        self.assertEqual(self.target.read_bytes(), b'keep')

    def test_invalid_workbooks_produce_no_case(self):
        for message, edit in (
                ('exactly one', lambda s: s.parent.create_sheet('Other')),
                ('merged', lambda s: s.merge_cells('L5:M5')),
                ('L5', {'L5': '=150+3'}),
                ('M6', {'M6': '#N/A'}),
                ('twice', {'M4': 'expect alphaResult'}),
                ('no expected values', lambda s: s.delete_cols(12, 4)),
                ('no values', {'L5': None, 'L6': None, 'L7': None}),
                ('whole milliseconds', {'B6': None}),
                ('multiple', {'B6': 6}),
                ('after', {'B6': 0}),
                ('UnknownSignal', {'L4': 'expect UnknownSignal'}),
                ('needs a value at 0 ms', {'E5': None})):
            with self.subTest(message=message):
                self.change(edit)
                self.assertIn(message, self.convert(self.source, self.target, False))
                self.assertFalse(self.target.exists())

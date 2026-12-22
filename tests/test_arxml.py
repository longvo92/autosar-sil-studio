import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from sil import generate, load_manifest
from sil_arxml import ArxmlError
from sil_model import parse_composition


ROOT = Path(__file__).resolve().parents[1]
CLANG = shutil.which('clang') or shutil.which('clang-tidy')


class TestArxml(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / 'examples/arxml', self.root / 'arxml')
        self.path = self.root / 'arxml/project.json'
        self.manual = self.path.with_name('expected_manifest.json')
        self.csv = self.path.with_name('normal.csv')

    def run_case(self, *args, project=None):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(project or self.path), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_manifest_matches_hand_reviewed_model(self):
        imported = load_manifest(self.path)
        expected = json.loads(self.manual.read_text())
        self.assertEqual(imported, expected)
        model = parse_composition(imported, self.path)
        self.assertEqual([event.period for event in model.events], [None, 10, 10])
        self.assertEqual(model.events[-1].offset, 5)
        leaves = [(leaf.suffix, leaf.limit) for leaf in model.types.leaves('Packet')]
        self.assertEqual(leaves, [('.code', 255), ('.readings[0]', 65535), ('.readings[1]', 65535)])
        self.assertEqual(model.signals[-1].writer.name, 'cluster__source.Link.Data')

    def test_export_manifest(self):
        output = self.root / 'resolved.json'
        result = self.run_case('--export-manifest', str(output))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(output.read_text()), json.loads(self.manual.read_text()))
        self.assertNotIn('Building for:', result.stdout)

    def test_arxml_and_manual_manifest_native_trace(self):
        traces = []
        for project in (self.path, self.manual):
            result = self.run_case(project=project)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn('5 ms expect.Output_Value=84 expected 84', result.stdout)
            self.assertIn('15 ms expect.Output_Value=287 expected 287', result.stdout)
            self.assertIn('5 ms call cluster__consumer.Remote.Adjust return status=0 result[0].out=20 result[1].out=30 state.out=8',
                          result.stdout)
            self.assertIn('15 ms call cluster__consumer.Remote.Adjust return status=9\n', result.stdout)
            traces.append([line.partition(': ')[2] for line in result.stdout.splitlines()
                           if line.startswith('1: ') and ' ms ' in line])
        self.assertEqual(traces[0], traces[1])

    def test_typed_call_observations(self):
        cfg = json.loads(self.path.read_text())
        cfg['schedule'][0]['offset_ms'] = 0
        self.path.write_text(json.dumps(cfg))
        with self.csv.open(newline='') as stream:
            row = next(csv.DictReader(stream))
        row.update({'expect.Output_Value': 84,
                    'expect.count.cluster__consumer.Local.Adjust': 1,
                    'expect.count.cluster__consumer.Remote.Adjust': 1,
                    'expect.in.cluster__consumer.Local.Adjust.sample.code': 7,
                    'expect.in.cluster__consumer.Local.Adjust.sample.readings[0]': 3,
                    'expect.out.cluster__consumer.Local.Adjust.result[1]': 10,
                    'expect.out.cluster__consumer.Remote.Adjust.result[0]': 20,
                    'expect.in.cluster__consumer.Remote.Adjust.state': 6,
                    'expect.out.cluster__consumer.Remote.Adjust.state': 8})
        with self.csv.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(row))
            writer.writeheader()
            writer.writerow(row)
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('expect.out.cluster__consumer.Remote.Adjust.result[0]=20 expected 20', result.stdout)

    def test_arxml_errors_include_file_and_line(self):
        cases = [
            ('interfaces.arxml', '/Types/AppPacket', '/Types/Missing', 'Unresolved reference'),
            ('interfaces.arxml', 'DEST="APPLICATION-RECORD-DATA-TYPE"', 'DEST="IMPLEMENTATION-DATA-TYPE"', 'Reference type mismatch'),
            ('interfaces.arxml', 'http://autosar.org/schema/r4.0', 'urn:invalid', 'Unsupported XML namespace'),
            ('types.arxml', 'FIXED-SIZE', 'VARIABLE-SIZE', 'Variable-size arrays'),
            ('types.arxml', '<CATEGORY>ARRAY</CATEGORY>', '<CATEGORY>DATA_REFERENCE</CATEGORY>', 'Unsupported implementation type category'),
            ('components.arxml', '<PERIOD>0.01</PERIOD>', '<PERIOD>0.0001</PERIOD>', 'integer millisecond period'),
            ('components.arxml', '<SYNCHRONOUS-SERVER-CALL-POINT>', '<ASYNCHRONOUS-SERVER-CALL-POINT>', 'Unsupported feature'),
            ('components.arxml', '>/If/PacketBus/Data</TARGET-DATA-PROTOTYPE-REF>', '>/If/WordBus/Value</TARGET-DATA-PROTOTYPE-REF>', 'member does not belong'),
            ('compositions.arxml', '>/Swc/Cluster/Ingress</TARGET-R-PORT-REF>', '>/Swc/Source/In</TARGET-R-PORT-REF>', 'Port does not belong'),
        ]
        for filename, old, new, expected in cases:
            with self.subTest(expected=expected):
                source = self.path.with_name(filename)
                original = source.read_text()
                changed = original.replace(old, new, 1)
                if old == '<SYNCHRONOUS-SERVER-CALL-POINT>':
                    changed = changed.replace('</SYNCHRONOUS-SERVER-CALL-POINT>', '</ASYNCHRONOUS-SERVER-CALL-POINT>', 1)
                self.assertNotEqual(original, changed)
                source.write_text(changed)
                try:
                    with self.assertRaisesRegex(ArxmlError, rf'\.arxml:\d+:.*{expected}'):
                        load_manifest(self.path)
                finally:
                    source.write_text(original)

    def test_missing_schedule_event(self):
        cfg = json.loads(self.path.read_text())
        cfg['schedule'].pop()
        self.path.write_text(json.dumps(cfg))
        with self.assertRaisesRegex(ArxmlError, r'components\.arxml:\d+: Missing explicit schedule order'):
            load_manifest(self.path)

    def test_type_mismatch_and_cycle(self):
        original = self.manual.read_text()
        cfg = json.loads(original)
        cfg['components']['cluster__consumer']['sr']['Link.Data']['type'] = 'Pair'
        self.manual.write_text(json.dumps(cfg))
        with self.assertRaisesRegex(ValueError, 'Signal type mismatch'):
            generate(self.manual, self.root / 'out')
        cfg = json.loads(original)
        cfg['types']['WordValue']['target'] = 'WordAlias'
        self.manual.write_text(json.dumps(cfg))
        with self.assertRaisesRegex(ValueError, 'Cyclic implementation type'):
            generate(self.manual, self.root / 'out')

    def test_typed_validation(self):
        original = self.csv.read_text()
        for changed, error in ((original.replace('0,7,2,3', '0,256,2,3'), 'Invalid value'),
                               (original.replace(',out.Remote_Adjust.result[1]', ''), 'Missing service response')):
            with self.subTest(error=error):
                self.csv.write_text(changed)
                with self.assertRaisesRegex(ValueError, error):
                    generate(self.path, self.root / 'out')

    @unittest.skipUnless(CLANG, 'Optional Clang tooling is unavailable')
    def test_optional_prototype_check(self):
        result = self.run_case('--check-prototypes', '--clang', CLANG)
        self.assertEqual(result.returncode, 0, result.stdout)
        source = self.path.with_name('consumer.c')
        source.write_text(source.read_text().replace('Rte_Write_Result_Value(result)', 'Rte_Write_Result_Value(&result)'))
        result = self.run_case('--check-prototypes', '--clang', CLANG)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('error:', result.stdout)
        self.assertNotIn('Building for:', result.stdout)

    @unittest.skipUnless(shutil.which('gcc'), 'Optional GCC compiler is unavailable')
    def test_gcc_typed_replay(self):
        result = self.run_case('--backend', 'gcc')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('15 ms expect.Output_Value=287 expected 287', result.stdout)

    @unittest.skipUnless(shutil.which('clang'), 'Optional Clang compiler is unavailable')
    def test_direct_clang_typed_replay(self):
        result = self.run_case('--backend', 'gcc', '--compiler', 'clang')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('15 ms expect.Output_Value=287 expected 287', result.stdout)

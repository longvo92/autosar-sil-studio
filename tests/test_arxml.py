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

    def mutate(self, filename, old, new):
        source = self.path.with_name(filename)
        original = source.read_text()
        self.assertIn(old, original)
        source.write_text(original.replace(old, new, 1))

    def restore(self):
        shutil.copytree(ROOT / 'examples/arxml', self.root / 'arxml', dirs_exist_ok=True)

    def import_problems(self, expected):
        """Import a defective project and match its problems, in order, against one pattern each."""
        with self.assertRaises(ArxmlError) as raised:
            load_manifest(self.path)
        errors = getattr(raised.exception, 'errors', [raised.exception])
        self.assertEqual(len(errors), len(expected), str(raised.exception))
        for error, pattern in zip(errors, expected):
            self.assertRegex(str(error), pattern)
        return str(raised.exception)

    def break_period(self):
        self.mutate('components.arxml', '<PERIOD>0.01</PERIOD>', '<PERIOD>0.0001</PERIOD>')

    def test_signed_and_wide_types(self):
        word = '<BASE-TYPE-SIZE>16</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>NONE'
        for size, encoding, name, valid, invalid in (('16', '2C', 'sint16', '-5', '-32769'),
                                                     ('32', 'NONE', 'uint32', '4294967295', '4294967296'),
                                                     ('32', 'NONE', 'uint32', '0', '-5')):
            with self.subTest(name=name, invalid=invalid):
                self.restore()
                self.mutate('types.arxml', word,
                            f'<BASE-TYPE-SIZE>{size}</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>{encoding}')
                self.mutate('compositions.arxml', '<VALUE>0</VALUE>', f'<VALUE>{valid}</VALUE>')
                manifest = load_manifest(self.path)
                self.assertEqual(manifest['types']['WordValue'], {'kind': 'alias', 'target': name})
                self.assertEqual(manifest['signals']['Output_Value']['initial'], int(valid))
                parse_composition(manifest, self.path)
                self.mutate('compositions.arxml', f'<VALUE>{valid}</VALUE>', f'<VALUE>{invalid}</VALUE>')
                self.import_problems([r'compositions\.arxml:\d+: Invalid numerical initial value'])

    def test_signed_replay(self):
        self.mutate('types.arxml', '<BASE-TYPE-SIZE>16</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>NONE',
                    '<BASE-TYPE-SIZE>16</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>2C')
        self.mutate('compositions.arxml', '<VALUE>0</VALUE>', '<VALUE>-5</VALUE>')
        with self.csv.open(newline='') as stream:
            rows = list(csv.DictReader(stream))
        rows[0]['expect.Output_Value'] = '-5'
        with self.csv.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('0 ms expect.Output_Value=-5 expected -5', result.stdout)

    def test_boolean_of_size_one(self):
        self.mutate('types.arxml', '<BASE-TYPE-SIZE>8</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>NONE',
                    '<BASE-TYPE-SIZE>1</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>BOOLEAN')
        manifest = load_manifest(self.path)
        self.assertEqual(manifest['types']['Small'], {'kind': 'alias', 'target': 'boolean'})
        parse_composition(manifest, self.path)

    def test_independent_problems_in_three_files(self):
        self.mutate('types.arxml', '>FIXED-SIZE<', '>VARIABLE-SIZE<')
        self.break_period()
        self.mutate('compositions.arxml', '>/Swc/Cluster/Ingress</TARGET-R-PORT-REF>',
                    '>/Swc/Source/In</TARGET-R-PORT-REF>')
        expected = [r'compositions\.arxml:\d+: Port does not belong',
                    r'components\.arxml:\d+: Expected a positive integer millisecond period',
                    r'types\.arxml:\d+: Variable-size arrays']
        message = self.import_problems(expected)
        self.assertTrue(message.startswith('3 problems found during ARXML import\n  '), message)
        self.assertEqual(self.import_problems(expected), message)
        output = self.root / 'resolved.json'
        result = self.run_case('--export-manifest', str(output))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('3 problems found', result.stdout)
        self.assertNotIn('Traceback', result.stdout)
        self.assertFalse(output.exists())

    def test_unreadable_files_stop_before_instantiation(self):
        self.mutate('types.arxml', '</AUTOSAR>', '')
        self.mutate('interfaces.arxml', 'http://autosar.org/schema/r4.0', 'urn:invalid')
        self.import_problems([r'interfaces\.arxml:\d+: Unsupported XML namespace', r'types\.arxml:\d+: '])

    def test_shared_bad_type_is_reported_once(self):
        # Pair is reached through both the S/R and the C/S interface.
        self.mutate('types.arxml', '>FIXED-SIZE<', '>VARIABLE-SIZE<')
        self.break_period()
        message = self.import_problems([r'millisecond period', r'Variable-size arrays'])
        self.assertNotIn('Cyclic', message)

    def test_each_record_field_is_checked(self):
        for name in ('Small', 'Pair'):
            self.mutate('types.arxml', f'>/Types/{name}</IMPLEMENTATION-DATA-TYPE-REF>',
                        f'>/Types/Missing{name}</IMPLEMENTATION-DATA-TYPE-REF>')
        self.import_problems([r'Unresolved reference /Types/MissingSmall', r'Unresolved reference /Types/MissingPair'])

    def test_instance_used_twice_reports_once(self):
        prototype = ('<SW-COMPONENT-PROTOTYPE><SHORT-NAME>consumer2</SHORT-NAME>'
                     '<TYPE-TREF DEST="APPLICATION-SW-COMPONENT-TYPE">/Swc/Consumer</TYPE-TREF></SW-COMPONENT-PROTOTYPE>')
        self.mutate('compositions.arxml', '</COMPONENTS>', prototype + '</COMPONENTS>')
        for tag in ('<ASSEMBLY-SW-CONNECTOR>', '</ASSEMBLY-SW-CONNECTOR>'):
            self.mutate('compositions.arxml', tag, tag.replace('ASSEMBLY', 'PASS-THROUGH'))
        self.mutate('components.arxml', '<EVENTS><TIMING-EVENT>',
                    '<PER-INSTANCE-MEMORYS><PER-INSTANCE-MEMORY><SHORT-NAME>State</SHORT-NAME></PER-INSTANCE-MEMORY>'
                    '</PER-INSTANCE-MEMORYS><EVENTS><TIMING-EVENT>')
        self.mutate('components.arxml', '/Swc/Consumer/Behavior/StepRun</START-ON-EVENT-REF><PERIOD>0.01<',
                    '/Swc/Consumer/Behavior/StepRun</START-ON-EVENT-REF><PERIOD>0.0001<')
        cfg = json.loads(self.path.read_text())
        cfg['instances']['cluster__consumer2'] = {'sources': ['consumer.c']}
        cfg['schedule'].append({'instance': 'cluster__consumer2', 'event': 'StepEvent', 'order': 30})
        self.path.write_text(json.dumps(cfg))
        self.import_problems([r'Unsupported connector PASS-THROUGH-SW-CONNECTOR',
                              r'Unsupported feature PER-INSTANCE-MEMORYS', r'millisecond period'])

    def test_failed_items_do_not_cascade(self):
        def missing_interface():
            self.mutate('components.arxml', '"SENDER-RECEIVER-INTERFACE">/If/WordBus<',
                        '"SENDER-RECEIVER-INTERFACE">/If/Missing<')
            self.break_period()

        def missing_component():
            self.mutate('compositions.arxml', '>/Swc/Consumer</TYPE-TREF>', '>/Swc/Missing</TYPE-TREF>')
            self.break_period()

        def unsupported_event():
            self.mutate('components.arxml', '<TIMING-EVENT>', '<BACKGROUND-EVENT>')
            self.mutate('components.arxml', '</TIMING-EVENT>', '</BACKGROUND-EVENT>')
            for tag in ('<ASSEMBLY-SW-CONNECTOR>', '</ASSEMBLY-SW-CONNECTOR>'):
                self.mutate('compositions.arxml', tag, tag.replace('ASSEMBLY', 'PASS-THROUGH'))

        def provided_required_port():
            port = ('<SHORT-NAME>Local</SHORT-NAME><REQUIRED-INTERFACE-TREF DEST="CLIENT-SERVER-INTERFACE">'
                    '/If/Operation</REQUIRED-INTERFACE-TREF>')
            self.mutate('components.arxml', f'<R-PORT-PROTOTYPE>{port}</R-PORT-PROTOTYPE>',
                        f'<PR-PORT-PROTOTYPE>{port}</PR-PORT-PROTOTYPE>')
            self.break_period()

        def missing_server_event():
            source = self.path.with_name('components.arxml')
            text = source.read_text()
            start, end = text.index('<OPERATION-INVOKED-EVENT>'), '</OPERATION-INVOKED-EVENT>'
            source.write_text(text[:start] + text[text.index(end) + len(end):])
            self.mutate('compositions.arxml', '>/Swc/Cluster/Ingress</TARGET-R-PORT-REF>',
                        '>/Swc/Source/In</TARGET-R-PORT-REF>')

        def unnamed_event():
            self.mutate('components.arxml', '<INIT-EVENT><SHORT-NAME>InitEvent</SHORT-NAME>', '<INIT-EVENT>')
            self.break_period()

        def schedule_typo():
            self.path.write_text(self.path.read_text().replace('"StepEvent", "order": 20', '"StepEvnt", "order": 20'))
            self.break_period()

        def misnamed_instance():
            self.path.write_text(self.path.read_text().replace('"cluster__source": {', '"cluster__sorce": {'))
            self.break_period()

        period = r'millisecond period'
        original = self.path.read_text()
        for defect, expected in (
                (missing_interface, [period, r'Unresolved reference /If/Missing']),
                (missing_component, [r'Unresolved reference /Swc/Missing', period]),
                (unsupported_event, [r'Unsupported connector', r'Unsupported runnable event BACKGROUND-EVENT']),
                (provided_required_port, [period, r'Unsupported feature PR-PORT-PROTOTYPE']),
                (missing_server_event, [r'Port does not belong', r'Unresolved runnable event']),
                (unnamed_event, [r'Expected one SHORT-NAME', period]),
                (schedule_typo, [period, r'Unknown or duplicate scheduled event']),
                (misnamed_instance, [period, r'Instance source mapping must match'])):
            with self.subTest(defect=defect.__name__):
                self.restore()
                self.path.write_text(original)
                defect()
                self.import_problems(expected)

    def test_inter_runnable_variables_are_rejected(self):
        def declaration(tag):
            return f'<{tag}><VARIABLE-DATA-PROTOTYPE><SHORT-NAME>State</SHORT-NAME></VARIABLE-DATA-PROTOTYPE></{tag}>'

        def access(tag):
            return f'<{tag}><VARIABLE-ACCESS><SHORT-NAME>State</SHORT-NAME></VARIABLE-ACCESS></{tag}>'

        explicit, implicit = 'EXPLICIT-INTER-RUNNABLE-VARIABLES', 'IMPLICIT-INTER-RUNNABLE-VARIABLES'
        for declared, accessed, named in ((explicit, 'READ-LOCAL-VARIABLES', explicit),
                                          (implicit, 'WRITTEN-LOCAL-VARIABLES', implicit),
                                          (None, 'READ-LOCAL-VARIABLES', 'READ-LOCAL-VARIABLES'),
                                          (None, 'WRITTEN-LOCAL-VARIABLES', 'WRITTEN-LOCAL-VARIABLES')):
            with self.subTest(declared=declared, accessed=accessed):
                self.restore()
                if declared:
                    self.mutate('components.arxml', '<EVENTS><TIMING-EVENT>',
                                declaration(declared) + '<EVENTS><TIMING-EVENT>')
                self.mutate('components.arxml', '<SERVER-CALL-POINTS>', access(accessed) + '<SERVER-CALL-POINTS>')
                self.import_problems([rf'components\.arxml:\d+: Unsupported feature {named}( |$)'])
        self.restore()
        self.mutate('components.arxml', '<EVENTS><TIMING-EVENT>', f'<{implicit}/><EVENTS><TIMING-EVENT>')
        load_manifest(self.path)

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

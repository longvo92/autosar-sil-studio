import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from sil_codegen import generate, load_manifest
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

    def test_timing_offset_and_sidecar_agreement(self):
        for component in ('Source', 'Consumer'):
            prefix = f'/Swc/{component}/Behavior/StepRun</START-ON-EVENT-REF>'
            self.mutate('components.arxml', prefix, prefix + '<OFFSET>0.005</OFFSET>')
        model = parse_composition(load_manifest(self.path), self.path)
        self.assertEqual([event.offset for event in model.events[1:]], [5, 5])
        cfg = json.loads(self.path.read_text())
        cfg['schedule'][0]['offset_ms'] = 0
        self.path.write_text(json.dumps(cfg))
        with self.assertRaisesRegex(ArxmlError, 'offset_ms'):
            load_manifest(self.path)

    def test_native_replay_uses_arxml_offset_without_sidecar_offset(self):
        ref = '/Swc/Consumer/Behavior/StepRun</START-ON-EVENT-REF>'
        self.mutate('components.arxml', ref, ref + '<OFFSET>0.005</OFFSET>')
        cfg = json.loads(self.path.read_text())
        del cfg['schedule'][0]['offset_ms']
        self.path.write_text(json.dumps(cfg))
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        for time, count in ((0, 0), (5, 1), (10, 0), (15, 1)):
            self.assertIn(f'{time} ms expect.count.cluster__consumer.Remote.Adjust={count} expected {count}',
                          result.stdout)

    def test_fractional_millisecond_offset_is_rejected(self):
        prefix = '/Swc/Source/Behavior/StepRun</START-ON-EVENT-REF>'
        self.mutate('components.arxml', prefix, prefix + '<OFFSET>0.0001</OFFSET>')
        with self.assertRaisesRegex(ArxmlError, 'OFFSET'):
            load_manifest(self.path)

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
                               (original.replace(',out.Remote_Adjust.result[1]', ',out.Remote_Adjust.result[2]'),
                                'Unknown field')):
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

    def test_unsupported_inter_runnable_variables_are_rejected(self):
        def declaration(tag):
            return f'<{tag}><VARIABLE-DATA-PROTOTYPE><SHORT-NAME>State</SHORT-NAME></VARIABLE-DATA-PROTOTYPE></{tag}>'

        def access(tag):
            return f'<{tag}><VARIABLE-ACCESS><SHORT-NAME>State</SHORT-NAME></VARIABLE-ACCESS></{tag}>'

        explicit, implicit = 'EXPLICIT-INTER-RUNNABLE-VARIABLES', 'IMPLICIT-INTER-RUNNABLE-VARIABLES'
        rejected = rf'components\.arxml:\d+: Unsupported feature {implicit}( |$)'
        no_variable = r'components\.arxml:\d+: Expected one ACCESSED-VARIABLE'
        # Explicit variables are supported, so a declaration without a type and an access without a variable
        # are defects of their own. An implicit declaration is rejected and hides its accesses.
        for declared, accessed, expected in (
                (implicit, 'WRITTEN-LOCAL-VARIABLES', [rejected]),
                (explicit, 'READ-LOCAL-VARIABLES', [r'components\.arxml:\d+: Expected one TYPE-TREF', no_variable]),
                (None, 'READ-LOCAL-VARIABLES', [no_variable]),
                (None, 'WRITTEN-LOCAL-VARIABLES', [no_variable])):
            with self.subTest(declared=declared, accessed=accessed):
                self.restore()
                if declared:
                    self.mutate('components.arxml', '<EVENTS><TIMING-EVENT>',
                                declaration(declared) + '<EVENTS><TIMING-EVENT>')
                self.mutate('components.arxml', '<SERVER-CALL-POINTS>', access(accessed) + '<SERVER-CALL-POINTS>')
                self.import_problems(expected)
        self.restore()
        self.mutate('components.arxml', '<EVENTS><TIMING-EVENT>', f'<{implicit}/><EVENTS><TIMING-EVENT>')
        load_manifest(self.path)

    def remove(self, composition, tag, name):
        source = self.path.with_name('compositions.arxml')
        text = source.read_text()
        start = text.index(f'<{tag}><SHORT-NAME>{name}</SHORT-NAME>', text.index(f'<SHORT-NAME>{composition}</SHORT-NAME>'))
        end = text.index(f'</{tag}>', start) + len(f'</{tag}>')
        source.write_text(text[:start] + text[end:])

    def rename(self, renames):
        for path in (self.csv, self.path):
            text = path.read_text()
            for old, new in renames.items():
                text = text.replace(old, new)
            path.write_text(text)

    def disconnect_root(self):
        for port, connector in (('Input', 'RootInput'), ('Output', 'RootOutput'), ('Remote', 'RootRemote')):
            self.remove('Root', 'DELEGATION-SW-CONNECTOR', connector)
            self.remove('Root', 'R-PORT-PROTOTYPE' if port != 'Output' else 'P-PORT-PROTOTYPE', port)

    def test_unconnected_leaf_ports_import_export_and_replay(self):
        self.disconnect_root()
        for port, connector, tag in (('Ingress', 'DelegateInput', 'R-PORT-PROTOTYPE'),
                                     ('Egress', 'DelegateOutput', 'P-PORT-PROTOTYPE'),
                                     ('Remote', 'DelegateRemote', 'R-PORT-PROTOTYPE')):
            self.remove('Cluster', 'DELEGATION-SW-CONNECTOR', connector)
            self.remove('Cluster', tag, port)
        self.rename({'Input_Data': 'cluster__source_In_Data', 'Output_Value': 'cluster__consumer_Result_Value',
                     'Remote_Adjust': 'cluster__consumer_Remote_Adjust'})
        manifest = load_manifest(self.path)
        signal = manifest['signals']['cluster__source_In_Data']
        self.assertIs(signal['unconnected'], True)
        self.assertNotIn('writer', signal)
        self.assertEqual(signal['readers'], ['cluster__source.In.Data'])
        service = manifest['services']['cluster__consumer_Remote_Adjust']
        self.assertEqual(service, {'clients': ['cluster__consumer.Remote.Adjust'], 'unconnected': True,
                                   'offered_by': ['cluster__source.Srv'], 'default': 'automatic'})
        unused = manifest['signals']['cluster__consumer_Result_Value']
        self.assertEqual(unused, {'readers': [], 'writer': 'cluster__consumer.Result.Value'})

        exported = self.path.with_name('resolved.json')
        result = self.run_case('--export-manifest', str(exported))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(exported.read_text()), manifest)
        for project in (self.path, exported):
            result = self.run_case(project=project)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn('15 ms expect.cluster__consumer_Result_Value=287 expected 287', result.stdout)
            self.assertIn('  unconnected input cluster__source_In_Data\n'
                          '  operation cluster__consumer_Remote_Adjust is not connected although cluster__source.Srv '
                          'provides its interface; a connector may be missing\n'
                          '  unconnected operation cluster__consumer_Remote_Adjust\n', result.stdout)

    def test_unconnected_operation_without_call_point_needs_no_stub(self):
        self.disconnect_root()
        cfg = json.loads(self.path.read_text())
        cfg['initials'] = {'cluster_Ingress_Data': cfg['initials'].pop('Input_Data')}
        self.path.write_text(json.dumps(cfg))
        source = self.path.with_name('components.arxml')
        text = source.read_text()
        start = text.index('<SYNCHRONOUS-SERVER-CALL-POINT><SHORT-NAME>RemoteCall</SHORT-NAME>')
        end = text.index('</SYNCHRONOUS-SERVER-CALL-POINT>', start) + len('</SYNCHRONOUS-SERVER-CALL-POINT>')
        source.write_text(text[:start] + text[end:])
        manifest = load_manifest(self.path)
        self.assertNotIn('cluster_Remote_Adjust', manifest['services'])
        operations = manifest['components']['cluster__consumer']['cs']
        self.assertEqual(list(operations), ['Local.Adjust'])
        parse_composition(manifest, self.path)

    def test_nested_composition_port_without_outer_connection(self):
        self.disconnect_root()
        cfg = json.loads(self.path.read_text())
        cfg['initials'] = {'cluster_Ingress_Data': cfg['initials'].pop('Input_Data')}
        self.path.write_text(json.dumps(cfg))
        manifest = load_manifest(self.path)
        signal = manifest['signals']['cluster_Ingress_Data']
        self.assertEqual((signal['unconnected'], signal['readers']), (True, ['cluster__source.In.Data']))
        self.assertIs(manifest['services']['cluster_Remote_Adjust']['unconnected'], True)
        # The provided composition port only ends one level further out: an unused output, not an assumption.
        self.assertEqual(manifest['signals']['cluster__consumer_Result_Value'],
                         {'readers': [], 'writer': 'cluster__consumer.Result.Value'})

    def test_unconnected_provided_operation_is_rejected(self):
        self.remove('Cluster', 'ASSEMBLY-SW-CONNECTOR', 'LocalConnection')
        self.import_problems([r'components\.arxml:\d+: Unresolved or ambiguous provider/requester connection'])

    def test_dangling_composition_port_is_rejected(self):
        self.remove('Cluster', 'DELEGATION-SW-CONNECTOR', 'DelegateInput')
        self.remove('Root', 'DELEGATION-SW-CONNECTOR', 'RootInput')
        self.import_problems([r'compositions\.arxml:\d+: Ambiguous or unresolved delegated port'] * 2)

    def test_sidecar_responses(self):
        cfg = json.loads(self.path.read_text())
        response = {'status': 0, 'out': {'result': [20, 30], 'state': 8}}
        cfg['responses'] = {'Remote_Adjust': response}
        self.path.write_text(json.dumps(cfg))
        self.assertEqual(load_manifest(self.path)['services']['Remote_Adjust']['default'], response)
        with self.csv.open(newline='') as stream:
            rows = [{name: value for name, value in row.items()
                     if not name.startswith(('status.', 'out.'))} for row in csv.DictReader(stream)][:2]
        with self.csv.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('5 ms expect.Output_Value=84 expected 84', result.stdout)
        self.assertIn('  operation Remote_Adjust answers status=0 out.result[0]=20 out.result[1]=30 out.state=8\n',
                      result.stdout)
        cfg['responses'] = {'Nope': response, 'cluster__source_Srv_Adjust': response}
        self.path.write_text(json.dumps(cfg))
        self.import_problems([r"Response for services with a server \['cluster__source_Srv_Adjust'\]",
                              r"Unknown response services \['Nope'\]"])

    def test_an_operation_without_a_provider_is_answered_with_zeros(self):
        # Remote reaches the edge of the composition, where nothing provides it and the project says nothing.
        self.assertEqual(load_manifest(self.path)['services']['Remote_Adjust']['default'], 'automatic')
        with self.csv.open(newline='') as stream:
            rows = list(csv.DictReader(stream))[:2]
        for kept, line in (((), 'response, answered with status=0 and zero in result, state'),
                           (('status.Remote_Adjust', 'out.Remote_Adjust.state'),
                            'out.result[0], taken as 0; out.result[1], taken as 0')):
            with self.subTest(kept=kept):
                shown = [{name: value for name, value in row.items() if name in kept
                          or not name.startswith(('status.', 'out.', 'expect.'))} for row in rows]
                for row in shown:
                    row['expect.status.cluster__consumer.Remote.Adjust'] = 0
                    row['expect.out.cluster__consumer.Remote.Adjust.result[1]'] = 0
                # The runnable is due at 5 ms only.
                scenario = self.csv.with_name('open.csv')
                cfg = json.loads(self.path.read_text())
                cfg['schedule'][0]['offset_ms'] = 0
                self.path.write_text(json.dumps(cfg))
                with scenario.open('w', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=list(shown[0]))
                    writer.writeheader()
                    writer.writerow(shown[0])
                result = self.run_case('--scenario', scenario)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn(f'  operation Remote_Adjust has no provider and no given {line}\n', result.stdout)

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


BASES = {'uint8': ('8', 'NONE'), 'uint16': ('16', 'NONE'), 'sint16': ('16', '2C'), 'float32': ('32', 'IEEE754'),
         'boolean': ('8', 'BOOLEAN')}
SIGNAL = 'writer_Out_Value'


def named(tag, name, body=''):
    return f'<{tag}><SHORT-NAME>{name}</SHORT-NAME>{body}</{tag}>'


def data_props(body):
    return ('<SW-DATA-DEF-PROPS><SW-DATA-DEF-PROPS-VARIANTS><SW-DATA-DEF-PROPS-CONDITIONAL>'
            f'{body}</SW-DATA-DEF-PROPS-CONDITIONAL></SW-DATA-DEF-PROPS-VARIANTS></SW-DATA-DEF-PROPS>')


def ref(tag, dest, name):
    return f'<{tag} DEST="{dest}">/P/{name}</{tag}>'


def method_ref(name):
    return data_props(ref('COMPU-METHOD-REF', 'COMPU-METHOD', name)) if name else ''


def unit_ref(name):
    return ref('UNIT-REF', 'UNIT', name) if name else ''


def compu_method(name, category, scales='', direction='COMPU-INTERNAL-TO-PHYS', unit=None):
    body = f'<CATEGORY>{category}</CATEGORY>{unit_ref(unit)}'
    if scales:
        body += f'<{direction}><COMPU-SCALES>{scales}</COMPU-SCALES></{direction}>'
    return named('COMPU-METHOD', name, body)


def linear(name, numerator, denominator=('1',), **options):
    def values(items):
        return ''.join(f'<V>{item}</V>' for item in items)

    return compu_method(name, 'LINEAR', '<COMPU-SCALE><COMPU-RATIONAL-COEFFS>'
                        f'<COMPU-NUMERATOR>{values(numerator)}</COMPU-NUMERATOR>'
                        f'<COMPU-DENOMINATOR>{values(denominator)}</COMPU-DENOMINATOR>'
                        '</COMPU-RATIONAL-COEFFS></COMPU-SCALE>', **options)


def texttable(name, entries):
    scales = ''.join(f'<COMPU-SCALE><LOWER-LIMIT INTERVAL-TYPE="CLOSED">{low}</LOWER-LIMIT>'
                     f'<UPPER-LIMIT INTERVAL-TYPE="CLOSED">{high}</UPPER-LIMIT>'
                     f'<COMPU-CONST><VT>{text}</VT></COMPU-CONST></COMPU-SCALE>' for low, high, text in entries)
    return compu_method(name, 'TEXTTABLE', scales)


def physical(value, category='VALUE', tag='V', unit=None):
    return (f'<APPLICATION-VALUE-SPECIFICATION><CATEGORY>{category}</CATEGORY><SW-VALUE-CONT>{unit_ref(unit)}'
            f'<SW-VALUES-PHYS><{tag}>{value}</{tag}></SW-VALUES-PHYS></SW-VALUE-CONT>'
            '</APPLICATION-VALUE-SPECIFICATION>')


def numerical(value):
    return f'<NUMERICAL-VALUE-SPECIFICATION><VALUE>{value}</VALUE></NUMERICAL-VALUE-SPECIFICATION>'


def constant_reference(name):
    return f'<CONSTANT-REFERENCE>{ref("CONSTANT-REF", "CONSTANT-SPECIFICATION", name)}</CONSTANT-REFERENCE>'


def constant(name, value):
    return named('CONSTANT-SPECIFICATION', name, f'<VALUE-SPEC>{value}</VALUE-SPEC>')


# phys = -40 + 0.1 * raw
OFFSET = linear('Scale', ('-40', '0.1'))
ARRAY_VALUE = '<ARRAY-VALUE-SPECIFICATION/>'


class TestArxmlInitialValues(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'project.json'

    def write(self, sent=None, received=None, *, impl='uint16', element='Value', application='', own='',
              implementation='', methods=(), extra=(), sidecar=None, connector='ASSEMBLY-SW-CONNECTOR'):
        base = 'uint16' if impl == 'record' else impl
        size, encoding = BASES[base]

        def implementation_type(name, category, body):
            return named('IMPLEMENTATION-DATA-TYPE', name, f'<CATEGORY>{category}</CATEGORY>{body}')

        def alias_ref(name):
            return data_props(ref('IMPLEMENTATION-DATA-TYPE-REF', 'IMPLEMENTATION-DATA-TYPE', name))

        base_ref = ref('BASE-TYPE-REF', 'SW-BASE-TYPE', 'Base')
        if implementation:
            base_ref += ref('COMPU-METHOD-REF', 'COMPU-METHOD', implementation)
        fields = ''.join(named('IMPLEMENTATION-DATA-TYPE-ELEMENT', field,
                               '<CATEGORY>TYPE_REFERENCE</CATEGORY>' + alias_ref('Value')) for field in ('low', 'high'))
        types = [
            named('SW-BASE-TYPE', 'Base',
                  f'<BASE-TYPE-SIZE>{size}</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>{encoding}</BASE-TYPE-ENCODING>'),
            implementation_type('Value', 'VALUE', data_props(base_ref)),
            implementation_type('Alias', 'TYPE_REFERENCE', alias_ref('Value')),
            implementation_type('Record', 'STRUCTURE', f'<SUB-ELEMENTS>{fields}</SUB-ELEMENTS>'),
            named('APPLICATION-PRIMITIVE-DATA-TYPE', 'App', method_ref(application)),
            named('DATA-TYPE-MAPPING-SET', 'Maps', '<DATA-TYPE-MAPS><DATA-TYPE-MAP>'
                  + ref('APPLICATION-DATA-TYPE-REF', 'APPLICATION-PRIMITIVE-DATA-TYPE', 'App')
                  + ref('IMPLEMENTATION-DATA-TYPE-REF', 'IMPLEMENTATION-DATA-TYPE',
                        'Record' if impl == 'record' else 'Alias')
                  + '</DATA-TYPE-MAP></DATA-TYPE-MAPS>'),
        ]
        if element == 'Value':
            tref = ref('TYPE-TREF', 'APPLICATION-PRIMITIVE-DATA-TYPE', 'App')
        else:
            tref = ref('TYPE-TREF', 'IMPLEMENTATION-DATA-TYPE', element)
        interface = named('SENDER-RECEIVER-INTERFACE', 'If', '<DATA-ELEMENTS>'
                          + named('VARIABLE-DATA-PROTOTYPE', 'Value', method_ref(own) + tref) + '</DATA-ELEMENTS>')

        def component(name, tag, port, side, spec, value):
            specs = ''
            if value is not None:
                specs = (f'<{side}-COM-SPECS><{spec}>'
                         + ref('DATA-ELEMENT-REF', 'VARIABLE-DATA-PROTOTYPE', 'If/Value')
                         + f'<INIT-VALUE>{value}</INIT-VALUE></{spec}></{side}-COM-SPECS>')
            ports = named(tag, port, specs + ref(f'{side}-INTERFACE-TREF', 'SENDER-RECEIVER-INTERFACE', 'If'))
            event = named('TIMING-EVENT', 'Tick', ref('START-ON-EVENT-REF', 'RUNNABLE-ENTITY', f'{name}/B/Run')
                          + '<PERIOD>0.01</PERIOD>')
            behavior = named('SWC-INTERNAL-BEHAVIOR', 'B', f'<EVENTS>{event}</EVENTS><RUNNABLES>'
                             + named('RUNNABLE-ENTITY', 'Run', '<SYMBOL>Step</SYMBOL>') + '</RUNNABLES>')
            return named('APPLICATION-SW-COMPONENT-TYPE', name,
                         f'<PORTS>{ports}</PORTS><INTERNAL-BEHAVIORS>{behavior}</INTERNAL-BEHAVIORS>')

        def iref(tag, instance, type_name, port_tag, port):
            return (f'<{tag}-IREF>' + ref('CONTEXT-COMPONENT-REF', 'SW-COMPONENT-PROTOTYPE', f'Top/{instance}')
                    + ref(f'TARGET-{port_tag[0]}-PORT-REF', port_tag, f'{type_name}/{port}') + f'</{tag}-IREF>')

        prototypes = ''.join(named('SW-COMPONENT-PROTOTYPE', name,
                                   ref('TYPE-TREF', 'APPLICATION-SW-COMPONENT-TYPE', name.title()))
                             for name in ('writer', 'reader'))
        connection = named(connector, 'Link', iref('PROVIDER', 'writer', 'Writer', 'P-PORT-PROTOTYPE', 'Out')
                           + iref('REQUESTER', 'reader', 'Reader', 'R-PORT-PROTOTYPE', 'In'))
        elements = [
            *types, interface, *methods, *extra, named('UNIT', 'kmh'), named('UNIT', 'mps'),
            component('Writer', 'P-PORT-PROTOTYPE', 'Out', 'PROVIDED', 'NONQUEUED-SENDER-COM-SPEC', sent),
            component('Reader', 'R-PORT-PROTOTYPE', 'In', 'REQUIRED', 'NONQUEUED-RECEIVER-COM-SPEC', received),
            named('COMPOSITION-SW-COMPONENT-TYPE', 'Top',
                  f'<COMPONENTS>{prototypes}</COMPONENTS><CONNECTORS>{connection}</CONNECTORS>'),
        ]
        self.path.with_name('model.arxml').write_text(
            '<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>'
            + named('AR-PACKAGE', 'P', f'<ELEMENTS>{"".join(elements)}</ELEMENTS>') + '</AR-PACKAGES></AUTOSAR>')
        cfg = {'arxml': ['model.arxml'], 'composition': '/P/Top',
               'instances': {name: {'sources': [f'{name}.c']} for name in ('writer', 'reader')},
               'schedule': [{'instance': name, 'event': 'Tick', 'order': order}
                            for order, name in enumerate(('writer', 'reader'))]}
        if sidecar is not None:
            cfg['initials'] = {SIGNAL: sidecar}
        self.path.write_text(json.dumps(cfg))

    def initial(self, *args, **options):
        self.write(*args, **options)
        return load_manifest(self.path)['signals'][SIGNAL]['initial']

    def rejected(self, pattern, *args, **options):
        self.write(*args, **options)
        with self.assertRaisesRegex(ArxmlError, pattern):
            load_manifest(self.path)

    def test_linear_physical_values(self):
        # Each raw value is worked out by hand from the coefficients of its CompuMethod.
        cases = [
            (OFFSET, 'uint16', '25', 650),                                      # (25 + 40) / 0.1
            (OFFSET, 'uint16', '-40', 0),
            (OFFSET, 'sint16', '-55', -150),                                    # (-55 + 40) / 0.1
            (linear('Scale', ('0', '1'), ('128',)), 'sint16', '-1.5', -192),    # -1.5 * 128
            (linear('Scale', ('10', '2'), ('4',)), 'uint16', '7.5', 10),        # (7.5 * 4 - 10) / 2
            (linear('Scale', ('400', '10'), direction='COMPU-PHYS-TO-INTERNAL'), 'uint16', '-12.3', 277),
            (OFFSET, 'float32', '1.25', 412.5),                                 # (1.25 + 40) / 0.1
            # An exporter writes 1/3 with a finite number of digits: 1 / 0.333333333333333 is 3.000000000000003.
            (linear('Scale', ('0', '0.333333333333333')), 'uint16', '1', 3),
        ]
        for method, impl, value, raw in cases:
            with self.subTest(method=method, impl=impl, value=value):
                result = self.initial(physical(value), impl=impl, application='Scale', methods=[method])
                self.assertEqual((result, type(result)), (raw, type(raw)))

    def test_identical_values(self):
        identical = compu_method('Same', 'IDENTICAL')
        self.assertEqual(self.initial(physical('42'), application='Same', methods=[identical]), 42)
        self.assertEqual(self.initial(physical('7', tag='VF')), 7)
        self.assertEqual(self.initial(physical('1.5E+2')), 150)
        self.assertEqual(self.initial(physical('3.0000005')), 3)

    def test_physical_value_must_be_exact_and_in_range(self):
        cases = [
            (OFFSET, 'uint16', '25.05', r'Physical value 25\.05 .*/P/Scale.* 650\.5'),
            (OFFSET, 'uint16', '-40.1', r'Physical value -40\.1 .*/P/Scale.* -1.*range'),
            (OFFSET, 'uint8', '0', r'Physical value 0 .*/P/Scale.* 400.*range'),
            (compu_method('Scale', 'IDENTICAL'), 'uint16', '3.000002', r'Physical value 3\.000002 .* 3\.000002'),
            (OFFSET, 'uint16', '0x10', 'Invalid decimal value'),
            (linear('Scale', ('1', '0')), 'uint16', '1', 'LINEAR CompuMethod'),
            (linear('Scale', ('1', '2', '3')), 'uint16', '1', 'LINEAR CompuMethod'),
            (linear('Scale', ('0', '3')), 'uint16', '1e400', 'not an integer'),
        ]
        for method, impl, value, pattern in cases:
            with self.subTest(value=value, pattern=pattern):
                self.rejected(rf'model\.arxml:\d+: .*{pattern}', physical(value), impl=impl, application='Scale',
                              methods=[method])

    def test_text_tables_and_booleans(self):
        mode = texttable('Mode', [(0, 0, 'OFF'), (1, 1, 'ON'), (2, 2, 'AUTO'), (3, 5, 'ERROR'),
                                  (6, 6, 'TWIN'), (7, 7, 'TWIN')])
        options = {'impl': 'uint8', 'application': 'Mode', 'methods': [mode]}
        self.assertEqual(self.initial(physical('AUTO', tag='VT'), **options), 2)
        for value, tag, pattern in (('SLEEP', 'VT', "No text table entry .*'SLEEP'"),
                                    ('ERROR', 'VT', 'range'),
                                    ('TWIN', 'VT', "Several text table entries .*'TWIN'"),
                                    ('1', 'V', 'Numerical value 1 .*TEXTTABLE')):
            with self.subTest(value=value):
                self.rejected(pattern, physical(value, tag=tag), **options)
        table = texttable('Flag', [(0, 0, 'FALSE'), (1, 1, 'TRUE')])
        options = {'impl': 'boolean', 'application': 'Flag', 'methods': [table]}
        self.assertEqual(self.initial(physical('TRUE', 'BOOLEAN', 'VT'), **options), 1)
        self.assertEqual(self.initial(physical('1', 'BOOLEAN'), **options), 1)
        self.rejected('Numerical value 2 .*TEXTTABLE', physical('2', 'BOOLEAN'), **options)
        for text, raw in (('True', 1), ('fALSE', 0)):
            with self.subTest(text=text):
                self.assertEqual(self.initial(physical(text, 'BOOLEAN', 'VT'), impl='boolean'), raw)
        self.rejected("Unsupported text value 'yes'", physical('yes', 'BOOLEAN', 'VT'), impl='boolean')
        self.rejected("Unsupported text value 'high'", physical('high', tag='VT'))

    def test_units_and_categories(self):
        method = linear('Scale', ('0', '1'), unit='kmh')
        options = {'application': 'Scale', 'methods': [method]}
        self.assertEqual(self.initial(physical('5', unit='kmh'), **options), 5)
        self.rejected('unit conversion is unsupported', physical('5', unit='mps'), **options)
        table = compu_method('Scale', 'SCALE_LINEAR')
        self.rejected('Unsupported CompuMethod category SCALE_LINEAR', physical('5'), application='Scale',
                      methods=[table])
        self.rejected('Unsupported APPLICATION-VALUE-SPECIFICATION category CURVE', physical('5', 'CURVE'))
        self.rejected('exactly one physical value', physical('5</V><V>6'))

    def test_compu_method_lookup(self):
        double = linear('Double', ('0', '2'))
        tenth = linear('Tenth', ('0', '0.1'))
        methods = [double, tenth]
        self.assertEqual(self.initial(physical('4'), application='Tenth', own='Double', methods=methods), 2)
        self.assertEqual(self.initial(physical('4'), application='Tenth', implementation='Double',
                                      methods=methods), 40)
        self.assertEqual(self.initial(physical('4'), implementation='Double', methods=methods), 2)
        self.assertEqual(self.initial(physical('4'), element='Alias', implementation='Double', methods=methods), 2)

    def test_constant_references(self):
        constants = [constant('First', constant_reference('Second')), constant('Second', physical('25'))]
        options = {'application': 'Scale', 'methods': [OFFSET]}
        self.assertEqual(self.initial(constant_reference('First'), extra=constants, **options), 650)
        loop = [constant('First', constant_reference('Second')), constant('Second', constant_reference('First'))]
        self.rejected(r'model\.arxml:\d+: Cyclic constant reference /P/', constant_reference('First'), extra=loop,
                      **options)
        self.rejected('Unresolved reference /P/Missing', constant_reference('Missing'), **options)
        # A cycle is a defect of the model, so the sidecar does not hide it.
        self.rejected('Cyclic constant reference', constant_reference('First'), extra=loop, sidecar=1, **options)

    def test_sidecar_replaces_unsupported_forms_only(self):
        unsupported = [
            (ARRAY_VALUE, {}, 'Unsupported ARXML initial value', 5),
            (physical('5'), {'application': 'Scale', 'methods': [compu_method('Scale', 'SCALE_LINEAR')]},
             'SCALE_LINEAR', 5),
            (physical('5', 'CURVE'), {}, 'CURVE', 5),
            (numerical('5'), {'impl': 'record'}, 'aggregate type Record', {'low': 1, 'high': 2}),
            (physical('5'), {'impl': 'record'}, 'aggregate type Record', {'low': 1, 'high': 2}),
            (constant_reference('Whole'), {'impl': 'record', 'extra': [constant('Whole', ARRAY_VALUE)]},
             'Unsupported ARXML initial value', {'low': 1, 'high': 2}),
        ]
        for value, options, pattern, replacement in unsupported:
            with self.subTest(value=value, pattern=pattern):
                self.rejected(pattern, value, **options)
                self.assertEqual(self.initial(value, sidecar=replacement, **options), replacement)
        self.rejected(r'25\.05', physical('25.05'), application='Scale', methods=[OFFSET], sidecar=650)

    def test_unsupported_forms_when_connections_are_not_checked(self):
        options = {'connector': 'PASS-THROUGH-SW-CONNECTOR'}
        self.write(ARRAY_VALUE, **options)
        with self.assertRaises(ArxmlError) as raised:
            load_manifest(self.path)
        self.assertIn('Unsupported ARXML initial value', str(raised.exception))
        self.write(ARRAY_VALUE, sidecar=5, **options)
        with self.assertRaises(ArxmlError) as raised:
            load_manifest(self.path)
        self.assertNotIn('initial value', str(raised.exception))
        self.assertIn('Unsupported connector', str(raised.exception))

    def test_ports_and_sidecar_are_compared_after_conversion(self):
        options = {'application': 'Scale', 'methods': [OFFSET]}
        self.assertEqual(self.initial(physical('25'), numerical('650'), **options), 650)
        self.rejected('Conflicting signal initial values', physical('25'), numerical('25'), **options)
        self.assertEqual(self.initial(physical('25'), sidecar=650, **options), 650)
        self.rejected('Sidecar conflicts with ARXML initial value', physical('25'), sidecar=25, **options)

    def test_float32_sidecar_is_compared_in_binary32(self):
        self.assertEqual(self.initial(numerical('0.1'), impl='float32', sidecar=0.1), 0.1)
        self.assertEqual(self.initial(physical('0.1'), impl='float32', sidecar=0.1), 0.1)
        self.rejected('Sidecar conflicts', numerical('0.1'), impl='float32', sidecar=0.2)

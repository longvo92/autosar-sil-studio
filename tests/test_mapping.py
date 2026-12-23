"""Client-server operations in the signal definitions of a log scenario, and the example that shows them."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from sil_codegen import generate_code, load_manifest
from tests import test_arxml, test_logs
from tests.test_logs import HAVE_FORMATS, HAVE_LOGS, ROWS, project_files, write_csv
from tests.test_result import read, run


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'mapping'


@unittest.skipUnless(HAVE_LOGS and HAVE_FORMATS, 'Optional log and definitions packages are unavailable')
class TestExample(unittest.TestCase):
    def test_the_workbook_holds_the_rows_of_the_csv(self):
        from sil_logs import load_definitions

        workbook, table = (load_definitions(EXAMPLE / f'mapping.{suffix}')[0] for suffix in ('xlsx', 'csv'))
        # The vendored reader is loaded for each file, so equal rows have different classes.
        self.assertEqual(repr(workbook.interfaces), repr(table.interfaces))

    def test_it_runs_and_the_code_receives_the_mapped_values(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'mapping'
            shutil.copytree(EXAMPLE, folder)
            result = run(folder / 'project.json', '--scenario', folder / 'drive.json', '--save-result',
                         folder / 'drive.silrun')
            self.assertEqual(result.returncode, 3, result.stdout)
            metadata, _, values = read(folder / 'drive.silrun')
        limit = values['signal:PP_Control_SpeedLimit']
        # Speed below the limit, the limit of NvM, a fault of the driver, the limit again, a plug.
        self.assertEqual([limit[tick] for tick in (10, 39, 45, 60, 80)], [150, 585, 0, 800, 0])
        self.assertEqual(set(values['signal:RP_Vehicle_Gear']), {1})
        self.assertEqual([values['stub:status.RP_IoHwAb_DIO_Get'][tick] for tick in (39, 40, 50)], [0, 1, 0])
        self.assertEqual(set(values['stub:out.RP_Nv_ReadLimit.Limit']), {800})
        self.assertIn('operation RP_Nv_ReadLimit has no provider and no given status, taken as 0',
                      metadata['assumptions'])
        self.assertFalse([line for line in metadata['assumptions'] if 'operation RP_IoHwAb' in line])

    def test_a_result_shows_scaled_answers_and_the_gaps_of_their_messages(self):
        import can

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'mapping'
            shutil.copytree(EXAMPLE, folder)
            with can.BLFReader(str(folder / 'drive.blf')) as reader:
                frames = list(reader)
            first = min(frame.timestamp for frame in frames)
            # ChargeState, which carries both answers of the I/O driver, pauses.
            with can.BLFWriter(str(folder / 'drive.blf')) as writer:
                for frame in frames:
                    if frame.arbitration_id != 512 or not 0.195 < frame.timestamp - first < 0.805:
                        writer.on_message_received(frame)
            process = run(folder / 'project.json', '--scenario', folder / 'drive.json', '--work-dir', Path(temp) / 'work',
                          '--save-result', Path(temp) / 'gap.silrun')
            self.assertEqual(process.returncode, 3, process.stdout)
            metadata = read(Path(temp) / 'gap.silrun')[0]
        spans = {metadata['columns'][item['column']]['name']: item['spans'] for item in metadata['held']}
        for name in ('out.RP_IoHwAb_DIO_Get.Level', 'status.RP_IoHwAb_DIO_Get'):
            self.assertEqual(spans[name], [[200.0, 810.0]])
        self.assertNotIn('out.RP_Nv_ReadLimit.Limit', spans)
        limits = [column for column in metadata['columns'] if column['name'].endswith('ReadLimit.Limit')]
        self.assertEqual([(column['kind'], column['scaling']) for column in limits],
                         [('stub', ['0', '1', '10']), ('call', ['0', '1', '10'])])


@unittest.skipUnless(HAVE_LOGS, 'Optional python-can and cantools packages are unavailable')
class TestOperationRows(unittest.TestCase):
    setUp, scenario, encode, decode = (getattr(test_logs.TestLogScenarios, name)
                                       for name in ('setUp', 'scenario', 'encode', 'decode'))

    def change(self, update):
        manifest = json.loads(self.path.read_text())
        update(manifest)
        self.path.write_text(json.dumps(manifest))

    def test_rows_answer_a_service_without_a_default(self):
        self.change(lambda manifest: manifest['services']['nv'].pop('default'))
        value = ('input', 'nv', 'value', 'Temp', '', '', '', '')
        write_csv(self.root / 'signals.csv', [*ROWS, value])
        with self.assertRaisesRegex(ValueError, 'Service nv has no response.*or its outputs to the definitions'):
            self.decode(self.scenario())
        write_csv(self.root / 'signals.csv', [*ROWS, value, ('input', 'nv', 'return', '', '', '', '', '300')])
        data, values = self.decode(self.scenario())
        temperature = [sample - 40 for sample in values['Veh_Temp']]
        self.assertEqual(values['out.nv.value'][10:], temperature[10:])
        self.assertEqual(set(values['status.nv']), {255})
        self.assertIn('input nv_return is the constant 300, raw 255, limited to the range of uint8', data.notes)

    def test_scaling_aggregates_and_ambiguous_names(self):
        write_csv(self.root / 'signals.csv', [*ROWS, ('input', 'nv', 'value', '', '', '', '', '2.5')])
        self.change(lambda manifest: manifest['services']['nv'].update(
            scaling={'value': {'numerator': ['0', '1'], 'denominator': '10'}}))
        self.assertEqual(set(self.decode(self.scenario())[1]['out.nv.value']), {25})

        def same_name(manifest):
            manifest['components']['swc']['sr']['nv.value'] = {'direction': 'read', 'api': 'Rte_Read_nv_value'}
            manifest['signals']['nv_value'] = {'readers': ['swc.nv.value']}

        original = self.path.read_text()
        self.change(same_name)
        with self.assertRaisesRegex(ValueError, 'nv_value names several inputs or service outputs'):
            self.decode(self.scenario())
        self.path.write_text(original)

        def aggregate(manifest):
            manifest['types'] = {'Pair': {'kind': 'array', 'element': 'uint16', 'length': 2}}
            manifest['components']['swc']['cs']['Nv.Read']['arguments'] = [['value', 'out', 'Pair']]
            manifest['services']['nv'] = {'clients': ['swc.Nv.Read'], 'default': 'automatic'}

        self.change(aggregate)
        with self.assertRaisesRegex(ValueError, 'nv_value has an aggregate type'):
            self.decode(self.scenario())


class TestScalingOfArguments(unittest.TestCase):
    def test_the_importer_records_the_compu_method_of_an_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'arxml'
            shutil.copytree(ROOT / 'examples/arxml', folder)
            path = folder / 'types.arxml'
            text = path.read_text(encoding='utf-8')
            # Small is the type of the INOUT argument state and of no other scalar argument.
            marker = '<SHORT-NAME>Small</SHORT-NAME>'
            self.assertEqual(text.count(marker), 1)
            start = text.index('<SW-DATA-DEF-PROPS-CONDITIONAL>', text.index(marker))
            start += len('<SW-DATA-DEF-PROPS-CONDITIONAL>')
            text = (text[:start] + '<COMPU-METHOD-REF DEST="COMPU-METHOD">/Types/Tenth</COMPU-METHOD-REF>' + text[start:])
            end = text.index('</ELEMENTS>')
            text = text[:end] + test_arxml.linear('Tenth', ('0', '0.1')) + text[end:]
            path.write_text(text, encoding='utf-8')
            manifest = load_manifest(folder / 'project.json')
            self.assertEqual(manifest['services']['Remote_Adjust']['scaling'],
                             {'state': {'numerator': ['0', '0.1'], 'denominator': '1'}})
            self.assertNotIn('scaling', manifest['services']['cluster__source_Srv_Adjust'])
            project = generate_code(folder / 'project.json', folder / 'out')[0]
            self.assertEqual(dict(project.model['stubs'])['Remote_Adjust_state']['scaling'], ['0', '0.1', '1'])

    def test_scaling_needs_an_output_of_a_service_without_a_server(self):
        with tempfile.TemporaryDirectory() as temp:
            path = project_files(Path(temp))
            manifest = json.loads(path.read_text())
            manifest['services']['nv']['scaling'] = {'other': 'unsupported'}
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'Scaling of service nv needs output arguments'):
                generate_code(path, Path(temp) / 'out')


if __name__ == '__main__':
    unittest.main()

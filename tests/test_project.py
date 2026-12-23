"""--create-project: a project file with a proposed schedule from a codegen root."""
import json
from pathlib import Path
import shutil
import unittest

from tests.test_codegen_folder import (COLUMNS, ROWS, CodegenTree, composition_document, document, named, ref,
                                       run_case, snapshot, write_csv, write_files)


ROOT = Path(__file__).resolve().parents[1]


def element(name, instance, runnable, successors=(), constraint='/Timing/Order/EOC'):
    """One entry of an execution order constraint; instance is None in the timing of one component type."""
    component = runnable.partition('_')[0]
    iref = ('<COMPONENT-IREF>' + ref('TARGET-COMPONENT-REF', 'SW-COMPONENT-PROTOTYPE', f'/Swc/Top/{instance}')
            + '</COMPONENT-IREF>') if instance else ''
    following = ''.join(ref('SUCCESSOR-REF', 'EOC-EXECUTABLE-ENTITY-REF', f'{constraint}/{item}')
                        for item in successors)
    return named('EOC-EXECUTABLE-ENTITY-REF', name,
                 iref + ref('EXECUTABLE-REF', 'RUNNABLE-ENTITY', f'/Swc/{component}/B/{runnable}')
                 + (f'<SUCCESSOR-REFS>{following}</SUCCESSOR-REFS>' if following else ''))


def timing(*elements, base='/Swc/Top', name='Order'):
    base_ref = ref('BASE-COMPOSITION-REF', 'COMPOSITION-SW-COMPONENT-TYPE', base) if base else ''
    constraint = named('EXECUTION-ORDER-CONSTRAINT', 'EOC',
                       f'{base_ref}<ORDERED-ELEMENTS>{"".join(elements)}</ORDERED-ELEMENTS>')
    return document('Timing', [named('VFB-TIMING', name, f'<TIMING-REQUIREMENTS>{constraint}</TIMING-REQUIREMENTS>')])


class TestCreateProject(CodegenTree):
    def setUp(self):
        super().setUp()
        self.new = self.project / 'new.json'

    def create(self, *args):
        return run_case('--create-project', self.new, '--root', self.root, *args)

    def constrain(self, *elements, **kwargs):
        write_files(self.root / 'arxml/Sys', {'timing.arxml': timing(*elements, **kwargs)})

    def schedule(self):
        cfg = json.loads(self.new.read_text(encoding='utf-8'))
        self.assertEqual([entry['order'] for entry in cfg['schedule']], list(range(len(cfg['schedule']))))
        return [f'{entry["instance"]}.{entry["event"]}' for entry in cfg['schedule']]

    def assert_rejected(self, result, text):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(text, result.stdout)
        self.assertNotIn('Traceback', result.stdout)
        self.assertFalse(self.new.exists())

    def test_created_project_passes_without_changes(self):
        self.constrain(element('First', 'sensor', 'Sensor_Step', ['Second']), element('Second', 'control', 'Control_Step'))
        before = snapshot(self.root)
        result = self.create()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(self.new.read_text(encoding='utf-8')), {
            'root': f'../{self.root.name}', 'arxml': ['arxml/Sys'], 'composition': '/Swc/Top', 'codegen': ['.'],
            'schedule': json.loads(self.new.read_text(encoding='utf-8'))['schedule'],
            'responses': {'control_Dem_SetEventStatus': {'status': 0}}})
        self.assertEqual(self.schedule(), ['sensor.InitSensor', 'control.InitControl', 'sensor.StepSensor',
                                           'control.StepControl'])
        self.assertRegex(result.stdout, r'sensor\.InitSensor +proposal: composition order')
        self.assertRegex(result.stdout, r'sensor\.StepSensor +timing ARXML: before control\.StepControl')
        self.assertRegex(result.stdout, r'control\.StepControl +timing ARXML: after sensor\.StepSensor')
        write_csv(self.temp / 'scenario.csv', COLUMNS, ROWS)
        result = run_case(self.new, '--scenario', self.temp / 'scenario.csv')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('30 ms expect.Command_Value=5 expected 5', result.stdout)
        self.assertEqual(snapshot(self.root), before)

    def test_constraint_overrides_composition_order(self):
        # The constraint reverses the composition order of the two periodic events.
        self.constrain(element('First', 'control', 'Control_Step', ['Second']),
                       element('Second', 'sensor', 'Sensor_Step'))
        result = self.create()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.schedule()[2:], ['control.StepControl', 'sensor.StepSensor'])

    def test_missing_constraint_is_a_proposal(self):
        self.constrain(element('Only', None, 'Control_Step'), base=None)
        result = self.create()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.schedule(), ['sensor.InitSensor', 'control.InitControl', 'sensor.StepSensor',
                                           'control.StepControl'])
        self.assertNotIn('timing ARXML', result.stdout)
        self.assertEqual(result.stdout.count('proposal: shorter period first, then composition order'), 2)

    def test_constraint_cycle(self):
        self.constrain(element('First', 'sensor', 'Sensor_Step', ['Second']),
                       element('Second', 'control', 'Control_Step', ['First']))
        self.assert_rejected(self.create(), 'Execution order constraints form a cycle: ')
        self.assert_rejected(self.create(), 'timing.arxml:')

    def test_problems_are_reported_and_nothing_is_written(self):
        self.constrain(element('First', 'sensor', 'Sensor_Nothing'))
        shutil.rmtree(self.root / 'Control_autosar_rtw')
        result = self.create()
        self.assert_rejected(result, 'problems found during ARXML import')
        self.assertIn('No codegen folder for component type /Swc/Control', result.stdout)
        self.assertIn('Unresolved reference /Swc/Sensor/B/Sensor_Nothing', result.stdout)

    def test_several_compositions(self):
        other = composition_document().replace('<SHORT-NAME>Top</SHORT-NAME>', '<SHORT-NAME>Bench</SHORT-NAME>')
        other = other.replace('/Swc/Top/', '/Swc/Bench/')
        write_files(self.root / 'arxml/Sys', {'bench.arxml': other})
        self.assert_rejected(self.create(), 'Name the composition with --composition; candidates: /Swc/Bench, /Swc/Top')
        self.assert_rejected(self.create('--composition', '/Swc/Sensor'), 'No composition /Swc/Sensor below ')
        result = self.create('--composition', '/Swc/Top')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.new.unlink()
        write_files(self.root / 'copy', {'composition.arxml': composition_document()})
        self.assert_rejected(self.create('--composition', '/Swc/Top'),
                             'Several folders contain composition /Swc/Top: arxml/Sys, copy')

    def test_existing_file_is_kept(self):
        self.new.write_text('mine')
        result = self.create()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('File already exists', result.stdout)
        self.assertEqual(self.new.read_text(), 'mine')

    def test_options(self):
        for args, text in ((('--create-project', self.new), 'needs --root'),
                           (('--create-project', self.new, '--root', self.root, '--stage', 'build'), 'takes --root'),
                           ((self.path, '--root', self.root), 'belong to --create-project')):
            with self.subTest(text=text):
                result = run_case(*args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(text, result.stdout)


class TestProposal(CodegenTree):
    """Parts that need no project tree of their own."""

    def test_composition_that_no_other_contains(self):
        from sil_project import choose_composition, find_compositions

        folder = ROOT / 'examples/arxml'
        composition, found = choose_composition(find_compositions(folder), folder, None)
        self.assertEqual((composition, found), ('/Swc/Root', folder))

    def test_periodic_events_without_constraints(self):
        from sil_project import propose_schedule

        def periodic(name, ms):
            return name, {'event': 'periodic', 'period_ms': ms}, name

        instances = {'a': ((), set(), [periodic('Slow', 100), periodic('Fast', 10)]),
                     'b': ((), set(), [periodic('Step', 10), ('Init', {'event': 'init'}, 'Init')])}
        schedule = propose_schedule(instances, {})
        self.assertEqual([f'{instance}.{name}' for instance, name, _, _ in schedule],
                         ['b.Init', 'a.Fast', 'b.Step', 'a.Slow'])
        # A constraint comes first, also when its periods are longer.
        schedule = propose_schedule(instances, {('a', 'Slow'): {('b', 'Step')}})
        self.assertEqual([f'{instance}.{name}' for instance, name, _, _ in schedule],
                         ['b.Init', 'a.Slow', 'b.Step', 'a.Fast'])

    def test_operations_that_are_answered_with_zeros(self):
        from sil_project import open_operations

        arguments = {'Nv.Read': [['value', 'out', 'uint16']], 'Dem.Set': [['status', 'in', 'uint8']],
                     'Root.Set': [], 'Local.Do': []}
        manifest = {'components': {'swc': {'cs': {name: {'arguments': value} for name, value in arguments.items()}}},
                    'services': {'swc_Nv_Read': {'clients': ['swc.Nv.Read'], 'unconnected': True},
                                 'swc_Dem_Set': {'clients': ['swc.Dem.Set'], 'unconnected': True},
                                 'Root_Set': {'clients': ['swc.Root.Set']},
                                 'local': {'clients': ['swc.Local.Do'], 'server': 'other.Local.Do'}}}
        self.assertEqual(open_operations(manifest), [('swc_Nv_Read', ['value']), ('Root_Set', [])])
        self.assertEqual([name for name, service in manifest['services'].items() if 'default' in service],
                         ['swc_Dem_Set'])


if __name__ == '__main__':
    unittest.main()

"""Render the main window and the dialogs of ASW SIL Studio into a folder, for a look by a person.

    python scripts/studio_screenshots.py OUT [--sample DIR] [--components 50] [--ticks 30000] [--sizes 1280x800 ...]

--sample is a codegen root with a CSV scenario; it is only read. The runs with a seeded fault use a copy of it,
and its log scenario is a synthetic log written from the CSV. Without --sample only the synthetic composition of
scripts/scale_check.py is shown, whose opening, plotting and cursor times are printed as well. --readme renders
only the picture of README.md into FILE. Nothing is shown on the screen.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SIZES = ('1280x800', '1920x1080')


def wait(signal, seconds=600):
    """Process events until a signal arrives; a missing signal is an error."""
    from PySide6.QtCore import QEventLoop, QTimer

    loop, timer, arrived = QEventLoop(), QTimer(), []

    def arrive(*_):
        arrived.append(True)
        loop.quit()

    signal.connect(arrive)
    # A timer of our own: a pending QTimer.singleShot would outlive the loop and crash at shutdown.
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(seconds * 1000)
    loop.exec()
    timer.stop()
    signal.disconnect(arrive)
    if not arrived:
        raise TimeoutError('The run did not end in time')


def settle():
    from PySide6.QtWidgets import QApplication

    for _ in range(3):
        QApplication.processEvents()


class Camera:
    def __init__(self, folder, sizes):
        self.folder, self.sizes = folder, sizes
        folder.mkdir(parents=True, exist_ok=True)

    def window(self, window, name):
        for width, height in self.sizes:
            window.resize(width, height)
            if window.center.currentWidget() is window.scope:
                window._size_docks()
            settle()
            window.scope.fit() if window.run_data and name.endswith('overview') else None
            settle()
            self.save(window, f'{name}-{width}x{height}')

    def save(self, widget, name):
        path = self.folder / f'{name}.png'
        if not widget.grab().save(str(path)):
            raise OSError(f'Cannot write {path}')
        print(path)


def run(window, expected, **options):
    """Run the selected scenario and check the verdict that the picture is meant to show."""
    if not window.run(**options):
        raise ValueError('The run did not start')
    wait(window.run_finished)
    settle()
    if window.verdict.state != expected:
        raise ValueError(f'Expected {expected}, got {window.verdict.state}: {window.verdict.sentence.full}\n'
                         f'{window.output.toPlainText()[-4000:]}')


def running_picture(window, camera, expected):
    """Run the selected scenario and take a picture while the program is built."""
    ended = []

    def note():
        ended.append(True)

    def wait_for(condition):
        limit = time.monotonic() + 600
        while not (condition() or ended):
            if time.monotonic() > limit:
                raise TimeoutError('The run did not end in time')
            settle()
            time.sleep(0.05)

    window.run_finished.connect(note)
    if not window.run():
        raise ValueError('The run did not start')
    wait_for(lambda: 'Building' in window.ready.progress.text())
    if ended:
        raise ValueError('The run ended before its picture was taken')
    camera.window(window, 'running')
    wait_for(lambda: False)
    window.run_finished.disconnect(note)
    settle()
    if window.verdict.state != expected:
        raise ValueError(f'Expected {expected}, got {window.verdict.state}: {window.verdict.sentence.full}')


def menu_picture(camera, window, menu, button, name):
    window.resize(*camera.sizes[0])
    settle()
    menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
    settle()
    camera.save(menu, name)
    menu.hide()


def screen_pictures(window, camera, temp):
    """The ready screen with long names and without a scenario, the menus and the start with recent projects."""
    from studio.app import dispose
    from studio.mainwindow import MainWindow

    # Long names, as AUTOSAR systems have them.
    name = 'DoorAndSeatControlComposition_VariantWithHeatingAndVentilation_Release_2026_12'
    folder = temp / 'customer projects' / name
    folder.mkdir(parents=True)
    project = folder / 'project.json'
    project.write_text(json.dumps({'components': {}}), encoding='utf-8')
    window.comparing = False
    window.open_project(project)
    camera.window(window, 'ready-no-scenario')
    scenario = folder / 'DoorControl_SWC_LeftFront_WindowLift_AntiPinch_LowVoltage_and_ColdStart_regression.csv'
    scenario.write_text('time_ms\n0\n', encoding='utf-8')
    window.add_scenario(scenario)
    camera.window(window, 'ready-long-names')
    gone = temp / 'removed project' / 'project.json'
    gone.parent.mkdir()
    gone.write_text(json.dumps({'components': {}}), encoding='utf-8')
    window.open_project(gone)
    window.open_project(project)
    gone.unlink()
    window.project_menu.aboutToShow.emit()
    menu_picture(camera, window, window.project_menu, window.project_button, 'menu-project')
    menu_picture(camera, window, window.more_button.menu(), window.more_button, 'menu-more')
    again = MainWindow()
    again.show()
    camera.window(again, 'start-recent')
    dispose(again)


def copy_sample(sample, folder):
    """A copy of the codegen root that may be changed."""
    shutil.copytree(sample, folder, ignore=shutil.ignore_patterns('*.mat', 'tmwinternal', '*.dmr'))
    return folder


def seed_fault(root, name, old, new):
    path = root / name
    text = path.read_text(encoding='utf-8', errors='surrogateescape')
    if text.count(old) != 1:
        raise ValueError(f'Expected {old!r} once in {path}')
    path.write_text(text.replace(old, new), encoding='utf-8', errors='surrogateescape')


def change_input(source, target, change):
    """The scenario with one input value replaced, given as COLUMN:OLD:NEW."""
    column, old, new = change.split(':')
    with source.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.reader(stream))
    index = rows[0].index(column)
    changed = [row for row in rows[1:] if row[index] == old]
    if not changed:
        raise ValueError(f'{source.name} has no {column} of {old}')
    for row in changed:
        row[index] = new
    with target.open('w', encoding='utf-8', newline='') as stream:
        csv.writer(stream).writerows(rows)
    return target


def create_project(path, root):
    """--create-project for a root, as the dialog does it."""
    import subprocess

    path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run([sys.executable, str(ROOT / 'sil.py'), '--create-project', str(path), '--root',
                             str(root)], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stdout + result.stderr)
    return path


def without_expected(source, target):
    """The scenario without its expected values, so that only a baseline judges it."""
    with source.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.reader(stream))
    kept = [index for index, name in enumerate(rows[0]) if not name.startswith('expect.')]
    with target.open('w', encoding='utf-8', newline='') as stream:
        csv.writer(stream).writerows([row[index] for index in kept] for row in rows)
    return target


def write_log(project, scenario, folder):
    """A synthetic BLF with DBC and definitions that carries the inputs and expected outputs of a CSV scenario."""
    import subprocess

    import can

    manifest_path = folder / 'manifest.json'
    result = subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(project), '--export-manifest',
                             str(manifest_path)], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stdout + result.stderr)
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    with scenario.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    signals = []
    for name, spec in manifest['signals'].items():
        side = 'input' if 'writer' not in spec else 'output' if not spec['readers'] else None
        column = f'set.{name}' if side == 'input' else f'expect.{name}'
        if side and column in rows[0]:
            member = (spec['readers'][0] if side == 'input' else spec['writer']).split('.')[2]
            scaling = spec.get('scaling')
            factors = tuple(map(float, (*scaling['numerator'], scaling['denominator']))) \
                if isinstance(scaling, dict) else (0.0, 1.0, 1.0)
            signals.append((side, name[:-len(member) - 1], member, column, factors))
    lines = ['VERSION ""', 'NS_ :', 'BS_:', 'BU_: ECU', '']
    definitions = [['Side', 'Interface', 'Data Element', 'CAN Signal', 'Message']]
    for number, (side, interface, member, _, _) in enumerate(signals):
        lines += [f'BO_ {256 + number} M{number}: 8 ECU', f' SG_ S{number} : 0|32@1- (1,0) [0|0] "" ECU', '']
        definitions.append([side, interface, member, f'S{number}', f'M{number}'])
    lines += [f'SIG_VALTYPE_ {256 + number} S{number} : 1;' for number in range(len(signals))]
    (folder / 'vehicle.dbc').write_text('\n'.join(lines) + '\n', encoding='ascii')
    with (folder / 'signals.csv').open('w', encoding='utf-8', newline='') as stream:
        csv.writer(stream).writerows(definitions)
    import struct

    with can.BLFWriter(str(folder / 'drive.blf')) as writer:
        for row in rows:
            time_ms = int(row['time_ms'])
            for number, (side, _, _, column, (n0, n1, d0)) in enumerate(signals):
                # Every input every 20 ms, the logged outputs every 100 ms.
                if time_ms % (20 if side == 'input' else 100):
                    continue
                physical = (n0 + n1 * float(row[column])) / d0
                writer.on_message_received(can.Message(
                    timestamp=1_750_000_000 + time_ms / 1000 + (0.0001 * number if time_ms else 0),
                    arbitration_id=256 + number, data=struct.pack('<f4x', physical), is_extended_id=False,
                    channel=0))
    path = folder / 'logged.json'
    path.write_text(json.dumps({'log': 'drive.blf', 'dbc': ['vehicle.dbc'], 'signals': 'signals.csv',
                                'warmup_ms': 200}), encoding='utf-8')
    return path


def check(window, expected):
    settle()
    if window.verdict.state != expected:
        raise ValueError(f'Expected {expected}, got {window.verdict.state}: {window.verdict.sentence.full}\n'
                         f'{window.output.toPlainText()[-4000:]}')


def act(window, start, expected):
    """Call start, which runs, and check the verdict of that run."""
    if not start():
        raise ValueError('The run did not start')
    wait(window.run_finished)
    check(window, expected)


def baseline_pictures(window, camera, temp, faulty, exercised, scenario):
    """From a run that nothing was compared with to the differences of a changed release."""
    unchecked = without_expected(exercised, temp / 'compare.csv')
    good = temp / 'good/project.json'
    window.open_project(good)
    window.add_scenario(unchecked)
    run(window, 'NOT CHECKED')
    camera.window(window, 'not-checked-no-baseline')
    act(window, window.save_baseline, 'NOT CHECKED')
    camera.window(window, 'baseline-saved')
    menu_picture(camera, window, window.compare_menu, window.compare_button, 'menu-compare')
    run(window, 'NOT CHECKED')
    camera.window(window, 'not-checked-with-baseline')
    baselines = good.parent / 'baselines'
    act(window, lambda: window.compare_with(baselines), 'UNCHANGED')
    camera.window(window, 'unchanged')

    window.open_project(temp / 'faulty/project.json')
    window.add_scenario(unchecked)
    window.ask_folder = lambda *_: str(baselines)
    act(window, window.choose_baseline, 'CHANGED')
    camera.window(window, 'changed')
    menu_picture(camera, window, window.compare_menu, window.compare_button, 'menu-compare-chosen')
    source = next(faulty.rglob('SilControl_SWC.h'), None) or next(faulty.rglob('*.h'))
    source.write_bytes(source.read_bytes() + b'\n')
    window.check_outdated()
    check(window, 'OUTDATED')
    camera.window(window, 'outdated')
    # The comparison stays on for a scenario that has no baseline there.
    window.open_project(temp / 'faulty/project.json')
    window.add_scenario(exercised)
    camera.window(window, 'ready-no-baseline-there')
    window.compare_with(None)
    window.open_project(good)
    window.compare_with(None)
    window.add_scenario(scenario)


def several_pictures(window, camera, temp):
    """A fault that several signals show, to walk with Next difference."""
    from scripts.scale_check import write_project

    folder = temp / 'several'
    folder.mkdir()
    write_project(folder, 4, 300)
    seed_fault(folder / 'codegen', 'r02/C02_autosar_rtw/C02.c', '    (void)Rte_Write_Next_Level(level);',
               '    if ((runs > 120U) && (runs < 160U)) {\n        level++;\n    }\n'
               '    (void)Rte_Write_Next_Level(level);')
    window.comparing = False
    window.open_project(folder / 'project.json')
    run(window, 'FAIL')
    camera.window(window, 'fail-several')
    window.next_difference()
    camera.window(window, 'fail-several-next')


def error_pictures(window, camera, sample, temp, options, scenario):
    """A compiler error and a damaged ARXML file below long folder names."""
    long = temp / 'customer projects' / 'DoorAndSeatControl_VariantWithHeatingAndVentilation_2026'
    for name, expected_text in (('error-build', 'undeclared_name'), ('error-arxml', 'arxml')):
        root = copy_sample(sample, long / name)
        if name == 'error-build':
            seed_fault(root, options.fault_file, options.fault_old, options.fault_old + ' undeclared_name;')
        project = create_project(long / f'{name} project/project.json', root)
        if name == 'error-arxml':
            damaged = max(root.rglob('*.arxml'), key=lambda path: 'composition' in path.name.lower())
            text = damaged.read_bytes()
            damaged.write_bytes(text[:len(text) // 2])
        window.open_project(project)
        window.add_scenario(scenario)
        # The log scrolls to the error when it appears, at the size that the window then has.
        window.resize(*camera.sizes[0])
        run(window, 'ERROR')
        if expected_text not in window.verdict.sentence.full.lower():
            raise ValueError(f'Unexpected error: {window.verdict.sentence.full}')
        camera.window(window, name)


def open_sections(window, value):
    for section in (window.inspector.values_section, window.inspector.tick_section):
        section.set_open(value)


def list_pictures(window, camera):
    """The preview lane of a clicked signal, the filters and the search of the signal list."""
    hidden = next(column for column in window.run_data.columns
                  if column.kind == 'signal' and column.writer and window.scope.lane_of(column.key) is None)
    window.follow(hidden.key)
    camera.window(window, 'signals-preview')
    for mode in ('different', 'scope'):
        window.signals.set_mode(mode)
        camera.window(window, f'signals-{mode}')
    window.signals.set_mode('all')
    window.signals.search.setText('sensor temperature')
    camera.window(window, 'signals-search')
    window.signals.search.setText('')
    # The pictures that follow show the scope as it was.
    window.scope.remove_column(hidden.key)


def inspector_pictures(window, camera, prefix):
    """An external input and a call that are followed from the shown signal, then the open sections."""
    run, shown = window.run_data, window.inspector.column
    inputs = run.feeders(shown.writer).get(None)
    calls = [column for column in run.columns if column.kind == 'call']
    for name, column in (('external-input', inputs and inputs[0]),
                         ('call', next((c for c in calls if c.name.startswith('in.')), calls[0] if calls else None))):
        if column:
            window.follow(column.key)
            camera.window(window, f'{prefix}-{name}')
            window.inspector.travel(-1)
    open_sections(window, True)
    camera.window(window, f'{prefix}-sections')
    window.scope.second_button.setChecked(True)
    camera.window(window, f'{prefix}-cursor-b')
    window.scope.second_button.setChecked(False)
    open_sections(window, False)


def sample_pictures(window, camera, sample, temp, options):
    scenario = next(path for path in sorted(sample.glob('*.csv'))
                    if path.open(encoding='utf-8-sig').readline().startswith('time_ms'))
    project = create_project(temp / 'good/project.json', sample)
    window.open_project(project)
    window.add_scenario(scenario)
    camera.window(window, 'ready')
    running_picture(window, camera, 'PASS')
    camera.window(window, 'pass')

    faulty = copy_sample(sample, temp / 'faulty-code')
    seed_fault(faulty, options.fault_file, options.fault_old, options.fault_new)
    window.open_project(create_project(temp / 'faulty/project.json', faulty))
    exercised = change_input(scenario, temp / 'exercised.csv', options.fault_input) if options.fault_input else scenario
    window.add_scenario(exercised)
    run(window, 'FAIL')
    camera.window(window, 'fail-overview')
    camera.window(window, 'fail-first-mismatch')
    window.show_differences()
    camera.window(window, 'fail-differences')
    window.show_differences()
    window.scope.show_view('trace')
    camera.window(window, 'fail-trace')
    window.scope.show_view('scope')
    list_pictures(window, camera)
    inspector_pictures(window, camera, 'inspector')

    baseline_pictures(window, camera, temp, faulty, exercised, scenario)

    logged = temp / 'log'
    logged.mkdir()
    window.add_scenario(write_log(temp / 'good/project.json', scenario, logged))
    run(window, 'NOT CHECKED')
    for column in window.run_data.columns:
        if window.run_data.logged(column) is not None:
            window.scope.add_column(column.key, at_top=True)
    camera.window(window, 'not-checked-log')
    window.scope.show_view('connections')
    camera.window(window, 'connections')
    window.scope.show_view('scope')
    for name in ('assumptions', 'log'):
        window.open_details(name)
        camera.window(window, f'details-{name}')
    window.close_details()

    error_pictures(window, camera, sample, temp, options, scenario)
    several_pictures(window, camera, temp)


def wait_for(condition, seconds=600):
    limit = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > limit:
            raise TimeoutError('The dialog did not reach the state for its picture')
        settle()
        time.sleep(0.02)


def project_dialog_pictures(window, camera, sample, temp):
    """Every state of New project; the projects go to a Documents folder of this run."""
    from scripts.scale_check import document, named, write_project
    from studio.dialogs import NewProjectDialog

    def opened(root=None):
        dialog = NewProjectDialog(window)
        dialog.show()
        settle()
        if root is not None:
            dialog.root.setText(str(root))
            dialog.read_compositions()
            settle()
        return dialog

    def finished(dialog):
        wait_for(lambda: not dialog.engine.running)
        settle()

    long = temp / 'customer projects' / 'DoorAndSeatControl_VariantWithHeatingAndVentilation_Release_2026_12'
    long.mkdir(parents=True, exist_ok=True)
    write_project(long, 2, 5)
    synthetic = long / 'codegen'
    dialog = opened()
    camera.save(dialog, 'new-project-empty')
    dialog.close()

    dialog = opened(sample or synthetic)
    camera.save(dialog, 'new-project-reading')
    wait_for(lambda: dialog._task == 'create')
    camera.save(dialog, 'new-project-creating')
    wait_for(lambda: dialog.pages.currentIndex() == 1)
    camera.save(dialog, 'new-project-order')
    last_init = max(row for row, entry in enumerate(dialog.entries) if entry['period_ms'] is None)
    dialog.schedule.selectRow(last_init)
    dialog.move(1)
    camera.save(dialog, 'new-project-order-warning')
    dialog.close()

    several = copy_sample(synthetic, long / 'codegen two compositions')
    second = document('Other', [named('COMPOSITION-SW-COMPONENT-TYPE', 'DoorModuleTestBench', '<COMPONENTS/>')])
    (several / 'arxml' / 'second.arxml').write_text(second, encoding='utf-8')
    dialog = opened(several)
    finished(dialog)
    camera.save(dialog, 'new-project-several')
    dialog.compositions.setCurrentIndex(1)
    settle()
    camera.save(dialog, 'new-project-several-chosen')
    dialog.close()

    damaged = copy_sample(synthetic, long / 'codegen damaged')
    path = damaged / 'arxml' / 'composition.arxml'
    path.write_bytes(path.read_bytes()[:400])
    dialog = opened(damaged)
    finished(dialog)
    camera.save(dialog, 'new-project-error')
    dialog.close()

    documents = os.environ['ASW_SIL_STUDIO_DOCUMENTS']
    os.environ['ASW_SIL_STUDIO_DOCUMENTS'] = str(synthetic / 'docs')
    dialog = opened(synthetic)
    finished(dialog)
    camera.save(dialog, 'new-project-inside-root')
    dialog.close()
    os.environ['ASW_SIL_STUDIO_DOCUMENTS'] = documents


def log_dialog_pictures(window, camera, temp):
    """Every state of New log, with long paths; no file has to be a real one."""
    from studio.dialogs import LogScenarioDialog

    folder = temp / 'customer projects' / 'log project with a long name for the variant with seat heating'
    can = folder / 'measurements and network descriptions'
    can.mkdir(parents=True)
    log = can / 'measurement_2026-12-18_night_drive_with_cold_start_and_low_voltage.blf'
    files = [can / name for name in ('vehicle_powertrain_and_body_network_2026_12.dbc', 'chassis.dbc',
                                     'signal_definitions_of_the_door_module.xlsx')]
    for path in (log, *files):
        path.write_bytes(b'')
    project = folder / 'project.json'
    project.write_text(json.dumps({'components': {}}), encoding='utf-8')

    def opened(**options):
        dialog = LogScenarioDialog(project, window, **options)
        dialog.show()
        settle()
        return dialog

    dialog = opened()
    camera.save(dialog, 'new-log-first')
    dialog.log.setText(str(log))
    dialog.add_dbc(files[0], '1')
    dialog.add_dbc(files[1])
    dialog.definitions.setText(str(files[2]))
    dialog.warmup.setText('2000')
    settle()
    camera.save(dialog, 'new-log-first-filled')
    inputs = dialog.inputs()
    dialog.close()

    dialog = opened(log=log, inputs=inputs)
    camera.save(dialog, 'new-log-summary')
    dialog.more_button.click()
    settle()
    camera.save(dialog, 'new-log-summary-more')
    dialog.close()

    files[0].unlink()
    dialog = opened(log=log, inputs=inputs)
    camera.save(dialog, 'new-log-missing')
    dialog.change_button.click()
    settle()
    camera.save(dialog, 'new-log-missing-changed')
    dialog.close()


def dialog_pictures(window, camera, sample, temp):
    from studio.dialogs import HelpDialog, RunSettingsDialog
    from studio.session import RunSettings

    project_dialog_pictures(window, camera, sample, temp)
    log_dialog_pictures(window, camera, temp)
    for dialog, name in ((RunSettingsDialog(RunSettings('200', '', ['/DTEST_MODE=1']), window), 'dialog-settings'),
                         (HelpDialog(window), 'dialog-help')):
        dialog.show()
        settle()
        camera.save(dialog, name)
        dialog.close()


def scale_pictures(window, camera, temp, components, ticks):
    """The synthetic composition of scripts/scale_check.py; print the times of the window."""
    from scripts.scale_check import write_project
    from studio.model import Run
    from sil_result import write_result

    folder = temp / 'scale'
    folder.mkdir()
    write_project(folder, components, ticks)
    window.comparing = False
    window.open_project(folder / 'project.json')
    start = time.perf_counter()
    run(window, 'PASS')
    print(f'scale: {components} components, {ticks} ticks, run with build {time.perf_counter() - start:.1f} s')
    # The window deletes its result file after reading it.
    result = folder / 'result.silrun'
    write_result(result, window.run_data.metadata, window.run_data.entries)
    context = dict(window.run_context)
    start = time.perf_counter()
    loaded = Run.load(result)
    print(f'scale: read the result ({result.stat().st_size / 1e6:.1f} MB, {len(loaded.columns)} columns) '
          f'{time.perf_counter() - start:.2f} s')
    start = time.perf_counter()
    window.show_run(loaded, context)
    settle()
    window.grab()
    print(f'scale: show it in the window {time.perf_counter() - start:.2f} s')
    camera.window(window, 'scale-overview')
    window.select(f'signal:c{components // 2:02}_Next_Level' if components > 2 else 'signal:End_Level')
    camera.window(window, 'scale-inspector')
    open_sections(window, True)
    camera.window(window, 'scale-sections')
    open_sections(window, False)

    for lane in list(window.scope.lane_keys()):
        window.scope.remove_column(lane[0])
    keys = [column.key for column in window.run_data.columns if column.kind == 'signal'][-20:]
    start = time.perf_counter()
    for key in keys:
        window.scope.add_column(key)
    settle()
    window.grab()
    print(f'scale: add 20 lanes one by one and draw {time.perf_counter() - start:.2f} s')
    for label, action, count in (
            ('move the cursor', lambda step: window.scope.set_cursor(step * 97 % ticks), 100),
            ('zoom', lambda step: window.scope.zoom_at(ticks * 5, 0.8 if step % 10 < 5 else 1.25), 40),
            ('pan', lambda step: window.scope.set_x_range(step * 100, step * 100 + 3000), 40)):
        times = []
        for step in range(count):
            start = time.perf_counter()
            action(step)
            settle()
            window.scope.view.grab()
            window.inspector_dock.grab()
            times.append(time.perf_counter() - start)
        times.sort()
        print(f'scale: {label} with 20 lanes, redraw included: median {times[count // 2] * 1000:.0f} ms, '
              f'slowest {times[-1] * 1000:.0f} ms')
    window.scope.fit()
    camera.window(window, 'scale-20-lanes')
    window.follow(f'signal:c{components // 2:02}_Next_Level' if components > 2 else 'signal:End_Level')
    window.scope.show_view('connections')
    camera.window(window, 'scale-connections')
    window.scope.show_view('scope')
    window.signals.search.setText('c07')
    camera.window(window, 'scale-search')
    window.signals.search.setText('')


def readme_picture(window, temp, path):
    """The picture of README.md: a synthetic project with a seeded fault; it shows no path of this PC."""
    from scripts.scale_check import write_project

    folder = temp / 'example'
    folder.mkdir()
    write_project(folder, 4, 300)
    seed_fault(folder / 'codegen', 'r02/C02_autosar_rtw/C02.c', '    (void)Rte_Write_Next_Level(level);',
               '    if ((runs > 120U) && (runs < 160U)) {\n        level++;\n    }\n'
               '    (void)Rte_Write_Next_Level(level);')
    window.comparing = False
    window.open_project(folder / 'project.json')
    run(window, 'FAIL')
    window.resize(1280, 800)
    window._size_docks()
    settle()
    window.grab()
    settle()
    if not window.grab().save(str(path)):
        raise OSError(f'Cannot write {path}')
    print(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('out', type=Path)
    parser.add_argument('--sample', type=Path, help='Codegen root with a CSV scenario, read only')
    parser.add_argument('--fault-file', default='SilControl_SWC_autosar_rtw/SilControl_SWC.c')
    parser.add_argument('--fault-old', default='5.0F)));')
    parser.add_argument('--fault-new', default='2.0F)));')
    # The delivered scenario of the sample cools from above the limit straight to a value that clears both the right
    # and the wrong hysteresis; this puts it between them.
    parser.add_argument('--fault-input', default='set.R_Coolant_DE_CoolantTemp:1480:1460',
                        help='COLUMN:OLD:NEW applied to the scenario so that it reaches the fault; empty for none')
    parser.add_argument('--components', type=int, default=50, help='0 leaves out the synthetic composition')
    parser.add_argument('--ticks', type=int, default=30000)
    parser.add_argument('--sizes', nargs='+', default=list(SIZES))
    parser.add_argument('--readme', type=Path, metavar='FILE', help='Only render the picture of README.md')
    options = parser.parse_args()
    sizes = [tuple(map(int, size.split('x'))) for size in options.sizes]
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    if os.name == 'nt':
        os.environ.setdefault('QT_QPA_FONTDIR', str(Path(os.environ['WINDIR']) / 'Fonts'))
    with tempfile.TemporaryDirectory(prefix='sil-shot-', ignore_cleanup_errors=True) as folder:
        temp = Path(folder).resolve()
        os.environ['ASW_SIL_STUDIO_HOME'] = str(temp / 'home')
        # New projects of the pictures do not go to the Documents folder of the user.
        os.environ['ASW_SIL_STUDIO_DOCUMENTS'] = str(temp / 'Documents')
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QApplication
        from studio.app import apply_style, dispose
        from studio.mainwindow import MainWindow

        application = QApplication.instance() or QApplication(['shots'])
        apply_style(application)
        camera = Camera(options.out.resolve(), sizes)
        # Offscreen, the pointer would rest on the first button and show it as hovered.
        QCursor.setPos(700, 700)
        window = MainWindow()
        window.message = lambda text, *_: print('message:', text)
        window.show()
        if options.readme:
            readme_picture(window, temp, options.readme.resolve())
            dispose(window)
            return
        camera.window(window, 'start')
        sample = options.sample and options.sample.resolve()
        if sample:
            sample_pictures(window, camera, sample, temp, options)
        dialog_pictures(window, camera, sample, temp)
        if options.components:
            scale_pictures(window, camera, temp, options.components, options.ticks)
        screen_pictures(window, camera, temp)
        dispose(window)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, TimeoutError) as exc:
        sys.exit(f'FAIL {exc}')

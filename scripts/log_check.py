"""Replay a synthetic 5-minute CAN log, save a baseline, change the code, compare and report the times.

    python scripts/log_check.py [--seconds 300] [--keep DIR]

The log holds about 1,000 frames per second with cycle times of 10, 20 and 100 ms; most messages are not needed.
The changed code lowers a torque limit, so the first changed tick follows from the logged torque and is checked.
"""
import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sil  # noqa: E402
import sil_baseline  # noqa: E402


TICK_MS = 10
LIMIT, LOWER_LIMIT = 1000, 900
# Messages that the composition reads, as (name, identifier, cycle in ms).
NEEDED = (('Drive', 0x100, 10), ('Body', 0x200, 20), ('Climate', 0x300, 100))
# The rest of the bus: eight messages every 10 ms and four every 100 ms, so about 1,000 frames per second in all.
OTHER = (*((f'Other{index}', 0x400 + index, 10) for index in range(8)),
         *((f'Slow{index}', 0x500 + index, 100) for index in range(4)))

SOURCE = '''#include "Rte.h"

#define TORQUE_LIMIT %(limit)s

void Step(void)
{
    static float32 filtered = 0.0F;
    float32 speed = 0.0F;
    sint16 torque = 0;
    uint16 mode = 0;
    uint16 temperature = 0;

    (void)Rte_Read_In_Speed(&speed);
    (void)Rte_Read_In_Torque(&torque);
    (void)Rte_Read_In_Mode(&mode);
    (void)Rte_Read_In_Temperature(&temperature);
    filtered = filtered + (speed - filtered) * 0.125F;
    (void)Rte_Write_Out_Speed(filtered);
    (void)Rte_Write_Out_Torque((sint16)(torque > TORQUE_LIMIT ? TORQUE_LIMIT : torque));
    (void)Rte_Write_Out_State((uint16)(mode + (temperature > 120u ? 100u : 0u)));
    (void)Rte_Call_Dem_SetEventStatus((uint8)(temperature > 120u));
}
'''


def torque_at(time_ms):
    """Triangle between 0 and 1,200 raw with a period of one minute."""
    phase = time_ms % 60000
    return (phase if phase <= 30000 else 60000 - phase) // 25


def write_project(folder, limit):
    folder.mkdir()
    (folder / 'ctrl.c').write_text(SOURCE % {'limit': limit}, encoding='utf-8')
    types = {'In_Speed': 'float32', 'In_Torque': 'sint16', 'In_Mode': 'uint16', 'In_Temperature': 'uint16',
             'Out_Speed': 'float32', 'Out_Torque': 'sint16', 'Out_State': 'uint16'}
    sr, signals = {}, {}
    for name, type_name in types.items():
        port, element = name.split('_')
        kind = 'read' if port == 'In' else 'write'
        sr[f'{port}.{element}'] = {'direction': kind, 'api': f'Rte_{kind.title()}_{port}_{element}', 'type': type_name}
        signals[name] = {'readers': [f'ctrl.{port}.{element}']} if port == 'In' else {
            'writer': f'ctrl.{port}.{element}', 'readers': []}
    for name in ('In_Torque', 'Out_Torque'):
        signals[name]['scaling'] = {'numerator': ['0', '1'], 'denominator': '10'}
    project = {'components': {'ctrl': {'sources': ['ctrl.c'], 'sr': sr, 'cs': {
                   'Dem.SetEventStatus': {'api': 'Rte_Call_Dem_SetEventStatus',
                                          'arguments': [['status', 'in', 'uint8']]}}}},
               'signals': signals,
               'services': {'dem': {'clients': ['ctrl.Dem.SetEventStatus'], 'default': {'status': 0}}},
               'schedule': [{'instance': 'ctrl', 'runnable': 'Step', 'event': 'periodic', 'period_ms': TICK_MS,
                             'order': 0}]}
    (folder / 'project.json').write_text(json.dumps(project, indent=2), encoding='utf-8')


def write_dbc(path):
    signals = {'Drive': (' SG_ Speed : 0|16@1+ (0.01,0) [0|0] "" ECU', ' SG_ Torque : 16|16@1- (0.05,0) [0|0] "" ECU'),
               'Body': (' SG_ Mode : 0|8@1+ (1,0) [0|0] "" ECU',),
               'Climate': (' SG_ Temperature : 0|8@1+ (1,-40) [0|0] "" ECU',)}
    lines = ['VERSION ""', 'NS_ :', 'BS_:', 'BU_: ECU', '']
    for name, identifier, _ in (*NEEDED, *OTHER):
        lines.append(f'BO_ {identifier} {name}: 8 ECU')
        lines.extend(signals.get(name, (f' SG_ {name}_Value : 0|32@1+ (1,0) [0|0] "" ECU',)))
        lines.append('')
    path.write_text('\n'.join(lines), encoding='ascii')


def write_log(folder, seconds):
    """Write the DBC, the definitions and the log; return the frame count and the first tick above the new limit.

    Drive frames are sent exactly on the ticks, so that tick takes their torque.
    """
    import can

    write_dbc(folder / 'vehicle.dbc')
    (folder / 'signals.csv').write_text(
        'Side,Interface,Data Element,CAN Signal,Message\n'
        'input,In,Speed,Speed,Drive\ninput,In,Torque,Torque,\ninput,In,Mode,Mode,\n'
        'input,In,Temperature,Temperature,\noutput,Out,Torque,Torque,\n', encoding='utf-8')
    frames, first_above = 0, None
    with can.BLFWriter(str(folder / 'drive.blf')) as writer:
        for time_ms in range(0, seconds * 1000, TICK_MS):
            for position, (name, identifier, cycle) in enumerate((*NEEDED, *OTHER)):
                # Messages with longer cycles start a little later, as on a real bus.
                if time_ms % cycle:
                    continue
                if name == 'Drive':
                    raw = torque_at(time_ms)
                    data = ((time_ms // 10) % 20000).to_bytes(2, 'little') + (raw * 2).to_bytes(2, 'little', signed=True)
                    if raw > LOWER_LIMIT and first_above is None:
                        first_above = time_ms
                elif name == 'Body':
                    data = bytes([time_ms // 1000 % 5])
                elif name == 'Climate':
                    data = bytes([40 + 60 + time_ms // 2000 % 90])
                else:
                    data = (time_ms % 65536).to_bytes(4, 'little')
                writer.on_message_received(can.Message(
                    timestamp=1_750_000_000 + time_ms / 1000 + (position * 0.0001 if time_ms else 0),
                    arbitration_id=identifier, data=data.ljust(8, b'\0'), is_extended_id=False, channel=0))
                frames += 1
    (folder / 'drive.json').write_text(json.dumps(
        {'log': 'drive.blf', 'dbc': ['vehicle.dbc'], 'signals': 'signals.csv'}), encoding='utf-8')
    return frames, first_above


@contextlib.contextmanager
def timed(times, owner, name, label):
    function = getattr(owner, name)

    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            times[label] = times.get(label, 0) + time.perf_counter() - start

    with patch.object(owner, name, wrapper):
        yield


def build(project, work):
    """Generate and build in their own processes, whose compiler output would fill the console."""
    start = time.perf_counter()
    for stage in ('generate', 'build'):
        result = subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(project), '--stage', stage, '--work-dir',
                                 str(work)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                errors='replace')
        expect(result.returncode == 0, f'The {stage} stage failed', result.stdout)
    return time.perf_counter() - start


def replay(*arguments):
    """Replay in this process, so that its steps can be timed; return exit code, times and output."""
    times, output = {}, io.StringIO()
    start = time.perf_counter()
    with (patch.object(sys, 'argv', ['sil.py', *map(str, arguments)]), contextlib.redirect_stdout(output),
          timed(times, sil, 'prepare_replay', 'decoding'), timed(times, sil, 'replay_workspace', 'replay'),
          timed(times, sil_baseline, 'compare', 'comparison')):
        try:
            code = sil.main() or 0
        except Exception as exc:
            raise ValueError(f'{" ".join(map(str, arguments))} failed: {exc}\n{output.getvalue()}') from exc
    times['total'] = time.perf_counter() - start
    # The comparison runs inside the replay step.
    if 'comparison' in times:
        times['replay'] -= times['comparison']
    return code, times, output.getvalue()


def expect(condition, message, output):
    if not condition:
        raise ValueError(f'{message}:\n{output}')


def log_check(folder, seconds):
    """Return the table rows as (label, value)."""
    start = time.perf_counter()
    frames, predicted = write_log(folder, seconds)
    written = time.perf_counter() - start
    write_project(folder / 'old', LIMIT)
    write_project(folder / 'new', LOWER_LIMIT)
    scenario, base = folder / 'drive.json', folder / 'base'
    built = build(folder / 'old/project.json', folder / 'w1')
    code, saved, output = replay(folder / 'old/project.json', '--stage', 'replay', '--work-dir', folder / 'w1',
                                 '--scenario', scenario, '--save-baseline', base, '--quiet')
    expect(code == 3 and 'Saved baseline' in output, f'The first run ended with code {code}', output)
    rebuilt = build(folder / 'new/project.json', folder / 'w2')
    code, compared, output = replay(folder / 'new/project.json', '--stage', 'replay', '--work-dir', folder / 'w2',
                                    '--scenario', scenario, '--baseline', base, '--quiet')
    expect(code == 1, f'The comparison ended with code {code}', output)
    changes, = json.loads((folder / 'w2/changes.json').read_text(encoding='utf-8'))
    found = changes['first_ms'], changes['first'][0]['name']
    expect(found == (predicted, 'Out_Torque'), f'Expected the first change at {predicted} ms in Out_Torque, '
                                               f'got {found}', output)
    return [('frames', frames), ('log size', f'{(folder / "drive.blf").stat().st_size / 1e6:.1f} MB'),
            ('ticks', seconds * 1000 // TICK_MS), ('writing the log', f'{written:.1f} s'),
            ('old code: build', f'{built:.1f} s'), ('old code: decoding', f'{saved["decoding"]:.1f} s'),
            ('old code: replay, save', f'{saved["replay"]:.1f} s'),
            ('old code: replay stage', f'{saved["total"]:.1f} s'),
            ('new code: build', f'{rebuilt:.1f} s'), ('new code: decoding', f'{compared["decoding"]:.1f} s'),
            ('new code: replay', f'{compared["replay"]:.1f} s'),
            ('new code: comparison', f'{compared["comparison"]:.2f} s'),
            ('new code: replay stage', f'{compared["total"]:.1f} s'),
            ('baseline size', f'{(base / "drive.silbase").stat().st_size / 1024:.0f} KiB'),
            ('first changed tick', f'{found[0]} ms in {found[1]}, as predicted')]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--seconds', type=int, default=300)
    parser.add_argument('--keep', type=Path, help='Write the files to this new or empty folder and keep them')
    args = parser.parse_args()
    # The torque passes the lower limit after about 23 seconds.
    if args.seconds < 30:
        parser.error('Use at least 30 seconds')
    if args.keep:
        folder = args.keep.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            parser.error(f'{folder} is not empty')
        rows = log_check(folder, args.seconds)
    else:
        with tempfile.TemporaryDirectory(prefix='sil-log-') as temp:
            rows = log_check(Path(temp).resolve(), args.seconds)
    for label, value in rows:
        print(f'{label:<26}{value}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(f'FAIL {exc}')

"""--debug prepares a program that stops in the runnable; a small debugger checks where it really stops."""
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from sil_build import find_cmake
from sil_debug import find_target
from sil_debug_code import STOP_VARIABLE, WORKSPACE


ROOT = Path(__file__).resolve().parents[1]
BREAKPOINT, CONTINUE, NOT_HANDLED = 0x80000003, 0x00010002, 0x80010001
EXCEPTION_EVENT, CREATE_EVENT, EXIT_EVENT, LOAD_EVENT = 1, 3, 5, 6


def have_cmake():
    try:
        return os.name == 'nt' and bool(find_cmake())
    except ValueError:
        return False


def stops(session):
    """Run a debug session under the Windows debugger interface; return the (file, line) of every stop."""
    from ctypes import wintypes

    class StartupInfo(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('text', wintypes.LPWSTR * 3), ('numbers', wintypes.DWORD * 8),
                    ('show', wintypes.WORD), ('reserved', wintypes.WORD), ('pointer', ctypes.c_void_p),
                    ('handles', wintypes.HANDLE * 3)]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [('process', wintypes.HANDLE), ('thread', wintypes.HANDLE), ('pid', wintypes.DWORD),
                    ('tid', wintypes.DWORD)]

    class ExceptionRecord(ctypes.Structure):
        _fields_ = [('code', wintypes.DWORD), ('flags', wintypes.DWORD), ('nested', ctypes.c_void_p),
                    ('address', ctypes.c_void_p)]

    class DebugEvent(ctypes.Structure):
        _fields_ = [('code', wintypes.DWORD), ('pid', wintypes.DWORD), ('tid', wintypes.DWORD),
                    ('data', ctypes.c_uint64 * 20)]

    class SourceLine(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('key', ctypes.c_void_p), ('line', wintypes.DWORD),
                    ('file', wintypes.LPWSTR), ('address', ctypes.c_uint64)]

    kernel, symbols = ctypes.WinDLL('kernel32', use_last_error=True), ctypes.WinDLL('dbghelp', use_last_error=True)
    kernel.WaitForDebugEvent.argtypes = [ctypes.POINTER(DebugEvent), wintypes.DWORD]
    kernel.ContinueDebugEvent.argtypes = [wintypes.DWORD] * 3
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    symbols.SymInitializeW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.BOOL]
    symbols.SymCleanup.argtypes = [wintypes.HANDLE]
    symbols.SymRefreshModuleList.argtypes = [wintypes.HANDLE]
    symbols.SymGetLineFromAddrW64.argtypes = [wintypes.HANDLE, ctypes.c_uint64, ctypes.POINTER(wintypes.DWORD),
                                              ctypes.POINTER(SourceLine)]
    environment = {**os.environ, **{item['name']: item['value'] for item in session['environment']}}
    block = ctypes.create_unicode_buffer(''.join(f'{name}={value}\0' for name, value in environment.items()) + '\0')
    command = ctypes.create_unicode_buffer(subprocess.list2cmdline([session['program'], *session['args']]))
    info, process = StartupInfo(cb=ctypes.sizeof(StartupInfo)), ProcessInfo()
    # DEBUG_ONLY_THIS_PROCESS, CREATE_UNICODE_ENVIRONMENT and CREATE_NO_WINDOW.
    if not kernel.CreateProcessW(None, command, None, None, False, 0x2 | 0x400 | 0x08000000, block, session['cwd'],
                                 ctypes.byref(info), ctypes.byref(process)):
        raise ctypes.WinError(ctypes.get_last_error())
    found, event, loader = [], DebugEvent(), True
    try:
        while True:
            if not kernel.WaitForDebugEvent(ctypes.byref(event), 30000):
                raise ctypes.WinError(ctypes.get_last_error())
            status = CONTINUE
            if event.code in (CREATE_EVENT, LOAD_EVENT) and event.data[0]:
                kernel.CloseHandle(event.data[0])
            elif event.code == EXCEPTION_EVENT:
                record = ExceptionRecord.from_buffer(event.data)
                status = CONTINUE if record.code == BREAKPOINT else NOT_HANDLED
                if record.code == BREAKPOINT and loader:
                    # Windows itself reports the first one, after the program and its libraries were loaded.
                    loader = False
                    symbols.SymInitializeW(process.process, None, True)
                elif record.code == BREAKPOINT:
                    symbols.SymRefreshModuleList(process.process)
                    line, offset = SourceLine(size=ctypes.sizeof(SourceLine)), wintypes.DWORD()
                    known = symbols.SymGetLineFromAddrW64(process.process, record.address, ctypes.byref(offset),
                                                          ctypes.byref(line))
                    found.append((Path(line.file).name, line.line) if known else None)
            kernel.ContinueDebugEvent(event.pid, event.tid, status)
            if event.code == EXIT_EVENT:
                return found
    finally:
        kernel.TerminateProcess(process.process, 1)
        symbols.SymCleanup(process.process)
        kernel.CloseHandle(process.thread)
        kernel.CloseHandle(process.process)


class TestTargets(unittest.TestCase):
    targets = [{'kind': 'signal', 'name': 'a.Out', 'instance': 'a'}, {'kind': 'irv', 'name': 'a.Out', 'instance': 'a'},
               {'kind': 'signal', 'name': 'In', 'instance': None}, {'kind': 'runnable', 'name': 'a.Step', 'instance': 'a'}]

    def test_names(self):
        self.assertEqual(find_target(self.targets, 'irv:a.Out')['kind'], 'irv')
        self.assertEqual(find_target(self.targets, 'signal:a.Out[2].x')['kind'], 'signal')
        self.assertEqual(find_target(self.targets, 'a.Step')['kind'], 'runnable')
        for name, message in (('a.Out', 'use one of signal:a.Out, irv:a.Out'), ('b', 'Nothing to debug'),
                              ('In', 'input that the scenario sets'), ('a.Step.x', 'Nothing to debug')):
            with self.subTest(name), self.assertRaisesRegex(ValueError, message):
                find_target(self.targets, name)


class DebugCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        shutil.copytree(ROOT / 'examples/composition', self.root / 'my code')
        self.path = self.root / 'my code/project.json'
        self.work = self.root / 'w'
        self.workspace = self.work / 'debug' / WORKSPACE

    def run_case(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')

    def debug(self, name, time, *args):
        return self.run_case('--work-dir', self.work, '--debug', name, '--debug-ms', time, *args)


class TestOptions(DebugCase):
    def test_options_that_do_not_fit(self):
        for args, message in ((('--debug', 'shared'), 'belong together'),
                              (('--debug-ms', '0'), 'belong together'),
                              (('--debug', 'shared', '--debug-ms', '0'), 'needs --work-dir'),
                              (('--debug', 'shared', '--debug-ms', '0', '--work-dir', self.work, '--junit', 'x.xml'),
                               'only prepares'),
                              (('--debug', '', '--debug-ms', '0'), 'needs --work-dir')):
            with self.subTest(args):
                result = self.run_case(*args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(message, result.stdout)
        self.assertFalse(self.work.exists())

    @unittest.skipIf(os.name == 'nt', 'Windows supports debugging')
    def test_other_systems_are_refused(self):
        self.assertIn('--debug needs Windows', self.debug('shared', 0).stdout)


@unittest.skipUnless(have_cmake(), 'Debugging needs Windows with CMake and MSVC')
class TestDebugHere(DebugCase):
    def session(self, name, time, *args):
        result = self.debug(name, time, *args)
        self.assertEqual(result.returncode, 0, result.stdout)
        data = json.loads(self.workspace.read_text(encoding='utf-8'))
        session, = data['launch']['configurations']
        return result.stdout, data, session

    def test_stops_in_the_right_runnable(self):
        code = {path: path.read_bytes() for path in self.path.parent.iterdir()}
        # Both instances compile the same file; alpha runs at 0, 10 and 20 ms, beta at 5 and 15 ms.
        for name, time, text, places in (
                ('alphaResult', 15, 'alpha writes alphaResult at 10 ms, the last time up to 15 ms', [('worker.c', 12)]),
                ('betaResult', 15, 'beta writes betaResult at 15 ms\n', [('worker.c', 12)]),
                ('shared', 10, 'source writes shared at 10 ms\n', [('source.c', 14)]),
                ('call:alpha.Report.Send', 20, 'alpha calls alpha.Report.Send at 20 ms\n',
                 [('worker.c', 13), ('worker.c', 14)]),
                ('beta.Step', 14, 'beta runs beta.Step at 5 ms, the last time', [('worker.c', 8)])):
            with self.subTest(name):
                output, data, session = self.session(name, time)
                self.assertIn(text, output)
                self.assertEqual(stops(session), places)
        self.assertEqual({path: path.read_bytes() for path in self.path.parent.iterdir()}, code)
        self.assertEqual([folder['path'] for folder in data['folders']], [self.path.parent.as_posix()])

        # Without a debugger the program does not stop, and it calculates what the normal build does.
        environment = {**os.environ, STOP_VARIABLE: session['environment'][0]['value']}
        result = subprocess.run([session['program'], session['args'][0], '--quiet'], cwd=session['cwd'],
                                env=environment, stdout=subprocess.PIPE, text=True)
        self.assertEqual((result.returncode, result.stdout), (0, 'PASS\n'))

        for name, time, message in (('sample', 10, 'input that the scenario sets'), ('nothing', 10, 'Nothing to debug'),
                                    ('shared', 25, 'The scenario ends at 20 ms'),
                                    ('beta.Step', 4, 'beta never uses the RTE in beta.Step up to 4 ms'),
                                    ('betaResult', 4, 'beta never writes betaResult up to 4 ms')):
            with self.subTest(name, time=time):
                result = self.debug(name, time)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stdout)
                self.assertFalse(self.workspace.exists(), 'An earlier session must not be opened by mistake')

    def test_after_a_mismatch_and_while_a_program_is_paused(self):
        wrong = self.path.with_name('wrong.csv')
        rows = self.path.with_name('normal.csv').read_text().splitlines()
        column = rows[0].split(',').index('expect.shared')
        first = rows[1].split(',')
        first[column] = '99'
        wrong.write_text('\n'.join([rows[0], ','.join(first), *rows[2:]]) + '\n')
        _, _, session = self.session('shared', 20, '--scenario', wrong)
        self.assertEqual(stops(session), [('source.c', 14)], 'A failed check must not end the replay before the tick')
        # The debugger still has the program and its data open.
        with subprocess.Popen([session['program'], *session['args']], cwd=session['cwd'],
                              stdout=subprocess.DEVNULL, creationflags=0x4) as paused:
            try:
                output, _, again = self.session('alphaResult', 0, '--scenario', wrong)
            finally:
                paused.kill()
        self.assertIn('alpha writes alphaResult at 0 ms', output)
        self.assertEqual(again['program'], session['program'])

    def test_source_restored_while_its_program_is_paused(self):
        source = self.path.with_name('source.c')
        code = source.read_bytes()
        _, _, session = self.session('shared', 0)
        with subprocess.Popen([session['program'], *session['args']], cwd=session['cwd'],
                              stdout=subprocess.DEVNULL, creationflags=0x4) as paused:
            try:
                source.write_bytes(code.replace(b'seed = 2', b'seed = 3'))
                _, _, other = self.session('shared', 0)
                source.write_bytes(code)
                _, _, again = self.session('shared', 0)
            finally:
                paused.kill()
        self.assertNotEqual(other['program'], session['program'])
        self.assertEqual(again['program'], session['program'])

    def test_empty_name_and_unsupported_use_of_an_api(self):
        result = self.debug('', 0)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('Nothing to debug', result.stdout)
        worker = self.path.with_name('worker.c')
        worker.write_text(worker.read_text() + '\nextern Std_ReturnType Rte_Write_Result_Value(uint16 value);\n')
        result = self.debug('shared', 0)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('declares an RTE API itself', result.stdout)

    def test_a_normal_build_has_no_trace_of_it(self):
        result = self.run_case('--work-dir', self.work, '--stage', 'generate')
        self.assertEqual(result.returncode, 0, result.stdout)
        text = ''.join(path.read_text(encoding='utf-8') for path in self.work.rglob('*') if path.is_file()
                       and path.suffix in ('.c', '.h', '.json', '.txt'))
        self.assertNotIn('debug', text.lower().replace('$<config>', '').replace('cmake_build_type debug', '')
                         .replace('runtime_output_directory_debug', ''))


if __name__ == '__main__':
    unittest.main()

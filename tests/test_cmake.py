import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import sil_build


ROOT = Path(__file__).resolve().parents[1]
NOT_FOUND = 'CMake was not found'


class TestCmakeLookup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cmake = self.root / 'cmake.exe'
        self.cmake.touch()
        (self.root / 'ctest.exe').touch()
        self.addCleanup(self.clear)
        self.clear()

    @staticmethod
    def clear():
        sil_build.find_cmake.cache_clear()

    def lookup(self, on_path=None, windows=True, **run):
        """Patch the PATH search, the platform and the vswhere process."""
        patches = (patch.object(sil_build.shutil, 'which', return_value=on_path),
                   patch.object(sil_build, 'WINDOWS', windows),
                   patch.dict(os.environ, {'ProgramFiles(x86)': str(self.root)}),
                   patch.object(sil_build.subprocess, 'run', **run))
        mocks = [item.start() for item in patches]
        for item in patches:
            self.addCleanup(item.stop)
        return mocks[-1]

    def found(self, output):
        return {'return_value': subprocess.CompletedProcess([], 0, stdout=output)}

    def test_path_comes_first(self):
        run = self.lookup(on_path=str(self.cmake))
        self.assertEqual(sil_build.find_cmake(), str(self.cmake))
        self.assertEqual(Path(sil_build.find_ctest()), self.root / 'ctest.exe')
        run.assert_not_called()

    def test_visual_studio_through_vswhere_is_cached(self):
        run = self.lookup(**self.found(f'{self.cmake}\n'))
        self.assertEqual(sil_build.find_cmake(), str(self.cmake))
        self.assertEqual(Path(sil_build.find_ctest()), self.root / 'ctest.exe')
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(Path(command[0]), self.root / 'Microsoft Visual Studio/Installer/vswhere.exe')
        for argument in ('-latest', '-products', '*', '-find'):
            self.assertIn(argument, command)

    def test_failing_vswhere_reports_missing_cmake(self):
        for error in (FileNotFoundError('vswhere'), subprocess.CalledProcessError(1, 'vswhere')):
            with self.subTest(error=type(error).__name__):
                self.lookup(side_effect=error)
                with self.assertRaisesRegex(ValueError, f'{NOT_FOUND}.*C\\+\\+ CMake tools for Windows'):
                    sil_build.find_cmake()

    def test_other_systems_do_not_mention_visual_studio(self):
        run = self.lookup(windows=False)
        with self.assertRaisesRegex(ValueError, NOT_FOUND) as raised:
            sil_build.find_cmake()
        self.assertNotIn('Visual Studio', str(raised.exception))
        run.assert_not_called()

    def test_command_line_without_cmake(self):
        shutil.copytree(ROOT / 'examples/demo', self.root / 'demo')
        # Windows environment names are case-insensitive, so drop every spelling before overriding.
        env = {key: value for key, value in os.environ.items() if key.upper() not in ('PATH', 'PROGRAMFILES(X86)')}
        env.update({'PATH': '', 'ProgramFiles(x86)': str(self.root / 'empty')})
        cwd = self.root / 'empty'
        cwd.mkdir()

        def run(*args):
            return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.root / 'demo/project.json'), *args],
                                  cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f'FAIL {NOT_FOUND}', result.stdout)
        self.assertNotIn('Traceback', result.stdout)
        result = run('--stage', 'generate', '--work-dir', str(self.root / 'work'))
        self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == '__main__':
    unittest.main()

"""Build ASW SIL Studio as one executable with PyInstaller and test it.

    pip install -r requirements-studio.txt
    python scripts/build_studio.py [--no-smoke]

Output: dist/AswSilStudio.exe (dist/AswSilStudio outside Windows). It holds Python, the engine, the vendored signal
definitions reader and the log packages, and runs the command line itself when it is started with --cli ARGS.
A C compiler and CMake are not included and stay a requirement of the PC that runs it.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
NAME = 'AswSilStudio'
BUILD, DIST = ROOT / 'build' / 'studio', ROOT / 'dist'
REQUIRED = ('PyInstaller', 'PySide6', 'pyqtgraph', 'numpy', 'can', 'cantools', 'openpyxl', 'yaml')
# The vendored reader is loaded from its files, so PyInstaller does not see what it imports; the log packages are
# imported by name.
HIDDEN = ('ast', 'csv', 'dataclasses', 'io', 'json', 'math', 're', 'typing', 'openpyxl',
          'openpyxl.styles', 'yaml')
SUBMODULES = ('cantools', 'can.io')
# Reachable only through optional code that the application never runs.
EXCLUDED = ('matplotlib', 'scipy', 'pandas', 'IPython', 'tkinter', 'PIL', 'numba', 'cupy', 'h5py', 'OpenGL',
            'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebEngineQuick', 'PySide6.QtQml',
            'PySide6.QtQuick', 'PySide6.QtQuickWidgets', 'PySide6.Qt3DCore', 'PySide6.QtMultimedia',
            'PySide6.QtCharts', 'PySide6.QtDataVisualization', 'PySide6.QtPdf', 'PySide6.QtDesigner')


def build():
    missing = [name for name in REQUIRED if importlib.util.find_spec(name) is None]
    if missing:
        raise ValueError(f'Missing packages {", ".join(missing)}; install them with: '
                         'pip install -r requirements-studio.txt')
    BUILD.mkdir(parents=True, exist_ok=True)
    # A copy without compiled files of this PC.
    vendor = BUILD / 'vendor'
    shutil.rmtree(vendor, ignore_errors=True)
    shutil.copytree(ROOT / 'vendor', vendor, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--console',
               '--name', NAME, '--distpath', DIST, '--workpath', BUILD / 'work', '--specpath', BUILD,
               '--paths', ROOT, '--add-data', f'{vendor}{os.pathsep}vendor']
    if os.name == 'nt':
        # A console program, so that --cli works in a terminal; started on its own it hides the console at once.
        command += ['--hide-console', 'hide-early']
    modules = ['sil', *sorted(path.stem for path in ROOT.glob('sil_*.py'))]
    for name in (*modules, *HIDDEN):
        command += ['--hidden-import', name]
    for name in SUBMODULES:
        command += ['--collect-submodules', name]
    for name in EXCLUDED:
        command += ['--exclude-module', name]
    command.append(ROOT / 'studio' / '__main__.py')
    subprocess.run([str(item) for item in command], cwd=ROOT, check=True)
    return DIST / (f'{NAME}.exe' if os.name == 'nt' else NAME)


def smoke(executable):
    """Run the demo through --cli, then start the window, which runs an example and closes itself.

    Both run without Python on PATH; nothing is shown on the screen.
    """
    with tempfile.TemporaryDirectory(prefix='sil-smoke-', ignore_cleanup_errors=True) as folder:
        path = [entry for entry in os.environ.get('PATH', '').split(os.pathsep) if 'python' not in entry.lower()]
        environment = {**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'ASW_SIL_STUDIO_HOME': folder,
                       'PYTHONUTF8': '1', 'PATH': os.pathsep.join(path)}
        for label, arguments, expected in (
                ('--cli demo', ['--cli', ROOT / 'examples/demo/project.json'], 'PASS'),
                ('window with a run', ['--smoke', ROOT / 'examples/composition/project.json'], 'verdict: PASS')):
            start = time.perf_counter()
            result = subprocess.run([str(executable), *map(str, arguments)], cwd=folder, env=environment,
                                    capture_output=True, text=True, errors='replace', timeout=600)
            seconds = time.perf_counter() - start
            if result.returncode or expected not in result.stdout:
                raise ValueError(f'Smoke test "{label}" ended with code {result.returncode}:\n'
                                 f'{result.stdout[-4000:]}{result.stderr[-4000:]}')
            print(f'smoke {label}: passed in {seconds:.1f} s')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--no-smoke', action='store_true', help='Build only')
    args = parser.parse_args()
    executable = build()
    print(f'Built {executable} ({executable.stat().st_size / 1e6:.0f} MB)')
    if not args.no_smoke:
        smoke(executable)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f'FAIL {exc}')

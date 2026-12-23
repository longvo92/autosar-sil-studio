"""Start the window, or, in the packaged executable, the command line with --cli."""
import os
from pathlib import Path
import sys


def prepare_packaged_cli():
    """Undo what the packaged application adds to the environment, so that compilers see the one of the user."""
    bundle = getattr(sys, '_MEIPASS', None)
    if not bundle:
        return
    bundle = os.path.normcase(os.path.abspath(bundle))
    os.environ['PATH'] = os.pathsep.join(
        entry for entry in os.environ.get('PATH', '').split(os.pathsep)
        if not os.path.normcase(os.path.abspath(entry or '.')).startswith(bundle))
    if os.name == 'nt':
        import ctypes

        ctypes.windll.kernel32.SetDllDirectoryW(None)


def run_cli(arguments):
    prepare_packaged_cli()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding='utf-8', errors='backslashreplace', line_buffering=True)
    import sil

    sys.argv = ['sil', *arguments]
    return sil.run()


def apply_style(application):
    """A light engineering look, the same on every PC and independent of the system theme."""
    from PySide6.QtGui import QColor, QFont, QPalette
    import pyqtgraph as pg

    application.setStyle('Fusion')
    palette = QPalette()
    roles = QPalette.ColorRole
    for role, color in ((roles.Window, '#f0f0ee'), (roles.WindowText, '#191919'), (roles.Base, '#ffffff'),
                        (roles.AlternateBase, '#f6f6f4'), (roles.Text, '#191919'), (roles.Button, '#f4f4f2'),
                        (roles.ButtonText, '#191919'), (roles.Highlight, '#00619f'),
                        (roles.HighlightedText, '#ffffff'), (roles.ToolTipBase, '#ffffff'),
                        (roles.ToolTipText, '#191919'), (roles.PlaceholderText, '#6c6c68'),
                        (roles.Mid, '#c4c4c0'), (roles.Link, '#00619f')):
        palette.setColor(role, QColor(color))
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor('#9a9a96'))
    application.setPalette(palette)
    font = QFont('Segoe UI')
    font.setPointSize(9)
    application.setFont(font)
    pg.setConfigOptions(background='w', foreground='#3a3a37', antialias=False)


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else list(arguments)
    if arguments[:1] == ['--cli']:
        return run_cli(arguments[1:])
    # --smoke opens the window and closes it again; with a project it runs its default scenario first.
    smoke = '--smoke' in arguments
    arguments = [argument for argument in arguments if argument != '--smoke']
    if arguments[:1] in (['-h'], ['--help']) or len(arguments) > 1:
        print('usage: python -m studio [PROJECT.json]')
        return 0 if arguments[:1] in (['-h'], ['--help']) else 2
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from studio.mainwindow import MainWindow
    except ImportError as exc:
        print(f'ASW SIL Studio needs PySide6, pyqtgraph and numpy: pip install -r requirements-studio.txt ({exc})',
              file=sys.stderr)
        return 1
    application = QApplication.instance() or QApplication(['asw-sil-studio'])
    apply_style(application)
    window = MainWindow()
    if smoke:
        window.message = lambda text, *_: print(text)
        window.confirm = lambda text, *_: print(text) or False
    opened = bool(arguments) and window.open_project(Path(arguments[0]))
    window.show()
    verdicts = []
    if smoke:
        def finish():
            verdicts.append(window.verdict.state)
            window.close()

        window.run_finished.connect(finish)
        if not (opened and window.run()):
            QTimer.singleShot(0, window.close)
    code = application.exec()
    if smoke and arguments:
        print(f'verdict: {verdicts[0] if verdicts else "no run"}')
        code = code if verdicts and verdicts[0] in ('PASS', 'UNCHANGED', 'NOT CHECKED') else 1
    dispose(window)
    return code


def dispose(window):
    """Delete a window while its application is alive; at interpreter shutdown the order would be arbitrary."""
    from PySide6.QtCore import QCoreApplication, QEvent

    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)

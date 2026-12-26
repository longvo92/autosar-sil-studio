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


def system_theme(application):
    from PySide6.QtCore import Qt

    return 'dark' if application.styleHints().colorScheme() == Qt.ColorScheme.Dark else 'light'


def apply_style(application, choice='light'):
    """One engineering look on every PC, light or dark; the choice system takes the one that Windows has."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont
    import pyqtgraph as pg

    from studio import theme

    # The title bar and the dialogs of Windows follow this.
    application.styleHints().setColorScheme({'light': Qt.ColorScheme.Light, 'dark': Qt.ColorScheme.Dark}.get(
        choice, Qt.ColorScheme.Unknown))
    theme.use(choice if choice in theme.THEMES else system_theme(application))
    if application.style().name().lower() != 'fusion':
        application.setStyle('Fusion')
    application.setPalette(theme.palette())
    for kind in ('QLineEdit', 'QCheckBox') if theme.current() == 'dark' else ():
        application.setPalette(theme.outlined(), kind)
    application.setStyleSheet(theme.style_sheet())
    font = QFont('Segoe UI')
    font.setPointSize(9)
    application.setFont(font)
    pg.setConfigOptions(background=theme.color('base'), foreground=theme.color('axis'), antialias=False)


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
    # The window applies the theme that the user has chosen.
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

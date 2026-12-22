"""The command line as a child process, so that the window stays responsive and survives a crashing run."""
import codecs
import os
import subprocess

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from studio.session import engine_command, engine_environment


def kill_tree(pid):
    """End a process that this application started, with the compilers and the test program below it."""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(pid)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, check=False)


class EngineProcess(QObject):
    """One run of the command line at a time."""

    output = Signal(str)
    # Exit code (-1 for a crash or a failed start) and whether the user stopped the run.
    finished = Signal(int, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None
        self.text = []
        self._stopped = False
        self._decoder = None

    @property
    def running(self):
        return self.process is not None

    def start(self, arguments):
        if self.running:
            raise RuntimeError('A run is already active')
        command = engine_command(arguments)
        process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        for name, value in engine_environment().items():
            environment.insert(name, value)
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._read)
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._failed)
        self.process, self.text, self._stopped = process, [], False
        self._decoder = codecs.getincrementaldecoder('utf-8')('replace')
        process.start(command[0], command[1:])

    def stop(self):
        if self.process is None:
            return
        self._stopped = True
        pid = self.process.processId()
        if pid:
            kill_tree(pid)
        self.process.kill()

    def _read(self):
        data = bytes(self.process.readAllStandardOutput())
        text = self._decoder.decode(data).replace('\r\n', '\n')
        if text:
            self.text.append(text)
            self.output.emit(text)

    def _failed(self, error):
        if error == QProcess.ProcessError.FailedToStart and self.process is not None:
            message = f'FAIL cannot start the engine: {self.process.errorString()}\n'
            self.text.append(message)
            self.output.emit(message)
            self._end(-1)

    def _finished(self, code, status):
        if self.process is None:
            return
        self._read()
        self._end(code if status == QProcess.ExitStatus.NormalExit else -1)

    def _end(self, code):
        process, self.process = self.process, None
        process.deleteLater()
        self.finished.emit(code, self._stopped)

    def output_text(self):
        return ''.join(self.text)

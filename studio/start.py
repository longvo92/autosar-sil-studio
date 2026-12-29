"""The two screens before a result: the start without a project and a project that is ready to run."""
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QVBoxLayout, QWidget)

from studio import theme
from studio.icons import icon, set_icon
from studio.panels import OutputPanel
from studio.session import project_title
from studio.values import fill, table
from studio.verdict import ElidedLabel


PHASE_WORDS = {'generate': 'Generating code and test data', 'build': 'Building', 'replay': 'Replaying'}
START_WIDTH, READY_WIDTH, ERROR_WIDTH = 760, 720, 1200


def heading(label, size):
    font = label.font()
    font.setPointSize(size)
    font.setWeight(theme.STRONG)
    label.setFont(font)
    return label


def large_button(name, text=''):
    button = QPushButton(text)
    set_icon(button, name)
    button.setIconSize(QSize(24, 24))
    button.setMinimumHeight(48)
    font = button.font()
    font.setPointSize(theme.HEADING)
    button.setFont(font)
    button.setAutoDefault(False)
    return button


def column(page, width):
    """A column of a limited width in the middle of a page; returns its widget and layout."""
    outer = QHBoxLayout(page)
    outer.setContentsMargins(24, 16, 24, 16)
    widget = QWidget()
    widget.setMaximumWidth(width)
    outer.addStretch(1)
    outer.addWidget(widget, 100)
    outer.addStretch(1)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    return widget, layout


class OneClick(QObject):
    """Lets a button take a double click as one click. For buttons that turn into another one, or that appear where the
    first click was."""

    def eventFilter(self, _, event):
        return event.type() == QEvent.Type.MouseButtonDblClick


class RecentList(QListWidget):
    """Enter opens the current entry, Delete removes it."""

    opened = Signal()
    removed = Signal()

    def keyPressEvent(self, event):
        if self.currentItem() is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.opened.emit()
        elif self.currentItem() is not None and event.key() == Qt.Key.Key_Delete:
            # The next entry is selected then; a held key would empty the list.
            if not event.isAutoRepeat():
                self.removed.emit()
        else:
            super().keyPressEvent(event)


class ProjectLines(QStyledItemDelegate):
    """Draws the name of a project stronger than what is known about it."""

    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        lines, option.text = option.text.split('\u2028'), ''
        style = option.widget.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        area = option.rect.adjusted(option.decorationSize.width() + 26, 8, -10, -8)
        height = area.height() // len(lines)
        painter.save()
        for row, text in enumerate(lines):
            font = QFont(option.font)
            font.setWeight(theme.STRONG if not row else QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(theme.qcolor('soft' if row else 'text'))
            painter.drawText(QRect(area.left(), area.top() + row * height, area.width(), height),
                             Qt.AlignmentFlag.AlignVCenter, painter.fontMetrics().elidedText(
                                 text, Qt.TextElideMode.ElideMiddle, area.width()))
        painter.restore()

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width(), 3 * (option.fontMetrics.height() + 2) + 16)


class StartPage(QWidget):
    """No project is open: the recent ones, the two ways to get one and where to drop it."""

    opened = Signal(str)
    removed = Signal(str)

    def __init__(self, open_action, new_action, parent=None):
        super().__init__(parent)
        _, layout = column(self, START_WIDTH)
        layout.addStretch(1)
        layout.addWidget(heading(QLabel('Projects'), theme.HERO))
        intro = QLabel('Test the generated code of a project on this PC.')
        intro.setWordWrap(True)
        theme.set_tone(intro, 'soft')
        layout.addWidget(intro)
        layout.addSpacing(8)
        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        self.open_button = large_button('open', 'Open project...')
        self.new_button = large_button('new', 'New from codegen folder...')
        for button, action in ((self.open_button, open_action), (self.new_button, new_action)):
            button.clicked.connect(action.trigger)
            button.setToolTip(action.toolTip())
            buttons.addWidget(button, 1)
        layout.addLayout(buttons)
        layout.addSpacing(16)
        self.empty = QLabel('None yet. A project appears here after it was opened.')
        theme.set_tone(self.empty, 'soft')
        layout.addWidget(self.empty)
        self.recent = RecentList()
        self.recent.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.recent.setUniformItemSizes(True)
        self.recent.setIconSize(QSize(20, 20))
        self.recent.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent.setItemDelegate(ProjectLines(self.recent))
        self.recent.setProperty('panel', True)
        self.recent.itemClicked.connect(self._clicked)
        self.recent.currentItemChanged.connect(lambda *_: self._selection())
        self.recent.opened.connect(self._open)
        self.recent.removed.connect(self._remove)
        layout.addWidget(self.recent, 8)
        self.remove_button = QPushButton('Remove from list')
        self.remove_button.setAutoDefault(False)
        self.remove_button.clicked.connect(self._remove)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.remove_button)
        layout.addLayout(row)
        layout.addSpacing(8)
        self.drop_area = QLabel('Drop a project file (JSON) or a codegen folder anywhere on this window')
        self.drop_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drop_area.setWordWrap(True)
        self.drop_area.setMinimumHeight(84)
        self.drop_area.setProperty('drop', True)
        layout.addWidget(self.drop_area)
        layout.addStretch(1)
        self.set_recent([])

    def set_recent(self, paths, last_run=lambda path: ''):
        """Show the recent projects, each with what last_run(path) says about it; a file that is gone is marked. The selected entry stays selected, and the one
        that follows a removed one takes its place."""
        row, current = self.recent.currentRow(), self.recent.currentItem()
        chosen = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self.recent.clear()
        for path in paths:
            missing = not Path(path).is_file()
            mark = '  (missing)' if missing else ''
            last = last_run(path)
            item = QListWidgetItem(f'{project_title(path)}{mark}\n{f"Last run: {last}" if last else "Not run yet"}\n'
                                   f'{Path(path).parent}', self.recent)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setData(Qt.ItemDataRole.UserRole + 1, missing)
            item.setIcon(icon('unchecked', 'warn') if missing else icon('open'))
            item.setToolTip(f'{path}\nThe file is missing' if missing else path)
        if chosen is not None and paths:
            self.recent.setCurrentRow(paths.index(chosen) if chosen in paths else min(row, len(paths) - 1))
        self.empty.setVisible(not paths)
        self.recent.setVisible(bool(paths))
        if paths:
            # As high as its entries, so that a short list leaves no empty box.
            height = self.recent.sizeHintForRow(0) * len(paths) + 2 * self.recent.frameWidth()
            self.recent.setMaximumHeight(height)
            self.recent.setMinimumHeight(min(height, 140))
        self.remove_button.setVisible(bool(paths))
        self._selection()

    def _selection(self):
        chosen = self.recent.currentItem() is not None
        self.remove_button.setEnabled(chosen)
        self.remove_button.setToolTip('Take the selected entry off this list; no file is deleted' if chosen
                                      else 'Not available: select an entry first.')

    def _clicked(self, item):
        # A missing file is only selected, so that it can be removed.
        if not item.data(Qt.ItemDataRole.UserRole + 1):
            self._open()

    def _open(self):
        self.opened.emit(self.recent.currentItem().data(Qt.ItemDataRole.UserRole))

    def _remove(self):
        if self.recent.currentItem() is not None:
            self.removed.emit(self.recent.currentItem().data(Qt.ItemDataRole.UserRole))


class ReadyPage(QWidget):
    """A project without a result: what will run, one button, and how far a run is or why it failed."""

    pressed = Signal()
    new_log = Signal()
    edit_log = Signal()
    browse = Signal()
    settings_pressed = Signal()

    def __init__(self, compare_menu, parent=None):
        super().__init__(parent)
        self.box, layout = column(self, READY_WIDTH)
        self.layout_column = layout
        layout.addStretch(2)
        self.title = heading(ElidedLabel(mode=Qt.TextElideMode.ElideMiddle), theme.HERO)
        self.folder = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        theme.set_tone(self.folder, 'soft')
        layout.addWidget(self.title)
        layout.addWidget(self.folder)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setProperty('rule', True)
        layout.addWidget(line)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setColumnStretch(1, 1)
        self.scenario = heading(ElidedLabel(mode=Qt.TextElideMode.ElideMiddle), theme.HEADING)
        # The same choice as in the toolbar.
        self.compare_button = QToolButton()
        self.compare_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.compare_button.setMenu(compare_menu)
        for row, (name, value) in enumerate((('Scenario', self.scenario), ('Compare with', self.compare_button))):
            grid.addWidget(QLabel(name), row, 0)
            grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignLeft if row else Qt.Alignment())
        # Only there for a scenario that has a window of its own.
        self.edit_button = set_icon(QPushButton('Edit log scenario...'), 'log')
        self.edit_button.setToolTip('Change the log, DBC or definitions files (Ctrl+Shift+L)')
        self.edit_button.setAutoDefault(False)
        self.edit_button.clicked.connect(self.edit_log.emit)
        self.edit_button.hide()
        grid.addWidget(self.edit_button, 0, 2)
        # Only there while a setting is not at its default.
        self.settings_label = QLabel('Run settings')
        self.settings_button = QToolButton()
        self.settings_button.clicked.connect(self.settings_pressed.emit)
        grid.addWidget(self.settings_label, 2, 0)
        grid.addWidget(self.settings_button, 2, 1, Qt.AlignmentFlag.AlignLeft)
        self.show_run_settings('', '')
        # What the project is and whether it can run here.
        self.kind, self.readiness = QLabel(), QLabel()
        for row, (name, value) in enumerate((('Project', self.kind), ('Readiness', self.readiness)), 3):
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(QLabel(name), row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, row, 1, 1, 2)
        layout.addLayout(grid)
        layout.addSpacing(12)
        actions = QHBoxLayout()
        actions.setSpacing(12)
        self.button = large_button('run')
        self.button.setProperty('primary', True)
        self.button.setProperty('run', True)
        self.button.setMinimumHeight(56)
        self.button.setFixedWidth(280)
        self.button.clicked.connect(self.pressed.emit)
        actions.addWidget(self.button)
        self.progress = heading(QLabel(), theme.HEADING)
        actions.addWidget(self.progress, 1)
        layout.addLayout(actions)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.note)
        # Without a scenario, the two ways to get one.
        self.choices = QWidget()
        row = QHBoxLayout(self.choices)
        row.setContentsMargins(0, 0, 0, 0)
        self.log_button = set_icon(QPushButton('New from CAN log...'), 'log')
        self.browse_button = set_icon(QPushButton('Browse for a scenario...'), 'open')
        for button, signal in ((self.log_button, self.new_log), (self.browse_button, self.browse)):
            button.setAutoDefault(False)
            button.clicked.connect(signal.emit)
            row.addWidget(button)
        row.addStretch(1)
        layout.addWidget(self.choices)
        # What is wrong with the scenario; the output that says the same is closed then.
        self.problems = table(('Name', 'Problem', 'Similar names'), stretch=1)
        layout.addWidget(self.problems, 20)
        self.problem_actions = QWidget()
        row = QHBoxLayout(self.problem_actions)
        row.setContentsMargins(0, 0, 0, 0)
        self.copy_button = QPushButton('Copy list')
        self.copy_button.setToolTip('Copy the table, for example into a spreadsheet or a message')
        self.copy_button.clicked.connect(self.copy_problems)
        self.output_button = QPushButton('Show output')
        self.output_button.setCheckable(True)
        self.output_button.toggled.connect(self._show_output)
        for button in (self.copy_button, self.output_button):
            button.setAutoDefault(False)
            row.addWidget(button)
        row.addStretch(1)
        layout.addWidget(self.problem_actions)
        self.log_title = QLabel('Output of the engine and the compiler')
        layout.addWidget(self.log_title)
        self.log = OutputPanel()
        layout.addWidget(self.log, 20)
        layout.addStretch(3)
        self._layout_for_log(False)
        # A double click on a recent project opens it with its first click; the second one lands here. Run becomes Stop.
        self._one_click = OneClick(self)
        for button in self.findChildren(QAbstractButton):
            button.installEventFilter(self._one_click)

    def show_project(self, project, scenario, comparison, enabled, tip):
        self.title.set_text(project_title(project))
        self.folder.set_text(str(project))
        self.scenario.set_text(scenario.name if scenario else 'none')
        self.scenario.setToolTip(str(scenario) if scenario else '')
        text = self.compare_button.fontMetrics().elidedText(comparison, Qt.TextElideMode.ElideMiddle, 520)
        self.compare_button.setText(f'{text}  \u25be')
        self.compare_button.setEnabled(enabled)
        self.compare_button.setToolTip(tip)

    def show_readiness(self, kind, state, failed=False):
        self.kind.setText(kind)
        self.readiness.setText(state)
        theme.set_tone(self.readiness, 'warn' if failed or state.startswith('Not supported') else 'text')

    def show_edit(self, action):
        """Offer the action that edits the scenario, or nothing."""
        self.edit_button.setVisible(action is not None)
        if action is not None:
            self.edit_button.setText(action.text())
            self.edit_button.setIcon(action.icon())
            self.edit_button.setToolTip(action.toolTip())

    def show_run_settings(self, summary, details):
        """summary names the settings that change build or judgement; empty while all are at their defaults."""
        for widget in (self.settings_label, self.settings_button):
            widget.setVisible(bool(summary))
        self.settings_button.setText(self.settings_button.fontMetrics().elidedText(
            summary, Qt.TextElideMode.ElideMiddle, 520))
        self.settings_button.setToolTip(f'{details}\nClick to change them (Ctrl+,)')

    def show_action(self, action, text):
        """The button does what the toolbar button does."""
        self.button.setText(text)
        # Green runs; while a run is active the button stops it and looks like the other main buttons.
        running = action.property('iconName') != 'run'
        set_icon(self.button, action.property('iconName'), 'accent_text' if running else 'run_text')
        if self.button.property('run') == running:
            self.button.setProperty('run', not running)
            self.button.style().unpolish(self.button)
            self.button.style().polish(self.button)
        self.button.setEnabled(action.isEnabled())
        self.button.setToolTip(action.toolTip())

    def show_idle(self, scenario):
        self._show('The first build takes a while.' if scenario
                   else 'This project has no scenario yet. Drop a CSV or JSON scenario or a CAN log (BLF) here, '
                        'or choose one of these.')
        self.choices.setVisible(scenario is None)

    def show_running(self):
        self._show('The first build takes a while.')

    def show_progress(self, phase, elapsed):
        self.progress.setText(f'{PHASE_WORDS.get(phase, "Working")}  \u00b7  {elapsed}')

    def show_stopped(self):
        self._show('The run was stopped before it ended.')

    def show_error(self, note, output, line=None, problems=()):
        """note says what failed, without the message itself; output is all that was printed, line the one of it to
        scroll to. problems are (name, problem, similar names) of the scenario, shown in place of the output."""
        self._show(note)
        self._layout_for_log(True)
        self.problems.setRowCount(len(problems))
        for row, texts in enumerate(problems):
            for column, text in enumerate(texts):
                fill(self.problems, row, column, text, tooltip=text.replace(', ', '\n') if column == 2 else None)
        header = self.problems.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.problems.resizeColumnsToContents()
        for column, limit in ((0, 380), (1, 520)):
            self.problems.setColumnWidth(column, min(self.problems.columnWidth(column), limit))
        # The room goes to the similar names, whose first one is the most likely, if there are any.
        header.setSectionResizeMode(2 if any(similar for _, _, similar in problems) else 1,
                                    QHeaderView.ResizeMode.Stretch)
        for widget in (self.problems, self.problem_actions):
            widget.setVisible(bool(problems))
        self.output_button.setChecked(False)
        self._show_output(not problems)
        self.log.setPlainText(output)
        if line is not None:
            # The log has its height only after both layouts have run.
            self.layout().activate()
            self.layout_column.activate()
            self.log.show_line(line)

    def copy_problems(self):
        rows = [[self.problems.item(row, column).text() for column in range(3)]
                for row in range(self.problems.rowCount())]
        QApplication.clipboard().setText('\n'.join('\t'.join(row) for row in [['Name', 'Problem', 'Similar names'],
                                                                              *rows]))

    def show_output(self):
        """Open the output if the problems stand in its place."""
        if not self.log.isVisible():
            self.output_button.setChecked(True)

    def _show_output(self, shown):
        self.output_button.setText('Hide output' if shown else 'Show output')
        for widget in (self.log_title, self.log):
            widget.setVisible(shown)

    def _show(self, note):
        self.note.setText(note)
        self.progress.clear()
        self.choices.setVisible(False)
        self._layout_for_log(False)

    def _layout_for_log(self, shown):
        """The log takes the free height; without it the column stands in the middle."""
        self.log_title.setVisible(shown)
        self.log.setVisible(shown)
        for widget in (self.problems, self.problem_actions):
            widget.hide()
        self.box.setMaximumWidth(ERROR_WIDTH if shown else READY_WIDTH)
        self.layout_column.setStretch(0, 0 if shown else 2)
        self.layout_column.setStretch(self.layout_column.count() - 1, 0 if shown else 3)

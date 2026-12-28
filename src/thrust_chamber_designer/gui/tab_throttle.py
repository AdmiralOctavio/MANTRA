import math
import os
import re
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
                               QTableWidgetItem, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from ..core.design import Design
from ..thermal import throttle
from .widgets import PlotCanvas

VIEWS = {"film": "Film as modelled", "no_film": "No credit for the film", "design_file_film": "Own schedule, film as modelled",
         "design_file_no_film": "Own schedule, no credit for the film"}

# schedule table: header, text of a result
COLUMNS = (("Pc [%]", lambda r: "%.0f" % (r.pc_fraction * 100)),
           ("O/F", lambda r: "%.2f" % r.of_ratio),
           ("Feed O/F", lambda r: "%.2f" % r.of_feed),
           ("Jacket [bar]", lambda r: "%.1f" % (r.p_inlet / 1e5)),
           ("Thrust [N]", lambda r: "%.0f" % r.thrust),
           ("Isp [s]", lambda r: "%.0f" % r.isp),
           ("Wall [K]", lambda r: "%.0f" % r.T_wall),
           ("q / CHF", lambda r: "%.2f" % r.chf_ratio),
           ("Post-CHF", lambda r: "%d" % r.n_post_chf),
           ("Failed", lambda r: "%d" % r.n_failed),
           ("Subcool [K]", lambda r: "%.0f" % r.subcooling_min),
           ("Y", lambda r: "%.2f" % r.Y),
           ("Life [firings]", lambda r: "%.3g" % r.life_startup))


MAX_VALUES = 1000      # of a list of map values, more is a typo in a range rather than a map anyone wants to wait for

_NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_RANGE = re.compile(r"^(%s)\s*(?:to|-|–|\.\.)\s*(%s)\s*(?:step|by|/)\s*(%s)$" % (_NUMBER, _NUMBER, _NUMBER), re.IGNORECASE)


def _clean(value):
    # 40 + 3 * 0.02 is not exactly 40.06: round off what the steps add
    return round(value, 9) + 0.0


def parse_numbers(text):
    """Values separated by commas, and ranges 'start to end step size' among them: '20, 40 to 100 step 20' is [20, 40, 60, 80, 100].
    A range runs from start towards end, both included, also when the step does not reach end exactly"""
    values = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        match = _RANGE.match(part)
        if match is None:
            values.append(float(part))
            continue
        start, end, step = (float(group) for group in match.groups())
        if not (step > 0 and math.isfinite(start) and math.isfinite(end)):
            raise ValueError("the step of a range must be above zero")
        count = math.floor(abs(end - start) / step + 1e-9)
        if len(values) + count + 2 > MAX_VALUES:
            raise ValueError("more than %d values" % MAX_VALUES)
        direction = 1 if end >= start else -1
        run = [_clean(start + direction * k * step) for k in range(count + 1)]
        if abs(run[-1] - end) > 1e-9 * max(1.0, abs(end)):
            run.append(_clean(end))
        values.extend(run)
    if len(values) > MAX_VALUES:
        raise ValueError("more than %d values" % MAX_VALUES)
    return values


def format_numbers(values, shortest_range=4):
    """Text of parse_numbers for values: runs of at least shortest_range values with one step become 'start to end step size'"""
    values = [_clean(v) for v in values]
    parts = []
    i = 0
    while i < len(values):
        j = i + 1
        if j < len(values) and values[j] != values[i]:
            step = values[j] - values[i]
            while j + 1 < len(values) and abs(values[j + 1] - values[j] - step) <= 1e-9 * max(1.0, abs(step)):
                j += 1
            if j - i + 1 >= shortest_range:
                parts.append("%g to %g step %g" % (values[i], values[j], _clean(abs(step))))
                i = j + 1
                continue
        parts.append("%g" % values[i])
        i += 1
    return ", ".join(parts)


def parse_schedule(text):
    # "100:4.4, 50:3.2" to [(1.0, 4.4), (0.5, 3.2)]
    points = []
    for point in text.replace(";", ",").split(","):
        if point.strip():
            pc, of = point.split(":")
            points.append((float(pc) / 100, float(of)))
    return points


class StayOpenMenu(QMenu):
    """Menu of check boxes which stays open while they are ticked, so that several can be chosen at once"""

    def mouseReleaseEvent(self, event):
        action = self.activeAction()
        if action is not None and action.isEnabled() and action.isCheckable():
            action.trigger()
            return
        super().mouseReleaseEvent(event)


class ThrottleTab(QWidget):
    """Range and limits of the throttle analysis, the run with its progress, the map as it fills up and the schedules."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        b = window.bindings
        t = lambda d: d.throttle
        layout = QHBoxLayout(self)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inputs = QWidget()
        left = QVBoxLayout(inputs)
        scroll.setWidget(inputs)

        note = QLabel("Solves every chamber pressure with every core O/F on the contour of the nozzle, with the film as modelled and "
                      "optionally without credit for it, and reads the O/F schedules off the map. The throttle valve is taken to be upstream of the channels, so the "
                      "jacket pressure falls with the chamber pressure.")
        note.setWordWrap(True)
        left.addWidget(note)

        box = QGroupBox("Map")
        form = QFormLayout(box)
        self.levels = QLineEdit()
        self.levels.setPlaceholderText("e.g. 40 to 100 step 2")
        self.levels.setToolTip("Chamber pressures of the map in % of the design chamber pressure: values separated by commas, and ranges "
                               "'start to end step size', e.g. 20, 30, 40 to 100 step 5. 100 is always included")
        self.of_values = QLineEdit()
        self.of_values.setToolTip("Core O/F values of the map: values separated by commas, and ranges 'start to end step size', "
                                  "e.g. 2 to 4.4 step 0.2. Empty for the automatic values. The design O/F is always included")
        self.own = QLineEdit()
        self.own.setPlaceholderText("Pc %:O/F, e.g. 100:4.4, 50:3.2, 30:2.8")
        self.own.setToolTip("Points of your own schedule, solved on top of the schedules read off the map")
        b.custom(self.levels, lambda: self.levels.setText(format_numbers([f * 100 for f in window.design.throttle.pc_fractions])))
        b.custom(self.of_values, lambda: self.of_values.setText(format_numbers(window.design.throttle.of_ratios)))
        b.custom(self.own, lambda: self.own.setText(", ".join("%g:%g" % (f * 100, o) for f, o in window.design.throttle.schedule)))
        self.levels.editingFinished.connect(self._levels_changed)
        self.of_values.editingFinished.connect(self._ofs_changed)
        self.own.editingFinished.connect(self._schedule_changed)
        form.addRow("Chamber pressures", self.levels)
        form.addRow("Core O/F values", self.of_values)
        form.addRow("Own schedule", self.own)
        self.no_film = b.check(t, "no_film_credit", "Also solve without credit for the film")
        self.no_film.setToolTip("Solves the map and the schedules a second time with the wall not seeing the film: the bound if the film does "
                                "less than modelled, which it may at and past the throat. Doubles the points")
        form.addRow("", self.no_film)
        self.points_note = QLabel("")
        self.points_note.setWordWrap(True)
        form.addRow("", self.points_note)
        form.addRow("Step along the contour", b.number(t, "map_step_size", scale=1e-3, decimals=2, minimum=0.1, maximum=100, step=0.5, suffix="mm",
                                                       tooltip="Mesh of the map only. The schedules are solved with the settings of the Thermal tab"))
        form.addRow("Cell size", b.number(t, "map_cell_size_factor", decimals=3, minimum=0.01, maximum=2, step=0.05, suffix="x inner wall",
                                          tooltip="Mesh of the map only. The schedules are solved with the settings of the Thermal tab"))
        left.addWidget(box)

        box = QGroupBox("Limits")
        form = QFormLayout(box)
        form.addRow("Lowest subcooling", b.number(t, "min_subcooling", decimals=1, minimum=0, maximum=500, step=5, suffix="K",
                                                  tooltip="Lowest allowed distance of the coolant from its saturation temperature"))
        form.addRow("", b.check(t, "allow_post_chf", "Accept the post-CHF branch above 17 bar"))
        left.addWidget(box)

        box = QGroupBox("Run")
        form = QFormLayout(box)
        self.jobs = QSpinBox()
        self.jobs.setRange(1, os.cpu_count() or 1)
        self.jobs.setValue(max(1, (os.cpu_count() or 2) - 2))
        self.jobs.setToolTip("Points solved at the same time")
        form.addRow("Processes", self.jobs)
        self.folder = QLineEdit()
        self.folder.setReadOnly(True)               # the Results folder of the Thermal tab, in a folder 'throttle'
        form.addRow("Results folder", self.folder)
        buttons = QHBoxLayout()
        self.run_button = QPushButton("Run throttle analysis")
        self.run_button.setObjectName("primary")
        self.run_button.clicked.connect(window.run_throttle)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(window.cancel_throttle)
        self.cancel_button.setEnabled(False)
        self.open_button = QPushButton("Open results...")
        self.open_button.clicked.connect(self.open_results)
        buttons.addWidget(self.run_button)
        buttons.addWidget(self.cancel_button)
        form.addRow(buttons)
        form.addRow(self.open_button)
        self.progress = QProgressBar()
        self.progress.setFormat("Not running")
        self.progress.setValue(0)
        form.addRow(self.progress)
        self.time_label = QLabel("")
        form.addRow(self.time_label)
        left.addWidget(box)
        left.addStretch(1)
        layout.addWidget(scroll, 2)

        right = QWidget()
        column = QVBoxLayout(right)
        column.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("Show"))
        self.view = QComboBox()
        self.view.currentIndexChanged.connect(self._view_changed)
        row.addWidget(self.view, 1)
        self.graphs = QToolButton()
        self.graphs.setText("Graphs")
        self.graphs.setToolTip("Quantities shown on the map, one heatmap each")
        self.graphs.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.graphs_menu = StayOpenMenu(self.graphs)
        self.graph_actions = {}
        group = None
        for key, quantity in throttle.MAP_QUANTITIES.items():
            if quantity.group != group:
                group = quantity.group
                self.graphs_menu.addSection(group)
            action = self.graphs_menu.addAction(quantity.title)
            action.setCheckable(True)
            action.toggled.connect(lambda on, key=key: self._graph_toggled(key, on))
            self.graph_actions[key] = action
        self.graphs_menu.addSeparator()
        self.graphs_menu.addAction("Default graphs", lambda: self.set_graphs(throttle.DEFAULT_MAP))
        self.graphs.setMenu(self.graphs_menu)
        row.addWidget(self.graphs)
        self.state = QLabel("")
        row.addWidget(self.state, 2)
        column.addLayout(row)
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.map = PlotCanvas(figsize=(8, 5.5))
        splitter.addWidget(self.map)
        self.details = QTabWidget()
        self.table = QTableWidget(0, len(COLUMNS) + 1)
        self.table.setHorizontalHeaderLabels([name for name, _ in COLUMNS] + ["Notes"])
        for index, tip in ((3, "Coolant pressure at the channel inlet"), (5, "Specific impulse at ambient pressure, attached flow"),
                            (8, "Sections on the post-CHF branch"), (9, "Sections where boiling can not carry the heat flux"),
                            (10, "Lowest subcooling of the coolant"), (12, "Lowest ligament life, start-up bound")):
            self.table.horizontalHeaderItem(index).setToolTip(tip)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.details.addTab(self.table, "Schedule")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("monospace", 9))
        self.log.setMaximumBlockCount(5000)
        self.details.addTab(self.log, "Log")
        splitter.addWidget(self.details)
        splitter.setSizes([560, 240])
        column.addWidget(splitter, 1)
        layout.addWidget(right, 4)

        self.started = None
        self.stage = "map"
        self.outdated_map = False
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self._tick)
        saved = str(window.settings.value("throttle_graphs", "") or "")
        self.set_graphs([key for key in saved.split(",") if key in throttle.MAP_QUANTITIES] or throttle.DEFAULT_MAP, save=False)
        self.clear_results()

    # ── inputs ───────────────────────────────────────────────────────────
    def _apply(self, field, parse, name):
        try:
            value = parse(field.text())
        except ValueError as error:
            from . import sounds
            sounds.play("invalid")
            self.window.bindings.refresh()
            reason = str(error) if str(error).startswith(("more than", "the step", "every")) else ""
            self.window.statusBar().showMessage("Could not read the %s%s, the values are unchanged" % (name, " (%s)" % reason if reason else ""), 8000)
            return None
        return value

    def _levels_changed(self):
        def parse(text):
            values = parse_numbers(text)
            if not all(0 < v <= 100 for v in values):
                raise ValueError("every chamber pressure must be above 0 and at most 100 %")
            return [_clean(v / 100) for v in values]

        values = self._apply(self.levels, parse, "chamber pressures")
        if values and values != self.window.design.throttle.pc_fractions:
            self.window.design.throttle.pc_fractions = values
            self.window.design_changed()
        self.window.bindings.refresh()

    def _ofs_changed(self):
        def parse(text):
            values = parse_numbers(text)
            if not all(v > 0 for v in values):
                raise ValueError("every O/F must be above 0")
            return values

        values = self._apply(self.of_values, parse, "O/F values")
        if values is not None and values != self.window.design.throttle.of_ratios:
            self.window.design.throttle.of_ratios = values
            self.window.design_changed()
        self.window.bindings.refresh()

    def _schedule_changed(self):
        values = self._apply(self.own, parse_schedule, "schedule")
        if values is not None and values != self.window.design.throttle.schedule:
            self.window.design.throttle.schedule = values
            self.window.design_changed()
        self.window.bindings.refresh()

    def refresh(self):
        d = self.window.design
        fractions, ofs = throttle.map_axes(d)
        modes = len(throttle.credit_modes(d))
        self.no_film.setEnabled(d.film.total_fraction > 0)
        self.of_values.setPlaceholderText("Automatic: " + format_numbers(ofs))
        self.points_note.setText("%d points: %d chamber pressures x %d O/F values%s" % (len(fractions) * len(ofs) * modes, len(fractions), len(ofs),
                                                                                       " x 2 for the film" if modes == 2 else ""))
        self.folder.setText(self.default_folder())
        self.run_button.setEnabled(d.thermal.boiling and not self.window.throttle.running)
        self.state.setText("The design changed after this run" if self.run_design is not None and d != self.run_design else "")

    def default_folder(self):
        return os.path.join(self.window.thermal_tab.default_folder(), "throttle")

    # ── results ──────────────────────────────────────────────────────────
    def clear_results(self):
        self.map_results = []
        self.schedules = {}
        self.run_design = None
        self.log.clear()
        self.table.setRowCount(0)
        self._fill_views()
        self.draw()

    def _fill_views(self):
        # the map of a film mode can be looked at even if no schedule came out of it
        current = self.view.currentData()
        modes = set(throttle.credit_modes(self.run_design or self.window.design)) | {r.film for r in self.map_results}
        names = set(self.schedules) | {"film" if film else "no_film" for film in modes}
        self.view.blockSignals(True)
        self.view.clear()
        for name in VIEWS:
            if name in names:
                self.view.addItem(VIEWS[name], name)
        self.view.setCurrentIndex(max(self.view.findData(current), 0))
        self.view.blockSignals(False)

    def graphs_shown(self):
        """Keys of throttle.MAP_QUANTITIES shown on the map, in the order of the list"""
        return [key for key, action in self.graph_actions.items() if action.isChecked()]

    def set_graphs(self, keys, save=True):
        self._setting_graphs = True
        for key, action in self.graph_actions.items():
            action.setChecked(key in keys)
        self._setting_graphs = False
        self._graphs_changed(save)

    def _graph_toggled(self, key, on):
        if getattr(self, "_setting_graphs", False):
            return
        if not on and not self.graphs_shown():
            self.graph_actions[key].setChecked(True)          # the map keeps at least one graph
            return
        self._graphs_changed()

    def _graphs_changed(self, save=True):
        shown = self.graphs_shown()
        self.graphs.setText("Graphs (%d)" % len(shown))
        if save:
            self.window.settings.setValue("throttle_graphs", ",".join(shown))
        if hasattr(self, "map_results"):
            self.draw()

    def _view_changed(self, *_):
        self.show_schedule()
        self.draw()

    def _film(self):
        return (self.view.currentData() or "film") in ("film", "design_file_film")

    def draw(self):
        self.outdated_map = False
        fig = self.map.clear()
        design = self.run_design or self.window.design
        results = self.schedules.get(self.view.currentData(), [])
        from . import themes
        throttle.draw_map(fig, self.map_results, design.throttle, self._film(), [(r.pc_fraction, r.of_ratio) for r in results],
                          throttle.map_axes(design), fontsize=7 if len(self.graphs_shown()) <= 4 else 6, theme=themes.plot_theme(),
                          quantities=self.graphs_shown())
        self.map.draw()

    def show_schedule(self):
        results = self.schedules.get(self.view.currentData(), [])
        design = self.run_design or self.window.design
        self.table.setRowCount(len(results))
        for row, r in enumerate(results):
            if r.error:
                cells = ["%.0f" % (r.pc_fraction * 100), "%.2f" % r.of_ratio] + [""] * (len(COLUMNS) - 2) + [r.error.strip().splitlines()[-1]]
            else:
                state = "" if throttle.passes(r, design.throttle) else "Outside the limits. "
                cells = [text(r) for _, text in COLUMNS] + [state + throttle.notes(r)]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if column < len(COLUMNS):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                else:
                    item.setToolTip(text)
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(len(COLUMNS), QHeaderView.ResizeMode.Stretch)

    def show_results(self, map_results, schedules):
        self.map_results = map_results
        self.schedules = schedules
        self._fill_views()
        self.show_schedule()
        self.draw()
        self.refresh()
        self.details.setCurrentWidget(self.table)

    def open_results(self):
        folder = QFileDialog.getExistingDirectory(self, "Folder of a throttle analysis (with design.json and throttle_map.csv)", self.default_folder())
        if not folder:
            return
        if not (os.path.exists(os.path.join(folder, "design.json")) and os.path.exists(os.path.join(folder, "throttle_map.csv"))):
            QMessageBox.warning(self, "Not a throttle analysis", "The folder needs design.json and throttle_map.csv of a throttle analysis.")
            return
        self.run_design = Design.load(os.path.join(folder, "design.json"))
        self.show_results(*throttle.load_results(folder))

    # ── run ──────────────────────────────────────────────────────────────
    def started_run(self, design, folder):
        self.clear_results()
        self.run_design = design
        self.folder.setText(folder)
        self.run_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.details.setCurrentWidget(self.log)
        self.stage = "map"
        self.solved = 0                      # points of the stage that are solved
        self.stage_started = None            # time and share of the stage when its first share was told, for the time left
        self.progress.setMaximum(0)          # busy until the first point is solved
        self.progress.setValue(0)
        self.progress.setFormat("Map: starting")
        self.started = time.time()
        self.clock.start()
        self._tick()

    def finished_run(self, text):
        # the bar says how the run ended: full and 'Finished', or where it stopped with 'Cancelled' or 'Failed'
        if self.progress.maximum() == 0:
            self.progress.setMaximum(1)
        if text == "Finished":
            self.progress.setValue(self.progress.maximum())
        self.progress.setFormat(text)
        self.run_button.setEnabled(self.window.design.thermal.boiling)
        self.cancel_button.setEnabled(False)
        self.clock.stop()
        self.time_label.setText(text + (" after %.0f s" % (time.time() - self.started) if self.started else ""))
        self.started = None
        if self.outdated_map:
            self.draw()

    def _tick(self):
        if self.outdated_map:
            self.draw()                      # at most once per tick, a redraw of the whole map takes a moment
        if self.started is not None:
            now = time.time()
            text = "Running for %.0f s" % (now - self.started)
            part = self.progress.value() / self.progress.maximum() if self.progress.maximum() else 0.0
            if self.stage_started is not None and part > self.stage_started[1] and part < 1:
                t0, part0 = self.stage_started
                left = (now - t0) / (part - part0) * (1 - part)
                text += ", %s done in about %.0f s" % ("map" if self.stage == "map" else "schedules", left)
            elif self.stage == "schedule" and part == 0:
                text += ", solving the schedules on the mesh of the design"
            self.time_label.setText(text)

    def add_progress(self, stage, done, total):
        # start of a stage, and how far its points are. Without this the bar would stand at the full map for the minutes the first
        # point of the schedules takes, as if the run were stuck
        if stage != self.stage:
            self.stage = stage
            self.solved = 0
            self.stage_started = None
        if total <= 0:
            return
        name = "Map" if stage == "map" else "Schedules"
        self.progress.setMaximum(1000)
        self.progress.setValue(int(round(1000 * min(done / total, 1.0))))
        self.progress.setFormat("%s: %d / %d points" % (name, self.solved, total))
        if self.stage_started is None and done > 0:
            self.stage_started = (time.time(), done / total)

    def add_log(self, line):
        self.log.appendPlainText(line)

    def add_point(self, stage, done, total, result):
        if stage != self.stage:
            self.add_progress(stage, 0, total)
        self.solved = done
        # the bar does not go back: the shares of the points in work may have put it further than the points solved
        shown = self.progress.value() / 1000 * total if self.progress.maximum() == 1000 else 0
        self.add_progress(stage, max(done, shown), total)
        self.add_log("%s %d / %d: %.0f %% Pc, O/F %.2f, %s%s" % (stage.capitalize(), done, total, result.pc_fraction * 100, result.of_ratio,
                                                                 "film" if result.film else "no film credit",
                                                                 ", not solved" if result.error else ", wall %.0f K, q/CHF %.2f" % (result.T_wall, result.chf_ratio)))
        if result.error:
            self.add_log(result.error)
        if stage == "map":
            self.map_results.append(result)
            self.outdated_map = True

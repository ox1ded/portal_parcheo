from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QSignalBlocker, Signal, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHeaderView,
    QLayout,
    QLineEdit,
    QDialog,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QWidget,
    QLabel,
    QVBoxLayout,
)
from PySide6.QtCore import QSortFilterProxyModel


def _available_geometry_for_widget(widget):
    screen = None
    try:
        handle = widget.windowHandle()
        if handle and handle.screen():
            screen = handle.screen()
    except Exception:
        screen = None

    if not screen:
        try:
            screen = widget.screen()
        except Exception:
            screen = None

    if not screen:
        screen = QGuiApplication.primaryScreen()

    if screen:
        return screen.availableGeometry()
    return QRect(0, 0, 1366, 768)


def _bounded_size(value, low, high):
    if high <= 0:
        return max(low, value)
    return max(low, min(value, high))


def apply_adaptive_window_geometry(
    window,
    preferred_width=None,
    preferred_height=None,
    min_width=720,
    min_height=460,
    width_ratio=0.98,
    height_ratio=0.96,
):
    if window is None:
        return

    available = _available_geometry_for_widget(window)
    max_width = max(360, int(available.width() * float(width_ratio)))
    max_height = max(280, int(available.height() * float(height_ratio)))
    effective_min_width = max(320, min(int(min_width), max_width))
    effective_min_height = max(240, min(int(min_height), max_height))

    hint = window.sizeHint()
    pref_w = int(preferred_width or hint.width() or 0)
    pref_h = int(preferred_height or hint.height() or 0)
    if pref_w <= 0:
        pref_w = max_width
    if pref_h <= 0:
        pref_h = max_height

    # No "apachurrar" agresivamente: solo limitamos a lo visible en pantalla.
    target_width = min(pref_w, max_width)
    target_height = min(pref_h, max_height)
    target_width = max(effective_min_width, target_width)
    target_height = max(effective_min_height, target_height)

    window.setMinimumSize(effective_min_width, effective_min_height)
    window.resize(target_width, target_height)


def enable_responsive_window(
    window,
    preferred_width=None,
    preferred_height=None,
    min_width=720,
    min_height=460,
    width_ratio=0.98,
    height_ratio=0.96,
):
    if isinstance(window, QDialog):
        try:
            window.setSizeGripEnabled(True)
        except Exception:
            pass

    window.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
    QTimer.singleShot(
        0,
        lambda: apply_adaptive_window_geometry(
            window,
            preferred_width=preferred_width,
            preferred_height=preferred_height,
            min_width=min_width,
            min_height=min_height,
            width_ratio=width_ratio,
            height_ratio=height_ratio,
        ),
    )


def make_window_scrollable(window):
    """
    Envuelve el layout principal del dialogo/ventana en un QScrollArea.
    Si la pantalla es pequena, aparece scroll en lugar de comprimir controles.
    """
    if window is None:
        return
    if window.property("_portal_scroll_wrapped"):
        return

    layout = window.layout()
    if layout is None:
        return

    content = QWidget()
    content.setObjectName("scrollContent")
    content.setLayout(layout)
    content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    scroll = QScrollArea(window)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setWidget(content)

    root = QVBoxLayout(window)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)
    root.addWidget(scroll)

    window.setProperty("_portal_scroll_wrapped", True)


class FlowLayout(QLayout):
    def __init__(self, parent=None, margin=0, spacing=-1):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(margin, margin, margin, margin)
        self.setSpacing(spacing)

    def __del__(self):
        while self.count():
            self.takeAt(0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientations()

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        left, top, right, bottom = self.getContentsMargins()
        size += QSize(left + right, top + bottom)
        return size

    def _do_layout(self, rect, test_only):
        x = rect.x()
        y = rect.y()
        line_height = 0

        for item in self._items:
            widget = item.widget()
            space_x = self.spacing()
            space_y = self.spacing()
            if widget is not None:
                style = widget.style()
                if space_x < 0:
                    space_x = style.layoutSpacing(
                        QSizePolicy.PushButton,
                        QSizePolicy.PushButton,
                        Qt.Horizontal,
                    )
                if space_y < 0:
                    space_y = style.layoutSpacing(
                        QSizePolicy.PushButton,
                        QSizePolicy.PushButton,
                        Qt.Vertical,
                    )

            hint = item.sizeHint()
            next_x = x + hint.width() + space_x
            if next_x - space_x > rect.right() and line_height > 0:
                x = rect.x()
                y += line_height + space_y
                next_x = x + hint.width() + space_x
                line_height = 0

            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))

            x = next_x
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y()


class ColumnFilterProxyModel(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._filters = {}
        self._global_filter = ""
        self.setDynamicSortFilter(True)
        self.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.setSortCaseSensitivity(Qt.CaseInsensitive)

    def set_column_filter(self, column, text):
        normalized = (text or "").strip().casefold()
        if normalized:
            self._filters[column] = normalized
        else:
            self._filters.pop(column, None)
        self.invalidateFilter()

    def clear_filters(self):
        self._filters.clear()
        self.invalidateFilter()

    def set_global_filter(self, text):
        self._global_filter = (text or "").strip().casefold()
        self.invalidateFilter()

    def has_active_filters(self):
        return bool(self._filters or self._global_filter)

    def filterAcceptsRow(self, source_row, source_parent):
        model = self.sourceModel()
        if model is None:
            return True

        if self._global_filter:
            found = False
            for column in range(model.columnCount()):
                index = model.index(source_row, column, source_parent)
                display = model.data(index, Qt.DisplayRole)
                value = "" if display is None else str(display)
                if self._global_filter in value.casefold():
                    found = True
                    break
            if not found:
                return False

        for column, filter_text in self._filters.items():
            index = model.index(source_row, column, source_parent)
            display = model.data(index, Qt.DisplayRole)
            value = "" if display is None else str(display)
            if filter_text not in value.casefold():
                return False
        return True


class FilterHeaderView(QHeaderView):
    filterChanged = Signal(int, str)

    def __init__(self, parent=None, skipped_columns=None):
        super().__init__(Qt.Horizontal, parent)
        self._skipped_columns = set(skipped_columns or [])
        self._editors = {}
        self._editor_height = 28
        self._editor_margin = 4

        self.sectionResized.connect(self._update_positions)
        self.sectionMoved.connect(self._update_positions)
        self.geometriesChanged.connect(self._update_positions)

    def set_skipped_columns(self, columns):
        self._skipped_columns = set(columns or [])
        self.rebuild_editors()

    def rebuild_editors(self):
        for editor in self._editors.values():
            editor.deleteLater()
        self._editors = {}

        model = self.model()
        if model is None:
            self.updateGeometry()
            return

        for column in range(model.columnCount()):
            if column in self._skipped_columns:
                continue

            editor = QLineEdit(self.viewport())
            editor.setClearButtonEnabled(True)
            editor.setPlaceholderText(
                str(model.headerData(column, Qt.Horizontal) or f"Columna {column + 1}")
            )
            editor.setProperty("tableFilter", True)
            editor.installEventFilter(self)
            editor.textChanged.connect(
                lambda text, current_column=column: self.filterChanged.emit(current_column, text)
            )
            self._editors[column] = editor

        self.updateGeometry()
        self._update_positions()

    def clear_filters(self):
        for editor in self._editors.values():
            editor.clear()

    def eventFilter(self, watched, event):
        if watched in self._editors.values() and event.type() in {
            QEvent.MouseButtonPress,
            QEvent.MouseButtonRelease,
            QEvent.MouseButtonDblClick,
        }:
            event.accept()
            return False
        return super().eventFilter(watched, event)

    def sizeHint(self):
        size = super().sizeHint()
        if not self._editors:
            return size
        extra_height = self._editor_height + (self._editor_margin * 2)
        return QSize(size.width(), size.height() + extra_height)

    def updateGeometries(self):
        super().updateGeometries()
        self._update_positions()

    def _update_positions(self, *_args):
        if not self._editors:
            return

        base_height = super().sizeHint().height()
        top = base_height + self._editor_margin

        for column, editor in self._editors.items():
            if self.isSectionHidden(column):
                editor.hide()
                continue

            left = self.sectionViewportPosition(column) + self._editor_margin
            width = self.sectionSize(column) - (self._editor_margin * 2)
            if width <= 24:
                editor.hide()
                continue

            editor.setGeometry(left, top, width, self._editor_height)
            editor.show()


class FilterableTableView(QWidget):
    def __init__(self, parent=None, checkbox_column=None):
        super().__init__(parent)
        self._source_model = None
        self._checkbox_column = checkbox_column
        self._source_model_connections = []
        self._fit_to_proxy_rows = False
        self._fit_max_rows = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        from PySide6.QtWidgets import QTableView

        class ForwardingTableView(QTableView):
            def __init__(self, owner, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self._owner = owner

            def wheelEvent(self, event):
                if self._owner._fit_to_proxy_rows:
                    scroll_area = self._owner._find_parent_scroll_area()
                    if scroll_area:
                        bar = scroll_area.verticalScrollBar()
                        delta = event.angleDelta().y()
                        if delta:
                            steps = delta / 120
                            bar.setValue(bar.value() - int(steps * max(48, bar.singleStep() * 3)))
                            event.accept()
                            return
                super().wheelEvent(event)

        self.view = ForwardingTableView(self)
        self.view.setAlternatingRowColors(True)
        self.view.setSortingEnabled(True)
        self.view.setWordWrap(False)
        self.view.setVerticalScrollMode(QTableView.ScrollPerPixel)
        self.view.setHorizontalScrollMode(QTableView.ScrollPerPixel)
        self.view.setShowGrid(False)
        self.view.verticalHeader().setVisible(False)

        self.proxy = ColumnFilterProxyModel(self)
        self.header = FilterHeaderView(self.view, skipped_columns={checkbox_column} if checkbox_column is not None else set())
        self.header.filterChanged.connect(self.proxy.set_column_filter)
        self.view.setHorizontalHeader(self.header)
        self.view.setModel(self.proxy)
        self.view.horizontalScrollBar().valueChanged.connect(self.header._update_positions)
        self.proxy.modelReset.connect(self._update_fitted_height)
        self.proxy.layoutChanged.connect(self._update_fitted_height)
        self.proxy.rowsInserted.connect(self._update_fitted_height)
        self.proxy.rowsRemoved.connect(self._update_fitted_height)
        self.view.horizontalHeader().sectionResized.connect(self._update_fitted_height)

        layout.addWidget(self.view)

    def __getattr__(self, name):
        return getattr(self.view, name)

    def set_checkbox_column(self, column):
        self._checkbox_column = column
        self.header.set_skipped_columns({column} if column is not None else set())

    def model(self):
        return self.proxy

    def source_model(self):
        return self._source_model

    def setModel(self, model):
        self._disconnect_source_model()
        self._source_model = model
        self.proxy.setSourceModel(model)
        self._connect_source_model(model)
        self.header.rebuild_editors()
        self._update_fitted_height()

    def clear_filters(self):
        self.proxy.clear_filters()
        self.header.clear_filters()

    def active_filter_count(self):
        return len(getattr(self.proxy, "_filters", {}))

    def map_to_source(self, index):
        return self.proxy.mapToSource(index)

    def map_row_to_source(self, proxy_row):
        source_index = self.proxy.mapToSource(self.proxy.index(proxy_row, 0))
        return source_index.row() if source_index.isValid() else -1

    def selected_source_rows(self, column=0):
        if not self.view.selectionModel():
            return []

        rows = []
        seen = set()
        for proxy_index in self.view.selectionModel().selectedRows(column):
            source_index = self.proxy.mapToSource(proxy_index)
            if source_index.isValid() and source_index.row() not in seen:
                seen.add(source_index.row())
                rows.append(source_index.row())
        return rows

    def current_source_row(self):
        index = self.view.currentIndex()
        if not index.isValid():
            return -1
        return self.map_row_to_source(index.row())

    def set_all_checked(self, checked, visible_only=True):
        if self._checkbox_column is None or self._source_model is None:
            return

        state = Qt.Checked if checked else Qt.Unchecked
        blocker = QSignalBlocker(self._source_model)
        try:
            if visible_only:
                rows = [
                    self.map_row_to_source(proxy_row)
                    for proxy_row in range(self.proxy.rowCount())
                ]
            else:
                rows = list(range(self._source_model.rowCount()))

            for row in rows:
                if row < 0:
                    continue
                index = self._source_model.index(row, self._checkbox_column)
                self._source_model.setData(index, state, Qt.CheckStateRole)
        finally:
            del blocker
        self.view.viewport().update()

    def select_all_visible_rows(self):
        self.view.selectAll()

    def clear_row_selection(self):
        self.view.clearSelection()

    def resizeColumnsToContents(self):
        self.view.resizeColumnsToContents()
        self.header._update_positions()
        self._update_fitted_height()

    def setColumnWidth(self, column, width):
        self.view.setColumnWidth(column, width)
        self.header._update_positions()
        self._update_fitted_height()

    def selectionModel(self):
        return self.view.selectionModel()

    def horizontalHeader(self):
        return self.view.horizontalHeader()

    def verticalHeader(self):
        return self.view.verticalHeader()

    def _connect_source_model(self, model):
        if model is None:
            return

        callbacks = [
            model.modelReset,
            model.layoutChanged,
            model.columnsInserted,
            model.columnsRemoved,
            model.headerDataChanged,
        ]
        for signal in callbacks:
            signal.connect(self._refresh_header)
            self._source_model_connections.append((signal, self._refresh_header))

    def _disconnect_source_model(self):
        for signal, callback in self._source_model_connections:
            try:
                signal.disconnect(callback)
            except Exception:
                pass
        self._source_model_connections = []

    def _refresh_header(self, *_args):
        self.header.rebuild_editors()
        self._update_fitted_height()

    def set_scroll_with_parent(self, enabled, max_rows=None):
        self._fit_to_proxy_rows = bool(enabled)
        self._fit_max_rows = max_rows
        if enabled:
            self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        else:
            self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
        self._update_fitted_height()

    def _find_parent_scroll_area(self):
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                return parent
            parent = parent.parentWidget()
        return None

    def _update_fitted_height(self, *_args):
        if not self._fit_to_proxy_rows:
            return

        header_height = self.view.horizontalHeader().height()
        frame_height = self.view.frameWidth() * 2
        row_count = self.proxy.rowCount()
        if self._fit_max_rows is not None:
            row_count = min(row_count, self._fit_max_rows)

        rows_height = 0
        for row in range(row_count):
            rows_height += self.view.rowHeight(row) or self.view.verticalHeader().defaultSectionSize()

        if row_count == 0:
            rows_height = self.view.verticalHeader().defaultSectionSize()

        total_height = header_height + rows_height + frame_height + 6
        self.setFixedHeight(total_height)


def create_card(title="", description=""):
    frame = QFrame()
    frame.setProperty("card", True)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(12)

    if title:
        title_label = QLabel(title)
        title_label.setProperty("cardTitle", True)
        layout.addWidget(title_label)

    if description:
        desc_label = QLabel(description)
        desc_label.setWordWrap(True)
        desc_label.setProperty("cardDescription", True)
        layout.addWidget(desc_label)

    return frame, layout


def wrap_in_scroll_page(widget, title, description=""):
    page = QWidget()
    page.setProperty("pageShell", True)
    root_layout = QVBoxLayout(page)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(0)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    root_layout.addWidget(scroll)

    canvas = QWidget()
    canvas.setProperty("pageCanvas", True)
    canvas_layout = QVBoxLayout(canvas)
    canvas_layout.setContentsMargins(22, 22, 22, 22)
    canvas_layout.setSpacing(18)

    hero = QFrame()
    hero.setProperty("heroCard", True)
    hero_layout = QVBoxLayout(hero)
    hero_layout.setContentsMargins(20, 18, 20, 18)
    hero_layout.setSpacing(6)

    title_label = QLabel(title)
    title_label.setProperty("heroTitle", True)
    hero_layout.addWidget(title_label)

    if description:
        description_label = QLabel(description)
        description_label.setWordWrap(True)
        description_label.setProperty("heroDescription", True)
        hero_layout.addWidget(description_label)

    canvas_layout.addWidget(hero)
    widget.setProperty("pageBody", True)
    canvas_layout.addWidget(widget)
    canvas_layout.addStretch()

    scroll.setWidget(canvas)
    return page

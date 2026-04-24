from datetime import datetime

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QLabel,
    QWidget,
)

from core import database
from ui.ui_components import FilterableTableView, FlowLayout, create_card, enable_responsive_window, make_window_scrollable


class WindowEditor(QDialog):
    def __init__(self, parent=None, record=None):
        super().__init__(parent)
        self.setWindowTitle("Ventana de Mantenimiento")
        enable_responsive_window(
            self,
            preferred_width=420,
            preferred_height=260,
            min_width=380,
            min_height=230,
            width_ratio=0.70,
            height_ratio=0.72,
        )
        self._record = record

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText("Ej. MTTO-2026-04-20-Noche")
        form.addRow("Nombre:", self.txt_name)

        default_start = QDateTime.currentDateTime().addDays(1)
        default_start.setTime(default_start.time().fromString("22:00", "HH:mm"))
        self.dt_start = QDateTimeEdit()
        self.dt_start.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.dt_start.setCalendarPopup(True)
        self.dt_start.setDateTime(default_start)
        form.addRow("Inicio:", self.dt_start)

        default_end = QDateTime.currentDateTime().addDays(2)
        default_end.setTime(default_end.time().fromString("04:00", "HH:mm"))
        self.dt_end = QDateTimeEdit()
        self.dt_end.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.dt_end.setCalendarPopup(True)
        self.dt_end.setDateTime(default_end)
        form.addRow("Fin:", self.dt_end)

        layout.addLayout(form)

        self.lbl_duration = QLabel("")
        layout.addWidget(self.lbl_duration)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.dt_start.dateTimeChanged.connect(self._update_duration)
        self.dt_end.dateTimeChanged.connect(self._update_duration)

        if record:
            self._populate(record)
        self._update_duration()
        make_window_scrollable(self)

    def _populate(self, record):
        self.txt_name.setText(record.get("name") or "")
        start = record.get("start_datetime") or ""
        end = record.get("end_datetime") or ""
        if start:
            try:
                self.dt_start.setDateTime(
                    QDateTime.fromString(start[:16], "yyyy-MM-dd HH:mm")
                )
            except Exception:
                pass
        if end:
            try:
                self.dt_end.setDateTime(
                    QDateTime.fromString(end[:16], "yyyy-MM-dd HH:mm")
                )
            except Exception:
                pass

    def _update_duration(self):
        start = self.dt_start.dateTime().toPython()
        end = self.dt_end.dateTime().toPython()
        delta = end - start
        total_minutes = int(delta.total_seconds() / 60)
        if total_minutes <= 0:
            self.lbl_duration.setText("La fecha de fin debe ser posterior al inicio.")
            return

        hours = total_minutes // 60
        minutes = total_minutes % 60
        self.lbl_duration.setText(f"Duracion: {hours}h {minutes}min")

    def on_accept(self):
        name = self.txt_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Validacion", "El nombre no puede estar vacio.")
            return

        start = self.dt_start.dateTime().toPython()
        end = self.dt_end.dateTime().toPython()
        if end <= start:
            QMessageBox.warning(self, "Validacion", "La fecha de fin debe ser posterior al inicio.")
            return
        self.accept()

    def get_data(self):
        return {
            "name": self.txt_name.text().strip(),
            "start_datetime": self.dt_start.dateTime().toString("yyyy-MM-dd HH:mm:ss"),
            "end_datetime": self.dt_end.dateTime().toString("yyyy-MM-dd HH:mm:ss"),
        }


class MaintenanceDialog(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        intro_card, intro_layout = create_card(
            "Reglas operativas",
            "Define ventanas de mantenimiento con fecha y hora exactas. La tabla ya permite filtrar por columna y seleccionar todas las filas visibles.",
        )
        intro_layout.addWidget(QLabel(
            "Solo se podran aplicar KBs y enviar reinicios durante una ventana activa."
        ))
        layout.addWidget(intro_card)

        action_card, action_layout = create_card(
            "Acciones",
            "Crea, edita o depura el calendario sin perder visibilidad del estado actual.",
        )
        button_row = FlowLayout()
        self.btn_new = QPushButton("Nueva")
        self.btn_edit = QPushButton("Editar")
        self.btn_delete = QPushButton("Eliminar")
        self.btn_refresh = QPushButton("Actualizar")
        button_row.addWidget(self.btn_new)
        button_row.addWidget(self.btn_edit)
        button_row.addWidget(self.btn_delete)
        button_row.addWidget(self.btn_refresh)
        action_layout.addLayout(button_row)
        layout.addWidget(action_card)

        table_card, table_layout = create_card(
            "Ventanas registradas",
            "Filtra por nombre, rango o estado. Si la vista esta filtrada, las acciones masivas trabajan solo sobre lo visible.",
        )
        table_actions = FlowLayout()
        self.btn_select_all_rows = QPushButton("Seleccionar filas visibles")
        self.btn_clear_row_selection = QPushButton("Limpiar seleccion")
        self.btn_clear_filters = QPushButton("Limpiar filtros")
        table_actions.addWidget(self.btn_select_all_rows)
        table_actions.addWidget(self.btn_clear_row_selection)
        table_actions.addWidget(self.btn_clear_filters)
        table_layout.addLayout(table_actions)

        self.table = FilterableTableView()
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        table_layout.addWidget(self.table)
        layout.addWidget(table_card, 1)

        self.model = QStandardItemModel(0, 4)
        self.model.setHorizontalHeaderLabels(["Nombre", "Inicio", "Fin", "Estado"])
        self.table.setModel(self.model)

        self.lbl_now = QLabel("")
        layout.addWidget(self.lbl_now)

        self.btn_new.clicked.connect(self.on_new)
        self.btn_edit.clicked.connect(self.on_edit)
        self.btn_delete.clicked.connect(self.on_delete)
        self.btn_refresh.clicked.connect(self._reload)
        self.btn_select_all_rows.clicked.connect(self.table.select_all_visible_rows)
        self.btn_clear_row_selection.clicked.connect(self.table.clear_row_selection)
        self.btn_clear_filters.clicked.connect(self.table.clear_filters)

        self._reload()

    def _status_label(self, start_str, end_str):
        now = datetime.now()
        try:
            start = datetime.fromisoformat(start_str)
            end = datetime.fromisoformat(end_str)
        except Exception:
            return "?"

        if now < start:
            delta = start - now
            hours = int(delta.total_seconds() // 3600)
            minutes = int((delta.total_seconds() % 3600) // 60)
            return f"Proxima (en {hours}h {minutes}min)"

        if start <= now <= end:
            delta = end - now
            hours = int(delta.total_seconds() // 3600)
            minutes = int((delta.total_seconds() % 3600) // 60)
            return f"ACTIVA (cierra en {hours}h {minutes}min)"

        return "Expirada"

    def _reload(self):
        self.model.removeRows(0, self.model.rowCount())
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.lbl_now.setText(f"Hora actual del sistema: {now_str}")

        rows = database.fetch_all(
            "SELECT * FROM maintenance_windows ORDER BY start_datetime DESC"
        )
        for record in rows:
            start = record.get("start_datetime") or ""
            end = record.get("end_datetime") or ""
            status = self._status_label(start, end)
            items = [
                QStandardItem(record.get("name") or ""),
                QStandardItem(start),
                QStandardItem(end),
                QStandardItem(status),
            ]
            for item in items:
                item.setEditable(False)
            items[0].setData(record["id"], Qt.UserRole)
            self.model.appendRow(items)

        self.table.resizeColumnsToContents()

    def _selected_id(self):
        selected = self.table.selectionModel().selectedRows()
        if not selected:
            return None

        source_row = self.table.map_row_to_source(selected[0].row())
        if source_row < 0:
            return None
        return self.model.item(source_row, 0).data(Qt.UserRole)

    def on_new(self):
        dlg = WindowEditor(self)
        if dlg.exec() != QDialog.Accepted:
            return

        data = dlg.get_data()
        database.execute(
            "INSERT INTO maintenance_windows (name, start_datetime, end_datetime) "
            "VALUES (?, ?, ?)",
            [data["name"], data["start_datetime"], data["end_datetime"]],
        )
        self._reload()

    def on_edit(self):
        maintenance_id = self._selected_id()
        if maintenance_id is None:
            QMessageBox.warning(self, "Editar", "Selecciona una ventana primero.")
            return

        record = database.fetch_one(
            "SELECT * FROM maintenance_windows WHERE id=?",
            [maintenance_id],
        )
        if not record:
            return

        dlg = WindowEditor(self, record=record)
        if dlg.exec() != QDialog.Accepted:
            return

        data = dlg.get_data()
        database.execute(
            "UPDATE maintenance_windows SET name=?, start_datetime=?, end_datetime=? WHERE id=?",
            [data["name"], data["start_datetime"], data["end_datetime"], maintenance_id],
        )
        self._reload()

    def on_delete(self):
        maintenance_id = self._selected_id()
        if maintenance_id is None:
            QMessageBox.warning(self, "Eliminar", "Selecciona una ventana primero.")
            return

        reply = QMessageBox.question(
            self,
            "Confirmar",
            "Eliminar esta ventana?\nLos servidores asignados quedaran sin ventana de mantenimiento.",
        )
        if reply != QMessageBox.Yes:
            return

        database.execute(
            "UPDATE servers SET maintenance_window_id=NULL WHERE maintenance_window_id=?",
            [maintenance_id],
        )
        database.execute("DELETE FROM maintenance_windows WHERE id=?", [maintenance_id])
        self._reload()

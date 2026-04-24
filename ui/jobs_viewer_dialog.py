from datetime import datetime

from PySide6.QtCore import Qt, QTimer, QItemSelectionModel
from PySide6.QtGui import QColor, QBrush, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QTableView,
    QTextEdit, QVBoxLayout, QWidget
)

from core import database
from core import server_ops
from ui.ui_components import FilterableTableView, FlowLayout, create_card, enable_responsive_window, make_window_scrollable


STATUS_COLORS = {
    "pendiente": QColor(255, 243, 205),
    "running": QColor(204, 229, 255),
    "completed": QColor(198, 239, 206),
    "failed": QColor(255, 199, 206),
    "cancelled": QColor(234, 234, 234),
}

_J_ID = 0
_J_SERVER = 1
_J_ACTION = 2
_J_METHOD = 3
_J_SCHEDULED = 4
_J_STATUS = 5
_J_PROGRESS = 6
_J_DETAIL = 7
_J_CREATED = 8


class JobDetailDialog(QDialog):
    def __init__(self, parent, job_id):
        super().__init__(parent)
        self.setWindowTitle(f"Detalle del Job #{job_id}")
        enable_responsive_window(
            self,
            preferred_width=880,
            preferred_height=560,
            min_width=620,
            min_height=380,
            width_ratio=0.92,
            height_ratio=0.88,
        )

        layout = QVBoxLayout(self)
        job = database.fetch_one(
            "SELECT j.*, s.name AS server_name FROM jobs j "
            "LEFT JOIN servers s ON j.server_id = s.id WHERE j.id=?",
            [job_id],
        )
        header = (
            f"Servidor: {job.get('server_name') if job else '-'}\n"
            f"Accion:   {job.get('action_type') if job else '-'}\n"
            f"Metodo:   {server_ops.method_label(job.get('executor_method')) if job and job.get('executor_method') else '-'}\n"
            f"Batch ID: {job.get('batch_id') if job and job.get('batch_id') else '-'}\n"
            f"Run ID:   {job.get('external_run_id') if job and job.get('external_run_id') else '-'}\n"
            f"Programado: {job.get('scheduled_time') if job else '-'}\n"
            f"Estado:   {job.get('status') if job else '-'}\n"
            f"Progreso: {float(job.get('progress_pct') or 0):.0f}%\n"
            f"Detalle:  {job.get('status_detail') if job else '-'}\n"
            f"Inicio:   {job.get('started_at') if job else '-'}\n"
            f"Heartbeat:{job.get('heartbeat_at') if job else '-'}\n"
            f"Fin:      {job.get('finished_at') if job else '-'}\n"
            f"Parametros: {job.get('parameters') if job else '-'}\n"
        )
        layout.addWidget(QLabel(header))

        layout.addWidget(QLabel("Logs asociados:"))
        self.txt_logs = QTextEdit()
        self.txt_logs.setReadOnly(True)
        layout.addWidget(self.txt_logs)

        logs = database.fetch_all(
            "SELECT timestamp, action, outcome, details FROM logs WHERE job_id=? ORDER BY timestamp ASC",
            [job_id],
        )
        if logs:
            blocks = []
            for row in logs:
                blocks.append(
                    f"[{row.get('timestamp')}] {row.get('action')} -> {row.get('outcome')}\n"
                    f"{row.get('details') or ''}\n"
                    + ("-" * 70)
                )
            self.txt_logs.setPlainText("\n".join(blocks))
        else:
            self.txt_logs.setPlainText("(Sin logs registrados para este job.)")

        btn_close = QPushButton("Cerrar")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close)
        make_window_scrollable(self)


class JobsViewerDialog(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        controls_card, controls_layout = create_card(
            "Operacion de jobs",
            "Filtra por estado, selecciona todas las filas visibles o limpia filtros. El autorefresco preserva la seleccion activa.",
        )
        top_row = FlowLayout()
        top_row.addWidget(QLabel("Filtro estado:"))
        self.cmb_status = QComboBox()
        self.cmb_status.setMinimumWidth(160)
        self.cmb_status.addItems(["(todos)", "pendiente", "running", "completed", "failed", "cancelled"])
        top_row.addWidget(self.cmb_status)

        self.btn_detail = QPushButton("Ver detalle")
        self.btn_cancel_job = QPushButton("Cancelar job pendiente")
        self.btn_run_now = QPushButton("Ejecutar ahora")
        self.btn_refresh = QPushButton("Refrescar")
        top_row.addWidget(self.btn_detail)
        top_row.addWidget(self.btn_cancel_job)
        top_row.addWidget(self.btn_run_now)
        top_row.addWidget(self.btn_refresh)
        controls_layout.addLayout(top_row)
        layout.addWidget(controls_card)

        table_card, table_layout = create_card(
            "Cola y ejecuciones",
            "Cada columna puede filtrarse de forma independiente para ubicar rapido un servidor, metodo o detalle.",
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

        self.model = QStandardItemModel(0, 9)
        self.model.setHorizontalHeaderLabels(
            ["ID", "Servidor", "Accion", "Metodo", "Programado", "Estado", "Progreso", "Detalle", "Creado"]
        )
        self.table.setModel(self.model)

        self.lbl_status = QLabel("")
        layout.addWidget(self.lbl_status)

        self.cmb_status.currentTextChanged.connect(self._reload)
        self.btn_detail.clicked.connect(self.on_detail)
        self.btn_cancel_job.clicked.connect(self.on_cancel_job)
        self.btn_run_now.clicked.connect(self.on_run_now)
        self.btn_refresh.clicked.connect(self._reload)
        self.btn_select_all_rows.clicked.connect(self.table.select_all_visible_rows)
        self.btn_clear_row_selection.clicked.connect(self.table.clear_row_selection)
        self.btn_clear_filters.clicked.connect(self.table.clear_filters)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._reload)
        self._timer.start(5_000)

        self._reload()

    def _save_selection(self):
        """Devuelve el conjunto de job_ids actualmente seleccionados."""
        selected_ids = set()
        for proxy_index in self.table.selectionModel().selectedRows():
            source_row = self.table.map_row_to_source(proxy_index.row())
            if source_row >= 0:
                item = self.model.item(source_row, _J_ID)
                if item:
                    selected_ids.add(item.data(Qt.UserRole))
        return selected_ids

    def _restore_selection(self, selected_ids):
        """Vuelve a seleccionar las filas cuyos job_ids esten en selected_ids."""
        if not selected_ids:
            return
        sel_model = self.table.selectionModel()
        proxy = self.table.proxy
        sel_model.clearSelection()
        for source_row in range(self.model.rowCount()):
            item = self.model.item(source_row, _J_ID)
            if item and item.data(Qt.UserRole) in selected_ids:
                proxy_index = proxy.mapFromSource(self.model.index(source_row, 0))
                if proxy_index.isValid():
                    sel_model.select(
                        proxy_index,
                        QItemSelectionModel.Select | QItemSelectionModel.Rows,
                    )

    def _reload(self):
        selected_ids = self._save_selection()

        filt = self.cmb_status.currentText()
        where = ""
        params = []
        if filt and filt != "(todos)":
            where = "WHERE j.status = ?"
            params = [filt]

        query = (
            "SELECT j.id, j.action_type, j.executor_method, j.scheduled_time, j.status, "
            "j.progress_pct, j.status_detail, j.created_at, s.name AS server_name "
            "FROM jobs j LEFT JOIN servers s ON j.server_id = s.id "
            f"{where} ORDER BY j.scheduled_time DESC, j.id DESC"
        )
        rows = database.fetch_all(query, params)

        self.model.removeRows(0, self.model.rowCount())
        for row in rows:
            progress_pct = float(row.get("progress_pct") or 0)
            items = [
                QStandardItem(str(row.get("id"))),
                QStandardItem(row.get("server_name") or ""),
                QStandardItem(row.get("action_type") or ""),
                QStandardItem(server_ops.method_label(row.get("executor_method")) if row.get("executor_method") else ""),
                QStandardItem(str(row.get("scheduled_time") or "")),
                QStandardItem(row.get("status") or ""),
                QStandardItem(f"{progress_pct:.0f}%"),
                QStandardItem(row.get("status_detail") or ""),
                QStandardItem(str(row.get("created_at") or "")),
            ]
            color = STATUS_COLORS.get(row.get("status"))
            for item in items:
                item.setEditable(False)
                if color:
                    item.setBackground(QBrush(color))
            items[_J_ID].setData(row["id"], Qt.UserRole)
            self.model.appendRow(items)

        self.table.resizeColumnsToContents()
        self.lbl_status.setText(f"{len(rows)} job(s) mostrados. Autorefresco 5s.")

        self._restore_selection(selected_ids)

    def _selected_job(self):
        selected = self.table.selectionModel().selectedRows()
        if not selected:
            return None, None
        row = self.table.map_row_to_source(selected[0].row())
        if row < 0:
            return None, None
        job_id = self.model.item(row, _J_ID).data(Qt.UserRole)
        status = self.model.item(row, _J_STATUS).text()
        return job_id, status

    def on_detail(self):
        job_id, _ = self._selected_job()
        if job_id is None:
            QMessageBox.warning(self, "Detalle", "Selecciona un job primero.")
            return
        dlg = JobDetailDialog(self, job_id)
        dlg.exec()

    def on_cancel_job(self):
        job_id, status = self._selected_job()
        if job_id is None:
            QMessageBox.warning(self, "Cancelar", "Selecciona un job primero.")
            return
        if status != "pendiente":
            QMessageBox.warning(self, "Cancelar", "Solo se pueden cancelar jobs en estado 'pendiente'.")
            return
        reply = QMessageBox.question(self, "Confirmar", f"Cancelar el job #{job_id}?")
        if reply != QMessageBox.Yes:
            return
        database.execute(
            "UPDATE jobs SET status='cancelled', finished_at=?, status_detail=? WHERE id=?",
            [_timestamp_now(), "Cancelado manualmente desde el visor.", job_id],
        )
        database.execute(
            "INSERT INTO logs (job_id, action, outcome, details) VALUES (?, ?, ?, ?)",
            [job_id, "cancel", "cancelled", "Cancelado manualmente desde el visor."],
        )
        self._reload()

    def on_run_now(self):
        job_id, status = self._selected_job()
        if job_id is None:
            QMessageBox.warning(self, "Ejecutar", "Selecciona un job primero.")
            return
        if status != "pendiente":
            QMessageBox.warning(self, "Ejecutar", "Solo 'pendiente' puede adelantarse.")
            return
        now = _timestamp_now()
        database.execute("UPDATE jobs SET scheduled_time=?, status_detail=? WHERE id=?", [now, "Adelantado manualmente.", job_id])
        QMessageBox.information(
            self,
            "Ejecutar",
            "El job se ejecutara en la siguiente pasada del scheduler (<=1s).",
        )
        self._reload()

    def closeEvent(self, event):
        try:
            self._timer.stop()
        except Exception:
            pass
        super().closeEvent(event)


def _timestamp_now():
    return datetime.now().isoformat(sep=" ", timespec="seconds")

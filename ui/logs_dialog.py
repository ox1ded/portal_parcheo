import csv

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QFileDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from core import database
from ui.ui_components import FilterableTableView, FlowLayout, create_card


class LogsDialog(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        controls_card, controls_layout = create_card(
            "Busqueda y exportacion",
            "Combina una busqueda global con filtros por columna para encontrar eventos puntuales mucho mas rapido.",
        )
        top_row = FlowLayout()
        self.txt_filter = QLineEdit()
        self.txt_filter.setMinimumWidth(320)
        self.txt_filter.setPlaceholderText("Buscar en todos los campos...")
        self.btn_refresh = QPushButton("Actualizar")
        self.btn_export = QPushButton("Exportar a CSV")
        top_row.addWidget(self.txt_filter)
        top_row.addWidget(self.btn_refresh)
        top_row.addWidget(self.btn_export)
        controls_layout.addLayout(top_row)
        layout.addWidget(controls_card)

        table_card, table_layout = create_card(
            "Eventos",
            "Cada columna del historial tiene filtro propio. Los botones de abajo trabajan sobre las filas visibles.",
        )
        table_actions = FlowLayout()
        self.btn_select_all_rows = QPushButton("Seleccionar filas visibles")
        self.btn_clear_row_selection = QPushButton("Limpiar seleccion")
        self.btn_clear_filters = QPushButton("Limpiar filtros")
        table_actions.addWidget(self.btn_select_all_rows)
        table_actions.addWidget(self.btn_clear_row_selection)
        table_actions.addWidget(self.btn_clear_filters)
        table_layout.addLayout(table_actions)

        self.model = QStandardItemModel(0, 5)
        self.model.setHorizontalHeaderLabels(["Timestamp", "Servidor", "Accion", "Resultado", "Detalles"])

        self.table = FilterableTableView()
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setModel(self.model)
        table_layout.addWidget(self.table)
        layout.addWidget(table_card, 1)

        self.btn_refresh.clicked.connect(self.reload_logs)
        self.btn_export.clicked.connect(self.export_csv)
        self.btn_select_all_rows.clicked.connect(self.table.select_all_visible_rows)
        self.btn_clear_row_selection.clicked.connect(self.table.clear_row_selection)
        self.btn_clear_filters.clicked.connect(self.on_clear_filters)
        self.txt_filter.textChanged.connect(self.table.proxy.set_global_filter)

        self.reload_logs()

    def reload_logs(self):
        self.model.removeRows(0, self.model.rowCount())
        query = """
            SELECT l.timestamp, s.name AS server_name, l.action, l.outcome, l.details
            FROM logs l
            LEFT JOIN jobs j ON l.job_id = j.id
            LEFT JOIN servers s ON j.server_id = s.id
            ORDER BY l.timestamp DESC
        """
        for row in database.fetch_all(query):
            items = [
                QStandardItem(str(row.get("timestamp") or "")),
                QStandardItem(str(row.get("server_name") or "")),
                QStandardItem(str(row.get("action") or "")),
                QStandardItem(str(row.get("outcome") or "")),
                QStandardItem(str(row.get("details") or "")),
            ]
            for item in items:
                item.setEditable(False)
            self.model.appendRow(items)

        self.table.resizeColumnsToContents()

    def on_clear_filters(self):
        self.txt_filter.clear()
        self.table.clear_filters()

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Guardar CSV", "logs.csv", "CSV (*.csv)")
        if not path:
            return

        try:
            proxy = self.table.model()
            with open(path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                headers = [
                    self.model.headerData(column, Qt.Horizontal)
                    for column in range(self.model.columnCount())
                ]
                writer.writerow(headers)

                for row in range(proxy.rowCount()):
                    values = []
                    for column in range(proxy.columnCount()):
                        index = proxy.index(row, column)
                        values.append(proxy.data(index) or "")
                    writer.writerow(values)

            QMessageBox.information(self, "Exportar", f"Logs exportados a: {path}")
        except Exception as exc:
            QMessageBox.critical(self, "Exportar", f"Error al exportar: {exc}")

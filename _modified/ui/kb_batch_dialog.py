from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTableView,
    QTextEdit,
    QVBoxLayout,
)

from core import database
from models.kb_batch import KBBatch
from ui.kb_repository_dialog import KBRepositoryDialog
from ui.ui_components import FilterableTableView, FlowLayout, enable_responsive_window, make_window_scrollable


_C_CHECK = 0
_C_NAME = 1
_C_IP = 2
_C_DOMAIN = 3
_C_TYPE = 4
_C_OS = 5
_C_SNAPSHOT = 6
_C_SNAPSHOT_DT = 7
_C_MTTO = 8


class KBBatchDialog(QDialog):
    def __init__(self, parent=None, batch=None):
        super().__init__(parent)
        self._batch = batch
        self._selected_kbs = list(batch.items if batch else [])
        self._reloading = False

        self.setWindowTitle("Editar lote KB" if batch else "Nuevo lote KB")
        enable_responsive_window(
            self,
            preferred_width=1080,
            preferred_height=740,
            min_width=820,
            min_height=560,
            width_ratio=0.95,
            height_ratio=0.92,
        )

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        form = QFormLayout()
        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText("Ej. Lote Abril 2026 - Wave 1")
        self.txt_desc = QTextEdit()
        self.txt_desc.setMaximumHeight(70)
        self.txt_desc.setPlaceholderText("Descripcion opcional del lote.")
        form.addRow("Nombre:", self.txt_name)
        form.addRow("Descripcion:", self.txt_desc)
        layout.addLayout(form)

        server_group = QGroupBox("Servidores del lote")
        server_layout = QVBoxLayout(server_group)
        server_layout.addWidget(QLabel(
            "Filtra por nombre, dominio, tipo, SO, snapshot o MTTO. Marca con checkbox o haciendo clic en la fila."
        ))
        server_buttons = FlowLayout()
        self.btn_select_all_servers = QPushButton("Marcar visibles")
        self.btn_clear_all_servers = QPushButton("Desmarcar visibles")
        self.btn_clear_server_filters = QPushButton("Limpiar filtros")
        server_buttons.addWidget(self.btn_select_all_servers)
        server_buttons.addWidget(self.btn_clear_all_servers)
        server_buttons.addWidget(self.btn_clear_server_filters)
        server_layout.addLayout(server_buttons)

        self.server_table = FilterableTableView(checkbox_column=_C_CHECK)
        self.server_table.setSelectionBehavior(QTableView.SelectRows)
        self.server_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.server_model = QStandardItemModel(0, 9)
        self.server_model.setHorizontalHeaderLabels([
            "Sel", "Servidor", "IP", "Dominio", "Tipo", "SO",
            "Ultimo snapshot", "Fecha snapshot", "MTTO",
        ])
        self.server_table.setModel(self.server_model)
        server_layout.addWidget(self.server_table)
        layout.addWidget(server_group, 3)

        kb_group = QGroupBox("KBs del lote")
        kb_layout = QVBoxLayout(kb_group)
        kb_buttons = FlowLayout()
        self.btn_pick_kbs = QPushButton("Elegir KBs desde el repositorio...")
        kb_buttons.addWidget(self.btn_pick_kbs)
        kb_layout.addLayout(kb_buttons)
        self.lst_kbs = QListWidget()
        kb_layout.addWidget(self.lst_kbs)
        layout.addWidget(kb_group, 2)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        layout.addWidget(buttons)

        self.btn_pick_kbs.clicked.connect(self.on_pick_kbs)
        self.btn_select_all_servers.clicked.connect(lambda: self.server_table.set_all_checked(True))
        self.btn_clear_all_servers.clicked.connect(lambda: self.server_table.set_all_checked(False))
        self.btn_clear_server_filters.clicked.connect(self.server_table.clear_filters)
        self.server_table.clicked.connect(self._on_server_table_clicked)
        buttons.accepted.connect(self.on_accept)
        buttons.rejected.connect(self.reject)

        self._load_servers()
        self._load_existing()
        self._refresh_kbs()
        make_window_scrollable(self)

    def _load_servers(self):
        selected_ids = set(self._batch.server_ids if self._batch else [])
        self._reloading = True
        self.server_model.removeRows(0, self.server_model.rowCount())

        rows = database.fetch_all(
            "SELECT s.*, mw.name AS mtto_name "
            "FROM servers s "
            "LEFT JOIN maintenance_windows mw ON s.maintenance_window_id = mw.id "
            "ORDER BY s.name"
        )

        for row in rows:
            is_virtual = bool(row.get("is_virtual"))
            kind = "Virtual" if is_virtual else (
                "Fisico" if (row.get("manufacturer") or row.get("model")) else "Desconocido"
            )
            os_info = row.get("os_version") or row.get("os_full") or ""
            snapshot_name = row.get("last_snapshot_name") or ""
            snapshot_dt = row.get("last_snapshot_created") or ""
            mtto_name = row.get("mtto_name") or ""

            check_item = QStandardItem("")
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check_item.setCheckState(Qt.Checked if row["id"] in selected_ids else Qt.Unchecked)

            items = [
                check_item,
                QStandardItem(row.get("name") or ""),
                QStandardItem(row.get("ip") or ""),
                QStandardItem(row.get("domain") or ""),
                QStandardItem(kind),
                QStandardItem(os_info),
                QStandardItem(snapshot_name),
                QStandardItem(snapshot_dt),
                QStandardItem(mtto_name),
            ]
            for item in items[1:]:
                item.setEditable(False)
            items[_C_NAME].setData(row["id"], Qt.UserRole)
            self.server_model.appendRow(items)

        self._reloading = False
        self.server_table.resizeColumnsToContents()
        self.server_table.setColumnWidth(_C_CHECK, 32)

    def _load_existing(self):
        if not self._batch:
            return
        self.txt_name.setText(self._batch.name)
        self.txt_desc.setPlainText(self._batch.description or "")

    def _refresh_kbs(self):
        self.lst_kbs.clear()
        for kb in sorted(self._selected_kbs, key=lambda row: (row.get("order", 1), row.get("kb_number", ""))):
            self.lst_kbs.addItem(
                f"#{kb.get('order', 1)} {kb.get('kb_number') or ''} "
                f"({kb.get('os_version') or '?'}) - {kb.get('file_path') or ''}"
            )

    def _on_server_table_clicked(self, index):
        source_index = self.server_table.map_to_source(index)
        if not source_index.isValid() or source_index.column() == _C_CHECK or self._reloading:
            return
        row = source_index.row()
        item = self.server_model.item(row, _C_CHECK)
        if not item:
            return
        new_state = Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked
        self._reloading = True
        item.setCheckState(new_state)
        self._reloading = False

    def _selected_server_ids(self):
        server_ids = []
        for row in range(self.server_model.rowCount()):
            check_item = self.server_model.item(row, _C_CHECK)
            name_item = self.server_model.item(row, _C_NAME)
            if check_item and check_item.checkState() == Qt.Checked and name_item:
                server_id = name_item.data(Qt.UserRole)
                if server_id is not None:
                    server_ids.append(server_id)
        return server_ids

    def on_pick_kbs(self):
        dlg = KBRepositoryDialog(self, picker_mode=True)
        if dlg.exec() != QDialog.Accepted:
            return
        self._selected_kbs = list(dlg.selected_for_job)
        self._refresh_kbs()

    def on_accept(self):
        name = self.txt_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Lote KB", "El nombre del lote es obligatorio.")
            return

        server_ids = self._selected_server_ids()
        if not server_ids:
            QMessageBox.warning(self, "Lote KB", "Selecciona al menos un servidor para el lote.")
            return

        if not self._selected_kbs:
            QMessageBox.warning(self, "Lote KB", "Selecciona al menos un KB para el lote.")
            return

        batch = KBBatch(
            id=self._batch.id if self._batch else None,
            name=name,
            description=self.txt_desc.toPlainText().strip(),
            items=self._selected_kbs,
            server_ids=server_ids,
        )
        batch.save()
        self._batch = batch
        self.accept()

    @property
    def saved_batch(self):
        return self._batch

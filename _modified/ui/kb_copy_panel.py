from concurrent.futures import ThreadPoolExecutor, as_completed

from PySide6.QtCore import Qt, QThread, QTimer, QItemSelectionModel, Signal
from PySide6.QtGui import QColor, QBrush, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QTableView, QVBoxLayout, QWidget
)

from core import database
from core import kb_stage
from core import server_ops
from models.kb_batch import KBBatch
from models.server import Server
from ui.job_scheduler_dialog import JobSchedulerDialog
from ui.kb_batch_dialog import KBBatchDialog
from ui.ui_components import FilterableTableView, FlowLayout, create_card


_S_SERVER = 0
_S_IP = 1
_S_DOMAIN = 2
_S_TYPE = 3
_S_OS = 4
_S_KB = 5
_S_FILE = 6
_S_STATE = 7
_S_PROGRESS = 8
_S_METHOD = 9
_S_COPIED = 10
_S_VERIFIED = 11
_S_PATH = 12

_F_CHECK = 0
_F_FILE = 1
_F_KB = 2
_F_SIZE = 3
_F_MODIFIED = 4
_F_PATH = 5


def _state_color(state):
    state = (state or "").lower()
    if state in {"verified", "already_present"}:
        return QColor(198, 239, 206)
    if state in {"copying", "verifying"}:
        return QColor(204, 229, 255)
    if state in {"pending", "missing"}:
        return QColor(255, 243, 205)
    if state in {"failed", "timeout"}:
        return QColor(255, 199, 206)
    return None


def _state_label(copy_row, inventory):
    if copy_row:
        verification_state = (copy_row.get("verification_state") or "").lower()
        status = (copy_row.get("status") or "").lower()
        if verification_state == "verified":
            return "Verificado"
        if verification_state == "verifying":
            return "Verificando"
        if verification_state == "copying" or status == "copying":
            return "Copiando"
        if verification_state in {"failed", "timeout"} or status == "failed":
            return "Fallo"
        if verification_state == "missing":
            return "Falta"
        if status == "already_present":
            return "Ya estaba"
    if inventory and inventory.get("present"):
        return "Disponible local"
    return "Pendiente"


class _FolderVerifyWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, bool, str)
    all_done = Signal()

    def __init__(self, server_ids, batch_id, batch_items, method=server_ops.METHOD_POWERCLI):
        super().__init__()
        self._ids = server_ids
        self._batch_id = batch_id
        self._batch_items = batch_items
        self._method = method
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        total = len(self._ids)
        if total <= 0:
            self.all_done.emit()
            return

        max_workers = min(8, total)
        self.progress.emit(0, total, f"Iniciando verificacion en paralelo ({max_workers} hilo(s))...")

        def _verify_one(server_id):
            server = database.fetch_one("SELECT * FROM servers WHERE id=?", [server_id])
            if not server:
                return server_id, False, "Servidor no encontrado.", str(server_id)
            ok, msg = kb_stage.reconcile_batch_status(
                server,
                self._batch_id,
                self._batch_items,
                method=self._method,
            )
            return server_id, ok, msg, server.get("name") or str(server_id)

        completed = 0
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {executor.submit(_verify_one, server_id): server_id for server_id in self._ids}
            for future in as_completed(future_map):
                if self._cancel:
                    break
                server_id, ok, msg, server_name = future.result()
                completed += 1
                self.progress.emit(completed, total, f"Verificado {server_name}.")
                self.one_done.emit(server_id, ok, msg)
        self.all_done.emit()


class _DeleteFileWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, str, bool, str)
    all_done = Signal()

    def __init__(self, server_id, remote_paths, method=server_ops.METHOD_POWERCLI):
        super().__init__()
        self._server_id = server_id
        self._paths = remote_paths
        self._method = method

    def run(self):
        server = database.fetch_one("SELECT * FROM servers WHERE id=?", [self._server_id])
        if not server:
            self.all_done.emit()
            return

        total = len(self._paths)
        if total <= 0:
            self.all_done.emit()
            return

        max_workers = min(4, total)
        self.progress.emit(0, total, f"Iniciando borrado en paralelo ({max_workers} hilo(s))...")

        def _delete_one(remote_path):
            ok, msg = kb_stage.delete_remote_kb_file(server, remote_path, method=self._method)
            return remote_path, ok, msg

        completed = 0
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {executor.submit(_delete_one, remote_path): remote_path for remote_path in self._paths}
            for future in as_completed(future_map):
                remote_path, ok, msg = future.result()
                completed += 1
                self.progress.emit(completed, total, f"Borrado {remote_path}.")
                self.one_done.emit(self._server_id, remote_path, ok, msg)
        self.all_done.emit()


class KBCopyPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._server_files_cache = {}
        self._initial_load_done = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        batch_card, batch_layout = create_card("Lotes KB")
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Lote KB:"))
        self.cmb_batch = QComboBox()
        self.cmb_batch.setMinimumWidth(380)
        self.btn_new_batch = QPushButton("Nuevo lote")
        self.btn_edit_batch = QPushButton("Editar lote")
        self.btn_delete_batch = QPushButton("Borrar lote")
        self.btn_refresh = QPushButton("Recargar lotes")
        top_row.addWidget(self.cmb_batch)
        top_row.addWidget(self.btn_new_batch)
        top_row.addWidget(self.btn_edit_batch)
        top_row.addWidget(self.btn_delete_batch)
        top_row.addWidget(self.btn_refresh)
        top_row.addStretch()
        batch_layout.addLayout(top_row)
        info_row = QHBoxLayout()
        self.lbl_folder = QLabel(f"Carpeta local remota: {kb_stage.REMOTE_KB_DIR}")
        self.lbl_folder.setStyleSheet("color: #57606a;")
        info_row.addWidget(self.lbl_folder)
        info_row.addStretch()
        batch_layout.addLayout(info_row)
        layout.addWidget(batch_card)

        actions_card, actions_layout = create_card("Acciones del lote")
        btn_row = FlowLayout()
        self.btn_schedule_copy_powercli = QPushButton("Programar copiado PowerCLI...")
        self.btn_use_for_patching = QPushButton("Usar este lote para parcheo...")
        btn_row.addWidget(self.btn_schedule_copy_powercli)
        btn_row.addWidget(self.btn_use_for_patching)
        actions_layout.addLayout(btn_row)

        btn_row_2 = FlowLayout()
        self.btn_verify_powercli = QPushButton("Verificar lote PowerCLI")
        self.btn_delete_powercli = QPushButton("Borrar local PowerCLI")
        btn_row_2.addWidget(self.btn_verify_powercli)
        btn_row_2.addWidget(self.btn_delete_powercli)
        actions_layout.addLayout(btn_row_2)
        layout.addWidget(actions_card)

        status_card, status_layout = create_card("Estado por servidor")
        status_actions = FlowLayout()
        self.btn_status_clear_filters = QPushButton("Limpiar filtros")
        status_actions.addWidget(self.btn_status_clear_filters)
        status_layout.addLayout(status_actions)

        self.status_table = FilterableTableView()
        self.status_table.setSelectionBehavior(QTableView.SelectRows)
        self.status_table.setSelectionMode(QTableView.SingleSelection)
        self.status_model = QStandardItemModel(0, 13)
        self.status_model.setHorizontalHeaderLabels([
            "Servidor", "IP", "Dominio", "Tipo", "SO", "KB", "Archivo",
            "Estado", "Progreso", "Metodo", "Copiado en", "Verificado en", "Ruta local",
        ])
        self.status_table.setModel(self.status_model)
        status_layout.addWidget(self.status_table)
        layout.addWidget(status_card, 3)

        self.lbl_files = QLabel("Archivos en carpeta local del servidor seleccionado:")
        layout.addWidget(self.lbl_files)

        files_card, files_layout = create_card("Archivos locales del servidor")
        files_actions = FlowLayout()
        self.btn_files_mark_all = QPushButton("Marcar visibles")
        self.btn_files_unmark_all = QPushButton("Desmarcar visibles")
        self.btn_files_select_all_rows = QPushButton("Seleccionar filas visibles")
        self.btn_files_clear_row_selection = QPushButton("Limpiar seleccion")
        self.btn_files_clear_filters = QPushButton("Limpiar filtros")
        for button in [
            self.btn_files_mark_all,
            self.btn_files_unmark_all,
            self.btn_files_select_all_rows,
            self.btn_files_clear_row_selection,
            self.btn_files_clear_filters,
        ]:
            files_actions.addWidget(button)
        files_layout.addLayout(files_actions)

        self.files_table = FilterableTableView(checkbox_column=_F_CHECK)
        self.files_table.setSelectionBehavior(QTableView.SelectRows)
        self.files_table.setSelectionMode(QTableView.ExtendedSelection)
        self.files_model = QStandardItemModel(0, 6)
        self.files_model.setHorizontalHeaderLabels([
            "Sel", "Archivo", "KB", "Tamano MB", "Modificado", "Ruta",
        ])
        self.files_table.setModel(self.files_model)
        files_layout.addWidget(self.files_table)
        layout.addWidget(files_card, 2)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.btn_new_batch.clicked.connect(self.on_new_batch)
        self.btn_edit_batch.clicked.connect(self.on_edit_batch)
        self.btn_delete_batch.clicked.connect(self.on_delete_batch)
        self.btn_refresh.clicked.connect(self._reload_batches)
        self.cmb_batch.currentIndexChanged.connect(self._on_batch_changed)
        self.btn_schedule_copy_powercli.clicked.connect(lambda: self.on_schedule_copy(server_ops.METHOD_POWERCLI))
        self.btn_use_for_patching.clicked.connect(self.on_use_for_patching)
        self.btn_verify_powercli.clicked.connect(lambda: self.on_verify_batch(server_ops.METHOD_POWERCLI))
        self.btn_delete_powercli.clicked.connect(lambda: self.on_delete_files(server_ops.METHOD_POWERCLI))
        self.btn_status_clear_filters.clicked.connect(self.status_table.clear_filters)
        self.btn_files_mark_all.clicked.connect(lambda: self.files_table.set_all_checked(True))
        self.btn_files_unmark_all.clicked.connect(lambda: self.files_table.set_all_checked(False))
        self.btn_files_select_all_rows.clicked.connect(self.files_table.select_all_visible_rows)
        self.btn_files_clear_row_selection.clicked.connect(self.files_table.clear_row_selection)
        self.btn_files_clear_filters.clicked.connect(self.files_table.clear_filters)
        self.status_table.selectionModel().selectionChanged.connect(
            lambda *_: self._reload_files_for_selected_server()
        )
        self.files_table.clicked.connect(self._on_files_table_clicked)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._load_batch_status)
        self._timer.start(5_000)

        self._reload_batches()

    def _selected_batch(self):
        batch_id = self.cmb_batch.currentData()
        if not batch_id:
            return None
        return KBBatch.get(batch_id)

    def _batch_context(self):
        batch = self._selected_batch()
        if not batch:
            return None
        return {
            "batch": batch,
            "server_ids": list(batch.server_ids),
            "kbs": list(batch.items),
        }

    def _on_files_table_clicked(self, index):
        source_index = self.files_table.map_to_source(index)
        if not source_index.isValid() or source_index.column() == _F_CHECK:
            return
        row = source_index.row()
        check_item = self.files_model.item(row, _F_CHECK)
        if not check_item:
            return
        new_state = Qt.Unchecked if check_item.checkState() == Qt.Checked else Qt.Checked
        check_item.setCheckState(new_state)

    def _reload_batches(self):
        current_id = self.cmb_batch.currentData()
        self.cmb_batch.blockSignals(True)
        self.cmb_batch.clear()
        selected_index = 0
        for batch in KBBatch.all():
            kb_summary = ", ".join(item.get("kb_number") or "" for item in batch.items[:4])
            if len(batch.items) > 4:
                kb_summary += ", ..."
            label = (
                f"Lote #{batch.id} | {batch.name} | "
                f"{getattr(batch, 'server_count', len(batch.server_ids))} servidor(es) | "
                f"{kb_summary}"
            )
            self.cmb_batch.addItem(label, batch.id)
            if batch.id == current_id:
                selected_index = self.cmb_batch.count() - 1
        self.cmb_batch.blockSignals(False)
        if self.cmb_batch.count():
            self.cmb_batch.setCurrentIndex(selected_index)
        self._load_batch_status(force_select_first=True)

    def _on_batch_changed(self):
        """Cuando el usuario cambia de lote, seleccionar la primera fila."""
        self._initial_load_done = False
        self._load_batch_status(force_select_first=True)

    def _save_status_selection(self):
        """Devuelve (server_id, kb_number) de la fila seleccionada en la tabla de estado."""
        selected = self.status_table.selectionModel().selectedRows()
        if not selected:
            return None, None
        source_row = self.status_table.map_row_to_source(selected[0].row())
        if source_row < 0:
            return None, None
        srv_item = self.status_model.item(source_row, _S_SERVER)
        kb_item = self.status_model.item(source_row, _S_KB)
        server_id = srv_item.data(Qt.UserRole) if srv_item else None
        kb_number = kb_item.data(Qt.UserRole) if kb_item else None
        return server_id, kb_number

    def _restore_status_selection(self, server_id, kb_number):
        """Re-selecciona la fila que coincida con server_id (y opcionalmente kb_number)."""
        if server_id is None:
            return False
        sel_model = self.status_table.selectionModel()
        proxy = self.status_table.proxy
        for source_row in range(self.status_model.rowCount()):
            srv_item = self.status_model.item(source_row, _S_SERVER)
            if not srv_item or srv_item.data(Qt.UserRole) != server_id:
                continue
            kb_item = self.status_model.item(source_row, _S_KB)
            row_kb = kb_item.data(Qt.UserRole) if kb_item else None
            if kb_number is not None and row_kb != kb_number:
                continue
            proxy_index = proxy.mapFromSource(self.status_model.index(source_row, 0))
            if proxy_index.isValid():
                sel_model.clearSelection()
                sel_model.select(
                    proxy_index,
                    QItemSelectionModel.Select | QItemSelectionModel.Rows,
                )
                self.status_table.view.scrollTo(proxy_index)
                return True
        return False

    def _load_batch_status(self, force_select_first=False):
        # Guardar seleccion actual antes de reconstruir
        prev_server_id, prev_kb_number = self._save_status_selection()
        had_selection = prev_server_id is not None

        self.status_model.removeRows(0, self.status_model.rowCount())
        self.files_model.removeRows(0, self.files_model.rowCount())
        self._server_files_cache = {}

        context = self._batch_context()
        if not context:
            self.lbl_status.setText("No hay lote KB seleccionado.")
            return

        for server_id in context["server_ids"]:
            server = database.fetch_one("SELECT * FROM servers WHERE id=?", [server_id])
            if not server:
                continue

            tipo = "Virtual" if server.get("is_virtual") else (
                "Fisico" if (server.get("manufacturer") or server.get("model")) else "Desconocido"
            )
            os_info = server.get("os_version") or server.get("os_full") or ""
            inventory_rows = {
                row["remote_path"]: row
                for row in database.fetch_all(
                    "SELECT * FROM server_kb_files WHERE server_id=?",
                    [server_id],
                )
            }

            for kb in context["kbs"]:
                file_name = (kb.get("file_path") or "").split("\\")[-1].split("/")[-1]
                remote_path = kb_stage.build_remote_path(file_name)
                inventory = inventory_rows.get(remote_path)
                copy_row = database.fetch_one(
                    "SELECT * FROM kb_copy_status WHERE batch_id=? AND server_id=? AND kb_number=? "
                    "ORDER BY id DESC LIMIT 1",
                    [context["batch"].id, server_id, kb.get("kb_number") or ""],
                )

                state = _state_label(copy_row, inventory)
                progress_pct = copy_row.get("progress_pct") if copy_row else (100 if inventory and inventory.get("present") else 0)
                progress_text = f"{float(progress_pct or 0):.0f}%"
                executor_method = copy_row.get("executor_method") if copy_row else ""
                copied_at = (copy_row.get("copied_at") if copy_row else "") or (inventory.get("last_copied_at") if inventory else "")
                verified_at = (copy_row.get("verified_at") if copy_row else "") or (inventory.get("last_seen_at") if inventory else "")
                color = _state_color((copy_row.get("verification_state") if copy_row else "") or state)

                items = [
                    QStandardItem(server.get("name") or ""),
                    QStandardItem(server.get("ip") or ""),
                    QStandardItem(server.get("domain") or ""),
                    QStandardItem(tipo),
                    QStandardItem(os_info),
                    QStandardItem(kb.get("kb_number") or ""),
                    QStandardItem(file_name),
                    QStandardItem(state),
                    QStandardItem(progress_text),
                    QStandardItem(server_ops.method_label(executor_method) if executor_method else ""),
                    QStandardItem(copied_at or ""),
                    QStandardItem(verified_at or ""),
                    QStandardItem(remote_path),
                ]
                for item in items:
                    item.setEditable(False)
                    if color:
                        item.setBackground(QBrush(color))
                items[_S_SERVER].setData(server_id, Qt.UserRole)
                items[_S_KB].setData(kb.get("kb_number") or "", Qt.UserRole)
                self.status_model.appendRow(items)

        self.status_table.resizeColumnsToContents()
        self.lbl_status.setText(
            f"{self.status_model.rowCount()} fila(s) de estado para el lote seleccionado. Autorefresco 5s."
        )

        # Restaurar seleccion previa o seleccionar primera fila solo en carga inicial
        if had_selection:
            restored = self._restore_status_selection(prev_server_id, prev_kb_number)
            if not restored and self.status_model.rowCount():
                # El servidor seleccionado ya no esta; ir a la primera fila
                self.status_table.view.selectRow(0)
                self._reload_files_for_selected_server()
        elif force_select_first and self.status_model.rowCount():
            self.status_table.view.selectRow(0)
            self._reload_files_for_selected_server()

    def _selected_server_id(self):
        selected = self.status_table.selectionModel().selectedRows()
        if not selected:
            return None
        source_row = self.status_table.map_row_to_source(selected[0].row())
        if source_row < 0:
            return None
        item = self.status_model.item(source_row, _S_SERVER)
        return item.data(Qt.UserRole) if item else None

    def _reload_files_for_selected_server(self):
        self.files_model.removeRows(0, self.files_model.rowCount())
        server_id = self._selected_server_id()
        if not server_id:
            self.lbl_files.setText("Archivos en carpeta local del servidor seleccionado:")
            return

        server = Server.get(server_id)
        self.lbl_files.setText(f"Archivos en carpeta local de {server.name if server else server_id}:")
        rows = database.fetch_all(
            "SELECT * FROM server_kb_files WHERE server_id=? AND present=1 ORDER BY file_name",
            [server_id],
        )
        self._server_files_cache[server_id] = rows

        for row in rows:
            size_mb = f"{(row.get('size_bytes') or 0) / (1024 * 1024):.2f}"
            check_item = QStandardItem("")
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check_item.setCheckState(Qt.Unchecked)

            items = [
                check_item,
                QStandardItem(row.get("file_name") or ""),
                QStandardItem(row.get("kb_number") or ""),
                QStandardItem(size_mb),
                QStandardItem(row.get("modified_at") or ""),
                QStandardItem(row.get("remote_path") or ""),
            ]
            for item in items:
                item.setEditable(False)
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            items[_F_FILE].setData(server_id, Qt.UserRole)
            items[_F_PATH].setData(row.get("remote_path") or "", Qt.UserRole)
            self.files_model.appendRow(items)

        self.files_table.resizeColumnsToContents()
        self.files_table.setColumnWidth(_F_CHECK, 32)

    def on_new_batch(self):
        dlg = KBBatchDialog(self)
        if dlg.exec() != QDialog.Accepted or not dlg.saved_batch:
            return
        self._reload_batches()
        index = self.cmb_batch.findData(dlg.saved_batch.id)
        if index >= 0:
            self.cmb_batch.setCurrentIndex(index)

    def on_edit_batch(self):
        batch = self._selected_batch()
        if not batch:
            QMessageBox.warning(self, "Lote KB", "Selecciona un lote primero.")
            return
        dlg = KBBatchDialog(self, batch=batch)
        if dlg.exec() != QDialog.Accepted or not dlg.saved_batch:
            return
        self._reload_batches()
        index = self.cmb_batch.findData(dlg.saved_batch.id)
        if index >= 0:
            self.cmb_batch.setCurrentIndex(index)

    def on_delete_batch(self):
        batch = self._selected_batch()
        if not batch:
            QMessageBox.warning(self, "Lote KB", "Selecciona un lote primero.")
            return
        reply = QMessageBox.question(
            self,
            "Borrar lote",
            f"Borrar el lote #{batch.id} - {batch.name}?\n"
            "Los jobs y logs historicos se conservaran.",
        )
        if reply != QMessageBox.Yes:
            return
        KBBatch.delete(batch.id)
        self._reload_batches()
        self.lbl_status.setText("Lote borrado.")

    def on_schedule_copy(self, preferred_method):
        context = self._batch_context()
        if not context or not context["server_ids"]:
            QMessageBox.warning(self, "Copia KB", "Selecciona un lote KB primero.")
            return
        dlg = JobSchedulerDialog(
            self,
            selected_servers=context["server_ids"],
            initial_action="Copiar KB(s)",
            initial_kbs=context["kbs"],
            initial_batch_id=context["batch"].id,
            initial_execution_method=preferred_method,
        )
        if dlg.exec():
            QMessageBox.information(
                self,
                "Copia KB",
                "Se programaron jobs de copia/verificacion para el lote seleccionado.",
            )
            self._load_batch_status()

    def on_use_for_patching(self):
        context = self._batch_context()
        if not context or not context["server_ids"]:
            QMessageBox.warning(self, "Aplicar KB", "Selecciona un lote KB primero.")
            return
        dlg = JobSchedulerDialog(
            self,
            selected_servers=context["server_ids"],
            initial_action="Aplicar KB(s)",
            initial_kbs=context["kbs"],
            initial_batch_id=context["batch"].id,
            initial_execution_method=server_ops.METHOD_POWERCLI,
        )
        if dlg.exec():
            QMessageBox.information(
                self,
                "Aplicar KB",
                "Se programaron jobs de aplicacion usando el lote seleccionado.",
            )

    def on_verify_batch(self, method):
        context = self._batch_context()
        if not context or not context["server_ids"]:
            QMessageBox.warning(self, "Verificar lote", "Selecciona un lote KB primero.")
            return
        self._set_busy(
            True,
            f"Verificando lote via {server_ops.method_label(method)} en {len(context['server_ids'])} servidor(es)...",
        )
        self._worker = _FolderVerifyWorker(
            context["server_ids"],
            context["batch"].id,
            context["kbs"],
            method=method,
        )
        self._worker.progress.connect(
            lambda current, total, msg: self.lbl_status.setText(f"[{current}/{total}] {msg}")
        )
        self._worker.one_done.connect(self._on_verify_one_done)
        self._worker.all_done.connect(self._on_verify_all_done)
        self._worker.start()

    def _on_verify_one_done(self, _server_id, ok, msg):
        if not ok and msg:
            self.lbl_status.setText(msg)

    def _on_verify_all_done(self):
        self._set_busy(False)
        self._load_batch_status()
        QMessageBox.information(self, "Verificar lote", "Verificacion del lote completada.")

    def on_delete_files(self, method):
        server_id = self._selected_server_id()
        if not server_id:
            QMessageBox.warning(self, "Borrar", "Selecciona primero un servidor en la tabla superior.")
            return

        checked_rows = [
            row for row in range(self.files_model.rowCount())
            if self.files_model.item(row, _F_CHECK)
            and self.files_model.item(row, _F_CHECK).checkState() == Qt.Checked
        ]
        if not checked_rows:
            QMessageBox.warning(self, "Borrar", "Marca al menos un archivo con el checkbox.")
            return

        remote_paths = []
        names = []
        for row in checked_rows:
            path_item = self.files_model.item(row, _F_PATH)
            name_item = self.files_model.item(row, _F_FILE)
            if path_item:
                remote_paths.append(path_item.data(Qt.UserRole) or path_item.text())
                names.append(name_item.text() if name_item else path_item.text())

        reply = QMessageBox.question(
            self,
            "Confirmar borrado",
            "Borrar estos archivos locales del servidor?\n\n"
            + "\n".join(names[:15])
            + ("\n..." if len(names) > 15 else ""),
        )
        if reply != QMessageBox.Yes:
            return

        self._set_busy(True, f"Borrando {len(remote_paths)} archivo(s) local(es) via {server_ops.method_label(method)}...")
        self._worker = _DeleteFileWorker(server_id, remote_paths, method=method)
        self._worker.progress.connect(
            lambda current, total, msg: self.lbl_status.setText(f"[{current}/{total}] {msg}")
        )
        self._worker.one_done.connect(self._on_delete_one_done)
        self._worker.all_done.connect(self._on_delete_all_done)
        self._worker.start()

    def _on_delete_one_done(self, _server_id, _remote_path, ok, msg):
        if not ok and msg:
            self.lbl_status.setText(msg)

    def _on_delete_all_done(self):
        self._set_busy(False)
        self._load_batch_status()
        QMessageBox.information(self, "Borrar", "Administracion de archivos locales actualizada.")

    def _set_busy(self, busy, msg=""):
        for widget in [
            self.cmb_batch,
            self.btn_new_batch,
            self.btn_edit_batch,
            self.btn_delete_batch,
            self.btn_refresh,
            self.btn_schedule_copy_powercli,
            self.btn_use_for_patching,
            self.btn_verify_powercli,
            self.btn_delete_powercli,
            self.btn_status_clear_filters,
            self.btn_files_mark_all,
            self.btn_files_unmark_all,
            self.btn_files_select_all_rows,
            self.btn_files_clear_row_selection,
            self.btn_files_clear_filters,
        ]:
            widget.setEnabled(not busy)
        if msg:
            self.lbl_status.setText(msg)

    def closeEvent(self, event):
        try:
            self._timer.stop()
        except Exception:
            pass
        if self._worker and self._worker.isRunning():
            try:
                if hasattr(self._worker, "cancel"):
                    self._worker.cancel()
            except Exception:
                pass
            self._worker.wait(3000)
        super().closeEvent(event)

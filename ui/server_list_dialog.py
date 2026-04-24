import re
from functools import partial
from multiprocessing.pool import ThreadPool

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QTableView, QTextEdit, QVBoxLayout,
    QWidget
)
from PySide6.QtGui import QStandardItemModel, QStandardItem

from core import database
from core import server_ops
from core import vcenter_client
from models.server import Server
from ui.job_scheduler_dialog import JobSchedulerDialog
from ui.ui_components import FilterableTableView, FlowLayout, create_card


EXTRA_COLUMNS = [
    ("in_vcenter", "BOOLEAN DEFAULT 0"),
    ("vcenter_vm_name", "TEXT"),
    ("maintenance_window_id", "INTEGER"),
    ("os_full", "TEXT"),
    ("os_version", "TEXT"),
    ("manufacturer", "TEXT"),
    ("model", "TEXT"),
    ("last_boot", "TEXT"),
    ("free_space_c", "TEXT"),
    ("last_kb", "TEXT"),
    ("last_snapshot_name", "TEXT"),
    ("last_snapshot_created", "TEXT"),
]

# Col 0 is the checkbox column; all data columns start at 1
_C_CHECK = 0
_C_NAME = 1
_C_IP = 2
_C_DOMAIN = 3
_C_TYPE = 4
_C_VCENTER = 5
_C_OS = 6
_C_MODEL = 7
_C_SNAPSHOT = 8
_C_SNAPSHOT_DATE = 9
_C_MTTO = 10
_C_LAST_CHECK = 11


def _ensure_extra_columns():
    try:
        cols = database.fetch_all("PRAGMA table_info(servers)")
        names = [col["name"] for col in cols]
        for col_name, col_type in EXTRA_COLUMNS:
            if col_name not in names:
                database.execute(f"ALTER TABLE servers ADD COLUMN {col_name} {col_type}")
    except Exception:
        pass


def _looks_like_ip(value):
    text = (value or "").strip()
    return bool(re.match(r"^\d{1,3}(\.\d{1,3}){3}$", text))


def _parse_server_entry(entry):
    text = (entry or "").strip()
    if not text or text.startswith("#"):
        return None

    if ";" in text:
        parts = [part.strip() for part in text.split(";") if part.strip()]
    elif "," in text:
        parts = [part.strip() for part in text.split(",") if part.strip()]
    else:
        parts = [text]

    if len(parts) >= 2:
        return {
            "name": parts[0],
            "ip": parts[1],
            "domain": parts[2] if len(parts) >= 3 else "Desconocido",
        }

    if _looks_like_ip(text):
        return {"name": text, "ip": text, "domain": "Desconocido"}
    return {"name": text, "ip": "", "domain": "Desconocido"}


class _InventoryWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, bool, str, object)
    all_done = Signal()
    MAX_WORKERS = 6

    def __init__(self, server_ids, mode):
        super().__init__()
        self._ids = server_ids
        self._mode = mode
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def _get_vm(self, server, vms):
        if not vms:
            return None
        ok, _, vm = vcenter_client.find_vm(server.ip or server.name, vms=vms)
        if vm:
            return vm
        if server.name and server.ip and server.name != server.ip:
            ok, _, vm = vcenter_client.find_vm(server.name, vms=vms)
            if vm:
                return vm
        return None

    @staticmethod
    def _normalize_vm_key(value):
        return str(value or "").strip().lower()

    @classmethod
    def _build_vm_index(cls, vms):
        index = {}
        for vm in vms or []:
            candidates = [
                vm.get("Name"),
                vm.get("HostName"),
                vm.get("IP"),
            ]
            candidates.extend((vm.get("AllIPs") or "").split(","))
            for value in candidates:
                key = cls._normalize_vm_key(value)
                if key and key not in index:
                    index[key] = vm
        return index

    def _get_vm_fast(self, server, vm_index, vms):
        if vm_index:
            for candidate in [server.ip or server.name, server.name]:
                key = self._normalize_vm_key(candidate)
                if key and key in vm_index:
                    return vm_index[key]
        return self._get_vm(server, vms)

    @staticmethod
    def _merge_snapshot_data(info, vm):
        merged = dict(info or {})
        merged["in_vcenter"] = bool(vm)
        merged["vcenter_vm_name"] = vm.get("Name") if vm else ""
        if not vm:
            return merged
        merged["is_virtual"] = True
        merged["last_snapshot_name"] = vm.get("LastSnapshotName") or ""
        merged["last_snapshot_created"] = vm.get("LastSnapshotCreated") or ""
        merged["vm_name"] = vm.get("Name") or ""
        if not merged.get("ip"):
            merged["ip"] = vm.get("IP") or ""
        if not merged.get("os_full"):
            merged["os_full"] = vm.get("GuestOS") or ""
        return merged

    def _inventory_one(self, server, vm_index, vms, vc_error):
        vm = self._get_vm_fast(server, vm_index, vms)
        server_row = database.fetch_one(
            "SELECT os_full, os_version, manufacturer, model, last_snapshot_name, last_snapshot_created "
            "FROM servers WHERE id=?",
            [server.id],
        ) or {}

        if not vm:
            payload = {
                "domain": server.domain or "Desconocido",
                "ip": server.ip or "",
                "is_virtual": bool(server.is_virtual),
                "in_vcenter": False,
                "vcenter_vm_name": "",
                "os_full": server_row.get("os_full") or "",
                "os_version": server_row.get("os_version") or "",
                "manufacturer": server_row.get("manufacturer") or "",
                "model": server_row.get("model") or "",
                "last_boot": "",
                "free_space_c": "",
                "last_kb": "",
                "last_snapshot_name": server_row.get("last_snapshot_name") or "",
                "last_snapshot_created": server_row.get("last_snapshot_created") or "",
                "connection_method": "PowerCLI",
            }
            if vc_error:
                msg = f"VM en vCenter: NO. No se pudo consultar vCenter: {vc_error}"
            else:
                msg = "VM en vCenter: NO. No se encontro la VM en vCenter."
            return server.id, True, msg, payload, server.name

        try:
            ok_pc, msg_pc, info_pc = vcenter_client.collect_system_info_via_powercli(
                server.ip or server.name,
                domain=server.domain,
                probe_if_unknown=True,
                vms=vms,
                vm=vm,
            )
        except Exception as exc:
            ok_pc, msg_pc, info_pc = False, f"Excepcion PowerCLI: {exc}", {}

        payload = self._merge_snapshot_data(info_pc if ok_pc else {}, vm)
        payload["connection_method"] = "PowerCLI"
        payload["domain"] = payload.get("domain") or server.domain or "Desconocido"
        payload["ip"] = payload.get("ip") or server.ip or ""

        if ok_pc:
            return server.id, True, f"VM en vCenter: SI. {msg_pc}", payload, server.name

        payload["os_full"] = payload.get("os_full") or server_row.get("os_full") or ""
        payload["os_version"] = payload.get("os_version") or server_row.get("os_version") or ""
        payload["manufacturer"] = payload.get("manufacturer") or server_row.get("manufacturer") or ""
        payload["model"] = payload.get("model") or server_row.get("model") or ""
        payload["last_boot"] = ""
        payload["free_space_c"] = ""
        payload["last_kb"] = ""
        return server.id, True, f"VM en vCenter: SI. Inventario guest incompleto: {msg_pc}", payload, server.name

    def run(self):
        servers = []
        for server_id in self._ids:
            if self._cancel:
                break
            server = Server.get(server_id)
            if server:
                servers.append(server)

        total = len(servers)
        if total <= 0:
            self.all_done.emit()
            return

        vms = []
        vc_error = ""
        ok_vc, msg_vc, vms = vcenter_client.list_vms(include_snapshots=True)
        if not ok_vc:
            vc_error = msg_vc
            vms = []
        vm_index = self._build_vm_index(vms)
        max_workers = min(self.MAX_WORKERS, total)
        self.progress.emit(0, total, f"Consultando hasta {max_workers} servidor(es) en paralelo...")

        pool = ThreadPool(processes=max_workers)
        try:
            worker_fn = partial(self._inventory_one, vm_index=vm_index, vms=vms, vc_error=vc_error)
            for completed, result in enumerate(pool.imap_unordered(worker_fn, servers), start=1):
                if self._cancel:
                    pool.terminate()
                    break
                server_id, ok, msg, info, server_name = result
                self.progress.emit(completed, total, f"Finalizado {server_name}.")
                self.one_done.emit(server_id, ok, msg, info)
            else:
                pool.close()
        finally:
            try:
                pool.join()
            except Exception:
                pass

        self.all_done.emit()


class _SimpleWorker(QThread):
    finished_work = Signal(bool, str, object)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            result = self._fn(*self._args, **self._kwargs)
            self.finished_work.emit(True, "", result)
        except Exception as exc:
            self.finished_work.emit(False, str(exc), None)


class ServerListDialog(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._reloading = False

        _ensure_extra_columns()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        controls_card, controls_layout = create_card("Gestion de servidores")
        top_row = FlowLayout()
        self.btn_load = QPushButton("Cargar lista .txt")
        self.btn_delete_all = QPushButton("Vaciar lista")
        self.btn_info_powercli = QPushButton("Obtener info vCenter/PowerCLI")
        self.btn_test_powercli = QPushButton("Probar PowerCLI")
        self.btn_delete = QPushButton("Eliminar seleccionado(s)")
        self.btn_schedule = QPushButton("Programar trabajo")
        top_row.addWidget(self.btn_load)
        top_row.addWidget(self.btn_delete_all)
        top_row.addWidget(self.btn_info_powercli)
        top_row.addWidget(self.btn_test_powercli)
        top_row.addWidget(self.btn_delete)
        top_row.addWidget(self.btn_schedule)
        controls_layout.addLayout(top_row)

        paste_row = QHBoxLayout()
        paste_row.addWidget(QLabel("Pegar servidores:"))
        self.txt_paste = QTextEdit()
        self.txt_paste.setMinimumHeight(72)
        self.txt_paste.setMaximumHeight(96)
        self.txt_paste.setPlaceholderText(
            "Uno por linea.\nTambien acepta 'hostname,ip' o 'hostname;ip;dominio'."
        )
        self.btn_add_pasted = QPushButton("Anadir")
        paste_row.addWidget(self.txt_paste, 1)
        paste_row.addWidget(self.btn_add_pasted)
        controls_layout.addLayout(paste_row)

        mtto_row = QHBoxLayout()
        mtto_row.addWidget(QLabel("Asignar MTTO a seleccionados:"))
        self.cmb_mtto = QComboBox()
        self.btn_assign_mtto = QPushButton("Asignar")
        self.btn_refresh_mtto = QPushButton("Actualizar")
        mtto_row.addWidget(self.cmb_mtto)
        mtto_row.addWidget(self.btn_assign_mtto)
        mtto_row.addWidget(self.btn_refresh_mtto)
        mtto_row.addStretch()
        controls_layout.addLayout(mtto_row)
        layout.addWidget(controls_card)

        table_card, table_layout = create_card("Inventario")
        table_actions = FlowLayout()
        self.btn_mark_all = QPushButton("Marcar visibles")
        self.btn_unmark_all = QPushButton("Desmarcar visibles")
        self.btn_select_all_rows = QPushButton("Seleccionar filas visibles")
        self.btn_clear_row_selection = QPushButton("Limpiar seleccion")
        self.btn_clear_filters = QPushButton("Limpiar filtros")
        for button in [
            self.btn_mark_all,
            self.btn_unmark_all,
            self.btn_select_all_rows,
            self.btn_clear_row_selection,
            self.btn_clear_filters,
        ]:
            table_actions.addWidget(button)
        table_layout.addLayout(table_actions)

        self.table = FilterableTableView(checkbox_column=_C_CHECK)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.SelectedClicked
        )
        table_layout.addWidget(self.table)
        layout.addWidget(table_card, 1)

        self.model = QStandardItemModel(0, 12)
        self.model.setHorizontalHeaderLabels([
            "Sel", "Nombre", "IP", "Dominio", "Tipo", "En vCenter", "SO", "Modelo",
            "Ultimo snapshot", "Fecha snapshot", "MTTO", "Ultimo check",
        ])
        self.table.setModel(self.model)
        self.table.set_scroll_with_parent(True)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.btn_load.clicked.connect(self.on_load)
        self.btn_delete_all.clicked.connect(self.on_delete_all)
        self.btn_info_powercli.clicked.connect(self.on_get_info)
        self.btn_test_powercli.clicked.connect(self.on_test_connectivity)
        self.btn_delete.clicked.connect(self.on_delete)
        self.btn_schedule.clicked.connect(self.on_schedule)
        self.btn_assign_mtto.clicked.connect(self.on_assign_mtto)
        self.btn_refresh_mtto.clicked.connect(self.on_refresh_mtto)
        self.btn_add_pasted.clicked.connect(self.on_add_pasted)
        self.btn_mark_all.clicked.connect(lambda: self.table.set_all_checked(True))
        self.btn_unmark_all.clicked.connect(lambda: self.table.set_all_checked(False))
        self.btn_select_all_rows.clicked.connect(self.table.select_all_visible_rows)
        self.btn_clear_row_selection.clicked.connect(self.table.clear_row_selection)
        self.btn_clear_filters.clicked.connect(self.table.clear_filters)
        self.model.itemChanged.connect(self._on_item_changed)
        self.table.clicked.connect(self._on_table_clicked)

        self._reload_servers()
        self._reload_mtto()

    def _reload_servers(self):
        self._reloading = True
        self.model.removeRows(0, self.model.rowCount())

        rows = database.fetch_all(
            "SELECT s.*, mw.name AS mtto_name FROM servers s "
            "LEFT JOIN maintenance_windows mw ON s.maintenance_window_id = mw.id "
            "ORDER BY s.name"
        )

        for server in rows:
            if server.get("is_virtual"):
                tipo = "Virtual"
            elif server.get("manufacturer") or server.get("model"):
                tipo = "Fisico"
            else:
                tipo = "Desconocido"

            modelo = server.get("model") or ""
            if server.get("manufacturer") and modelo:
                modelo = f"{server['manufacturer']} / {modelo}"

            check_item = QStandardItem("")
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check_item.setCheckState(Qt.Unchecked)

            items = [
                check_item,
                QStandardItem(server.get("name") or ""),
                QStandardItem(server.get("ip") or ""),
                QStandardItem(server.get("domain") or ""),
                QStandardItem(tipo),
                QStandardItem("SI" if server.get("in_vcenter") else "NO"),
                QStandardItem(server.get("os_full") or ""),
                QStandardItem(modelo),
                QStandardItem(server.get("last_snapshot_name") or ""),
                QStandardItem(server.get("last_snapshot_created") or ""),
                QStandardItem(server.get("mtto_name") or ""),
                QStandardItem(str(server.get("last_check") or "")),
            ]

            for col, item in enumerate(items):
                if col == _C_CHECK:
                    continue
                item.setEditable(col in {_C_NAME, _C_IP, _C_DOMAIN, _C_TYPE})
            items[_C_NAME].setData(server["id"], Qt.UserRole)
            self.model.appendRow(items)

        self._reloading = False
        self.table.resizeColumnsToContents()
        # Keep checkbox column narrow
        self.table.setColumnWidth(_C_CHECK, 32)

    def _reload_mtto(self):
        current_value = self.cmb_mtto.currentData()
        self.cmb_mtto.clear()
        self.cmb_mtto.addItem("-- ninguno --", None)
        rows = database.fetch_all("SELECT id, name FROM maintenance_windows ORDER BY name")
        for row in rows:
            self.cmb_mtto.addItem(row["name"], row["id"])
        index = self.cmb_mtto.findData(current_value)
        if index >= 0:
            self.cmb_mtto.setCurrentIndex(index)

    def _selected_server_ids(self):
        ids = []
        for row in range(self.model.rowCount()):
            check_item = self.model.item(row, _C_CHECK)
            name_item = self.model.item(row, _C_NAME)
            if check_item and check_item.checkState() == Qt.Checked and name_item:
                sid = name_item.data(Qt.UserRole)
                if sid is not None:
                    ids.append(sid)
        return ids

    def _all_server_ids(self):
        return [row["id"] for row in database.fetch_all("SELECT id FROM servers ORDER BY name")]

    def _on_table_clicked(self, index):
        """Clicking any cell (except the checkbox) toggles the checkbox for that row."""
        source_index = self.table.map_to_source(index)
        if not source_index.isValid() or source_index.column() == _C_CHECK or self._reloading:
            return
        row = source_index.row()
        check_item = self.model.item(row, _C_CHECK)
        if not check_item:
            return
        new_state = Qt.Unchecked if check_item.checkState() == Qt.Checked else Qt.Checked
        self._reloading = True
        check_item.setCheckState(new_state)
        self._reloading = False

    def _add_server_entries(self, entries):
        existing = {
            ((row.get("name") or "").strip().lower(), (row.get("ip") or "").strip().lower())
            for row in database.fetch_all("SELECT name, ip FROM servers")
        }

        added = 0
        skipped = 0
        for entry in entries:
            data = _parse_server_entry(entry)
            if not data:
                continue
            key = (data["name"].strip().lower(), data["ip"].strip().lower())
            if key in existing:
                skipped += 1
                continue
            Server(
                name=data["name"],
                ip=data["ip"],
                domain=data["domain"],
                is_virtual=False,
                connection_method="Manual",
            ).save()
            existing.add(key)
            added += 1

        self._reload_servers()
        return added, skipped

    def on_load(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleccionar archivo .txt",
            "",
            "Texto (*.txt);;Todos (*.*)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                entries = handle.readlines()
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"No se pudo leer el archivo: {exc}")
            return

        added, skipped = self._add_server_entries(entries)
        QMessageBox.information(
            self,
            "Carga completada",
            f"{added} servidores agregados.\n{skipped} omitidos por duplicado.",
        )

    def on_add_pasted(self):
        text = self.txt_paste.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Anadir", "Pega al menos un servidor.")
            return

        added, skipped = self._add_server_entries(text.splitlines())
        self.txt_paste.clear()
        QMessageBox.information(
            self,
            "Anadir",
            f"{added} servidores agregados.\n{skipped} omitidos por duplicado.",
        )

    def on_get_info(self):
        ids = self._selected_server_ids() or self._all_server_ids()
        if not ids:
            QMessageBox.warning(self, "Inventario", "No hay servidores en la lista.")
            return

        self._set_busy(True, f"Inventariando {len(ids)} servidor(es) via PowerCLI en paralelo...")
        self._worker = _InventoryWorker(ids, "powercli")
        self._worker.progress.connect(self._on_inv_progress)
        self._worker.one_done.connect(self._on_inv_one_done)
        self._worker.all_done.connect(self._on_inv_all_done)
        self._worker.start()

    def _on_inv_progress(self, current, total, msg):
        self.lbl_status.setText(f"[{current}/{total}] {msg}")

    def _on_inv_one_done(self, server_id, ok, msg, info):
        if not ok and not info:
            self.lbl_status.setText(msg)
            return

        domain = (info or {}).get("domain")
        if domain and domain != "Desconocido":
            database.execute("UPDATE servers SET domain=? WHERE id=?", [domain, server_id])

        if not ok:
            self.lbl_status.setText(msg)
            return

        database.execute(
            "UPDATE servers SET domain=?, ip=?, is_virtual=?, in_vcenter=?, vcenter_vm_name=?, os_full=?, os_version=?, "
            "manufacturer=?, model=?, last_boot=?, free_space_c=?, last_kb=?, "
            "last_snapshot_name=?, last_snapshot_created=?, connection_method=? WHERE id=?",
            [
                info.get("domain") or "Desconocido",
                info.get("ip") or "",
                1 if info.get("is_virtual") else 0,
                1 if info.get("in_vcenter") else 0,
                info.get("vcenter_vm_name") or "",
                info.get("os_full") or "",
                info.get("os_version") or "",
                info.get("manufacturer") or "",
                info.get("model") or "",
                info.get("last_boot") or "",
                info.get("free_space_c") or "",
                info.get("last_kb") or "",
                info.get("last_snapshot_name") or "",
                info.get("last_snapshot_created") or "",
                info.get("connection_method") or "PowerCLI",
                server_id,
            ],
        )
        self.lbl_status.setText(msg)

    def _on_inv_all_done(self):
        self._set_busy(False)
        self._reload_servers()
        QMessageBox.information(self, "Inventario", "Inventario terminado.")

    def _parse_type_text(self, value):
        text = (value or "").strip().lower()
        if text.startswith("v"):
            return 1, "Virtual"
        if text.startswith("f") or text.startswith("p"):
            return 0, "Fisico"
        return 0, "Desconocido"

    def _on_item_changed(self, item):
        if self._reloading:
            return
        if item.column() == _C_CHECK:
            return
        row = item.row()
        name_item = self.model.item(row, _C_NAME)
        server_id = name_item.data(Qt.UserRole) if name_item else None
        if not server_id:
            return

        self._reloading = True
        try:
            if item.column() == _C_NAME:
                database.execute("UPDATE servers SET name=?, connection_method=? WHERE id=?", [
                    item.text().strip(), "Manual", server_id,
                ])
            elif item.column() == _C_IP:
                database.execute("UPDATE servers SET ip=?, connection_method=? WHERE id=?", [
                    item.text().strip(), "Manual", server_id,
                ])
            elif item.column() == _C_DOMAIN:
                domain = item.text().strip() or "Desconocido"
                item.setText(domain)
                database.execute("UPDATE servers SET domain=?, connection_method=? WHERE id=?", [
                    domain, "Manual", server_id,
                ])
            elif item.column() == _C_TYPE:
                is_virtual, normalized = self._parse_type_text(item.text())
                item.setText(normalized)
                database.execute("UPDATE servers SET is_virtual=?, connection_method=? WHERE id=?", [
                    is_virtual, "Manual", server_id,
                ])
        finally:
            self._reloading = False

    def on_test_connectivity(self, method=server_ops.METHOD_POWERCLI):
        ids = self._selected_server_ids()
        if len(ids) != 1:
            QMessageBox.warning(self, "Probar", "Selecciona exactamente un servidor para probar.")
            return
        server = database.fetch_one("SELECT * FROM servers WHERE id=?", [ids[0]])
        if not server:
            return
        self._set_busy(True, f"Probando {server.get('name')} via PowerCLI...")
        self._worker = _SimpleWorker(server_ops.test_connectivity, server, method)
        self._worker.finished_work.connect(self._on_test_result)
        self._worker.start()

    def _on_test_result(self, threw, err, result):
        self._set_busy(False)
        if not threw:
            QMessageBox.critical(self, "Probar", f"Error: {err}")
            return
        ok, msg = result
        if ok:
            QMessageBox.information(self, "Probar", msg)
        else:
            QMessageBox.critical(self, "Probar", msg)

    def on_delete(self):
        ids = self._selected_server_ids()
        if not ids:
            QMessageBox.warning(self, "Eliminar", "Marca al menos un servidor con el checkbox.")
            return
        reply = QMessageBox.question(
            self,
            "Confirmar",
            f"Eliminar {len(ids)} servidor(es) de la lista?",
        )
        if reply != QMessageBox.Yes:
            return
        for server_id in ids:
            Server.delete(server_id)
        self._reload_servers()
        self._reload_mtto()

    def on_delete_all(self):
        total = self.model.rowCount()
        if total <= 0:
            QMessageBox.information(self, "Vaciar lista", "No hay servidores cargados.")
            return
        reply = QMessageBox.question(
            self,
            "Vaciar lista",
            f"Borrar los {total} servidores cargados?\n"
            "Se conservaran los jobs y logs historicos.",
        )
        if reply != QMessageBox.Yes:
            return
        for server_id in self._all_server_ids():
            Server.delete(server_id)
        self._reload_servers()
        self._reload_mtto()
        self.lbl_status.setText("Lista de servidores vaciada.")

    def on_assign_mtto(self):
        ids = self._selected_server_ids()
        if not ids:
            QMessageBox.warning(self, "MTTO", "Marca al menos un servidor con el checkbox.")
            return
        mtto_id = self.cmb_mtto.currentData()
        for server_id in ids:
            database.execute(
                "UPDATE servers SET maintenance_window_id=? WHERE id=?",
                [mtto_id, server_id],
            )
        self._reload_servers()
        QMessageBox.information(self, "MTTO", f"Asignado a {len(ids)} servidor(es).")

    def on_refresh_mtto(self):
        self._reload_mtto()
        self.lbl_status.setText("Lista de ventanas de mantenimiento actualizada.")

    def on_schedule(self):
        ids = self._selected_server_ids()
        if not ids:
            QMessageBox.warning(self, "Programar", "Marca al menos un servidor con el checkbox.")
            return
        dlg = JobSchedulerDialog(self, selected_servers=ids)
        dlg.exec()
        self._reload_servers()

    def _set_busy(self, busy, msg=""):
        for widget in [
            self.btn_load,
            self.btn_delete_all,
            self.btn_info_powercli,
            self.btn_test_powercli,
            self.btn_delete,
            self.btn_schedule,
            self.btn_assign_mtto,
            self.btn_refresh_mtto,
            self.btn_add_pasted,
            self.btn_mark_all,
            self.btn_unmark_all,
            self.btn_select_all_rows,
            self.btn_clear_row_selection,
            self.btn_clear_filters,
        ]:
            widget.setEnabled(not busy)
        self.txt_paste.setEnabled(not busy)
        self.lbl_status.setText(msg if busy else "")

    def showEvent(self, event):
        super().showEvent(event)
        self._reload_mtto()

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            try:
                if hasattr(self._worker, "cancel"):
                    self._worker.cancel()
            except Exception:
                pass
            self._worker.wait(3000)
        super().closeEvent(event)

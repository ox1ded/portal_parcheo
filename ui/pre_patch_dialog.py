from multiprocessing.pool import ThreadPool

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QStandardItemModel, QStandardItem
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QTableView,
    QLabel, QComboBox, QMessageBox
)

from core import database
from core import guest_credentials
from core import server_ops
from models.server import Server
from ui.ui_components import enable_responsive_window


class _PreWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, str, str, str)   # server_id, last_kb, last_kb_date, last_reboot
    all_done = Signal()
    MAX_WORKERS = 8

    def __init__(self, server_ids, credential_overrides=None):
        super().__init__()
        self._ids = server_ids
        self._credential_overrides = credential_overrides or {}
        self._cancel = False

    def cancel(self):
        self._cancel = True

    @staticmethod
    def _server_payload(server):
        return {
            "name": server.name,
            "ip": server.ip,
            "domain": server.domain,
            "is_virtual": server.is_virtual,
        }

    def _capture_one(self, server):
        kb_script = (
            "Get-HotFix | Sort-Object InstalledOn -Descending | "
            "Select-Object -First 1 | "
            "ForEach-Object { \"$($_.HotFixID)|$($_.InstalledOn.ToString('yyyy-MM-dd'))\" }"
        )
        boot_script = (
            "(Get-CimInstance -ClassName Win32_OperatingSystem)"
            ".LastBootUpTime.ToString('yyyy-MM-dd HH:mm:ss')"
        )

        payload = self._server_payload(server)
        credential_override = self._credential_overrides.get(server.id)
        last_kb = ""
        last_kb_date = ""
        last_reboot = ""

        try:
            ok, stdout, _ = server_ops.run_script(
                payload,
                kb_script,
                timeout=120,
                method=server_ops.METHOD_POWERCLI,
                credential_override=credential_override,
            )
            if ok and "|" in (stdout or ""):
                parts = stdout.strip().split("|", 1)
                last_kb = parts[0].strip()
                last_kb_date = parts[1].strip() if len(parts) > 1 else ""
        except Exception as exc:
            last_kb = f"Error: {exc}"

        try:
            ok, stdout, _ = server_ops.run_script(
                payload,
                boot_script,
                timeout=120,
                method=server_ops.METHOD_POWERCLI,
                credential_override=credential_override,
            )
            if ok:
                last_reboot = (stdout or "").strip()
        except Exception as exc:
            last_reboot = f"Error: {exc}"

        return server.id, last_kb, last_kb_date, last_reboot, server.name

    def run(self):
        servers = []
        for sid in self._ids:
            if self._cancel:
                break
            server = Server.get(sid)
            if server:
                servers.append(server)

        total = len(servers)
        if total <= 0:
            self.all_done.emit()
            return

        max_workers = min(self.MAX_WORKERS, total)
        self.progress.emit(0, total, f"Capturando PRE en paralelo ({max_workers} a la vez)...")

        pool = ThreadPool(processes=max_workers)
        try:
            for completed, result in enumerate(pool.imap_unordered(self._capture_one, servers), start=1):
                if self._cancel:
                    pool.terminate()
                    break
                sid, last_kb, last_kb_date, last_reboot, server_name = result
                self.progress.emit(completed, total, f"PRE listo: {server_name}")
                self.one_done.emit(sid, last_kb, last_kb_date, last_reboot)
            else:
                pool.close()
        finally:
            try:
                pool.join()
            except Exception:
                pass

        self.all_done.emit()


class PrePatchDialog(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        enable_responsive_window(
            self,
            preferred_width=1080,
            preferred_height=720,
            min_width=760,
            min_height=520,
            width_ratio=0.96,
            height_ratio=0.92,
        )

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel(
            "Captura el ultimo KB instalado y el ultimo reinicio de cada servidor "
            "ANTES de aplicar parches.\n"
            "Esta informacion queda guardada para comparar con el POST."
        ))

        # Selector de job
        job_row = QHBoxLayout()
        job_row.addWidget(QLabel("Job de parcheo:"))
        self.cmb_job = QComboBox()
        job_row.addWidget(self.cmb_job)
        job_row.addStretch()
        layout.addLayout(job_row)

        # Botones
        btn_row = QHBoxLayout()
        self.btn_capture = QPushButton("Capturar PRE ahora")
        self.btn_load_saved = QPushButton("Ver PRE guardado")
        self.btn_refresh_jobs = QPushButton("Refrescar jobs")
        btn_row.addWidget(self.btn_capture)
        btn_row.addWidget(self.btn_load_saved)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_refresh_jobs)
        layout.addLayout(btn_row)

        # Tabla
        self.model = QStandardItemModel(0, 6)
        self.model.setHorizontalHeaderLabels([
            "Servidor", "IP", "Dominio", "Ultimo KB", "Fecha KB", "Ultimo Reinicio"
        ])
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        layout.addWidget(self.table)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.btn_capture.clicked.connect(self.on_capture)
        self.btn_load_saved.clicked.connect(self.on_load_saved)
        self.btn_refresh_jobs.clicked.connect(self._reload_jobs)

        self._reload_jobs()
        self._reload_servers_blank()

    def _reload_jobs(self):
        self.cmb_job.clear()
        self.cmb_job.addItem("(todos los servidores, sin job)", None)
        rows = database.fetch_all(
            "SELECT DISTINCT j.id, j.action_type, j.scheduled_time, s.name AS sname "
            "FROM jobs j LEFT JOIN servers s ON j.server_id = s.id "
            "WHERE j.action_type = 'Aplicar KB(s)' "
            "ORDER BY j.scheduled_time DESC LIMIT 50"
        )
        seen = set()
        for row in rows:
            jid = row["id"]
            if jid not in seen:
                seen.add(jid)
                label = f"Job #{jid} | {row.get('scheduled_time','')[:16]}"
                self.cmb_job.addItem(label, jid)

    def _reload_servers_blank(self):
        self.model.removeRows(0, self.model.rowCount())
        for server in Server.all():
            items = [
                QStandardItem(server.name or ""),
                QStandardItem(server.ip or ""),
                QStandardItem(server.domain or ""),
                QStandardItem(""),
                QStandardItem(""),
                QStandardItem(""),
            ]
            for item in items:
                item.setEditable(False)
            items[0].setData(server.id, Qt.UserRole)
            self.model.appendRow(items)
        self.table.resizeColumnsToContents()

    def _get_target_server_ids(self):
        job_id = self.cmb_job.currentData()
        if job_id is None:
            return [server.id for server in Server.all()]
        rows = database.fetch_all(
            "SELECT DISTINCT server_id FROM jobs WHERE id=?", [job_id]
        )
        return [row["server_id"] for row in rows if row["server_id"]]

    def on_capture(self):
        ids = self._get_target_server_ids()
        if not ids:
            QMessageBox.warning(self, "PRE", "No hay servidores para capturar.")
            return
        credential_overrides = guest_credentials.resolve_overrides_for_servers(
            ids,
            preferred_job_id=self.cmb_job.currentData(),
        )
        self._reload_servers_blank()
        self._set_busy(True, f"Capturando PRE para {len(ids)} servidor(es)...")
        self._worker = _PreWorker(ids, credential_overrides=credential_overrides)
        self._worker.progress.connect(self._on_progress)
        self._worker.one_done.connect(self._on_one_done)
        self._worker.all_done.connect(self._on_all_done)
        self._worker.start()

    def _on_progress(self, i, total, msg):
        self.lbl_status.setText(f"[{i}/{total}] {msg}")

    def _on_one_done(self, server_id, last_kb, last_kb_date, last_reboot):
        # Actualizar fila en tabla
        for row in range(self.model.rowCount()):
            item = self.model.item(row, 0)
            if item and item.data(Qt.UserRole) == server_id:
                self.model.item(row, 3).setText(last_kb)
                self.model.item(row, 4).setText(last_kb_date)
                self.model.item(row, 5).setText(last_reboot)
                break

        # Guardar en DB asociado al job seleccionado
        job_id = self.cmb_job.currentData()
        if job_id:
            existing = database.fetch_one(
                "SELECT id FROM pre_patch_data WHERE job_id=? AND server_id=?",
                [job_id, server_id],
            )
            if existing:
                database.execute(
                    "UPDATE pre_patch_data SET last_kb=?, last_kb_date=?, last_reboot=? "
                    "WHERE job_id=? AND server_id=?",
                    [last_kb, last_kb_date, last_reboot, job_id, server_id],
                )
            else:
                database.execute(
                    "INSERT INTO pre_patch_data "
                    "(job_id, server_id, last_kb, last_kb_date, last_reboot) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [job_id, server_id, last_kb, last_kb_date, last_reboot],
                )

    def _on_all_done(self):
        self._set_busy(False)
        self.table.resizeColumnsToContents()
        QMessageBox.information(self, "PRE", "Captura PRE completada.")

    def on_load_saved(self):
        job_id = self.cmb_job.currentData()
        if not job_id:
            QMessageBox.warning(self, "PRE", "Selecciona un job para cargar su PRE guardado.")
            return
        self.model.removeRows(0, self.model.rowCount())
        rows = database.fetch_all(
            "SELECT p.*, s.name AS sname, s.ip, s.domain "
            "FROM pre_patch_data p "
            "JOIN servers s ON p.server_id = s.id "
            "WHERE p.job_id = ? "
            "ORDER BY s.name",
            [job_id],
        )
        if not rows:
            QMessageBox.information(self, "PRE", "No hay datos PRE guardados para este job.")
            return
        for row in rows:
            items = [
                QStandardItem(row.get("sname") or ""),
                QStandardItem(row.get("ip") or ""),
                QStandardItem(row.get("domain") or ""),
                QStandardItem(row.get("last_kb") or ""),
                QStandardItem(row.get("last_kb_date") or ""),
                QStandardItem(row.get("last_reboot") or ""),
            ]
            for item in items:
                item.setEditable(False)
            items[0].setData(row["server_id"], Qt.UserRole)
            self.model.appendRow(items)
        self.table.resizeColumnsToContents()
        self.lbl_status.setText(
            f"PRE guardado cargado: {len(rows)} servidor(es). "
            f"Capturado en: {rows[0].get('captured_at','?')}"
        )

    def _set_busy(self, busy, msg=""):
        for widget in [self.btn_capture, self.btn_load_saved, self.btn_refresh_jobs]:
            widget.setEnabled(not busy)
        self.lbl_status.setText(msg if busy else self.lbl_status.text())

from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QBrush
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core import database
from core import server_ops
from core.maintenance import check_action_allowed
from models.server import Server
from ui.ui_components import enable_responsive_window, make_window_scrollable


class _RebootWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, bool, str)
    all_done = Signal()

    def __init__(self, server_ids, method=server_ops.METHOD_POWERCLI, credential_overrides=None):
        super().__init__()
        self._ids = server_ids
        self._method = method
        self._credential_overrides = credential_overrides or {}

    @staticmethod
    def _server_payload(server):
        return {
            "name": server.name,
            "ip": server.ip,
            "domain": server.domain,
            "is_virtual": server.is_virtual,
        }

    def _reboot_one(self, server_id):
        server = Server.get(server_id)
        if not server:
            return server_id, False, "Servidor no encontrado."

        ok, stdout, stderr = server_ops.run_script(
            self._server_payload(server),
            "Restart-Computer -Force",
            timeout=60,
            method=self._method,
            credential_override=self._credential_overrides.get(server_id),
        )
        message = stdout.strip() or stderr.strip() or ("OK" if ok else "Sin respuesta")
        if ok:
            now = datetime.now().isoformat(sep=" ", timespec="seconds")
            database.execute(
                "UPDATE post_patch_data SET reboot_sent_at=?, reboot_pending=0 "
                "WHERE server_id=? ORDER BY id DESC LIMIT 1",
                [now, server_id],
            )
        return server_id, ok, message

    def run(self):
        total = len(self._ids)
        if total <= 0:
            self.all_done.emit()
            return

        max_workers = min(8, total)
        self.progress.emit(0, total, f"Enviando reinicio en paralelo ({max_workers} a la vez)...")

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {executor.submit(self._reboot_one, sid): sid for sid in self._ids}
            completed = 0
            for future in as_completed(future_map):
                server_id, ok, message = future.result()
                completed += 1
                server = Server.get(server_id)
                server_name = server.name if server else str(server_id)
                self.progress.emit(completed, total, f"Reinicio procesado: {server_name}")
                self.one_done.emit(server_id, ok, message)
        self.all_done.emit()


class RebootDialog(QDialog):
    def __init__(
        self,
        parent=None,
        server_ids=None,
        method=server_ops.METHOD_POWERCLI,
        credential_overrides=None,
    ):
        super().__init__(parent)
        self._method = method
        self._server_ids = server_ids or []
        self._credential_overrides = credential_overrides or {}
        self._worker = None
        self._check_items = {}
        self.rebooted_ids = []

        self.setWindowTitle(f"Enviar Reinicio - {server_ops.method_label(method)}")
        enable_responsive_window(
            self,
            preferred_width=600,
            preferred_height=500,
            min_width=520,
            min_height=380,
            width_ratio=0.85,
            height_ratio=0.86,
        )

        layout = QVBoxLayout(self)
        layout.setSpacing(14)

        layout.addWidget(QLabel(
            "Selecciona los servidores a reiniciar.\n"
            "Solo se procesaran los que tengan ventana de mantenimiento activa."
        ))

        self.lst = QListWidget()
        layout.addWidget(self.lst)

        self._populate_list()

        select_row = QHBoxLayout()
        self.btn_all = QPushButton("Seleccionar todos")
        self.btn_none = QPushButton("Deseleccionar todos")
        select_row.addWidget(self.btn_all)
        select_row.addWidget(self.btn_none)
        select_row.addStretch()
        layout.addLayout(select_row)

        action_row = QHBoxLayout()
        self.btn_reboot = QPushButton(f"Reiniciar via {server_ops.method_label(method)}")
        self.btn_cancel = QPushButton("Cancelar")
        action_row.addWidget(self.btn_reboot)
        action_row.addStretch()
        action_row.addWidget(self.btn_cancel)
        layout.addLayout(action_row)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.btn_all.clicked.connect(self._select_all)
        self.btn_none.clicked.connect(self._deselect_all)
        self.btn_reboot.clicked.connect(self.on_reboot)
        self.btn_cancel.clicked.connect(self.reject)
        make_window_scrollable(self)

    def _populate_list(self):
        self.lst.clear()
        self._check_items = {}

        for server_id in self._server_ids:
            server = Server.get(server_id)
            if not server:
                continue

            allowed, reason = check_action_allowed("Reinicio", server_id)
            server_row = database.fetch_one("SELECT os_version, os_full FROM servers WHERE id=?", [server_id])
            os_info = ""
            if server_row:
                os_info = server_row.get("os_version") or server_row.get("os_full") or ""

            kind = "VM" if server.is_virtual else "FIS"
            os_text = f" | {os_info}" if os_info else ""

            item = QListWidgetItem()
            item.setData(Qt.UserRole, server_id)

            if allowed:
                item.setText(f"[{kind}]{os_text} {server.name} ({server.ip}) - {server.domain}")
                item.setCheckState(Qt.Checked)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            else:
                item.setText(
                    f"[BLOQUEADO] [{kind}]{os_text} {server.name} ({server.ip}) - "
                    f"FUERA DE VENTANA: {reason.splitlines()[0]}"
                )
                item.setCheckState(Qt.Unchecked)
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
                item.setForeground(QBrush(QColor(150, 150, 150)))

            self._check_items[server_id] = item
            self.lst.addItem(item)

    def _select_all(self):
        for item in self._check_items.values():
            if item.flags() & Qt.ItemIsEnabled:
                item.setCheckState(Qt.Checked)

    def _deselect_all(self):
        for item in self._check_items.values():
            if item.flags() & Qt.ItemIsEnabled:
                item.setCheckState(Qt.Unchecked)

    def _get_checked_ids(self):
        return [
            server_id
            for server_id, item in self._check_items.items()
            if item.checkState() == Qt.Checked and (item.flags() & Qt.ItemIsEnabled)
        ]

    def on_reboot(self):
        server_ids = self._get_checked_ids()
        if not server_ids:
            QMessageBox.warning(self, "Reinicio", "No hay servidores seleccionados.")
            return

        names = []
        for server_id in server_ids:
            server = Server.get(server_id)
            if server:
                names.append(server.name)

        reply = QMessageBox.question(
            self,
            "Confirmar reinicio",
            f"Reiniciar los siguientes {len(server_ids)} servidor(es)?\n\n"
            + "\n".join(names[:15])
            + ("\n..." if len(names) > 15 else "")
            + "\n\nEsta accion es inmediata e irreversible.",
        )
        if reply != QMessageBox.Yes:
            return

        self._set_busy(True, f"Reiniciando {len(server_ids)} servidor(es) via {server_ops.method_label(self._method)}...")

        for server_id in server_ids:
            item = self._check_items.get(server_id)
            if item:
                item.setText(item.text() + " -> Enviando...")
                item.setForeground(QBrush(QColor(0, 85, 187)))

        self._worker = _RebootWorker(
            server_ids,
            method=self._method,
            credential_overrides=self._credential_overrides,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.one_done.connect(self._on_one_done)
        self._worker.all_done.connect(self._on_all_done)
        self._worker.start()

    def _on_progress(self, current, total, message):
        self.lbl_status.setText(f"[{current}/{total}] {message}")

    def _on_one_done(self, server_id, ok, message):
        item = self._check_items.get(server_id)
        if not item:
            return

        server = Server.get(server_id)
        name = server.name if server else str(server_id)
        if ok:
            item.setText(f"OK - {name} - Reinicio enviado")
            item.setForeground(QBrush(QColor(0, 110, 0)))
            self.rebooted_ids.append(server_id)

            database.execute(
                "INSERT INTO logs (action, outcome, details) VALUES (?, ?, ?)",
                [
                    "Reinicio",
                    "sent",
                    f"Reinicio enviado a {name} ({server.ip if server else ''}) "
                    f"a las {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                ],
            )
        else:
            item.setText(f"ERROR - {name} - {message[:80]}")
            item.setForeground(QBrush(QColor(180, 0, 0)))

    def _on_all_done(self):
        self._set_busy(False)
        ok_count = len(self.rebooted_ids)
        self.lbl_status.setText(f"Completado: {ok_count} reinicio(s) enviado(s).")
        if ok_count <= 0:
            return

        QMessageBox.information(
            self,
            "Reinicio",
            f"{ok_count} servidor(es) reiniciados correctamente.\n"
            "Espera unos minutos antes de verificar el POST.",
        )
        self.btn_reboot.setEnabled(False)
        self.btn_cancel.setText("Cerrar")
        self.btn_cancel.clicked.disconnect()
        self.btn_cancel.clicked.connect(self.accept)

    def _set_busy(self, busy, message=""):
        self.btn_reboot.setEnabled(not busy)
        self.btn_all.setEnabled(not busy)
        self.btn_none.setEnabled(not busy)
        if message:
            self.lbl_status.setText(message)

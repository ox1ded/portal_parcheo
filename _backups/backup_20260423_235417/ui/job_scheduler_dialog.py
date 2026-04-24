from datetime import datetime, timedelta
from uuid import uuid4

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core import database
from core import server_ops
from core.credential_manager import save_credential
from core.maintenance import check_action_allowed
from models.job import Job
from models.server import Server
from ui.kb_repository_dialog import KBRepositoryDialog
from ui.ui_components import FlowLayout, enable_responsive_window, make_window_scrollable


ACTIONS = [
    "Crear Snapshot",
    "Borrar Snapshot",
    "Copiar KB(s)",
    "Aplicar KB(s)",
]

VM_ONLY_ACTIONS = {"Crear Snapshot", "Borrar Snapshot"}
RESTRICTED_ACTIONS = {"Aplicar KB(s)", "Reinicio"}


class JobSchedulerDialog(QDialog):
    def __init__(
        self,
        parent=None,
        selected_servers=None,
        initial_action=None,
        initial_kbs=None,
        source_job_id=None,
        initial_execution_method=None,
        initial_batch_id=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Programar trabajo")
        enable_responsive_window(
            self,
            preferred_width=760,
            preferred_height=760,
            min_width=680,
            min_height=500,
            width_ratio=0.90,
            height_ratio=0.92,
        )

        self.selected_servers = selected_servers or []
        self.selected_kbs = list(initial_kbs or [])
        self.source_job_id = source_job_id
        self.initial_batch_id = initial_batch_id
        self.initial_execution_method = initial_execution_method or server_ops.METHOD_POWERCLI
        self.server_local_credentials = {}

        layout = QVBoxLayout(self)
        layout.setSpacing(14)

        layout.addWidget(QLabel("Servidores seleccionados:"))
        self.lst_servers_preview = QListWidget()
        self.lst_servers_preview.setMaximumHeight(150)
        layout.addWidget(self.lst_servers_preview)
        self._populate_servers_preview()

        form = QFormLayout()
        self.cmb_action = QComboBox()
        self.cmb_action.addItems(ACTIONS)
        self.dt_when = QDateTimeEdit()
        min_dt = QDateTime.currentDateTime().addSecs(5 * 60)
        self.dt_when.setDateTime(min_dt)
        self.dt_when.setMinimumDateTime(min_dt)
        self.dt_when.setCalendarPopup(True)
        form.addRow("Accion:", self.cmb_action)
        form.addRow("Fecha/Hora:", self.dt_when)
        layout.addLayout(form)

        self.lbl_mtto_warning = QLabel("")
        self.lbl_mtto_warning.setWordWrap(True)
        self.lbl_mtto_warning.setStyleSheet("color: #b45309; font-weight: bold;")
        layout.addWidget(self.lbl_mtto_warning)

        self.gb_snapshot = QGroupBox("Parametros de snapshot")
        snap_form = QFormLayout(self.gb_snapshot)
        self.txt_snap_name = QLineEdit()
        self.txt_snap_name.setPlaceholderText("(opcional) portal-YYYYMMDD-HHMMSS")
        self.txt_snap_desc = QLineEdit()
        self.txt_snap_desc.setPlaceholderText("Snapshot creado por Portal de Parcheo")
        snap_form.addRow("Nombre:", self.txt_snap_name)
        snap_form.addRow("Descripcion:", self.txt_snap_desc)
        layout.addWidget(self.gb_snapshot)

        self.gb_kbs = QGroupBox("KBs del job")
        kb_layout = QVBoxLayout(self.gb_kbs)
        self.lbl_batch_hint = QLabel("")
        self.lbl_batch_hint.setWordWrap(True)
        self.lbl_batch_hint.setStyleSheet("color: #57606a; font-size: 11px;")
        kb_layout.addWidget(self.lbl_batch_hint)
        self.lst_kbs = QListWidget()
        self.btn_pick_kbs = QPushButton("Elegir KBs desde el repositorio...")
        self.chk_auto_reboot = QCheckBox("Reinicio automatico al terminar la instalacion")
        self.chk_auto_reboot.setChecked(False)
        self.lbl_reboot_hint = QLabel(
            "Si no se marca, el servidor quedara pendiente de reinicio y se atiende desde Validacion."
        )
        self.lbl_reboot_hint.setWordWrap(True)
        self.lbl_reboot_hint.setStyleSheet("color: #57606a; font-size: 11px;")
        self.lbl_exec_hint = QLabel(
            "Este portal usa solo PowerCLI por vCenter. "
            "Para cada servidor se intentan credenciales de dominio y, opcionalmente, una cuenta local."
        )
        self.lbl_exec_hint.setWordWrap(True)
        self.lbl_exec_hint.setStyleSheet("color: #57606a; font-size: 11px;")
        kb_layout.addWidget(self.lst_kbs)
        kb_layout.addWidget(self.btn_pick_kbs)
        kb_layout.addWidget(self.chk_auto_reboot)
        kb_layout.addWidget(self.lbl_reboot_hint)
        kb_layout.addWidget(self.lbl_exec_hint)
        layout.addWidget(self.gb_kbs)

        self.gb_guest_creds = QGroupBox("Credencial local por servidor (opcional)")
        creds_layout = QVBoxLayout(self.gb_guest_creds)
        row_pick = QHBoxLayout()
        row_pick.addWidget(QLabel("Servidor:"))
        self.cmb_cred_server = QComboBox()
        row_pick.addWidget(self.cmb_cred_server, 1)
        creds_layout.addLayout(row_pick)

        self.chk_use_local = QCheckBox("Usar cuenta local (no de dominio) para este servidor")
        creds_layout.addWidget(self.chk_use_local)

        cred_form = QFormLayout()
        self.txt_local_user = QLineEdit()
        self.txt_local_user.setPlaceholderText(r"Ejemplo: .\Administrador o administrador")
        self.txt_local_pass = QLineEdit()
        self.txt_local_pass.setEchoMode(QLineEdit.Password)
        cred_form.addRow("Usuario local:", self.txt_local_user)
        cred_form.addRow("Contrasena local:", self.txt_local_pass)
        creds_layout.addLayout(cred_form)

        cred_btn_row = FlowLayout()
        self.btn_save_local_cred = QPushButton("Guardar para servidor")
        self.btn_clear_local_cred = QPushButton("Quitar de servidor")
        cred_btn_row.addWidget(self.btn_save_local_cred)
        cred_btn_row.addWidget(self.btn_clear_local_cred)
        creds_layout.addLayout(cred_btn_row)

        self.lst_local_cred_summary = QListWidget()
        self.lst_local_cred_summary.setMaximumHeight(90)
        creds_layout.addWidget(self.lst_local_cred_summary)
        layout.addWidget(self.gb_guest_creds)
        self._populate_credential_server_combo()
        self._refresh_local_cred_summary()

        btn_row = FlowLayout()
        self.btn_schedule = QPushButton("Programar")
        self.btn_schedule_powercli = QPushButton("Programar PowerCLI")
        self.btn_cancel = QPushButton("Cancelar")
        btn_row.addWidget(self.btn_schedule)
        btn_row.addWidget(self.btn_schedule_powercli)
        btn_row.addWidget(self.btn_cancel)
        layout.addLayout(btn_row)

        self.cmb_action.currentTextChanged.connect(self._on_action_changed)
        self.btn_pick_kbs.clicked.connect(self.on_pick_kbs)
        self.btn_schedule.clicked.connect(self.on_schedule)
        self.btn_schedule_powercli.clicked.connect(self.on_schedule)
        self.btn_cancel.clicked.connect(self.reject)

        self.cmb_cred_server.currentIndexChanged.connect(self._load_local_credential_for_selected_server)
        self.chk_use_local.toggled.connect(self._on_local_credential_toggle)
        self.btn_save_local_cred.clicked.connect(self._save_local_credential_for_selected_server)
        self.btn_clear_local_cred.clicked.connect(self._clear_local_credential_for_selected_server)

        if self.selected_kbs:
            self._reload_kb_list()

        if initial_action and initial_action in ACTIONS:
            self.cmb_action.setCurrentText(initial_action)
        self._on_action_changed(self.cmb_action.currentText())
        make_window_scrollable(self)

    def _reload_kb_list(self):
        self.lst_kbs.clear()
        for kb in sorted(self.selected_kbs, key=lambda row: (row.get("order", 1), row.get("kb_number", ""))):
            self.lst_kbs.addItem(f"#{kb.get('order', 1)} {kb.get('kb_number') or ''} ({kb.get('os_version') or ''})")
        if self.initial_batch_id:
            self.lbl_batch_hint.setText(
                f"Lote reutilizable vinculado: #{self.initial_batch_id}. "
                "La copia y la aplicacion reutilizaran este lote."
            )
        else:
            self.lbl_batch_hint.setText("Este job no esta ligado a un lote reutilizable.")

    def _populate_servers_preview(self):
        from core import database

        self.lst_servers_preview.clear()
        for sid in self.selected_servers:
            server = Server.get(sid)
            if not server:
                continue

            tipo = "VM" if server.is_virtual else "FIS"
            srv_row = database.fetch_one("SELECT os_version, os_full, in_vcenter FROM servers WHERE id=?", [sid]) or {}
            os_info = srv_row.get("os_version") or srv_row.get("os_full") or ""
            vcenter_info = " | vCenter: SI" if srv_row.get("in_vcenter") else " | vCenter: NO"
            os_str = f" | {os_info}" if os_info else ""
            mtto = ""
            row = database.fetch_one(
                "SELECT mw.name, mw.start_datetime, mw.end_datetime "
                "FROM maintenance_windows mw "
                "JOIN servers s ON s.maintenance_window_id = mw.id "
                "WHERE s.id=?",
                [sid],
            )
            if row:
                mtto = f" | MTTO: {row['name']} {row['start_datetime'][:16]} -> {row['end_datetime'][:16]}"
            self.lst_servers_preview.addItem(f"[{tipo}]{os_str} {server.name} ({server.ip}) - {server.domain}{vcenter_info}{mtto}")

    def _populate_credential_server_combo(self):
        self.cmb_cred_server.blockSignals(True)
        self.cmb_cred_server.clear()
        for sid in self.selected_servers:
            server = Server.get(sid)
            if not server:
                continue
            label = f"{server.name} ({server.ip or '-'})"
            self.cmb_cred_server.addItem(label, sid)
        self.cmb_cred_server.blockSignals(False)
        self._load_local_credential_for_selected_server()

    def _refresh_local_cred_summary(self):
        self.lst_local_cred_summary.clear()
        for sid in sorted(self.server_local_credentials):
            config = self.server_local_credentials.get(sid) or {}
            user = (config.get("username") or "").strip()
            if not user:
                continue
            server = Server.get(sid)
            server_name = server.name if server else str(sid)
            self.lst_local_cred_summary.addItem(f"{server_name}: {user}")

    def _load_local_credential_for_selected_server(self):
        sid = self.cmb_cred_server.currentData()
        cfg = self.server_local_credentials.get(sid) if sid else None
        if cfg:
            self.chk_use_local.setChecked(True)
            self.txt_local_user.setText(cfg.get("username") or "")
            self.txt_local_pass.setText(cfg.get("password") or "")
        else:
            self.chk_use_local.setChecked(False)
            self.txt_local_user.clear()
            self.txt_local_pass.clear()
        self._on_local_credential_toggle(self.chk_use_local.isChecked())

    def _on_local_credential_toggle(self, checked):
        self.txt_local_user.setEnabled(checked)
        self.txt_local_pass.setEnabled(checked)
        self.btn_save_local_cred.setEnabled(checked)

    def _save_local_credential_for_selected_server(self, silent=False):
        sid = self.cmb_cred_server.currentData()
        if not sid:
            return
        if not self.chk_use_local.isChecked():
            self.server_local_credentials.pop(sid, None)
            self._refresh_local_cred_summary()
            return

        user = self.txt_local_user.text().strip()
        password = self.txt_local_pass.text()
        if not user or not password:
            if not silent:
                QMessageBox.warning(self, "Credencial local", "Completa usuario y contrasena local.")
            return

        self.server_local_credentials[sid] = {
            "username": user,
            "password": password,
            "is_local": True,
        }
        self._refresh_local_cred_summary()
        if not silent:
            QMessageBox.information(self, "Credencial local", "Credencial local guardada para este servidor.")

    def _clear_local_credential_for_selected_server(self):
        sid = self.cmb_cred_server.currentData()
        if not sid:
            return
        self.server_local_credentials.pop(sid, None)
        self.chk_use_local.setChecked(False)
        self.txt_local_user.clear()
        self.txt_local_pass.clear()
        self._refresh_local_cred_summary()

    def _on_action_changed(self, action):
        guest_action = action in {"Aplicar KB(s)", "Copiar KB(s)"}
        self.gb_snapshot.setVisible(action == "Crear Snapshot")
        self.gb_kbs.setVisible(guest_action)
        self.gb_guest_creds.setVisible(guest_action)
        self.chk_auto_reboot.setVisible(action == "Aplicar KB(s)")
        self.lbl_reboot_hint.setVisible(action == "Aplicar KB(s)")
        self.lbl_exec_hint.setVisible(guest_action)
        self.lbl_batch_hint.setVisible(guest_action)
        self.btn_schedule.setVisible(not guest_action)
        self.btn_schedule_powercli.setVisible(guest_action)
        self._update_mtto_warning(action)

    def _update_mtto_warning(self, action):
        if action not in RESTRICTED_ACTIONS:
            self.lbl_mtto_warning.setText("")
            return

        blocked = []
        for sid in self.selected_servers:
            allowed, reason = check_action_allowed(action, sid)
            if not allowed:
                server = Server.get(sid)
                blocked.append(f"- {server.name if server else sid}: {reason.split(chr(10))[0]}")

        if blocked:
            self.lbl_mtto_warning.setText(
                "Los siguientes servidores estan fuera de ventana de mantenimiento:\n"
                + "\n".join(blocked[:5])
                + ("\n..." if len(blocked) > 5 else "")
                + "\n(No se podra programar hasta que sea dentro de la ventana.)"
            )
        else:
            self.lbl_mtto_warning.setText("Todos los servidores estan dentro de su ventana de mantenimiento.")

    def on_pick_kbs(self):
        dlg = KBRepositoryDialog(self, picker_mode=True)
        if dlg.exec() != QDialog.Accepted:
            return
        self.selected_kbs = dlg.selected_for_job
        self._reload_kb_list()

    def _validate_credentials(self, server_ids):
        from core import database

        domains_needed = set()
        for sid in server_ids:
            local_cfg = self.server_local_credentials.get(sid)
            if local_cfg and local_cfg.get("username") and local_cfg.get("password"):
                continue
            server = Server.get(sid)
            if server and server.domain and server.domain != "Desconocido":
                domains_needed.add(server.domain)

        missing = []
        for domain in domains_needed:
            row = database.fetch_one("SELECT username FROM credentials WHERE domain=?", [domain])
            if not row or not row.get("username"):
                missing.append(domain)
        return missing

    @staticmethod
    def _filter_virtual_targets(targets, action, parent):
        virtuals = [sid for sid in targets if Server.get(sid) and Server.get(sid).is_virtual]
        no_virtuals = [sid for sid in targets if sid not in virtuals]
        if not no_virtuals:
            return targets

        names = [Server.get(x).name for x in no_virtuals if Server.get(x)]
        box = QMessageBox(parent)
        box.setWindowTitle("PowerCLI solo en VMs")
        box.setText(
            f"La accion '{action}' por PowerCLI solo aplica a VMs.\n"
            f"{len(no_virtuals)} servidor(es) no estan marcados como virtuales:\n"
            + ", ".join(names[:10])
            + ("..." if len(names) > 10 else "")
            + "\n\nQue deseas hacer?"
        )
        btn_only_vm = box.addButton(f"Solo los {len(virtuals)} virtuales", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("Cancelar", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_cancel:
            return None
        if clicked == btn_only_vm:
            return virtuals
        return None

    @staticmethod
    def _filter_vcenter_targets(targets, action, parent):
        from core import database

        in_vcenter = []
        not_in_vcenter = []
        for sid in targets:
            row = database.fetch_one("SELECT in_vcenter FROM servers WHERE id=?", [sid]) or {}
            if row.get("in_vcenter"):
                in_vcenter.append(sid)
            else:
                not_in_vcenter.append(sid)

        if not not_in_vcenter:
            return targets

        names = [Server.get(x).name for x in not_in_vcenter if Server.get(x)]
        box = QMessageBox(parent)
        box.setWindowTitle("VM no encontrada en vCenter")
        box.setText(
            f"La accion '{action}' requiere que la VM exista en vCenter.\n"
            f"{len(not_in_vcenter)} servidor(es) figuran fuera de vCenter:\n"
            + ", ".join(names[:10])
            + ("..." if len(names) > 10 else "")
            + "\n\nQue deseas hacer?"
        )
        btn_only_vc = box.addButton(f"Solo los {len(in_vcenter)} en vCenter", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("Cancelar", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_cancel:
            return None
        if clicked == btn_only_vc:
            return in_vcenter
        return None

    def _build_job_local_override(self, server_id):
        cfg = self.server_local_credentials.get(server_id) or {}
        username = (cfg.get("username") or "").strip()
        password = cfg.get("password") or ""
        if not username or not password:
            return None

        service = f"patching_portal::job_guest::{uuid4().hex}"
        save_credential(service, username, password)
        return {
            "type": "local",
            "is_local": True,
            "username": username,
            "service": service,
        }

    @staticmethod
    def _persist_server_guest_override(server_id, override):
        if not server_id:
            return
        if override:
            try:
                database.execute(
                    "UPDATE servers SET guest_override_type=?, guest_override_domain=?, "
                    "guest_override_username=?, guest_override_service=? WHERE id=?",
                    [
                        override.get("type") or "local",
                        override.get("domain") or "",
                        override.get("username") or "",
                        override.get("service") or "",
                        server_id,
                    ],
                )
            except Exception:
                # Compatibilidad con DB antiguas o solo-lectura: el override permanece en el job.
                pass
            return
        # Si no hay override en este job, no borrar automaticamente lo ultimo configurado.

    def on_schedule(self):
        if not self.selected_servers:
            QMessageBox.warning(self, "Programar", "No hay servidores seleccionados.")
            return

        action = self.cmb_action.currentText()
        when = self.dt_when.dateTime().toPython()

        if when < datetime.now() + timedelta(minutes=1):
            QMessageBox.warning(self, "Programar", "La hora debe ser al menos ~5 minutos en el futuro.")
            return

        targets = list(self.selected_servers)
        guest_action = action in {"Aplicar KB(s)", "Copiar KB(s)"}
        powercli_action = guest_action or action in VM_ONLY_ACTIONS

        if powercli_action:
            targets = self._filter_virtual_targets(targets, action, self)
            if targets is None:
                return
            if not targets:
                QMessageBox.warning(self, "Programar", "No hay servidores virtuales entre los seleccionados.")
                return

            targets = self._filter_vcenter_targets(targets, action, self)
            if targets is None:
                return
            if not targets:
                QMessageBox.warning(self, "Programar", "No hay servidores en vCenter entre los seleccionados.")
                return

        if action in RESTRICTED_ACTIONS:
            blocked = []
            for sid in targets:
                allowed, reason = check_action_allowed(action, sid)
                if not allowed:
                    server = Server.get(sid)
                    blocked.append(f"- {server.name if server else sid}:\n  {reason}")
            if blocked:
                QMessageBox.critical(
                    self,
                    "Fuera de ventana de mantenimiento",
                    f"No se puede programar '{action}' para los siguientes servidores:\n\n"
                    + "\n".join(blocked[:8])
                    + ("\n..." if len(blocked) > 8 else "")
                    + "\n\nAjusta las ventanas en la pestana 'Mantenimiento'.",
                )
                return

        if guest_action and not self.selected_kbs:
            QMessageBox.warning(self, "Programar", "Debes seleccionar al menos un KB.")
            return

        if guest_action:
            self._save_local_credential_for_selected_server(silent=True)
            invalid_local = []
            for sid, cfg in self.server_local_credentials.items():
                if sid not in targets:
                    continue
                if not (cfg.get("username") and cfg.get("password")):
                    server = Server.get(sid)
                    invalid_local.append(server.name if server else str(sid))
            if invalid_local:
                QMessageBox.warning(
                    self,
                    "Credenciales locales",
                    "Hay credenciales locales incompletas para:\n"
                    + ", ".join(invalid_local)
                    + "\nCompleta usuario y contrasena o elimina la configuracion.",
                )
                return

            missing = self._validate_credentials(targets)
            if missing:
                reply = QMessageBox.question(
                    self,
                    "Credenciales faltantes",
                    "No hay credenciales guardadas para los dominios:\n"
                    + ", ".join(missing)
                    + "\n\nLos jobs para esos servidores podrian fallar. Programar de todas formas?",
                )
                if reply != QMessageBox.Yes:
                    return

        base_params = {}
        if action == "Crear Snapshot":
            if self.txt_snap_name.text().strip():
                base_params["snapshot_name"] = self.txt_snap_name.text().strip()
            if self.txt_snap_desc.text().strip():
                base_params["description"] = self.txt_snap_desc.text().strip()
        if guest_action:
            base_params["kbs"] = self.selected_kbs
            base_params["execution_method"] = server_ops.METHOD_POWERCLI
            if self.initial_batch_id:
                base_params["batch_id"] = self.initial_batch_id
        if action == "Aplicar KB(s)":
            base_params["auto_reboot"] = self.chk_auto_reboot.isChecked()
        if action == "Copiar KB(s)" and self.source_job_id:
            base_params["source_job_id"] = self.source_job_id

        created = 0
        local_overrides_count = 0
        for sid in targets:
            params = dict(base_params)
            if guest_action:
                override = self._build_job_local_override(sid)
                if override:
                    params["guest_credential_override"] = override
                    local_overrides_count += 1
                self._persist_server_guest_override(sid, override)

            Job(
                server_id=sid,
                batch_id=self.initial_batch_id,
                action_type=action,
                executor_method=params.get("execution_method"),
                parameters=params,
                scheduled_time=when,
                status="pendiente",
                progress_pct=0,
                status_detail="Pendiente por ejecutar.",
            ).save()
            created += 1

        message = f"{created} trabajo(s) programado(s)."
        if guest_action:
            message += "\nKB(s): " + ", ".join(k["kb_number"] for k in self.selected_kbs)
            message += f"\nMetodo: {server_ops.method_label(server_ops.METHOD_POWERCLI)}"
            message += f"\nOverride local por servidor: {local_overrides_count}"
            if self.initial_batch_id:
                message += f"\nLote KB: #{self.initial_batch_id}"
        if action == "Aplicar KB(s)":
            message += f"\nReinicio automatico: {'si' if self.chk_auto_reboot.isChecked() else 'no'}"
        QMessageBox.information(self, "Programar", message)
        self.accept()

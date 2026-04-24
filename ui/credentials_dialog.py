from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QWidget,
    QFormLayout,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QGroupBox,
    QMessageBox,
    QHBoxLayout,
    QComboBox,
    QLabel,
)

from core import database
from core import server_ops
from core import vcenter_client
from core.credential_manager import get_credential, save_credential


DOMAINS = ["NA", "vwmext", "R02"]


class _TestWorker(QThread):
    finished_test = Signal(bool, str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            ok, msg = self._fn(*self._args, **self._kwargs)
            self.finished_test.emit(bool(ok), str(msg))
        except Exception as exc:
            self.finished_test.emit(False, f"Excepcion: {exc}")


class CredentialsDialog(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None

        layout = QVBoxLayout(self)

        self.domain_fields = {}
        for domain in DOMAINS:
            group = QGroupBox(f"Dominio {domain}")
            form = QFormLayout(group)
            user_edit = QLineEdit()
            user_edit.setPlaceholderText("usuario (sin DOMINIO\\)")
            pass_edit = QLineEdit()
            pass_edit.setEchoMode(QLineEdit.Password)
            form.addRow("Usuario:", user_edit)
            form.addRow("Contrasena:", pass_edit)
            self.domain_fields[domain] = (user_edit, pass_edit)
            layout.addWidget(group)

        vgroup = QGroupBox("vCenter")
        vform = QFormLayout(vgroup)
        self.vc_host = QLineEdit()
        self.vc_host.setPlaceholderText("vcenter.vwm.na.vwg")
        self.vc_user = QLineEdit()
        self.vc_user.setPlaceholderText("administrator@vsphere.local")
        self.vc_pass = QLineEdit()
        self.vc_pass.setEchoMode(QLineEdit.Password)
        vform.addRow("Hostname:", self.vc_host)
        vform.addRow("Usuario:", self.vc_user)
        vform.addRow("Contrasena:", self.vc_pass)
        layout.addWidget(vgroup)

        btn_row = QHBoxLayout()
        self.btn_save = QPushButton("Guardar")
        self.btn_test_vc = QPushButton("Probar vCenter")
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_test_vc)
        layout.addLayout(btn_row)

        test_group = QGroupBox("Probar credenciales de dominio via PowerCLI")
        test_form = QFormLayout(test_group)
        self.cmb_test_domain = QComboBox()
        self.cmb_test_domain.addItems(DOMAINS)
        self.txt_test_target = QLineEdit()
        self.txt_test_target.setPlaceholderText("Nombre o IP de la VM en vCenter")
        self.btn_test_domain = QPushButton("Probar conectividad guest")
        test_form.addRow("Dominio:", self.cmb_test_domain)
        test_form.addRow("VM destino:", self.txt_test_target)
        test_form.addRow(self.btn_test_domain)
        layout.addWidget(test_group)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.btn_save.clicked.connect(self.on_save)
        self.btn_test_vc.clicked.connect(self.on_test_vcenter)
        self.btn_test_domain.clicked.connect(self.on_test_domain)

        self._load_existing()

    def _load_existing(self):
        for domain, (user_edit, pass_edit) in self.domain_fields.items():
            row = database.fetch_one("SELECT username FROM credentials WHERE domain=?", [domain])
            if row and row.get("username"):
                user_edit.setText(row["username"])
                password = get_credential(f"patching_portal::{domain}", row["username"]) or ""
                pass_edit.setText(password)

        vc = database.fetch_one("SELECT * FROM vcenter LIMIT 1")
        if vc:
            self.vc_host.setText(vc.get("hostname") or "")
            self.vc_user.setText(vc.get("username") or "")
            if vc.get("username"):
                password = get_credential("patching_portal::vcenter", vc["username"]) or ""
                self.vc_pass.setText(password)

    def _save_values(self, show_message=True):
        for domain, (user_edit, pass_edit) in self.domain_fields.items():
            username = user_edit.text().strip()
            password = pass_edit.text()
            if not username:
                continue
            save_credential(f"patching_portal::{domain}", username, password)
            existing = database.fetch_one("SELECT id FROM credentials WHERE domain=?", [domain])
            if existing:
                database.execute("UPDATE credentials SET username=? WHERE domain=?", [username, domain])
            else:
                database.execute(
                    "INSERT INTO credentials (domain, username, password) VALUES (?, ?, ?)",
                    [domain, username, ""],
                )

        host = self.vc_host.text().strip()
        vuser = self.vc_user.text().strip()
        vpass = self.vc_pass.text()
        if host and vuser:
            save_credential("patching_portal::vcenter", vuser, vpass)
            existing = database.fetch_one("SELECT id FROM vcenter LIMIT 1")
            if existing:
                database.execute(
                    "UPDATE vcenter SET hostname=?, username=?, password=? WHERE id=?",
                    [host, vuser, "", existing["id"]],
                )
            else:
                database.execute(
                    "INSERT INTO vcenter (hostname, username, password) VALUES (?, ?, ?)",
                    [host, vuser, ""],
                )

        if show_message:
            QMessageBox.information(self, "Credenciales", "Credenciales guardadas correctamente.")

    def on_save(self):
        self._save_values(show_message=True)

    def on_test_vcenter(self):
        if not (self.vc_host.text().strip() and self.vc_user.text().strip() and self.vc_pass.text()):
            QMessageBox.warning(
                self,
                "Probar vCenter",
                "Completa hostname, usuario y contrasena primero.\n"
                "(Si acabas de escribirlas, presiona Guardar antes de probar.)",
            )
            return
        self._save_values(show_message=False)
        self._set_busy(True, "Conectando a vCenter... (puede tardar hasta 60s)")
        self._worker = _TestWorker(vcenter_client.test_connection)
        self._worker.finished_test.connect(self._on_test_result_vc)
        self._worker.start()

    def _on_test_result_vc(self, ok, msg):
        self._set_busy(False)
        if ok:
            QMessageBox.information(self, "vCenter", f"Conexion exitosa.\n\n{msg}")
        else:
            QMessageBox.critical(self, "vCenter", f"Error:\n\n{msg}")

    def on_test_domain(self):
        target = self.txt_test_target.text().strip()
        domain = self.cmb_test_domain.currentText()
        if not target:
            QMessageBox.warning(self, "Probar dominio", "Indica una VM destino.")
            return
        user_edit, pass_edit = self.domain_fields[domain]
        if not (user_edit.text().strip() and pass_edit.text()):
            QMessageBox.warning(
                self,
                "Probar dominio",
                f"Completa usuario y contrasena del dominio {domain} primero.\n"
                "(Si acabas de escribirlas, presiona Guardar antes de probar.)",
            )
            return
        self._save_values(show_message=False)
        payload = {
            "name": target,
            "ip": target,
            "domain": domain,
            "is_virtual": True,
        }
        self._set_busy(True, f"Probando {target} via PowerCLI con credenciales de {domain}...")
        self._worker = _TestWorker(server_ops.test_connectivity, payload, server_ops.METHOD_POWERCLI)
        self._worker.finished_test.connect(self._on_test_result_domain)
        self._worker.start()

    def _on_test_result_domain(self, ok, msg):
        self._set_busy(False)
        if ok:
            QMessageBox.information(self, "Conectividad", f"OK.\n\n{msg}")
        else:
            QMessageBox.critical(self, "Conectividad", f"Fallo:\n\n{msg}")

    def _set_busy(self, busy, msg=""):
        for widget in [
            self.btn_save,
            self.btn_test_vc,
            self.btn_test_domain,
        ]:
            widget.setEnabled(not busy)
        self.lbl_status.setText(msg if busy else "")

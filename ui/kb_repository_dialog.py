from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget
)

from models.kb import KB
from ui.ui_components import enable_responsive_window, make_window_scrollable


OS_VERSIONS = ["2016", "2019", "2022", "2025"]


class AddKBDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Agregar KB")
        enable_responsive_window(
            self,
            preferred_width=520,
            preferred_height=260,
            min_width=420,
            min_height=220,
            width_ratio=0.80,
            height_ratio=0.80,
        )
        layout = QFormLayout(self)

        self.cmb_os = QComboBox()
        self.cmb_os.addItems(OS_VERSIONS)
        self.txt_kb = QLineEdit()
        self.txt_kb.setPlaceholderText("Ej. KB5034441")

        self.txt_path = QLineEdit()
        self.txt_path.setPlaceholderText(
            "Ruta local (C:\\KBs\\KB.msu) o UNC (\\\\servidor\\share\\KB.msu)"
        )
        btn_local = QPushButton("Examinar local...")
        btn_local.clicked.connect(self.on_browse_local)
        btn_unc = QPushButton("Examinar share UNC...")
        btn_unc.clicked.connect(self.on_browse_unc)

        path_row = QHBoxLayout()
        path_row.addWidget(self.txt_path)
        path_row.addWidget(btn_local)
        path_row.addWidget(btn_unc)
        path_container = QWidget()
        path_container.setLayout(path_row)

        self.chk_all_require = QCheckBox("Todos los KBs del portal se consideran con reinicio posterior")
        self.chk_all_require.setChecked(True)
        self.chk_all_require.setEnabled(False)

        layout.addRow("Version SO:", self.cmb_os)
        layout.addRow("Numero KB:", self.txt_kb)
        layout.addRow("Ruta .msu:", path_container)
        layout.addRow(self.chk_all_require)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.on_accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        make_window_scrollable(self)

    def on_browse_local(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Seleccionar .msu", "", "MSU (*.msu);;Todos (*.*)"
        )
        if path:
            self.txt_path.setText(path)

    def on_browse_unc(self):
        unc_path, ok = QInputDialog.getText(
            self,
            "Ruta UNC del share",
            "Escribe la ruta UNC del share donde estan los KBs:\n"
            "Ejemplo: \\\\SERVIDOR\\Parches",
            text="\\\\",
        )
        if not ok or not unc_path.strip():
            return

        unc_path = unc_path.strip()
        try:
            path, _ = QFileDialog.getOpenFileName(
                self,
                f"Seleccionar .msu en {unc_path}",
                unc_path,
                "MSU (*.msu);;Todos (*.*)",
            )
            if path:
                self.txt_path.setText(path)
        except Exception as e:
            QMessageBox.warning(
                self,
                "Share UNC",
                f"No se pudo abrir el explorador en {unc_path}.\n"
                f"Error: {e}\n\n"
                "Puedes escribir la ruta completa manualmente en el campo.",
            )
            self.txt_path.setText(unc_path + "\\")

    def on_accept(self):
        if not self.txt_kb.text().strip():
            QMessageBox.warning(self, "Agregar KB", "El numero de KB es obligatorio.")
            return
        if not self.txt_path.text().strip():
            QMessageBox.warning(self, "Agregar KB", "La ruta del archivo es obligatoria.")
            return
        self.accept()

    def get_data(self):
        return {
            "os_version": self.cmb_os.currentText(),
            "kb_number": self.txt_kb.text().strip().upper(),
            "file_path": self.txt_path.text().strip(),
        }


class KBRepositoryDialog(QDialog):
    def __init__(self, parent=None, picker_mode=False):
        super().__init__(parent)
        self._picker_mode = picker_mode
        self.selected_for_job = []
        self._kb_order = {}

        self.setWindowTitle(
            "Elegir KBs para el job" if self._picker_mode else "Repositorio de KBs"
        )
        enable_responsive_window(
            self,
            preferred_width=1120,
            preferred_height=760,
            min_width=760,
            min_height=520,
            width_ratio=0.96,
            height_ratio=0.94,
        )

        main_layout = QHBoxLayout(self)

        left = QVBoxLayout()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["KB / Version SO"])
        self.tree.setMinimumWidth(320)
        self.tree.setSelectionMode(
            QAbstractItemView.ExtendedSelection
            if self._picker_mode else QAbstractItemView.SingleSelection
        )
        left.addWidget(self.tree)

        btn_row = QHBoxLayout()
        self.btn_add = QPushButton("Agregar KB")
        self.btn_delete = QPushButton("Eliminar KB")
        btn_row.addWidget(self.btn_add)
        btn_row.addWidget(self.btn_delete)
        left.addLayout(btn_row)

        self.btn_select = QPushButton("Usar seleccionados")
        self.btn_select.setVisible(self._picker_mode)
        left.addWidget(self.btn_select)

        right = QVBoxLayout()

        self.gb_detail = QGroupBox("Detalle del KB seleccionado")
        detail_layout = QFormLayout(self.gb_detail)

        self.lbl_kb_num = QLabel("-")
        self.lbl_os = QLabel("-")
        self.lbl_path = QLabel("-")
        self.lbl_path.setWordWrap(True)

        detail_layout.addRow("Numero:", self.lbl_kb_num)
        detail_layout.addRow("SO:", self.lbl_os)
        detail_layout.addRow("Ruta:", self.lbl_path)
        right.addWidget(self.gb_detail)

        self.gb_job_config = QGroupBox("Configuracion para este job")
        config_layout = QVBoxLayout(self.gb_job_config)
        order_row = QHBoxLayout()
        self.spn_order = QSpinBox()
        self.spn_order.setMinimum(1)
        self.spn_order.setMaximum(99)
        order_row.addWidget(QLabel("Orden de instalacion:"))
        order_row.addWidget(self.spn_order)
        order_row.addStretch()
        config_layout.addLayout(order_row)
        config_layout.addWidget(QLabel(
            "Selecciona uno o varios KBs en el arbol. Si no ajustas el orden, se tomara el orden de seleccion."
        ))
        self.gb_job_config.setVisible(self._picker_mode)
        right.addWidget(self.gb_job_config)

        note = QLabel(
            "Las rutas UNC (\\\\servidor\\share\\KB.msu) son validas.\n"
            "El reinicio automatico ya no se define por KB: se elige al programar el job."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #57606a; font-size: 11px;")
        right.addWidget(note)
        right.addStretch()

        main_layout.addLayout(left, 2)
        main_layout.addLayout(right, 1)

        self.btn_add.clicked.connect(self.on_add)
        self.btn_delete.clicked.connect(self.on_delete)
        self.btn_select.clicked.connect(self.on_select)
        self.tree.itemClicked.connect(self.on_item_clicked)

        self._reload_tree()
        make_window_scrollable(self)

    def _reload_tree(self):
        self.tree.clear()
        for os_v in OS_VERSIONS:
            root = QTreeWidgetItem([f"Windows Server {os_v}"])
            root.setData(0, Qt.UserRole, {"type": "os", "os": os_v})
            for kb in KB.by_os(os_v):
                child = QTreeWidgetItem([kb.kb_number])
                child.setData(0, Qt.UserRole, {
                    "type": "kb",
                    "id": kb.id,
                    "os": kb.os_version,
                    "kb_number": kb.kb_number,
                    "file_path": kb.file_path,
                })
                root.addChild(child)
            self.tree.addTopLevelItem(root)
        self.tree.expandAll()

    def on_item_clicked(self, item, _col):
        data = item.data(0, Qt.UserRole) or {}
        if data.get("type") != "kb":
            self.lbl_kb_num.setText("-")
            self.lbl_os.setText("-")
            self.lbl_path.setText("-")
            return

        kb_id = data["id"]
        self.lbl_kb_num.setText(data.get("kb_number") or "-")
        self.lbl_os.setText(f"Windows Server {data.get('os')}" or "-")
        self.lbl_path.setText(data.get("file_path") or "(sin ruta)")

        if not self._picker_mode:
            return

        self.spn_order.blockSignals(True)
        self.spn_order.setValue(self._kb_order.get(kb_id, 1))
        self.spn_order.blockSignals(False)

        try:
            self.spn_order.valueChanged.disconnect()
        except Exception:
            pass

        self.spn_order.valueChanged.connect(
            lambda value, current_kb_id=kb_id: self._kb_order.__setitem__(current_kb_id, value)
        )

    def on_add(self):
        dlg = AddKBDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        data = dlg.get_data()
        KB(
            os_version=data["os_version"],
            kb_number=data["kb_number"],
            file_path=data["file_path"],
            requires_reboot=True,
        ).save()
        self._reload_tree()

    def on_delete(self):
        item = self.tree.currentItem()
        if not item:
            QMessageBox.warning(self, "Eliminar", "Selecciona un KB primero.")
            return
        data = item.data(0, Qt.UserRole) or {}
        if data.get("type") != "kb":
            QMessageBox.warning(self, "Eliminar", "Selecciona un KB, no una categoria de SO.")
            return
        reply = QMessageBox.question(
            self,
            "Confirmar",
            f"Eliminar {data['kb_number']} de Windows Server {data['os']}?",
        )
        if reply != QMessageBox.Yes:
            return
        KB.delete(data["id"])
        self._reload_tree()

    def on_select(self):
        if not self._picker_mode:
            return

        selected_items = [
            item for item in self.tree.selectedItems()
            if (item.data(0, Qt.UserRole) or {}).get("type") == "kb"
        ]

        if not selected_items:
            current = self.tree.currentItem()
            current_data = current.data(0, Qt.UserRole) if current else {}
            if current_data and current_data.get("type") == "kb":
                selected_items = [current]

        if not selected_items:
            QMessageBox.warning(
                self,
                "Seleccion",
                "Selecciona al menos un KB en el arbol para usarlo en el job.",
            )
            return

        selected = []
        for default_order, item in enumerate(selected_items, start=1):
            data = item.data(0, Qt.UserRole) or {}
            kb_id = data["id"]
            selected.append({
                "id": kb_id,
                "kb_number": data["kb_number"],
                "file_path": data["file_path"],
                "os_version": data["os"],
                "order": self._kb_order.get(kb_id, default_order),
            })

        selected.sort(key=lambda entry: (entry["order"], entry["kb_number"]))
        self.selected_for_job = selected
        self.accept()

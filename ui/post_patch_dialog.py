from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ui.ui_components import enable_responsive_window
from ui.validation_panel import ValidationPanel


class PostPatchDialog(QWidget):
    """
    Compat wrapper.

    El flujo POST ahora esta centralizado en ValidationPanel para mantener
    inventario, verificacion y reinicio en PowerCLI/vCenter y en paralelo.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        enable_responsive_window(
            self,
            preferred_width=1200,
            preferred_height=760,
            min_width=760,
            min_height=520,
            width_ratio=0.96,
            height_ratio=0.94,
        )
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "La verificacion POST fue integrada al panel de Validacion "
            "(PowerCLI por vCenter, en paralelo)."
        ))
        layout.addWidget(ValidationPanel(self))

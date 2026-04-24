from PySide6.QtWidgets import QMainWindow, QTabWidget, QStatusBar

from core.scheduler import JobScheduler
from ui.credentials_dialog import CredentialsDialog
from ui.server_list_dialog import ServerListDialog
from ui.kb_repository_dialog import KBRepositoryDialog
from ui.kb_copy_panel import KBCopyPanel
from ui.logs_dialog import LogsDialog
from ui.maintenance_dialog import MaintenanceDialog
from ui.jobs_viewer_dialog import JobsViewerDialog
from ui.ui_components import enable_responsive_window, wrap_in_scroll_page
from ui.validation_panel import ValidationPanel


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Portal Interno de Parcheo")
        enable_responsive_window(
            self,
            preferred_width=1400,
            preferred_height=820,
            min_width=860,
            min_height=560,
            width_ratio=0.98,
            height_ratio=0.96,
        )

        self.scheduler = JobScheduler()
        self.scheduler.start_background(interval_seconds=1)

        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        self.tabs.addTab(
            wrap_in_scroll_page(
                CredentialsDialog(),
                "Credenciales y Conexiones",
                "Administra accesos de dominio y vCenter desde una vista ordenada.",
            ),
            "Credenciales",
        )
        self.tabs.addTab(
            wrap_in_scroll_page(
                ServerListDialog(),
                "Inventario de Servidores",
                "La pagina vuelve a manejar el desplazamiento principal para que la navegacion de bajada sea mas natural.",
            ),
            "Servidores",
        )
        self.tabs.addTab(
            wrap_in_scroll_page(
                MaintenanceDialog(),
                "Ventanas de Mantenimiento",
                "Consulta el calendario operativo y ajusta las ventanas activas sin perder visibilidad del estado.",
            ),
            "Mantenimiento",
        )
        self.tabs.addTab(
            wrap_in_scroll_page(
                KBRepositoryDialog(picker_mode=False),
                "Repositorio de KBs",
                "Organiza los paquetes disponibles por version de Windows Server y reutilizalos al programar jobs.",
            ),
            "Repositorio KB",
        )
        self.tabs.addTab(
            wrap_in_scroll_page(
                KBCopyPanel(),
                "Distribucion de KBs",
                "Supervisa lotes, copias, verificaciones y archivos locales con un scroll principal consistente.",
            ),
            "Copia de KB",
        )
        self.tabs.addTab(
            wrap_in_scroll_page(
                JobsViewerDialog(),
                "Seguimiento de Jobs",
                "Revisa ejecuciones, acelera pendientes y entra al detalle operativo desde una interfaz mas clara.",
            ),
            "Jobs",
        )
        self.tabs.addTab(
            wrap_in_scroll_page(
                ValidationPanel(),
                "Validacion PRE y POST",
                "Centraliza la evidencia de parcheo, reinicios y estado objetivo de cada servidor con filtros por campo.",
            ),
            "Validacion",
        )
        self.tabs.addTab(
            wrap_in_scroll_page(
                LogsDialog(),
                "Bitacora Operativa",
                "Explora eventos del portal, filtra por columna y exporta solo lo que necesitas.",
            ),
            "Logs",
        )

        self.tabs.setDocumentMode(True)

        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Listo")

    def closeEvent(self, event):
        try:
            self.scheduler.stop_background()
        except Exception:
            pass
        super().closeEvent(event)

import sys
import os

from PySide6.QtWidgets import QApplication

from core.database import init_db
from ui.main_window import MainWindow

LIGHT_STYLESHEET = """
QWidget {
    background-color: #eff4f8;
    color: #1f2933;
    font-family: 'Segoe UI Variable Text', 'Segoe UI', Arial, sans-serif;
    font-size: 13px;
}
QWidget[pageShell="true"],
QWidget[pageCanvas="true"],
QWidget[pageBody="true"] {
    background: transparent;
}
QMainWindow {
    background-color: #e7eef5;
}
QScrollArea,
QScrollArea > QWidget > QWidget {
    background: transparent;
    border: none;
}
QFrame[heroCard="true"] {
    background: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 1,
        stop: 0 #f7fbff,
        stop: 0.55 #fefcf5,
        stop: 1 #eef7ff
    );
    border: 1px solid #d7e2ec;
    border-radius: 18px;
}
QLabel[heroTitle="true"] {
    font-size: 26px;
    font-weight: 700;
    color: #12344d;
    background: transparent;
}
QLabel[heroDescription="true"] {
    color: #486581;
    font-size: 13px;
    background: transparent;
}
QFrame[card="true"] {
    background-color: #ffffff;
    border: 1px solid #d7e2ec;
    border-radius: 16px;
}
QLabel[cardTitle="true"] {
    font-size: 15px;
    font-weight: 700;
    color: #102a43;
    background: transparent;
}
QLabel[cardDescription="true"] {
    color: #627d98;
    background: transparent;
}
QTabWidget::pane {
    border: none;
    background: transparent;
}
QTabBar::tab {
    background-color: #dde7f0;
    color: #52667a;
    padding: 11px 18px;
    border: none;
    margin-right: 6px;
    margin-top: 4px;
    border-radius: 12px;
}
QTabBar::tab:selected {
    background-color: #ffffff;
    color: #12344d;
    border: 1px solid #d7e2ec;
    font-weight: 600;
}
QTabBar::tab:hover:!selected {
    color: #12344d;
    background-color: #edf3f8;
}
QPushButton {
    background-color: #ffffff;
    color: #16324f;
    border: 1px solid #cdd9e4;
    border-radius: 10px;
    padding: 7px 14px;
    min-height: 30px;
}
QPushButton:hover {
    background-color: #eef6ff;
    border-color: #0f6cbd;
    color: #16324f;
}
QPushButton:pressed {
    background-color: #dbeafe;
}
QPushButton:disabled {
    color: #90a4b8;
    border-color: #d7e2ec;
    background-color: #f5f7fa;
}
QTableView {
    background-color: #ffffff;
    alternate-background-color: #f7fafc;
    color: #1f2933;
    gridline-color: #e3ebf3;
    border: 1px solid #d7e2ec;
    border-radius: 14px;
    selection-background-color: #0f6cbd;
    selection-color: #ffffff;
}
QTableView::item {
    padding: 6px 8px;
}
QTableView::item:selected {
    background-color: #0f6cbd;
    color: #ffffff;
}
QHeaderView {
    background: transparent;
}
QHeaderView::section {
    background-color: #f3f7fb;
    color: #486581;
    padding: 8px 10px;
    border: none;
    border-right: 1px solid #e1e8ef;
    border-bottom: 1px solid #d7e2ec;
    font-weight: 600;
    font-size: 11px;
}
QLineEdit {
    background-color: #ffffff;
    color: #1f2933;
    border: 1px solid #d7e2ec;
    border-radius: 12px;
    padding: 6px 10px;
    selection-background-color: #0f6cbd;
    selection-color: #ffffff;
}
QLineEdit:focus {
    border-color: #0f6cbd;
}
QLineEdit:disabled {
    color: #90a4b8;
    background-color: #f5f7fa;
}
QLineEdit[tableFilter="true"] {
    min-height: 24px;
    padding: 4px 8px;
    border-radius: 8px;
    font-size: 11px;
    background-color: #f8fbfd;
}
QComboBox {
    background-color: #ffffff;
    color: #1f2933;
    border: 1px solid #d7e2ec;
    border-radius: 12px;
    padding: 6px 10px;
    min-height: 30px;
}
QComboBox:focus {
    border-color: #0f6cbd;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background-color: #ffffff;
    border: 1px solid #d7e2ec;
    color: #1f2933;
    selection-background-color: #0f6cbd;
    selection-color: #ffffff;
}
QDateTimeEdit {
    background-color: #ffffff;
    color: #1f2933;
    border: 1px solid #d7e2ec;
    border-radius: 12px;
    padding: 6px 10px;
    min-height: 30px;
}
QDateTimeEdit:focus {
    border-color: #0f6cbd;
}
QDateTimeEdit::drop-down {
    border: none;
    width: 22px;
}
QGroupBox {
    background-color: #ffffff;
    border: 1px solid #d7e2ec;
    border-radius: 14px;
    margin-top: 18px;
    padding: 16px 12px 12px 12px;
    font-weight: 700;
    color: #486581;
    font-size: 12px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 8px;
    color: #486581;
    background-color: #ffffff;
}
QLabel {
    color: #1f2933;
    background-color: transparent;
}
QStatusBar {
    background-color: #eff4f8;
    color: #52667a;
    border-top: 1px solid #d7e2ec;
    font-size: 12px;
}
QScrollBar:vertical {
    background: #e7eef5;
    width: 12px;
    border: none;
    margin: 2px;
    border-radius: 6px;
}
QScrollBar::handle:vertical {
    background: #b8c7d6;
    border-radius: 6px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #0f6cbd;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar:horizontal {
    background: #e7eef5;
    height: 12px;
    border: none;
    margin: 2px;
    border-radius: 6px;
}
QScrollBar::handle:horizontal {
    background: #b8c7d6;
    border-radius: 6px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover {
    background: #0f6cbd;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QTreeWidget {
    background-color: #ffffff;
    color: #1f2933;
    border: 1px solid #d7e2ec;
    border-radius: 12px;
}
QTreeWidget::item {
    padding: 6px 8px;
}
QTreeWidget::item:selected {
    background-color: #0f6cbd;
    color: #ffffff;
}
QTreeWidget::item:hover {
    background-color: #eef6ff;
}
QListWidget {
    background-color: #ffffff;
    color: #1f2933;
    border: 1px solid #d7e2ec;
    border-radius: 12px;
}
QListWidget::item {
    padding: 6px 8px;
}
QListWidget::item:selected {
    background-color: #0f6cbd;
    color: #ffffff;
}
QListWidget::item:hover {
    background-color: #eef6ff;
}
QTextEdit {
    background-color: #ffffff;
    color: #1f2933;
    border: 1px solid #d7e2ec;
    border-radius: 12px;
    padding: 8px;
    font-family: 'Consolas', 'Courier New', monospace;
    font-size: 12px;
}
QCheckBox {
    color: #1f2933;
    spacing: 8px;
    background-color: transparent;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border: 2px solid #cdd9e4;
    border-radius: 4px;
    background-color: #ffffff;
}
QCheckBox::indicator:checked {
    background-color: #0f6cbd;
    border-color: #0f6cbd;
}
QCheckBox::indicator:hover {
    border-color: #0f6cbd;
}
QSpinBox {
    background-color: #ffffff;
    color: #1f2933;
    border: 1px solid #d7e2ec;
    border-radius: 12px;
    padding: 6px 10px;
    min-height: 30px;
}
QSpinBox:focus {
    border-color: #0f6cbd;
}
QSpinBox::up-button, QSpinBox::down-button {
    background-color: #f3f7fb;
    border: none;
    border-left: 1px solid #d7e2ec;
    width: 18px;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background-color: #e8f1fb;
}
QDialog {
    background-color: #eff4f8;
    color: #1f2933;
}
QMessageBox {
    background-color: #ffffff;
    color: #1f2933;
}
QMessageBox QLabel {
    color: #1f2933;
    min-width: 300px;
    background-color: transparent;
}
QMessageBox QPushButton {
    min-width: 80px;
}
QCalendarWidget {
    background-color: #ffffff;
    color: #1f2933;
}
QCalendarWidget QToolButton {
    background-color: #f3f7fb;
    color: #1f2933;
    border: none;
    border-radius: 8px;
    padding: 4px;
}
QCalendarWidget QAbstractItemView {
    background-color: #ffffff;
    color: #1f2933;
    selection-background-color: #0f6cbd;
    selection-color: #ffffff;
}
QSplitter::handle {
    background-color: #d7e2ec;
}
QSplitter::handle:vertical {
    height: 8px;
}
QSplitter::handle:horizontal {
    width: 8px;
}
"""


def main():
    init_db()

    app = QApplication(sys.argv)
    app.setApplicationName("Portal Interno de Parcheo")
    app.setStyleSheet(LIGHT_STYLESHEET)

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    main()

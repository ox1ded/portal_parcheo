from datetime import datetime
from core import database


def get_active_window(server_id: int = None):
    """
    Devuelve la ventana de mantenimiento activa en este momento para el servidor dado,
    o cualquier ventana activa global si server_id es None.
    Devuelve el dict de la fila o None si no hay ninguna activa ahora.
    """
    now = datetime.now().isoformat(sep=" ", timespec="seconds")

    if server_id is not None:
        row = database.fetch_one(
            "SELECT mw.* FROM maintenance_windows mw "
            "JOIN servers s ON s.maintenance_window_id = mw.id "
            "WHERE s.id = ? AND mw.start_datetime <= ? AND mw.end_datetime >= ?",
            [server_id, now, now],
        )
        if row:
            return row

    # Si no hay asignada al servidor, busca cualquier ventana activa ahora
    row = database.fetch_one(
        "SELECT * FROM maintenance_windows "
        "WHERE start_datetime <= ? AND end_datetime >= ? "
        "ORDER BY start_datetime DESC LIMIT 1",
        [now, now],
    )
    return row


def is_within_maintenance(server_id: int = None) -> bool:
    """Devuelve True si ahora mismo hay una ventana de mantenimiento activa."""
    return get_active_window(server_id) is not None


def window_for_server(server_id: int):
    """
    Devuelve (name, start_datetime, end_datetime) de la ventana asignada al servidor,
    sin importar si está activa ahora o no.
    """
    row = database.fetch_one(
        "SELECT mw.* FROM maintenance_windows mw "
        "JOIN servers s ON s.maintenance_window_id = mw.id "
        "WHERE s.id = ?",
        [server_id],
    )
    return row


def format_window(row: dict) -> str:
    """Formatea una fila de maintenance_windows para mostrar en UI."""
    if not row:
        return "(sin ventana asignada)"
    return f"{row.get('name')} | {row.get('start_datetime')} → {row.get('end_datetime')}"


def check_action_allowed(action_type: str, server_id: int = None):
    """
    Verifica si una acción está permitida según la ventana de mantenimiento.
    
    Reglas:
    - Snapshots (crear/borrar): SIEMPRE permitidos, sin restricción de horario.
    - Aplicar KB y Reinicio: SOLO dentro de ventana de mantenimiento activa.
    - Consultas informativas: SIEMPRE permitidas.
    
    Devuelve (allowed: bool, reason: str).
    """
    UNRESTRICTED = {
        "Crear Snapshot",
        "Borrar Snapshot",
        "Consultar Último Boot",
        "Consultar Espacio C:",
        "Consultar Último KB",
    }

    RESTRICTED = {
        "Aplicar KB(s)",
        "Reinicio",
    }

    if action_type in UNRESTRICTED:
        return True, "Acción permitida sin restricción de horario."

    if action_type in RESTRICTED:
        if is_within_maintenance(server_id):
            window = get_active_window(server_id)
            return True, f"Dentro de ventana: {format_window(window)}"
        else:
            assigned = window_for_server(server_id)
            if assigned:
                return (
                    False,
                    f"Fuera de ventana de mantenimiento.\n"
                    f"Ventana asignada: {format_window(assigned)}\n"
                    f"Hora actual: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                )
            return (
                False,
                "El servidor no tiene ventana de mantenimiento asignada.\n"
                "Asígnala en la pestaña 'Mantenimiento' antes de aplicar KBs o reiniciar.",
            )

    # Acción no catalogada: permitida con advertencia
    return True, f"Acción '{action_type}' no tiene restricción de horario definida."
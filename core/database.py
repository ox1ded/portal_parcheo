import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "patching_portal.db")


SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS servers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        ip TEXT,
        domain TEXT,
        is_virtual BOOLEAN DEFAULT 0,
        in_vcenter BOOLEAN DEFAULT 0,
        vcenter_vm_name TEXT,
        guest_override_type TEXT,
        guest_override_domain TEXT,
        guest_override_username TEXT,
        guest_override_service TEXT,
        connection_method TEXT,
        last_check TIMESTAMP,
        maintenance_window_id INTEGER,
        os_full TEXT,
        os_version TEXT,
        manufacturer TEXT,
        model TEXT,
        last_boot TEXT,
        free_space_c TEXT,
        last_kb TEXT,
        last_snapshot_name TEXT,
        last_snapshot_created TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS credentials (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        domain TEXT UNIQUE NOT NULL,
        username TEXT,
        password TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS vcenter (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        hostname TEXT,
        username TEXT,
        password TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS maintenance_windows (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        start_datetime TEXT,
        end_datetime TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kb_repository (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        os_version TEXT NOT NULL,
        kb_number TEXT NOT NULL,
        file_path TEXT,
        requires_reboot BOOLEAN DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        server_id INTEGER,
        batch_id INTEGER,
        action_type TEXT NOT NULL,
        executor_method TEXT,
        external_run_id TEXT,
        parameters TEXT,
        scheduled_time TIMESTAMP,
        status TEXT DEFAULT 'pendiente',
        progress_pct REAL DEFAULT 0,
        status_detail TEXT,
        started_at TIMESTAMP,
        heartbeat_at TIMESTAMP,
        finished_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (server_id) REFERENCES servers(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        action TEXT,
        outcome TEXT,
        details TEXT,
        FOREIGN KEY (job_id) REFERENCES jobs(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pre_patch_data (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        server_id INTEGER,
        last_kb TEXT,
        last_kb_date TEXT,
        last_reboot TEXT,
        captured_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (job_id) REFERENCES jobs(id),
        FOREIGN KEY (server_id) REFERENCES servers(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS post_patch_data (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        server_id INTEGER,
        target_kb TEXT,
        target_kb_installed BOOLEAN DEFAULT 0,
        target_kb_install_date TEXT,
        install_state TEXT,
        install_log_path TEXT,
        install_message TEXT,
        install_exit_code INTEGER,
        install_started_at TIMESTAMP,
        install_finished_at TIMESTAMP,
        new_kbs TEXT,
        reboot_pending BOOLEAN DEFAULT 0,
        reboot_reasons TEXT,
        reboot_sent_at TIMESTAMP,
        reboot_completed_at TIMESTAMP,
        last_boot_post TEXT,
        verified_at TIMESTAMP,
        FOREIGN KEY (job_id) REFERENCES jobs(id),
        FOREIGN KEY (server_id) REFERENCES servers(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kb_copy_status (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        batch_id INTEGER,
        source_job_id INTEGER,
        server_id INTEGER,
        kb_number TEXT,
        file_name TEXT,
        remote_path TEXT,
        status TEXT,
        verification_state TEXT,
        message TEXT,
        present BOOLEAN DEFAULT 0,
        expected_bytes INTEGER,
        observed_bytes INTEGER,
        local_sha256 TEXT,
        remote_sha256 TEXT,
        progress_pct REAL DEFAULT 0,
        executor_method TEXT,
        last_progress_at TIMESTAMP,
        copied_at TIMESTAMP,
        verified_at TIMESTAMP,
        FOREIGN KEY (job_id) REFERENCES jobs(id),
        FOREIGN KEY (server_id) REFERENCES servers(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS server_kb_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        server_id INTEGER,
        file_name TEXT,
        kb_number TEXT,
        remote_path TEXT,
        size_bytes INTEGER,
        modified_at TEXT,
        present BOOLEAN DEFAULT 1,
        last_seen_at TIMESTAMP,
        last_copied_at TIMESTAMP,
        source_job_id INTEGER,
        FOREIGN KEY (server_id) REFERENCES servers(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kb_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        description TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kb_batch_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id INTEGER NOT NULL,
        kb_id INTEGER,
        kb_number TEXT NOT NULL,
        os_version TEXT,
        file_path TEXT,
        item_order INTEGER DEFAULT 1,
        FOREIGN KEY (batch_id) REFERENCES kb_batches(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kb_batch_targets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id INTEGER NOT NULL,
        server_id INTEGER NOT NULL,
        FOREIGN KEY (batch_id) REFERENCES kb_batches(id),
        FOREIGN KEY (server_id) REFERENCES servers(id)
    )
    """,
]


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db_cursor():
    conn = get_connection()
    try:
        cur = conn.cursor()
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with db_cursor() as cur:
        for stmt in SCHEMA_STATEMENTS:
            cur.execute(stmt)
    _migrate()


def _migrate():
    """Agrega columnas nuevas a tablas existentes si no existen (para bases ya creadas)."""
    existing_cols = {
        "servers": [
            ("in_vcenter", "BOOLEAN DEFAULT 0"),
            ("vcenter_vm_name", "TEXT"),
            ("guest_override_type", "TEXT"),
            ("guest_override_domain", "TEXT"),
            ("guest_override_username", "TEXT"),
            ("guest_override_service", "TEXT"),
            ("maintenance_window_id", "INTEGER"),
            ("os_full", "TEXT"), ("os_version", "TEXT"),
            ("manufacturer", "TEXT"), ("model", "TEXT"),
            ("last_boot", "TEXT"), ("free_space_c", "TEXT"), ("last_kb", "TEXT"),
            ("last_snapshot_name", "TEXT"), ("last_snapshot_created", "TEXT"),
        ],
        "jobs": [
            ("batch_id", "INTEGER"),
            ("executor_method", "TEXT"),
            ("external_run_id", "TEXT"),
            ("progress_pct", "REAL DEFAULT 0"),
            ("status_detail", "TEXT"),
            ("started_at", "TIMESTAMP"),
            ("heartbeat_at", "TIMESTAMP"),
            ("finished_at", "TIMESTAMP"),
        ],
        "maintenance_windows": [
            ("start_datetime", "TEXT"),
            ("end_datetime", "TEXT"),
        ],
        "post_patch_data": [
            ("reboot_reasons", "TEXT"),
            ("last_boot_post", "TEXT"),
            ("install_state", "TEXT"),
            ("install_log_path", "TEXT"),
            ("install_message", "TEXT"),
            ("install_exit_code", "INTEGER"),
            ("install_started_at", "TIMESTAMP"),
            ("install_finished_at", "TIMESTAMP"),
        ],
        "kb_copy_status": [
            ("batch_id", "INTEGER"),
            ("verification_state", "TEXT"),
            ("expected_bytes", "INTEGER"),
            ("observed_bytes", "INTEGER"),
            ("local_sha256", "TEXT"),
            ("remote_sha256", "TEXT"),
            ("progress_pct", "REAL DEFAULT 0"),
            ("executor_method", "TEXT"),
            ("last_progress_at", "TIMESTAMP"),
        ],
    }
    for table, cols in existing_cols.items():
        try:
            current = [r["name"] for r in fetch_all(f"PRAGMA table_info({table})")]
            for col_name, col_type in cols:
                if col_name not in current:
                    execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")
        except Exception:
            pass


def execute(query, params=None):
    with db_cursor() as cur:
        cur.execute(query, params or [])
        return cur.lastrowid


def fetch_all(query, params=None):
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(query, params or [])
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def fetch_one(query, params=None):
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(query, params or [])
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()

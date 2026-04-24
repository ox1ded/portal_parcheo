import json

from core import database


_GUEST_ACTIONS = ("Aplicar KB(s)", "Copiar KB(s)")


def _decode_params(parameters):
    try:
        data = json.loads(parameters) if parameters else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _normalize_override(raw):
    if not isinstance(raw, dict):
        return None
    username = (raw.get("username") or "").strip()
    if not username:
        return None
    return {
        "type": raw.get("type") or ("local" if raw.get("is_local") else ""),
        "is_local": bool(raw.get("is_local") or raw.get("type") == "local"),
        "domain": (raw.get("domain") or "").strip(),
        "username": username,
        # Mantener password vacio; server_ops lo resolvera desde service si aplica.
        "password": raw.get("password") or "",
        "service": (raw.get("service") or "").strip(),
    }


def override_from_job_row(job_row):
    if not job_row:
        return None
    params = _decode_params(job_row.get("parameters"))
    return _normalize_override(params.get("guest_credential_override"))


def resolve_server_override(server_id, preferred_job_id=None):
    if not server_id:
        return None

    # 1) Intentar el job seleccionado en la UI (si aplica al servidor).
    if preferred_job_id:
        job = database.fetch_one(
            "SELECT id, server_id, parameters FROM jobs WHERE id=?",
            [preferred_job_id],
        )
        if job and int(job.get("server_id") or 0) == int(server_id):
            override = override_from_job_row(job)
            if override:
                return override

    # 2) Configuracion persistente por servidor (ultima usada al programar).
    try:
        server_row = database.fetch_one(
            "SELECT guest_override_type, guest_override_domain, guest_override_username, guest_override_service "
            "FROM servers WHERE id=?",
            [server_id],
        )
    except Exception:
        server_row = None
    if server_row:
        stored = _normalize_override({
            "type": server_row.get("guest_override_type") or "",
            "is_local": (server_row.get("guest_override_type") or "").lower() == "local",
            "domain": server_row.get("guest_override_domain") or "",
            "username": server_row.get("guest_override_username") or "",
            "service": server_row.get("guest_override_service") or "",
        })
        if stored:
            return stored

    # 3) Fallback: ultimo job de copia/aplicacion con override para ese servidor.
    rows = database.fetch_all(
        "SELECT id, parameters FROM jobs "
        "WHERE server_id=? AND action_type IN (?, ?) "
        "ORDER BY id DESC LIMIT 30",
        [server_id, *_GUEST_ACTIONS],
    )
    for row in rows:
        override = override_from_job_row(row)
        if override:
            return override
    return None


def resolve_overrides_for_servers(server_ids, preferred_job_id=None):
    overrides = {}
    for server_id in server_ids or []:
        override = resolve_server_override(server_id, preferred_job_id=preferred_job_id)
        if override:
            overrides[server_id] = override
    return overrides

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime

from core import database
from core.server_ops import METHOD_POWERCLI, copy_file_detailed, method_label, normalize_method, run_script


REMOTE_KB_DIR = r"C:\Windows\Temp\portal_patches"
_VERIFY_POLL_SECONDS = 5


def _now():
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def extract_kb_number(text):
    match = re.search(r"(KB\d+)", (text or "").upper())
    return match.group(1) if match else ""


def build_remote_path(file_name_or_path):
    return f"{REMOTE_KB_DIR}\\{os.path.basename(file_name_or_path)}"


def _extract_json(stdout):
    for line in (stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return True, line
        if line.startswith("[") and line.endswith("]"):
            return True, line
    return False, ""


def _run_json_script(server, script_text, timeout=180, method=METHOD_POWERCLI, credential_override=None):
    ok, stdout, stderr = run_script(
        server,
        script_text,
        timeout=timeout,
        method=method,
        credential_override=credential_override,
    )
    if not ok:
        return False, stderr or stdout or "Error remoto", None
    found, payload = _extract_json(stdout)
    if not found:
        return False, f"Salida no parseable: {(stdout or '')[:300]}", None
    try:
        return True, "", json.loads(payload)
    except Exception as exc:
        return False, f"JSON invalido: {exc}", None


def _sha256_file(file_path):
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _estimate_timeout_seconds(size_bytes):
    size = max(0, int(size_bytes or 0))
    # Conservador para enlaces lentos/UNC:
    # base 45 min + 60 min por GB (tope 72h).
    timeout = (45 * 60) + int((size / float(1024 * 1024 * 1024)) * (60 * 60))
    return min(72 * 60 * 60, max(45 * 60, timeout))


def _progress_pct(observed_bytes, expected_bytes, cap=99):
    expected = int(expected_bytes or 0)
    observed = max(0, int(observed_bytes or 0))
    if expected <= 0:
        return 0
    return round(min(float(cap), (observed * 100.0) / expected), 1)


def get_remote_file_info(server, remote_path, method=METHOD_POWERCLI, credential_override=None):
    script = rf"""
$path = '{remote_path}'
if (Test-Path -LiteralPath $path) {{
    $item = Get-Item -LiteralPath $path -ErrorAction Stop
    [PSCustomObject]@{{
        Exists = $true
        Name = $item.Name
        Length = $item.Length
        Modified = $item.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')
        FullName = $item.FullName
    }} | ConvertTo-Json -Compress
}} else {{
    [PSCustomObject]@{{
        Exists = $false
        Name = ''
        Length = 0
        Modified = ''
        FullName = $path
    }} | ConvertTo-Json -Compress
}}
"""
    ok, msg, data = _run_json_script(
        server,
        script,
        timeout=60,
        method=method,
        credential_override=credential_override,
    )
    if not ok:
        return False, msg, {}
    return True, "", {
        "exists": bool(data.get("Exists")),
        "name": data.get("Name") or "",
        "length": int(data.get("Length") or 0),
        "modified": data.get("Modified") or "",
        "remote_path": data.get("FullName") or remote_path,
    }


def get_remote_file_hash(server, remote_path, method=METHOD_POWERCLI, credential_override=None):
    script = rf"""
$path = '{remote_path}'
if (-not (Test-Path -LiteralPath $path)) {{
    [PSCustomObject]@{{ Exists = $false; Hash = ''; Path = $path }} | ConvertTo-Json -Compress
    return
}}
$hash = Get-FileHash -LiteralPath $path -Algorithm SHA256 -ErrorAction Stop
[PSCustomObject]@{{ Exists = $true; Hash = $hash.Hash; Path = $path }} | ConvertTo-Json -Compress
"""
    ok, msg, data = _run_json_script(
        server,
        script,
        timeout=300,
        method=method,
        credential_override=credential_override,
    )
    if not ok:
        return False, msg, ""
    if not data.get("Exists"):
        return False, "El archivo remoto no existe.", ""
    return True, "", (data.get("Hash") or "").upper()


def list_remote_kb_files(server, method=METHOD_POWERCLI, credential_override=None):
    script = rf"""
$path = '{REMOTE_KB_DIR}'
if (-not (Test-Path -LiteralPath $path)) {{
    @() | ConvertTo-Json -Compress
    return
}}
Get-ChildItem -LiteralPath $path -File -Filter '*.msu' -ErrorAction SilentlyContinue |
    Sort-Object Name |
    Select-Object @{{
        N='Name';E={{$_.Name}}
    }},@{{
        N='Length';E={{$_.Length}}
    }},@{{
        N='Modified';E={{$_.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')}}
    }},@{{
        N='FullName';E={{$_.FullName}}
    }} |
    ConvertTo-Json -Compress
"""
    ok, msg, data = _run_json_script(
        server,
        script,
        timeout=120,
        method=method,
        credential_override=credential_override,
    )
    if not ok:
        return False, msg, []

    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        data = []

    files = []
    for item in data:
        file_name = item.get("Name") or ""
        files.append({
            "file_name": file_name,
            "kb_number": extract_kb_number(file_name),
            "remote_path": item.get("FullName") or build_remote_path(file_name),
            "size_bytes": int(item.get("Length") or 0),
            "modified_at": item.get("Modified") or "",
            "present": True,
        })
    return True, "", files


def sync_server_kb_inventory(server_id, files, source_job_id=None, replace_missing=False):
    now = _now()
    seen_paths = set()
    for item in files:
        remote_path = item.get("remote_path") or build_remote_path(item.get("file_name") or "")
        seen_paths.add(remote_path)
        row = database.fetch_one(
            "SELECT id, last_copied_at, source_job_id FROM server_kb_files WHERE server_id=? AND remote_path=?",
            [server_id, remote_path],
        )
        if row:
            last_copied_at = item.get("last_copied_at") or row.get("last_copied_at")
            database.execute(
                "UPDATE server_kb_files SET file_name=?, kb_number=?, remote_path=?, size_bytes=?, "
                "modified_at=?, present=?, last_seen_at=?, source_job_id=?, last_copied_at=? "
                "WHERE server_id=? AND remote_path=?",
                [
                    item.get("file_name") or os.path.basename(remote_path),
                    item.get("kb_number") or extract_kb_number(item.get("file_name") or remote_path),
                    remote_path,
                    int(item.get("size_bytes") or 0),
                    item.get("modified_at") or "",
                    1,
                    now,
                    source_job_id if source_job_id is not None else row.get("source_job_id"),
                    last_copied_at,
                    server_id,
                    remote_path,
                ],
            )
        else:
            database.execute(
                "INSERT INTO server_kb_files "
                "(server_id, file_name, kb_number, remote_path, size_bytes, modified_at, present, "
                "last_seen_at, last_copied_at, source_job_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    server_id,
                    item.get("file_name") or os.path.basename(remote_path),
                    item.get("kb_number") or extract_kb_number(item.get("file_name") or remote_path),
                    remote_path,
                    int(item.get("size_bytes") or 0),
                    item.get("modified_at") or "",
                    1,
                    now,
                    item.get("last_copied_at"),
                    source_job_id,
                ],
            )

    if replace_missing:
        if seen_paths:
            placeholders = ",".join("?" * len(seen_paths))
            database.execute(
                f"UPDATE server_kb_files SET present=0 WHERE server_id=? AND remote_path NOT IN ({placeholders})",
                [server_id, *seen_paths],
            )
        else:
            database.execute("UPDATE server_kb_files SET present=0 WHERE server_id=?", [server_id])

        database.execute(
            "UPDATE kb_copy_status SET present=0, verified_at=?, observed_bytes=0, progress_pct=0 "
            "WHERE server_id=?",
            [now, server_id],
        )
    for item in files:
        remote_path = item.get("remote_path") or build_remote_path(item.get("file_name") or "")
        database.execute(
            "UPDATE kb_copy_status SET present=1, verified_at=?, observed_bytes=?, progress_pct=? "
            "WHERE server_id=? AND remote_path=?",
            [now, int(item.get("size_bytes") or 0), 100, server_id, remote_path],
        )


def _existing_copy_row(job_id, batch_id, server_id, kb_number):
    if batch_id:
        return database.fetch_one(
            "SELECT id FROM kb_copy_status WHERE batch_id=? AND server_id=? AND kb_number=? "
            "ORDER BY id DESC LIMIT 1",
            [batch_id, server_id, kb_number],
        )
    if job_id:
        return database.fetch_one(
            "SELECT id FROM kb_copy_status WHERE job_id=? AND server_id=? AND kb_number=? "
            "ORDER BY id DESC LIMIT 1",
            [job_id, server_id, kb_number],
        )
    return database.fetch_one(
        "SELECT id FROM kb_copy_status WHERE server_id=? AND kb_number=? ORDER BY id DESC LIMIT 1",
        [server_id, kb_number],
    )


def record_copy_status(job_id=None, batch_id=None, source_job_id=None, server_id=None, kb_number="",
                       file_name="", remote_path="", status="", verification_state="",
                       message="", present=False, expected_bytes=None, observed_bytes=None,
                       local_sha256="", remote_sha256="", progress_pct=0, executor_method="",
                       copied_at=None, verified_at=None, last_progress_at=None):
    server_id = server_id or 0
    existing = _existing_copy_row(job_id, batch_id, server_id, kb_number)
    params = [
        job_id,
        batch_id,
        source_job_id,
        server_id,
        kb_number,
        file_name,
        remote_path,
        status,
        verification_state,
        message,
        int(bool(present)),
        expected_bytes,
        observed_bytes,
        (local_sha256 or "").upper(),
        (remote_sha256 or "").upper(),
        float(progress_pct or 0),
        executor_method,
        last_progress_at,
        copied_at,
        verified_at,
    ]
    if existing:
        database.execute(
            "UPDATE kb_copy_status SET job_id=?, batch_id=?, source_job_id=?, server_id=?, kb_number=?, "
            "file_name=?, remote_path=?, status=?, verification_state=?, message=?, present=?, "
            "expected_bytes=?, observed_bytes=?, local_sha256=?, remote_sha256=?, progress_pct=?, "
            "executor_method=?, last_progress_at=?, copied_at=?, verified_at=? WHERE id=?",
            [*params, existing["id"]],
        )
        return existing["id"]
    return database.execute(
        "INSERT INTO kb_copy_status "
        "(job_id, batch_id, source_job_id, server_id, kb_number, file_name, remote_path, status, "
        "verification_state, message, present, expected_bytes, observed_bytes, local_sha256, "
        "remote_sha256, progress_pct, executor_method, last_progress_at, copied_at, verified_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        params,
    )


def reconcile_batch_status(server, batch_id, batch_items, method=METHOD_POWERCLI, credential_override=None):
    ok, msg, files = list_remote_kb_files(
        server,
        method=method,
        credential_override=credential_override,
    )
    if not ok:
        return False, msg

    sync_server_kb_inventory(server["id"], files, replace_missing=True)
    file_map = {
        item.get("remote_path") or build_remote_path(item.get("file_name") or ""): item
        for item in files
    }

    for batch_item in batch_items:
        file_path = batch_item.get("file_path") or ""
        file_name = os.path.basename(file_path)
        kb_number = batch_item.get("kb_number") or extract_kb_number(file_name)
        remote_path = build_remote_path(file_name)
        remote_item = file_map.get(remote_path)
        base_kwargs = {
            "job_id": None,
            "batch_id": batch_id,
            "source_job_id": None,
            "server_id": server["id"],
            "kb_number": kb_number,
            "file_name": file_name,
            "remote_path": remote_path,
            "executor_method": normalize_method(method),
            "last_progress_at": _now(),
        }

        if not remote_item:
            record_copy_status(
                **base_kwargs,
                status="pending",
                verification_state="missing",
                message="El archivo no existe en la carpeta remota.",
                present=False,
                progress_pct=0,
                observed_bytes=0,
            )
            continue

        try:
            expected_size = os.path.getsize(file_path)
            local_sha = _sha256_file(file_path)
        except Exception as exc:
            record_copy_status(
                **base_kwargs,
                status="failed",
                verification_state="failed",
                message=f"No se pudo leer el archivo local para verificar: {exc}",
                present=True,
                expected_bytes=remote_item.get("size_bytes"),
                observed_bytes=remote_item.get("size_bytes"),
                progress_pct=0,
            )
            continue

        observed_size = int(remote_item.get("size_bytes") or 0)
        if observed_size != expected_size:
            record_copy_status(
                **base_kwargs,
                status="failed",
                verification_state="failed",
                message=f"Tamano remoto {observed_size} != esperado {expected_size}.",
                present=True,
                expected_bytes=expected_size,
                observed_bytes=observed_size,
                local_sha256=local_sha,
                progress_pct=_progress_pct(observed_size, expected_size),
                verified_at=_now(),
            )
            continue

        ok_hash, msg_hash, remote_sha = get_remote_file_hash(
            server,
            remote_path,
            method=method,
            credential_override=credential_override,
        )
        if not ok_hash:
            record_copy_status(
                **base_kwargs,
                status="failed",
                verification_state="verifying",
                message=msg_hash,
                present=True,
                expected_bytes=expected_size,
                observed_bytes=observed_size,
                local_sha256=local_sha,
                progress_pct=99,
            )
            continue

        verified = remote_sha == local_sha
        record_copy_status(
            **base_kwargs,
            status="verified" if verified else "failed",
            verification_state="verified" if verified else "failed",
            message="Archivo verificado manualmente." if verified else "Hash remoto no coincide con el archivo local.",
            present=True,
            expected_bytes=expected_size,
            observed_bytes=observed_size,
            local_sha256=local_sha,
            remote_sha256=remote_sha,
            progress_pct=100 if verified else 99,
            copied_at=_now(),
            verified_at=_now(),
        )
    return True, ""


def _status_kwargs(job_id, batch_id, source_job_id, server_id, kb_number, file_name, remote_path,
                   executor_method, local_size, local_sha):
    return {
        "job_id": job_id,
        "batch_id": batch_id,
        "source_job_id": source_job_id,
        "server_id": server_id,
        "kb_number": kb_number,
        "file_name": file_name,
        "remote_path": remote_path,
        "executor_method": normalize_method(executor_method),
        "expected_bytes": local_size,
        "local_sha256": local_sha,
        "last_progress_at": _now(),
    }


def _verify_remote_match(server, remote_path, expected_size, local_sha, method=METHOD_POWERCLI, credential_override=None):
    ok_info, msg_info, remote_info = get_remote_file_info(
        server,
        remote_path,
        method=method,
        credential_override=credential_override,
    )
    if not ok_info:
        return False, msg_info, remote_info, ""
    if not remote_info.get("exists"):
        return False, "El archivo remoto no existe.", remote_info, ""
    if int(remote_info.get("length") or 0) != int(expected_size or 0):
        return False, (
            f"Tamano remoto {int(remote_info.get('length') or 0)} != esperado {int(expected_size or 0)}."
        ), remote_info, ""
    ok_hash, msg_hash, remote_sha = get_remote_file_hash(
        server,
        remote_path,
        method=method,
        credential_override=credential_override,
    )
    if not ok_hash:
        return False, msg_hash, remote_info, ""
    if remote_sha != (local_sha or "").upper():
        return False, "Hash remoto no coincide con el archivo local.", remote_info, remote_sha
    return True, "Archivo ya verificado.", remote_info, remote_sha


def _copy_and_monitor(
    server,
    local_path,
    remote_path,
    method=METHOD_POWERCLI,
    expected_size=0,
    status_kwargs=None,
    credential_override=None,
):
    copy_state = {
        "done": False,
        "ok": False,
        "stdout": "",
        "stderr": "",
        "actual_method": normalize_method(method),
    }
    timeout_seconds = _estimate_timeout_seconds(expected_size)
    copy_timeout = max(900, timeout_seconds)

    def _copy_worker():
        ok_copy, out_copy, err_copy, actual_method = copy_file_detailed(
            server,
            local_path,
            remote_path,
            method=method,
            timeout=copy_timeout,
            credential_override=credential_override,
        )
        copy_state["done"] = True
        copy_state["ok"] = ok_copy
        copy_state["stdout"] = out_copy
        copy_state["stderr"] = err_copy
        copy_state["actual_method"] = actual_method

    worker = threading.Thread(target=_copy_worker, daemon=True)
    worker.start()

    start_time = time.monotonic()
    deadline = start_time + timeout_seconds
    observed_bytes = 0
    while worker.is_alive():
        if time.monotonic() > deadline:
            return False, "", f"Timeout tras {timeout_seconds}s esperando terminar la copia.", observed_bytes, copy_state["actual_method"]

        elapsed = int(time.monotonic() - start_time)
        est_pct = round(min(92.0, (elapsed * 100.0) / max(1, timeout_seconds)), 1)
        if status_kwargs:
            record_copy_status(
                **status_kwargs,
                status="copying",
                verification_state="copying",
                message=(
                    f"Copiando via {method_label(copy_state['actual_method'] or method)}... "
                    f"progreso estimado ({elapsed}s)"
                ),
                present=False,
                observed_bytes=observed_bytes,
                progress_pct=est_pct,
            )
        worker.join(_VERIFY_POLL_SECONDS)

    ok_info, _, remote_info = get_remote_file_info(
        server,
        remote_path,
        method=method,
        credential_override=credential_override,
    )
    if ok_info and remote_info.get("exists"):
        observed_bytes = max(observed_bytes, int(remote_info.get("length") or 0))

    if not copy_state["ok"]:
        return False, copy_state["stdout"], copy_state["stderr"], observed_bytes, copy_state["actual_method"]
    return True, copy_state["stdout"], copy_state["stderr"], observed_bytes, copy_state["actual_method"]


def stage_kb_file(
    server,
    kb,
    job_id=None,
    batch_id=None,
    source_job_id=None,
    method=METHOD_POWERCLI,
    credential_override=None,
):
    file_path = kb.get("file_path") or ""
    file_name = os.path.basename(file_path)
    kb_number = kb.get("kb_number") or extract_kb_number(file_name)
    remote_path = build_remote_path(file_name)
    base_result = {
        "ok": False,
        "status": "failed",
        "verification_state": "failed",
        "message": "",
        "present": False,
        "file_name": file_name,
        "kb_number": kb_number,
        "remote_path": remote_path,
        "size_bytes": 0,
        "progress_pct": 0,
        "executor_method": normalize_method(method),
    }

    if not file_path:
        base_result["message"] = "Sin ruta de archivo."
        record_copy_status(
            job_id=job_id,
            batch_id=batch_id,
            source_job_id=source_job_id,
            server_id=server["id"],
            kb_number=kb_number,
            file_name=file_name,
            remote_path=remote_path,
            status="failed",
            verification_state="failed",
            message=base_result["message"],
            present=False,
            progress_pct=0,
            executor_method=normalize_method(method),
            last_progress_at=_now(),
        )
        return base_result

    try:
        local_size = os.path.getsize(file_path)
        local_sha = _sha256_file(file_path)
    except Exception as exc:
        base_result["message"] = f"No se pudo leer archivo local: {exc}"
        record_copy_status(
            job_id=job_id,
            batch_id=batch_id,
            source_job_id=source_job_id,
            server_id=server["id"],
            kb_number=kb_number,
            file_name=file_name,
            remote_path=remote_path,
            status="failed",
            verification_state="failed",
            message=base_result["message"],
            present=False,
            progress_pct=0,
            executor_method=normalize_method(method),
            last_progress_at=_now(),
        )
        return base_result

    base_result["size_bytes"] = local_size
    status_kwargs = _status_kwargs(
        job_id,
        batch_id,
        source_job_id,
        server["id"],
        kb_number,
        file_name,
        remote_path,
        method,
        local_size,
        local_sha,
    )

    record_copy_status(
        **status_kwargs,
        status="pending",
        verification_state="pending",
        message=f"Preparando verificacion via {method_label(method)}.",
        present=False,
        observed_bytes=0,
        progress_pct=0,
    )

    ok_existing, msg_existing, remote_info, remote_sha = _verify_remote_match(
        server,
        remote_path,
        local_size,
        local_sha,
        method=method,
        credential_override=credential_override,
    )
    if ok_existing:
        copied_at = _now()
        sync_server_kb_inventory(server["id"], [{
            "file_name": file_name,
            "kb_number": kb_number,
            "remote_path": remote_path,
            "size_bytes": local_size,
            "modified_at": remote_info.get("modified"),
            "present": True,
            "last_copied_at": copied_at,
        }], source_job_id=source_job_id)
        record_copy_status(
            **status_kwargs,
            status="already_present",
            verification_state="verified",
            message=f"El archivo ya existe y esta verificado ({method_label(method)}).",
            present=True,
            observed_bytes=local_size,
            remote_sha256=remote_sha,
            progress_pct=100,
            copied_at=copied_at,
            verified_at=_now(),
        )
        return {
            **base_result,
            "ok": True,
            "status": "already_present",
            "verification_state": "verified",
            "message": msg_existing,
            "present": True,
            "progress_pct": 100,
            "copied_at": copied_at,
            "verified_at": _now(),
            "remote_sha256": remote_sha,
        }

    copy_ok, copy_out, copy_err, observed_bytes, actual_method = _copy_and_monitor(
        server,
        file_path,
        remote_path,
        method=method,
        expected_size=local_size,
        status_kwargs=status_kwargs,
        credential_override=credential_override,
    )
    base_result["executor_method"] = normalize_method(actual_method or method)
    status_kwargs["executor_method"] = normalize_method(actual_method or method)
    verify_method = actual_method or method
    if not copy_ok:
        message = (copy_err or copy_out or msg_existing or "Error de copia").strip()
        record_copy_status(
            **status_kwargs,
            status="failed",
            verification_state="failed",
            message=message,
            present=observed_bytes > 0,
            observed_bytes=observed_bytes,
            progress_pct=_progress_pct(observed_bytes, local_size, cap=95),
        )
        return {
            **base_result,
            "message": message,
            "observed_bytes": observed_bytes,
        }

    copied_at = _now()
    verify_timeout_seconds = max(10 * 60, min(60 * 60, int(_estimate_timeout_seconds(local_size) * 0.5)))
    deadline = time.monotonic() + verify_timeout_seconds
    last_size = None
    stable_hits = 0
    remote_sha = ""
    while time.monotonic() <= deadline:
        ok_info, msg_info, remote_info = get_remote_file_info(
            server,
            remote_path,
            method=verify_method,
            credential_override=credential_override,
        )
        if not ok_info:
            record_copy_status(
                **status_kwargs,
                status="verifying",
                verification_state="verifying",
                message=msg_info,
                present=False,
                observed_bytes=0,
                progress_pct=95,
            )
            time.sleep(_VERIFY_POLL_SECONDS)
            continue

        present = bool(remote_info.get("exists"))
        observed_bytes = int(remote_info.get("length") or 0)
        progress_pct = _progress_pct(observed_bytes, local_size, cap=99)
        if present and observed_bytes == local_size:
            stable_hits = stable_hits + 1 if last_size == observed_bytes else 1
        else:
            stable_hits = 0
        last_size = observed_bytes

        if not present:
            message = "Esperando que aparezca el archivo remoto..."
        elif observed_bytes != local_size:
            message = f"Verificando tamano {observed_bytes}/{local_size} bytes..."
        else:
            message = "Tamano remoto completo; esperando estabilidad para calcular hash..."

        record_copy_status(
            **status_kwargs,
            status="verifying",
            verification_state="verifying",
            message=message,
            present=present,
            observed_bytes=observed_bytes,
            progress_pct=progress_pct,
            copied_at=copied_at,
        )

        if present and observed_bytes == local_size and stable_hits >= 2:
            ok_hash, msg_hash, remote_sha = get_remote_file_hash(
                server,
                remote_path,
                method=verify_method,
                credential_override=credential_override,
            )
            if ok_hash and remote_sha == local_sha:
                verified_at = _now()
                sync_server_kb_inventory(server["id"], [{
                    "file_name": file_name,
                    "kb_number": kb_number,
                    "remote_path": remote_path,
                    "size_bytes": observed_bytes,
                    "modified_at": remote_info.get("modified"),
                    "present": True,
                    "last_copied_at": copied_at,
                }], source_job_id=source_job_id)
                record_copy_status(
                    **status_kwargs,
                    status="verified",
                    verification_state="verified",
                    message=f"Archivo verificado correctamente ({method_label(actual_method or method)}).",
                    present=True,
                    observed_bytes=observed_bytes,
                    remote_sha256=remote_sha,
                    progress_pct=100,
                    copied_at=copied_at,
                    verified_at=verified_at,
                )
                return {
                    **base_result,
                    "ok": True,
                    "status": "copied",
                    "verification_state": "verified",
                    "message": f"Archivo copiado y verificado ({method_label(actual_method or method)}).",
                    "present": True,
                    "progress_pct": 100,
                    "copied_at": copied_at,
                    "verified_at": verified_at,
                    "remote_sha256": remote_sha,
                }

            if ok_hash:
                failure_message = "Hash remoto no coincide con el archivo local."
            else:
                failure_message = msg_hash
            record_copy_status(
                **status_kwargs,
                status="failed",
                verification_state="failed",
                message=failure_message,
                present=True,
                observed_bytes=observed_bytes,
                remote_sha256=remote_sha,
                progress_pct=99,
                copied_at=copied_at,
                verified_at=_now(),
            )
            return {
                **base_result,
                "message": failure_message,
                "observed_bytes": observed_bytes,
                "copied_at": copied_at,
            }

        time.sleep(_VERIFY_POLL_SECONDS)

    timeout_message = f"Timeout verificando la copia tras {verify_timeout_seconds}s."
    record_copy_status(
        **status_kwargs,
        status="failed",
        verification_state="timeout",
        message=timeout_message,
        present=observed_bytes > 0,
        observed_bytes=observed_bytes,
        progress_pct=_progress_pct(observed_bytes, local_size, cap=99),
        copied_at=copied_at,
        verified_at=_now(),
    )
    return {
        **base_result,
        "message": timeout_message,
        "observed_bytes": observed_bytes,
        "copied_at": copied_at,
    }


def delete_remote_kb_file(server, remote_path, method=METHOD_POWERCLI, credential_override=None):
    script = rf"""
$path = '{remote_path}'
if (Test-Path -LiteralPath $path) {{
    Remove-Item -LiteralPath $path -Force -ErrorAction Stop
}}
[PSCustomObject]@{{Deleted=$true}} | ConvertTo-Json -Compress
"""
    ok, msg, _ = _run_json_script(
        server,
        script,
        timeout=60,
        method=method,
        credential_override=credential_override,
    )
    if ok:
        now = _now()
        database.execute(
            "UPDATE server_kb_files SET present=0 WHERE server_id=? AND remote_path=?",
            [server["id"], remote_path],
        )
        database.execute(
            "UPDATE kb_copy_status SET present=0, verification_state='missing', status='pending', "
            "message='Archivo eliminado de la carpeta remota.', progress_pct=0, observed_bytes=0, verified_at=? "
            "WHERE server_id=? AND remote_path=?",
            [now, server["id"], remote_path],
        )
        return True, ""
    return False, msg

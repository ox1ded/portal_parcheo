import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from core import database
from core import kb_stage
from core import vcenter_client
from core.credential_manager import get_credential
from core.reboot_state import CHECK_REBOOT_SCRIPT, parse_reboot_check_output
from core.server_ops import METHOD_POWERCLI, method_label, normalize_method, run_script


def _now():
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _ps_quote(value):
    return str(value or "").replace("'", "''")


def _extract_json_payload(text):
    payload = (text or "").strip()
    for line in payload.splitlines()[::-1]:
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return True, json.loads(line)
            except Exception:
                return False, None
    return False, None


class JobScheduler:
    def __init__(self):
        self._lock = threading.RLock()
        self._thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._interval_seconds = 1
        self._active_servers = {}
        self._workers = {}

    def run_pending(self):
        self._dispatch_due_jobs()

    def start_background(self, interval_seconds=1):
        if self._thread and self._thread.is_alive():
            return
        self._interval_seconds = max(1, int(interval_seconds or 1))
        self._stop.clear()
        self._wake.clear()
        self._recover_running_jobs()

        def _loop():
            while not self._stop.is_set():
                try:
                    self._dispatch_due_jobs()
                except Exception:
                    pass
                self._wake.wait(self._interval_seconds)
                self._wake.clear()

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def stop_background(self):
        self._stop.set()
        self._wake.set()

    def trigger_dispatch(self):
        self._wake.set()

    def _recover_running_jobs(self):
        rows = database.fetch_all("SELECT id, action_type FROM jobs WHERE status='running'")
        if not rows:
            return
        for row in rows:
            database.execute(
                "UPDATE jobs SET status='pendiente', progress_pct=0, status_detail=?, "
                "started_at=NULL, heartbeat_at=NULL, finished_at=NULL WHERE id=?",
                ["Recuperado despues de reiniciar el portal.", row["id"]],
            )
            database.execute(
                "INSERT INTO logs (job_id, action, outcome, details) VALUES (?, ?, ?, ?)",
                [
                    row["id"],
                    row.get("action_type") or "scheduler_recovery",
                    "pending",
                    "El portal se reinicio mientras el job estaba en running; se regresa a pendiente.",
                ],
            )

    def _dispatch_due_jobs(self):
        now = _now()
        due = database.fetch_all(
            "SELECT * FROM jobs WHERE status='pendiente' AND scheduled_time <= ? "
            "ORDER BY scheduled_time ASC, id ASC",
            [now],
        )
        to_start = []
        with self._lock:
            busy_servers = set(self._active_servers)
            for job in due:
                server_id = job.get("server_id")
                if not server_id or server_id in busy_servers:
                    continue
                busy_servers.add(server_id)
                self._active_servers[server_id] = job["id"]
                to_start.append(job)

        for job in to_start:
            self._start_worker(job)

    def _start_worker(self, job):
        job_id = job["id"]
        server_id = job.get("server_id")
        params = self._decode_params(job.get("parameters"))
        execution_method = normalize_method(
            job.get("executor_method") or params.get("execution_method") or METHOD_POWERCLI
        )
        now = _now()
        database.execute(
            "UPDATE jobs SET status='running', executor_method=?, started_at=?, heartbeat_at=?, "
            "finished_at=NULL, progress_pct=0, status_detail=? WHERE id=?",
            [
                execution_method,
                now,
                now,
                f"Inicializando {job.get('action_type') or 'job'}...",
                job_id,
            ],
        )

        worker = threading.Thread(
            target=self._execute_job_worker,
            args=(job_id, server_id),
            daemon=True,
        )
        with self._lock:
            self._workers[job_id] = worker
        worker.start()

    @staticmethod
    def _decode_params(parameters):
        try:
            return json.loads(parameters) if parameters else {}
        except Exception:
            return {}

    def _touch_job(self, job_id, progress_pct=None, status_detail=None, external_run_id=None):
        updates = ["heartbeat_at=?"]
        params = [_now()]
        if progress_pct is not None:
            updates.append("progress_pct=?")
            params.append(float(progress_pct))
        if status_detail is not None:
            updates.append("status_detail=?")
            params.append(status_detail)
        if external_run_id is not None:
            updates.append("external_run_id=?")
            params.append(external_run_id)
        params.append(job_id)
        database.execute(f"UPDATE jobs SET {', '.join(updates)} WHERE id=?", params)

    @staticmethod
    def _credential_override_from_params(params):
        raw = params.get("guest_credential_override") if isinstance(params, dict) else None
        if not isinstance(raw, dict):
            return None
        username = (raw.get("username") or "").strip()
        if not username:
            return None
        password = raw.get("password") or ""
        service = (raw.get("service") or "").strip()
        if not password and service:
            password = get_credential(service, username) or ""
        return {
            "type": raw.get("type") or ("local" if raw.get("is_local") else ""),
            "is_local": bool(raw.get("is_local") or raw.get("type") == "local"),
            "domain": (raw.get("domain") or "").strip(),
            "username": username,
            "password": password,
            "service": service,
        }

    def _execute_job_worker(self, job_id, server_id):
        job = database.fetch_one("SELECT * FROM jobs WHERE id=?", [job_id])
        if not job:
            self._release_server(server_id, job_id)
            return

        action_type = job.get("action_type") or ""
        params = self._decode_params(job.get("parameters"))
        server = database.fetch_one("SELECT * FROM servers WHERE id=?", [server_id]) if server_id else None
        if not server:
            self._finish(job_id, action_type, False, "", "Servidor no encontrado en DB.")
            self._release_server(server_id, job_id)
            return

        try:
            ok, stdout, stderr = self._dispatch(job, server, params)
        except Exception as exc:
            ok, stdout, stderr = False, "", f"Excepcion no controlada: {exc}"

        self._finish(job_id, action_type, ok, stdout, stderr, server_id=server["id"])
        self._release_server(server_id, job_id)

    def _release_server(self, server_id, job_id):
        with self._lock:
            if self._active_servers.get(server_id) == job_id:
                self._active_servers.pop(server_id, None)
            self._workers.pop(job_id, None)
        self._wake.set()

    def _dispatch(self, job, server, params):
        job_id = job["id"]
        is_virtual = bool(server.get("is_virtual"))
        vm_name = server.get("name")
        batch_id = job.get("batch_id") or params.get("batch_id")
        execution_method = normalize_method(
            job.get("executor_method") or params.get("execution_method") or METHOD_POWERCLI
        )
        credential_override = self._credential_override_from_params(params)

        if action_type := job.get("action_type"):
            self._touch_job(job_id, status_detail=f"Ejecutando {action_type} via {method_label(execution_method)}...")

        if action_type == "Crear Snapshot":
            if not is_virtual:
                return False, "", "Accion valida solo para VMs."
            snap_name = params.get("snapshot_name") or f"portal-{datetime.now():%Y%m%d-%H%M%S}"
            description = params.get("description", "Snapshot creado por Portal de Parcheo")
            return vcenter_client.create_snapshot(
                vm_name,
                snap_name,
                description,
                memory=params.get("memory", False),
                quiesce=params.get("quiesce", True),
            )

        if action_type == "Borrar Snapshot":
            if not is_virtual:
                return False, "", "Accion valida solo para VMs."
            return vcenter_client.remove_snapshot(vm_name, params.get("snapshot_name"))

        if action_type in {"Consultar Ultimo Boot", "Consultar Ãšltimo Boot"}:
            script = (
                "(Get-CimInstance -ClassName Win32_OperatingSystem).LastBootUpTime"
                ".ToString('yyyy-MM-dd HH:mm:ss')"
            )
            return self._run_on_guest(
                job_id,
                server,
                script,
                execution_method,
                credential_override=credential_override,
            )

        if action_type == "Consultar Espacio C:":
            script = (
                "$d = Get-CimInstance -ClassName Win32_LogicalDisk -Filter \"DeviceID='C:'\";"
                "'{0:N2}/{1:N2} GB libre' -f ($d.FreeSpace/1GB),($d.Size/1GB)"
            )
            return self._run_on_guest(
                job_id,
                server,
                script,
                execution_method,
                credential_override=credential_override,
            )

        if action_type in {"Consultar Ultimo KB", "Consultar Ãšltimo KB"}:
            script = (
                "Get-HotFix | Sort-Object InstalledOn -Descending | "
                "Select-Object -First 1 | "
                "ForEach-Object { \"$($_.HotFixID) @ $($_.InstalledOn.ToString('yyyy-MM-dd'))\" }"
            )
            return self._run_on_guest(
                job_id,
                server,
                script,
                execution_method,
                credential_override=credential_override,
            )

        if action_type == "Aplicar KB(s)":
            return self._apply_kbs(
                server,
                params.get("kbs", []),
                job_id,
                batch_id=batch_id,
                auto_reboot=bool(params.get("auto_reboot")),
                execution_method=execution_method,
                credential_override=credential_override,
            )

        if action_type == "Copiar KB(s)":
            return self._copy_kbs(
                server,
                params.get("kbs", []),
                job_id,
                batch_id=batch_id,
                source_job_id=params.get("source_job_id"),
                execution_method=execution_method,
                credential_override=credential_override,
            )

        if action_type == "Reinicio":
            return self._send_reboot(
                server,
                job_id,
                execution_method,
                credential_override=credential_override,
            )

        return False, "", f"Accion no reconocida: {action_type}"

    def _run_on_guest(self, job_id, server, script_text, method=METHOD_POWERCLI, credential_override=None):
        self._touch_job(job_id, status_detail=f"Ejecutando remoto via {method_label(method)}...")
        return run_script(
            server,
            script_text,
            method=method,
            credential_override=credential_override,
        )

    def _check_reboot_pending(self, job_id, server, method=METHOD_POWERCLI, credential_override=None):
        ok, stdout, stderr = self._run_on_guest(
            job_id,
            server,
            CHECK_REBOOT_SCRIPT,
            method,
            credential_override=credential_override,
        )
        if not ok:
            return None, f"No se pudo verificar: {stderr or stdout}"
        pending, reasons, raw = parse_reboot_check_output(stdout)
        if pending is None:
            return None, f"Respuesta inesperada: {raw[:200]}"
        return pending, reasons

    @staticmethod
    def _install_log_paths(kb_number, remote_path):
        base_name = kb_number or os.path.splitext(os.path.basename(remote_path or ""))[0] or "install"
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(base_name or "install")).strip("._") or "install"
        return (
            f"{kb_stage.REMOTE_KB_DIR}\\{safe_name}.portal_install.json",
            f"{kb_stage.REMOTE_KB_DIR}\\{safe_name}.portal_install_runner.ps1",
        )

    def _run_json_on_guest(self, job_id, server, script_text, method=METHOD_POWERCLI, timeout=180, credential_override=None):
        ok, stdout, stderr = self._run_on_guest(
            job_id,
            server,
            script_text,
            method,
            credential_override=credential_override,
        )
        if not ok:
            return False, stderr or stdout or "Error remoto", None
        parsed, payload = _extract_json_payload(stdout)
        if not parsed:
            return False, f"Salida JSON no parseable: {(stdout or '')[:300]}", None
        return True, "", payload

    def _launch_install_runner(
        self,
        job_id,
        server,
        kb_number,
        remote_path,
        method=METHOD_POWERCLI,
        credential_override=None,
    ):
        log_path, runner_path = self._install_log_paths(kb_number, remote_path)
        runner_content = r"""
param(
    [string]$PatchPath,
    [string]$KbNumber,
    [string]$LogPath
)

function Get-DetailLines {
    $lines = New-Object System.Collections.Generic.List[string]
    try {
        $events = Get-WinEvent -LogName Setup -MaxEvents 30 -ErrorAction SilentlyContinue |
            Where-Object { $_.ProviderName -match 'Servicing|WindowsUpdateClient|WUSA' } |
            Select-Object -First 5 TimeCreated, ProviderName, Id, LevelDisplayName, Message
        foreach ($event in @($events)) {
            $message = ($event.Message -replace '\s+', ' ').Trim()
            if ($message.Length -gt 220) {
                $message = $message.Substring(0, 220) + '...'
            }
            $lines.Add(('{0} [{1}/{2}] {3}' -f $event.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss'), $event.ProviderName, $event.Id, $message)) | Out-Null
        }
    } catch {}
    return @($lines)
}

function Write-State {
    param(
        [string]$Status,
        [string]$Message,
        [Nullable[int]]$ExitCode = $null,
        [Nullable[int]]$Pid = $null,
        [Nullable[int]]$ProgressPct = $null,
        [string]$ErrorText = '',
        [string]$StartedAt = '',
        [string]$FinishedAt = ''
    )

    $payload = [ordered]@{
        kb_number = $KbNumber
        patch_path = $PatchPath
        log_path = $LogPath
        status = $Status
        message = $Message
        progress_pct = $ProgressPct
        pid = $Pid
        exit_code = $ExitCode
        error = $ErrorText
        started_at = $StartedAt
        finished_at = $FinishedAt
        updated_at = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        detail_lines = @(Get-DetailLines)
    }
    $payload | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $LogPath -Encoding UTF8
}

$startedAt = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
Write-State -Status 'starting' -Message 'Preparando instalacion KB.' -StartedAt $startedAt -ProgressPct 0

try {
    if (-not (Test-Path -LiteralPath $PatchPath)) {
        throw "No existe el archivo KB: $PatchPath"
    }

    $proc = Start-Process -FilePath 'wusa.exe' -ArgumentList ('"{0}" /quiet /norestart' -f $PatchPath) -PassThru -WindowStyle Hidden
    Write-State -Status 'running' -Message ('WUSA iniciado. PID=' + $proc.Id) -Pid $proc.Id -StartedAt $startedAt

    while (-not $proc.HasExited) {
        Start-Sleep -Seconds 15
        try { $proc.Refresh() } catch {}
        Write-State -Status 'running' -Message ('WUSA en ejecucion. PID=' + $proc.Id) -Pid $proc.Id -StartedAt $startedAt
    }

    $exitCode = [int]$proc.ExitCode
    $finishedAt = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    switch ($exitCode) {
        0 {
            Write-State -Status 'completed' -Message 'Instalacion completada.' -ExitCode $exitCode -Pid $proc.Id -ProgressPct 100 -StartedAt $startedAt -FinishedAt $finishedAt
        }
        3010 {
            Write-State -Status 'completed_reboot_required' -Message 'Instalacion completada; reinicio requerido.' -ExitCode $exitCode -Pid $proc.Id -ProgressPct 100 -StartedAt $startedAt -FinishedAt $finishedAt
        }
        2359302 {
            Write-State -Status 'already_installed' -Message 'La KB ya estaba instalada.' -ExitCode $exitCode -Pid $proc.Id -ProgressPct 100 -StartedAt $startedAt -FinishedAt $finishedAt
        }
        default {
            Write-State -Status 'failed' -Message ('WUSA finalizo con error exit=' + $exitCode) -ExitCode $exitCode -Pid $proc.Id -ProgressPct 100 -StartedAt $startedAt -FinishedAt $finishedAt
        }
    }
} catch {
    $finishedAt = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    Write-State -Status 'failed' -Message 'Error lanzando o monitoreando WUSA.' -ErrorText $_.Exception.Message -ProgressPct 100 -StartedAt $startedAt -FinishedAt $finishedAt
}
""".strip()
        launcher_script = (
            f"$patch = '{_ps_quote(remote_path)}'\n"
            f"$kb = '{_ps_quote(kb_number)}'\n"
            f"$log = '{_ps_quote(log_path)}'\n"
            f"$runner = '{_ps_quote(runner_path)}'\n"
            "$dir = Split-Path -Parent $log\n"
            "if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }\n"
            "$seed = [ordered]@{\n"
            "  kb_number = $kb\n"
            "  patch_path = $patch\n"
            "  log_path = $log\n"
            "  status = 'queued'\n"
            "  message = 'Instalacion enviada al runner.'\n"
            "  progress_pct = 0\n"
            "  pid = $null\n"
            "  exit_code = $null\n"
            "  error = ''\n"
            "  started_at = ''\n"
            "  finished_at = ''\n"
            "  updated_at = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')\n"
            "  detail_lines = @()\n"
            "}\n"
            "$seed | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $log -Encoding UTF8\n"
            "$runnerContent = @'\n"
            f"{runner_content}\n"
            "'@\n"
            "Set-Content -LiteralPath $runner -Value $runnerContent -Encoding UTF8\n"
            "$argList = @('-NoProfile','-ExecutionPolicy','Bypass','-File', $runner, '-PatchPath', $patch, '-KbNumber', $kb, '-LogPath', $log)\n"
            "Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -WindowStyle Hidden | Out-Null\n"
            "Start-Sleep -Seconds 2\n"
            "Get-Content -LiteralPath $log -Raw -ErrorAction SilentlyContinue\n"
        )
        ok, message, payload = self._run_json_on_guest(
            job_id,
            server,
            launcher_script,
            method=method,
            timeout=180,
            credential_override=credential_override,
        )
        if not ok:
            return False, message, {"log_path": log_path, "runner_path": runner_path}
        payload = payload or {}
        payload["log_path"] = log_path
        payload["runner_path"] = runner_path
        return True, "", payload

    def _read_install_runner_log(
        self,
        job_id,
        server,
        log_path,
        method=METHOD_POWERCLI,
        credential_override=None,
    ):
        script = (
            f"$path = '{_ps_quote(log_path)}'\n"
            "if (-not (Test-Path -LiteralPath $path)) {\n"
            "  [PSCustomObject]@{ exists = $false; log_path = $path } | ConvertTo-Json -Compress\n"
            "  return\n"
            "}\n"
            "try {\n"
            "  $raw = Get-Content -LiteralPath $path -Raw -ErrorAction Stop\n"
            "  if ([string]::IsNullOrWhiteSpace($raw)) {\n"
            "    [PSCustomObject]@{ exists = $true; parse_error = 'Log vacio'; raw = '' ; log_path = $path } | ConvertTo-Json -Compress\n"
            "    return\n"
            "  }\n"
            "  $obj = $raw | ConvertFrom-Json -ErrorAction Stop\n"
            "  $obj | Add-Member -NotePropertyName exists -NotePropertyValue $true -Force\n"
            "  $obj | Add-Member -NotePropertyName log_path -NotePropertyValue $path -Force\n"
            "  $obj | ConvertTo-Json -Compress -Depth 6\n"
            "} catch {\n"
            "  [PSCustomObject]@{ exists = $true; parse_error = $_.Exception.Message; raw = (Get-Content -LiteralPath $path -Raw -ErrorAction SilentlyContinue); log_path = $path } | ConvertTo-Json -Compress -Depth 4\n"
            "}\n"
        )
        return self._run_json_on_guest(
            job_id,
            server,
            script,
            method=method,
            timeout=120,
            credential_override=credential_override,
        )

    def _monitor_install_runner(
        self,
        job_id,
        server,
        kb_number,
        log_path,
        method=METHOD_POWERCLI,
        credential_override=None,
        timeout_seconds=72 * 60 * 60,
    ):
        started = time.monotonic()
        start_deadline = started + (15 * 60)
        finish_deadline = started + max(15 * 60, int(timeout_seconds or (72 * 60 * 60)))
        last_payload = {"log_path": log_path, "status": "queued", "message": "Esperando inicio de instalacion..."}
        while time.monotonic() <= finish_deadline:
            ok, message, payload = self._read_install_runner_log(
                job_id,
                server,
                log_path,
                method=method,
                credential_override=credential_override,
            )
            if ok and isinstance(payload, dict):
                last_payload = payload
                state = str(payload.get("status") or "").strip().lower()
                state_msg = (payload.get("message") or "").strip()
                progress_pct = payload.get("progress_pct")
                if progress_pct is None:
                    progress_pct = 70 if state in {"running", "starting"} else 95 if state.startswith("completed") else 0
                self._touch_job(
                    job_id,
                    progress_pct=progress_pct,
                    status_detail=f"[{kb_number}] {state or 'queued'}: {state_msg or 'sin detalle'}",
                )
                if state in {"completed", "completed_reboot_required", "already_installed", "failed"}:
                    return True, last_payload
            elif message:
                last_payload = {
                    "log_path": log_path,
                    "status": "queued",
                    "message": message,
                }

            if time.monotonic() > start_deadline:
                state = str(last_payload.get("status") or "").strip().lower()
                if state in {"", "queued"}:
                    return False, {
                        **last_payload,
                        "status": "failed",
                        "message": "La instalacion no arranco dentro del tiempo esperado.",
                    }

            time.sleep(15)

        return False, {
            **last_payload,
            "status": "failed",
            "message": f"Timeout esperando la instalacion tras {int(timeout_seconds)}s.",
        }

    def _capture_pre_patch(self, job_id, server, method=METHOD_POWERCLI, credential_override=None):
        server_id = server["id"]
        kb_script = (
            "Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1 | "
            "ForEach-Object { \"$($_.HotFixID)|$($_.InstalledOn.ToString('yyyy-MM-dd'))\" }"
        )
        ok_kb, stdout_kb, _ = self._run_on_guest(
            job_id,
            server,
            kb_script,
            method,
            credential_override=credential_override,
        )
        last_kb = last_kb_date = ""
        if ok_kb and "|" in (stdout_kb or ""):
            parts = stdout_kb.strip().split("|")
            last_kb = parts[0].strip()
            last_kb_date = parts[1].strip() if len(parts) > 1 else ""

        boot_script = (
            "(Get-CimInstance -ClassName Win32_OperatingSystem)"
            ".LastBootUpTime.ToString('yyyy-MM-dd HH:mm:ss')"
        )
        ok_boot, stdout_boot, _ = self._run_on_guest(
            job_id,
            server,
            boot_script,
            method,
            credential_override=credential_override,
        )
        last_reboot = stdout_boot.strip() if ok_boot else ""

        existing = database.fetch_one(
            "SELECT id FROM pre_patch_data WHERE job_id=? AND server_id=?",
            [job_id, server_id],
        )
        if not existing:
            database.execute(
                "INSERT INTO pre_patch_data (job_id, server_id, last_kb, last_kb_date, last_reboot) "
                "VALUES (?, ?, ?, ?, ?)",
                [job_id, server_id, last_kb, last_kb_date, last_reboot],
            )

    def _save_post_patch(
        self,
        job_id,
        server_id,
        target_kb,
        installed,
        install_date,
        new_kbs,
        reboot_pending,
        install_state="",
        install_log_path="",
        install_message="",
        install_exit_code=None,
        install_started_at="",
        install_finished_at="",
    ):
        existing = database.fetch_one(
            "SELECT id FROM post_patch_data WHERE job_id=? AND server_id=?",
            [job_id, server_id],
        )
        now = _now()
        if existing:
            database.execute(
                "UPDATE post_patch_data SET target_kb=?, target_kb_installed=?, "
                "target_kb_install_date=?, install_state=?, install_log_path=?, install_message=?, "
                "install_exit_code=?, install_started_at=?, install_finished_at=?, "
                "new_kbs=?, reboot_pending=?, verified_at=? "
                "WHERE job_id=? AND server_id=?",
                [
                    target_kb,
                    int(installed),
                    install_date,
                    install_state,
                    install_log_path,
                    install_message,
                    install_exit_code,
                    install_started_at,
                    install_finished_at,
                    json.dumps(new_kbs),
                    int(bool(reboot_pending)),
                    now,
                    job_id,
                    server_id,
                ],
            )
        else:
            database.execute(
                "INSERT INTO post_patch_data "
                "(job_id, server_id, target_kb, target_kb_installed, target_kb_install_date, "
                "install_state, install_log_path, install_message, install_exit_code, "
                "install_started_at, install_finished_at, new_kbs, reboot_pending, verified_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    job_id,
                    server_id,
                    target_kb,
                    int(installed),
                    install_date,
                    install_state,
                    install_log_path,
                    install_message,
                    install_exit_code,
                    install_started_at,
                    install_finished_at,
                    json.dumps(new_kbs),
                    int(bool(reboot_pending)),
                    now,
                ],
            )

    def _copy_kbs(
        self,
        server,
        kbs,
        job_id,
        batch_id=None,
        source_job_id=None,
        execution_method=METHOD_POWERCLI,
        credential_override=None,
    ):
        if not kbs:
            return False, "", "No hay KBs para copiar."

        ordered = sorted(kbs, key=lambda item: item.get("order", 1))
        total = len(ordered)
        max_workers = min(4, max(1, total))
        self._touch_job(
            job_id,
            progress_pct=1,
            status_detail=f"Iniciando copia/verificacion en paralelo ({max_workers} hilo(s))...",
        )

        summary_by_index = {}
        all_ok = True

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {}
            for index, kb in enumerate(ordered, start=1):
                future = executor.submit(
                    kb_stage.stage_kb_file,
                    server,
                    kb,
                    job_id=job_id,
                    batch_id=batch_id,
                    source_job_id=source_job_id,
                    method=execution_method,
                    credential_override=credential_override,
                )
                future_map[future] = (index, kb)

            completed = 0
            for future in as_completed(future_map):
                index, kb = future_map[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = {
                        "ok": False,
                        "kb_number": kb.get("kb_number") or "",
                        "message": f"Excepcion en copia/verificacion: {exc}",
                        "status": "failed",
                    }
                summary_by_index[index] = result
                completed += 1
                if not result.get("ok"):
                    all_ok = False

                kb_number = result.get("kb_number") or kb.get("kb_number") or "KB"
                status_word = "OK" if result.get("ok") else "FAIL"
                self._touch_job(
                    job_id,
                    progress_pct=round((completed / max(1, total)) * 100, 1),
                    status_detail=f"[{completed}/{total}] {kb_number}: {status_word}",
                )

        ordered_summary = []
        for index in range(1, total + 1):
            result = summary_by_index.get(index) or {}
            kb_number = result.get("kb_number") or (ordered[index - 1].get("kb_number") or "")
            if result.get("ok"):
                state_label = "REUTILIZADO" if result.get("status") == "already_present" else "VERIFICADO"
                ordered_summary.append(f"[{kb_number}] {state_label}: {result.get('message')}")
            else:
                ordered_summary.append(f"[{kb_number}] FAIL copia/verificacion: {result.get('message')}")

        self._touch_job(
            job_id,
            progress_pct=100 if all_ok else 99,
            status_detail="Copia/verificacion terminada." if all_ok else "Copia/verificacion con errores.",
        )
        return all_ok, "\n".join(ordered_summary), "" if all_ok else "Fallaron una o mas copias/verificaciones."

    def _apply_kbs(
        self,
        server,
        kbs,
        job_id,
        batch_id=None,
        auto_reboot=False,
        execution_method=METHOD_POWERCLI,
        credential_override=None,
    ):
        if not kbs:
            return False, "", "No hay KBs para aplicar."

        server_id = server["id"]
        self._capture_pre_patch(
            job_id,
            server,
            execution_method,
            credential_override=credential_override,
        )

        kbs_sorted = sorted(kbs, key=lambda k: k.get("order", 1))
        summary = []
        overall_ok = True
        last_successful_kb = ""
        last_successful_install_date = ""

        total = len(kbs_sorted)
        for index, kb in enumerate(kbs_sorted, start=1):
            file_path = kb.get("file_path", "")
            kb_number = kb.get("kb_number", "")

            if not file_path:
                overall_ok = False
                summary.append(f"[{kb_number}] SKIP: sin ruta de archivo.")
                continue

            self._touch_job(
                job_id,
                progress_pct=round(((index - 1) / max(1, total)) * 100, 1),
                status_detail=f"Preparando {kb_number or 'KB'} [{index}/{total}]...",
            )

            stage_result = kb_stage.stage_kb_file(
                server,
                kb,
                job_id=job_id,
                batch_id=batch_id,
                source_job_id=job_id,
                method=execution_method,
                credential_override=credential_override,
            )
            remote_path = stage_result.get("remote_path") or kb_stage.build_remote_path(file_path)
            if not stage_result.get("ok"):
                overall_ok = False
                summary.append(f"[{kb_number}] FAIL copia/verificacion: {stage_result.get('message')}")
                self._save_post_patch(job_id, server_id, kb_number, False, "", [], False)
                continue

            if stage_result.get("status") == "already_present":
                summary.append(f"[{kb_number}] Archivo local reutilizado y verificado.")
            else:
                summary.append(f"[{kb_number}] Archivo copiado y verificado para instalacion.")

            self._touch_job(
                job_id,
                status_detail=f"Instalando {kb_number or 'KB'} via {method_label(execution_method)}...",
            )
            launch_ok, launch_msg, launch_payload = self._launch_install_runner(
                job_id,
                server,
                kb_number,
                remote_path,
                method=execution_method,
                credential_override=credential_override,
            )
            install_log_path = (launch_payload or {}).get("log_path") or ""
            if not launch_ok:
                overall_ok = False
                summary.append(f"[{kb_number}] FAIL instalacion: {launch_msg}")
                self._save_post_patch(
                    job_id,
                    server_id,
                    kb_number,
                    False,
                    "",
                    [],
                    False,
                    install_state="failed",
                    install_log_path=install_log_path,
                    install_message=launch_msg,
                )
                continue

            monitor_ok, install_payload = self._monitor_install_runner(
                job_id,
                server,
                kb_number,
                install_log_path,
                method=execution_method,
                credential_override=credential_override,
            )
            install_payload = install_payload or {}
            install_state = str(install_payload.get("status") or "").strip().lower()
            install_message = (
                install_payload.get("message")
                or install_payload.get("error")
                or launch_payload.get("message")
                or ""
            )
            exit_code = install_payload.get("exit_code")
            if exit_code in ("", None):
                exit_code = -1
            else:
                try:
                    exit_code = int(exit_code)
                except Exception:
                    exit_code = -1
            install_started_at = install_payload.get("started_at") or ""
            install_finished_at = install_payload.get("finished_at") or ""

            if monitor_ok and install_state in {"completed", "completed_reboot_required", "already_installed"} and exit_code in (0, 3010, 2359302):
                install_date = datetime.now().strftime("%Y-%m-%d %H:%M")
                last_successful_kb = kb_number or last_successful_kb
                last_successful_install_date = install_date
                summary.append(f"[{kb_number}] OK (exit={exit_code}): {install_message}")

                reboot_pending, rb_reason = self._check_reboot_pending(
                    job_id,
                    server,
                    execution_method,
                    credential_override=credential_override,
                )
                if exit_code == 3010 and reboot_pending is False:
                    reboot_pending = True
                    rb_reason = f"{rb_reason}, WUSA:3010" if rb_reason else "WUSA:3010"
                if reboot_pending:
                    summary.append(f"[{kb_number}] Reinicio pendiente: {rb_reason}")

                self._save_post_patch(
                    job_id,
                    server_id,
                    kb_number,
                    True,
                    install_date,
                    [],
                    bool(reboot_pending),
                    install_state=install_state,
                    install_log_path=install_log_path,
                    install_message=install_message,
                    install_exit_code=exit_code,
                    install_started_at=install_started_at,
                    install_finished_at=install_finished_at,
                )
            else:
                overall_ok = False
                failure_detail = install_message or "Sin detalle de instalacion."
                summary.append(f"[{kb_number}] FAIL instalacion (exit={exit_code}): {failure_detail}")
                self._save_post_patch(
                    job_id,
                    server_id,
                    kb_number,
                    False,
                    "",
                    [],
                    False,
                    install_state=install_state or "failed",
                    install_log_path=install_log_path,
                    install_message=failure_detail,
                    install_exit_code=exit_code,
                    install_started_at=install_started_at,
                    install_finished_at=install_finished_at,
                )

        reboot_pending, rb_reason = self._check_reboot_pending(
            job_id,
            server,
            execution_method,
            credential_override=credential_override,
        )
        if reboot_pending:
            summary.append(f"[POST] Reinicio pendiente detectado: {rb_reason}")
            if last_successful_kb:
                self._save_post_patch(
                    job_id,
                    server_id,
                    last_successful_kb,
                    True,
                    last_successful_install_date,
                    [],
                    True,
                )
            if auto_reboot:
                rb_ok, rb_out, rb_err = self._send_reboot(
                    server,
                    job_id,
                    execution_method,
                    credential_override=credential_override,
                )
                if rb_ok:
                    summary.append("[POST] Reinicio automatico enviado.")
                else:
                    overall_ok = False
                    summary.append(f"[POST] FAIL reinicio automatico: {(rb_err or rb_out).strip()}")
        elif reboot_pending is False and auto_reboot:
            summary.append("[POST] No se detecto reinicio pendiente; no se envia reinicio automatico.")

        self._touch_job(
            job_id,
            progress_pct=100 if overall_ok else 99,
            status_detail="Aplicacion de KBs terminada." if overall_ok else "Aplicacion de KBs terminada con errores.",
        )
        return overall_ok, "\n".join(summary), "" if overall_ok else "Una o mas KB no pudieron aplicarse."

    def _send_reboot(self, server, job_id, method=METHOD_POWERCLI, credential_override=None):
        self._touch_job(job_id, status_detail=f"Enviando reinicio via {method_label(method)}...")
        ok, stdout, stderr = self._run_on_guest(
            job_id,
            server,
            "Restart-Computer -Force",
            method,
            credential_override=credential_override,
        )
        if ok:
            now = _now()
            database.execute(
                "UPDATE post_patch_data SET reboot_sent_at=? "
                "WHERE server_id=? ORDER BY id DESC LIMIT 1",
                [now, server["id"]],
            )
        return ok, stdout, stderr

    @staticmethod
    def _extract_exit_code(text):
        match = re.search(r"ExitCode=(-?\d+)", text or "")
        return int(match.group(1)) if match else -1

    def _finish(self, job_id, action_type, ok, stdout, stderr, server_id=None):
        outcome = "completed" if ok else "failed"
        finish_time = _now()
        details = stdout or ""
        if stderr:
            details += f"\n[stderr]\n{stderr}"
        database.execute(
            "UPDATE jobs SET status=?, finished_at=?, heartbeat_at=?, progress_pct=?, status_detail=? WHERE id=?",
            [
                outcome,
                finish_time,
                finish_time,
                100 if ok else database.fetch_one("SELECT progress_pct FROM jobs WHERE id=?", [job_id]).get("progress_pct") or 0,
                "Finalizado correctamente." if ok else "Finalizado con errores.",
                job_id,
            ],
        )
        database.execute(
            "INSERT INTO logs (job_id, action, outcome, details) VALUES (?, ?, ?, ?)",
            [job_id, action_type, outcome, details],
        )
        if server_id:
            database.execute("UPDATE servers SET last_check=? WHERE id=?", [finish_time, server_id])

import csv
import json
import os
import re
from datetime import datetime
from functools import partial
from multiprocessing.pool import ThreadPool

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QBrush, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QTableView, QVBoxLayout, QWidget
)

from core import database
from core import guest_credentials
from core import kb_stage
from core import server_ops
from core import vcenter_client
from core.reboot_state import (
    CHECK_REBOOT_SCRIPT,
    INSTALLATION_STATE_SCRIPT,
    parse_installation_check_output,
    parse_reboot_check_output,
)
from models.server import Server
from ui.reboot_dialog import RebootDialog
from ui.ui_components import FilterableTableView, FlowLayout, create_card


POST_BOOT_SCRIPT = (
    "(Get-CimInstance -ClassName Win32_OperatingSystem)"
    ".LastBootUpTime.ToString('yyyy-MM-dd HH:mm:ss')"
)

RECENT_KBS_SCRIPT = (
    "Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 30 | "
    "ForEach-Object { \"$($_.HotFixID)|$($_.InstalledOn.ToString('yyyy-MM-dd'))\" }"
)

# Col 0 = checkbox; data columns start at 1
_C_CHECK = 0
_C_SERVER = 1
_C_IP = 2
_C_DOMAIN = 3
_C_TYPE = 4
_C_OS = 5
_C_SNAPSHOT = 6
_C_SNAPSHOT_DT = 7
_C_DISK = 8
_C_PRE_BOOT = 9
_C_PRE_KB = 10
_C_PRE_DT = 11
_C_TGT_KB = 12
_C_INST = 13
_C_INST_DT = 14
_C_INSTALL_STATE = 15
_C_NEW_KBS = 16
_C_REBOOT_POST = 17
_C_POST_BOOT = 18
_C_VERIF = 19
_MAX_PARALLEL_WORKERS = 8


def _target_detection_script(target_kb):
    return rf"""
$target = '{target_kb}'
$foundBy = New-Object System.Collections.Generic.List[string]
$installDate = ''

try {{
    $hotfix = Get-HotFix -Id $target -ErrorAction SilentlyContinue |
        Sort-Object InstalledOn -Descending |
        Select-Object -First 1
    if ($hotfix) {{
        $foundBy.Add('Get-HotFix') | Out-Null
        if ($hotfix.InstalledOn) {{
            $installDate = $hotfix.InstalledOn.ToString('yyyy-MM-dd')
        }}
    }}
}} catch {{}}

try {{
    $qfe = Get-CimInstance -ClassName Win32_QuickFixEngineering -ErrorAction SilentlyContinue |
        Where-Object {{ $_.HotFixID -eq $target }} |
        Select-Object -First 1
    if ($qfe) {{
        if (-not $foundBy.Contains('QFE')) {{
            $foundBy.Add('QFE') | Out-Null
        }}
        if (-not $installDate -and $qfe.InstalledOn) {{
            try {{
                $installDate = ([datetime]::Parse($qfe.InstalledOn)).ToString('yyyy-MM-dd')
            }} catch {{}}
        }}
    }}
}} catch {{}}

try {{
    $dismMatch = dism.exe /online /Get-Packages /Format:Table 2>$null |
        Select-String -Pattern $target -SimpleMatch
    if ($dismMatch) {{
        if (-not $foundBy.Contains('DISM')) {{
            $foundBy.Add('DISM') | Out-Null
        }}
    }}
}} catch {{}}

try {{
    $pkg = Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\Packages' -ErrorAction SilentlyContinue |
        Where-Object {{ $_.PSChildName -like "*$target*" }} |
        Select-Object -First 1
    if ($pkg) {{
        if (-not $foundBy.Contains('CBSRegistry')) {{
            $foundBy.Add('CBSRegistry') | Out-Null
        }}
    }}
}} catch {{}}

if ($foundBy.Count -gt 0) {{
    Write-Output "FOUND:$($foundBy -join ',')|$installDate"
}} else {{
    Write-Output 'NOT_FOUND'
}}
"""


def _install_log_path_for_kb(target_kb):
    base_name = (target_kb or "").strip().upper() or "install"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", base_name).strip("._") or "install"
    return f"{kb_stage.REMOTE_KB_DIR}\\{safe_name}.portal_install.json"


def _server_run_payload(server):
    return {
        "name": server.name,
        "ip": server.ip,
        "domain": server.domain,
        "is_virtual": server.is_virtual,
    }


def _normalize_vm_key(value):
    return str(value or "").strip().lower()


def _build_vm_index(vms):
    index = {}
    for vm in vms or []:
        candidates = [
            vm.get("Name"),
            vm.get("HostName"),
            vm.get("IP"),
        ]
        candidates.extend((vm.get("AllIPs") or "").split(","))
        for value in candidates:
            key = _normalize_vm_key(value)
            if key and key not in index:
                index[key] = vm
    return index


def _find_vm_for_server(server, vm_index, vms):
    for candidate in [server.ip or server.name, server.name]:
        key = _normalize_vm_key(candidate)
        if key and key in vm_index:
            return vm_index[key]
    ok_find, _, vm = vcenter_client.find_vm(server.ip or server.name, vms=vms)
    if not vm and server.name and server.ip and server.name != server.ip:
        ok_find, _, vm = vcenter_client.find_vm(server.name, vms=vms)
    return vm if ok_find else None


def _load_scoped_rows(table_name, server_ids, job_id):
    if not server_ids:
        return {}
    placeholders = ",".join("?" * len(server_ids))
    if job_id is None:
        rows = database.fetch_all(
            f"SELECT * FROM {table_name} WHERE job_id IS NULL AND server_id IN ({placeholders}) "
            "ORDER BY server_id ASC, id DESC",
            server_ids,
        )
    else:
        rows = database.fetch_all(
            f"SELECT * FROM {table_name} WHERE job_id=? AND server_id IN ({placeholders}) "
            "ORDER BY server_id ASC, id DESC",
            [job_id, *server_ids],
        )
    scoped = {}
    for row in rows:
        scoped.setdefault(row["server_id"], row)
    return scoped


class _SnapshotWorker(QThread):
    one_done = Signal(int, str, str)
    all_done = Signal()

    def __init__(self, server_ids):
        super().__init__()
        self._ids = server_ids

    def run(self):
        ok, msg, vms = vcenter_client.list_vms(include_snapshots=True)
        if not ok:
            self.all_done.emit()
            return

        for server_id in self._ids:
            server = Server.get(server_id)
            if not server:
                continue
            ok_find, _, vm = vcenter_client.find_vm(server.ip or server.name, vms=vms)
            if not vm and server.name and server.ip and server.name != server.ip:
                ok_find, _, vm = vcenter_client.find_vm(server.name, vms=vms)
            if ok_find and vm:
                self.one_done.emit(
                    server_id,
                    vm.get("LastSnapshotName") or "",
                    vm.get("LastSnapshotCreated") or "",
                )
        self.all_done.emit()


class _SystemWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, object)
    all_done = Signal()
    MAX_WORKERS = _MAX_PARALLEL_WORKERS

    def __init__(self, server_ids, mode=server_ops.METHOD_POWERCLI):
        super().__init__()
        self._ids = server_ids
        self._mode = mode
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def _query_one(self, server, vm_index, vms):
        vm = _find_vm_for_server(server, vm_index, vms)

        try:
            ok_pc, msg_pc, payload = vcenter_client.collect_system_info_via_powercli(
                server.ip or server.name,
                domain=server.domain,
                probe_if_unknown=True,
                vms=vms,
                vm=vm,
            )
        except Exception as exc:
            ok_pc, msg_pc, payload = False, f"Excepcion PowerCLI: {exc}", {}
        if not ok_pc:
            payload = {
                "domain": server.domain or "Desconocido",
                "ip": server.ip or "",
                "in_vcenter": bool(vm),
                "vcenter_vm_name": vm.get("Name") if vm else "",
                "is_virtual": bool(vm),
                "free_space_c": "",
                "last_boot": "",
                "last_snapshot_name": vm.get("LastSnapshotName") if vm else "",
                "last_snapshot_created": vm.get("LastSnapshotCreated") if vm else "",
                "message": msg_pc,
            }
        else:
            payload["in_vcenter"] = True
            payload["vcenter_vm_name"] = vm.get("Name") if vm else payload.get("vcenter_vm_name", "")
        return server.id, payload, server.name

    def run(self):
        servers = []
        for server_id in self._ids:
            if self._cancel:
                break
            server = Server.get(server_id)
            if server:
                servers.append(server)

        total = len(servers)
        if total <= 0:
            self.all_done.emit()
            return

        ok_vc, _, vms = vcenter_client.list_vms(include_snapshots=True)
        if not ok_vc:
            vms = []
        vm_index = _build_vm_index(vms)
        max_workers = min(self.MAX_WORKERS, total)
        self.progress.emit(0, total, f"Actualizando sistema en paralelo ({max_workers} a la vez)...")

        pool = ThreadPool(processes=max_workers)
        try:
            worker_fn = partial(self._query_one, vm_index=vm_index, vms=vms)
            for completed, result in enumerate(pool.imap_unordered(worker_fn, servers), start=1):
                if self._cancel:
                    pool.terminate()
                    break

                server_id, payload, server_name = result
                server = next((item for item in servers if item.id == server_id), None)
                if server is None:
                    continue

                database.execute(
                    "UPDATE servers SET ip=?, domain=?, is_virtual=?, in_vcenter=?, vcenter_vm_name=?, os_full=?, os_version=?, "
                    "manufacturer=?, model=?, last_boot=?, free_space_c=?, last_kb=?, "
                    "last_snapshot_name=?, last_snapshot_created=? WHERE id=?",
                    [
                        payload.get("ip") or server.ip or "",
                        payload.get("domain") or server.domain or "Desconocido",
                        1 if payload.get("is_virtual") else 0,
                        1 if payload.get("in_vcenter") else 0,
                        payload.get("vcenter_vm_name") or "",
                        payload.get("os_full") or "",
                        payload.get("os_version") or "",
                        payload.get("manufacturer") or "",
                        payload.get("model") or "",
                        payload.get("last_boot") or "",
                        payload.get("free_space_c") or "",
                        payload.get("last_kb") or "",
                        payload.get("last_snapshot_name") or "",
                        payload.get("last_snapshot_created") or "",
                        server_id,
                    ],
                )
                self.progress.emit(completed, total, f"Sistema listo: {server_name}")
                self.one_done.emit(server_id, payload)
            else:
                pool.close()
        finally:
            try:
                pool.join()
            except Exception:
                pass

        self.all_done.emit()


class _PreWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, str, str, str)
    all_done = Signal()
    MAX_WORKERS = _MAX_PARALLEL_WORKERS

    def __init__(self, server_ids, method=server_ops.METHOD_POWERCLI, credential_overrides=None):
        super().__init__()
        self._ids = server_ids
        self._method = method
        self._credential_overrides = credential_overrides or {}
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def _capture_one(self, server):
        pre_kb_script = (
            "Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1 | "
            "ForEach-Object { \"$($_.HotFixID)|$($_.InstalledOn.ToString('yyyy-MM-dd'))\" }"
        )
        last_kb = ""
        last_kb_date = ""
        last_reboot = ""

        credential_override = self._credential_overrides.get(server.id)
        try:
            ok, stdout, _ = server_ops.run_script(
                _server_run_payload(server),
                pre_kb_script,
                timeout=120,
                method=self._method,
                credential_override=credential_override,
            )
            if ok and "|" in (stdout or ""):
                parts = stdout.strip().split("|", 1)
                last_kb = parts[0].strip()
                last_kb_date = parts[1].strip() if len(parts) > 1 else ""
        except Exception as exc:
            last_kb = f"Error: {exc}"

        try:
            ok, stdout, _ = server_ops.run_script(
                _server_run_payload(server),
                POST_BOOT_SCRIPT,
                timeout=120,
                method=self._method,
                credential_override=credential_override,
            )
            if ok:
                last_reboot = stdout.strip()
        except Exception as exc:
            last_reboot = f"Error: {exc}"

        return server.id, last_kb, last_kb_date, last_reboot, server.name

    def run(self):
        servers = []
        for server_id in self._ids:
            if self._cancel:
                break
            server = Server.get(server_id)
            if server:
                servers.append(server)

        total = len(servers)
        if total <= 0:
            self.all_done.emit()
            return

        max_workers = min(self.MAX_WORKERS, total)
        self.progress.emit(0, total, f"Capturando PRE en paralelo ({max_workers} a la vez)...")

        pool = ThreadPool(processes=max_workers)
        try:
            for completed, result in enumerate(pool.imap_unordered(self._capture_one, servers), start=1):
                if self._cancel:
                    pool.terminate()
                    break
                server_id, last_kb, last_kb_date, last_reboot, server_name = result
                self.progress.emit(completed, total, f"PRE listo: {server_name}")
                self.one_done.emit(server_id, last_kb, last_kb_date, last_reboot)
            else:
                pool.close()
        finally:
            try:
                pool.join()
            except Exception:
                pass
        self.all_done.emit()


class _PostWorker(QThread):
    progress = Signal(int, int, str)
    one_done = Signal(int, object)
    all_done = Signal()
    MAX_WORKERS = _MAX_PARALLEL_WORKERS

    def __init__(
        self,
        server_ids,
        job_id,
        target_kb,
        method=server_ops.METHOD_POWERCLI,
        credential_overrides=None,
    ):
        super().__init__()
        self._ids = server_ids
        self._job_id = job_id
        self._target_kb = target_kb
        self._method = method
        self._credential_overrides = credential_overrides or {}
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def _run_remote(self, server, script_text, timeout):
        return server_ops.run_script(
            _server_run_payload(server),
            script_text,
            timeout=timeout,
            method=self._method,
            credential_override=self._credential_overrides.get(server.id),
        )

    def _load_recent_kbs(self, server):
        current_kbs = {}
        ok, stdout, _ = self._run_remote(server, RECENT_KBS_SCRIPT, 120)
        if ok and stdout:
            for line in stdout.strip().splitlines():
                if "|" not in line:
                    continue
                kb_id, kb_date = line.split("|", 1)
                current_kbs[kb_id.strip()] = kb_date.strip()
        return current_kbs

    def _load_install_log(self, server, target_kb, existing_post=None):
        log_path = (
            (existing_post or {}).get("install_log_path")
            or _install_log_path_for_kb(target_kb)
        )
        script = rf"""
$path = '{log_path}'
if (-not (Test-Path -LiteralPath $path)) {{
    [PSCustomObject]@{{ Exists = $false; LogPath = $path }} | ConvertTo-Json -Compress
    return
}}
try {{
    $raw = Get-Content -LiteralPath $path -Raw -ErrorAction Stop
    if ([string]::IsNullOrWhiteSpace($raw)) {{
        [PSCustomObject]@{{ Exists = $true; LogPath = $path; Status = ''; Message = 'Log vacio'; ExitCode = $null }} | ConvertTo-Json -Compress
        return
    }}
    $obj = $raw | ConvertFrom-Json -ErrorAction Stop
    $obj | Add-Member -NotePropertyName Exists -NotePropertyValue $true -Force
    $obj | Add-Member -NotePropertyName LogPath -NotePropertyValue $path -Force
    $obj | ConvertTo-Json -Compress -Depth 6
}} catch {{
    [PSCustomObject]@{{ Exists = $true; LogPath = $path; Status = 'failed'; Message = $_.Exception.Message; ExitCode = $null }} | ConvertTo-Json -Compress
}}
"""
        ok, stdout, _ = self._run_remote(server, script, 90)
        if not ok:
            return {}
        for line in (stdout or "").splitlines()[::-1]:
            line = line.strip()
            if not (line.startswith("{") and line.endswith("}")):
                continue
            try:
                return json.loads(line)
            except Exception:
                return {}
        return {}

    def _detect_target(self, server, target_kb, current_kbs):
        result = {
            "installed": False,
            "install_date": "",
            "found_by": "",
        }
        target = (target_kb or "").strip().upper()
        if not target:
            return result

        for kb_id, kb_date in current_kbs.items():
            if kb_id.upper() == target:
                result["installed"] = True
                result["install_date"] = kb_date
                result["found_by"] = "Get-HotFix"
                return result

        ok, stdout, _ = self._run_remote(server, _target_detection_script(target), 180)
        text = (stdout or "").strip()
        if ok and text.startswith("FOUND:"):
            payload = text.split("FOUND:", 1)[1]
            found_by, _, install_date = payload.partition("|")
            result["installed"] = True
            result["install_date"] = install_date.strip()
            result["found_by"] = found_by.strip()
        return result

    def _verify_one(self, server):
        server_id = server.id
        existing_post = None
        if self._job_id is None:
            existing_post = database.fetch_one(
                "SELECT * FROM post_patch_data WHERE job_id IS NULL AND server_id=? ORDER BY id DESC LIMIT 1",
                [server_id],
            )
        elif self._job_id:
            existing_post = None
            existing_post = database.fetch_one(
                "SELECT * FROM post_patch_data WHERE job_id=? AND server_id=? ORDER BY id DESC LIMIT 1",
                [self._job_id, server_id],
            )

        result = {
            "server_id": server_id,
            "target_kb_installed": False,
            "target_kb_install_date": "",
            "install_state": "",
            "install_message": "",
            "install_log_path": "",
            "install_exit_code": None,
            "new_kbs": [],
            "reboot_pending": False,
            "reboot_reasons": "",
            "still_installing": False,
            "install_reasons": "",
            "error": "",
            "last_boot_post": "",
        }

        try:
            current_kbs = self._load_recent_kbs(server)
            install_log = self._load_install_log(server, self._target_kb, existing_post)
            result["install_state"] = (install_log.get("status") or existing_post.get("install_state") or "") if existing_post else (install_log.get("status") or "")
            result["install_message"] = (install_log.get("message") or existing_post.get("install_message") or "") if existing_post else (install_log.get("message") or "")
            result["install_log_path"] = (install_log.get("LogPath") or install_log.get("log_path") or existing_post.get("install_log_path") or "") if existing_post else (install_log.get("LogPath") or install_log.get("log_path") or "")
            result["install_exit_code"] = install_log.get("exit_code", install_log.get("ExitCode"))
            if result["install_exit_code"] in ("", None) and existing_post:
                result["install_exit_code"] = existing_post.get("install_exit_code")

            if self._job_id is None:
                pre_row = database.fetch_one(
                    "SELECT * FROM pre_patch_data WHERE job_id IS NULL AND server_id=? ORDER BY id DESC LIMIT 1",
                    [server_id],
                )
            elif self._job_id:
                pre_row = database.fetch_one(
                    "SELECT * FROM pre_patch_data WHERE job_id=? AND server_id=? ORDER BY id DESC LIMIT 1",
                    [self._job_id, server_id],
                )
            else:
                pre_row = None
            pre_kb = (pre_row or {}).get("last_kb", "")
            result["new_kbs"] = [
                {"kb": kb_id, "date": kb_date}
                for kb_id, kb_date in current_kbs.items()
                if kb_id != pre_kb
            ]

            target_state = self._detect_target(server, self._target_kb, current_kbs)
            result["target_kb_installed"] = target_state["installed"]
            result["target_kb_install_date"] = target_state["install_date"]

            ok_boot, stdout_boot, _ = self._run_remote(server, POST_BOOT_SCRIPT, 60)
            if ok_boot:
                result["last_boot_post"] = (stdout_boot or "").strip()

            ok_reboot, stdout_reboot, _ = self._run_remote(server, CHECK_REBOOT_SCRIPT, 60)
            if ok_reboot:
                pending, reboot_reasons, _ = parse_reboot_check_output(stdout_reboot)
                if pending:
                    result["reboot_pending"] = True
                    result["reboot_reasons"] = reboot_reasons

            if not result["target_kb_installed"] and not result["reboot_pending"]:
                install_state = str(result.get("install_state") or "").strip().lower()
                if install_state in {"queued", "starting", "running"}:
                    result["still_installing"] = True
                    result["install_reasons"] = result.get("install_message") or install_state
                elif install_state == "failed":
                    result["error"] = result.get("install_message") or "La instalacion remota reporto fallo."

            if not result["target_kb_installed"] and not result["reboot_pending"] and not result["still_installing"] and not result["error"]:
                ok_state, stdout_state, stderr_state = self._run_remote(
                    server,
                    INSTALLATION_STATE_SCRIPT,
                    60,
                )
                if not ok_state:
                    raise RuntimeError((stderr_state or stdout_state or "").strip())

                state, reasons, raw = parse_installation_check_output(stdout_state)
                if state == "still_installing":
                    has_previous_stable = bool(
                        existing_post and (
                            existing_post.get("target_kb_installed")
                            or existing_post.get("reboot_pending")
                            or existing_post.get("target_kb_install_date")
                            or existing_post.get("reboot_sent_at")
                        )
                    )
                    if has_previous_stable:
                        result["target_kb_installed"] = bool(existing_post.get("target_kb_installed"))
                        result["target_kb_install_date"] = (
                            result["target_kb_install_date"]
                            or existing_post.get("target_kb_install_date")
                            or ""
                        )
                        result["reboot_pending"] = bool(existing_post.get("reboot_pending"))
                        result["reboot_reasons"] = existing_post.get("reboot_reasons") or ""
                        result["last_boot_post"] = (
                            result["last_boot_post"]
                            or existing_post.get("last_boot_post")
                            or ""
                        )
                    else:
                        result["still_installing"] = True
                        result["install_reasons"] = reasons or raw

            # Regla de seguridad operativa: si el KB objetivo se instalo en este ciclo
            # y no hubo cambio de boot respecto al PRE, se marca reinicio pendiente.
            target_kb_upper = (self._target_kb or "").strip().upper()
            pre_kb_upper = (pre_kb or "").strip().upper()
            if (
                target_kb_upper
                and result["target_kb_installed"]
                and not result["reboot_pending"]
                and target_kb_upper != pre_kb_upper
            ):
                pre_boot = ((pre_row or {}).get("last_reboot") or "").strip()
                post_boot = (result.get("last_boot_post") or "").strip()
                if pre_boot and post_boot and pre_boot == post_boot:
                    result["reboot_pending"] = True
                    policy_reason = "Policy:InstalledWithoutPostReboot"
                    if result.get("reboot_reasons"):
                        result["reboot_reasons"] = f"{result['reboot_reasons']}, {policy_reason}"
                    else:
                        result["reboot_reasons"] = policy_reason

            if existing_post and result["target_kb_installed"] and not result["target_kb_install_date"]:
                result["target_kb_install_date"] = existing_post.get("target_kb_install_date") or ""

        except Exception as exc:
            result["error"] = str(exc)

        return server_id, result, server.name

    def run(self):
        servers = []
        for server_id in self._ids:
            if self._cancel:
                break
            server = Server.get(server_id)
            if server:
                servers.append(server)

        total = len(servers)
        if total <= 0:
            self.all_done.emit()
            return

        max_workers = min(self.MAX_WORKERS, total)
        self.progress.emit(0, total, f"Verificando POST en paralelo ({max_workers} a la vez)...")

        pool = ThreadPool(processes=max_workers)
        try:
            for completed, result in enumerate(pool.imap_unordered(self._verify_one, servers), start=1):
                if self._cancel:
                    pool.terminate()
                    break
                server_id, payload, server_name = result
                self.progress.emit(completed, total, f"POST listo: {server_name}")
                self.one_done.emit(server_id, payload)
            else:
                pool.close()
        finally:
            try:
                pool.join()
            except Exception:
                pass
        self.all_done.emit()


class ValidationPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._snapshot_worker = None
        self._post_results = {}
        self._pre_locked = False
        self._pending_snapshot_ids = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        context_card, context_layout = create_card(
            "Contexto de validacion",
            "",
        )
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Job:"))
        self.cmb_job = QComboBox()
        self.cmb_job.setMinimumWidth(320)
        top_row.addWidget(self.cmb_job)
        top_row.addWidget(QLabel("KB objetivo:"))
        self.cmb_target_kb = QComboBox()
        self.cmb_target_kb.setMinimumWidth(180)
        self.cmb_target_kb.setEditable(True)
        self.cmb_target_kb.setInsertPolicy(QComboBox.NoInsert)
        top_row.addWidget(self.cmb_target_kb)
        self.btn_refresh = QPushButton("Recargar jobs")
        top_row.addWidget(self.btn_refresh)
        top_row.addStretch()
        context_layout.addLayout(top_row)
        layout.addWidget(context_card)

        actions_card, actions_layout = create_card(
            "Acciones",
            "",
        )
        btn_row = FlowLayout()
        self.btn_pre_powercli = QPushButton("PRE PowerCLI")
        for btn in [self.btn_pre_powercli]:
            btn_row.addWidget(btn)
        actions_layout.addLayout(btn_row)

        btn_row_2 = FlowLayout()
        self.btn_post_powercli = QPushButton("POST PowerCLI")
        self.btn_reboot_powercli = QPushButton("Reiniciar PowerCLI...")
        for btn in [
            self.btn_post_powercli,
            self.btn_reboot_powercli,
        ]:
            btn_row_2.addWidget(btn)
        actions_layout.addLayout(btn_row_2)
        layout.addWidget(actions_card)

        self.model = QStandardItemModel(0, 20)
        self.model.setHorizontalHeaderLabels([
            "Sel", "Servidor", "IP", "Dominio", "Tipo", "SO",
            "Ultimo snapshot", "Fecha snapshot", "Espacio C",
            "Ultimo boot PRE", "KB PRE", "Fecha PRE",
            "KB objetivo", "Instalado", "Fecha instalacion", "Estado instalacion",
            "KBs nuevos", "Reinicio POST", "Ultimo boot POST", "Verificado en",
        ])

        table_card, table_layout = create_card(
            "Matriz de validacion",
            "",
        )
        table_actions = FlowLayout()
        self.btn_mark_all = QPushButton("Marcar visibles")
        self.btn_unmark_all = QPushButton("Desmarcar visibles")
        self.btn_select_all_rows = QPushButton("Seleccionar filas visibles")
        self.btn_clear_row_selection = QPushButton("Limpiar seleccion")
        self.btn_clear_filters = QPushButton("Limpiar filtros")
        self.btn_export_csv = QPushButton("Exportar CSV")
        for button in [
            self.btn_mark_all,
            self.btn_unmark_all,
            self.btn_select_all_rows,
            self.btn_clear_row_selection,
            self.btn_clear_filters,
            self.btn_export_csv,
        ]:
            table_actions.addWidget(button)
        table_layout.addLayout(table_actions)

        self.table = FilterableTableView(checkbox_column=_C_CHECK)
        self.table.setModel(self.model)
        self.table.set_scroll_with_parent(True)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        table_layout.addWidget(self.table)
        layout.addWidget(table_card, 1)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.cmb_job.currentIndexChanged.connect(self._on_job_changed)
        self.cmb_target_kb.currentIndexChanged.connect(self._load_from_db)
        self.cmb_target_kb.currentTextChanged.connect(lambda _text: self._load_from_db())
        self.btn_refresh.clicked.connect(self._reload_jobs)
        self.btn_pre_powercli.clicked.connect(lambda: self.on_capture_pre(server_ops.METHOD_POWERCLI))
        self.btn_post_powercli.clicked.connect(lambda: self.on_verify_post(server_ops.METHOD_POWERCLI))
        self.btn_reboot_powercli.clicked.connect(lambda: self.on_reboot(server_ops.METHOD_POWERCLI))
        self.btn_mark_all.clicked.connect(lambda: self.table.set_all_checked(True))
        self.btn_unmark_all.clicked.connect(lambda: self.table.set_all_checked(False))
        self.btn_select_all_rows.clicked.connect(self.table.select_all_visible_rows)
        self.btn_clear_row_selection.clicked.connect(self.table.clear_row_selection)
        self.btn_clear_filters.clicked.connect(self.table.clear_filters)
        self.btn_export_csv.clicked.connect(self.on_export_csv)
        self.table.clicked.connect(self._on_table_clicked)

        self._reload_jobs()

    def _on_table_clicked(self, index):
        """Clicking any cell (except checkbox) toggles the checkbox for that row."""
        source_index = self.table.map_to_source(index)
        if not source_index.isValid() or source_index.column() == _C_CHECK:
            return
        row = source_index.row()
        check_item = self.model.item(row, _C_CHECK)
        if not check_item:
            return
        new_state = Qt.Unchecked if check_item.checkState() == Qt.Checked else Qt.Checked
        check_item.setCheckState(new_state)

    def _checked_server_ids(self):
        ids = []
        for row in range(self.model.rowCount()):
            check_item = self.model.item(row, _C_CHECK)
            server_item = self.model.item(row, _C_SERVER)
            if check_item and check_item.checkState() == Qt.Checked and server_item:
                sid = server_item.data(Qt.UserRole)
                if sid:
                    ids.append(sid)
        return ids

    @staticmethod
    def _split_last_kb_text(last_kb_text):
        text = (last_kb_text or "").strip()
        if " @ " in text:
            kb_number, kb_date = text.split(" @ ", 1)
            return kb_number.strip(), kb_date.strip()
        return text, ""

    def _current_target_kb(self):
        data = self.cmb_target_kb.currentData()
        text = (self.cmb_target_kb.currentText() or "").strip()
        if data not in (None, ""):
            return str(data).strip()
        if self.cmb_target_kb.currentIndex() == 0:
            placeholder = (self.cmb_target_kb.itemText(0) or "").strip()
            if text == placeholder:
                return ""
        return text

    def _reload_jobs(self):
        current_job_id = self.cmb_job.currentData()
        self.cmb_job.blockSignals(True)
        self.cmb_job.clear()
        self.cmb_job.addItem("(sin job - todos los servidores)", None)

        rows = database.fetch_all(
            "SELECT DISTINCT j.id, j.scheduled_time "
            "FROM jobs j WHERE j.action_type = 'Aplicar KB(s)' "
            "ORDER BY j.scheduled_time DESC LIMIT 50"
        )

        selected_index = 0
        seen = set()
        for row in rows:
            job_id = row["id"]
            if job_id in seen:
                continue
            seen.add(job_id)
            self.cmb_job.addItem(
                f"Job #{job_id} | {str(row.get('scheduled_time', ''))[:16]}",
                job_id,
            )
            if current_job_id == job_id:
                selected_index = self.cmb_job.count() - 1

        self.cmb_job.blockSignals(False)
        self.cmb_job.setCurrentIndex(selected_index)
        self._on_job_changed()

    def _update_pre_lock_state(self):
        job_id = self.cmb_job.currentData()
        if not job_id:
            self._pre_locked = False
            self.btn_pre_powercli.setText("PRE PowerCLI")
            self.btn_pre_powercli.setEnabled(True)
            return

        row = database.fetch_one(
            "SELECT COUNT(*) AS total FROM pre_patch_data WHERE job_id=?",
            [job_id],
        )
        self._pre_locked = bool(row and row.get("total"))
        if self._pre_locked:
            self.btn_pre_powercli.setText("PRE capturado")
            self.btn_pre_powercli.setEnabled(False)
        else:
            self.btn_pre_powercli.setText("PRE PowerCLI")
            self.btn_pre_powercli.setEnabled(True)

    def _on_job_changed(self):
        self.cmb_target_kb.blockSignals(True)
        self.cmb_target_kb.clear()
        self.cmb_target_kb.addItem("(cualquier KB nuevo)", "")

        job_id = self.cmb_job.currentData()
        if job_id:
            rows = database.fetch_all(
                "SELECT DISTINCT parameters FROM jobs WHERE id=?",
                [job_id],
            )
            seen = set()
            for row in rows:
                try:
                    params = json.loads(row.get("parameters") or "{}")
                except Exception:
                    params = {}
                for kb in params.get("kbs", []):
                    kb_number = (kb.get("kb_number") or "").strip()
                    if kb_number and kb_number not in seen:
                        seen.add(kb_number)
                        self.cmb_target_kb.addItem(kb_number, kb_number)

        self.cmb_target_kb.setCurrentIndex(1 if self.cmb_target_kb.count() > 1 else 0)
        self.cmb_target_kb.blockSignals(False)
        self._update_pre_lock_state()
        self._load_from_db()

    def _get_server_ids(self):
        job_id = self.cmb_job.currentData()
        if not job_id:
            return [server.id for server in Server.all()]
        return [
            row["server_id"]
            for row in database.fetch_all(
                "SELECT DISTINCT server_id FROM jobs WHERE id=?",
                [job_id],
            )
            if row["server_id"]
        ]

    def _load_from_db(self):
        self.model.removeRows(0, self.model.rowCount())
        self._post_results = {}

        job_id = self.cmb_job.currentData()
        server_ids = self._get_server_ids()
        if not server_ids:
            self.lbl_status.setText("No hay servidores para este job.")
            return

        placeholders = ",".join("?" * len(server_ids))
        server_rows = {
            row["id"]: row
            for row in database.fetch_all(
                f"SELECT * FROM servers WHERE id IN ({placeholders})",
                server_ids,
            )
        }

        pre_map = {}
        post_map = {}
        pre_map = _load_scoped_rows("pre_patch_data", server_ids, job_id)
        post_map = _load_scoped_rows("post_patch_data", server_ids, job_id)

        target_kb = self._current_target_kb()
        virtual_ids = []

        for server_id in server_ids:
            server_row = server_rows.get(server_id, {})
            pre_row = pre_map.get(server_id, {})
            post_row = post_map.get(server_id, {})

            fallback_kb, fallback_kb_date = self._split_last_kb_text(server_row.get("last_kb") or "")
            pre_kb = pre_row.get("last_kb") or fallback_kb
            pre_date = pre_row.get("last_kb_date") or fallback_kb_date
            pre_boot = pre_row.get("last_reboot") or server_row.get("last_boot") or ""

            installed = bool(post_row.get("target_kb_installed", False))
            reboot_pending = bool(post_row.get("reboot_pending", False))
            type_text = "Virtual" if server_row.get("is_virtual") else (
                "Fisico" if (server_row.get("manufacturer") or server_row.get("model")) else "Desconocido"
            )
            if server_row.get("is_virtual"):
                virtual_ids.append(server_id)

            try:
                new_kbs_str = ", ".join(
                    item["kb"] for item in json.loads(post_row.get("new_kbs") or "[]")
                ) if post_row else ""
            except Exception:
                new_kbs_str = ""

            installed_text = ""
            reboot_text = ""
            install_state_text = ""
            if post_row:
                installed_text = "Si" if installed else "No"
                state = (post_row.get("install_state") or "").strip()
                state_msg = (post_row.get("install_message") or "").strip()
                exit_code = post_row.get("install_exit_code")
                install_state_text = state
                if state_msg:
                    install_state_text = f"{install_state_text}: {state_msg}" if install_state_text else state_msg
                if exit_code not in ("", None):
                    install_state_text = f"{install_state_text} (exit={exit_code})".strip()
                if post_row.get("reboot_sent_at"):
                    reboot_text = f"Enviado {post_row.get('reboot_sent_at')}"
                elif reboot_pending:
                    reboot_reasons = post_row.get("reboot_reasons") or ""
                    reboot_text = f"Pendiente ({reboot_reasons})" if reboot_reasons else "Pendiente"
                else:
                    reboot_text = "No"

            check_item = QStandardItem("")
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check_item.setCheckState(Qt.Unchecked)

            items = [
                check_item,
                QStandardItem(server_row.get("name") or ""),
                QStandardItem(server_row.get("ip") or ""),
                QStandardItem(server_row.get("domain") or ""),
                QStandardItem(type_text),
                QStandardItem(server_row.get("os_full") or ""),
                QStandardItem(server_row.get("last_snapshot_name") or ""),
                QStandardItem(server_row.get("last_snapshot_created") or ""),
                QStandardItem(server_row.get("free_space_c") or ""),
                QStandardItem(pre_boot),
                QStandardItem(pre_kb),
                QStandardItem(pre_date),
                QStandardItem(post_row.get("target_kb") or target_kb),
                QStandardItem(installed_text),
                QStandardItem(post_row.get("target_kb_install_date") or ""),
                QStandardItem(install_state_text),
                QStandardItem(new_kbs_str),
                QStandardItem(reboot_text),
                QStandardItem(post_row.get("last_boot_post") or ""),
                QStandardItem(str(post_row.get("verified_at") or "")),
            ]

            color = self._status_color(installed, reboot_pending, bool(post_row))
            for item in items:
                item.setEditable(False)
                if color:
                    item.setBackground(QBrush(color))
            # Restore proper flags for checkbox after setEditable(False)
            check_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            items[_C_SERVER].setData(server_id, Qt.UserRole)
            self.model.appendRow(items)

            if post_row:
                self._post_results[server_id] = {
                    "reboot_pending": reboot_pending,
                    "reboot_sent_at": post_row.get("reboot_sent_at"),
                }

        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(_C_CHECK, 32)
        self.lbl_status.setText(
            f"{len(server_ids)} servidor(es) | Job: {self.cmb_job.currentText()}"
        )

        self._pending_snapshot_ids = virtual_ids
        if virtual_ids and self.isVisible():
            self._refresh_snapshots(virtual_ids)

    def _refresh_snapshots(self, server_ids):
        if self._snapshot_worker and self._snapshot_worker.isRunning():
            return
        self._snapshot_worker = _SnapshotWorker(server_ids)
        self._snapshot_worker.one_done.connect(self._on_snapshot_done)
        self._snapshot_worker.all_done.connect(lambda: None)
        self._snapshot_worker.start()

    def _on_snapshot_done(self, server_id, snapshot_name, snapshot_created):
        database.execute(
            "UPDATE servers SET last_snapshot_name=?, last_snapshot_created=? WHERE id=?",
            [snapshot_name, snapshot_created, server_id],
        )
        row = self._find_row(server_id)
        if row == -1:
            return
        self.model.item(row, _C_SNAPSHOT).setText(snapshot_name)
        self.model.item(row, _C_SNAPSHOT_DT).setText(snapshot_created)

    def _status_color(self, installed, reboot_pending, has_post):
        if not has_post:
            return None
        if reboot_pending:
            return QColor(255, 236, 153)   # light amber
        return QColor(198, 239, 206) if installed else QColor(255, 199, 206)

    def _find_row(self, server_id):
        for row in range(self.model.rowCount()):
            item = self.model.item(row, _C_SERVER)
            if item and item.data(Qt.UserRole) == server_id:
                return row
        return -1

    def _paint_row(self, row, color):
        if color is None:
            return
        brush = QBrush(color)
        for col in range(self.model.columnCount()):
            item = self.model.item(row, col)
            if item:
                item.setBackground(brush)

    def on_query_system(self, method=server_ops.METHOD_POWERCLI):
        server_ids = self._get_server_ids()
        if not server_ids:
            QMessageBox.warning(self, "Sistema", "No hay servidores.")
            return
        method_title = server_ops.method_label(method)
        self._set_busy(True, f"Actualizando sistema via {method_title} en {len(server_ids)} servidor(es)...")
        self._worker = _SystemWorker(server_ids, mode=method)
        self._worker.progress.connect(
            lambda current, total, msg: self.lbl_status.setText(f"[{current}/{total}] {msg}")
        )
        self._worker.one_done.connect(self._on_system_done)
        self._worker.all_done.connect(lambda: self._set_busy(False))
        self._worker.start()

    def _on_system_done(self, server_id, payload):
        row = self._find_row(server_id)
        if row == -1:
            return
        type_text = "Virtual" if payload.get("is_virtual") else "Fisico"
        self.model.item(row, _C_IP).setText(payload.get("ip") or self.model.item(row, _C_IP).text())
        self.model.item(row, _C_DOMAIN).setText(payload.get("domain") or self.model.item(row, _C_DOMAIN).text())
        self.model.item(row, _C_TYPE).setText(type_text)
        self.model.item(row, _C_OS).setText(payload.get("os_full") or self.model.item(row, _C_OS).text())
        self.model.item(row, _C_SNAPSHOT).setText(payload.get("last_snapshot_name") or "")
        self.model.item(row, _C_SNAPSHOT_DT).setText(payload.get("last_snapshot_created") or "")
        self.model.item(row, _C_DISK).setText(payload.get("free_space_c") or "")
        if not self._pre_locked:
            self.model.item(row, _C_PRE_BOOT).setText(payload.get("last_boot") or "")

    def on_capture_pre(self, method=server_ops.METHOD_POWERCLI):
        if self._pre_locked:
            QMessageBox.information(self, "PRE", "El PRE de este job ya esta capturado y queda congelado.")
            return

        server_ids = self._get_server_ids()
        if not server_ids:
            QMessageBox.warning(self, "PRE", "No hay servidores.")
            return

        method_title = server_ops.method_label(method)
        credential_overrides = self._resolve_credential_overrides(server_ids)
        self._set_busy(True, f"Capturando PRE via {method_title} en {len(server_ids)} servidor(es)...")
        self._worker = _PreWorker(
            server_ids,
            method=method,
            credential_overrides=credential_overrides,
        )
        self._worker.progress.connect(
            lambda current, total, msg: self.lbl_status.setText(f"[{current}/{total}] {msg}")
        )
        self._worker.one_done.connect(self._on_pre_done)
        self._worker.all_done.connect(self._on_pre_all_done)
        self._worker.start()

    def _on_pre_done(self, server_id, last_kb, last_kb_date, last_reboot):
        row = self._find_row(server_id)
        if row != -1:
            self.model.item(row, _C_PRE_KB).setText(last_kb)
            self.model.item(row, _C_PRE_DT).setText(last_kb_date)
            self.model.item(row, _C_PRE_BOOT).setText(last_reboot)

        database.execute(
            "UPDATE servers SET last_kb=?, last_boot=? WHERE id=?",
            [f"{last_kb} @ {last_kb_date}".strip(" @"), last_reboot, server_id],
        )

        job_id = self.cmb_job.currentData()
        if job_id is None:
            existing = database.fetch_one(
                "SELECT id FROM pre_patch_data WHERE job_id IS NULL AND server_id=? ORDER BY id DESC LIMIT 1",
                [server_id],
            )
        else:
            existing = database.fetch_one(
                "SELECT id FROM pre_patch_data WHERE job_id=? AND server_id=? ORDER BY id DESC LIMIT 1",
                [job_id, server_id],
            )
        if existing:
            database.execute(
                "UPDATE pre_patch_data SET last_kb=?, last_kb_date=?, last_reboot=? WHERE id=?",
                [last_kb, last_kb_date, last_reboot, existing["id"]],
            )
        else:
            database.execute(
                "INSERT INTO pre_patch_data (job_id, server_id, last_kb, last_kb_date, last_reboot) "
                "VALUES (?, ?, ?, ?, ?)",
                [job_id, server_id, last_kb, last_kb_date, last_reboot],
            )

    def _on_pre_all_done(self):
        self._set_busy(False)
        if self.cmb_job.currentData():
            self._pre_locked = True
        self._update_pre_lock_state()
        self.table.resizeColumnsToContents()
        message = "Captura PRE completada."
        if self.cmb_job.currentData():
            message += " Queda fija para este job."
        QMessageBox.information(self, "PRE", message)

    def on_verify_post(self, method=server_ops.METHOD_POWERCLI):
        server_ids = self._get_server_ids()
        if not server_ids:
            QMessageBox.warning(self, "POST", "No hay servidores.")
            return

        job_id = self.cmb_job.currentData()
        target_kb = self._current_target_kb()
        credential_overrides = self._resolve_credential_overrides(server_ids)
        method_title = server_ops.method_label(method)
        self._set_busy(True, f"Verificando POST via {method_title} en {len(server_ids)} servidor(es)...")
        self._worker = _PostWorker(
            server_ids,
            job_id,
            target_kb,
            method=method,
            credential_overrides=credential_overrides,
        )
        self._worker.progress.connect(
            lambda current, total, msg: self.lbl_status.setText(f"[{current}/{total}] {msg}")
        )
        self._worker.one_done.connect(self._on_post_done)
        self._worker.all_done.connect(self._on_post_all_done)
        self._worker.start()

    def _save_post_db(self, server_id, result, verified_at):
        job_id = self.cmb_job.currentData()

        new_kbs_json = json.dumps(result.get("new_kbs") or [])
        target_kb = self._current_target_kb()
        if job_id is None:
            existing = database.fetch_one(
                "SELECT id, reboot_sent_at FROM post_patch_data WHERE job_id IS NULL AND server_id=? "
                "ORDER BY id DESC LIMIT 1",
                [server_id],
            )
        else:
            existing = database.fetch_one(
                "SELECT id, reboot_sent_at FROM post_patch_data WHERE job_id=? AND server_id=? "
                "ORDER BY id DESC LIMIT 1",
                [job_id, server_id],
            )

        if existing:
            database.execute(
                "UPDATE post_patch_data SET target_kb=?, target_kb_installed=?, "
                "target_kb_install_date=?, install_state=?, install_log_path=?, install_message=?, "
                "install_exit_code=?, new_kbs=?, reboot_pending=?, reboot_reasons=?, "
                "last_boot_post=?, verified_at=? WHERE id=?",
                [
                    target_kb,
                    int(result.get("target_kb_installed")),
                    result.get("target_kb_install_date", ""),
                    result.get("install_state", ""),
                    result.get("install_log_path", ""),
                    result.get("install_message", ""),
                    result.get("install_exit_code"),
                    new_kbs_json,
                    int(result.get("reboot_pending")),
                    result.get("reboot_reasons", ""),
                    result.get("last_boot_post", ""),
                    verified_at,
                    existing["id"],
                ],
            )
        else:
            database.execute(
                "INSERT INTO post_patch_data "
                "(job_id, server_id, target_kb, target_kb_installed, target_kb_install_date, "
                "install_state, install_log_path, install_message, install_exit_code, "
                "new_kbs, reboot_pending, reboot_reasons, last_boot_post, verified_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    job_id,
                    server_id,
                    target_kb,
                    int(result.get("target_kb_installed")),
                    result.get("target_kb_install_date", ""),
                    result.get("install_state", ""),
                    result.get("install_log_path", ""),
                    result.get("install_message", ""),
                    result.get("install_exit_code"),
                    new_kbs_json,
                    int(result.get("reboot_pending")),
                    result.get("reboot_reasons", ""),
                    result.get("last_boot_post", ""),
                    verified_at,
                ],
            )

    def _on_post_done(self, server_id, result):
        self._post_results[server_id] = result
        row = self._find_row(server_id)
        if row == -1:
            return

        still_installing = result.get("still_installing", False)
        installed = result.get("target_kb_installed", False)
        reboot_pending = result.get("reboot_pending", False)
        new_kbs = result.get("new_kbs", [])
        new_kbs_str = ", ".join(item["kb"] for item in new_kbs) if new_kbs else ""
        verified_at = datetime.now().strftime("%Y-%m-%d %H:%M")
        target_kb = self._current_target_kb()
        install_state = (result.get("install_state") or "").strip()
        install_message = (result.get("install_message") or "").strip()
        install_exit_code = result.get("install_exit_code")
        install_state_text = install_state
        if install_message:
            install_state_text = f"{install_state_text}: {install_message}" if install_state_text else install_message
        if install_exit_code not in ("", None):
            install_state_text = f"{install_state_text} (exit={install_exit_code})".strip()

        if result.get("error"):
            installed_text = "Error"
            reboot_text = ""
            color = QColor(226, 227, 229)   # light gray
        elif still_installing:
            reasons = result.get("install_reasons", "")
            installed_text = f"Instalando... ({reasons})" if reasons else "Instalando..."
            reboot_text = "N/A"
            color = QColor(204, 229, 255)   # light blue
        else:
            installed_text = "Si" if installed else "No"
            reboot_reasons = result.get("reboot_reasons", "") or ""
            reboot_text = f"Pendiente ({reboot_reasons})" if reboot_pending and reboot_reasons else (
                "Pendiente" if reboot_pending else "No"
            )
            color = self._status_color(installed, reboot_pending, True)

        self.model.item(row, _C_TGT_KB).setText(target_kb)
        self.model.item(row, _C_INST).setText(installed_text)
        self.model.item(row, _C_INST_DT).setText(result.get("target_kb_install_date") or "")
        self.model.item(row, _C_INSTALL_STATE).setText(install_state_text)
        self.model.item(row, _C_NEW_KBS).setText(new_kbs_str)
        self.model.item(row, _C_REBOOT_POST).setText(reboot_text)
        self.model.item(row, _C_POST_BOOT).setText(result.get("last_boot_post") or "")
        self.model.item(row, _C_VERIF).setText(verified_at)
        self._paint_row(row, color)

        self._save_post_db(server_id, result, verified_at)

    def _on_post_all_done(self):
        self._set_busy(False)
        self.table.resizeColumnsToContents()
        total = self.model.rowCount()
        installed = sum(
            1 for result in self._post_results.values()
            if result.get("target_kb_installed")
        )
        reboot = sum(
            1 for result in self._post_results.values()
            if result.get("reboot_pending")
        )
        QMessageBox.information(
            self,
            "POST",
            f"Verificacion completada.\n"
            f"Total: {total} | Instalado: {installed}/{total} | Reinicio pendiente: {reboot}",
        )

    def on_reboot(self, method=server_ops.METHOD_POWERCLI):
        selected_ids = self._checked_server_ids()
        if not selected_ids:
            selected_ids = [
                server_id for server_id, result in self._post_results.items()
                if result.get("reboot_pending")
            ]
        if not selected_ids:
            QMessageBox.warning(
                self,
                "Reinicio",
                "Marca servidores con el checkbox o ejecuta 'Verificar POST' primero.",
            )
            return

        credential_overrides = self._resolve_credential_overrides(selected_ids)
        dlg = RebootDialog(
            self,
            server_ids=selected_ids,
            method=method,
            credential_overrides=credential_overrides,
        )
        if dlg.exec() == QDialog.Accepted:
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            for server_id in dlg.rebooted_ids:
                row = self._find_row(server_id)
                if row == -1:
                    continue
                self.model.item(row, _C_REBOOT_POST).setText(f"Reinicio enviado {now}")
                self._paint_row(row, QColor(198, 239, 206))

    def _resolve_credential_overrides(self, server_ids):
        return guest_credentials.resolve_overrides_for_servers(
            server_ids,
            preferred_job_id=self.cmb_job.currentData(),
        )

    def on_export_csv(self):
        if self.table.proxy.rowCount() <= 0:
            QMessageBox.information(self, "Exportar CSV", "No hay filas para exportar.")
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar matriz a CSV",
            f"matriz_validacion_{datetime.now():%Y%m%d_%H%M%S}.csv",
            "CSV (*.csv)",
        )
        if not path:
            return

        headers = [
            str(self.model.headerData(column, Qt.Horizontal) or "")
            for column in range(1, self.model.columnCount())
        ]

        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(headers)
                for proxy_row in range(self.table.proxy.rowCount()):
                    row_values = []
                    for column in range(1, self.model.columnCount()):
                        proxy_index = self.table.proxy.index(proxy_row, column)
                        source_index = self.table.proxy.mapToSource(proxy_index)
                        value = self.model.data(source_index, Qt.DisplayRole)
                        row_values.append("" if value is None else str(value))
                    writer.writerow(row_values)
        except Exception as exc:
            QMessageBox.critical(self, "Exportar CSV", f"No se pudo exportar el CSV:\n\n{exc}")
            return

        QMessageBox.information(
            self,
            "Exportar CSV",
            f"Se exportaron {self.table.proxy.rowCount()} fila(s) visibles a:\n{path}",
        )

    def _set_busy(self, busy, msg=""):
        for btn in [
            self.btn_post_powercli,
            self.btn_reboot_powercli,
            self.btn_mark_all,
            self.btn_unmark_all,
            self.btn_select_all_rows,
            self.btn_clear_row_selection,
            self.btn_clear_filters,
            self.btn_export_csv,
        ]:
            btn.setEnabled(not busy)
        self.btn_refresh.setEnabled(not busy)
        self.cmb_job.setEnabled(not busy)
        self.cmb_target_kb.setEnabled(not busy)
        if not self._pre_locked:
            self.btn_pre_powercli.setEnabled(not busy)
        else:
            self.btn_pre_powercli.setEnabled(False)
        if msg:
            self.lbl_status.setText(msg)

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending_snapshot_ids:
            self._refresh_snapshots(self._pending_snapshot_ids)

    def closeEvent(self, event):
        for worker in [self._worker, self._snapshot_worker]:
            if worker and worker.isRunning():
                try:
                    if hasattr(worker, "cancel"):
                        worker.cancel()
                except Exception:
                    pass
                worker.wait(3000)
        super().closeEvent(event)

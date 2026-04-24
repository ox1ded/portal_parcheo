import json
import os
import hashlib
import shutil
import tempfile
import time

from core import database
from core.credential_manager import get_credential
from core.powershell_runner import ps_credential_block, run_ps_file
from core import remote_exec


_POWERCLI_NOISE_FRAGMENTS = (
    "Please consider joining the VMware Customer Experience Improvement Program",
    "Customer Experience Improvement Program",
    "To suppress this warning",
    "https://developer.vmware.com/powercli/ceip",
)


def _get_vcenter_config():
    vc = database.fetch_one("SELECT * FROM vcenter LIMIT 1")
    if not vc or not vc.get("hostname") or not vc.get("username"):
        return None
    password = get_credential("patching_portal::vcenter", vc["username"]) or ""
    return {
        "hostname": vc["hostname"],
        "username": vc["username"],
        "password": password,
    }


def _connect_block(cfg):
    return (
        ps_credential_block("vcCred", cfg["username"], cfg["password"])
        + "$ProgressPreference = 'SilentlyContinue'\n"
        + "try { Set-PowerCLIConfiguration -ParticipateInCEIP:$false -Confirm:$false -Scope User | Out-Null } catch {}\n"
        + "Set-PowerCLIConfiguration -InvalidCertificateAction Ignore -Confirm:$false -Scope Session | Out-Null\n"
        + "Set-PowerCLIConfiguration -DisplayDeprecationWarnings:$false -Confirm:$false -Scope Session | Out-Null\n"
        + "try { Set-PowerCLIConfiguration -WebOperationTimeoutSeconds 259200 -Confirm:$false -Scope Session | Out-Null } catch {}\n"
        + f"Connect-VIServer -Server '{cfg['hostname']}' -Credential $vcCred -ErrorAction Stop | Out-Null\n"
    )


def _disconnect_block():
    return "Disconnect-VIServer -Server * -Confirm:$false -Force | Out-Null\n"


def _clean_powercli_noise(text):
    lines = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        lower = line.lower()
        if any(fragment.lower() in lower for fragment in _POWERCLI_NOISE_FRAGMENTS):
            continue
        lines.append(raw)
    return "\n".join(lines).strip()


def _run_vcenter_script(script_text, timeout):
    ok, stdout, stderr = run_ps_file(script_text, timeout=timeout)
    return ok, _clean_powercli_noise(stdout), _clean_powercli_noise(stderr)


def _is_unc_path(path):
    text = (path or "").strip()
    return text.startswith("\\\\") or text.startswith("//")


def _stage_source_for_copy(local_path):
    source = os.path.normpath((local_path or "").replace("/", "\\"))
    source_is_unc = _is_unc_path(source)

    try:
        src_stat = os.stat(source)
    except Exception as exc:
        return False, "", f"No se pudo acceder al origen UNC '{source}': {exc}"

    cache_root = os.path.join(tempfile.gettempdir(), "portal_kb_cache")
    os.makedirs(cache_root, exist_ok=True)
    key = hashlib.sha1(source.lower().encode("utf-8", errors="ignore")).hexdigest()[:10]
    cache_name = f"{key}_{os.path.basename(source)}"
    cached_path = os.path.join(cache_root, cache_name)

    needs_refresh = True
    if os.path.exists(cached_path):
        try:
            dst_stat = os.stat(cached_path)
            same_size = int(dst_stat.st_size) == int(src_stat.st_size)
            fresh_enough = float(dst_stat.st_mtime) >= float(src_stat.st_mtime)
            needs_refresh = not (same_size and fresh_enough)
        except Exception:
            needs_refresh = True

    if needs_refresh:
        try:
            shutil.copy2(source, cached_path)
        except Exception as exc:
            if source_is_unc:
                return False, "", f"No se pudo copiar temporalmente desde UNC '{source}': {exc}"
            return True, source, (
                f"Advertencia: no se pudo crear cache local para '{source}': {exc}. "
                "Se intentara copia directa."
            )

    return True, cached_path, ""


def _extract_json_payload(stdout):
    payload = (stdout or "").strip()
    json_text = None
    for line in payload.splitlines()[::-1]:
        line = line.strip()
        if line.startswith("[") or line.startswith("{"):
            json_text = line
            break
    if not json_text:
        return False, f"Salida no parseable:\n{payload[:500]}", []
    try:
        data = json.loads(json_text)
    except Exception as exc:
        return False, f"Error parseando salida: {exc}", []
    if isinstance(data, dict):
        data = [data]
    return True, "", data


def test_connection():
    cfg = _get_vcenter_config()
    if not cfg:
        return False, "No hay credenciales de vCenter guardadas."
    script = (
        _connect_block(cfg)
        + "Get-VIServer | Select-Object Name,Version,Build | Format-List\n"
        + _disconnect_block()
    )
    ok, stdout, stderr = _run_vcenter_script(script, timeout=120)
    if ok:
        return True, stdout.strip() or "Conexion exitosa."
    return False, (stderr or stdout or "Error desconocido").strip()


def list_vms(include_snapshots=False):
    cfg = _get_vcenter_config()
    if not cfg:
        return False, "Sin credenciales vCenter.", []

    snapshot_select = (
        ",@{N='LastSnapshotName';E={"
        "$snap = Get-Snapshot -VM $_ -ErrorAction SilentlyContinue | Sort-Object Created -Descending | Select-Object -First 1; "
        "if ($snap) { $snap.Name } else { '' }"
        "}},"
        "@{N='LastSnapshotCreated';E={"
        "$snap = Get-Snapshot -VM $_ -ErrorAction SilentlyContinue | Sort-Object Created -Descending | Select-Object -First 1; "
        "if ($snap) { $snap.Created.ToString('yyyy-MM-dd HH:mm:ss') } else { '' }"
        "}}"
        if include_snapshots else ""
    )

    script = (
        _connect_block(cfg)
        + "Get-VM | Select-Object "
          "Name,"
          "PowerState,"
          "@{N='GuestOS';E={$_.Guest.OSFullName}},"
          "@{N='HostName';E={$_.Guest.HostName}},"
          "@{N='IP';E={($_.Guest.IPAddress | Select-Object -First 1)}},"
          "@{N='AllIPs';E={($_.Guest.IPAddress -join ', ')}},"
          "NumCpu,"
          "@{N='MemoryGB';E={$_.MemoryGB}},"
          "Notes"
          f"{snapshot_select}"
          " | ConvertTo-Json -Compress -Depth 4\n"
        + _disconnect_block()
    )
    ok, stdout, stderr = _run_vcenter_script(script, timeout=240 if include_snapshots else 180)
    if not ok:
        return False, stderr or stdout, []
    return _extract_json_payload(stdout)


def find_vm(server_name_or_ip: str, vms=None):
    if vms is None:
        ok, err, vms = list_vms(include_snapshots=True)
        if not ok:
            return False, err, None
    target = (server_name_or_ip or "").strip().lower()
    for vm in vms:
        for key in [vm.get("Name"), vm.get("HostName"), vm.get("IP")]:
            if key and target == str(key).strip().lower():
                return True, "", vm
        all_ips = (vm.get("AllIPs") or "").split(",")
        for ip_value in all_ips:
            if target and target == ip_value.strip().lower():
                return True, "", vm
    return True, "", None


def is_vm(server_name_or_ip: str):
    return find_vm(server_name_or_ip)


def collect_system_info_via_powercli(server_name_or_ip: str, domain: str = None,
                                     probe_if_unknown=True, vms=None, vm=None):
    if vm is None:
        if vms is None:
            ok, err, vms = list_vms(include_snapshots=True)
            if not ok:
                return False, err, {}

        ok, err, vm = find_vm(server_name_or_ip, vms=vms)
        if not ok:
            return False, err, {}
    else:
        ok = True
        err = ""

    if not ok:
        return False, err, {}
    if not vm:
        return False, "No se encontro la VM en vCenter.", {}

    partial_info = {
        "domain": domain,
        "ip": vm.get("IP") or "",
        "os_full": vm.get("GuestOS") or "",
        "os_version": remote_exec.extract_os_short(vm.get("GuestOS") or ""),
        "manufacturer": "VMware",
        "model": "Virtual Machine",
        "is_virtual": True,
        "in_vcenter": True,
        "vcenter_vm_name": vm.get("Name") or "",
        "last_boot": "",
        "free_space_c": "",
        "last_kb": "",
        "last_snapshot_name": vm.get("LastSnapshotName") or "",
        "last_snapshot_created": vm.get("LastSnapshotCreated") or "",
        "vm_name": vm.get("Name") or "",
    }

    domains_to_try = []
    if domain and domain != "Desconocido":
        domains_to_try.append(domain)
    elif probe_if_unknown:
        domains_to_try.extend(remote_exec.DOMAIN_PROBE_ORDER)

    attempted = []
    for candidate_domain in domains_to_try:
        username, password = remote_exec.get_credentials_for_domain(candidate_domain)
        if not username:
            attempted.append(f"{candidate_domain}: sin credenciales")
            continue
        full_user = remote_exec.format_user(candidate_domain, username)
        ok, stdout, stderr = invoke_vmscript(
            vm.get("Name") or server_name_or_ip,
            full_user,
            password,
            remote_exec.SYSTEM_INFO_SCRIPT,
        )
        if ok:
            ok_parse, msg_parse, parsed = remote_exec.parse_system_info_output(
                stdout,
                domain=candidate_domain,
            )
            if ok_parse:
                parsed["is_virtual"] = True
                parsed["in_vcenter"] = True
                parsed["vcenter_vm_name"] = vm.get("Name") or ""
                parsed["last_snapshot_name"] = partial_info["last_snapshot_name"]
                parsed["last_snapshot_created"] = partial_info["last_snapshot_created"]
                parsed["vm_name"] = partial_info["vm_name"]
                return True, "OK", parsed
            attempted.append(f"{candidate_domain}: {msg_parse[:120]}")
        else:
            attempted.append(f"{candidate_domain}: {(stderr or stdout or '').strip()[:120]}")

    message = "Info parcial obtenida por PowerCLI."
    if attempted:
        message += "\nIntentos guest: " + " | ".join(attempted)
    return True, message, partial_info


def create_snapshot(vm_name: str, snapshot_name: str, description: str = "",
                    memory: bool = False, quiesce: bool = True):
    cfg = _get_vcenter_config()
    if not cfg:
        return False, "Sin credenciales vCenter.", ""
    mem = "$true" if memory else "$false"
    qui = "$true" if quiesce else "$false"
    safe_desc = (description or "").replace("'", "''")
    script = (
        _connect_block(cfg)
        + f"$vm = Get-VM -Name '{vm_name}' -ErrorAction Stop\n"
        + f"New-Snapshot -VM $vm -Name '{snapshot_name}' -Description '{safe_desc}' "
          f"-Memory:{mem} -Quiesce:{qui} -Confirm:$false | Select-Object Name,Created,SizeMB | Format-List\n"
        + _disconnect_block()
    )
    ok, stdout, stderr = _run_vcenter_script(script, timeout=600)
    return ok, stdout, stderr


def remove_snapshot(vm_name: str, snapshot_name: str = None):
    cfg = _get_vcenter_config()
    if not cfg:
        return False, "Sin credenciales vCenter.", ""
    if snapshot_name:
        body = (
            f"$vm = Get-VM -Name '{vm_name}' -ErrorAction Stop\n"
            f"$snap = Get-Snapshot -VM $vm -Name '{snapshot_name}' -ErrorAction Stop\n"
            f"Remove-Snapshot -Snapshot $snap -Confirm:$false\n"
        )
    else:
        body = (
            f"$vm = Get-VM -Name '{vm_name}' -ErrorAction Stop\n"
            f"Get-Snapshot -VM $vm | Remove-Snapshot -Confirm:$false\n"
        )
    script = _connect_block(cfg) + body + "Write-Output 'Snapshot(s) eliminado(s).'\n" + _disconnect_block()
    ok, stdout, stderr = _run_vcenter_script(script, timeout=900)
    return ok, stdout, stderr


def invoke_vmscript(
    vm_name: str,
    guest_username: str,
    guest_password: str,
    script_text: str,
    script_type: str = "Powershell",
    timeout: int = 600,
):
    cfg = _get_vcenter_config()
    if not cfg:
        return False, "Sin credenciales vCenter.", ""
    safe_script = script_text.replace("'", "''")
    script = (
        _connect_block(cfg)
        + ps_credential_block("guestCred", guest_username, guest_password)
        + f"$vm = Get-VM -Name '{vm_name}' -ErrorAction Stop\n"
        + f"$out = Invoke-VMScript -VM $vm -ScriptText '{safe_script}' "
          f"-GuestCredential $guestCred -ScriptType {script_type} -ErrorAction Stop\n"
        + "Write-Output $out.ScriptOutput\n"
        + _disconnect_block()
    )
    ok, stdout, stderr = _run_vcenter_script(script, timeout=max(60, int(timeout or 600)))
    return ok, stdout, stderr


def copy_file_to_guest(vm_name: str, guest_username: str, guest_password: str,
                       local_path: str, remote_path: str, timeout: int = 900):
    cfg = _get_vcenter_config()
    if not cfg:
        return False, "Sin credenciales vCenter.", ""

    ok_stage, staged_local, stage_msg = _stage_source_for_copy(local_path)
    if not ok_stage:
        return False, "", stage_msg
    stage_note = (stage_msg or "").strip()

    normalized_local = os.path.normpath((staged_local or "").replace("/", "\\"))
    normalized_remote = os.path.normpath((remote_path or "").replace("/", "\\"))
    safe_local = normalized_local.replace("'", "''")
    safe_remote = normalized_remote.replace("'", "''")
    remote_dir = safe_remote.rsplit("\\", 1)[0] if "\\" in safe_remote else safe_remote
    source_size = 0
    try:
        source_size = int(os.path.getsize(normalized_local))
    except Exception:
        source_size = 0
    required_bytes = int(source_size + (300 * 1024 * 1024)) if source_size > 0 else 0
    drive = "C:"
    if len(normalized_remote) >= 2 and normalized_remote[1] == ":":
        drive = normalized_remote[:2]

    ensure_dir_script = (
        f"$dir = '{remote_dir}'\n"
        "if (-not (Test-Path -LiteralPath $dir)) {\n"
        "  New-Item -ItemType Directory -Path $dir -Force | Out-Null\n"
        "}\n"
        + (
            f"$drive = '{drive}'\n"
            "try {\n"
            "  $disk = Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='$drive'\" -ErrorAction Stop\n"
            f"  if ([int64]$disk.FreeSpace -lt {required_bytes}) {{\n"
            "    throw \"Espacio insuficiente en disco destino para copiar KB.\"\n"
            "  }\n"
            "} catch { throw }\n"
            if required_bytes > 0 else ""
        )
        + "Write-Output 'DIR_OK'\n"
    ).replace("'", "''")

    max_attempts = 3
    timeout_use = max(120, int(timeout or 900))
    tools_wait_seconds = max(1800, min(259200, timeout_use))
    attempt_errors = []
    for attempt in range(1, max_attempts + 1):
        script = (
            _connect_block(cfg)
            + ps_credential_block("guestCred", guest_username, guest_password)
            + f"$vm = Get-VM -Name '{vm_name}' -ErrorAction Stop\n"
            + "$toolsStatus = $vm.ExtensionData.Guest.ToolsRunningStatus\n"
            + "if ($toolsStatus -ne 'guestToolsRunning') { throw \"VMware Tools no esta en running (status=$toolsStatus).\" }\n"
            + f"$src = '{safe_local}'\n"
            + f"$dst = '{safe_remote}'\n"
            + "if (-not (Test-Path -LiteralPath $src)) { throw \"No existe el archivo origen en el portal: $src\" }\n"
            + f"$out = Invoke-VMScript -VM $vm -ScriptText '{ensure_dir_script}' "
              "-GuestCredential $guestCred -ScriptType Powershell -ErrorAction Stop\n"
            + "Write-Output $out.ScriptOutput\n"
            + "$cleanup = \"if (Test-Path -LiteralPath '$dst') { Remove-Item -LiteralPath '$dst' -Force -ErrorAction SilentlyContinue }\"\n"
            + "Invoke-VMScript -VM $vm -ScriptText $cleanup -GuestCredential $guestCred -ScriptType Powershell -ErrorAction Stop | Out-Null\n"
            + "Copy-VMGuestFile -Source $src -Destination $dst "
              f"-VM $vm -GuestCredential $guestCred -LocalToGuest -Force -ToolsWaitSecs {tools_wait_seconds} -ErrorAction Stop\n"
            + "Write-Output 'COPY_OK'\n"
            + _disconnect_block()
        )
        ok, stdout, stderr = _run_vcenter_script(script, timeout=timeout_use)
        if ok:
            if stage_note:
                stdout = (stdout + "\n" + stage_note).strip()
            return True, stdout, stderr

        message = (stderr or stdout or "").strip()
        attempt_errors.append(f"[Intento {attempt}/{max_attempts}] {message}")
        lower = message.lower()
        transient = (
            "task was canceled" in lower
            or "uploaderror" in lower
            or "guest operations" in lower
            or "tools" in lower
            or "timed out" in lower
        )
        if attempt < max_attempts and transient:
            time.sleep(min(10, 3 * attempt))
            continue
        break

    final_error = "\n".join(attempt_errors)
    if stage_note:
        final_error = (final_error + "\n" + stage_note).strip()
    return False, "", final_error

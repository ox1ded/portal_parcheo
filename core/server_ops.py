import threading
from contextlib import contextmanager

from core import remote_exec
from core import vcenter_client
from core.credential_manager import get_credential


METHOD_POWERCLI = "powercli"

METHOD_LABELS = {
    METHOD_POWERCLI: "PowerCLI",
}

_PING_SCRIPT = "Write-Output 'PING_OK'"
_VM_LOCKS = {}
_VM_LOCKS_GUARD = threading.Lock()


def normalize_method(method):
    normalized = (method or METHOD_POWERCLI).strip().lower()
    if normalized in {METHOD_POWERCLI, "auto", "powershell", "powershell_legacy"}:
        return METHOD_POWERCLI
    return METHOD_POWERCLI


def method_label(method):
    return METHOD_LABELS.get(normalize_method(method), METHOD_LABELS[METHOD_POWERCLI])


def _vm_key(server):
    return ((server or {}).get("name") or (server or {}).get("ip") or "").strip().lower()


@contextmanager
def _vm_operation_lock(server):
    key = _vm_key(server)
    if not key:
        yield
        return

    with _VM_LOCKS_GUARD:
        lock = _VM_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _VM_LOCKS[key] = lock
    with lock:
        yield


def _candidate_domains(domain):
    seen = set()
    candidates = []
    if domain and domain != "Desconocido":
        seen.add(domain)
        candidates.append(domain)
    for item in remote_exec.DOMAIN_PROBE_ORDER:
        if item not in seen:
            seen.add(item)
            candidates.append(item)
    return candidates


def _resolve_override_credential(credential_override):
    override = credential_override if isinstance(credential_override, dict) else {}
    username = (override.get("username") or "").strip()
    if not username:
        return None

    password = override.get("password") or ""
    service = (override.get("service") or "").strip()
    if not password and service:
        password = get_credential(service, username) or ""

    return {
        "username": username,
        "password": password,
        "is_local": bool(override.get("is_local") or override.get("type") == "local"),
        "domain": (override.get("domain") or "").strip(),
    }


def _credential_candidates_for_server(server, credential_override=None):
    override_data = _resolve_override_credential(credential_override)
    if override_data:
        full_user = _format_override_user(override_data)
        yield {
            "label": "LOCAL" if override_data.get("is_local") else (override_data.get("domain") or "OVERRIDE"),
            "username": full_user,
            "password": override_data.get("password") or "",
            "is_override": True,
        }
        return

    for candidate_domain in _candidate_domains(server.get("domain")):
        username, password = remote_exec.get_credentials_for_domain(candidate_domain)
        if not username:
            continue
        yield {
            "label": candidate_domain,
            "username": remote_exec.format_user(candidate_domain, username),
            "password": password or "",
            "is_override": False,
        }


def _format_override_user(override_data):
    username = override_data.get("username") or ""
    if override_data.get("is_local"):
        return username
    domain = override_data.get("domain") or ""
    if domain:
        return remote_exec.format_user(domain, username)
    if "\\" in username or "@" in username:
        return username
    return username


def _is_guest_auth_failure(message):
    text = (message or "").strip().lower()
    if not text:
        return False
    auth_markers = (
        "failed to authenticate with the guest operating system",
        "guest authentication",
        "username or password",
        "user name or password",
        "logon failure",
        "unknown user name or bad password",
        "access is denied",
        "credencial incorrecta",
        "credenciales invalidas",
        "sin contrasena disponible",
        "credencial incompleta",
    )
    return any(marker in text for marker in auth_markers)


def resolve_guest_credentials(server, verify=True, credential_override=None):
    if not server.get("is_virtual"):
        return False, None, None, None, "PowerCLI solo aplica a servidores virtuales."

    vm_name = server.get("name")
    attempted = []

    override_data = _resolve_override_credential(credential_override)
    if override_data:
        full_user = _format_override_user(override_data)
        password = override_data.get("password") or ""
        label = "LOCAL" if override_data.get("is_local") else (override_data.get("domain") or "OVERRIDE")

        if not password:
            attempted.append(f"{label}: sin contrasena disponible")
        elif not verify:
            return True, label, full_user, password, ""
        else:
            ok, stdout, stderr = vcenter_client.invoke_vmscript(
                vm_name,
                full_user,
                password,
                _PING_SCRIPT,
                timeout=90,
            )
            if ok and "PING_OK" in (stdout or ""):
                return True, label, full_user, password, ""
            attempted.append(
                f"{label}: {((stderr or stdout or '').strip() or 'sin respuesta')[:140]}"
            )

        # Si se configuro un override por servidor, no caer a credenciales de dominio.
        # El comportamiento esperado es usar esa cuenta especifica para ese job.
        details = " | ".join(attempted) if attempted else "Sin credenciales override validas."
        return False, None, None, None, f"No se pudo validar el override guest por PowerCLI. {details}"

    for candidate_domain in _candidate_domains(server.get("domain")):
        username, password = remote_exec.get_credentials_for_domain(candidate_domain)
        if not username:
            attempted.append(f"{candidate_domain}: sin credenciales guardadas")
            continue

        full_user = remote_exec.format_user(candidate_domain, username)
        if not verify:
            return True, candidate_domain, full_user, password, ""

        ok, stdout, stderr = vcenter_client.invoke_vmscript(
            vm_name,
            full_user,
            password,
            _PING_SCRIPT,
            timeout=90,
        )
        if ok and "PING_OK" in (stdout or ""):
            return True, candidate_domain, full_user, password, ""

        attempted.append(
            f"{candidate_domain}: {((stderr or stdout or '').strip() or 'sin respuesta')[:140]}"
        )

    details = " | ".join(attempted) if attempted else "Sin credenciales configuradas."
    return False, None, None, None, f"No se pudo validar acceso guest por PowerCLI. {details}"


def _run_powercli(server, script_text, timeout=600, credential_override=None):
    with _vm_operation_lock(server):
        ok_cred, _, full_user, password, msg = resolve_guest_credentials(
            server,
            verify=True,
            credential_override=credential_override,
        )
        if not ok_cred:
            return False, "", msg
        return vcenter_client.invoke_vmscript(
            server.get("name"),
            full_user,
            password,
            script_text,
            timeout=timeout,
        )


def run_script_detailed(
    server,
    script_text,
    timeout=600,
    method=METHOD_POWERCLI,
    credential_override=None,
):
    ok, stdout, stderr = _run_powercli(
        server,
        script_text,
        timeout=timeout,
        credential_override=credential_override,
    )
    return ok, stdout, stderr, METHOD_POWERCLI


def run_script(
    server,
    script_text,
    timeout=600,
    method=METHOD_POWERCLI,
    credential_override=None,
):
    ok, stdout, stderr, _ = run_script_detailed(
        server,
        script_text,
        timeout=timeout,
        method=method,
        credential_override=credential_override,
    )
    return ok, stdout, stderr


def _copy_powercli(server, local_path, remote_path, timeout=900, credential_override=None):
    with _vm_operation_lock(server):
        attempted = []
        for candidate in _credential_candidates_for_server(server, credential_override=credential_override):
            full_user = candidate.get("username") or ""
            password = candidate.get("password") or ""
            label = candidate.get("label") or "credencial"
            if not full_user or not password:
                attempted.append(f"{label}: credencial incompleta")
                continue

            ok, stdout, stderr = vcenter_client.copy_file_to_guest(
                server.get("name"),
                full_user,
                password,
                local_path,
                remote_path,
                timeout=timeout,
            )
            if ok:
                return True, stdout, stderr

            msg = ((stderr or stdout or "").strip() or "sin respuesta")[:240]
            attempted.append(f"{label}: {msg}")

            # Si se definio override local para el job, no caer a dominios.
            if candidate.get("is_override"):
                break

            # Si una credencial ya alcanzo a ejecutar guest operations
            # (por ejemplo creo carpeta o inicio Copy-VMGuestFile) y luego
            # fallo la transferencia, seguir probando otros dominios solo
            # ensucia el error final con auth failures irrelevantes.
            if not _is_guest_auth_failure(msg):
                break

        detail = " | ".join(attempted) if attempted else "Sin credenciales disponibles."
        return False, "", f"No se pudo copiar por PowerCLI. {detail}"


def copy_file_detailed(
    server,
    local_path,
    remote_path,
    method=METHOD_POWERCLI,
    timeout=900,
    credential_override=None,
):
    ok, stdout, stderr = _copy_powercli(
        server,
        local_path,
        remote_path,
        timeout=timeout,
        credential_override=credential_override,
    )
    return ok, stdout, stderr, METHOD_POWERCLI


def copy_file(
    server,
    local_path,
    remote_path,
    method=METHOD_POWERCLI,
    timeout=900,
    credential_override=None,
):
    ok, stdout, stderr, _ = copy_file_detailed(
        server,
        local_path,
        remote_path,
        method=method,
        timeout=timeout,
        credential_override=credential_override,
    )
    return ok, stdout, stderr


def _test_powercli(server, credential_override=None):
    ok_cred, domain, full_user, _, msg = resolve_guest_credentials(
        server,
        verify=True,
        credential_override=credential_override,
    )
    if not ok_cred:
        return False, msg
    return True, (
        f"Conectividad guest PowerCLI OK en {server.get('name')} "
        f"con {full_user} ({domain})."
    )


def test_connectivity(server, method=METHOD_POWERCLI, credential_override=None):
    _ = normalize_method(method)  # legacy-compatible, ignored in modo PowerCLI unico
    return _test_powercli(server, credential_override=credential_override)

import json

from core import database
from core.credential_manager import get_credential


DOMAIN_PROBE_ORDER = ["NA", "R02", "vwmext"]

SYSTEM_INFO_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$cs = Get-CimInstance -ClassName Win32_ComputerSystem
$os = Get-CimInstance -ClassName Win32_OperatingSystem
$disk = Get-CimInstance -ClassName Win32_LogicalDisk -Filter "DeviceID='C:'"
$nic = Get-CimInstance -ClassName Win32_NetworkAdapterConfiguration -Filter 'IPEnabled=True' |
       Select-Object -First 1

$lastKb = Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1

$result = [PSCustomObject]@{
    Manufacturer = $cs.Manufacturer
    Model        = $cs.Model
    OsFull       = $os.Caption
    OsVersion    = $os.Version
    LastBoot     = $os.LastBootUpTime.ToString('yyyy-MM-dd HH:mm:ss')
    IP           = if ($nic -and $nic.IPAddress) { ($nic.IPAddress | Select-Object -First 1) } else { '' }
    FreeSpaceC   = if ($disk) { '{0:N2}/{1:N2} GB libre' -f ($disk.FreeSpace/1GB), ($disk.Size/1GB) } else { '' }
    LastKb       = if ($lastKb) { "$($lastKb.HotFixID) @ $($lastKb.InstalledOn.ToString('yyyy-MM-dd'))" } else { '' }
}
$result | ConvertTo-Json -Compress
"""


def get_credentials_for_domain(domain: str):
    if not domain:
        return None, None
    row = database.fetch_one("SELECT username FROM credentials WHERE domain=?", [domain])
    if not row or not row.get("username"):
        return None, None
    username = row["username"]
    password = get_credential(f"patching_portal::{domain}", username) or ""
    return username, password


def format_user(domain: str, username: str) -> str:
    if "\\" in username or "@" in username:
        return username
    if domain and domain != "Desconocido":
        return f"{domain}\\{username}"
    return username


def extract_os_short(os_full: str) -> str:
    text = (os_full or "").strip()
    for version in ("2025", "2022", "2019", "2016", "2012 R2", "2012"):
        if version in text:
            return version
    return ""


def parse_system_info_output(stdout: str, domain: str = None):
    json_line = None
    for line in (stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            json_line = line
            break

    if not json_line:
        return False, f"Salida no parseable. Output:\n{stdout}", {"domain": domain}

    try:
        data = json.loads(json_line)
    except Exception as exc:
        return False, f"JSON invalido: {exc}", {"domain": domain}

    manufacturer = (data.get("Manufacturer") or "").strip()
    model = (data.get("Model") or "").strip()
    os_full = (data.get("OsFull") or "").strip()

    is_virtual = False
    haystack = f"{manufacturer} {model}".lower()
    for token in ("vmware", "virtual", "hyper-v", "kvm", "xen", "qemu", "virtualbox"):
        if token in haystack:
            is_virtual = True
            break

    info = {
        "domain": domain,
        "ip": data.get("IP", "") or "",
        "os_full": os_full,
        "os_version": extract_os_short(os_full),
        "manufacturer": manufacturer,
        "model": model,
        "is_virtual": is_virtual,
        "last_boot": data.get("LastBoot", "") or "",
        "free_space_c": data.get("FreeSpaceC", "") or "",
        "last_kb": data.get("LastKb", "") or "",
    }
    return True, "OK", info


def run_remote_ps(target: str, domain: str, script_text: str, timeout: int = 600):
    return False, "", "Ejecucion remota legacy deshabilitada. Usa PowerCLI via vCenter."


def probe_domain(target: str, timeout_per_attempt: int = 45):
    return None, "Autodeteccion legacy deshabilitada. Configura/usa PowerCLI via vCenter."


def collect_system_info(target: str, domain: str = None, probe_if_unknown: bool = True):
    return False, "Inventario legacy deshabilitado. Usa inventario PowerCLI.", {}


def copy_file_to_remote(target: str, domain: str, local_path: str, remote_path: str):
    return False, "", "Copia legacy deshabilitada. Usa Copy-VMGuestFile via PowerCLI."


def test_remote_connectivity(target: str, domain: str):
    return False, "Conectividad legacy deshabilitada. Usa prueba PowerCLI."

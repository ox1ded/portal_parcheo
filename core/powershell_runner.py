import subprocess
import sys
import tempfile
import os


def _creation_flags():
    if sys.platform == "win32":
        return 0x08000000  # CREATE_NO_WINDOW
    return 0


def run_ps_script(script_text: str, timeout: int = 300):
    """
    Ejecuta un script de PowerShell pasándolo por -Command.
    Útil para scripts cortos sin secretos sensibles en el texto.
    Devuelve: (success: bool, stdout: str, stderr: str)
    """
    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-Command", script_text,
    ]
    return _run(cmd, timeout)


def run_ps_file(script_text: str, timeout: int = 600):
    """
    Escribe el script a un archivo .ps1 temporal y lo ejecuta con -File.
    Recomendado cuando el script es largo, tiene comillas, o maneja credenciales
    que ya fueron escritas al script (mejor que meterlas en la línea de comando).
    """
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".ps1", delete=False, encoding="utf-8")
    try:
        tmp.write(script_text)
        tmp.close()
        cmd = [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-File", tmp.name,
        ]
        return _run(cmd, timeout)
    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


def run_external(cmd_list, timeout: int = 600, input_text: str = None):
    """
    Ejecuta un comando externo arbitrario y devuelve (success, stdout, stderr).
    Si input_text se pasa, se manda por stdin.
    """
    return _run(cmd_list, timeout, input_text=input_text)


def _run(cmd, timeout, input_text=None):
    kwargs = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "creationflags": _creation_flags(),
    }
    if input_text is not None:
        kwargs["input"] = input_text
    try:
        result = subprocess.run(cmd, **kwargs)
        return result.returncode == 0, result.stdout or "", result.stderr or ""
    except FileNotFoundError as e:
        return False, "", f"Ejecutable no encontrado: {e}"
    except subprocess.TimeoutExpired:
        return False, "", f"Timeout tras {timeout}s ejecutando comando."
    except Exception as e:
        return False, "", f"Error ejecutando comando: {e}"


def ps_credential_block(var_name: str, username: str, password: str) -> str:
    """
    Devuelve un bloque de PowerShell que construye un PSCredential en la variable dada.
    Escapa las comillas simples en la contraseña. El bloque se debe prepender al script real.
    """
    safe_user = username.replace("'", "''")
    safe_pass = password.replace("'", "''")
    return (
        f"$__u = '{safe_user}'\n"
        f"$__p = ConvertTo-SecureString '{safe_pass}' -AsPlainText -Force\n"
        f"${var_name} = New-Object System.Management.Automation.PSCredential($__u, $__p)\n"
    )

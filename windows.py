"""What works differently on Windows: starting and restarting, saved passwords, notifications and the background check. Only used there. No AI."""
import ctypes
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path
from xml.sax.saxutils import quoteattr, escape

ROOT = Path(__file__).parent
TASK = "Selvedge"
AGAIN = 3  # what the server exits with when it wants to be started again


# ---------- starting ----------

def stay(port=None):
    """Windows can't swap a running program for a new one, so this copy only starts the server, and starts it again when it asks.
    It also turns on UTF-8, which Windows doesn't use by itself. Returns in the copy that is the server. port: open that page once it answers."""
    if os.environ.get("SELVEDGE_SERVER"):
        return
    if port:
        threading.Thread(target=_open, args=(port,), daemon=True).start()
    code = AGAIN
    try:
        while code == AGAIN:
            code = subprocess.call([sys.executable, *sys.orig_argv[1:]], env={**os.environ, "SELVEDGE_SERVER": "1", "PYTHONUTF8": "1"})
    except KeyboardInterrupt:  # Ctrl+C reaches the server as well
        code = 0
    sys.exit(code)


def answers(port):
    """Whether a copy is running already. Windows would let a second one share its address."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def _open(port):
    for _ in range(60):
        if answers(port):
            return webbrowser.open(f"http://127.0.0.1:{port}")
        time.sleep(0.5)


# ---------- passwords, in the Credential Manager ----------

class _Credential(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.c_void_p), ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


GENERIC, THIS_COMPUTER = 1, 2


def password(name, email):
    found, store = ctypes.POINTER(_Credential)(), ctypes.windll.advapi32
    if not store.CredReadW(f"{name} ({email})", GENERIC, 0, ctypes.byref(found)):
        return None
    try:
        return ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize).decode()
    finally:
        store.CredFree(found)


def keep(name, email, secret):
    body = ctypes.create_string_buffer(secret.encode(), len(secret.encode()))
    ctypes.windll.advapi32.CredWriteW(ctypes.byref(_Credential(Type=GENERIC, TargetName=f"{name} ({email})", CredentialBlobSize=len(body), CredentialBlob=ctypes.addressof(body),
                                                               Persist=THIS_COMPUTER, UserName=email)), 0)


def forget(name, email):
    ctypes.windll.advapi32.CredDeleteW(f"{name} ({email})", GENERIC, 0)


# ---------- notifications and the background check ----------

def _powershell(script, **values):
    """The values go in as variables, never as part of the script, so nothing in them can run."""
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}  # a newer PowerShell's own would keep this one from finding its parts
    subprocess.run([os.path.join(os.environ["SYSTEMROOT"], r"System32\WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-Command", "$ErrorActionPreference = 'Stop'\n" + script], env={**env, **values}, check=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)


def toast(title, body, page):
    """What Windows is given to show. A click opens the page."""
    clean = lambda t: escape(re.sub(r"[\x00-\x1f\ufffe\uffff]+", " ", t))
    return (f'<toast activationType="protocol" launch={quoteattr(f"http://127.0.0.1:5050/#{page}")}><visual><binding template="ToastGeneric"><text>{clean(title)}</text><text>{clean(body)}</text>'
            f'<image placement="appLogoOverride" src={quoteattr((ROOT / "brand/favicon-512x512.png").as_uri())}/></binding></visual><audio src="ms-winsoundevent:Notification.Default"/></toast>')


def notify(title, body, page):
    _powershell(r"""
$key = 'HKCU:\Software\Classes\AppUserModelId\Selvedge'
if (!(Test-Path $key)) { New-Item $key -Force | Out-Null }
Set-ItemProperty $key DisplayName 'Selvedge'; Set-ItemProperty $key IconUri $env:SELVEDGE_ICON
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; $xml.LoadXml($env:SELVEDGE_TOAST)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Selvedge').Show([Windows.UI.Notifications.ToastNotification]::new($xml))
""", SELVEDGE_ICON=str(ROOT / "brand/favicon-512x512.png"), SELVEDGE_TOAST=toast(title, body, page))


def schedule():
    """Run watch.py every 10 minutes while you're signed in, also after a restart. pythonw is Python without a window."""
    _powershell("""
$action = New-ScheduledTaskAction -Execute $env:SELVEDGE_RUN -Argument $env:SELVEDGE_WHAT -WorkingDirectory $env:SELVEDGE_HERE
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $env:SELVEDGE_TASK -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $env:SELVEDGE_TASK
""", SELVEDGE_RUN=str(Path(sys.executable).with_name("pythonw.exe")), SELVEDGE_WHAT=f'-X utf8 "{ROOT / "watch.py"}"', SELVEDGE_HERE=str(ROOT), SELVEDGE_TASK=TASK)


def unschedule():
    _powershell("Get-ScheduledTask | Where-Object TaskName -eq $env:SELVEDGE_TASK | Unregister-ScheduledTask -Confirm:$false", SELVEDGE_TASK=TASK)

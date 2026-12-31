"""Host-side setup for the optional network over USB (Remote Editor over USB).

The pedal presents a CDC NCM network card. Linux (cdc_ncm), macOS (AppleUSBNCM) and Windows 11
(UsbNcm) have built-in drivers for it. Linux and macOS are set up by hand (docs/USB-NETWORK.md);
on Windows the card needs the fixed IPv4 address 10.77.7.2/24, so at the end of a USB-network
install the tool saves a small PowerShell script, starts it once through Windows' Administrator
prompt (UAC), waits for the UsbNcm adapter and sets that address (and can remove it again with
-Undo). The saved script stays on the Desktop for later use.
"""
from __future__ import annotations
import os, tempfile
from . import stage1 as S1

# Saved to the user's Desktop on Windows (or their home folder when there is no Desktop).
WINDOWS_SCRIPT_NAME = "MX5 USB network.ps1"
# Optional override for tests (and unusual setups), like diagnose's --report-dir.
NETWORK_DIR_FLAG = "--network-dir"

# PowerShell 5.1 (Windows 11) script. Pure ASCII, so it reads the same with or without a BOM.
# @@COMPUTER@@, @@URL@@, @@NETWORK@@ and @@SHARE_DEFAULT@@ are filled from stage1, the one place
# the addresses live; @@SHARE_DEFAULT@@ is $true only for the USB network + internet firmware.
_WINDOWS_SCRIPT = r'''# MX5-flex: network over USB for the Remote Editor.
# Gives the MX5's USB network card (UsbNcm Host Device) the fixed address
# @@COMPUTER@@/24, so the Remote Editor opens at @@URL@@.
# For the USB network + internet firmware it also turns on IPv4 forwarding and
# Windows NAT for @@NETWORK@@, so HeadRush Cloud and TONE3000 can use this
# computer's internet connection.
#
# Run this script as Administrator; it asks for Administrator rights itself.
# To undo, run it again with -Undo:
#   powershell -ExecutionPolicy Bypass -File "<this file>" -Undo

param(
    [switch]$Undo,
    [int]$WaitSeconds = 90,
    [switch]$NoPause,
    [string]$ResultFile = '',
    [switch]$Share,
    [switch]$NoShare
)

$ErrorActionPreference = 'Stop'
$Address = '@@COMPUTER@@'
$PrefixLength = 24
$Editor = '@@URL@@'
$ShareDefault = @@SHARE_DEFAULT@@
$ShareEnabled = $ShareDefault
if ($Share) { $ShareEnabled = $true }
if ($NoShare) { $ShareEnabled = $false }
$NatName = 'MX5-USB-Internet'
$NatPrefix = '@@NETWORK@@'

function Set-Result {
    param([string]$Status)
    if ($ResultFile) {
        try { [System.IO.File]::WriteAllText($ResultFile, $Status) } catch { }
    }
}

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Administrator)) {
    $arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    if ($Undo) { $arguments += " -Undo" }
    if ($PSBoundParameters.ContainsKey('WaitSeconds')) { $arguments += " -WaitSeconds $WaitSeconds" }
    if ($NoPause) { $arguments += " -NoPause" }
    if ($ResultFile) { $arguments += " -ResultFile `"$ResultFile`"" }
    if ($Share) { $arguments += " -Share" }
    if ($NoShare) { $arguments += " -NoShare" }
    try {
        $elevated = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments -Wait -PassThru
        exit $elevated.ExitCode
    } catch {
        Set-Result 'error'
        Write-Host 'Administrator rights are needed to set the network address.'
        Write-Host 'Right-click this script and choose "Run with PowerShell".'
        exit 1
    }
}

function Find-UsbCard {
    Get-NetAdapter -InterfaceDescription '*UsbNcm*' -ErrorAction SilentlyContinue | Select-Object -First 1
}

function Get-InternetAdapter {
    param([int]$UsbIndex)
    $route = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
        Where-Object { $_.NextHop -ne '0.0.0.0' -and $_.InterfaceIndex -ne $UsbIndex } |
        Sort-Object { $_.RouteMetric + $_.InterfaceMetric } |
        Select-Object -First 1
    if (-not $route) { return $null }
    return Get-NetAdapter -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue
}

function Test-NetNatAvailable {
    try {
        $null = Get-CimClass -Namespace 'root/StandardCimv2' -ClassName 'MSFT_NetNat' -ErrorAction Stop
        return $true
    } catch {
        return $false
    }
}

function Remove-Mx5Nat {
    if (Test-NetNatAvailable) {
        Remove-NetNat -Name $NatName -Confirm:$false -ErrorAction SilentlyContinue
    }
}

function Get-IcsManager {
    try {
        return New-Object -ComObject HNetCfg.HNetShare
    } catch {
        $null = & regsvr32.exe /s hnetcfg.dll
        return New-Object -ComObject HNetCfg.HNetShare
    }
}

function Get-IcsConfig {
    param($Manager, [string]$Name)
    foreach ($connection in $Manager.EnumEveryConnection) {
        if ($Manager.NetConnectionProps($connection).Name -eq $Name) {
            return $Manager.INetSharingConfigurationForINetConnection($connection)
        }
    }
    return $null
}

function Restore-IcsScope {
    $stateKey = 'HKLM:\SOFTWARE\MX5-flex'
    $params = 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters'
    $state = Get-ItemProperty -Path $stateKey -ErrorAction SilentlyContinue
    $scope = '192.168.137.1'
    $backup = '192.168.137.1'
    if ($state -and ($state.PSObject.Properties.Name -contains 'IcsOriginalScopeAddress')) {
        $scope = [string]$state.IcsOriginalScopeAddress
    }
    if ($state -and ($state.PSObject.Properties.Name -contains 'IcsOriginalScopeAddressBackup')) {
        $backup = [string]$state.IcsOriginalScopeAddressBackup
    }
    Set-ItemProperty -Path $params -Name ScopeAddress -Value $scope
    Set-ItemProperty -Path $params -Name ScopeAddressBackup -Value $backup
    if ($state) {
        Remove-Item -Path $stateKey -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Disable-UsbInternetIcs {
    param($UsbAdapter)
    $stateKey = 'HKLM:\SOFTWARE\MX5-flex'
    $state = Get-ItemProperty -Path $stateKey -ErrorAction SilentlyContinue
    $internet = Get-InternetAdapter -UsbIndex $UsbAdapter.ifIndex
    $names = @($UsbAdapter.Name)
    if ($internet) { $names += $internet.Name }
    if ($state -and ($state.PSObject.Properties.Name -contains 'IcsPublicAdapter')) {
        $names += [string]$state.IcsPublicAdapter
    }
    try {
        $manager = Get-IcsManager
        foreach ($name in ($names | Where-Object { $_ } | Select-Object -Unique)) {
            $config = Get-IcsConfig -Manager $manager -Name $name
            if ($config -and $config.SharingEnabled) {
                $config.DisableSharing()
            }
        }
    } catch { }
    $service = Get-Service SharedAccess -ErrorAction SilentlyContinue
    if ($service -and $service.Status -eq 'Running') {
        Stop-Service SharedAccess -Force -ErrorAction SilentlyContinue
    }
    Restore-IcsScope
}

function Enable-UsbInternetIcs {
    param($UsbAdapter, $InternetAdapter)
    $stateKey = 'HKLM:\SOFTWARE\MX5-flex'
    $params = 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters'
    $current = Get-ItemProperty -Path $params -ErrorAction Stop
    if (-not (Test-Path $stateKey)) {
        New-Item -Path $stateKey -Force | Out-Null
    }
    $state = Get-ItemProperty -Path $stateKey -ErrorAction SilentlyContinue
    if (-not ($state -and ($state.PSObject.Properties.Name -contains 'IcsOriginalScopeAddress'))) {
        New-ItemProperty -Path $stateKey -Name 'IcsOriginalScopeAddress' -Value ([string]$current.ScopeAddress) -PropertyType String -Force | Out-Null
        New-ItemProperty -Path $stateKey -Name 'IcsOriginalScopeAddressBackup' -Value ([string]$current.ScopeAddressBackup) -PropertyType String -Force | Out-Null
    }
    New-ItemProperty -Path $stateKey -Name 'IcsPublicAdapter' -Value $InternetAdapter.Name -PropertyType String -Force | Out-Null
    $manager = Get-IcsManager
    foreach ($connection in $manager.EnumEveryConnection) {
        $config = $manager.INetSharingConfigurationForINetConnection($connection)
        if ($config.SharingEnabled) {
            $config.DisableSharing()
        }
    }
    $service = Get-Service SharedAccess -ErrorAction SilentlyContinue
    if ($service -and $service.Status -eq 'Running') {
        Stop-Service SharedAccess -Force -ErrorAction SilentlyContinue
    }
    Set-ItemProperty -Path $params -Name ScopeAddress -Value $Address
    Set-ItemProperty -Path $params -Name ScopeAddressBackup -Value $Address
    $manager = Get-IcsManager
    $public = Get-IcsConfig -Manager $manager -Name $InternetAdapter.Name
    $private = Get-IcsConfig -Manager $manager -Name $UsbAdapter.Name
    if (-not $public -or -not $private) {
        throw 'Could not find the network connections for Internet Connection Sharing.'
    }
    $public.EnableSharing(0)
    $private.EnableSharing(1)
    $service = Get-Service SharedAccess -ErrorAction SilentlyContinue
    if ($service -and $service.Status -ne 'Running') {
        Start-Service SharedAccess -ErrorAction SilentlyContinue
    }
    $ready = $false
    for ($i = 0; $i -lt 15; $i++) {
        $ip = Get-NetIPAddress -InterfaceIndex $UsbAdapter.ifIndex -AddressFamily IPv4 -IPAddress $Address -ErrorAction SilentlyContinue
        if ($ip) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) {
        throw 'Internet Connection Sharing started but did not set the MX5 address.'
    }
}

function Enable-UsbInternet {
    param($UsbAdapter)
    $internet = Get-InternetAdapter -UsbIndex $UsbAdapter.ifIndex
    if (-not $internet) {
        throw 'No internet adapter with a default route was found. Connect this computer to the internet first.'
    }
    Set-NetIPInterface -InterfaceIndex $UsbAdapter.ifIndex -AddressFamily IPv4 -Forwarding Enabled
    Set-NetIPInterface -InterfaceIndex $internet.ifIndex -AddressFamily IPv4 -Forwarding Enabled
    if (Test-NetNatAvailable) {
        if (-not (Get-NetNat -Name $NatName -ErrorAction SilentlyContinue)) {
            New-NetNat -Name $NatName -InternalIPInterfaceAddressPrefix $NatPrefix | Out-Null
        }
    } else {
        Enable-UsbInternetIcs -UsbAdapter $UsbAdapter -InternetAdapter $internet
    }
}

function Disable-UsbInternet {
    param($UsbAdapter)
    Remove-Mx5Nat
    Disable-UsbInternetIcs -UsbAdapter $UsbAdapter
    $internet = Get-InternetAdapter -UsbIndex $UsbAdapter.ifIndex
    if ($internet) {
        Set-NetIPInterface -InterfaceIndex $internet.ifIndex -AddressFamily IPv4 -Forwarding Disabled -ErrorAction SilentlyContinue
    }
    Set-NetIPInterface -InterfaceIndex $UsbAdapter.ifIndex -AddressFamily IPv4 -Forwarding Disabled -ErrorAction SilentlyContinue
}

try {
    $usb = Find-UsbCard
    if ($Undo) {
        if (-not $usb) {
            Set-Result 'undo-no-card'
            Write-Host 'The MX5 USB network card (UsbNcm Host Device) was not found.'
            exit 1
        }
        if ($ShareEnabled) {
            Disable-UsbInternet -UsbAdapter $usb
        } else {
            Remove-Mx5Nat
            Set-NetIPInterface -InterfaceIndex $usb.ifIndex -AddressFamily IPv4 -Forwarding Disabled -ErrorAction SilentlyContinue
        }
        Remove-NetIPAddress -InterfaceIndex $usb.ifIndex -AddressFamily IPv4 -IPAddress $Address -Confirm:$false -ErrorAction SilentlyContinue
        Set-NetIPInterface -InterfaceIndex $usb.ifIndex -AddressFamily IPv4 -Dhcp Enabled
        Set-Result 'undo-ok'
        Write-Host 'Removed the MX5 USB network address.'
    } else {
        $waited = 0
        while (-not $usb -and $waited -lt $WaitSeconds) {
            if ($waited -eq 0) {
                Write-Host 'Waiting for the MX5 USB network card (UsbNcm Host Device)...'
            }
            Start-Sleep -Seconds 2
            $waited += 2
            $usb = Find-UsbCard
        }
        if (-not $usb) {
            Set-Result 'no-card'
            Write-Host 'The MX5 USB network card (UsbNcm Host Device) was not found.'
            Write-Host 'Check that the MX5 is connected, and in Global Settings USB Audio is Off, Wi-Fi is On and HeadRush Remote is On, then run this script again.'
            exit 1
        }
        Write-Host "Configuring $($usb.InterfaceDescription)..."
        Set-NetIPInterface -InterfaceIndex $usb.ifIndex -AddressFamily IPv4 -Dhcp Disabled
        Get-NetIPAddress -InterfaceIndex $usb.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        Remove-NetRoute -InterfaceIndex $usb.ifIndex -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -Confirm:$false -ErrorAction SilentlyContinue
        New-NetIPAddress -InterfaceIndex $usb.ifIndex -IPAddress $Address -PrefixLength $PrefixLength | Out-Null
        if ($ShareEnabled) {
            try {
                Enable-UsbInternet -UsbAdapter $usb
            } catch {
                Set-Result 'share-error'
                Write-Host ('Internet sharing error: ' + $_.Exception.Message)
                exit 1
            }
            Set-Result 'ok-internet'
            Write-Host 'Done. The Remote Editor, HeadRush Cloud and TONE3000 can use the internet through this computer.'
        } else {
            Set-Result 'ok'
        }
        Write-Host "Done. Open $Editor in your browser (Chrome, Edge or Safari recommended)."
    }
} catch {
    Set-Result 'error'
    Write-Host ('Error: ' + $_.Exception.Message)
    exit 1
}

if (-not $NoPause -and $Host.Name -eq 'ConsoleHost') {
    Read-Host 'Press Enter to close' | Out-Null
}
'''


def windows_script(usb_net=False) -> str:
    """The exact PowerShell script saved on Windows, with the one source of the addresses."""
    network = S1.USB_NET_COMPUTER.rsplit(".", 1)[0] + ".0/24"
    return (_WINDOWS_SCRIPT
            .replace("@@COMPUTER@@", S1.USB_NET_COMPUTER)
            .replace("@@URL@@", S1.USB_NET_URL)
            .replace("@@NETWORK@@", network)
            .replace("@@SHARE_DEFAULT@@", "$true" if usb_net == S1.USB_INTERNET else "$false"))


def script_dir(args) -> str:
    """Where the Windows network script is saved: --network-dir, else Desktop, else home."""
    if NETWORK_DIR_FLAG in args:
        i = args.index(NETWORK_DIR_FLAG)
        if i + 1 < len(args) and os.path.isdir(args[i + 1]):
            return args[i + 1]
    home = os.path.expanduser("~")
    desktop = os.path.join(home, "Desktop")
    return desktop if os.path.isdir(desktop) else home


def write_windows_script(path: str, usb_net=False) -> str:
    """Write the PowerShell script (ASCII, CRLF line ends) and return its path."""
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(windows_script(usb_net))
    return path


def _run_elevated(argv, timeout_ms=180000):
    """Start `argv` through Windows' own elevation prompt (ShellExecuteExW "runas") and wait.
    Returns (started, exit_code): started is False when the prompt was cancelled or could not be
    shown; exit_code is None when the script did not finish before the timeout."""
    import ctypes, subprocess as sp
    from ctypes import wintypes

    class SHELLEXECUTEINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]
    info = SHELLEXECUTEINFO()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040                      # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb, info.lpFile = "runas", argv[0]
    info.lpParameters = sp.list2cmdline(argv[1:])
    info.lpDirectory = None
    info.nShow = 0                               # SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        return False, None
    try:
        wait = ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, timeout_ms)
        if wait != 0:                            # WAIT_OBJECT_0 == 0
            return True, None
        code = wintypes.DWORD()
        if not ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code)):
            return True, None
        return True, int(code.value)
    finally:
        ctypes.windll.kernel32.CloseHandle(info.hProcess)


def run_saved_windows_script(ui, path, wait_seconds=90):
    """Run the saved script once with Windows' Administrator prompt (the PowerShell window stays
    hidden and writes its result to a small temp file), and report the outcome. Returns True when
    the address was set. Any failure leaves the finished install a success and the saved script
    ready to run again."""
    fd, result_path = tempfile.mkstemp(prefix="hrusbnet-", suffix=".txt")
    os.close(fd)
    try:
        os.unlink(result_path)
    except OSError:
        pass
    argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-File", path, "-NoPause", "-ResultFile", result_path,
            "-WaitSeconds", str(wait_seconds)]
    try:
        ui.say("  Windows will now ask for Administrator permission to set the network address.")
        try:
            started, code = _run_elevated(argv, timeout_ms=(wait_seconds + 45) * 1000)
        except Exception:
            started, code = False, None
        result = ""
        try:
            with open(result_path, encoding="ascii", errors="replace") as f:
                result = f.read().strip()
        except OSError:
            result = ""
    finally:
        try:
            os.unlink(result_path)
        except OSError:
            pass
    if not started:
        ui.say("  Administrator permission was not given, so the network address was not set.")
        ui.say(ui.t("  When the MX5 has restarted, run the saved script as Administrator:",
                    "  When the MX5 has restarted, start the saved script as Administrator:"))
        ui.say(f"  {path}")
        ui.say(ui.t(f'  powershell -ExecutionPolicy Bypass -File "{path}"',
                    "  Accept the Administrator prompt and the address will be set."))
        return False
    if result == "ok-internet":
        ui.say("  " + ui.green("Done.") + f" The MX5 USB network card has {S1.USB_NET_COMPUTER} and internet access through this computer.")
        ui.say(f"  Open {S1.USB_NET_URL} in your browser. HeadRush Cloud and TONE3000 should work now.")
        ui.say("  If the editor page doesn't open, check on the MX5: USB Audio: Off, Wi-Fi: On, HeadRush Remote: On.")
        return True
    if result == "ok":
        ui.say("  " + ui.green("Done.") + f" The MX5 USB network card now has the address {S1.USB_NET_COMPUTER}.")
        ui.say(f"  Open {S1.USB_NET_URL} in your browser. If the page doesn't open, check on the MX5:")
        ui.say("  USB Audio: Off, Wi-Fi: On, HeadRush Remote: On.")
        return True
    if result == "share-error":
        ui.say(f"  The address {S1.USB_NET_COMPUTER} was set, but internet sharing could not be turned on.")
        ui.say(ui.t("  Run the saved script from PowerShell as Administrator to see the error.",
                    "  Start the saved script as Administrator to see the error, or set sharing by hand (see the USB network guide)."))
        return False
    if result == "no-card":
        ui.say("  The MX5 USB network card (UsbNcm Host Device) was not found yet.")
        ui.say("  The MX5 may still be restarting, or on it USB Audio must be Off, Wi-Fi On and")
        ui.say("  HeadRush Remote On. Once it is ready, run the saved script as Administrator again.")
        return False
    ui.say("  I couldn't set the network address automatically.")
    ui.say(ui.t("  Run the saved script from PowerShell as Administrator to see what went wrong.",
                "  Start the saved script as Administrator to see what went wrong, or set the address by hand (see the USB network guide)."))
    return False


def save_windows_script(ui, args, usb_net=False):
    """At the end of a USB-network install on Windows: save the setup script, let the desktop app
    show it, and start it once through the Windows Administrator prompt. A no-op on other
    computers; a write problem or a cancelled prompt is reported but never turns a finished
    install into a failure."""
    from . import hostos
    if not hostos.IS_WINDOWS:
        return None
    path = os.path.join(script_dir(args), WINDOWS_SCRIPT_NAME)
    try:
        write_windows_script(path, usb_net)
    except OSError as e:
        ui.say(f"  I couldn't save the Windows network setup script ({getattr(e, 'strerror', None) or e}).")
        ui.say("  You can still set the address by hand: see the USB network guide.")
        return None
    share = " and shares this computer's internet with it" if usb_net == S1.USB_INTERNET else ""
    ui.say("  " + ui.green("Windows network setup script saved.") +
           f" It gives the MX5's USB network card the address {S1.USB_NET_COMPUTER}{share}:")
    ui.say(f"  {path}")
    ui.saved_file(path, "network")
    run_saved_windows_script(ui, path)
    return path

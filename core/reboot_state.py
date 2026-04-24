def _normalize_output(output):
    return (output or "").strip()


_REBOOT_DETECTION_BLOCK = r"""
$pending = $false
$reasons = New-Object System.Collections.Generic.List[string]

function Add-Reason([string]$reason) {
    if (-not [string]::IsNullOrWhiteSpace($reason) -and -not $reasons.Contains($reason)) {
        $reasons.Add($reason) | Out-Null
    }
}

$cbsRoot = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing'
if (Test-Path "$cbsRoot\RebootPending") { $pending = $true; Add-Reason 'CBS:RebootPending' }
if (Test-Path "$cbsRoot\RebootInProgress") { $pending = $true; Add-Reason 'CBS:RebootInProgress' }
if (Test-Path "$cbsRoot\SessionsPending") { $pending = $true; Add-Reason 'CBS:SessionsPending' }
if (Test-Path "$cbsRoot\PackagesPending") {
    $count = (Get-ChildItem "$cbsRoot\PackagesPending" -ErrorAction SilentlyContinue | Measure-Object).Count
    if ($count -gt 0) {
        $pending = $true
        Add-Reason "CBS:PackagesPending($count)"
    }
}

$wuRoot = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update'
if (Test-Path "$wuRoot\RebootRequired") { $pending = $true; Add-Reason 'WU:RebootRequired' }
if (Test-Path "$wuRoot\PostRebootReporting") { $pending = $true; Add-Reason 'WU:PostRebootReporting' }
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Services\Pending') {
    $pending = $true
    Add-Reason 'WU:ServicesPending'
}

try {
    $wuInstall = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\Results\Install' -ErrorAction Stop
    if ($wuInstall.PSObject.Properties.Name -contains 'RebootRequired') {
        $pending = $true
        Add-Reason 'WU:ResultsInstallRebootRequired'
    }
} catch {}

try {
    $updateExeVolatile = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Updates' `
        -Name UpdateExeVolatile -ErrorAction Stop).UpdateExeVolatile
    if ($updateExeVolatile -and [int]$updateExeVolatile -ne 0) {
        $pending = $true
        Add-Reason "Updates:UpdateExeVolatile=$updateExeVolatile"
    }
} catch {}

try {
    $sm = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager'
    $pfro = (Get-ItemProperty $sm -Name PendingFileRenameOperations -ErrorAction Stop).PendingFileRenameOperations
    if ($pfro) { $pending = $true; Add-Reason 'SessionManager:PendingFileRenameOperations' }
} catch {}

try {
    $sm = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager'
    $pfro2 = (Get-ItemProperty $sm -Name PendingFileRenameOperations2 -ErrorAction Stop).PendingFileRenameOperations2
    if ($pfro2) { $pending = $true; Add-Reason 'SessionManager:PendingFileRenameOperations2' }
} catch {}

if (Test-Path 'C:\Windows\WinSxS\pending.xml') {
    $pending = $true
    Add-Reason 'WinSxS:pending.xml'
}

try {
    $activeName = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\ComputerName\ActiveComputerName' `
        -Name ComputerName -ErrorAction Stop).ComputerName
    $pendingName = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\ComputerName\ComputerName' `
        -Name ComputerName -ErrorAction Stop).ComputerName
    if ($activeName -and $pendingName -and $activeName -ne $pendingName) {
        $pending = $true
        Add-Reason 'ComputerName:RenamePending'
    }
} catch {}

if (Test-Path 'HKLM:\SYSTEM\CurrentControlSet\Services\Netlogon\JoinDomain') {
    $pending = $true
    Add-Reason 'Netlogon:JoinDomain'
}
if (Test-Path 'HKLM:\SYSTEM\CurrentControlSet\Services\Netlogon\AvoidSpnSet') {
    $pending = $true
    Add-Reason 'Netlogon:AvoidSpnSet'
}

try {
    $wuSys = New-Object -ComObject Microsoft.Update.SystemInfo
    if ($wuSys.RebootRequired) {
        $pending = $true
        Add-Reason 'WUA:RebootRequired'
    }
} catch {}
"""


CHECK_REBOOT_SCRIPT = _REBOOT_DETECTION_BLOCK + r"""
if ($pending) {
    Write-Output "REBOOT_PENDING:$($reasons -join ',')"
} else {
    Write-Output 'REBOOT_NOT_REQUIRED'
}
"""


INSTALLATION_STATE_SCRIPT = _REBOOT_DETECTION_BLOCK + r"""
$installing = $false
$installReasons = New-Object System.Collections.Generic.List[string]

if ($pending) {
    Write-Output "REBOOT_PENDING:$($reasons -join ',')"
    return
}

foreach ($name in @('TiWorker', 'TrustedInstaller', 'wusa', 'DismHost')) {
    if (Get-Process -Name $name -ErrorAction SilentlyContinue) {
        $installing = $true
        if (-not $installReasons.Contains($name)) {
            $installReasons.Add($name) | Out-Null
        }
    }
}

if ($installing) {
    Write-Output "STILL_INSTALLING:$($installReasons -join ',')"
} else {
    Write-Output 'INSTALL_COMPLETE'
}
"""


def parse_reboot_check_output(output):
    text = _normalize_output(output)
    if "REBOOT_PENDING:" in text:
        return True, text.split("REBOOT_PENDING:", 1)[1].strip(), text
    if "REBOOT_NOT_REQUIRED" in text:
        return False, "", text
    return None, "", text


def parse_installation_check_output(output):
    text = _normalize_output(output)
    if "REBOOT_PENDING:" in text:
        return "reboot_pending", text.split("REBOOT_PENDING:", 1)[1].strip(), text
    if "STILL_INSTALLING:" in text:
        return "still_installing", text.split("STILL_INSTALLING:", 1)[1].strip(), text
    if "INSTALL_COMPLETE" in text:
        return "complete", "", text
    return "unknown", "", text

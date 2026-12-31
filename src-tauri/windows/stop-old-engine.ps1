$ErrorActionPreference = 'Stop'
$folder = $env:SESSION_WORKBENCH_INSTALL_DIR
$appPath = [IO.Path]::GetFullPath([IO.Path]::Combine($folder, 'session-workbench.exe'))
$enginePath = [IO.Path]::GetFullPath([IO.Path]::Combine($folder, 'session-workbench-engine.exe'))

# Win32_Process reports 64-bit image paths even from the 32-bit NSIS process.
function Get-WorkbenchProcesses {
    Get-CimInstance -ClassName Win32_Process -Filter "Name = 'session-workbench.exe' OR Name = 'session-workbench-engine.exe'"
}

$snapshot = @(Get-WorkbenchProcesses)
if ($snapshot | Where-Object ExecutablePath -EQ $appPath) { exit 2 }
foreach ($entry in ($snapshot | Where-Object ExecutablePath -EQ $enginePath)) {
    try {
        $process = [Diagnostics.Process]::GetProcessById([int]$entry.ProcessId)
    } catch [ArgumentException] {
        continue
    }
    try {
        # Retain the specific process handle and recheck its identity before terminating.
        $null = $process.Handle
        $current = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($entry.ProcessId)"
        if ($current.ExecutablePath -ine $enginePath -or $current.CreationDate -ne $entry.CreationDate) { continue }
        if (Get-WorkbenchProcesses | Where-Object ExecutablePath -EQ $appPath) { exit 2 }
        $process.Kill()
        if (!$process.WaitForExit(5000)) { exit 3 }
    } catch {
        if (!$process.HasExited) { throw }
    } finally {
        $process.Dispose()
    }
}
# A successful preflight must mean the installer can actually open the file.
if ([IO.File]::Exists($enginePath)) {
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            $file = [IO.File]::Open($enginePath, 'Open', 'Write', 'None')
            $file.Dispose()
            exit 0
        } catch [IO.IOException] {
            Start-Sleep -Milliseconds 100
        }
    }
    exit 3
}
exit 0

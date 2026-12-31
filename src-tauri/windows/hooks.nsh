; Only touch binaries belonging to the installation folder selected in Setup.
!macro StopPreviousWorkbenchEngine
  System::Call 'kernel32::SetEnvironmentVariableW(w "SESSION_WORKBENCH_INSTALL_DIR", w "$INSTDIR") i .r0'
  stop_workbench_retry:
    nsExec::ExecToStack /TIMEOUT=20000 `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$$ErrorActionPreference = 'Stop'; $$app = [IO.Path]::GetFullPath([IO.Path]::Combine($$env:SESSION_WORKBENCH_INSTALL_DIR, 'session-workbench.exe')); $$engine = [IO.Path]::GetFullPath([IO.Path]::Combine($$env:SESSION_WORKBENCH_INSTALL_DIR, 'session-workbench-engine.exe')); if (Get-Process -Name 'session-workbench' -ErrorAction SilentlyContinue | Where-Object Path -EQ $$app) { exit 2 }; foreach ($$process in (Get-Process -Name 'session-workbench-engine' -ErrorAction SilentlyContinue | Where-Object Path -EQ $$engine)) { try { $$process.Kill(); if (!$$process.WaitForExit(5000)) { exit 3 } } catch { if (!$$process.HasExited) { throw } } }; exit 0"`
    Pop $0
    Pop $1
    StrCmp $0 "0" stop_workbench_done
    IfSilent stop_workbench_failed
    StrCmp $0 "2" 0 stop_workbench_locked
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Close Session Workbench, then click Retry to continue." IDRETRY stop_workbench_retry
    Goto stop_workbench_failed
  stop_workbench_locked:
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Setup could not release the previous Session Workbench engine. Click Retry to try again." IDRETRY stop_workbench_retry
  stop_workbench_failed:
    DetailPrint "Could not stop the old engine (result: $0)"
    SetErrorLevel 1
    Abort
  stop_workbench_done:
    System::Call 'kernel32::SetEnvironmentVariableW(w "SESSION_WORKBENCH_INSTALL_DIR", p 0) i .r0'
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro StopPreviousWorkbenchEngine
!macroend

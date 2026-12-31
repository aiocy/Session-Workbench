!define WORKBENCH_HOOK_DIR "${__FILEDIR__}"

!macro NSIS_HOOK_PREINSTALL
  InitPluginsDir
  Push $OUTDIR
  SetOutPath "$PLUGINSDIR"
  File /oname=stop-old-engine.ps1 "${WORKBENCH_HOOK_DIR}\stop-old-engine.ps1"
  Pop $0
  SetOutPath "$0"
  System::Call 'kernel32::SetEnvironmentVariableW(w "SESSION_WORKBENCH_INSTALL_DIR", w "$INSTDIR") i .r0'
  System::Call 'kernel32::SetEnvironmentVariableW(w "SESSION_WORKBENCH_HOOK_DIR", w "$PLUGINSDIR") i .r0'
  stop_workbench_retry:
    nsExec::ExecToStack /TIMEOUT=25000 `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$$ErrorActionPreference = 'Stop'; & ([ScriptBlock]::Create([IO.File]::ReadAllText([IO.Path]::Combine($$env:SESSION_WORKBENCH_HOOK_DIR,'stop-old-engine.ps1'))))"`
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
    DetailPrint "Could not stop the old engine (result: $0): $1"
    SetErrorLevel 1
    Abort
  stop_workbench_done:
    System::Call 'kernel32::SetEnvironmentVariableW(w "SESSION_WORKBENCH_INSTALL_DIR", p 0) i .r0'
    System::Call 'kernel32::SetEnvironmentVariableW(w "SESSION_WORKBENCH_HOOK_DIR", p 0) i .r0'
!macroend

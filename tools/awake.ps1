# Keep the laptop from sleeping while the chain drives a session (ES_CONTINUOUS | ES_SYSTEM_REQUIRED).
# Usage: powershell -File tools/awake.ps1 tools/drive_session.sh (with the variables set).
Add-Type -Namespace W -Name P -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint f);'
[W.P]::SetThreadExecutionState(0x80000001) | Out-Null
& "C:\Program Files\Git\bin\bash.exe" @args
[W.P]::SetThreadExecutionState(0x80000000) | Out-Null

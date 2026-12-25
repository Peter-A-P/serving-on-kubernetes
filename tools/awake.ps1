# Keep the laptop from sleeping while the chain drives a session (ES_CONTINUOUS | ES_SYSTEM_REQUIRED).
# Usage: powershell -File tools/awake.ps1 tools/drive_session.sh (with the variables set).
$ErrorActionPreference = "Stop"
Add-Type -Namespace W -Name P -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint f);'
# In decimal: Windows PowerShell reads 0x80000001 as a negative Int32 and the call is refused.
# It returns the previous state, and 0 when it failed: stop rather than drive a session asleep.
if ([W.P]::SetThreadExecutionState([uint32]2147483649) -eq 0) { throw "could not keep the laptop awake" }
& "C:\Program Files\Git\bin\bash.exe" @args
[W.P]::SetThreadExecutionState([uint32]2147483648) | Out-Null

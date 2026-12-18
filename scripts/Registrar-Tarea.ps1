$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\python.exe'
$entry = Join-Path $repo 'app.py'
$taskName = 'SYSAlmacen'

if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath (Join-Path $repo '.env'))) {
    throw 'Ejecuta scripts\Preparar.ps1 y configura .env primero.'
}
if (Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue) {
    throw 'Ya existe la tarea SYSAlmacen. Para reiniciarla usa Stop-ScheduledTask y Start-ScheduledTask.'
}
$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}"' -f $entry) -WorkingDirectory $repo
$options = @{
    ExecutionTimeLimit = [TimeSpan]::Zero
    MultipleInstances = 'IgnoreNew'
    RestartCount = 3
    RestartInterval = New-TimeSpan -Minutes 1
    AllowStartIfOnBatteries = $true
    DontStopIfGoingOnBatteries = $true
}
$settings = New-ScheduledTaskSettingsSet @options
$trigger = New-ScheduledTaskTrigger -AtStartup
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -User 'NT AUTHORITY\SYSTEM' -RunLevel Highest | Out-Null
Start-ScheduledTask -TaskName $taskName -TaskPath '\'
Write-Host 'Tarea SYSAlmacen iniciada. Comprueba /health con el puerto configurado.'

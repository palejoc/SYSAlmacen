$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\python.exe'
$taskName = 'SYSAlmacen'

Push-Location -LiteralPath $repo
try {
    $task = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
    if ($task.Actions.Execute -ne $python) { throw 'La tarea SYSAlmacen apunta a otra carpeta.' }
    $changes = git status --porcelain
    if ($LASTEXITCODE -ne 0 -or $changes) { throw 'El repositorio tiene cambios locales o no esta disponible.' }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $backup = Join-Path (Split-Path -Parent $repo) "SYSAlmacen-respaldos\almacen-$stamp.sqlite3"
    & $python -m flask --app app respaldo $backup
    if ($LASTEXITCODE -ne 0) { throw 'Fallo el respaldo.' }
    Stop-ScheduledTask -TaskName $taskName -TaskPath '\'
    try {
        git pull --ff-only
        if ($LASTEXITCODE -ne 0) { throw 'Git pull fallo.' }
        & (Join-Path $PSScriptRoot 'Preparar.ps1')
        & $python -m pip check
        if ($LASTEXITCODE -ne 0) { throw 'Hay dependencias incompatibles.' }
        & $python -m flask --app app actualizar-bd
        if ($LASTEXITCODE -ne 0) { throw 'Fallo la actualizacion de la base de datos.' }
    } catch {
        Write-Warning "La tarea sigue detenida. Respaldo disponible en $backup."
        throw
    }
    Start-ScheduledTask -TaskName $taskName -TaskPath '\'
    Write-Host 'SYSAlmacen actualizado. Comprueba /health con el puerto configurado.'
} finally {
    Pop-Location
}

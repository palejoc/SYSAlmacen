param([string]$PythonExe)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\python.exe'
$envFile = Join-Path $repo '.env'

function Find-CompatiblePython {
    if ($PythonExe) {
        $candidates = @(Get-Item -LiteralPath $PythonExe | Select-Object -ExpandProperty FullName)
    } else {
        $candidates = @()
        $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($launcher) {
            try { $installed = & $launcher.Source -0p 2>$null } catch { $installed = @() }
            foreach ($line in $installed) {
                if ($line -match '(?<path>[A-Za-z]:\\.*\\python\.exe)\s*$') {
                    $candidates += $Matches.path
                }
            }
        }
        $candidates += @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty Source | Where-Object { $_ -notlike '*\Microsoft\WindowsApps\*' })
    }
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (!(Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        try {
            $null = & $candidate -c 'import sys, venv; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 14) else 1)' 2>$null
            if ($LASTEXITCODE -eq 0) { return $candidate }
        } catch {
            continue
        }
    }
    throw 'Se requiere Python 3.10 a 3.14. Usa py -0p para listar versiones. Si ya tienes Python, indica su ruta con -PythonExe. Para el arranque automatico, instala Python para todos los usuarios.'
}

Push-Location -LiteralPath $repo
try {
    if (!(Test-Path -LiteralPath $python)) {
        $basePython = Find-CompatiblePython
        Write-Host "Entorno SYSAlmacen con $basePython"
        & $basePython -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear el entorno de SYSAlmacen.' }
    }
    & $python -m pip install --disable-pip-version-check -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Fallo la instalacion de dependencias.' }
    $config = if (Test-Path -LiteralPath $envFile) { [IO.File]::ReadAllText($envFile) } else { '' }
    $secretLine = '(?m)^[ \t]*(?:export[ \t]+)?ALMACEN_SECRET_KEY[ \t]*='
    $emptySecret = $secretLine + '[ \t]*(?:""|'''')?[ \t]*(?=\r?$)'
    if ([string]::IsNullOrWhiteSpace($config)) {
        $config = [IO.File]::ReadAllText((Join-Path $repo '.env.example'))
    }
    if ($config -notmatch $secretLine -or $config -match $emptySecret) {
        $secret = & $python -c 'import secrets; print(secrets.token_hex(32))'
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo generar la clave de la aplicacion.' }
        $key = "ALMACEN_SECRET_KEY=$secret"
        $config = if ($config -match $emptySecret) { $config -replace $emptySecret, $key } else {
            $config.TrimEnd() + [Environment]::NewLine + $key + [Environment]::NewLine
        }
        [IO.File]::WriteAllText($envFile, $config)
    }
} finally {
    Pop-Location
}

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\python.exe'
$envFile = Join-Path $repo '.env'

Push-Location -LiteralPath $repo
try {
    if (!(Test-Path -LiteralPath $python)) {
        py -3.12 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear el entorno de Python 3.12.' }
    }
    & $python -m pip install --disable-pip-version-check -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Fallo la instalacion de dependencias.' }
    if (!(Test-Path -LiteralPath $envFile)) {
        $secret = & $python -c 'import secrets; print(secrets.token_hex(32))'
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo generar la clave de la aplicacion.' }
        $example = Get-Content -Raw -LiteralPath (Join-Path $repo '.env.example')
        $example.Replace('ALMACEN_SECRET_KEY=', "ALMACEN_SECRET_KEY=$secret") |
            Set-Content -LiteralPath $envFile -Encoding ASCII
    }
} finally {
    Pop-Location
}

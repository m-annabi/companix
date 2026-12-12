<#
.SYNOPSIS
    Met companix à jour depuis GitHub, puis le relance.

.DESCRIPTION
        powershell -ExecutionPolicy Bypass -File .\scripts\update.ps1
    Les données et la configuration (dossier de données) ne sont pas touchées.
#>
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
Set-Location $Repo
$VenvPython = Join-Path $Repo ".venv\Scripts\python.exe"

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    $ErrorActionPreference = "Continue"
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Commande en échec (code $LASTEXITCODE) : $Exe $($Arguments -join ' ')" }
}

Invoke-Native -Exe "git" -Arguments @("pull", "--ff-only")
Invoke-Native -Exe $VenvPython -Arguments @("-m", "pip", "install", "--quiet", "-e", ".")
Write-Host "[ OK ] Code et dépendances à jour." -ForegroundColor Green
& (Join-Path $PSScriptRoot "restart.ps1")

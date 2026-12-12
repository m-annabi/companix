<#
.SYNOPSIS
    Arrête companix s'il tourne, puis le relance en arrière-plan.

.DESCRIPTION
    À lancer après une modification de config.toml ou une mise à jour :
        powershell -ExecutionPolicy Bypass -File .\scripts\restart.ps1
    Avec -StopOnly, le service est seulement arrêté.
#>
param([switch]$StopOnly)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$PythonW = Join-Path $Repo ".venv\Scripts\pythonw.exe"
$VenvPython = Join-Path $Repo ".venv\Scripts\python.exe"

# Seuls les processus de CE projet sont arrêtés : ceux lancés par son .venv avec « companix serve »,
# et l'interpréteur que le lanceur du .venv démarre à sa suite.
$pythons = @(Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'")
$launchers = @($pythons | Where-Object {
    $_.CommandLine -and $_.CommandLine -like "*companix*serve*" -and
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Repo, [StringComparison]::OrdinalIgnoreCase)
})
$launcherIds = @($launchers | ForEach-Object { $_.ProcessId })
$children = @($pythons | Where-Object { $launcherIds -contains $_.ParentProcessId })
foreach ($process in ($children + $launchers)) {
    Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
}
if ($launchers.Count -gt 0) { Write-Host "[ OK ] companix arrêté." }
if ($StopOnly) { exit 0 }
Start-Sleep -Seconds 1

if (-not (Test-Path $PythonW)) {
    Write-Host "[ERREUR] Environnement introuvable : lancer d'abord scripts\install.ps1" -ForegroundColor Red
    exit 1
}

$task = Get-ScheduledTask -TaskName "companix" -ErrorAction SilentlyContinue
if ($task) {
    Start-ScheduledTask -TaskName "companix"
} else {
    Start-Process -FilePath $PythonW -ArgumentList @("-m", "companix", "serve") -WorkingDirectory $Repo -WindowStyle Hidden
}

# Attendre que le port réponde (le premier démarrage crée la base).
$port = 8791
try {
    $answer = & $VenvPython -c "from companix.config import load_config; print(load_config().server.port)"
    if ($LASTEXITCODE -eq 0 -and $answer) { $port = [int]"$answer".Trim() }
} catch { }

$up = $false
foreach ($attempt in 1..40) {
    $client = New-Object Net.Sockets.TcpClient
    try {
        $client.Connect("127.0.0.1", $port)
        $up = $true
    } catch {
        Start-Sleep -Milliseconds 500
    } finally {
        $client.Close()
    }
    if ($up) { break }
}

if ($up) {
    Write-Host "[ OK ] companix écoute sur http://127.0.0.1:$port" -ForegroundColor Green
} else {
    Write-Host "[ERREUR] companix ne répond pas sur le port $port. Journal : dossier logs du dossier de données." -ForegroundColor Red
    exit 1
}

<#
.SYNOPSIS
    Installe companix sur ce PC Windows.

.DESCRIPTION
    Crée l'environnement Python du projet (.venv), installe les dépendances, prépare le dossier de
    données et sa configuration, vérifie l'installation, puis enregistre le démarrage automatique
    à l'ouverture de session.

    Rien n'est installé hors du dossier du projet, à part le dossier de données
    (par défaut %USERPROFILE%\companix-data) et la tâche planifiée « companix ».

    Lancement, depuis le dossier du projet :
        powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1

.PARAMETER Societe
    Raison sociale telle qu'elle figure sur les courriers reçus (meilleur indice de découpage).

.PARAMETER Email
    Adresse e-mail autorisée pour l'accès distant par Cloudflare Access.

.PARAMETER DataDir
    Dossier de données (défaut : %USERPROFILE%\companix-data). De préférence sur un volume chiffré.

.PARAMETER NoTask
    Ne pas enregistrer le démarrage automatique ni lancer le service.

.PARAMETER NoStart
    Enregistrer le démarrage automatique sans lancer le service maintenant.

.PARAMETER Yes
    Ne poser aucune question.
#>
param(
    [string]$Societe = "",
    [string]$Email = "",
    [string]$DataDir = "",
    [switch]$NoTask,
    [switch]$NoStart,
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
Set-Location $Repo

function Step([string]$Message) { Write-Host ""; Write-Host "== $Message" -ForegroundColor Cyan }
function Good([string]$Message) { Write-Host "[ OK ] $Message" -ForegroundColor Green }
function Careful([string]$Message) { Write-Host "[ !! ] $Message" -ForegroundColor Yellow }
function Stop-Install([string]$Message) { Write-Host "[ERREUR] $Message" -ForegroundColor Red; exit 1 }

function Invoke-Native {
    # Les programmes externes écrivent sur la sortie d'erreur sans que ce soit une erreur :
    # on juge sur le code de retour.
    param([string]$Exe, [string[]]$Arguments)
    $ErrorActionPreference = "Continue"
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Commande en échec (code $LASTEXITCODE) : $Exe $($Arguments -join ' ')" }
}

function Test-Python {
    param([string]$Exe, [string[]]$Prefix)
    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) { return $false }
    $ErrorActionPreference = "Continue"
    $code = "import sys; print('%d.%d' % sys.version_info[:2])"
    $version = & $Exe @Prefix -c $code
    if ($LASTEXITCODE -ne 0 -or -not $version) { return $false }
    $parts = "$version".Trim().Split(".")
    return ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11)
}

# --- 1. Python -------------------------------------------------------------------------------
Step "Python"
$PythonExe = $null
$PythonPrefix = @()
# Les versions sur lesquelles companix est testé d'abord, puis la plus récente installée.
foreach ($candidate in @("-3.13", "-3.12", "-3.11", "-3")) {
    if (Test-Python -Exe "py" -Prefix @($candidate)) { $PythonExe = "py"; $PythonPrefix = @($candidate); break }
}
if (-not $PythonExe -and (Test-Python -Exe "python" -Prefix @())) { $PythonExe = "python" }
if (-not $PythonExe) {
    Stop-Install "Python 3.11 ou plus récent est introuvable. Installer Python (winget install Python.Python.3.13), rouvrir PowerShell, puis relancer ce script."
}
Good "Python trouvé : $PythonExe $($PythonPrefix -join ' ')"

# --- 2. Environnement et dépendances -----------------------------------------------------------
Step "Environnement Python du projet (.venv)"
$VenvPython = Join-Path $Repo ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Invoke-Native -Exe $PythonExe -Arguments ($PythonPrefix + @("-m", "venv", ".venv"))
}
Invoke-Native -Exe $VenvPython -Arguments @("-m", "pip", "install", "--quiet", "--upgrade", "pip")
Invoke-Native -Exe $VenvPython -Arguments @("-m", "pip", "install", "--quiet", "-e", ".")
Good "companix et ses dépendances sont installés."

# Compléments facultatifs : leur absence ne bloque rien.
foreach ($extra in @("zxing-cpp", "pytesseract")) {
    try {
        Invoke-Native -Exe $VenvPython -Arguments @("-m", "pip", "install", "--quiet", $extra)
        Good "Complément installé : $extra"
    } catch {
        Careful "Complément non installé : $extra (facultatif)."
    }
}

# --- 3. Dossier de données et configuration ----------------------------------------------------
Step "Dossier de données et configuration"
if ($DataDir) {
    $DataDir = [IO.Path]::GetFullPath($DataDir)
    [Environment]::SetEnvironmentVariable("COMPANIX_HOME", $DataDir, "User")
    $env:COMPANIX_HOME = $DataDir
    Good "COMPANIX_HOME = $DataDir (variable d'environnement de l'utilisateur)"
}
if (-not $Yes) {
    if (-not $Societe) { $Societe = Read-Host "Raison sociale telle qu'elle figure sur vos courriers (vide pour passer)" }
    if (-not $Email) { $Email = Read-Host "Votre adresse e-mail, pour l'accès distant par Cloudflare (vide pour passer)" }
}
$InitArguments = @("-m", "companix", "init", "--yes")
if ($Societe) { $InitArguments += @("--societe", $Societe) }
if ($Email) { $InitArguments += @("--email", $Email) }
Invoke-Native -Exe $VenvPython -Arguments $InitArguments

# --- 4. Modèle local ---------------------------------------------------------------------------
Step "Modèle local (Ollama)"
if (Get-Command "ollama" -ErrorAction SilentlyContinue) {
    Good "Ollama est installé. Le diagnostic ci-dessous indique si le modèle est présent."
} else {
    Careful "Ollama est introuvable. Sans lui : découpage et QR-factures seulement, pas de fiche ni de lecture des scans."
    Careful "Installation : https://ollama.com/download puis : ollama pull qwen3.5:9b"
}

# --- 5. Diagnostic -----------------------------------------------------------------------------
Step "Diagnostic"
try {
    Invoke-Native -Exe $VenvPython -Arguments @("-m", "companix", "doctor")
} catch {
    Careful "Le diagnostic signale des points bloquants : les corriger avant de lancer le service."
    if (-not $NoTask) { exit 1 }
}

# --- 6. Démarrage automatique ------------------------------------------------------------------
if ($NoTask) {
    Step "Terminé (sans démarrage automatique)"
    Write-Host "Lancer le service à la main : .\.venv\Scripts\python.exe -m companix serve"
    exit 0
}

Step "Démarrage automatique à l'ouverture de session"
$PythonW = Join-Path $Repo ".venv\Scripts\pythonw.exe"
$Registered = $false
try {
    $action = New-ScheduledTaskAction -Execute $PythonW -Argument "-m companix serve" -WorkingDirectory $Repo
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
        -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName "companix" -Action $action -Trigger $trigger -Settings $settings `
        -Description "companix : courrier d'entreprise (interface web locale et file de traitement)" -Force | Out-Null
    $Registered = $true
    Good "Tâche planifiée « companix » enregistrée."
} catch {
    Careful "Tâche planifiée refusée ($($_.Exception.Message)). Repli sur le dossier Démarrage."
    $startup = [Environment]::GetFolderPath("Startup")
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut((Join-Path $startup "companix.lnk"))
    $shortcut.TargetPath = $PythonW
    $shortcut.Arguments = "-m companix serve"
    $shortcut.WorkingDirectory = $Repo
    $shortcut.Save()
    Good "Raccourci de démarrage créé : $startup\companix.lnk"
}

if ($NoStart) {
    Step "Installation terminée (service non lancé)"
    Write-Host "Lancer le service : powershell -ExecutionPolicy Bypass -File .\scripts\restart.ps1"
    exit 0
}

& (Join-Path $PSScriptRoot "restart.ps1")
if ($LASTEXITCODE -ne 0) { Stop-Install "Le service n'a pas démarré : voir le journal dans le dossier de données (logs\companix.log)." }

Step "Installation terminée"
Write-Host "Interface locale : voir l'adresse affichée ci-dessus."
Write-Host "Essai sans document réel :"
Write-Host "    .\.venv\Scripts\python.exe -m pip install reportlab"
Write-Host "    .\.venv\Scripts\python.exe -m companix demo demo.pdf --scan"
Write-Host "Accès distant sécurisé : docs\cloudflare.md"

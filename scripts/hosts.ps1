<#
.SYNOPSIS
    Fait désigner ce PC par le nom privé de companix : ajoute « 127.0.0.1 <nom> » au fichier hosts.

.DESCRIPTION
    En mode « prive », le tunnel Cloudflare résout le nom privé sur ce PC, avec le résolveur de
    Windows : sans cette ligne, il ne trouve pas companix.

        powershell -ExecutionPolicy Bypass -File .\scripts\hosts.ps1
        powershell -ExecutionPolicy Bypass -File .\scripts\hosts.ps1 -Nom courrier.internal
        powershell -ExecutionPolicy Bypass -File .\scripts\hosts.ps1 -Retirer

    Le fichier hosts appartient à Windows : le script demande les droits d'administrateur (une
    fenêtre de confirmation s'ouvre). Il n'ajoute ou ne retire que sa propre ligne.
#>
param(
    [string]$Nom = "companix.internal",
    [switch]$Retirer
)

$ErrorActionPreference = "Stop"
$Nom = $Nom.Trim().ToLowerInvariant()
if ($Nom -notmatch '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$') {
    Write-Host "[ERREUR] Nom d'hôte invalide : $Nom" -ForegroundColor Red
    exit 2
}
$HostsPath = Join-Path $env:SystemRoot "System32\drivers\etc\hosts"
$Pattern = '^\s*127\.0\.0\.1\s+' + [regex]::Escape($Nom) + '(\s|$)'
$Ansi = [Text.Encoding]::Default
$Wanted = -not $Retirer

function Test-Entry {
    $lines = @([IO.File]::ReadAllLines($HostsPath, $Ansi))
    return (@($lines | Where-Object { $_ -match $Pattern }).Count -gt 0)
}

if ((Test-Entry) -eq $Wanted) {
    if ($Retirer) {
        Write-Host "[ OK ] Aucune ligne à retirer pour $Nom."
    } else {
        Write-Host "[ OK ] $Nom désigne déjà ce PC (fichier hosts)."
    }
    exit 0
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    if ($Retirer) {
        $kept = @([IO.File]::ReadAllLines($HostsPath, $Ansi) | Where-Object { $_ -notmatch $Pattern })
        [IO.File]::WriteAllLines($HostsPath, [string[]]$kept, $Ansi)
    } else {
        $raw = [IO.File]::ReadAllText($HostsPath, $Ansi)
        $prefix = ""
        if (($raw.Length -gt 0) -and (-not $raw.EndsWith("`n"))) { $prefix = "`r`n" }
        [IO.File]::AppendAllText($HostsPath, $prefix + "127.0.0.1 " + $Nom + "    # companix`r`n", $Ansi)
    }
} else {
    Write-Host "Droits d'administrateur demandés pour modifier le fichier hosts : confirmer dans la fenêtre de Windows."
    $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ('"' + $PSCommandPath + '"'), "-Nom", $Nom)
    if ($Retirer) { $arguments += "-Retirer" }
    try {
        Start-Process -FilePath "powershell.exe" -ArgumentList $arguments -Verb RunAs -Wait
    } catch {
        Write-Host "[ERREUR] Droits d'administrateur refusés : le fichier hosts n'a pas été modifié." -ForegroundColor Red
        exit 1
    }
}

if ((Test-Entry) -ne $Wanted) {
    Write-Host "[ERREUR] Le fichier hosts n'a pas été modifié ($HostsPath)." -ForegroundColor Red
    exit 1
}
if ($Retirer) {
    Write-Host "[ OK ] Ligne retirée : $Nom ne désigne plus ce PC." -ForegroundColor Green
} else {
    Write-Host "[ OK ] Ligne ajoutée : 127.0.0.1 $Nom" -ForegroundColor Green
}
exit 0

# Installs the bridge panel for the current user.
#
# SECURITY NOTE: the panel is not signed, so Adobe only loads it when PlayerDebugMode=1.
# That setting lets Premiere load ANY unsigned CEP extension of the current user, not only this
# one. It is set only for the CEP version(s) you choose, and the previous values are saved so
# uninstall_premiere_panel.ps1 restores them exactly.
param(
  # CEP versions to enable. Premiere 2020-2025 use CSXS.9 to CSXS.12.
  [int[]]$CsxsVersions = @(9, 10, 11, 12)
)
$ErrorActionPreference = "Stop"
$src = Join-Path $PSScriptRoot "..\premiere_panel"
$dst = Join-Path $env:APPDATA "Adobe\CEP\extensions\com.creativefixer.bridge"
$dataDir = if ($env:CREATIVE_MCP_DATA) { $env:CREATIVE_MCP_DATA } else { Join-Path $env:USERPROFILE "creative-mcp-data" }
$saved = Join-Path $dataDir "playerdebugmode_before_install.json"

New-Item -ItemType Directory -Force -Path $dst | Out-Null
Copy-Item -Recurse -Force "$src\*" $dst

# Save the previous values once (a re-install must not overwrite the true originals).
if (-not (Test-Path $saved)) {
  New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
  $before = @{}
  foreach ($v in $CsxsVersions) {
    $key = "HKCU:\Software\Adobe\CSXS.$v"
    $val = $null
    if (Test-Path $key) { $val = (Get-ItemProperty -Path $key -Name PlayerDebugMode -ErrorAction SilentlyContinue).PlayerDebugMode }
    $before["$v"] = $val
  }
  $before | ConvertTo-Json | Set-Content -Path $saved -Encoding utf8
}

foreach ($v in $CsxsVersions) {
  $key = "HKCU:\Software\Adobe\CSXS.$v"
  New-Item -Path $key -Force | Out-Null
  New-ItemProperty -Path $key -Name "PlayerDebugMode" -Value "1" -PropertyType String -Force | Out-Null
}
Write-Host "Installed to $dst."
Write-Host "Note: PlayerDebugMode=1 (CSXS $($CsxsVersions -join ', ')) lets Premiere load unsigned extensions."
Write-Host "Run uninstall_premiere_panel.ps1 to remove the panel and restore the previous setting."
Write-Host "Restart Premiere, then open Window > Extensions > Creative Fixer Bridge."

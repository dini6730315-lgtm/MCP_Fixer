# Removes the bridge panel and restores PlayerDebugMode to what it was before install.
$ErrorActionPreference = "Stop"
$dst = Join-Path $env:APPDATA "Adobe\CEP\extensions\com.creativefixer.bridge"
$dataDir = if ($env:CREATIVE_MCP_DATA) { $env:CREATIVE_MCP_DATA } else { Join-Path $env:USERPROFILE "creative-mcp-data" }
$saved = Join-Path $dataDir "playerdebugmode_before_install.json"

if (Test-Path $dst) { Remove-Item -Recurse -Force $dst; Write-Host "Removed $dst" }

if (Test-Path $saved) {
  $before = Get-Content $saved -Raw | ConvertFrom-Json
  foreach ($p in $before.PSObject.Properties) {
    $key = "HKCU:\Software\Adobe\CSXS.$($p.Name)"
    if ($null -eq $p.Value) {
      if (Test-Path $key) { Remove-ItemProperty -Path $key -Name PlayerDebugMode -ErrorAction SilentlyContinue }
    } else {
      New-Item -Path $key -Force | Out-Null
      New-ItemProperty -Path $key -Name PlayerDebugMode -Value $p.Value -PropertyType String -Force | Out-Null
    }
  }
  Remove-Item $saved
  Write-Host "PlayerDebugMode restored to its previous values."
} else {
  Write-Host "No saved PlayerDebugMode values found; registry left unchanged."
  Write-Host "To turn it off by hand: remove PlayerDebugMode under HKCU:\Software\Adobe\CSXS.<version>."
}
Write-Host "Restart Premiere to finish."

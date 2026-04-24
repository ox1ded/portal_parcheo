# Script para aplicar las mejoras del portal de parcheo
# Ejecutar como Administrador desde: c:\portal_parcheo

$ErrorActionPreference = "Stop"
$base = "c:\portal_parcheo"
$src  = "$base\_modified\ui"
$dest = "$base\ui"

$files = @(
    "jobs_viewer_dialog.py",
    "kb_copy_panel.py",
    "kb_batch_dialog.py"
)

Write-Host "=== Portal Parcheo - Aplicando mejoras ===" -ForegroundColor Cyan
Write-Host ""

foreach ($f in $files) {
    $srcPath  = Join-Path $src  $f
    $destPath = Join-Path $dest $f

    if (-not (Test-Path $srcPath)) {
        Write-Host "FALTA archivo fuente: $srcPath" -ForegroundColor Red
        continue
    }

    try {
        Copy-Item -Path $srcPath -Destination $destPath -Force
        Write-Host "OK  $f" -ForegroundColor Green
    } catch {
        Write-Host "ERR $f : $_" -ForegroundColor Red
    }
}

Write-Host ""
Write-Host "Listo. Reinicia la aplicacion para ver los cambios." -ForegroundColor Cyan

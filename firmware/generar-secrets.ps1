# =============================================================================
# Genera secrets.h (en esta misma carpeta) con los certificados del ESP32 para AWS IoT.
#
# Uso (desde la carpeta donde está este archivo):
#   powershell -ExecutionPolicy Bypass -File .\generar-secrets.ps1
#
# Por defecto lee $HOME\Downloads\device-secrets-dev. Si tu carpeta está en
# otro lado:  ... -File .\generar-secrets.ps1 -Carpeta "C:\ruta\device-secrets-dev"
#
# OJO: secrets.h contiene la CLAVE PRIVADA del ESP32. No lo subas a GitHub.
# =============================================================================
param(
    [string]$Carpeta = "$HOME\Downloads\device-secrets-dev",
    [string]$Entorno = "dev"
)
$ErrorActionPreference = "Stop"

$ca   = Join-Path $Carpeta "AmazonRootCA1.pem"
$crt  = Join-Path $Carpeta "esp32.cert.pem"
$key  = Join-Path $Carpeta "esp32.private.key"
$conf = Join-Path $Carpeta "config.env"

foreach ($f in @($ca, $crt, $key, $conf)) {
    if (-not (Test-Path $f)) { throw "No encuentro $f" }
}

$endpoint = (Get-Content $conf | Where-Object { $_ -like "IOT_DATA_ENDPOINT=*" }) -replace "^IOT_DATA_ENDPOINT=", ""
if (-not $endpoint) { throw "No encontre IOT_DATA_ENDPOINT en config.env" }

function Leer($ruta) { (Get-Content $ruta -Raw).Trim() }

$contenido = @"
// Generado por generar-secrets.ps1 - NO SUBIR A GITHUB
#pragma once

#define AWS_ENV "$Entorno"
#define AWS_THING_NAME "smart-hotel-esp32-$Entorno"
#define AWS_IOT_ENDPOINT "$endpoint"

static const char AWS_CERT_CA[] = R"PEM(
$(Leer $ca)
)PEM";

static const char AWS_CERT_CRT[] = R"PEM(
$(Leer $crt)
)PEM";

static const char AWS_CERT_PRIVATE[] = R"PEM(
$(Leer $key)
)PEM";
"@

$destino = Join-Path $PSScriptRoot "secrets.h"
Set-Content -Path $destino -Value $contenido -Encoding ascii
Write-Host "Listo: $destino"
Write-Host "Endpoint: $endpoint"

# =============================================================================
# Smart Hotel IoT - Parte 4 (Hardware) - version PowerShell (Windows)
# Genera los certificados de los dos Things (ESP32 y Raspberry Pi), los adjunta
# a su Thing + IoT Policy, y junta endpoints / ApiUrl / DeviceApiKey.
#
# Requisitos: AWS CLI v2 con el perfil "smart-hotel" ya configurado.
#
# Uso (en la carpeta donde guardaste este archivo):
#   powershell -ExecutionPolicy Bypass -File .\obtener-credenciales-hardware.ps1
#   powershell -ExecutionPolicy Bypass -File .\obtener-credenciales-hardware.ps1 -Entorno qa
#
# OJO: la carpeta que genera tiene CLAVES PRIVADAS. No la subas a GitHub,
#      no la mandes por WhatsApp y no la pegues en ninguna IA.
# =============================================================================
param([string]$Entorno = "dev")
$ErrorActionPreference = "Stop"

$PerfilAws = "smart-hotel"
$Region    = "us-east-1"
$Stack     = "smart-hotel-iot-$Entorno"
$Out       = "device-secrets-$Entorno"

function Invoke-AwsCli {
    $r = & aws.exe --profile $PerfilAws --region $Region @args
    if ($LASTEXITCODE -ne 0) { throw "Fallo: aws $($args -join ' ')" }
    return $r
}

Write-Host "==> Verificando que el perfil '$PerfilAws' funciona..."
Invoke-AwsCli sts get-caller-identity --query Arn --output text

New-Item -ItemType Directory -Force -Path $Out | Out-Null
Set-Content -Path "$Out\.gitignore" -Value "*"

Write-Host "==> Endpoints de IoT Core"
$DataEp = Invoke-AwsCli iot describe-endpoint --endpoint-type iot:Data-ATS --query endpointAddress --output text
$CredEp = Invoke-AwsCli iot describe-endpoint --endpoint-type iot:CredentialProvider --query endpointAddress --output text

Write-Host "==> Outputs del stack $Stack"
$ApiUrl = Invoke-AwsCli cloudformation describe-stacks --stack-name $Stack `
    --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text

Write-Host "==> Leyendo DeviceApiKey de la Lambda smart-hotel-camera-$Entorno"
$DeviceKey = Invoke-AwsCli lambda get-function-configuration --function-name "smart-hotel-camera-$Entorno" `
    --query "Environment.Variables.DEVICE_API_KEY" --output text
if ($DeviceKey -eq "change-me-in-params") {
    Write-Host "    OJO: la key es el valor por defecto 'change-me-in-params' (esta en el repo publico)."
    Write-Host "         Avisale a Edu para que configure una key real."
}

Write-Host "==> Descargando Amazon Root CA 1"
Invoke-WebRequest -Uri "https://www.amazontrust.com/repository/AmazonRootCA1.pem" -OutFile "$Out\AmazonRootCA1.pem"

function New-DeviceCert($Nombre, $Thing, $Policy) {
    if (Test-Path "$Out\$Nombre.cert.pem") {
        Write-Host "    ${Nombre}: ya existe en $Out\, lo salto (no creo otro)."
        return
    }
    Write-Host "    ${Nombre}: comprobando que existe el Thing '$Thing'..."
    Invoke-AwsCli iot describe-thing --thing-name $Thing | Out-Null
    $arn = Invoke-AwsCli iot create-keys-and-certificate --set-as-active `
        --certificate-pem-outfile "$Out\$Nombre.cert.pem" `
        --public-key-outfile      "$Out\$Nombre.public.key" `
        --private-key-outfile     "$Out\$Nombre.private.key" `
        --query certificateArn --output text
    Invoke-AwsCli iot attach-thing-principal --thing-name $Thing --principal $arn | Out-Null
    Invoke-AwsCli iot attach-policy --policy-name $Policy --target $arn | Out-Null
    Set-Content -Path "$Out\$Nombre.cert-arn.txt" -Value $arn
    Write-Host "    ${Nombre}: listo ($arn)"
}

Write-Host "==> Certificados"
New-DeviceCert "esp32"   "smart-hotel-esp32-$Entorno"   "smart-hotel-esp32-policy-$Entorno"
New-DeviceCert "rpi-cam" "smart-hotel-rpi-cam-$Entorno" "smart-hotel-rpi-policy-$Entorno"

@"
# Smart Hotel IoT - valores para hardware ($Entorno)
AWS_REGION=$Region
IOT_DATA_ENDPOINT=$DataEp
IOT_CREDENTIALS_ENDPOINT=$CredEp
API_URL=$ApiUrl
DEVICE_API_KEY=$DeviceKey

# ESP32 (MQTT mTLS :8883)
ESP32_THING_NAME=smart-hotel-esp32-$Entorno
ESP32_CERT=esp32.cert.pem
ESP32_KEY=esp32.private.key

# Raspberry Pi (kvssink iot-certificate)
RPI_THING_NAME=smart-hotel-rpi-cam-$Entorno
RPI_ROLE_ALIAS=smart-hotel-rpi-kvs-alias-$Entorno
KVS_STREAM_NAME=smart-hotel-entrance-cam-$Entorno
RPI_CERT=rpi-cam.cert.pem
RPI_KEY=rpi-cam.private.key

ROOT_CA=AmazonRootCA1.pem
"@ | Set-Content -Path "$Out\config.env"

Write-Host ""
Write-Host "==> Todo quedo en .\$Out\"
Get-ChildItem $Out
Write-Host ""
Get-Content "$Out\config.env"

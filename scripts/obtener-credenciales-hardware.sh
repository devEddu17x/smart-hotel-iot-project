#!/usr/bin/env bash
# =============================================================================
# Smart Hotel IoT — Parte 4 (Hardware)
# Genera los certificados X.509 de los dos Things (ESP32 y Raspberry Pi),
# los adjunta a su Thing + IoT Policy, y junta endpoints / ApiUrl / DeviceApiKey.
#
# Requisitos: AWS CLI v2 con el perfil "smart-hotel" ya configurado (lo que te
# pasó Edu en ~/.aws/credentials) y curl.
#
# Uso:   ./obtener-credenciales-hardware.sh            # entorno dev
#        ./obtener-credenciales-hardware.sh qa         # otro entorno
#
# ⚠️ La carpeta que genera contiene CLAVES PRIVADAS: no la subas a GitHub,
#    no la mandes por WhatsApp y no la pegues en ninguna IA.
# =============================================================================
set -euo pipefail

ENV="${1:-dev}"
PROFILE="${AWS_PROFILE_NAME:-smart-hotel}"
REGION="us-east-1"
STACK="smart-hotel-iot-${ENV}"
OUT="device-secrets-${ENV}"

aws_() { aws --profile "$PROFILE" --region "$REGION" "$@"; }

echo "==> Verificando que el perfil '$PROFILE' funciona..."
aws_ sts get-caller-identity --query Arn --output text

mkdir -p "$OUT"
chmod 700 "$OUT"
# Por si esta carpeta queda dentro de un repo
echo "*" > "$OUT/.gitignore"

echo "==> Endpoints de IoT Core"
DATA_EP=$(aws_ iot describe-endpoint --endpoint-type iot:Data-ATS \
  --query endpointAddress --output text)
CRED_EP=$(aws_ iot describe-endpoint --endpoint-type iot:CredentialProvider \
  --query endpointAddress --output text)

echo "==> Outputs del stack $STACK"
API_URL=$(aws_ cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)

# La DeviceApiKey vive como variable de entorno de la Lambda de cámara.
echo "==> Leyendo DeviceApiKey de la Lambda smart-hotel-camera-${ENV}"
DEVICE_KEY=$(aws_ lambda get-function-configuration --function-name "smart-hotel-camera-${ENV}" \
  --query "Environment.Variables.DEVICE_API_KEY" --output text)
if [ "$DEVICE_KEY" = "change-me-in-params" ]; then
  echo "    ⚠️  La key es el valor por defecto 'change-me-in-params' (está en el repo público)."
  echo "        Avísale a Edu para que configure una key real."
fi

echo "==> Descargando Amazon Root CA 1"
curl -sSf -o "$OUT/AmazonRootCA1.pem" \
  https://www.amazontrust.com/repository/AmazonRootCA1.pem

# -----------------------------------------------------------------------------
# Crea cert + llaves, lo adjunta al Thing y a la Policy.
# Si ya existe el .cert.pem en la carpeta, NO crea otro (evita certs duplicados).
# -----------------------------------------------------------------------------
create_cert() {
  local name="$1" thing="$2" policy="$3"
  if [ -f "$OUT/${name}.cert.pem" ]; then
    echo "    $name: ya existe en $OUT/, lo salto."
    return
  fi
  echo "    $name: comprobando que existe el Thing '$thing'..."
  aws_ iot describe-thing --thing-name "$thing" >/dev/null
  local arn
  arn=$(aws_ iot create-keys-and-certificate --set-as-active \
    --certificate-pem-outfile "$OUT/${name}.cert.pem" \
    --public-key-outfile      "$OUT/${name}.public.key" \
    --private-key-outfile     "$OUT/${name}.private.key" \
    --query certificateArn --output text)
  aws_ iot attach-thing-principal --thing-name "$thing" --principal "$arn"
  aws_ iot attach-policy --policy-name "$policy" --target "$arn"
  echo "$arn" > "$OUT/${name}.cert-arn.txt"
  chmod 600 "$OUT/${name}.private.key"
  echo "    $name: listo ($arn)"
}

echo "==> Certificados"
create_cert "esp32"   "smart-hotel-esp32-${ENV}"   "smart-hotel-esp32-policy-${ENV}"
create_cert "rpi-cam" "smart-hotel-rpi-cam-${ENV}" "smart-hotel-rpi-policy-${ENV}"

cat > "$OUT/config.env" <<EOF
# Smart Hotel IoT — valores para hardware (${ENV})
AWS_REGION=${REGION}
IOT_DATA_ENDPOINT=${DATA_EP}
IOT_CREDENTIALS_ENDPOINT=${CRED_EP}
API_URL=${API_URL}
DEVICE_API_KEY=${DEVICE_KEY}

# ESP32 (MQTT mTLS :8883)
ESP32_THING_NAME=smart-hotel-esp32-${ENV}
ESP32_CERT=esp32.cert.pem
ESP32_KEY=esp32.private.key

# Raspberry Pi (kvssink iot-certificate)
RPI_THING_NAME=smart-hotel-rpi-cam-${ENV}
RPI_ROLE_ALIAS=smart-hotel-rpi-kvs-alias-${ENV}
KVS_STREAM_NAME=smart-hotel-entrance-cam-${ENV}
RPI_CERT=rpi-cam.cert.pem
RPI_KEY=rpi-cam.private.key

ROOT_CA=AmazonRootCA1.pem
EOF

echo
echo "==> Todo quedó en ./$OUT/"
ls -l "$OUT"
echo
cat "$OUT/config.env"

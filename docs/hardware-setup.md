# Hardware setup (part 4)

How the devices in `docs/integration-hardware.md` were connected to the `dev` environment.

## 1. Device certificates

Run once from a machine with the `smart-hotel` AWS CLI profile:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\obtener-credenciales-hardware.ps1   # Windows
./scripts/obtener-credenciales-hardware.sh                                             # Linux/macOS
```

It creates `device-secrets-<env>/` with the X.509 certificate and private key of both Things
(`smart-hotel-esp32-<env>`, `smart-hotel-rpi-cam-<env>`), attaches them to their Thing and IoT Policy,
downloads `AmazonRootCA1.pem` and writes `config.env` with the IoT endpoints, `ApiUrl` and `DeviceApiKey`.
The folder is git-ignored. AWS does not let you download a private key again, so back it up.

## 2. ESP32 DevKit (`firmware/`)

- `firmware.ino`: original local firmware (FSM, RFID, garage, door, lights, local web).
- `aws_iot.ino`: AWS IoT Core over MQTT/TLS (port 8883). Local operation does not depend on it.
  - Shadow `lights` (`"201"`, `"301"`, `"401"` = firmware departments 1, 2, 3) and `garage`
    (`Cerrada` | `Abierta` | `opening` | `closing`).
  - Subscribes to `building/<env>/commands/{garage,door,alarm}`. Garage/door commands older than 60 s are ignored.
  - Publishes `RFID_ACCESS`, `DOOR_FORCED` and `ALARM_CLEARED` to `building/<env>/events`, and telemetry every 5 s
    (or on change) to `building/<env>/telemetry`.
  - A remote door `open` follows the same flow as a valid RFID card, so it does not trigger the intrusion alarm.

Build:
1. `cd firmware; powershell -ExecutionPolicy Bypass -File .\generar-secrets.ps1` (creates the git-ignored `secrets.h`;
   see `secrets.example.h`).
2. Libraries: PubSubClient, ArduinoJson 7, LiquidCrystal I2C, MFRC522, ESP32Servo.
3. Set `ssid`/`password` in `firmware.ino`, board "ESP32 Dev Module", upload.

Manual test with the CLI:

```powershell
'{"action":"open","userId":"test"}' | Set-Content cmd.json -Encoding ascii
aws iot-data publish --topic building/dev/commands/garage --cli-binary-format raw-in-base64-out --payload file://cmd.json --profile smart-hotel --region us-east-1
```

Known limitation: authorized RFID cards are still hardcoded in `firmware.ino`; cards registered through
`/rfid-cards` are not synced to the device yet.

## 3. Raspberry Pi Zero W + USB webcam (`raspberry/`)

Raspberry Pi OS Lite 32-bit (Debian 13). The webcam only outputs YUYV 640x480, which goes straight into the
hardware encoder (`v4l2h264enc`).

```bash
sudo apt install -y git cmake build-essential pkg-config tmux v4l-utils libssl-dev libcurl4-openssl-dev \
  liblog4cplus-dev libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev gstreamer1.0-tools \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad

# 512 MB RAM: add swap before building
sudo fallocate -l 1G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile

git clone --depth 1 https://github.com/awslabs/amazon-kinesis-video-streams-producer-sdk-cpp.git
cd amazon-kinesis-video-streams-producer-sdk-cpp && mkdir -p build && cd build
# GCC 14 turns these warnings into errors; the C flags are required on Debian 13
cmake .. -DBUILD_GSTREAMER_PLUGIN=ON -DBUILD_DEPENDENCIES=OFF -DALIGNED_MEMORY_MODEL=ON \
  -DCMAKE_C_FLAGS="-D_GNU_SOURCE -Wno-error=implicit-function-declaration -Wno-error=incompatible-pointer-types -Wno-error=int-conversion"
make -j1
```

Then copy `stream-kvs.sh` and `kvs_log_configuration` to the home folder, the rpi-cam files of
`device-secrets-dev/` to the Pi, and install the service:

```bash
sudo cp kvs-cam.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now kvs-cam
journalctl -u kvs-cam -f
```

Check the stream from any machine with the CLI profile:

```powershell
$ep = aws kinesisvideo get-data-endpoint --stream-name smart-hotel-entrance-cam-dev --api-name GET_HLS_STREAMING_SESSION_URL --profile smart-hotel --region us-east-1 --query DataEndpoint --output text
aws kinesis-video-archived-media get-hls-streaming-session-url --endpoint-url $ep --stream-name smart-hotel-entrance-cam-dev --playback-mode LIVE --profile smart-hotel --region us-east-1 --query HLSStreamingSessionURL --output text
```

## 4. ESP32-CAM (`esp32cam/`)

`esp32cam.ino` takes a JPEG every 60 s and uploads it with `POST /camera/snapshots/upload-url` + `PUT` to S3.
Fill in Wi-Fi and `DEVICE_KEY`, board "AI Thinker ESP32-CAM", PSRAM enabled.

Note: `DeviceApiKey` is not passed from `template.yaml` to `ApiStack`, so it is still the default
`change-me-in-params`.

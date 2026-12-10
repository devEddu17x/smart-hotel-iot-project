# 10.4 Documentación técnica y 11. Anexos

> **Nota de numeración**: En `INFORME IOT.docx`, la bibliografía termina en la sección `10. Bibliografía` (`4. Documentación técnica` vacío) y salta a `12. Anexos`. Se recomienda corregir `12. Anexos` a **`11. Anexos`** al pegar este contenido en Word.

---

## 10.4 Documentación técnica

Amazon Web Services. (s. f.). *AWS IoT Core — Guía para desarrolladores*. https://docs.aws.amazon.com/iot/latest/developerguide/

Amazon Web Services. (s. f.). *AWS Serverless Application Model (AWS SAM) — Guía para desarrolladores*. https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/

Amazon Web Services. (s. f.). *Amazon Kinesis Video Streams — Guía para desarrolladores (Producer SDK C++ y HLS)*. https://docs.aws.amazon.com/kinesisvideostreams/latest/dg/

Amazon Web Services. (s. f.). *Amazon Cognito — Guía para desarrolladores (User Pools e Identity Pools)*. https://docs.aws.amazon.com/cognito/latest/developerguide/

Amazon Web Services. (s. f.). *Amazon API Gateway (HTTP APIs) y AWS Lambda — Documentación técnica*. https://docs.aws.amazon.com/apigateway/latest/developerguide/

Amazon Web Services. (s. f.). *Amazon DynamoDB, Amazon S3 y Amazon CloudFront (Origin Access Control) — Documentación técnica*. https://docs.aws.amazon.com/

Espressif Systems. (2024). *Arduino-ESP32 Documentation & ESP32-CAM (OV2640) Camera Driver*. https://docs.espressif.com/projects/arduino-esp32/

GStreamer Project. (s. f.). *GStreamer Documentation (`v4l2src`, `v4l2h264enc`, `h264parse`)*. https://gstreamer.freedesktop.org/documentation/

Meta Open Source. (2025). *React Documentation (v19) & Vite Build Tool*. https://react.dev/

---

## 11. Anexos

### Anexo A: Código completo e índice de repositorios

Debido a la extensión modular del sistema (firmware embebido, infraestructura como código, funciones Lambda y aplicación web), el código fuente completo se encuentra versionado en dos repositorios públicos/privados de GitHub y organizado de la siguiente manera:

- **Repositorio principal (Hardware, Firmware, Raspberry Pi e Infraestructura AWS)**: `devEddu17x/smart-hotel-iot-project`
- **Repositorio de la aplicación web (Frontend React + TypeScript)**: `albaM15/cindycomplex-iot`

| Módulo | Ruta del archivo | Responsabilidad principal |
| :--- | :--- | :--- |
| **ESP32 (Local)** | `firmware/firmware.ino` | Máquina de estados finitos (FSM), lectura RFID RC522, sensor magnético, LCD I2C, buzzer PWM, servo puerta, motor paso a paso cochera, relés de luces y servidor HTTP local de respaldo. |
| **ESP32 (Nube)** | `firmware/aws_iot.ino` | Conexión MQTT mTLS (puerto 8883) con AWS IoT Core, sincronización *Device Shadow* (`desired`/`reported`), publicación de telemetría (5 s) y eventos, y recepción de comandos remotos validados por timestamp. |
| **ESP32-CAM** | `esp32cam/esp32cam.ino` | Captura periódica JPEG (OV2640) cada 60 s, solicitud de *Presigned URL* con `X-Device-Key` y carga directa por `PUT` hacia Amazon S3. |
| **Raspberry Pi** | `raspberry/stream-kvs.sh`<br>`raspberry/kvs-cam.service` | Pipeline GStreamer (`v4l2src → v4l2h264enc → kvssink`) con autenticación X.509 vía *IoT RoleAlias* y arranque automático con `systemd`. |
| **Infraestructura AWS** | `infra/template.yaml`<br>`infra/stacks/{data,auth,iot,media,api,web}.yaml` | Definición declarativa SAM/CloudFormation en 6 *Nested Stacks* parametrizados por entorno (`dev`, `qa`, `prod`). |
| **Backend (Lambdas)** | `infra/src/lambdas/{commands,camera,users,iot_attach}/handler.py`<br>`infra/src/cognito/pre_token_generation.py` | API REST de comandos validados, URLs HLS/S3 de cámara, CRUD de usuarios/tarjetas/eventos, asociación idempotente de *IoT Policy* e inyección del claim `department` en Cognito. |
| **Frontend Web** | `apps/cindycomplex-iot/src/` (`services/cognito.ts`, `services/api.ts`, `services/mqtt.ts`, `services/sigv4.ts`, `context/AppContext.tsx`, `pages/*.tsx`) | SPA React + TypeScript: autenticación Cognito, peticiones REST con refresco de JWT, cliente MQTT over WSS (SigV4 solo lectura), reproductor HLS (`hls.js`) y galería de capturas. |

> **[OPCIONAL PARA WORD: Si el docente exige anexar listados de código impresos, adjuntar como subanexos el contenido de `firmware/aws_iot.ino`, `esp32cam/esp32cam.ino`, `raspberry/stream-kvs.sh` e `infra/template.yaml`, o incluir el enlace directo a los repositorios.]**

---

### Anexo B: Diagramas electrónicos y tabla maestra de conexiones

Los esquemas gráficos completos se encuentran detallados en la **Sección 4.4 (Diagramas)**:
- **E-01**: Diagrama de control y alimentación del ESP32 DevKit V1.
- **E-02**: Circuitos de iluminación independiente por departamento (`K1`–`K3`, resistencias `R1`–`R15` de 330 Ω y LEDs `D1`–`D15`).
- **E-03**: Plano de distribución de puntos de luz por piso (`36 × 48 cm`, puntos `L1`–`L5`).

#### Tabla maestra de pinout — ESP32 DevKit V1 (Controlador principal)

| Periférico | Pin del módulo | GPIO ESP32 | Alimentación | Notas técnicas |
| :--- | :--- | :--- | :--- | :--- |
| **Pantalla LCD 16×2 I2C** | SDA / SCL | GPIO 21 / GPIO 22 | 5 V / GND | Bus I2C, dirección `0x27` |
| **Lector RFID RC522** | SS / SCK / MOSI / MISO / RST | GPIO 5 / 18 / 23 / 19 / 4 | **3.3 V** / GND | Bus SPI (no alimentar a 5 V) |
| **Sensor magnético (Reed)** | Señal / GND | GPIO 27 | GND | `INPUT_PULLUP` (`LOW` = cerrada, `HIGH` = abierta) |
| **Buzzer pasivo** | Señal PWM / GND | GPIO 13 | GND | Tonos diferenciados por frecuencia |
| **Servomotor SG90 (Puerta)** | Señal PWM | GPIO 25 | 5 V / GND común | `0°` cerrado, `90°` abierto (3 s) |
| **Driver ULN2003 (Cochera)** | IN1 / IN2 / IN3 / IN4 | GPIO 14 / 12 / 16 / 17 | 5 V / GND común | Motor `28BYJ-48` (24 s subir / 23 s bajar) |
| **Relé Luz Dpto. 1 (201)** | IN1 (`K1`) | GPIO 26 | 5 V / GND | Lógica activa en nivel bajo (`LOW` = ON) |
| **Relé Luz Dpto. 2 (301)** | IN2 (`K2`, marca roja) | GPIO 32 | 5 V / GND | Lógica activa en nivel bajo (`LOW` = ON) |
| **Relé Luz Dpto. 3 (401)** | IN3 (`K3`, marca verde) | GPIO 33 | 5 V / GND | Lógica activa en nivel bajo (`LOW` = ON) |

#### Tabla de conexiones — Nodos de videovigilancia

| Dispositivo | Conexión física | Alimentación | Función |
| :--- | :--- | :--- | :--- |
| **ESP32-CAM (AI-Thinker)** | Sensor OV2640 integrado + base `ESP32-CAM-MB` | 5 V por micro-USB | Capturas JPEG periódicas a S3 |
| **Raspberry Pi Zero W** | Webcam USB conectada vía adaptador OTG (`/dev/video0`) | 5 V por micro-USB (`PWR IN`) | Transmisión continua H.264 a KVS |

---

### Anexo C: Configuración del servidor y despliegue en la nube

#### 1. Despliegue de la infraestructura y backend en AWS (SAM)

La infraestructura se despliega por entorno (`dev`, `qa`, `prod`) utilizando el perfil configurado en `infra/samconfig.toml`:

```bash
cd infra
sam build
sam deploy --config-env dev
```

Salidas principales del stack desplegado en el entorno `dev` (`smart-hotel-iot-dev`, región `us-east-1`):

| Output | Valor (`dev`) |
| :--- | :--- |
| `WebUrl` | `https://d21qnz83sjm0nq.cloudfront.net` |
| `ApiUrl` | `https://8xwq2q4ldb.execute-api.us-east-1.amazonaws.com/dev` |
| `UserPoolId` | `us-east-1_JTCAcQ6P1` |
| `IdentityPoolId` | `us-east-1:2ba5cb98-2052-4685-b393-4b6b63dd0ea8` |
| `ThingName` | `smart-hotel-esp32-dev` |
| `KvsStreamName` | `smart-hotel-entrance-cam-dev` |
| `EventsTableName` | `smart-hotel-events-dev` |
| `RfidCardsTableName` | `smart-hotel-rfid-cards-dev` |
| `UsersTableName` | `smart-hotel-users-dev` |

#### 2. Compilación y publicación de la aplicación web (S3 + CloudFront)

El frontend toma las variables de entorno en `apps/cindycomplex-iot/.env.local` (`VITE_ENV`, `VITE_AWS_REGION`, `VITE_USER_POOL_ID`, `VITE_USER_POOL_CLIENT_ID`, `VITE_IDENTITY_POOL_ID`, `VITE_API_URL`, `VITE_IOT_ENDPOINT`) y se publica mediante:

```bash
cd apps/cindycomplex-iot
npm run build
aws s3 sync dist s3://smart-hotel-web-dev-933714557798 --delete --profile smart-hotel --region us-east-1
aws cloudfront create-invalidation --distribution-id E1XPZ6NHFE4QY5 --paths '/*' --profile smart-hotel
```

#### 3. Configuración del servicio de cámara en Raspberry Pi Zero W

En la Raspberry Pi (Raspbian 13 / Trixie, usuario `alba_rasp`):
1. **Red Wi-Fi**: perfil gestionado en `/etc/NetworkManager/system-connections/` con permisos `600` (`root:root`) y `autoconnect=true`.
2. **Certificados IoT**: ubicados en `/home/alba_rasp/device-secrets-dev/` (`AmazonRootCA1.pem`, `rpi-cam.cert.pem`, `rpi-cam.private.key`).
3. **Servicio automático `systemd`** (`/etc/systemd/system/kvs-cam.service`):
   ```bash
   sudo systemctl enable --now kvs-cam.service
   sudo systemctl status kvs-cam.service
   journalctl -u kvs-cam.service -n 50 --no-pager
   ```

---

### Anexo D: Manual de usuario

#### 1. Acceso al sistema web
1. Abrir un navegador basado en Chromium (Google Chrome, Microsoft Edge o Brave) e ingresar a la URL segura del edificio: `https://d21qnz83sjm0nq.cloudfront.net`.
2. Iniciar sesión con el **correo electrónico** y **contraseña** registrados en Amazon Cognito. Si es el primer ingreso con contraseña temporal, el sistema solicitará definir una contraseña definitiva (mínimo 8 caracteres, incluyendo mayúscula, minúscula y número).
3. Al ingresar por primera vez, el sistema vinculará la cuenta con el departamento asignado (`201`, `301` o `401`).

#### 2. Panel de Control (vista principal)
Desde la pestaña **Control** el residente visualiza y opera en tiempo real:
- **Indicador de conexión en vivo** (parte inferior izquierda): muestra *Conectado* cuando el canal MQTT over WSS está activo recibiendo telemetría del ESP32.
- **Tarjetas de estado en vivo**: estado del controlador, seguridad de la puerta principal (*Cerrada / Abierta / Alarma*) e intensidad de señal Wi-Fi (`RSSI` en dBm).
- **Iluminación del departamento**: interruptor para encender o apagar las luces correspondientes únicamente al departamento del residente autenticado.
- **Puerta principal**: botón **Abrir puerta** para accionar remotamente el servomotor durante 3 segundos sin disparar la alarma.
- **Cochera común**: botones **Abrir**, **Detener** y **Cerrar** para operar el portón paso a paso (el sistema bloquea comandos contradictorios mientras el portón está en movimiento).
- **Alarma de intrusión**: si se detecta una apertura forzada, aparece una alerta visual inmediata junto con el botón **Silenciar alarma**.

#### 3. Videovigilancia (pestaña Cámara)
- **Entrada principal (en vivo)**: reproduce el flujo continuo de la webcam de la Raspberry Pi mediante HLS. La sesión se renueva automáticamente antes de los 5 minutos y cuenta con el botón **Reconectar**.
- **Capturas recientes**: galería con las últimas 20 fotografías tomadas por la ESP32-CAM. Al hacer clic en cualquier miniatura se abre en vista ampliada (*lightbox*).

#### 4. Historial de Eventos y Tarjetas RFID
- **Eventos**: muestra en orden cronológico inverso los accesos con tarjeta (autorizados y denegados), aperturas forzadas, silenciamientos de alarma y comandos remotos de luces o cochera.
- **Tarjetas RFID**: permite consultar las credenciales registradas para el departamento, registrar una nueva tarjeta indicando su `UID` hexadecimal y etiqueta descriptiva, o eliminar una tarjeta extraviada.
- **Perfil**: permite actualizar el nombre visible del residente y cerrar sesión de forma segura.

#### 5. Uso físico en la maqueta y modo sin Internet
- **Ingreso con tarjeta/llavero RFID**: acercar la credencial a menos de 3 cm del lector frontal. Si está autorizada, la pantalla LCD muestra el mensaje de bienvenida, suena el tono aprobatorio y la puerta se desbloquea automáticamente durante 3 segundos.
- **Alarma por puerta forzada**: si la puerta se abre sin validación previa, se activa la sirena y el aviso de alerta en la LCD; para desactivarla, acercar una tarjeta autorizada o usar el botón *Silenciar alarma* en la web.
- **Contingencia sin Internet**: ante una caída de Internet, las tarjetas RFID, la detección de intrusión, la alarma y el servomotor continúan funcionando normalmente. Adicionalmente, puede conectarse a la red Wi-Fi local de respaldo **`Edificio-Inteligente`** (contraseña `12345678`) para operar desde el panel web embebido del ESP32.

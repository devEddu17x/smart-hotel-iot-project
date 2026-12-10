# Guía Completa de Arquitectura, Conexiones AWS y Código — Smart Hotel IoT

Esta guía explica **de forma clara y paso a paso** cómo funciona todo el proyecto por dentro: qué hace cada archivo de código, cómo se comunican el hardware (`.ino` y Raspberry Pi), la infraestructura en AWS, el backend (Lambdas) y el frontend web (React).

---

## 1. Vista panorámica: los 4 bloques del sistema

Piensa en el sistema como **4 piezas que se hablan por reglas muy claras**:

1. **La Maqueta (Hardware / Borde)**:
   - **ESP32 principal** (`firmware/firmware.ino` + `firmware/aws_iot.ino`): el cerebro físico (puerta, RFID, sensor magnético, buzzer, servo, cochera y luces de los 3 pisos).
   - **ESP32-CAM** (`esp32cam/esp32cam.ino`): toma una foto cada 60 segundos y la sube a S3.
   - **Raspberry Pi Zero W** (`raspberry/stream-kvs.sh`): transmite video en vivo H.264 hacia Kinesis Video Streams.
2. **La Infraestructura AWS (`infra/template.yaml` + `infra/stacks/*.yaml`)**:
   - Define todos los servicios en la nube como código (AWS SAM / CloudFormation).
3. **El Backend (`infra/src/lambdas/*` y `infra/src/cognito/*`)**:
   - Funciones Python (AWS Lambda) que validan quién eres, qué departamento tienes (`201`, `301`, `401`) y ejecutan reglas de negocio.
4. **El Frontend Web (`apps/cindycomplex-iot/`)**:
   - Aplicación React + TypeScript alojada en S3 + CloudFront que usa **dos canales** hacia AWS: **HTTPS REST** (para mandar órdenes y pedir datos) y **MQTT over WebSockets** (para recibir telemetría y alertas en vivo).

```mermaid
flowchart LR
    ESP32["ESP32<br/>firmware.ino + aws_iot.ino"] <-->|"MQTT mTLS (8883)<br/>Certificado X.509"| IOT["AWS IoT Core<br/>(Broker + Shadow + Rule)"]
    ESPCAM["ESP32-CAM<br/>esp32cam.ino"] -->|"1. POST upload-url (X-Device-Key)<br/>2. PUT JPEG directo"| S3["Amazon S3<br/>(Snapshots)"]
    RPI["Raspberry Pi Zero W<br/>stream-kvs.sh"] -->|"GStreamer kvssink<br/>Certificado X.509 + RoleAlias"| KVS["Kinesis Video Streams<br/>(HLS .m3u8)"]

    IOT -->|"EventsToDynamoRule"| DDB["DynamoDB<br/>(Events, RfidCards, Users)"]
    WEB["Frontend React<br/>(CloudFront + S3)"] <-->|"HTTPS + JWT Cognito"| API["API Gateway HTTP v2<br/>+ Lambdas Python"]
    API <--> IOT
    API <--> DDB
    API -->|"URLs firmadas"| KVS
    API -->|"URLs firmadas"| S3
    WEB <-->|"MQTT over WSS (443)<br/>SigV4 — Solo lectura"| IOT
    WEB -->|"Login + Tokens"| COG["Amazon Cognito<br/>User Pool + Identity Pool"]
```

---

## 2. Infraestructura en AWS (`infra/`)

Todo está escrito como **Infraestructura como Código (IaC)** con **AWS SAM** usando **Nested Stacks** (un stack raíz que crea 6 stacks hijos ordenados por responsabilidad).

### Archivo raíz: `infra/template.yaml`
Orquesta los 6 stacks y pasa los *Outputs* de uno como *Parameters* del siguiente. Recibe el parámetro `Environment` (`dev`, `qa` o `prod`) para que todos los nombres lleven sufijo `-dev`, `-qa` o `-prod` y los entornos no choquen entre sí (configurado en `infra/samconfig.toml`).

### Los 6 Nested Stacks (`infra/stacks/`)

| Archivo | Qué crea en AWS | Para qué sirve |
| :--- | :--- | :--- |
| **`data.yaml`** | 3 tablas DynamoDB (`PAY_PER_REQUEST`):<br>• `smart-hotel-events-{env}` (PK `buildingId`, SK `timestamp`, TTL 30 días)<br>• `smart-hotel-rfid-cards-{env}` (PK `cardUid`, GSI `DepartmentIndex`)<br>• `smart-hotel-users-{env}` (PK `userId`, GSI `DepartmentIndex`) | Guardar el historial de eventos, las tarjetas RFID por departamento y el perfil/departamento de cada usuario. |
| **`auth.yaml`** | • **Cognito User Pool** (`smart-hotel-users-{env}`)<br>• **Lambda Trigger** `PreTokenGeneration`<br>• **Cognito Identity Pool** (`smart_hotel_identity_{env}`) + **IAM Role** autenticado | El **User Pool** gestiona usuarios/contraseñas y emite tokens **JWT**.<br>El **Identity Pool** cambia ese JWT por **credenciales temporales de AWS** (`AccessKeyId`, `SecretKey`, `SessionToken`) para conectar el navegador a IoT Core por WebSocket. |
| **`iot.yaml`** | • Thing `smart-hotel-esp32-{env}` + `Esp32IoTPolicy`<br>• `MobileIoTPolicy` (para Web/Android, solo lectura)<br>• `EventsToDynamoRule` (TopicRule SQL)<br>• Thing `smart-hotel-rpi-cam-{env}` + `RaspberryPiKvsRole` + `RaspberryPiKvsRoleAlias` + `RaspberryPiIoTPolicy` | Define la identidad y permisos MQTT de cada dispositivo. La regla `EventsToDynamoRule` escucha `building/{env}/events` y guarda automáticamente cada mensaje en DynamoDB sin necesitar una Lambda intermedia. |
| **`media.yaml`** | • Stream KVS `smart-hotel-entrance-cam-{env}` (`video/h264`, retención 2h en `dev`, 24h en `prod`)<br>• Bucket S3 privado `smart-hotel-snapshots-{env}-{account}` (cifrado AES256, borra fotos a los 3 días en `dev` / 30 en `prod`) | Almacenamiento temporal de video en vivo y capturas JPEG de las dos cámaras. |
| **`api.yaml`** | • **API Gateway HTTP API v2** con CORS y `CognitoJwtAuthorizer` por defecto<br>• 4 Lambdas Python 3.12 (`commands`, `camera`, `users`, `iot_attach`) | Expone los endpoints REST seguros que consume la web (y el endpoint de upload para la ESP32-CAM). |
| **`web.yaml`** | • Bucket S3 privado `smart-hotel-web-{env}-{account}`<br>• **CloudFront** con **OAC** (*Origin Access Control*) y redirección de errores `403/404 → /index.html` | Sirve la SPA de React por HTTPS de forma segura (el bucket S3 no es público; solo CloudFront puede leerlo). La redirección a `index.html` permite que funcionen las rutas de React Router. |

---

## 3. Backend: qué hace cada Lambda (`infra/src/`)

Todas están en Python 3.12 usando `boto3`.

### 1. `infra/src/cognito/pre_token_generation.py`
- **Cuándo corre**: automáticamente cada vez que un usuario inicia sesión o renueva su token en Cognito.
- **Qué hace**: busca el `sub` (ID del usuario) en `UsersTable` y, si tiene `departmentId` (`"201"`, `"301"` o `"401"`), inyecta el claim `"department"` dentro del JWT. Así las Lambdas saben de qué departamento es el usuario sin hacer consultas extra.

### 2. `infra/src/lambdas/commands/handler.py` (`smart-hotel-commands-{env}`)
Controla todo lo físico del edificio:
- `GET /state`: lee el **Device Shadow** del ESP32 (`iot_data.get_thing_shadow`) y devuelve `reported` y `desired`.
- `POST /commands/lights` (`{"state": true/false}`):
  - Resuelve el departamento del usuario (del JWT o de `UsersTable`). Si no tiene departamento → `403`.
  - **No publica a un tópico normal**: actualiza el **Device Shadow** (`state.desired.lights[departmentId] = state`). ¿Por qué? Porque si el ESP32 estaba sin Internet, al reconectarse AWS le entregará ese cambio pendiente.
  - Registra `LIGHT_CMD` en DynamoDB (`EventsTable`).
- `POST /commands/garage` (`{"action": "open" | "close" | "stop"}`):
  - Si es `open` o `close`, revisa primero el Shadow para evitar enviar otra orden si ya está moviéndose (`409 Conflict`).
  - Publica en el tópico `building/{env}/commands/garage` con `qos=1` y timestamp `ts`.
  - Registra `GARAGE_CMD` en DynamoDB.
- `POST /commands/door` (`{"action": "open"}`): publica en `building/{env}/commands/door` y registra `DOOR_CMD`.
- `POST /commands/alarm` (`{"action": "silence"}`): publica en `building/{env}/commands/alarm` y registra `ALARM_CMD`.

### 3. `infra/src/lambdas/camera/handler.py` (`smart-hotel-camera-{env}`)
- `GET /camera/stream`: pide a KVS el `DataEndpoint` y luego llama `get_hls_streaming_session_url(PlaybackMode="LIVE", Expires=300)` devolviendo `{"hlsUrl": "https://...m3u8"}`. Si la Raspberry no está transmitiendo, KVS lanza `ResourceNotFoundException` y la Lambda responde `404 {"error": "No live video available"}`.
- `GET /camera/snapshots`: lista los últimos 20 objetos en `snapshots/` del bucket S3 y genera para cada uno una *Presigned URL* válida por 300 segundos.
- `POST /camera/snapshots/upload-url` (**sin autorizador Cognito**, porque la llama la ESP32-CAM): verifica la cabecera `X-Device-Key` contra `DEVICE_API_KEY` y devuelve una *Presigned URL* de `PUT` válida por 60 segundos para subir `snapshots/YYYYMMDDTHHMMSSZ.jpg`.

### 4. `infra/src/lambdas/users/handler.py` (`smart-hotel-users-{env}`)
- `GET /departments` (público): muestra qué departamentos (`201`, `301`, `401`) están disponibles.
- `POST /me/department`: asigna un departamento al usuario usando una **transacción atómica de DynamoDB** (`transact_write_items` con un ítem `department-lock#<id>`) para impedir que dos usuarios tomen el mismo departamento al mismo tiempo.
- `GET /me` y `PUT /me`: leer/actualizar nombre del residente (bloquea cambios manuales de `departmentId` con `403`).
- `GET /rfid-cards`, `POST /rfid-cards`, `DELETE /rfid-cards/{cardUid}`: CRUD de tarjetas RFID filtrado estrictamente al departamento del usuario.
- `GET /events`: consulta los eventos del edificio (`buildingId = "main"`, orden descendente por `timestamp`, `limit` 1–150, por defecto 80).
  - **Administrador**: ve todo (admite filtros `type`, `departmentId`, `userId`).
  - **Residente**: solo eventos **desde que se creó su cuenta** (`createdAt` en UsersTable) y solo de tres tipos:
    puerta principal (`DOOR_CMD`, `DOOR_LOCAL`, `RFID_ACCESS` permitido), cochera (`GARAGE_CMD`, `GARAGE_LOCAL`)
    y la luz de **su** departamento (`LIGHT_CMD`, `LIGHT_LOCAL`). Si la puerta o la cochera las movió otra persona,
    el evento llega **sin** nombre, correo, departamento, tarjeta ni fotos. Alertas (`DOOR_FORCED`, `ALARM_*`),
    tarjetas denegadas y auditoría (`USER_*`, `RFID_CARD_*`) son solo para administradores.
    La app Android aplica la misma regla a los eventos en vivo de MQTT (`EventVisibility`).
- `GET /me`: además de nombre, departamento y rol, devuelve `createdAt` (fecha de creación de la cuenta).

### 5. `infra/src/lambdas/iot_attach/handler.py` (`smart-hotel-iot-attach-{env}`)
- `POST /iot/attach-policy`: toma el ID token del header `Authorization: Bearer <token>`, obtiene el `IdentityId` del usuario en Cognito Identity Pool y ejecuta `iot.attach_policy(policyName=MobileIoTPolicy, target=identity_id)`.
- **Por qué es obligatorio**: en AWS IoT Core, para conectar por WebSocket desde un navegador **no basta** con el rol IAM del Identity Pool; AWS también exige que el `IdentityId` tenga una *IoT Policy* adjunta. Es idempotente (si ya la tiene, no pasa nada).

---

## 4. El código del Hardware (`.ino` y Raspberry Pi)

### A. ESP32 principal: `firmware/firmware.ino` + `firmware/aws_iot.ino` + `firmware/secrets.h`

En Arduino IDE, `firmware.ino` y `aws_iot.ino` se compilan juntos como un solo programa en el ESP32:

1. **`firmware/secrets.h`** (ignorado por Git, generado por `scripts/obtener-credenciales-hardware.*`):
   - Contiene `WIFI_SSID`, `WIFI_PASSWORD`, `AWS_ENV`, `AWS_THING_NAME`, `AWS_IOT_ENDPOINT` y los 3 PEM: `AWS_CERT_CA` (Amazon Root CA 1), `AWS_CERT_CRT` (certificado del ESP32) y `AWS_CERT_PRIVATE` (llave privada).
2. **`firmware/firmware.ino`** (lógica local autónoma de la maqueta):
   Es el programa principal del ESP32 y controla **todo el hardware en tiempo real sin usar `delay()` largos** (usa `millis()` y `micros()`):
   - **Mapa de pines**: LCD I2C (`GPIO 21/22`, dir. `0x27`), RC522 SPI (`GPIO 5, 18, 23, 19, 4`), reed switch (`GPIO 27`, `INPUT_PULLUP`), buzzer pasivo (`GPIO 13`), servo puerta (`GPIO 25`, `0°` cerrado / `90°` abierto), ULN2003 cochera (`GPIO 14, 12, 16, 17`) y relés de luces (`GPIO 26, 32, 33`, **Active-LOW**: `LOW` enciende, `HIGH` apaga).
   - **Whitelist RFID local (`RESIDENTES[]`)**: guarda los UIDs de 4 bytes de los 3 departamentos (`Dpto. 1`, `Dpto. 2`, `Dpto. 3`) y escanea el lector RC522 cada **70 ms** (`INTERVALO_RFID_MS`). Cada lectura válida o inválida llama a `awsEventoRFID()` en `aws_iot.ino`.
   - **Máquina de Estados Finitos (FSM)**:
     - `ESTADO_CERRADO`: puerta cerrada vigilando RFID y sensor magnético (con antirrebote / *debounce* de **50 ms**).
     - `ESTADO_ACCESO_PERMITIDO`: tarjeta válida (o comando remoto) → abre el servomotor a `90°` por **3 s** y habilita una ventana de **6 s** (`DURACION_VENTANA_ACCESO_MS`) para pasar.
     - `ESTADO_PUERTA_ABIERTA_OK`: puerta abierta con permiso; al cerrarse vuelve a `ESTADO_CERRADO`.
     - `ESTADO_ALARMA`: si la puerta se abre desde `ESTADO_CERRADO` sin tarjeta previa → dispara la sirena del buzzer y muestra alerta en la LCD.
   - **Motor paso a paso de la cochera**: usa secuencia de paso completo doble bobina (máximo torque) avanzando cada **2600 µs** (~11 RPM) durante **24 s** para subir (antihorario) y **23 s** para bajar (horario); al terminar o detenerse apaga las 4 bobinas para que no se caliente.
   - **Buzzer y LCD sin parpadeo**: el buzzer genera 3 patrones (`BUZ_APROBATORIO`, `BUZ_DESAPROBATORIO` y `BUZ_ALARMA`) por pasos de tiempo; la LCD usa buffers (`lcdBufferL1`, `lcdBufferL2`) para redibujar solo cuando cambia el texto.
   - **Servidor web local de respaldo (puerto 80)**: levanta un panel HTTP embebido (con actualización AJAX cada 1 s) y una red Wi-Fi propia (`Edificio-Inteligente` / `12345678`) por si se cae el router o Internet.
   - **Enganche con AWS**: en `setup()` llama a `inicializarAWS()` y en cada vuelta del `loop()` llama a `actualizarAWS(millis())`.
3. **`firmware/aws_iot.ino`** (el puente/traductor hacia AWS IoT Core):
   Se separó a propósito de `firmware.ino` para que la maqueta nunca dependa de Internet: `firmware.ino` hace que la maqueta funcione localmente y `aws_iot.ino` hace que sea IoT en la nube sin perder autonomía. Cumple **6 tareas exactas**:
   - **Conexión segura mTLS (puerto 8883)** (`inicializarAWS()`, `awsConectar()`, L262–322): carga los 3 certificados X.509 (`AWS_CERT_CA`, `AWS_CERT_CRT`, `AWS_CERT_PRIVATE`) en `WiFiClientSecure` y conecta `PubSubClient` usando `AWS_THING_NAME` como `clientId`, sin usuario ni contraseña. Sincroniza la hora real por NTP (`configTime`) y, si Wi-Fi o AWS se caen, no bloquea nada: solo reintenta cada **15 segundos** (`AWS_REINTENTO_MS`).
   - **Traducción de departamentos** (L19): mapea los 3 índices físicos (`0, 1, 2`) a los IDs de la nube (`"201"`, `"301"`, `"401"`).
   - **Telemetría en vivo cada 5 segundos** (`awsPublicarTelemetria()`, L118–134): publica en `building/{env}/telemetry` (cada 5 s o inmediatamente si algo cambia) un JSON con `{ door, doorServoOpen, state, alarm, garage, lights: {"201":..., "301":..., "401":...}, rssi, ts }`. Esto es lo que alimenta en tiempo real las tarjetas *Controlador*, *Seguridad* y *Señal Wi-Fi* de la web.
   - **Reporte de eventos de seguridad** (`awsPublicarEvento()`, `awsEventoRFID()`, L136–160): publica en `building/{env}/events` cada vez que ocurre `RFID_ACCESS` (autorizado o denegado), `DOOR_FORCED` o `ALARM_CLEARED`. AWS IoT Core lo guarda en DynamoDB y lo reenvía al instante a la web.
   - **Sincronización con el *Device Shadow*** (`awsReportarShadow()`, `awsAplicarLuces()`, L104–116 y L166–179):
     - Escucha `$aws/things/{thing}/shadow/update/delta` para aplicar cambios de luces pedidos desde la web llamando a `setLuzDpto(...)` en `firmware.ino`.
     - Al reconectar, pide el Shadow (`shadow/get` → `shadow/get/accepted`) para aplicar órdenes de luces que llegaron mientras estaba offline.
     - Al reportar cambios locales (`shadow/update`), iguala `reported` y `desired` para que un cambio local no sea revertido por un delta viejo.
   - **Recepción segura de comandos remotos** (`awsCallback()`, `awsComandoVigente()`, `actualizarAWS()`, L181–257 y L324–390):
     - `building/{env}/commands/garage`: ejecuta `open`, `close` o `stop` (evitando invertir el motor si ya está girando).
     - `building/{env}/commands/door`: abre la puerta ejecutando **el mismo flujo de una tarjeta RFID válida** (`ESTADO_ACCESO_PERMITIDO` + tono aprobatorio + servo) para que el sensor magnético no dispare falsa alarma.
     - `building/{env}/commands/alarm`: silencia la alarma remotamente.
     - **Protección anti-comandos viejos**: `awsComandoVigente()` descarta comandos de puerta o cochera con más de **60 segundos** de antigüedad (`AWS_CMD_MAX_EDAD_S`), evitando que al reconectar se abra la puerta o cochera sola por un clic antiguo.
     - **Regla de estabilidad de buffer**: nunca publica dentro de `awsCallback()` porque `PubSubClient` comparte un solo buffer de entrada/salida; solo levanta banderas (`awsReportePendiente`, `awsTelemetriaPendiente`) y publica en el siguiente ciclo de `actualizarAWS()`.

   > **En una sola frase para exposición**: *`firmware.ino` hace que la maqueta funcione; `aws_iot.ino` hace que la maqueta sea IoT en la nube sin perder su autonomía local.*

### B. ESP32-CAM: `esp32cam/esp32cam.ino`
Flujo súper liviano que se repite cada **60 segundos** (`SNAPSHOT_INTERVAL_MS`):
1. Toma un frame JPEG con `esp_camera_fb_get()` (sensor OV2640, VGA si tiene PSRAM).
2. Hace `POST {API_URL}/camera/snapshots/upload-url` con header `X-Device-Key` → recibe `uploadUrl`.
3. Hace `PUT {uploadUrl}` con `Content-Type: image/jpeg` y los bytes crudos de la foto directo hacia S3.
4. Libera el buffer (`esp_camera_fb_return(fb)`).

### C. Raspberry Pi Zero W: `raspberry/stream-kvs.sh` + `raspberry/kvs-cam.service`
- `kvs-cam.service` es un servicio de `systemd` que arranca automáticamente al encender la Pi (`After=network-online.target`) y se reinicia cada 10 s si falla (`Restart=always`).
- `stream-kvs.sh` ejecuta un pipeline de **GStreamer**:
  - `v4l2src device=/dev/video0` (webcam USB a `640×480`, `15 fps`) → `v4l2h264enc` (codificador H.264 por hardware de la Pi, `600 kbps`) → `h264parse` → `kvssink`.
  - **Cómo se autentica sin claves AWS fijas**: `kvssink` presenta el certificado X.509 (`rpi-cam.cert.pem` + `rpi-cam.private.key`) al endpoint de credenciales de AWS IoT (`*.credentials.iot.us-east-1.amazonaws.com`) pidiendo el alias `smart-hotel-rpi-kvs-alias-dev`. AWS IoT le entrega credenciales STS temporales válidas por 1 hora con permiso únicamente para hacer `PutMedia` en `smart-hotel-entrance-cam-dev`.

### D. Cómo se generan los certificados (`scripts/obtener-credenciales-hardware.*`)
- Los scripts en `scripts/obtener-credenciales-hardware.sh` (Linux) y `.ps1` (Windows) se ejecutan una sola vez por entorno: crean los certificados X.509 en AWS IoT Core, los asocian al Thing y a su Policy (`smart-hotel-esp32-dev` y `smart-hotel-rpi-cam-dev`), descargan el `AmazonRootCA1.pem` y guardan todo en `device-secrets-dev/` (carpeta ignorada por Git).
- Luego `firmware/generar-secrets.ps1` (o copia manual) incrusta esos certificados en `firmware/secrets.h` para compilar el ESP32, y los archivos `rpi-cam.*` se copian a `/home/alba_rasp/device-secrets-dev/` en la Raspberry Pi.

---

## 5. Cómo se conecta el Frontend Web (`apps/cindycomplex-iot/`)

### Configuración (`src/config.ts` + `.env.local`)
Al compilar (`npm run build`), Vite inyecta las 7 variables del entorno (`VITE_ENV`, `VITE_AWS_REGION`, `VITE_USER_POOL_ID`, `VITE_USER_POOL_CLIENT_ID`, `VITE_IDENTITY_POOL_ID`, `VITE_API_URL`, `VITE_IOT_ENDPOINT`) en el bundle estático que luego se sube a S3 (`aws s3 sync dist/ s3://...`) e invalida en CloudFront.

### Los 4 servicios clave (`src/services/`)

1. **`cognito.ts` (Autenticación y Credenciales)**:
   - Usa `amazon-cognito-identity-js` para el login (`signInWithCognito`) contra el **User Pool** y obtiene el `idToken` (JWT) donde viene el email, `sub` y el claim `department`.
   - Usa `@aws-sdk/client-cognito-identity` (`GetIdCommand` + `GetCredentialsForIdentityCommand`) para intercambiar ese `idToken` por credenciales AWS temporales (`accessKeyId`, `secretAccessKey`, `sessionToken`) del **Identity Pool** (las cachea hasta 5 min antes de vencer).
2. **`api.ts` (Canal HTTPS REST)**:
   - Envía todas las peticiones a `config.apiUrl` con `Authorization: Bearer <idToken>`.
   - Si el token está por vencer (o el API responde `401`), refresca automáticamente el `idToken` con `getFreshIdToken()` y reintenta la petición.
   - Normaliza los JSON de AWS (`normalizeShadowState`, `mergeTelemetry`, `normalizeEvents`, `normalizeSnapshots`) para que las pantallas de React trabajen con tipos TypeScript limpios.
3. **`sigv4.ts` + `mqtt.ts` (Canal Tiempo Real — MQTT over WSS)**:
   - **Cómo firma la URL (`sigv4.ts`)**: AWS IoT Core no acepta JWTs directamente en el WebSocket; exige una URL `wss://{iotEndpoint}:443/mqtt` firmada con **AWS4-HMAC-SHA256** para el servicio `iotdevicegateway` usando Web Crypto API del navegador (`crypto.subtle`), agregando `X-Amz-Security-Token` al final de la URL (regla específica de AWS IoT Core).
   - **Pasos exactos en `mqtt.ts` al iniciar sesión**:
     1. Llama `POST /iot/attach-policy` con el `idToken` para asegurar que el `IdentityId` tenga asociada `MobileIoTPolicy`.
     2. Pide credenciales temporales AWS a `getTemporaryAwsCredentials(token)`.
     3. Firma la URL WebSocket con `createIoTSigV4Url(...)`.
     4. Abre la conexión MQTT (`mqtt.js`, protocolo v4, `clientId = web-{env}-...`) y se suscribe en **solo lectura** a:
        - `building/{env}/events`
        - `building/{env}/telemetry`
        - `building/{env}/camera/status`
     5. Si la conexión se cierra, espera 4–8 s y genera una **nueva URL SigV4 fresca** automáticamente.
4. **`context/AppContext.tsx` (Estado global en vivo)**:
   - Al entrar un usuario: carga estado inicial (`GET /state`), historial (`GET /events`) y abre MQTT WSS.
   - Cada mensaje de `telemetry` actualiza en tiempo real las luces, puerta, cochera, alarma y el gráfico de señal Wi-Fi (`rssi`). Si pasan > 20 s sin telemetría (`telemetryStaleMs`), marca el controlador como desconectado.
   - Cada mensaje de `events` dispara notificaciones (*toasts*) en pantalla (ej. alerta roja si llega `DOOR_FORCED`) y se fusiona con los eventos de DynamoDB evitando duplicados (`mergeEvents`).
   - **Respaldo automático**: si MQTT no está conectado, activa polling HTTP cada 10 s (`GET /state`) y cada 30 s (`GET /events`) para que la app siga funcionando.

### Las pantallas de la aplicación (`src/pages/` y `src/components/`)
- **`LoginView.tsx`**: formulario de inicio de sesión contra Cognito User Pool (incluye flujo de cambio de contraseña temporal `NEW_PASSWORD_REQUIRED`).
- **`ControlPage.tsx`**: vista principal con tarjetas de telemetría en vivo (*Controlador*, *Seguridad*, *Señal Wi-Fi* con sparkline), interruptor de luz del departamento del usuario, botón de apertura remota de puerta, controles de cochera (*Abrir / Detener / Cerrar*) y botón de silenciar alarma.
- **`CameraPage.tsx`**: reproductor HLS en directo (`hls.js`) que renueva la URL `.m3u8` 15 s antes de vencer, más galería de las últimas 20 fotos de la ESP32-CAM con modal ampliado (*lightbox*).
- **`EventsPage.tsx`**: línea de tiempo unificada de eventos de DynamoDB + eventos en vivo de MQTT.
- **`RfidPage.tsx`**: listado, alta y baja de tarjetas RFID autorizadas del departamento.
- **`ProfilePage.tsx`**: perfil del residente (`GET/PUT /me`) y cierre de sesión.

---

## 6. Recorridos paso a paso (para entenderlo de un vistazo)

### Caso A: Alguien pasa una tarjeta RFID por la puerta
1. El lector **RC522** (SPI) lee el UID y se lo entrega a `firmware.ino`.
2. `firmware.ino` verifica el UID localmente: si es válido, muestra bienvenida en la **LCD**, suena melodía en el **buzzer**, mueve el **servomotor** a 90° por 3 s y desarma cualquier alarma.
3. `aws_iot.ino` publica `{"eventType": "RFID_ACCESS", "allowed": true, ...}` en `building/dev/events`.
4. **AWS IoT Core** hace dos cosas a la vez:
   - `EventsToDynamoRule` guarda el evento en `smart-hotel-events-dev`.
   - Reenvía el mensaje por **MQTT over WSS** a la web abierta → `AppContext.tsx` muestra un toast y lo agrega a la lista de Eventos al instante.

### Caso B: Enciendes la luz del Dpto. 201 desde la web
1. En `ControlPage.tsx` haces clic en el interruptor → `AppContext` aplica cambio optimista y `api.ts` envía `POST /commands/lights` (`{"state": true}`) con tu JWT.
2. **API Gateway** valida el JWT con **Cognito** y ejecuta `commands/handler.py`.
3. La Lambda comprueba tu departamento (`201`), actualiza `desired.lights["201"] = true` en el **Device Shadow** y registra `LIGHT_CMD` en DynamoDB.
4. **AWS IoT Core** detecta que `desired != reported` y envía un mensaje al tópico `.../shadow/update/delta` hacia el ESP32.
5. `aws_iot.ino` recibe el delta, llama `setLuzDpto(1, true)` (pone `GPIO 26` en `LOW` → se activa el relé K1 y prenden los 5 LEDs del piso 1), actualiza el Shadow (`reported`) y publica telemetría confirmando el nuevo estado.
6. La web recibe la telemetría por **MQTT WSS** y confirma el estado encendido.

### Caso C: Abres la cochera o la puerta principal desde la web
1. Haces clic en **Abrir cochera** o **Abrir puerta** → `api.ts` envía `POST /commands/garage` (`{"action": "open"}`) o `POST /commands/door` (`{"action": "open"}`) con tu JWT.
2. En `commands/handler.py`:
   - Si es cochera (`open`/`close`), revisa primero el Shadow; si ya está moviéndose devuelve `409 Conflict` para no dañar el motor.
   - Publica el comando con `ts` actual en `building/dev/commands/garage` o `building/dev/commands/door` (`qos=1`) y registra `GARAGE_CMD` / `DOOR_CMD` en DynamoDB.
3. `aws_iot.ino` recibe el mensaje, verifica con `awsComandoVigente()` que tenga menos de 60 s de antigüedad y ejecuta `iniciarAperturaCochera()` (24 s) o el flujo seguro de apertura de puerta (3 s sin disparar alarma).
4. Al cambiar el estado, el ESP32 publica telemetría + Shadow y la web muestra la notificación cuando la cochera termina de abrirse o cerrarse.

### Caso D: Abres la pestaña "Cámara" en la web (`CameraPage.tsx`)
1. La web llama `GET /camera/stream` → `camera/handler.py` pide a **KVS** una URL HLS `.m3u8` válida por 5 minutos → `hls.js` reproduce el video en vivo que la **Raspberry Pi** está subiendo. (15 s antes de vencer, la web renueva la URL automáticamente.)
2. En paralelo llama `GET /camera/snapshots` → `camera/handler.py` devuelve las últimas 20 fotos subidas por la **ESP32-CAM** con URLs prefirmadas de **S3** para mostrar la galería.

### Caso E: Se corta el Internet
- La web muestra el controlador desconectado (sin telemetría > 20 s).
- **En la maqueta nada crítico se detiene**: el ESP32 sigue validando tarjetas RFID, detectando puerta forzada por el sensor magnético, sonando la alarma y abriendo la puerta con el servo, además de ofrecer su panel HTTP local (`Edificio-Inteligente`).
- Cuando vuelve el Internet, el ESP32 se reconecta a AWS IoT Core, consulta su Shadow y sincroniza el estado automáticamente.

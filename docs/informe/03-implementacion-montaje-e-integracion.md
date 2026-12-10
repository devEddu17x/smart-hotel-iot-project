# 5. Implementación (Secciones faltantes: 5.1, cierre de 5.2 y 5.3)

---

## 5.1 Montaje del hardware

El armado físico del prototipo se estructuró sobre una maqueta a escala de un edificio residencial de tres niveles (planta de 36 × 48 cm por piso) con planta baja destinada a la puerta principal peatonal y al portón levadizo de la cochera común, siguiendo una secuencia modular de ensamblaje y verificación eléctrica:

1. **Estructura y distribución lumínica por pisos**:
   - En el techo de cada uno de los tres departamentos se instalaron 5 diodos emisores de luz LED (dormitorio, baño, pasillo, sala-comedor y cocina), sumando 15 puntos de luz (`D1`–`D15`), cada uno en serie con su resistencia limitadora de 330 Ω (`R1`–`R15`) según el esquema `E-02` y el plano `E-03`.
   - Los retornos de cada piso se agruparon en tres circuitos independientes canalizados hacia la planta baja y conectados a los contactos normalmente abiertos (`COM`–`NO`) de los relés `K1` (piso 1, GPIO 26), `K2` (piso 2, GPIO 32) y `K3` (piso 3, GPIO 33).
2. **Acceso principal y seguridad perimetral**:
   - En el frontis sobre la puerta peatonal se empotró la pantalla LCD 16×2 I2C (`SDA` en GPIO 21 y `SCL` en GPIO 22, dirección `0x27`).
   - En el marco y hoja móvil de la puerta se fijó el sensor magnético tipo *reed switch* conectado a `GPIO 27` con resistencia *pull-up* interna (`LOW` = puerta cerrada, `HIGH` = puerta abierta), junto con el servomotor SG90 (`GPIO 25`) acoplado al mecanismo de apertura y el lector RFID RC522 cableado por bus SPI (`SS` GPIO 5, `SCK` GPIO 18, `MOSI` GPIO 23, `MISO` GPIO 19, `RST` GPIO 4) alimentado a 3.3 V.
   - El buzzer pasivo se conectó a `GPIO 13` para la señalización sonora de accesos y sirena de intrusión.
3. **Cochera común**:
   - El portón de listones de madera se acopló al motor paso a paso unipolar `28BYJ-48` gobernado mediante la placa controladora `ULN2003` (`IN1` GPIO 14, `IN2` GPIO 12, `IN3` GPIO 16, `IN4` GPIO 17), calibrando los tiempos de apertura y cierre (24 s para subir y 23 s para bajar) y desenergizando las bobinas al detenerse.
4. **Subsistema de cámaras frontales y alimentación**:
   - En dos pedestales frontales externos a la entrada y la cochera se montaron la **ESP32-CAM** (lado izquierdo, sobre su base programadora ESP32-CAM-MB) y la **webcam USB** conectada a la **Raspberry Pi Zero W** (lado derecho), ambas orientadas hacia el acceso principal y el portón.
   - El ESP32 principal se alimentó por puerto USB, mientras que la etapa de potencia de 5 V DC (iluminación, módulo de relés, motores y LCD) se distribuyó mediante protoboard y rieles dedicados manteniendo una referencia común de tierra (`GND`).

> **[INSERTAR FOTOS DEL ARMADO: 1) Vista interna del cableado ESP32 + relés + ULN2003, 2) Detalle de la puerta con servo + sensor magnético + LCD, 3) Detalle del montaje de la ESP32-CAM y Raspberry Pi Zero W con webcam USB]**

---

## 5.2 Desarrollo del software — Configuración de APIs, dashboards y bases de datos

> Agregar este bloque al final de la sección **5.2 Desarrollo del software** en `INFORME IOT.docx` (justo después de la explicación de la ESP32-CAM).

### Infraestructura en la nube y bases de datos (AWS SAM)

Toda la infraestructura en la nube se definió como código mediante AWS SAM con **Nested Stacks** (`infra/template.yaml` orquestando seis plantillas en `infra/stacks/`), parametrizada por entorno (`dev`, `qa`, `prod`) para evitar colisiones de nombres y permitir despliegues aislados:

- **Persistencia en Amazon DynamoDB (`infra/stacks/data.yaml`)**: se aprovisionaron tres tablas bajo modo de facturación bajo demanda (`PAY_PER_REQUEST`):
  1. `smart-hotel-events-{env}`: clave de partición `buildingId` y clave de ordenamiento `timestamp`, con *TTL* automático (`ttl`) de 30 días. Almacena tanto los eventos publicados por el ESP32 vía `EventsToDynamoRule` como las acciones remotas ejecutadas desde la API.
  2. `smart-hotel-rfid-cards-{env}`: clave de partición `cardUid` e índice secundario global `DepartmentIndex` (`departmentId`) para consultar y gestionar tarjetas autorizadas por departamento.
  3. `smart-hotel-users-{env}`: clave de partición `userId` e índice secundario global `DepartmentIndex` (`departmentId`) para asociar cada cuenta de Cognito con su departamento (`1`, `2`, `3` o administrador).
- **Autenticación y autorización (`infra/stacks/auth.yaml`)**: un *Cognito User Pool* (`smart-hotel-users-{env}`) con inicio de sesión por correo electrónico y disparador Lambda `PreTokenGeneration` que inyecta el departamento del residente en los claims del JWT, combinado con un *Cognito Identity Pool* (`smart_hotel_identity_{env}`) que entrega credenciales temporales IAM para la suscripción MQTT over WSS.
- **API HTTP v2 y funciones Lambda (`infra/stacks/api.yaml`)**: se configuró un Amazon API Gateway HTTP API v2 protegido por defecto con `CognitoJwtAuthorizer` y cuatro funciones Lambda en Python 3.12:
  - `smart-hotel-commands-{env}`: `GET /state`, `POST /commands/lights`, `POST /commands/garage`, `POST /commands/door`, `POST /commands/alarm`.
  - `smart-hotel-camera-{env}`: `GET /camera/stream` (genera URL HLS `.m3u8` desde KVS), `GET /camera/snapshots` (lista las últimas 20 fotos en S3 con URLs prefirmadas de 300 s) y `POST /camera/snapshots/upload-url` (autenticado por cabecera `X-Device-Key` para la ESP32-CAM).
  - `smart-hotel-users-{env}`: `GET /me`, `PUT /me`, `POST /me/department`, `GET /departments`, `GET/POST/DELETE /rfid-cards` y `GET /events`.
  - `smart-hotel-iot-attach-{env}`: `POST /iot/attach-policy`, encargado de asociar de forma idempotente la política de solo lectura `MobileIoTPolicy` a la identidad de Cognito del navegador antes de abrir el canal MQTT over WSS.
- **Medios y distribución web (`infra/stacks/media.yaml` y `infra/stacks/web.yaml`)**: stream `smart-hotel-entrance-cam-{env}` en Amazon Kinesis Video Streams (`video/h264`, retención de 2 h en `dev` y 24 h en `prod`), bucket privado S3 cifrado con `AES256` y ciclo de vida automático para capturas, y hosting estático de la SPA en Amazon S3 distribuido por HTTPS mediante Amazon CloudFront con *Origin Access Control (OAC)*.

### Configuración del dashboard web

La aplicación web (`apps/cindycomplex-iot`, construida con React 19, TypeScript y Vite) consume las variables de entorno del despliegue (`VITE_USER_POOL_ID`, `VITE_USER_POOL_CLIENT_ID`, `VITE_IDENTITY_POOL_ID`, `VITE_API_URL` y `VITE_IOT_ENDPOINT`) y organiza la interfaz en cinco vistas protegidas por sesión:

- **Control**: estado en vivo de la puerta principal, alarma, cochera, iluminación del departamento del residente y tarjetas de telemetría (estado del controlador, seguridad y señal Wi-Fi RSSI).
- **Cámara**: reproductor HLS en directo (`hls.js`) con renovación automática antes del vencimiento de 300 s y galería de capturas recientes de la ESP32-CAM.
- **Eventos**: historial consolidado que fusiona los eventos almacenados en DynamoDB con las notificaciones recibidas en tiempo real por MQTT.
- **Tarjetas RFID** y **Perfil**: administración de credenciales del departamento y datos del residente.

---

## 5.3 Integración

### Conexión microcontrolador–nube–interfaz

La integración extremo a extremo enlaza los tres nodos físicos de la maqueta con los servicios administrados de AWS y el navegador del usuario bajo un esquema de **mínimo privilegio**:

1. **ESP32 ↔ AWS IoT Core**: el microcontrolador se autentica mediante certificados X.509 únicos (`smart-hotel-esp32-policy-{env}`), publicando telemetría en `building/{env}/telemetry`, eventos en `building/{env}/events` y reportes de estado en `$aws/things/smart-hotel-esp32-{env}/shadow/update`, mientras escucha órdenes en `building/{env}/commands/*` y deltas del *Device Shadow*.
2. **Raspberry Pi Zero W → AWS IoT Credentials → KVS**: el servicio `systemd` (`kvs-cam.service`) ejecuta GStreamer (`v4l2src → v4l2h264enc → h264parse → kvssink`) utilizando un certificado X.509 distinto (`smart-hotel-rpi-cam-{env}`) que asume el rol `RaspberryPiKvsRole` vía *IoT RoleAlias* para emitir video H.264 continuo sin incrustar claves IAM estáticas.
3. **ESP32-CAM → API Gateway → S3**: la cámara solicita una URL firmada temporal (`POST /camera/snapshots/upload-url`) validada por `X-Device-Key` y sube cada imagen JPEG directamente al bucket privado de S3.
4. **Aplicación Web ↔ API Gateway + AWS IoT Core (WSS) + KVS/S3**: tras autenticarse en Cognito, la SPA invoca `POST /iot/attach-policy`, obtiene credenciales temporales del *Identity Pool*, firma una URL WebSocket con **AWS Signature Version 4 (SigV4)** y se suscribe en modo solo lectura a `building/{env}/events`, `building/{env}/telemetry` y `building/{env}/camera/status`, mientras canaliza todos los comandos físicos por HTTPS autenticado hacia API Gateway.

### Protocolos de comunicación utilizados

| Tramo | Protocolo / Transporte | Seguridad | Función principal |
| :--- | :--- | :--- | :--- |
| ESP32 ↔ LCD 16×2 | I2C (400 kHz / 100 kHz, dir. `0x27`) | Bus local físico | Despliegue de mensajes de estado y alertas en sitio |
| ESP32 ↔ Lector RC522 | SPI (13.56 MHz RF hacia tarjeta) | Bus local físico | Lectura de UID de tarjetas y llaveros RFID |
| ESP32 ↔ AWS IoT Core | MQTT sobre TCP (puerto 8883) | TLS 1.2 + mTLS (X.509) | Telemetría, eventos de acceso, *Device Shadow* y comandos |
| Web ↔ API Gateway | HTTPS / REST (JSON) | TLS + JWT (Amazon Cognito) | Comandos validados, CRUD de tarjetas/perfil, historial y URLs de cámara |
| Web ↔ AWS IoT Core | MQTT sobre WebSockets (WSS, puerto 443) | TLS + SigV4 + IoT Policy | Recepción en tiempo real de telemetría y alertas (solo lectura) |
| Raspberry Pi → KVS | HTTPS (`PutMedia` vía GStreamer `kvssink`) | TLS + X.509 (*IoT RoleAlias*) | Ingesta continua de video H.264 |
| Web ← KVS | HTTPS / HLS (`.m3u8` + segmentos) | URL firmada temporal (300 s) | Reproducción de video en vivo en navegador (`hls.js`) |
| ESP32-CAM ↔ S3 | HTTPS (`PUT` directo) | `X-Device-Key` + *Presigned URL* (60 s) | Carga periódica de capturas JPEG |
| Web ← S3 / CloudFront | HTTPS | OAC (hosting) / *Presigned URL* (300 s) | Entrega de la SPA y visualización de capturas |
| Red local (contingencia) | HTTP (puerto 80) sobre Wi-Fi / AP | Red local dedicada | Panel de respaldo embebido cuando no hay Internet |

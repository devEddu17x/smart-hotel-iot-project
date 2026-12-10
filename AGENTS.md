# AGENTS.md — Smart Hotel / Residential IoT Project

## 1. Contexto del Proyecto
Sistema IoT para un edificio residencial de 3 departamentos (`201`, `301`, `401`) + áreas comunes (puerta principal con RFID RC522, sensor magnético, buzzer, servomotor en puerta principal, motor paso a paso en cochera, 3 circuitos independientes de iluminación, ESP32-CAM y Raspberry Pi Zero con webcam USB).
El sistema físico debe mantener su operación básica de seguridad y control local aun sin conexión a Internet (ver [docs/project.md](docs/project.md) y [firmware/firmware.ino](firmware/firmware.ino)).

## 2. Clientes Objetivo
- **Web** (`albaM15/cindycomplex-iot`, clonado localmente en `apps/cindycomplex-iot`): SPA React + TypeScript enfocada en navegadores basados en Chromium (reproducción de video HLS vía `hls.js`, tiempo real vía MQTT over WSS, panel de administración y portal de residentes).
- **Android**: App nativa Android (reproducción de video HLS vía Media3/ExoPlayer, tiempo real vía MQTT over WSS).

## 3. Stack Definitivo en AWS
- **IaC**: AWS SAM (`Transform: AWS::Serverless-2016-10-31`) sobre CloudFormation usando **Nested Stacks**.
- **Entornos**: `dev`, `qa`, `prod` (aislados mediante `samconfig.toml` y archivos de parámetros por entorno).
- **Dispositivos $\leftrightarrow$ Nube $\rightarrow$ Web/Android (Tiempo Real)**:
  - **AWS IoT Core**: MQTT sobre TLS 1.2 (certificados X.509) para ESP32, Device Shadow clásico para luces/cochera, **Named Shadow `rfid`** para sincronización dinámica de tarjetas RFID activas hacia la memoria NVS del ESP32, e IoT Rules Engine hacia `EventIngestFunction`.
  - **Web y Android**: Conexión directa por **MQTT over WebSockets (WSS)** usando credenciales temporales de **Cognito Identity Pool** + `POST /iot/attach-policy` para recibir telemetría y alertas en tiempo real.
- **Autenticación y Autorización**:
  - **Amazon Cognito**: User Pool con `AllowAdminCreateUserOnly: true` (solo el administrador crea cuentas), grupo `admin` y trigger `PreTokenGeneration` que inyecta `role`, `department` y `name` en el ID token. Se permiten **N usuarios por departamento** (`201`, `301`, `401`).
  - **Cognito Identity Pool**: acceso temporal de solo lectura a IoT Core WSS.
- **API & Lógica de Negocio (CRUD y Comandos)**:
  - **Amazon API Gateway (HTTP API v2) + AWS Lambda**:
    - Gestión exclusiva de admin (`/admin/users`, `POST/PUT/DELETE /rfid-cards`), activación/desactivación de tarjetas RFID sincronizada con el ESP32, y auditoría de cuentas/tarjetas (`USER_*`, `RFID_CARD_*`).
    - Comandos validados (`/commands/lights`, `/commands/garage`, `/commands/door`, `/commands/alarm`) con soporte multi-departamento para administradores y registro de actor (`actorName`, `actorEmail`, `userId`).
- **Base de Datos**:
  - **Amazon DynamoDB**: `EventsTable` (auditoría completa con actor y claves de fotos), `RfidCardsTable` (tarjetas activas/inactivas asignadas a usuarios y departamentos) y `UsersTable`.
- **Video y Vigilancia**:
  - **Raspberry Pi Zero + Webcam USB**: **Amazon Kinesis Video Streams (HLS)** (`AWS::KinesisVideo::Stream`). Lambda genera URLs `.m3u8` firmadas (`GetHLSStreamingSessionURL`) y extrae fotogramas JPEG por evento mediante `GetImages` guardados en S3 sin modificar la Raspberry Pi.
  - **ESP32-CAM**: Captura de snapshots JPEG periódicos e instantáneos por evento (disparados por el ESP32 en red local vía `/trigger?eventId=...`) subidos a **Amazon S3** mediante *Presigned URLs* y vinculados al evento en `EventsTable`.
- **Hosting Web**:
  - **Amazon S3 + CloudFront** con **Origin Access Control (OAC)**.

## 4. Estructura de Infraestructura y Hardware
```text
infra/
├── template.yaml         # Root Stack (SAM/CloudFormation) que orquesta los Nested Stacks
├── samconfig.toml        # Configuraciones de despliegue por entorno ([dev], [qa], [prod])
├── params/               # Parámetros específicos por entorno (dev.json, qa.json, prod.json)
├── stacks/               # Nested Stacks modulares por dominio
│   ├── auth.yaml         # Cognito User Pool (admin-only + grupo admin), Identity Pool y PreTokenGeneration
│   ├── data.yaml         # Tablas DynamoDB (Events, RfidCards, Users)
│   ├── iot.yaml          # AWS IoT Core (Things, Policies, TopicRule -> EventIngestFunction)
│   ├── media.yaml        # Kinesis Video Stream (HLS) + Bucket S3 Snapshots
│   ├── api.yaml          # HTTP API v2 + Lambdas (commands, camera, users, iot_attach)
│   └── web.yaml          # Bucket S3 Web + CloudFront (OAC)
└── src/
    ├── cognito/          # Trigger PreTokenGeneration (inyecta role, department, name)
    └── lambdas/          # Código fuente de las Lambdas organizado por dominio
        ├── commands/     # Control físico validado (luces, cochera, puerta, alarma) + captura KVS
        ├── camera/       # Presigned URLs S3 (ESP32-CAM, vinculación por eventId) y URLs HLS (KVS)
        ├── event_ingest/ # Ingesta de eventos MQTT del ESP32 + enriquecimiento RFID + captura KVS
        ├── iot_attach/   # Adjunta MobileIoTPolicy a identidades Cognito autenticadas
        └── users/        # CRUD admin de usuarios, base de datos RFID (+ shadow sync) e historial con fotos
firmware/                 # Sketch ESP32 principal (firmware.ino + aws_iot.ino, NVS RFID sync + trigger ESP32-CAM)
esp32cam/                 # Sketch ESP32-CAM (esp32cam.ino con snapshots periódicos y /trigger por evento)
scripts/                  # Utilidades operativas (obtener-credenciales-hardware, reset-users-and-create-admin.sh)
```

## 5. Reglas de Trabajo y Aprendizaje
- **Enfoque incremental y educativo**: Construir, explicar y validar módulo por módulo (stack por stack).
- **Modularidad**: No concentrar todos los recursos en un único `template.yaml`; usar Nested Stacks en `infra/stacks/`.
- **Parametrización por entorno**: Todo recurso debe aceptar el parámetro de entorno (`Environment`: `dev` | `qa` | `prod`) para evitar colisiones de nombres y permitir despliegues independientes.
- **Idioma en código e infraestructura**: Todos los comentarios, `Description` y mensajes dentro de templates/código deben estar en inglés, sin comentarios obvios o relleno innecesario.

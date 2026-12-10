# AGENTS.md — Smart Hotel / Residential IoT Project

## 1. Contexto del Proyecto
Sistema IoT para un edificio residencial de 3 departamentos (`201`, `301`, `401`) + áreas comunes (puerta principal con RFID RC522, sensor magnético *reed switch*, buzzer pasivo, servomotor SG90 en puerta principal, motor paso a paso 28BYJ-48 + ULN2003 en cochera, 3 circuitos independientes de iluminación con relés Active-LOW, ESP32-CAM y Raspberry Pi Zero W con webcam USB).
El sistema físico mantiene su operación básica de seguridad y control local aun sin conexión a Internet (ver [docs/project.md](docs/project.md), [firmware/firmware.ino](firmware/firmware.ino) y [docs/guia-arquitectura-y-codigo.md](docs/guia-arquitectura-y-codigo.md)).

## 2. Clientes Objetivo y Repositorios
- **Repositorio Principal (Hardware + Infraestructura + Backend)**: `devEddu17x/smart-hotel-iot-project`
- **Web (Repositorio Independiente)**: `albaM15/cindycomplex-iot` (clonado localmente en `apps/cindycomplex-iot/`, no trackeado por este repo). SPA en React 19 + TypeScript + Vite enfocada en navegadores basados en Chromium (reproducción de video HLS vía `hls.js`, tiempo real vía MQTT over WSS solo lectura, respaldo por polling HTTP).
- **Android**: App nativa Android planificada (reproducción de video HLS vía Media3/ExoPlayer, tiempo real vía MQTT over WSS).

## 3. Stack Implementado en AWS
- **IaC**: AWS SAM (`Transform: AWS::Serverless-2016-10-31`) sobre CloudFormation usando **Nested Stacks** (6 stacks modulares en `infra/stacks/`).
- **Entornos**: `dev`, `qa`, `prod` (aislados mediante `infra/samconfig.toml`, perfil AWS `smart-hotel`, región `us-east-1` y `infra/params/{dev,qa,prod}.json`).
- **Dispositivos $\leftrightarrow$ Nube $\rightarrow$ Web/Android (Tiempo Real)**:
  - **AWS IoT Core**: MQTT sobre TLS 1.2 / mTLS (puerto 8883, certificados X.509) para ESP32 (`smart-hotel-esp32-{env}`), Device Shadow (`desired`/`reported`) para luces y cochera, `EventsToDynamoRule` hacia DynamoDB (`building/{env}/events`) y `IoT RoleAlias` (`smart-hotel-rpi-kvs-alias-{env}`) para que la Raspberry Pi ingeste video en KVS sin claves IAM estáticas.
  - **Web y Android**: Conexión directa por **MQTT over WebSockets (WSS)** usando credenciales temporales de **Cognito Identity Pool** y firma **AWS SigV4** (`iotdevicegateway`), en modo **solo lectura** (`MobileIoTPolicy` sobre `building/{env}/*`). **Obligatorio**: invocar `POST /iot/attach-policy` con el ID token antes de abrir el WebSocket para asociar la IoT Policy a la identidad de Cognito.
- **Autenticación y Autorización**:
  - **Amazon Cognito**: User Pool (`smart-hotel-users-{env}`, login por email) + Lambda trigger `PreTokenGeneration` que inyecta el claim `department` (`201`, `301`, `401`) desde DynamoDB + Identity Pool (`smart_hotel_identity_{env}`) con rol autenticado para IoT WSS.
- **API & Lógica de Negocio (CRUD y Comandos)**:
  - **Amazon API Gateway (HTTP API v2) + AWS Lambda (Python 3.12)**: Autorizador `CognitoJwtAuthorizer` por defecto. Endpoints para estado (`GET /state`), comandos validados (`POST /commands/{lights,garage,door,alarm}`), cámara (`GET /camera/stream`, `GET /camera/snapshots`, `POST /camera/snapshots/upload-url` con `X-Device-Key`), usuarios/departamentos/RFID/eventos (`GET /departments`, `POST /me/department` con lock transaccional, `GET/PUT /me`, `GET/POST/DELETE /rfid-cards`, `GET /events`) y `POST /iot/attach-policy`.
- **Base de Datos**:
  - **Amazon DynamoDB** (`PAY_PER_REQUEST`): `smart-hotel-events-{env}` (PK `buildingId`, SK `timestamp`, TTL 30 días), `smart-hotel-rfid-cards-{env}` (PK `cardUid`, GSI `DepartmentIndex`) y `smart-hotel-users-{env}` (PK `userId`, GSI `DepartmentIndex`).
- **Video y Vigilancia**:
  - **Raspberry Pi Zero W + Webcam USB**: **Amazon Kinesis Video Streams (HLS)** (`smart-hotel-entrance-cam-{env}`, `video/h264`, retención 2 h en `dev` / 24 h en `prod`). Servicio `systemd` (`kvs-cam.service`) con GStreamer (`v4l2src → v4l2h264enc → kvssink`). Lambda genera URLs `.m3u8` firmadas (`GetHLSStreamingSessionURL`, 300 s).
  - **ESP32-CAM**: Captura de snapshots JPEG cada 60 s subidos a **Amazon S3** (`smart-hotel-snapshots-{env}-{account}`) mediante *Presigned URLs* (60 s PUT, 300 s GET, expiración de objetos 3 días en `dev` / 30 días en `prod`).
- **Hosting Web**:
  - **Amazon S3 privado + CloudFront** con **Origin Access Control (OAC)** y redirección `403/404 → /index.html` para rutas SPA.
  - Despliegue `dev`: bucket `smart-hotel-web-dev-933714557798`, distribución `E1XPZ6NHFE4QY5`, URL `https://d21qnz83sjm0nq.cloudfront.net`.

## 4. Estructura Actual del Proyecto
```text
smart-hotel-iot-project/
├── firmware/
│   ├── firmware.ino          # FSM local no bloqueante, RFID, LCD I2C (21/22), servo (3s), cochera (24s/23s), relés Active-LOW (init HIGH) y servidor HTTP/AP local
│   ├── aws_iot.ino           # Integración AWS IoT Core mTLS (8883), Device Shadow, telemetría (5s), eventos y comandos con validación de edad (≤60s)
│   ├── secrets.example.h     # Plantilla de secretos (secrets.h es git-ignored)
│   └── generar-secrets.ps1   # Generador de secrets.h desde device-secrets-{env}/
├── esp32cam/
│   └── esp32cam.ino          # Captura OV2640 JPEG cada 60s -> POST upload-url (X-Device-Key) -> PUT S3
├── raspberry/
│   ├── stream-kvs.sh         # Pipeline GStreamer H.264 -> KVS con IoT RoleAlias
│   ├── kvs-cam.service       # Unidad systemd (usuario alba_rasp, Restart=always)
│   └── kvs_log_configuration # Configuración de logs para kvssink
├── scripts/
│   ├── obtener-credenciales-hardware.sh
│   └── obtener-credenciales-hardware.ps1
├── infra/
│   ├── template.yaml         # Root Stack (SAM/CloudFormation) que orquesta los 6 Nested Stacks
│   ├── samconfig.toml        # Configuraciones de despliegue por entorno ([dev], [qa], [prod])
│   ├── params/               # Parámetros por entorno (dev.json, qa.json, prod.json)
│   ├── stacks/               # Nested Stacks modulares por dominio
│   │   ├── data.yaml         # Tablas DynamoDB (Events, RfidCards, Users)
│   │   ├── auth.yaml         # Cognito User Pool + PreTokenGeneration + Identity Pool + IAM Role
│   │   ├── iot.yaml          # IoT Things (ESP32, RPi), Policies (Esp32, Mobile, RPi), RoleAlias y TopicRule
│   │   ├── media.yaml        # Kinesis Video Stream (HLS) + Bucket S3 Snapshots
│   │   ├── api.yaml          # HTTP API v2 + 4 Funciones Lambda
│   │   └── web.yaml          # Bucket S3 Web privado + CloudFront (OAC)
│   └── src/
│       ├── cognito/
│       │   └── pre_token_generation.py # Inyecta claim `department` en JWT
│       └── lambdas/
│           ├── commands/     # Control físico validado (state, lights, garage, door, alarm)
│           ├── camera/       # URLs HLS (KVS) y Presigned URLs S3 (ESP32-CAM)
│           ├── users/        # Departamentos, perfil (/me), tarjetas RFID e historial (/events)
│           └── iot_attach/   # POST /iot/attach-policy (asocia MobileIoTPolicy al IdentityId)
├── docs/
│   ├── project.md
│   ├── hardware-setup.md
│   ├── integration-hardware.md
│   ├── integration-web.md
│   ├── integration-android.md
│   ├── guia-arquitectura-y-codigo.md
│   └── informe/              # Secciones modulares para el informe académico
└── apps/
    └── cindycomplex-iot/     # Repo independiente (albaM15/cindycomplex-iot)
        └── src/
            ├── config.ts
            ├── context/AppContext.tsx  # Estado global, telemetría MQTT WSS y polling de respaldo
            ├── services/               # cognito.ts, api.ts, mqtt.ts (incl. attach-policy), sigv4.ts
            └── pages/                  # ControlPage, CameraPage, EventsPage, RfidPage, ProfilePage
```

## 5. Cambios Recientes Destacados
- **Firmware (`fix/esp32-garage-timing-and-relay-init`)**: extensión de tiempos de la cochera a `24 s` subida / `23 s` bajada e inicialización segura de los relés Active-LOW en `HIGH` (apagados) al arrancar.
- **Backend / AWS (`feat/department-selection-and-mobile-iot`)**: auto-asignación única de departamento (`201`/`301`/`401`) con transacción atómica en DynamoDB, política `MobileIoTPolicy` de solo lectura y endpoint idempotente `POST /iot/attach-policy`.
- **Frontend Web (`albaM15/cindycomplex-iot`, rama `fix/mqtt-attach-policy`)**: `src/services/mqtt.ts` ahora llama a `POST /iot/attach-policy` antes de solicitar credenciales temporales y abrir la conexión MQTT over WSS con SigV4; compilado y desplegado en S3 + CloudFront (`dev`).

## 6. Reglas de Trabajo y Aprendizaje
- **Enfoque incremental y educativo**: No generar toda la infraestructura ni todos los templates de golpe. Construir, explicar y validar módulo por módulo (stack por stack).
- **Modularidad**: No concentrar todos los recursos en un único `template.yaml`; usar Nested Stacks en `infra/stacks/`.
- **Parametrización por entorno**: Todo recurso debe aceptar el parámetro de entorno (`Environment`: `dev` | `qa` | `prod`) para evitar colisiones de nombres y permitir despliegues independientes.
- **Idioma en código e infraestructura**: Todos los comentarios, `Description` y mensajes dentro de templates/código deben estar en inglés, sin comentarios obvios o relleno innecesario.

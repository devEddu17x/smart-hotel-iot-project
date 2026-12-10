# 4.1 Arquitectura General

La arquitectura del sistema **Smart Hotel** se organiza en cuatro capas desacopladas —**dispositivo (borde)**, **conectividad y mensajería**, **nube sin servidor (AWS)** y **aplicación web**— diseñadas para garantizar tanto el control y monitoreo remoto en tiempo real como la operación local autónoma de seguridad ante cortes de Internet.

## Diagrama de bloques

```mermaid
flowchart TB
    subgraph EDGE["Capa de Dispositivo (Maqueta — Borde)"]
        RFID["Lector RFID RC522<br/>(SPI)"]
        MAG["Sensor Magnético<br/>Reed Switch (GPIO 27)"]
        ESP32["ESP32 DevKit V1<br/>FSM no bloqueante + Web Local"]
        LCD["Pantalla LCD 16x2<br/>(I2C 0x27)"]
        BUZZ["Buzzer Pasivo<br/>(PWM GPIO 13)"]
        SERVO["Servomotor SG90<br/>Puerta (GPIO 25)"]
        STEP["ULN2003 + 28BYJ-48<br/>Cochera (GPIO 14,12,16,17)"]
        RELAYS["Módulo de Relés<br/>Luces Dpto 1, 2 y 3<br/>(GPIO 26, 32, 33)"]
        ESPCAM["ESP32-CAM (OV2640)<br/>Snapshots JPEG"]
        RPI["Raspberry Pi Zero W<br/>+ Webcam USB (H.264)"]

        RFID --> ESP32
        MAG --> ESP32
        ESP32 --> LCD
        ESP32 --> BUZZ
        ESP32 --> SERVO
        ESP32 --> STEP
        ESP32 --> RELAYS
    end

    subgraph CLOUD["Capa de Nube (Amazon Web Services — SAM Nested Stacks)"]
        IOT["AWS IoT Core<br/>MQTT TLS 1.2 (8883)<br/>Device Shadow + TopicRule"]
        APIGW["Amazon API Gateway<br/>(HTTP API v2)"]
        LAMBDA["AWS Lambda (Python 3.12)<br/>commands · camera · users · iot_attach"]
        COGNITO["Amazon Cognito<br/>User Pool + Identity Pool"]
        DDB["Amazon DynamoDB<br/>Events · RfidCards · Users"]
        KVS["Amazon Kinesis Video Streams<br/>(HLS — H.264)"]
        S3SNAP["Amazon S3<br/>Bucket Snapshots (privado)"]
        WEBHOST["Amazon S3 + CloudFront (OAC)<br/>Hosting SPA HTTPS"]

        IOT -->|"TopicRule (events)"| DDB
        APIGW -->|"JWT Authorizer"| COGNITO
        APIGW --> LAMBDA
        LAMBDA -->|"Publish / Shadow"| IOT
        LAMBDA --> DDB
        LAMBDA -->|"GetHLSStreamingSessionURL"| KVS
        LAMBDA -->|"Presigned URLs"| S3SNAP
        LAMBDA -->|"AttachPolicy"| IOT
    end

    subgraph CLIENT["Capa de Aplicación"]
        WEB["Aplicación Web SPA<br/>(React + TypeScript + hls.js)"]
    end

    ESP32 <-->|"MQTT mTLS X.509 (8883)"| IOT
    ESPCAM -->|"POST /camera/snapshots/upload-url<br/>+ PUT Presigned URL"| APIGW
    ESPCAM -.->|"PUT JPEG directo"| S3SNAP
    RPI -->|"GStreamer kvssink<br/>IoT RoleAlias X.509"| KVS

    WEBHOST -->|"HTTPS"| WEB
    WEB <-->|"HTTPS REST + JWT"| APIGW
    WEB <-->|"MQTT over WSS (SigV4)<br/>Solo lectura"| IOT
    WEB -->|"HLS (.m3u8)"| KVS
    WEB -->|"GET Presigned URL"| S3SNAP
```

> **[INSERTAR IMAGEN: Diagrama de bloques exportado desde el bloque Mermaid superior o redibujado con el mismo estilo visual que E-01 / E-02]**

## Flujo de datos

El sistema separa los flujos de **control crítico**, **telemetría en vivo**, **gestión administrativa** y **videovigilancia** para evitar cuellos de botella y proteger las acciones físicas:

1. **Acceso local y seguridad perimetral (borde → nube → web)**:
   - Al acercar una tarjeta al lector RC522 o abrir la puerta principal (detectado por el sensor magnético), el ESP32 ejecuta inmediatamente su máquina de estados finitos local: actualiza la pantalla LCD, activa el buzzer y acciona el servomotor sin esperar respuesta de la nube.
   - En paralelo, si existe conectividad Wi-Fi/Internet, el ESP32 publica el evento JSON en el tópico `building/{env}/events` de AWS IoT Core sobre MQTT/TLS 1.2 (puerto 8883) y actualiza su *Device Shadow* (`reported`).
   - Una regla de IoT (`EventsToDynamoRule`) persiste automáticamente cada evento en la tabla `smart-hotel-events-{env}` de DynamoDB con expiración automática (*TTL* de 30 días), mientras que los clientes web conectados reciben el evento en tiempo real por MQTT sobre WebSockets (WSS).
2. **Comandos remotos validados (web → API → nube → borde)**:
   - La aplicación web **nunca publica comandos directamente sobre MQTT** (su política IoT es de solo lectura). Toda orden de iluminación, cochera, apertura de puerta o silenciamiento de alarma se envía por HTTPS a Amazon API Gateway (`POST /commands/*`) adjuntando el token JWT emitido por Amazon Cognito.
   - La función Lambda `smart-hotel-commands-{env}` valida el departamento asignado al usuario en el token y en DynamoDB, registra el evento de auditoría, actualiza el estado deseado (`desired`) en el *Device Shadow* (para luces) o publica la orden en `building/{env}/commands/*`.
   - El ESP32 recibe el mensaje suscrito, verifica su vigencia temporal, acciona el relé, motor o servomotor correspondiente y publica el nuevo estado reportado (`reported`) junto con telemetría periódica en `building/{env}/telemetry`.
3. **Videovigilancia dual (cámaras → nube → web)**:
   - **Video en vivo (Raspberry Pi Zero W)**: el servicio `kvs-cam.service` captura el video de la webcam USB (`/dev/video0`), lo codifica en H.264 por hardware (`v4l2h264enc`) y lo envía mediante `kvssink` a Amazon Kinesis Video Streams autenticándose con certificado X.509 a través de un *IoT RoleAlias*. Cuando el usuario abre la vista de cámara, la web solicita `GET /camera/stream` y reproduce el enlace `.m3u8` firmado con `hls.js`.
   - **Instantáneas periódicas (ESP32-CAM)**: el módulo captura una imagen JPEG del sensor OV2640, solicita una *Presigned URL* autenticada mediante cabecera `X-Device-Key` en `POST /camera/snapshots/upload-url` y sube la foto directamente al bucket privado de Amazon S3. La web consulta `GET /camera/snapshots` para obtener enlaces firmados temporales (vigencia de 300 s) de las últimas 20 capturas.
4. **Contingencia sin Internet (modo autónomo local)**:
   - Si se pierde la salida a Internet, el ESP32 mantiene operativa la máquina de estados de seguridad (RFID, sensor magnético, servo y alarma) y expone su servidor HTTP embebido en red local/AP de respaldo (`Edificio-Inteligente`).

## Descripción de cada módulo

- **Módulo de sensores y actuadores**: agrupa el lector RFID RC522 (SPI), el sensor magnético *reed switch* (GPIO 27), la pantalla LCD 16x2 (I2C), el buzzer pasivo (PWM), el servomotor SG90 de la puerta principal, el motor paso a paso 28BYJ-48 con driver ULN2003 para la cochera y el módulo de relés de 3 canales activos en nivel bajo para los 15 LEDs de iluminación distribuidos en los tres departamentos.
- **Módulo controlador embebido (ESP32 DevKit V1)**: coordina todos los periféricos con un bucle principal no bloqueante basado en `millis()` y `micros()`, ejecuta la lógica de seguridad, gestiona la reconexión Wi-Fi/MQTT mTLS y reconcilia cambios pendientes mediante el *Device Shadow*.
- **Módulo de videovigilancia (Raspberry Pi Zero W + ESP32-CAM)**: desacopla la carga multimedia del controlador principal; la Raspberry Pi sostiene el flujo continuo H.264 hacia KVS y la ESP32-CAM provee respaldo fotográfico periódico en S3.
- **Módulo de nube (AWS SAM con Nested Stacks)**: infraestructura declarativa organizada en seis pilas anidadas por dominio (`auth`, `data`, `iot`, `media`, `api` y `web`), replicable en los entornos `dev`, `qa` y `prod`.
- **Módulo de interfaz web (SPA React + TypeScript)**: alojado en Amazon S3 y distribuido por Amazon CloudFront con *Origin Access Control (OAC)*. Permite iniciar sesión con Cognito, controlar luces/cochera/puerta/alarma, visualizar telemetría MQTT en vivo, consultar el historial de eventos, gestionar tarjetas RFID y ver la cámara en directo junto con las capturas recientes.

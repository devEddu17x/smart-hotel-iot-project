# 6. Resultados y Pruebas

## 6.1 Pruebas realizadas

Para validar el funcionamiento integral de **Smart Hotel**, se ejecutaron pruebas funcionales divididas en tres bloques: hardware/sensores en la maqueta, comunicación con AWS y operación desde la aplicación web.

### Pruebas de sensores y actuadores (borde)

| ID | Caso de prueba | Entrada / Acción | Resultado esperado | Resultado obtenido |
| :--- | :--- | :--- | :--- | :--- |
| **P-01** | Acceso RFID autorizado | Acercar tarjeta registrada al lector RC522 | LCD muestra bienvenida con departamento, buzzer emite melodía de aprobación, servo gira a 90° por 3 s y regresa a 0° | **Exitoso** |
| **P-02** | Acceso RFID denegado | Acercar tarjeta no registrada al lector RC522 | LCD muestra *"Acceso Denegado"* por 2 s, buzzer emite tono grave, puerta permanece cerrada y se registra evento `RFID_ACCESS` (`allowed=false`) | **Exitoso** |
| **P-03** | Detección de intrusión (puerta forzada) | Abrir manualmente la puerta sin pasar tarjeta previa | Sensor magnético (`GPIO 27`) pasa a `HIGH`, FSM entra en `ALARM`, LCD muestra alerta y buzzer activa sirena modulada | **Exitoso** |
| **P-04** | Silenciamiento de alarma | Pasar tarjeta autorizada o enviar comando `POST /commands/alarm` | Sirena se detiene, FSM retorna a estado seguro y se registra `ALARM_CLEARED` / `ALARM_CMD` | **Exitoso** |
| **P-05** | Control de iluminación independiente | Encender/apagar luces de Dpto. 1, 2 y 3 desde la web | Cada relé (`GPIO 26`, `32`, `33`, activo en `LOW`) conmuta únicamente los 5 LEDs de su piso | **Exitoso** |
| **P-06** | Accionamiento de cochera | Enviar comandos `open`, `stop` y `close` | Motor `28BYJ-48` gira en sentido antihorario (24 s) para subir y horario (23 s) para bajar, desenergizando bobinas al finalizar o detenerse | **Exitoso** |
| **P-07** | Autonomía sin Internet | Desconectar salida a Internet del router/hotspot | Validación RFID local, sensor magnético, servo y alarma continúan operando sin interrupción; el panel HTTP local permanece accesible | **Exitoso** |

### Pruebas de comunicación (dispositivos ↔ AWS ↔ web)

- **MQTT mTLS (ESP32 ↔ AWS IoT Core)**: se verificó la conexión cifrada en el puerto `8883` con certificado X.509, la actualización del *Device Shadow* (`desired`/`reported`), la publicación periódica de telemetría (incluyendo intensidad de señal Wi-Fi `rssi`) y la persistencia automática de eventos en DynamoDB vía `EventsToDynamoRule`.
- **MQTT over WSS (Web ↔ AWS IoT Core)**: tras incorporar la invocación previa a `POST /iot/attach-policy` en `apps/cindycomplex-iot/src/services/mqtt.ts`, el cliente web estableció sesión WebSocket firmada con SigV4 y recibió actualizaciones en vivo sin recargar la página.
- **API HTTP v2 + Cognito**: se comprobó el bloqueo de peticiones sin JWT válido (`401 Unauthorized`), el aislamiento de permisos por departamento (`403 Forbidden` al intentar operar recursos de otro departamento) y la respuesta exitosa (`200 OK`) para estado, comandos, tarjetas RFID e historial.
- **Videovigilancia (KVS y S3)**: se validó la ingesta de video H.264 desde la Raspberry Pi Zero W hacia el stream `smart-hotel-entrance-cam-dev` en Amazon Kinesis Video Streams (registrando tráfico en la métrica `PutMedia.IncomingBytes`) y la carga periódica de fotografías JPEG de la ESP32-CAM al bucket privado de S3 mediante *Presigned URLs* validadas con `X-Device-Key`.

### Pruebas de interfaz (aplicación web)

- Acceso seguro por HTTPS mediante CloudFront (`https://d21qnz83sjm0nq.cloudfront.net`) e inicio de sesión contra Amazon Cognito User Pool.
- Sincronización visual en tiempo real de las tarjetas de telemetría (*Controlador*, *Seguridad*, *Señal Wi-Fi*) y de los controles de iluminación, puerta, cochera y alarma.
- Visualización de capturas recientes en la galería con vista ampliada (*lightbox*) y reproducción HLS en vivo mediante `hls.js` con renovación automática de URL antes de su expiración (300 s).
- Registro y eliminación de tarjetas RFID del departamento y consulta del historial cronológico de eventos fusionando datos históricos de DynamoDB y eventos en vivo por MQTT.

---

## 6.2 Métricas

| Categoría | Indicador | Valor observado / configurado | Observaciones |
| :--- | :--- | :--- | :--- |
| **Tiempo de respuesta** | Validación local RFID → apertura servo | Inmediata (< 1 s en borde) | Ejecución local en la FSM sin depender de latencia de Internet |
| **Tiempo de respuesta** | Ciclo automático de puerta principal | 3 s abierta (90°) → cierre a 0° | Configurable mediante `TIEMPO_SERVO_PUERTA_SEGUNDOS` |
| **Tiempo de respuesta** | Recorrido completo de cochera | 24 s subida / 23 s bajada | Calibrado para el portón físico; soporta parada manual inmediata (`stop`) |
| **Tiempo de respuesta** | Comando web → ejecución en ESP32 | ~1 – 2 s (extremo a extremo) | Incluye HTTPS API Gateway → Lambda → IoT Core → ESP32 → reporte |
| **Tiempo de respuesta** | Ejecución de funciones Lambda (`camera`, `commands`) | ~20 ms – 650 ms (en caliente) | Logs de CloudWatch en entorno `dev` (128 MB de memoria asignada) |
| **Precisión de sensores** | Lectura RFID RC522 (13.56 MHz) | 100 % en rango ≤ 3 cm | Sin falsos positivos; distingue correctamente UIDs autorizados y desconocidos |
| **Precisión de sensores** | Sensor magnético (*reed switch*) | Detección binaria instantánea | `INPUT_PULLUP` estable; detecta apertura y cierre sin rebotes críticos |
| **Estabilidad de conexión** | Reconexión MQTT del ESP32 y Web | Automática con nueva firma SigV4 | En web reconecta cada 4–8 s; en KVS renueva URL HLS 15 s antes de vencer (300 s) |
| **Retención y persistencia** | Historial de eventos y capturas (`dev`) | Eventos: 30 días (TTL) · Snapshots: 3 días · KVS: 2 h | En `prod`: Snapshots 30 días y KVS 24 h |

---

## 6.3 Capturas, gráficos y tablas

> **[INSERTAR CAPTURA 1: Vista principal del dashboard web ("Control") mostrando el estado Conectado en vivo, señal Wi-Fi RSSI, estado de puerta/seguridad, cochera y luces por departamento]**

> **[INSERTAR CAPTURA 2: Vista de "Cámara" mostrando el reproductor en vivo HLS (Raspberry Pi) y la galería de capturas recientes de la ESP32-CAM]**

> **[INSERTAR CAPTURA 3: Vista de "Eventos" y "Tarjetas RFID" mostrando registros persistidos en DynamoDB (accesos autorizados/denegados, comandos de luz y cochera)]**

> **[INSERTAR CAPTURA 4: Evidencia en consola de AWS (CloudFormation Nested Stacks desplegados o registros en DynamoDB / CloudWatch)]**

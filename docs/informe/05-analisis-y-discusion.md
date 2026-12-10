# 7. Análisis y Discusión

## Evaluación frente a los objetivos planteados

Los resultados obtenidos demuestran que el prototipo **Smart Hotel** cumple con los objetivos planteados al integrar control físico autónomo en el borde con una arquitectura *serverless* segura en AWS y una interfaz web centralizada. La decisión de mantener una máquina de estados finitos no bloqueante en el ESP32 resultó determinante: permitió atender simultáneamente el lector RFID, el sensor magnético, el servo, el motor paso a paso de la cochera (con recorridos de 23–24 segundos) y las comunicaciones Wi-Fi/MQTT sin congelar el sistema ni retrasar el disparo de la alarma ante intrusiones.

Asimismo, separar las órdenes de control (vía API Gateway + Lambda con validación JWT por departamento) de la telemetría en tiempo real (vía MQTT over WSS en modo solo lectura) aportó una capa de seguridad alineada con buenas prácticas de arquitectura IoT, evitando que un cliente web pueda publicar comandos arbitrarios directamente sobre el broker MQTT.

## Limitaciones encontradas

- **Dependencia de alimentación en cargas inductivas/motores**: al operar sobre una maqueta con módulos de 5 V, los picos de corriente de los actuadores mecánicos (especialmente el servomotor SG90) afectan a periféricos sensibles como la pantalla LCD I2C si comparten la misma línea de alimentación sin desacople adecuado.
- **Conectividad Wi-Fi en banda 2.4 GHz**: tanto el ESP32 como la ESP32-CAM y la Raspberry Pi Zero W dependen exclusivamente de redes en 2.4 GHz; cambios de red local o de punto de acceso obligan a actualizar credenciales Wi-Fi en los dispositivos.
- **Capacidad de cómputo de la Raspberry Pi Zero W**: al tratarse de una placa de recursos reducidos, la transmisión continua en H.264 hacia Kinesis Video Streams requiere codificación por hardware (`v4l2h264enc`) y parámetros moderados (`640×480` a `15 fps` y `600 kbps`) para evitar saturación de CPU o pérdida de paquetes.
- **Ausencia de sensores de fin de carrera en la cochera**: el recorrido del portón se controla por temporización calibrada (`24 s` subida / `23 s` bajada), lo cual funciona adecuadamente en el prototipo pero depende de que el portón inicie desde una posición conocida.

## Problemas técnicos encontrados y soluciones aplicadas

Durante las pruebas de integración se presentaron incidentes técnicos reales propios de sistemas IoT híbridos, cada uno diagnosticado y resuelto sistemáticamente:

1. **Desconexión inmediata de MQTT over WSS en la aplicación web**:
   - *Causa*: AWS IoT Core exige que cada identidad autenticada de Cognito Identity Pool tenga asociada explícitamente una *IoT Policy* (`AttachPolicy`) además del rol IAM del *Identity Pool*. Aunque el backend ya exponía el endpoint idempotente `POST /iot/attach-policy`, el cliente web intentaba abrir el WebSocket sin invocarlo previamente, por lo que AWS cerraba la conexión al instante y las tarjetas de telemetría quedaban en estado *"Esperando datos"*.
   - *Solución*: se actualizó `apps/cindycomplex-iot/src/services/mqtt.ts` para invocar `POST /iot/attach-policy` con el ID token antes de solicitar credenciales temporales y abrir la conexión SigV4, se recompiló la SPA y se desplegó en S3 invalidando la caché de CloudFront.
2. **Corrupción de caracteres y bloques sólidos en la pantalla LCD 16×2 tras abrir la puerta**:
   - *Causa*: el pico de corriente e interferencia electromagnética (EMI) generados por el servomotor SG90 al girar provocaban una micro-caída de voltaje y desincronización en el bus I2C (`GPIO 21`/`GPIO 22`) del controlador HD44780 de la LCD, mostrando una fila de 16 bloques o caracteres corruptos.
   - *Solución*: se identificó la necesidad de aislar la alimentación de 5 V del servomotor respecto del ESP32/LCD manteniendo GND común, alejar físicamente los cables `SDA`/`SCL` del cableado del servo y contemplar filtrado capacitivo (`470 µF`–`1000 µF`) junto con re-inicialización por software de la LCD.
3. **Falla de conexión de la Raspberry Pi Zero W al cambiar de red Wi-Fi**:
   - *Causa*: al inspeccionar la partición `rootfs` de la microSD (`/etc/NetworkManager/system-connections/`), se detectó un error tipográfico en el perfil guardado (`grupocino.nmconnection` en lugar de `grupocinco`), lo que impedía que la placa se conectara al punto de acceso y dejaba sin fragmentos activos al stream de KVS (`ResourceNotFoundException` → HTTP `404` en `/camera/stream`).
   - *Solución*: se creó el perfil correcto `grupocinco.nmconnection` con permisos `0600` (`root:root`) y prioridad de autoconexión en NetworkManager, eliminando el archivo con error tipográfico.
4. **Calibración de tiempos de la cochera y estado inicial de relés**:
   - *Causa*: los tiempos iniciales de giro del motor paso a paso resultaron cortos para el recorrido físico real del portón y los relés de lógica activa en bajo (`Active-LOW`) requerían garantizar estado `HIGH` (apagado) desde el arranque.
   - *Solución*: se ajustaron los tiempos de subida y bajada a `24 s` y `23 s` respectivamente y se fijó la inicialización segura de los pines de relé en `HIGH` antes de habilitar salidas.

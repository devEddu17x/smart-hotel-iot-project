# 9. Recomendaciones y Trabajo Futuro

## Mejoras técnicas y optimización de hardware

- **Aislamiento eléctrico y filtrado de potencia**: incorporar una fuente regulada independiente de 5 V / 2–3 A exclusivamente para motores (servomotor SG90, motor paso a paso 28BYJ-48) y bobinas de relés, añadiendo capacitores electrolíticos de desacople (`470 µF`–`1000 µF`) y capacitores cerámicos (`100 nF`) en las líneas de alimentación de la LCD I2C y del ESP32 para eliminar por completo los reinicios y la corrupción I2C por ruido electromagnético.
- **Sensores de fin de carrera en la cochera**: añadir dos microinterruptores (*limit switches*) o sensores de efecto Hall en los topes superior e inferior del portón para detener el motor paso a paso por posición física real en lugar de depender únicamente de tiempos fijos (`24 s` / `23 s`).
- **Auto-recuperación de la pantalla LCD por software**: agregar una rutina de re-inicialización periódica o posterior al accionamiento del servomotor en el firmware del ESP32 para restaurar el controlador HD44780 automáticamente ante cualquier interferencia en el bus I2C.
- **Respaldo de energía (UPS de baja tensión)**: integrar una batería recargable (por ejemplo, Li-Ion con módulo cargador/elevador 5 V) para mantener el control de acceso RFID y la alarma operativos incluso durante cortes de energía eléctrica.
- **Transición a escala real**: en una futura implementación en un edificio real, reemplazar los módulos de demostración por cerraduras electromagnéticas de 12 V con etapa de potencia certificada, relés de estado sólido o contactores normalizados para cargas de 220 V AC y cableado apantallado para los buses de comunicación.

## Nuevas funcionalidades y optimización de software

- **Sincronización dinámica de tarjetas RFID hacia el borde**: extender la arquitectura para que las altas y bajas de tarjetas realizadas desde la web en `smart-hotel-rfid-cards-{env}` se repliquen automáticamente en la memoria no volátil (NVS/Preferences) del ESP32 vía *Device Shadow* o tópico MQTT dedicado, manteniendo actualizada la validación local sin reprogramar el firmware.
- **Notificaciones push y alertas multicanal**: integrar Amazon SNS, correo electrónico (Amazon SES) o mensajería instantánea (Telegram/WhatsApp) disparados desde `EventsToDynamoRule` ante eventos críticos (`DOOR_FORCED` y accesos RFID denegados reiterados).
- **Aplicación móvil nativa Android**: aprovechar la API HTTP v2, Cognito y los tópicos MQTT over WSS ya desplegados para desarrollar el cliente móvil nativo (con reproducción HLS mediante Media3/ExoPlayer) y soporte de notificaciones nativas.
- **Aprovisionamiento simplificado de Wi-Fi (*Wi-Fi Provisioning*)**: implementar un portal cautivo inicial en el ESP32 y la Raspberry Pi (o configuración por Bluetooth Low Energy) que permita cambiar de red Wi-Fi sin necesidad de recompilar código ni extraer la tarjeta microSD.
- **Analítica de video inteligente**: conectar el stream de Amazon Kinesis Video Streams con servicios de visión por computadora (como Amazon Rekognition o detección de movimiento en el borde) para generar alertas automáticas solo cuando exista presencia humana en la entrada o activar capturas bajo demanda en la ESP32-CAM al producirse un evento de puerta forzada.

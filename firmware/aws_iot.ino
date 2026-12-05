// ============================================================================
// AWS IoT Core integration (MQTT over TLS 1.2 / mTLS, port 8883)
// See docs/integration-hardware.md, section 2.
//
// Required libraries (Arduino IDE > Library Manager):
//   - PubSubClient (Nick O'Leary)
//   - ArduinoJson  (Benoit Blanchon, v7)
//
// Local operation never depends on the cloud: if Wi-Fi or AWS is down, the
// FSM, RFID, garage, door and lights keep working and this module just retries.
// ============================================================================
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <time.h>
#include "secrets.h"

// Firmware department index (0, 1, 2) -> cloud department id
static const char *AWS_DEPTOS[3] = {"201", "301", "401"};

WiFiClientSecure awsNet;
PubSubClient awsMqtt(awsNet);

String tShadowUpdate, tShadowGet, tShadowDelta, tShadowGetAccepted;
String tEvents, tTelemetry, tCmdGarage, tCmdDoor, tCmdAlarm;

const unsigned long AWS_REINTENTO_MS = 15000;
const unsigned long AWS_TELEMETRIA_MS = 5000;
const long AWS_CMD_MAX_EDAD_S = 60; // ignore garage/door commands older than this

unsigned long awsUltimoIntentoMs = 0;
unsigned long awsUltimaTelemetriaMs = 0;
bool awsReportePendiente = false;
bool awsEsperandoGet = false;
unsigned long awsGetPedidoMs = 0;
bool awsTelemetriaPendiente = false;

// Last values seen, used to detect changes and report them
bool awsLuzPrev[3] = {false, false, false};
EstadoCochera awsCocheraPrev = COCHERA_CERRADA;
EstadoSistema awsEstadoPrev = ESTADO_CERRADO;
int awsPuertaPrev = LOW;

// ----------------------------------------------------------------------------
// Helpers
// ----------------------------------------------------------------------------
bool awsLuz(int i)
{
  return i == 0 ? estadoLuz1 : (i == 1 ? estadoLuz2 : estadoLuz3);
}

const char *awsGarageStr()
{
  switch (estadoCochera)
  {
  case COCHERA_ABRIENDO:
    return "opening";
  case COCHERA_CERRANDO:
    return "closing";
  case COCHERA_ABIERTA:
    return "Abierta";
  default:
    return "Cerrada";
  }
}

const char *awsEstadoStr()
{
  switch (estadoActual)
  {
  case ESTADO_ACCESO_PERMITIDO:
    return "ACCESS_GRANTED";
  case ESTADO_PUERTA_ABIERTA_OK:
    return "DOOR_OPEN_OK";
  case ESTADO_ALARMA:
    return "ALARM";
  default:
    return "CLOSED";
  }
}

bool awsRelojListo()
{
  return time(nullptr) > 1700000000;
}

void awsPublicar(const String &topic, JsonDocument &doc)
{
  if (!awsMqtt.connected())
    return;
  String payload;
  serializeJson(doc, payload);
  if (!awsMqtt.publish(topic.c_str(), payload.c_str()))
  {
    Serial.printf("[AWS] Publish failed on %s\n", topic.c_str());
  }
}

// ----------------------------------------------------------------------------
// Outgoing messages
// ----------------------------------------------------------------------------
// Reports current lights + garage. Desired lights are set to the same values so
// local changes (RFID/web/buttons) are not reverted by a stale cloud delta.
void awsReportarShadow()
{
  JsonDocument doc;
  JsonObject reported = doc["state"]["reported"].to<JsonObject>();
  JsonObject desired = doc["state"]["desired"].to<JsonObject>();
  for (int i = 0; i < 3; i++)
  {
    reported["lights"][AWS_DEPTOS[i]] = awsLuz(i);
    desired["lights"][AWS_DEPTOS[i]] = awsLuz(i);
  }
  reported["garage"] = awsGarageStr();
  awsPublicar(tShadowUpdate, doc);
}

void awsPublicarTelemetria()
{
  JsonDocument doc;
  doc["door"] = estadoPuertaActual == HIGH ? "open" : "closed";
  doc["doorServoOpen"] = servoPuertaAbierto;
  doc["state"] = awsEstadoStr();
  doc["alarm"] = estadoActual == ESTADO_ALARMA;
  doc["garage"] = awsGarageStr();
  for (int i = 0; i < 3; i++)
  {
    doc["lights"][AWS_DEPTOS[i]] = awsLuz(i);
  }
  doc["rssi"] = WiFi.RSSI();
  if (awsRelojListo())
    doc["ts"] = (long)time(nullptr);
  awsPublicar(tTelemetry, doc);
}

void awsPublicarEvento(const char *tipo, const char *depto)
{
  JsonDocument doc;
  doc["eventType"] = tipo;
  doc["departmentId"] = depto;
  awsPublicar(tEvents, doc);
}

// Called from actualizarRFID() in firmware.ino
void awsEventoRFID(const String &uid, int idxResidente, bool permitido)
{
  if (!awsMqtt.connected())
    return;
  String cardUid = uid;
  cardUid.replace(":", ""); // "80:E7:EC:DB" -> "80E7ECDB" (API format)

  JsonDocument doc;
  doc["eventType"] = "RFID_ACCESS";
  doc["departmentId"] = (permitido && idxResidente >= 0 && idxResidente < 3) ? AWS_DEPTOS[idxResidente] : "unknown";
  doc["cardUid"] = cardUid;
  doc["allowed"] = permitido;
  if (permitido && idxResidente >= 0)
    doc["residentName"] = RESIDENTES[idxResidente].nombre;
  awsPublicar(tEvents, doc);
}

// ----------------------------------------------------------------------------
// Incoming messages (never publish from inside the callback: PubSubClient
// shares one buffer for in/out, so we only set flags here)
// ----------------------------------------------------------------------------
void awsAplicarLuces(JsonVariant luces)
{
  if (!luces.is<JsonObject>())
    return;
  for (int i = 0; i < 3; i++)
  {
    JsonVariant v = luces[AWS_DEPTOS[i]];
    if (v.is<bool>() && v.as<bool>() != awsLuz(i))
    {
      setLuzDpto(i + 1, v.as<bool>());
    }
  }
  awsReportePendiente = true;
}

bool awsComandoVigente(JsonDocument &doc)
{
  if (!awsRelojListo() || !doc["ts"].is<long>())
    return true; // no reliable clock: accept
  long edad = (long)time(nullptr) - doc["ts"].as<long>();
  if (edad > AWS_CMD_MAX_EDAD_S || edad < -AWS_CMD_MAX_EDAD_S)
  {
    Serial.printf("[AWS] Command ignored (too old: %ld s)\n", edad);
    return false;
  }
  return true;
}

void awsCallback(char *topic, byte *payload, unsigned int length)
{
  JsonDocument doc;
  if (deserializeJson(doc, payload, length))
  {
    Serial.printf("[AWS] Invalid JSON on %s\n", topic);
    return;
  }
  String t(topic);
  Serial.printf("[AWS] <- %s\n", topic);

  if (t == tShadowDelta)
  {
    awsAplicarLuces(doc["state"]["lights"]);
  }
  else if (t == tShadowGetAccepted)
  {
    // Only apply what is still pending (desired != reported), so light
    // changes made locally while offline are not reverted.
    awsAplicarLuces(doc["state"]["delta"]["lights"]);
    awsEsperandoGet = false;
    awsReportePendiente = true;
  }
  else if (t == tCmdGarage)
  {
    if (!awsComandoVigente(doc))
      return;
    String accion = doc["action"] | "";
    bool enMovimiento = estadoCochera == COCHERA_ABRIENDO || estadoCochera == COCHERA_CERRANDO;
    if (accion == "open" && !enMovimiento)
      iniciarAperturaCochera();
    else if (accion == "close" && !enMovimiento)
      iniciarCierreCochera();
    else if (accion == "stop" && enMovimiento)
      detenerCochera();
    awsReportePendiente = true;
  }
  else if (t == tCmdDoor)
  {
    if (!awsComandoVigente(doc))
      return;
    if (String(doc["action"] | "") == "open")
    {
      // Same flow as a valid RFID card, so opening the door does not trigger the alarm
      if (estadoActual == ESTADO_ALARMA)
        desarmarAlarma("Apertura remota (app/web)");
      estadoActual = ESTADO_ACCESO_PERMITIDO;
      tiempoVentanaAcceso = millis();
      dispararBuzzer(BUZ_APROBATORIO);
      abrirPuertaServo();
    }
  }
  else if (t == tCmdAlarm)
  {
    if (String(doc["action"] | "") == "silence")
    {
      if (estadoActual == ESTADO_ALARMA)
        desarmarAlarma("Silenciada remotamente (app/web)");
      else
        dispararBuzzer(BUZ_SILENCIO);
      awsTelemetriaPendiente = true;
    }
  }
}

// ----------------------------------------------------------------------------
// Connection
// ----------------------------------------------------------------------------
void awsConectar()
{
  Serial.printf("[AWS] Connecting to %s as %s...\n", AWS_IOT_ENDPOINT, AWS_THING_NAME);
  if (!awsMqtt.connect(AWS_THING_NAME))
  {
    Serial.printf("[AWS] Connection failed (state %d). Retrying in %lus.\n", awsMqtt.state(), AWS_REINTENTO_MS / 1000);
    return;
  }
  Serial.println(F("[AWS] Connected to AWS IoT Core."));

  awsMqtt.subscribe(tShadowDelta.c_str(), 1);
  awsMqtt.subscribe(tShadowGetAccepted.c_str(), 1);
  awsMqtt.subscribe(tCmdGarage.c_str(), 1);
  awsMqtt.subscribe(tCmdDoor.c_str(), 1);
  awsMqtt.subscribe(tCmdAlarm.c_str(), 1);

  // Ask for the shadow to apply light commands sent while we were offline.
  // The local report waits for this answer (or 3 s) so it does not overwrite them.
  awsMqtt.publish(tShadowGet.c_str(), "{}");
  awsEsperandoGet = true;
  awsGetPedidoMs = millis();
  awsReportePendiente = true;
  awsTelemetriaPendiente = true;
}

void inicializarAWS()
{
  String env = AWS_ENV;
  String thing = AWS_THING_NAME;
  tShadowUpdate = "$aws/things/" + thing + "/shadow/update";
  tShadowGet = "$aws/things/" + thing + "/shadow/get";
  tShadowDelta = "$aws/things/" + thing + "/shadow/update/delta";
  tShadowGetAccepted = "$aws/things/" + thing + "/shadow/get/accepted";
  tEvents = "building/" + env + "/events";
  tTelemetry = "building/" + env + "/telemetry";
  tCmdGarage = "building/" + env + "/commands/garage";
  tCmdDoor = "building/" + env + "/commands/door";
  tCmdAlarm = "building/" + env + "/commands/alarm";

  awsNet.setCACert(AWS_CERT_CA);
  awsNet.setCertificate(AWS_CERT_CRT);
  awsNet.setPrivateKey(AWS_CERT_PRIVATE);

  awsMqtt.setServer(AWS_IOT_ENDPOINT, 8883);
  awsMqtt.setBufferSize(2048);
  awsMqtt.setKeepAlive(30);
  awsMqtt.setSocketTimeout(5);
  awsMqtt.setCallback(awsCallback);

  configTime(0, 0, "pool.ntp.org", "time.google.com");

  for (int i = 0; i < 3; i++)
    awsLuzPrev[i] = awsLuz(i);
  awsCocheraPrev = estadoCochera;
  awsEstadoPrev = estadoActual;
  awsPuertaPrev = estadoPuertaActual;

  // Force the first attempt right away
  awsUltimoIntentoMs = millis() - AWS_REINTENTO_MS;
  Serial.println(F("[AWS] Module initialized."));
}

void actualizarAWS(unsigned long ahora)
{
  // Detect local changes (RFID, web, sensors) even while offline
  bool cambioShadow = false;
  for (int i = 0; i < 3; i++)
  {
    if (awsLuz(i) != awsLuzPrev[i])
    {
      awsLuzPrev[i] = awsLuz(i);
      cambioShadow = true;
    }
  }
  if (estadoCochera != awsCocheraPrev)
  {
    awsCocheraPrev = estadoCochera;
    cambioShadow = true;
  }
  if (cambioShadow)
  {
    awsReportePendiente = true;
    awsTelemetriaPendiente = true;
  }
  if (estadoPuertaActual != awsPuertaPrev)
  {
    awsPuertaPrev = estadoPuertaActual;
    awsTelemetriaPendiente = true;
  }
  if (estadoActual != awsEstadoPrev)
  {
    if (estadoActual == ESTADO_ALARMA)
      awsPublicarEvento("DOOR_FORCED", "common");
    else if (awsEstadoPrev == ESTADO_ALARMA)
      awsPublicarEvento("ALARM_CLEARED", "common");
    awsEstadoPrev = estadoActual;
    awsTelemetriaPendiente = true;
  }

  if (WiFi.status() != WL_CONNECTED)
    return;

  if (!awsMqtt.connected())
  {
    if (ahora - awsUltimoIntentoMs >= AWS_REINTENTO_MS)
    {
      awsUltimoIntentoMs = ahora;
      awsConectar();
    }
    return;
  }

  awsMqtt.loop();

  if (awsEsperandoGet && ahora - awsGetPedidoMs >= 3000)
    awsEsperandoGet = false;

  if (awsReportePendiente && !awsEsperandoGet)
  {
    awsReportePendiente = false;
    awsReportarShadow();
  }
  if (awsTelemetriaPendiente || ahora - awsUltimaTelemetriaMs >= AWS_TELEMETRIA_MS)
  {
    awsTelemetriaPendiente = false;
    awsUltimaTelemetriaMs = ahora;
    awsPublicarTelemetria();
  }
}

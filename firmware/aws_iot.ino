// ============================================================================
// AWS IoT Core integration (MQTT over TLS 1.2 / mTLS, port 8883)
// See docs/integration-hardware.md, section 2.
//
// Features:
//   - Device Shadow sync for lights and garage
//   - Named Shadow ("rfid") sync for dynamic RFID card database (persisted in NVS)
//   - Non-blocking LAN trigger to ESP32-CAM on door/garage/RFID events
//   - Local & RFID event publishing to building/<env>/events
// ============================================================================
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <time.h>
#include "secrets.h"

static const char *AWS_DEPTOS[3] = {"201", "301", "401"};
static const char *ESP32_CAM_MDNS_HOST = "http://esp32cam-edificio.local";

WiFiClientSecure awsNet;
PubSubClient awsMqtt(awsNet);

String tShadowUpdate, tShadowGet, tShadowDelta, tShadowGetAccepted;
String tRfidShadowGet, tRfidShadowGetAccepted, tRfidShadowUpdateAccepted, tRfidShadowUpdate;
String tEvents, tTelemetry, tCmdGarage, tCmdDoor, tCmdAlarm;

const unsigned long AWS_REINTENTO_MS = 15000;
const unsigned long AWS_TELEMETRIA_MS = 5000;
const long AWS_CMD_MAX_EDAD_S = 60;

unsigned long awsUltimoIntentoMs = 0;
unsigned long awsUltimaTelemetriaMs = 0;
bool awsReportePendiente = false;
bool awsRfidReportePendiente = false;
bool awsEsperandoGet = false;
unsigned long awsGetPedidoMs = 0;
bool awsTelemetriaPendiente = false;

bool awsLuzPrev[3] = {false, false, false};
EstadoCochera awsCocheraPrev = COCHERA_CERRADA;
EstadoSistema awsEstadoPrev = ESTADO_CERRADO;
int awsPuertaPrev = LOW;

// ----------------------------------------------------------------------------
// Non-blocking ESP32-CAM LAN trigger task
// ----------------------------------------------------------------------------
struct CamTriggerJob
{
  char eventId[48];
  char eventTs[40];
};

static void camTriggerTask(void *param)
{
  CamTriggerJob *job = static_cast<CamTriggerJob *>(param);
  if (WiFi.status() == WL_CONNECTED)
  {
    HTTPClient http;
    http.setConnectTimeout(1500);
    http.setTimeout(1500);
    String url = String(ESP32_CAM_MDNS_HOST) + "/trigger?eventId=" + String(job->eventId);
    if (strlen(job->eventTs) > 0)
    {
      url += "&ts=" + String(job->eventTs);
    }
    if (http.begin(url))
    {
      int code = http.GET();
      Serial.printf("[CAM-TRIGGER] %s -> HTTP %d\n", job->eventId, code);
      http.end();
    }
  }
  delete job;
  vTaskDelete(nullptr);
}

void awsDispararCamaraEvento(const String &eventId, const String &eventTs)
{
  if (WiFi.status() != WL_CONNECTED || eventId.length() == 0)
    return;
  CamTriggerJob *job = new CamTriggerJob();
  memset(job, 0, sizeof(CamTriggerJob));
  eventId.toCharArray(job->eventId, sizeof(job->eventId));
  eventTs.toCharArray(job->eventTs, sizeof(job->eventTs));
  if (xTaskCreate(camTriggerTask, "cam_trig", 4096, job, 1, nullptr) != pdPASS)
  {
    delete job;
  }
}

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

String awsGenerarEventId()
{
  unsigned long sec = awsRelojListo() ? (unsigned long)time(nullptr) : (millis() / 1000UL);
  char buf[40];
  snprintf(buf, sizeof(buf), "esp-%lu-%lu", sec, millis() % 100000UL);
  return String(buf);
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

void awsReportarRfidShadow()
{
  JsonDocument doc;
  doc["state"]["reported"]["cardCount"] = rfidDbCount;
  awsPublicar(tRfidShadowUpdate, doc);
}

void awsPublicarTelemetria()
{
  JsonDocument doc;
  doc["door"] = estadoPuertaActual == HIGH ? "open" : "closed";
  doc["doorServoOpen"] = servoPuertaAbierto;
  doc["state"] = awsEstadoStr();
  doc["alarm"] = estadoActual == ESTADO_ALARMA;
  doc["garage"] = awsGarageStr();
  doc["rfidCardCount"] = rfidDbCount;
  for (int i = 0; i < 3; i++)
  {
    doc["lights"][AWS_DEPTOS[i]] = awsLuz(i);
  }
  doc["rssi"] = WiFi.RSSI();
  if (awsRelojListo())
    doc["ts"] = (long)time(nullptr);
  awsPublicar(tTelemetry, doc);
}

void awsPublicarEvento(const char *tipo, const char *depto, const String &eventId = "")
{
  JsonDocument doc;
  doc["eventType"] = tipo;
  doc["departmentId"] = depto;
  if (eventId.length() > 0)
    doc["eventId"] = eventId;
  awsPublicar(tEvents, doc);
}

void awsEventoRFID(const String &uid, int idxResidente, bool permitido, const String &eventId)
{
  if (!awsMqtt.connected())
    return;
  String cardUid = uid;
  cardUid.replace(":", "");

  JsonDocument doc;
  doc["eventType"] = "RFID_ACCESS";
  doc["eventId"] = eventId;
  doc["cardUid"] = cardUid;
  doc["allowed"] = permitido;
  if (permitido && idxResidente >= 0 && idxResidente < rfidDbCount)
  {
    doc["departmentId"] = rfidDb[idxResidente].departmentId;
    doc["residentName"] = rfidDb[idxResidente].ownerName;
  }
  else
  {
    doc["departmentId"] = "unknown";
  }
  awsPublicar(tEvents, doc);
}

void awsEventoLocalLuz(int dpto, bool encender)
{
  if (!awsMqtt.connected() || dpto < 1 || dpto > 3)
    return;
  JsonDocument doc;
  doc["eventType"] = "LIGHT_LOCAL";
  doc["departmentId"] = AWS_DEPTOS[dpto - 1];
  doc["state"] = encender;
  doc["actorName"] = "Panel local ESP32";
  awsPublicar(tEvents, doc);
}

void awsEventoLocalCochera(const char *accion, const String &eventId)
{
  if (!awsMqtt.connected())
    return;
  JsonDocument doc;
  doc["eventType"] = "GARAGE_LOCAL";
  doc["eventId"] = eventId;
  doc["departmentId"] = "common";
  doc["action"] = accion;
  doc["actorName"] = "Panel local ESP32";
  awsPublicar(tEvents, doc);
}

void awsEventoLocalPuerta(const String &eventId)
{
  if (!awsMqtt.connected())
    return;
  JsonDocument doc;
  doc["eventType"] = "DOOR_LOCAL";
  doc["eventId"] = eventId;
  doc["departmentId"] = "common";
  doc["action"] = "open";
  doc["actorName"] = "Panel local ESP32";
  awsPublicar(tEvents, doc);
}

// ----------------------------------------------------------------------------
// Incoming messages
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

void awsAplicarListaRfid(JsonVariant cardsVar)
{
  if (!cardsVar.is<JsonArray>())
    return;
  JsonArray arr = cardsVar.as<JsonArray>();
  int count = 0;
  for (JsonObject obj : arr)
  {
    if (count >= MAX_RFID_CARDS)
      break;
    const char *u = obj["u"] | "";
    const char *d = obj["d"] | "";
    const char *n = obj["n"] | "";
    if (strlen(u) < 4)
      continue;
    strncpy(rfidDb[count].uidHex, u, sizeof(rfidDb[count].uidHex) - 1);
    rfidDb[count].uidHex[sizeof(rfidDb[count].uidHex) - 1] = '\0';
    strncpy(rfidDb[count].departmentId, d, sizeof(rfidDb[count].departmentId) - 1);
    rfidDb[count].departmentId[sizeof(rfidDb[count].departmentId) - 1] = '\0';
    strncpy(rfidDb[count].ownerName, n, sizeof(rfidDb[count].ownerName) - 1);
    rfidDb[count].ownerName[sizeof(rfidDb[count].ownerName) - 1] = '\0';
    count++;
  }
  rfidDbCount = count;
  guardarBaseRfidNvs();
  awsRfidReportePendiente = true;
  Serial.printf("[AWS] RFID database synced: %d active card(s).\n", rfidDbCount);
}

bool awsComandoVigente(JsonDocument &doc)
{
  if (!awsRelojListo() || !doc["ts"].is<long>())
    return true;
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
    awsAplicarLuces(doc["state"]["delta"]["lights"]);
    awsEsperandoGet = false;
    awsReportePendiente = true;
  }
  else if (t == tRfidShadowGetAccepted || t == tRfidShadowUpdateAccepted)
  {
    awsAplicarListaRfid(doc["state"]["desired"]["cards"]);
  }
  else if (t == tCmdGarage)
  {
    if (!awsComandoVigente(doc))
      return;
    String accion = doc["action"] | "";
    String eventId = doc["eventId"] | "";
    String eventTs = doc["eventTimestamp"] | "";
    bool enMovimiento = estadoCochera == COCHERA_ABRIENDO || estadoCochera == COCHERA_CERRANDO;
    if (accion == "open" && !enMovimiento)
    {
      iniciarAperturaCochera();
      if (eventId.length() > 0)
        awsDispararCamaraEvento(eventId, eventTs);
    }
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
      String eventId = doc["eventId"] | "";
      String eventTs = doc["eventTimestamp"] | "";
      if (estadoActual == ESTADO_ALARMA)
        desarmarAlarma("Apertura remota (app/web)");
      estadoActual = ESTADO_ACCESO_PERMITIDO;
      tiempoVentanaAcceso = millis();
      dispararBuzzer(BUZ_APROBATORIO);
      abrirPuertaServo();
      if (eventId.length() > 0)
        awsDispararCamaraEvento(eventId, eventTs);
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
  awsMqtt.subscribe(tRfidShadowGetAccepted.c_str(), 1);
  awsMqtt.subscribe(tRfidShadowUpdateAccepted.c_str(), 1);
  awsMqtt.subscribe(tCmdGarage.c_str(), 1);
  awsMqtt.subscribe(tCmdDoor.c_str(), 1);
  awsMqtt.subscribe(tCmdAlarm.c_str(), 1);

  awsMqtt.publish(tShadowGet.c_str(), "{}");
  awsMqtt.publish(tRfidShadowGet.c_str(), "{}");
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
  tRfidShadowGet = "$aws/things/" + thing + "/shadow/name/rfid/get";
  tRfidShadowGetAccepted = "$aws/things/" + thing + "/shadow/name/rfid/get/accepted";
  tRfidShadowUpdateAccepted = "$aws/things/" + thing + "/shadow/name/rfid/update/accepted";
  tRfidShadowUpdate = "$aws/things/" + thing + "/shadow/name/rfid/update";
  tEvents = "building/" + env + "/events";
  tTelemetry = "building/" + env + "/telemetry";
  tCmdGarage = "building/" + env + "/commands/garage";
  tCmdDoor = "building/" + env + "/commands/door";
  tCmdAlarm = "building/" + env + "/commands/alarm";

  awsNet.setCACert(AWS_CERT_CA);
  awsNet.setCertificate(AWS_CERT_CRT);
  awsNet.setPrivateKey(AWS_CERT_PRIVATE);

  awsMqtt.setServer(AWS_IOT_ENDPOINT, 8883);
  awsMqtt.setBufferSize(4096);
  awsMqtt.setKeepAlive(30);
  awsMqtt.setSocketTimeout(5);
  awsMqtt.setCallback(awsCallback);

  configTime(0, 0, "pool.ntp.org", "time.google.com");

  for (int i = 0; i < 3; i++)
    awsLuzPrev[i] = awsLuz(i);
  awsCocheraPrev = estadoCochera;
  awsEstadoPrev = estadoActual;
  awsPuertaPrev = estadoPuertaActual;

  awsUltimoIntentoMs = millis() - AWS_REINTENTO_MS;
  Serial.println(F("[AWS] Module initialized."));
}

void actualizarAWS(unsigned long ahora)
{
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
    {
      String eventId = awsGenerarEventId();
      awsDispararCamaraEvento(eventId, "");
      awsPublicarEvento("DOOR_FORCED", "common", eventId);
    }
    else if (awsEstadoPrev == ESTADO_ALARMA)
    {
      awsPublicarEvento("ALARM_CLEARED", "common");
    }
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
  if (awsRfidReportePendiente)
  {
    awsRfidReportePendiente = false;
    awsReportarRfidShadow();
  }
  if (awsTelemetriaPendiente || ahora - awsUltimaTelemetriaMs >= AWS_TELEMETRIA_MS)
  {
    awsTelemetriaPendiente = false;
    awsUltimaTelemetriaMs = ahora;
    awsPublicarTelemetria();
  }
}

/**
 * Smart Hotel IoT - ESP32-CAM (AI-Thinker) -> S3 snapshots
 *
 * Flow (docs/integration-hardware.md, section 3):
 *   1. POST <API_URL>/camera/snapshots/upload-url  with header X-Device-Key
 *      -> {"key": "snapshots/...jpg", "uploadUrl": "https://..."}
 *   2. PUT <uploadUrl> with Content-Type: image/jpeg and the JPEG bytes
 *
 * Arduino IDE:
 *   - Board: "AI Thinker ESP32-CAM" (esp32 core by Espressif)
 *   - PSRAM: Enabled
 *   - Upload with the ESP32-CAM-MB base (micro-USB)
 *
 * Copy secrets.example.h to secrets.h and configure Wi-Fi.
 * Open the IP printed on Serial at 115200 baud to test local snapshots.
 */
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include "esp_camera.h"
#include <WebServer.h>
#include <ESPmDNS.h>
#include <time.h>
#include "aws_roots.h"
#if __has_include("secrets.h")
#include "secrets.h"
#else
#include "secrets.example.h"
#endif

const unsigned long SNAPSHOT_INTERVAL_MS = 60UL * 1000UL;
WebServer cameraServer(80);
bool networkAnnounced = false;
unsigned long lastWiFiAttempt = 0;

// On-demand event snapshot queue (triggered by main ESP32 over LAN)
bool pendingEventShot = false;
String pendingEventId = "";
String pendingEventTs = "";

// AI-Thinker ESP32-CAM pin map
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27
#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22
#define FLASH_LED_GPIO     4

unsigned long lastShot = 0;

bool initCamera() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer   = LEDC_TIMER_0;
  c.pin_d0 = Y2_GPIO_NUM;  c.pin_d1 = Y3_GPIO_NUM;
  c.pin_d2 = Y4_GPIO_NUM;  c.pin_d3 = Y5_GPIO_NUM;
  c.pin_d4 = Y6_GPIO_NUM;  c.pin_d5 = Y7_GPIO_NUM;
  c.pin_d6 = Y8_GPIO_NUM;  c.pin_d7 = Y9_GPIO_NUM;
  c.pin_xclk = XCLK_GPIO_NUM;   c.pin_pclk = PCLK_GPIO_NUM;
  c.pin_vsync = VSYNC_GPIO_NUM; c.pin_href = HREF_GPIO_NUM;
  c.pin_sccb_sda = SIOD_GPIO_NUM; c.pin_sccb_scl = SIOC_GPIO_NUM;
  c.pin_pwdn = PWDN_GPIO_NUM;   c.pin_reset = RESET_GPIO_NUM;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_JPEG;
  c.frame_size   = psramFound() ? FRAMESIZE_VGA : FRAMESIZE_QVGA;
  c.jpeg_quality = 12;
  c.fb_count     = psramFound() ? 2 : 1;
  c.fb_location  = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  c.grab_mode    = CAMERA_GRAB_LATEST;

  esp_err_t err = esp_camera_init(&c);
  if (err != ESP_OK) {
    Serial.printf("[CAM] init failed: 0x%x\n", err);
    return false;
  }
  return true;
}

bool cloudConfigured() {
  return String(API_URL).startsWith("https://") && strlen(DEVICE_KEY) > 0
      && String(DEVICE_KEY) != "PEGA_AQUI_LA_DEVICE_API_KEY";
}

void captureLocal() {
  camera_fb_t* frame = esp_camera_fb_get();
  if (!frame) {
    cameraServer.send(503, "text/plain", "Camera capture failed");
    Serial.println("[CAM] local capture failed");
    return;
  }
  cameraServer.sendHeader("Cache-Control", "no-store");
  cameraServer.setContentLength(frame->len);
  cameraServer.send(200, "image/jpeg", "");
  WiFiClient connection = cameraServer.client();
  size_t written = connection.write(frame->buf, frame->len);
  Serial.printf("[CAM] local JPEG: %u/%u bytes\n", (unsigned)written, (unsigned)frame->len);
  esp_camera_fb_return(frame);
}

void startLocalCamera() {
  cameraServer.on("/", HTTP_GET, []() {
    cameraServer.send(200, "text/html", R"HTML(<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>ESP32-CAM</title><style>body{background:#131821;color:#eee;font:18px sans-serif;margin:24px}img{display:block;max-width:100%;margin-top:20px}</style>
<h1>ESP32-CAM</h1><p id="status">Connecting to camera...</p><img id="camera" alt="Camera snapshot">
<script>const photo=document.getElementById('camera'),status=document.getElementById('status');
function refresh(){photo.src='/capture?t='+Date.now()}
photo.onload=()=>{status.textContent='Camera connected. Photo updated '+new Date().toLocaleTimeString();setTimeout(refresh,1000)};
photo.onerror=()=>{status.textContent='Capture failed. Retrying...';setTimeout(refresh,3000)};refresh();</script></html>)HTML");
  });
  cameraServer.on("/capture", HTTP_GET, captureLocal);
  cameraServer.on("/trigger", HTTP_ANY, []() {
    String eventId = cameraServer.hasArg("eventId") ? cameraServer.arg("eventId") : "";
    String eventTs = cameraServer.hasArg("ts") ? cameraServer.arg("ts") : "";
    pendingEventId = eventId;
    pendingEventTs = eventTs;
    pendingEventShot = true;
    Serial.printf("[CAM] Event snapshot queued (eventId=%s)\n", eventId.c_str());
    cameraServer.send(202, "application/json", "{\"queued\":true}");
  });
  cameraServer.on("/health", HTTP_GET, []() {
    cameraServer.send(200, "application/json", "{\"device\":\"esp32cam\",\"cameraInitialized\":true}");
  });
  cameraServer.begin();
}

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) {
    if (!networkAnnounced) {
      networkAnnounced = true;
      lastShot = millis() - SNAPSHOT_INTERVAL_MS;
      configTime(0, 0, "pool.ntp.org", "time.google.com");
      Serial.printf("[WIFI] IP: http://%s/\n", WiFi.localIP().toString().c_str());
      if (MDNS.begin("esp32cam-edificio")) MDNS.addService("http", "tcp", 80);
    }
    return;
  }
  if (networkAnnounced) {
    networkAnnounced = false;
    MDNS.end();
    Serial.println("[WIFI] Disconnected");
  }
  if (millis() - lastWiFiAttempt >= 30000) {
    lastWiFiAttempt = millis();
    Serial.printf("[WIFI] Retrying %s\n", WIFI_SSID);
    WiFi.reconnect();
  }
}

// Extracts a string value from a flat JSON object without extra libraries.
String jsonString(const String& json, const String& field) {
  String needle = "\"" + field + "\"";
  int i = json.indexOf(needle);
  if (i < 0) return "";
  i = json.indexOf(':', i);
  i = json.indexOf('"', i);
  if (i < 0) return "";
  int j = json.indexOf('"', i + 1);
  String v = json.substring(i + 1, j);
  v.replace("\\/", "/");
  v.replace("\\u0026", "&");
  return v;
}

bool requestUploadUrl(String& uploadUrl, String& key, const String& eventId = "", const String& eventTs = "") {
  WiFiClientSecure client;
  client.setCACert(AWS_ROOT_CERTS);
  HTTPClient http;
  http.setConnectTimeout(15000);
  http.setTimeout(15000);
  String url = String(API_URL) + "/camera/snapshots/upload-url";
  if (!http.begin(client, url)) return false;
  http.addHeader("X-Device-Key", DEVICE_KEY);
  http.addHeader("Content-Type", "application/json");
  String payload = "{}";
  if (eventId.length() > 0) {
    payload = "{\"eventId\":\"" + eventId + "\"";
    if (eventTs.length() > 0) {
      payload += ",\"eventTimestamp\":\"" + eventTs + "\"";
    }
    payload += "}";
  }
  int code = http.POST(payload);
  String body = http.getString();
  http.end();
  if (code != 200) {
    Serial.printf("[API] upload-url HTTP %d: %s\n", code, body.c_str());
    return false;
  }
  uploadUrl = jsonString(body, "uploadUrl");
  key = jsonString(body, "key");
  return uploadUrl.length() > 0;
}

class FrameStream : public Stream {
 public:
  FrameStream(const uint8_t* data, size_t size) : data_(data), size_(size), offset_(0) {}
  int available() override { return size_ - offset_; }
  int read() override { return offset_ < size_ ? data_[offset_++] : -1; }
  int peek() override { return offset_ < size_ ? data_[offset_] : -1; }
  void flush() override {}
  size_t write(uint8_t) override { return 0; }
 private:
  const uint8_t* data_;
  size_t size_;
  size_t offset_;
};

bool uploadJpeg(const String& uploadUrl, uint8_t* buf, size_t len) {
  WiFiClientSecure client;
  client.setCACert(AWS_ROOT_CERTS);
  client.setHandshakeTimeout(20);
  HTTPClient http;
  http.setConnectTimeout(20000);
  http.setTimeout(20000);
  if (!http.begin(client, uploadUrl)) return false;
  http.addHeader("Content-Type", "image/jpeg");
  FrameStream frame(buf, len);
  int code = http.sendRequest("PUT", &frame, len);
  if (code != 200) {
    Serial.printf("[S3] PUT HTTP %d: %s\n", code, http.getString().c_str());
    if (code < 0) {
      char error[160] = {};
      int tlsError = client.lastError(error, sizeof(error));
      Serial.printf("[S3] %s; TLS %d: %s; free heap: %u\n",
                    HTTPClient::errorToString(code).c_str(), tlsError, error,
                    (unsigned)ESP.getFreeHeap());
    }
  }
  http.end();
  return code == 200;
}

void takeAndUploadSnapshot(const String& eventId = "", const String& eventTs = "") {
  if (!cloudConfigured() || WiFi.status() != WL_CONNECTED) return;
  if (time(nullptr) < 1704067200) {
    Serial.println("[TIME] Waiting for network time before HTTPS upload");
    lastShot = millis() - SNAPSHOT_INTERVAL_MS + 5000;
    return;
  }

  Serial.printf("[NET] Wi-Fi signal: %d dBm; free heap: %u bytes\n",
                WiFi.RSSI(), (unsigned)ESP.getFreeHeap());

  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) {
    Serial.println("[CAM] capture failed");
    return;
  }

  String uploadUrl, key;
  if (requestUploadUrl(uploadUrl, key, eventId, eventTs)) {
    bool ok = uploadJpeg(uploadUrl, fb->buf, fb->len);
    Serial.printf("[SNAP] %s (%u bytes) -> %s\n", key.c_str(), fb->len, ok ? "OK" : "FAILED");
  }
  esp_camera_fb_return(fb);
}

void setup() {
  Serial.begin(115200);
  pinMode(FLASH_LED_GPIO, OUTPUT);
  digitalWrite(FLASH_LED_GPIO, LOW);

  if (!initCamera()) {
    delay(5000);
    ESP.restart();
  }
  Serial.printf("[CAM] Camera initialized, PSRAM: %s\n", psramFound() ? "yes" : "no");
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.printf("[WIFI] Connecting to %s\n", WIFI_SSID);
  lastWiFiAttempt = millis();
  startLocalCamera();
  if (!cloudConfigured()) Serial.println("[AWS] Cloud upload disabled: configure API_URL and DEVICE_KEY in secrets.h");
  lastShot = millis();
}

void loop() {
  connectWiFi();
  cameraServer.handleClient();
  if (pendingEventShot) {
    pendingEventShot = false;
    String eid = pendingEventId;
    String ets = pendingEventTs;
    pendingEventId = "";
    pendingEventTs = "";
    takeAndUploadSnapshot(eid, ets);
    lastShot = millis();
  } else if (millis() - lastShot >= SNAPSHOT_INTERVAL_MS) {
    lastShot = millis();
    takeAndUploadSnapshot();
  }
  delay(2);
}

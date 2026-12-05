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
 * Fill in the 4 values below. Do not commit them to a public repo.
 */
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include "esp_camera.h"

// ====== CONFIG ======
const char* WIFI_SSID     = "TU_WIFI";
const char* WIFI_PASSWORD = "TU_CLAVE";
const char* API_URL       = "https://8xwq2q4ldb.execute-api.us-east-1.amazonaws.com/dev";
const char* DEVICE_KEY    = "PEGA_AQUI_LA_DEVICE_API_KEY";
const unsigned long SNAPSHOT_INTERVAL_MS = 60UL * 1000UL;  // one photo per minute
// =====================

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

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("[WIFI] Connecting to %s", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) {
    delay(500);
    Serial.print(".");
  }
  Serial.println(WiFi.status() == WL_CONNECTED ? " OK" : " FAILED");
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

bool requestUploadUrl(String& uploadUrl, String& key) {
  WiFiClientSecure client;
  client.setInsecure();  // demo only: skips TLS certificate validation
  HTTPClient http;
  String url = String(API_URL) + "/camera/snapshots/upload-url";
  if (!http.begin(client, url)) return false;
  http.addHeader("X-Device-Key", DEVICE_KEY);
  http.addHeader("Content-Type", "application/json");
  int code = http.POST("{}");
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

bool uploadJpeg(const String& uploadUrl, uint8_t* buf, size_t len) {
  WiFiClientSecure client;
  client.setInsecure();
  HTTPClient http;
  if (!http.begin(client, uploadUrl)) return false;
  http.addHeader("Content-Type", "image/jpeg");
  int code = http.PUT(buf, len);
  if (code != 200) {
    Serial.printf("[S3] PUT HTTP %d: %s\n", code, http.getString().c_str());
  }
  http.end();
  return code == 200;
}

void takeAndUploadSnapshot() {
  connectWiFi();
  if (WiFi.status() != WL_CONNECTED) return;

  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) {
    Serial.println("[CAM] capture failed");
    return;
  }

  String uploadUrl, key;
  if (requestUploadUrl(uploadUrl, key)) {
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
  connectWiFi();
  takeAndUploadSnapshot();
  lastShot = millis();
}

void loop() {
  if (millis() - lastShot >= SNAPSHOT_INTERVAL_MS) {
    lastShot = millis();
    takeAndUploadSnapshot();
  }
  delay(50);
}

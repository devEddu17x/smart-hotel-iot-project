// Copy to secrets.h (or generate it with generar-secrets.ps1). secrets.h is git-ignored.
#pragma once

#define WIFI_SSID "YOUR_2_4_GHZ_WIFI"
#define WIFI_PASSWORD "YOUR_WIFI_PASSWORD"

#define AWS_ENV "dev"
#define AWS_THING_NAME "smart-hotel-esp32-dev"
#define AWS_IOT_ENDPOINT "<id>-ats.iot.us-east-1.amazonaws.com"

static const char AWS_CERT_CA[] = R"PEM(
-----BEGIN CERTIFICATE-----
... AmazonRootCA1.pem ...
-----END CERTIFICATE-----
)PEM";

static const char AWS_CERT_CRT[] = R"PEM(
-----BEGIN CERTIFICATE-----
... esp32.cert.pem ...
-----END CERTIFICATE-----
)PEM";

static const char AWS_CERT_PRIVATE[] = R"PEM(
-----BEGIN RSA PRIVATE KEY-----
... esp32.private.key ...
-----END RSA PRIVATE KEY-----
)PEM";

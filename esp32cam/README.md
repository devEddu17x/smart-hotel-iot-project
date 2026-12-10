# ESP32-CAM local capture check

Use an AI Thinker ESP32-CAM with a compatible USB base or USB-TTL adapter.
The ESP32 controlling doors and lights uses a different sketch; do not upload
this sketch to that board.

1. Copy `secrets.example.h` to `secrets.h` and enter a 2.4 GHz Wi-Fi network.
2. Select **AI Thinker ESP32-CAM** in Arduino IDE and upload `esp32cam.ino`.
3. Open Serial Monitor at **115200 baud** and reset the camera board.
4. Look for `[CAM] Camera initialized` and `[WIFI] IP: http://.../`.
5. Open that IP from a computer on the same network. The page requests a new
   JPEG every second. `/capture` returns one JPEG; `/health` identifies the board.
   `http://esp32cam-edificio.local/` is also available when mDNS resolves.

This preview uses snapshots, not an MJPEG `/stream` endpoint. Old controller
links containing another network's IP address will not point to this camera.

Leave `API_URL` and `DEVICE_KEY` empty for the local check. Configure both in
`secrets.h` to enable the existing scheduled S3 upload path. Local image capture
does not verify CloudFront, S3 uploads, or the Raspberry Pi Kinesis stream.

To enable cloud snapshots, set `API_URL` to the deployed environment's `ApiUrl`
and `DEVICE_KEY` to the `CameraDeviceSecret` value from the API stack in the
ignored `secrets.h` file, then compile and upload again. Keep these credentials
out of source control. The AWS Secrets Manager secret incurs a recurring charge.
The camera uploads its first photo when Wi-Fi connects and then uploads one
photo per minute while connected. A successful upload prints
`[SNAP] snapshots/<timestamp>.jpg (...) -> OK` at 115200 baud.
The camera synchronizes its clock using NTP before validating HTTPS certificates;
cloud uploads wait for time synchronization while the local preview remains
available. The public roots in `aws_roots.h` must be maintained when AWS changes
its trusted certificate authorities.

Sign in to the CloudFront application, open the camera page, and click
**Actualizar** under **Capturas recientes** to retrieve the uploaded photos.
Change something in view, wait one minute, and refresh again to verify a newer
capture. The page's live video player uses the Raspberry Pi Kinesis stream;
ESP32-CAM photos appear in the recent snapshots section.

If upload requires a USB-TTL adapter, follow the adapter/board instructions for
download mode. For the standard AI Thinker board, GPIO0 must be connected to GND
during upload and disconnected before resetting to run the program.

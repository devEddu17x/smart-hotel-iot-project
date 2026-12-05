#!/bin/bash
# Streams the USB webcam to Kinesis Video Streams using IoT certificate credentials.
# Expects the device files from scripts/obtener-credenciales-hardware.* in $SECRETS.
SECRETS=/home/alba_rasp/device-secrets-dev
export GST_PLUGIN_PATH=/home/alba_rasp/amazon-kinesis-video-streams-producer-sdk-cpp/build

gst-launch-1.0 -e v4l2src device=/dev/video0 \
 ! video/x-raw,format=YUY2,width=640,height=480,framerate=15/1 \
 ! v4l2h264enc extra-controls="controls,repeat_sequence_header=1,h264_i_frame_period=30,video_bitrate=600000" \
 ! "video/x-h264,level=(string)4" ! h264parse \
 ! "video/x-h264,stream-format=avc,alignment=au" \
 ! kvssink log-config=/home/alba_rasp/kvs_log_configuration stream-name="smart-hotel-entrance-cam-dev" aws-region="us-east-1" \
   iot-certificate="iot-certificate,endpoint=ca1ilgjal3mll.credentials.iot.us-east-1.amazonaws.com,cert-path=$SECRETS/rpi-cam.cert.pem,key-path=$SECRETS/rpi-cam.private.key,ca-path=$SECRETS/AmazonRootCA1.pem,role-aliases=smart-hotel-rpi-kvs-alias-dev,iot-thing-name=smart-hotel-rpi-cam-dev"

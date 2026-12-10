import json
import os
import re
from datetime import datetime, timezone
import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

kvs = boto3.client("kinesisvideo")
s3 = boto3.client("s3")
dynamodb = boto3.resource("dynamodb")

KVS_STREAM_NAME = os.environ["KVS_STREAM_NAME"]
SNAPSHOTS_BUCKET = os.environ["SNAPSHOTS_BUCKET_NAME"]
EVENTS_TABLE_NAME = os.environ.get("EVENTS_TABLE_NAME", "")
DEVICE_API_KEY = os.environ.get("DEVICE_API_KEY", "")

events_table = dynamodb.Table(EVENTS_TABLE_NAME) if EVENTS_TABLE_NAME else None


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _attach_snapshot_to_event(event_id, event_timestamp, key):
    if not events_table or not event_id:
        return
    try:
        if event_timestamp:
            try:
                events_table.update_item(
                    Key={"buildingId": "main", "timestamp": event_timestamp},
                    UpdateExpression="SET esp32SnapshotKey = :k",
                    ConditionExpression="attribute_exists(buildingId)",
                    ExpressionAttributeValues={":k": key},
                )
                return
            except ClientError:
                pass

        resp = events_table.query(
            KeyConditionExpression=Key("buildingId").eq("main"),
            ScanIndexForward=False,
            Limit=15,
        )
        for item in resp.get("Items", []):
            if item.get("eventId") == event_id:
                events_table.update_item(
                    Key={"buildingId": "main", "timestamp": item["timestamp"]},
                    UpdateExpression="SET esp32SnapshotKey = :k",
                    ExpressionAttributeValues={":k": key},
                )
                return
    except Exception as exc:
        print(f"[CAM] Failed to attach snapshot {key} to event {event_id}: {exc}")


def handler(event, context):
    route_key = event.get("routeKey", "")

    if route_key == "GET /camera/stream":
        try:
            endpoint_resp = kvs.get_data_endpoint(
                StreamName=KVS_STREAM_NAME,
                APIName="GET_HLS_STREAMING_SESSION_URL",
            )
            kvs_archived = boto3.client(
                "kinesis-video-archived-media",
                endpoint_url=endpoint_resp["DataEndpoint"],
            )
            hls_resp = kvs_archived.get_hls_streaming_session_url(
                StreamName=KVS_STREAM_NAME,
                PlaybackMode="LIVE",
                Expires=300,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                return _response(404, {"error": "No live video available"})
            raise
        return _response(200, {"hlsUrl": hls_resp["HLSStreamingSessionURL"]})

    if route_key == "GET /camera/snapshots":
        listed = s3.list_objects_v2(
            Bucket=SNAPSHOTS_BUCKET,
            Prefix="snapshots/",
        )
        objects = sorted(
            listed.get("Contents", []),
            key=lambda obj: obj["LastModified"],
            reverse=True,
        )[:20]

        snapshots = []
        for obj in objects:
            url = s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": SNAPSHOTS_BUCKET, "Key": obj["Key"]},
                ExpiresIn=300,
            )
            snapshots.append({
                "key": obj["Key"],
                "lastModified": obj["LastModified"].isoformat(),
                "url": url,
            })
        return _response(200, {"snapshots": snapshots})

    if route_key == "POST /camera/snapshots/upload-url":
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        if not DEVICE_API_KEY or headers.get("x-device-key") != DEVICE_API_KEY:
            return _response(401, {"error": "Invalid device key"})

        try:
            body = json.loads(event.get("body") or "{}")
        except json.JSONDecodeError:
            body = {}

        raw_event_id = str(body.get("eventId") or "").strip()
        event_id = re.sub(r"[^A-Za-z0-9_-]", "", raw_event_id)[:64]
        event_timestamp = str(body.get("eventTimestamp") or "").strip()

        if event_id:
            key = f"snapshots/events/{event_id}-esp32.jpg"
        else:
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            key = f"snapshots/{ts}.jpg"

        upload_url = s3.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": SNAPSHOTS_BUCKET,
                "Key": key,
                "ContentType": "image/jpeg",
            },
            ExpiresIn=60,
        )

        if event_id:
            _attach_snapshot_to_event(event_id, event_timestamp, key)

        return _response(200, {"key": key, "uploadUrl": upload_url})

    return _response(404, {"error": "Route not found"})

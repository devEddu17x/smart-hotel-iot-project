import base64
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
import boto3
from botocore.exceptions import ClientError

dynamodb = boto3.resource("dynamodb")
events_table = dynamodb.Table(os.environ["EVENTS_TABLE_NAME"])
rfid_table = dynamodb.Table(os.environ["RFID_CARDS_TABLE_NAME"])
users_table = dynamodb.Table(os.environ["USERS_TABLE_NAME"])
kvs = boto3.client("kinesisvideo")
s3 = boto3.client("s3")

KVS_STREAM_NAME = os.environ.get("KVS_STREAM_NAME", "")
SNAPSHOTS_BUCKET = os.environ.get("SNAPSHOTS_BUCKET_NAME", "")

PHOTO_EVENT_TYPES = {"RFID_ACCESS", "DOOR_FORCED", "GARAGE_LOCAL", "DOOR_LOCAL"}


def _capture_kvs_snapshot(event_id):
    """Captures a single JPEG frame from the Raspberry Pi KVS stream and stores it in S3."""
    if not KVS_STREAM_NAME or not SNAPSHOTS_BUCKET:
        return None
    try:
        endpoint_resp = kvs.get_data_endpoint(
            StreamName=KVS_STREAM_NAME,
            APIName="GET_IMAGES",
        )
        kvs_archived = boto3.client(
            "kinesis-video-archived-media",
            endpoint_url=endpoint_resp["DataEndpoint"],
        )
        end_ts = datetime.now(timezone.utc)
        start_ts = end_ts - timedelta(seconds=10)
        resp = kvs_archived.get_images(
            StreamName=KVS_STREAM_NAME,
            ImageSelectorType="SERVER_TIMESTAMP",
            StartTimestamp=start_ts,
            EndTimestamp=end_ts,
            SamplingInterval=3000,
            Format="JPEG",
            MaxResults=3,
        )
        images = [img for img in resp.get("Images", []) if img.get("ImageContent")]
        if not images:
            return None

        raw_bytes = base64.b64decode(images[-1]["ImageContent"])
        key = f"snapshots/events/{event_id}-kvs.jpg"
        s3.put_object(
            Bucket=SNAPSHOTS_BUCKET,
            Key=key,
            Body=raw_bytes,
            ContentType="image/jpeg",
        )
        return key
    except Exception as exc:
        print(f"[KVS] Snapshot skipped for {event_id}: {exc}")
        return None


def _check_esp32_snapshot(event_id):
    if not SNAPSHOTS_BUCKET or not event_id:
        return None
    key = f"snapshots/events/{event_id}-esp32.jpg"
    try:
        s3.head_object(Bucket=SNAPSHOTS_BUCKET, Key=key)
        return key
    except ClientError:
        return None


def handler(event, context):
    now = datetime.now(timezone.utc)
    event_type = str(event.get("eventType") or "EVENT").upper()
    event_id = str(event.get("eventId") or uuid.uuid4())
    timestamp = str(event.get("timestamp") or now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z")
    ttl = int(event.get("ttl") or (int(time.time()) + 2592000))

    item = {
        **event,
        "buildingId": str(event.get("buildingId") or "main"),
        "timestamp": timestamp,
        "ttl": ttl,
        "eventId": event_id,
        "eventType": event_type,
        "source": str(event.get("source") or "device"),
    }

    if event_type == "RFID_ACCESS" and event.get("cardUid"):
        card_uid = str(event["cardUid"]).strip().upper().replace(":", "")
        item["cardUid"] = card_uid
        card = rfid_table.get_item(Key={"cardUid": card_uid}).get("Item")
        if card:
            item["cardLabel"] = card.get("label", "")
            if card.get("departmentId"):
                item["departmentId"] = card["departmentId"]
            if card.get("userId"):
                item["userId"] = card["userId"]
                user = users_table.get_item(Key={"userId": card["userId"]}).get("Item")
                if user:
                    item["actorName"] = user.get("name") or card.get("userName") or user.get("email", "")
                    item["actorEmail"] = user.get("email", "")
                elif card.get("userName"):
                    item["actorName"] = card["userName"]
            elif card.get("label"):
                item["actorName"] = card["label"]
        elif event.get("residentName"):
            item["actorName"] = str(event["residentName"])

    if event_type in PHOTO_EVENT_TYPES:
        kvs_key = _capture_kvs_snapshot(event_id)
        if kvs_key:
            item["kvsSnapshotKey"] = kvs_key
        esp32_key = _check_esp32_snapshot(event_id)
        if esp32_key:
            item["esp32SnapshotKey"] = esp32_key

    events_table.put_item(Item=item)
    return {"ok": True, "eventId": event_id}

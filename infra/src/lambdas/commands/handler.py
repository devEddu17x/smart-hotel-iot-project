import base64
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
import boto3
from botocore.exceptions import ClientError

iot_data = boto3.client("iot-data")
dynamodb = boto3.resource("dynamodb")
kvs = boto3.client("kinesisvideo")
s3 = boto3.client("s3")

events_table = dynamodb.Table(os.environ["EVENTS_TABLE_NAME"])
users_table = dynamodb.Table(os.environ["USERS_TABLE_NAME"])

ENVIRONMENT = os.environ["ENVIRONMENT"]
THING_NAME = os.environ["THING_NAME"]
KVS_STREAM_NAME = os.environ.get("KVS_STREAM_NAME", "")
SNAPSHOTS_BUCKET = os.environ.get("SNAPSHOTS_BUCKET_NAME", "")

VALID_DEPARTMENTS = {"201", "301", "401"}
GARAGE_BUSY_STATES = {"opening", "closing", "Abriendo... (Antihorario)", "Cerrando... (Horario)"}


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _get_claims(event):
    return event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})


def _parse_groups(claims):
    raw = claims.get("cognito:groups")
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip().strip("[]")
        return [g.strip().strip('"').strip("'") for g in cleaned.replace(",", " ").split() if g.strip()]
    return []


def _resolve_actor(claims, user_id):
    user_item = users_table.get_item(Key={"userId": user_id}).get("Item") if user_id and user_id != "unknown" else None
    groups = _parse_groups(claims)
    is_admin = (
        "admin" in groups
        or claims.get("role") == "admin"
        or (user_item is not None and user_item.get("role") == "admin")
    )
    department_id = claims.get("department") or (user_item.get("departmentId") if user_item else None)
    actor_email = claims.get("email") or (user_item.get("email") if user_item else "") or ""
    actor_name = (
        (user_item.get("name") if user_item else None)
        or claims.get("name")
        or actor_email
        or "Usuario"
    )
    return {
        "userId": user_id,
        "isAdmin": is_admin,
        "role": "admin" if is_admin else "resident",
        "departmentId": department_id,
        "actorName": actor_name,
        "actorEmail": actor_email,
    }


def _get_shadow_state():
    try:
        shadow = iot_data.get_thing_shadow(thingName=THING_NAME)
        payload = json.loads(shadow["payload"].read().decode("utf-8"))
        return payload.get("state", {})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            return {}
        raise


def _capture_kvs_snapshot(event_id):
    """Captures a single JPEG frame from KVS (Raspberry Pi stream) and saves it to S3."""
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


def _log_event(event_type, department_id, actor, details, event_id=None, timestamp=None):
    now = datetime.now(timezone.utc)
    ts = timestamp or (now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z")
    eid = event_id or str(uuid.uuid4())
    item = {
        "buildingId": "main",
        "timestamp": ts,
        "ttl": int(time.time()) + 2592000,
        "eventId": eid,
        "eventType": event_type,
        "source": "api",
        "departmentId": department_id or "common",
        "userId": actor["userId"],
        "actorName": actor["actorName"],
        "actorEmail": actor["actorEmail"],
        "actorRole": actor["role"],
        **details,
    }
    events_table.put_item(Item=item)
    return eid, ts


def handler(event, context):
    route_key = event.get("routeKey", "")
    claims = _get_claims(event)
    user_id = claims.get("sub", "unknown")

    if route_key == "GET /state":
        return _response(200, _get_shadow_state())

    actor = _resolve_actor(claims, user_id)
    body = json.loads(event.get("body") or "{}")

    if route_key == "POST /commands/lights":
        requested_dept = str(body.get("departmentId", "")).strip()
        if actor["isAdmin"] and requested_dept in VALID_DEPARTMENTS:
            department_id = requested_dept
        else:
            department_id = actor["departmentId"]

        if department_id not in VALID_DEPARTMENTS:
            return _response(403, {"error": "User has no valid assigned department"})

        state = body.get("state")
        if not isinstance(state, bool):
            return _response(400, {"error": "'state' must be a boolean"})

        shadow_update = {
            "state": {
                "desired": {
                    "lights": {department_id: state}
                }
            }
        }
        iot_data.update_thing_shadow(
            thingName=THING_NAME,
            payload=json.dumps(shadow_update),
        )
        _log_event("LIGHT_CMD", department_id, actor, {"state": state})
        return _response(200, {"departmentId": department_id, "light": state})

    if route_key == "POST /commands/garage":
        action = body.get("action")
        if action not in ("open", "close", "stop"):
            return _response(400, {"error": "'action' must be 'open', 'close', or 'stop'"})

        if action in ("open", "close"):
            reported = _get_shadow_state().get("reported", {})
            garage_state = reported.get("garage", "")
            if garage_state in GARAGE_BUSY_STATES:
                return _response(409, {
                    "error": "Garage operation already in progress",
                    "currentState": garage_state,
                })

        event_id = str(uuid.uuid4())
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        iot_data.publish(
            topic=f"building/{ENVIRONMENT}/commands/garage",
            qos=1,
            payload=json.dumps({
                "action": action,
                "userId": user_id,
                "actorName": actor["actorName"],
                "eventId": event_id,
                "eventTimestamp": ts,
                "ts": int(time.time()),
            }),
        )

        details = {"action": action}
        if action == "open":
            kvs_key = _capture_kvs_snapshot(event_id)
            if kvs_key:
                details["kvsSnapshotKey"] = kvs_key

        _log_event(
            "GARAGE_CMD",
            actor["departmentId"] or "common",
            actor,
            details,
            event_id=event_id,
            timestamp=ts,
        )
        return _response(200, {"garage": action, "eventId": event_id})

    if route_key == "POST /commands/door":
        action = body.get("action")
        if action != "open":
            return _response(400, {"error": "'action' must be 'open'"})

        event_id = str(uuid.uuid4())
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        iot_data.publish(
            topic=f"building/{ENVIRONMENT}/commands/door",
            qos=1,
            payload=json.dumps({
                "action": "open",
                "userId": user_id,
                "actorName": actor["actorName"],
                "eventId": event_id,
                "eventTimestamp": ts,
                "ts": int(time.time()),
            }),
        )

        details = {"action": "open"}
        kvs_key = _capture_kvs_snapshot(event_id)
        if kvs_key:
            details["kvsSnapshotKey"] = kvs_key

        _log_event(
            "DOOR_CMD",
            actor["departmentId"] or "common",
            actor,
            details,
            event_id=event_id,
            timestamp=ts,
        )
        return _response(200, {"door": "open", "eventId": event_id})

    if route_key == "POST /commands/alarm":
        action = body.get("action")
        if action != "silence":
            return _response(400, {"error": "'action' must be 'silence'"})

        iot_data.publish(
            topic=f"building/{ENVIRONMENT}/commands/alarm",
            qos=1,
            payload=json.dumps({
                "action": "silence",
                "userId": user_id,
                "actorName": actor["actorName"],
                "ts": int(time.time()),
            }),
        )
        _log_event("ALARM_CMD", actor["departmentId"] or "common", actor, {"action": action})
        return _response(200, {"alarm": "silenced"})

    return _response(404, {"error": "Route not found"})

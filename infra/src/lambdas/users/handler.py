import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

dynamodb = boto3.resource("dynamodb")
cognito = boto3.client("cognito-idp")
s3 = boto3.client("s3")
iot_data = boto3.client("iot-data")

users_table = dynamodb.Table(os.environ["USERS_TABLE_NAME"])
rfid_table = dynamodb.Table(os.environ["RFID_CARDS_TABLE_NAME"])
events_table = dynamodb.Table(os.environ["EVENTS_TABLE_NAME"])

USER_POOL_ID = os.environ.get("USER_POOL_ID", "")
SNAPSHOTS_BUCKET = os.environ.get("SNAPSHOTS_BUCKET_NAME", "")
THING_NAME = os.environ.get("THING_NAME", "")

VALID_DEPARTMENTS = {"201", "301", "401"}
DEPARTMENT_LOCK_PREFIX = "department-lock#"
CARD_UID_RE = re.compile(r"^[0-9A-F]{8,20}$")


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=str),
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


def _get_user_item(user_id):
    if not user_id:
        return None
    return users_table.get_item(Key={"userId": user_id}).get("Item")


def _is_admin(claims, user_id, user_item=None):
    groups = _parse_groups(claims)
    if "admin" in groups or claims.get("role") == "admin":
        return True
    item = user_item if user_item is not None else _get_user_item(user_id)
    return bool(item and item.get("role") == "admin")


def _resolve_department(claims, user_id, user_item=None):
    dept = claims.get("department")
    if dept:
        return dept
    item = user_item if user_item is not None else _get_user_item(user_id)
    return item.get("departmentId") if item else None


def _normalize_uid(raw):
    return re.sub(r"[\s:-]+", "", str(raw or "").strip().upper())


def _scan_all(table):
    items = []
    resp = table.scan()
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
        items.extend(resp.get("Items", []))
    return items


def _sync_rfid_shadow():
    """Pushes all active RFID cards to the ESP32 named shadow 'rfid'."""
    if not THING_NAME:
        return
    try:
        cards = _scan_all(rfid_table)
        active_cards = []
        for card in cards:
            if card.get("active", True) is not True:
                continue
            owner = str(card.get("userName") or card.get("label") or card.get("departmentId") or "")[:20]
            active_cards.append({
                "u": card["cardUid"],
                "d": str(card.get("departmentId") or ""),
                "n": owner,
            })
        active_cards.sort(key=lambda c: c["u"])
        payload = {
            "state": {
                "desired": {
                    "cards": active_cards[:40],
                    "updatedAt": datetime.now(timezone.utc).isoformat(),
                }
            }
        }
        iot_data.update_thing_shadow(
            thingName=THING_NAME,
            shadowName="rfid",
            payload=json.dumps(payload),
        )
    except Exception as exc:
        print(f"[IOT] Failed to sync RFID shadow: {exc}")


def _presign_get(key):
    if not SNAPSHOTS_BUCKET or not key:
        return None
    try:
        return s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": SNAPSHOTS_BUCKET, "Key": key},
            ExpiresIn=300,
        )
    except Exception:
        return None


def _attach_event_photos(item):
    photos = []
    esp32_key = item.get("esp32SnapshotKey")
    kvs_key = item.get("kvsSnapshotKey")

    if esp32_key:
        url = _presign_get(esp32_key)
        if url:
            item["esp32PhotoUrl"] = url
            photos.append({"camera": "esp32", "label": "ESP32-CAM", "key": esp32_key, "url": url})

    if kvs_key:
        url = _presign_get(kvs_key)
        if url:
            item["kvsPhotoUrl"] = url
            photos.append({"camera": "rpi", "label": "Cámara entrada (RPi)", "key": kvs_key, "url": url})

    if photos:
        item["photos"] = photos
    return item


def _list_departments():
    users = [u for u in _scan_all(users_table) if not str(u.get("userId", "")).startswith(DEPARTMENT_LOCK_PREFIX)]
    counts = {d: 0 for d in VALID_DEPARTMENTS}
    for u in users:
        dept = u.get("departmentId")
        if dept in counts:
            counts[dept] += 1
    return [
        {"departmentId": d, "available": True, "residentCount": counts[d]}
        for d in sorted(VALID_DEPARTMENTS)
    ]


def _admin_list_users():
    users = [u for u in _scan_all(users_table) if not str(u.get("userId", "")).startswith(DEPARTMENT_LOCK_PREFIX)]
    cards = _scan_all(rfid_table)
    cards_by_user = {}
    for c in cards:
        uid = c.get("userId")
        if uid:
            cards_by_user.setdefault(uid, []).append(c)

    result = []
    for u in users:
        uid = u["userId"]
        user_cards = sorted(cards_by_user.get(uid, []), key=lambda c: c.get("createdAt", ""), reverse=True)
        result.append({
            "userId": uid,
            "email": u.get("email", ""),
            "name": u.get("name", ""),
            "departmentId": u.get("departmentId", ""),
            "role": u.get("role", "resident"),
            "createdAt": u.get("createdAt"),
            "updatedAt": u.get("updatedAt"),
            "cards": user_cards,
        })
    result.sort(key=lambda u: (u["role"] != "admin", u.get("departmentId", ""), u.get("name", "").lower()))
    return result


def _log_admin_event(event_type, actor, department_id, details):
    """Persists an admin audit event (user/card CRUD) into EventsTable."""
    now = datetime.now(timezone.utc)
    events_table.put_item(
        Item={
            "buildingId": "main",
            "timestamp": now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "ttl": int(time.time()) + 2592000,
            "eventId": str(uuid.uuid4()),
            "eventType": event_type,
            "source": "api",
            "departmentId": department_id or "admin",
            "userId": actor["userId"],
            "actorName": actor["actorName"],
            "actorEmail": actor["actorEmail"],
            "actorRole": "admin",
            **details,
        }
    )


def _admin_create_user(body, actor):
    email = str(body.get("email") or "").strip().lower()
    name = str(body.get("name") or "").strip()
    password = str(body.get("password") or "")
    role = str(body.get("role") or "resident").strip().lower()
    department_id = str(body.get("departmentId") or "").strip()
    card_uid = _normalize_uid(body.get("cardUid"))
    card_label = str(body.get("cardLabel") or "").strip()

    if not email or "@" not in email:
        return _response(400, {"error": "Valid email is required"})
    if not name:
        return _response(400, {"error": "name is required"})
    if role not in ("resident", "admin"):
        return _response(400, {"error": "role must be 'resident' or 'admin'"})
    if role == "resident" and department_id not in VALID_DEPARTMENTS:
        return _response(400, {"error": "departmentId must be one of 201, 301, 401"})
    if role == "admin" and department_id and department_id not in VALID_DEPARTMENTS:
        return _response(400, {"error": "departmentId must be empty or one of 201, 301, 401"})
    if len(password) < 8:
        return _response(400, {"error": "password must be at least 8 characters (upper, lower, number)"})

    if card_uid:
        if not CARD_UID_RE.match(card_uid):
            return _response(400, {"error": "cardUid must be 8-20 hexadecimal characters"})
        if rfid_table.get_item(Key={"cardUid": card_uid}).get("Item"):
            return _response(409, {"error": f"RFID card {card_uid} is already registered"})

    try:
        created = cognito.admin_create_user(
            UserPoolId=USER_POOL_ID,
            Username=email,
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "email_verified", "Value": "true"},
            ],
            MessageAction="SUPPRESS",
        )
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "UsernameExistsException":
            return _response(409, {"error": "A user with this email already exists"})
        return _response(400, {"error": exc.response["Error"].get("Message", "Could not create Cognito user")})

    cognito_user = created["User"]
    sub = next((a["Value"] for a in cognito_user.get("Attributes", []) if a["Name"] == "sub"), None)
    if not sub:
        sub = cognito_user["Username"]

    try:
        cognito.admin_set_user_password(
            UserPoolId=USER_POOL_ID,
            Username=email,
            Password=password,
            Permanent=True,
        )
        if role == "admin":
            cognito.admin_add_user_to_group(
                UserPoolId=USER_POOL_ID,
                Username=email,
                GroupName="admin",
            )
    except ClientError as exc:
        try:
            cognito.admin_delete_user(UserPoolId=USER_POOL_ID, Username=email)
        except Exception:
            pass
        return _response(400, {"error": exc.response["Error"].get("Message", "Password does not meet policy")})

    now = datetime.now(timezone.utc).isoformat()
    user_item = {
        "userId": sub,
        "email": email,
        "name": name,
        "role": role,
        "createdAt": now,
        "updatedAt": now,
    }
    if department_id:
        user_item["departmentId"] = department_id
    users_table.put_item(Item=user_item)

    assigned_cards = []
    if card_uid:
        card_item = {
            "cardUid": card_uid,
            "departmentId": department_id or "admin",
            "userId": sub,
            "userName": name,
            "userEmail": email,
            "label": card_label or f"Llave de {name}",
            "active": True,
            "createdAt": now,
            "updatedAt": now,
        }
        rfid_table.put_item(Item=card_item)
        assigned_cards.append(card_item)
        _sync_rfid_shadow()

    _log_admin_event(
        "USER_CREATED",
        actor,
        department_id or "admin",
        {
            "targetUserId": sub,
            "targetUserName": name,
            "targetUserEmail": email,
            "targetRole": role,
            **({"cardUid": card_uid, "cardLabel": card_label or f"Llave de {name}"} if card_uid else {}),
        },
    )

    return _response(201, {**user_item, "cards": assigned_cards})


def _admin_update_user(target_user_id, body, actor):
    existing = _get_user_item(target_user_id)
    if not existing:
        return _response(404, {"error": "User not found"})

    name = str(body.get("name", existing.get("name", ""))).strip()
    role = str(body.get("role", existing.get("role", "resident"))).strip().lower()
    department_id = str(body.get("departmentId", existing.get("departmentId", ""))).strip()

    if not name:
        return _response(400, {"error": "name is required"})
    if role not in ("resident", "admin"):
        return _response(400, {"error": "role must be 'resident' or 'admin'"})
    if role == "resident" and department_id not in VALID_DEPARTMENTS:
        return _response(400, {"error": "departmentId must be one of 201, 301, 401"})
    if role == "admin" and department_id and department_id not in VALID_DEPARTMENTS:
        return _response(400, {"error": "departmentId must be empty or one of 201, 301, 401"})

    prev_role = existing.get("role", "resident")
    email = existing.get("email", "")
    if USER_POOL_ID and email and role != prev_role:
        try:
            if role == "admin":
                cognito.admin_add_user_to_group(UserPoolId=USER_POOL_ID, Username=email, GroupName="admin")
            else:
                cognito.admin_remove_user_from_group(UserPoolId=USER_POOL_ID, Username=email, GroupName="admin")
        except ClientError as exc:
            print(f"[COGNITO] Group update warning for {email}: {exc}")

    now = datetime.now(timezone.utc).isoformat()
    updated = {
        **existing,
        "name": name,
        "role": role,
        "updatedAt": now,
    }
    if department_id:
        updated["departmentId"] = department_id
    else:
        updated.pop("departmentId", None)

    users_table.put_item(Item=updated)

    # Keep assigned RFID cards in sync with user's updated name/department
    cards_changed = False
    for card in _scan_all(rfid_table):
        if card.get("userId") == target_user_id:
            card["userName"] = name
            if department_id:
                card["departmentId"] = department_id
            card["updatedAt"] = now
            rfid_table.put_item(Item=card)
            cards_changed = True
    if cards_changed:
        _sync_rfid_shadow()

    _log_admin_event(
        "USER_UPDATED",
        actor,
        department_id or "admin",
        {
            "targetUserId": target_user_id,
            "targetUserName": name,
            "targetUserEmail": email,
            "targetRole": role,
        },
    )

    return _response(200, updated)


def _admin_delete_user(caller_id, target_user_id, actor):
    if caller_id == target_user_id:
        return _response(400, {"error": "Cannot delete your own admin account"})

    existing = _get_user_item(target_user_id)
    if not existing:
        return _response(404, {"error": "User not found"})

    email = existing.get("email")
    if USER_POOL_ID and email:
        try:
            cognito.admin_delete_user(UserPoolId=USER_POOL_ID, Username=email)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "UserNotFoundException":
                raise

    users_table.delete_item(Key={"userId": target_user_id})

    # Deactivate and unassign RFID cards belonging to the deleted user
    now = datetime.now(timezone.utc).isoformat()
    cards_changed = False
    for card in _scan_all(rfid_table):
        if card.get("userId") == target_user_id:
            card["active"] = False
            card.pop("userId", None)
            card.pop("userName", None)
            card.pop("userEmail", None)
            card["updatedAt"] = now
            rfid_table.put_item(Item=card)
            cards_changed = True
    if cards_changed:
        _sync_rfid_shadow()

    _log_admin_event(
        "USER_DELETED",
        actor,
        existing.get("departmentId") or "admin",
        {
            "targetUserId": target_user_id,
            "targetUserName": existing.get("name", ""),
            "targetUserEmail": existing.get("email", ""),
            "targetRole": existing.get("role", "resident"),
        },
    )

    return _response(200, {"deleted": target_user_id})


# ---- Resident event visibility ----
# A resident only sees, from the moment their account was created:
#   - main door and garage movements (someone else's: without name, department, card or photos),
#   - the light of their own department.
# Security alerts, denied cards and admin audit events (USER_*, RFID_CARD_*) are admin-only.
# Keep in sync with EventVisibility (Android app, core/domain/Activity.kt).
RESIDENT_SHARED_EVENTS = {"DOOR_CMD", "DOOR_LOCAL", "GARAGE_CMD", "GARAGE_LOCAL"}
RESIDENT_LIGHT_EVENTS = {"LIGHT_CMD", "LIGHT_LOCAL"}
PRIVATE_EVENT_FIELDS = (
    "userId", "actorName", "actorEmail", "actorRole", "departmentId", "residentName",
    "cardUid", "cardLabel", "kvsSnapshotKey", "esp32SnapshotKey",
)


def _iso_to_event_ts(value):
    """createdAt (datetime.isoformat) -> the EventsTable sort-key format (2026-01-01T00:00:00.000Z)."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except ValueError:
        return None


def _resident_view(item, user_id, department_id):
    """Returns the event as the resident may see it, or None if it is not for them."""
    event_type = str(item.get("eventType", "")).upper()
    own = bool(user_id) and item.get("userId") == user_id
    if event_type in RESIDENT_LIGHT_EVENTS:
        return item if department_id and item.get("departmentId") == department_id else None
    is_door_card = event_type == "RFID_ACCESS" and item.get("allowed") in (True, "true", "1", 1)
    if event_type in RESIDENT_SHARED_EVENTS or is_door_card:
        if own:
            return item
        return {k: v for k, v in item.items() if k not in PRIVATE_EVENT_FIELDS}
    return None


def _resident_events(user_id, department_id, user_item, limit):
    since = _iso_to_event_ts((user_item or {}).get("createdAt")) if user_item else None
    condition = Key("buildingId").eq("main")
    if since:
        condition = condition & Key("timestamp").gte(since)
    result, start_key, pages = [], None, 0
    # Residents keep only a few event types, so read several pages until `limit` is reached.
    while len(result) < limit and pages < 10:
        kwargs = {"KeyConditionExpression": condition, "ScanIndexForward": False, "Limit": 200}
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        resp = events_table.query(**kwargs)
        pages += 1
        for item in resp.get("Items", []):
            view = _resident_view(item, user_id, department_id)
            if view is not None:
                result.append(view)
        start_key = resp.get("LastEvaluatedKey")
        if not start_key:
            break
    return result[:limit]


def handler(event, context):
    route_key = event.get("routeKey", "")

    if route_key == "GET /departments":
        return _response(200, {"departments": _list_departments()})

    claims = _get_claims(event)
    user_id = claims.get("sub")
    if not user_id:
        return _response(401, {"error": "Unauthorized"})

    user_item = _get_user_item(user_id)
    is_admin = _is_admin(claims, user_id, user_item)
    actor = {
        "userId": user_id,
        "actorEmail": claims.get("email") or (user_item.get("email") if user_item else "") or "",
        "actorName": (user_item.get("name") if user_item else None)
        or claims.get("name")
        or claims.get("email")
        or "Administrador",
    }

    if route_key == "GET /me":
        return _response(200, {
            "userId": user_id,
            "email": claims.get("email") or (user_item.get("email") if user_item else ""),
            "name": (user_item.get("name") if user_item else None) or claims.get("name") or "",
            "departmentId": _resolve_department(claims, user_id, user_item) or "",
            "role": "admin" if is_admin else "resident",
            "isAdmin": is_admin,
            "createdAt": (user_item or {}).get("createdAt") or "",
            "profile": user_item,
        })

    if route_key == "PUT /me":
        body = json.loads(event.get("body") or "{}")
        if "departmentId" in body or "role" in body:
            return _response(403, {"error": "Users cannot self-assign departmentId or role"})

        name = str(body.get("name", "")).strip()
        if not name:
            return _response(400, {"error": "name is required"})

        existing = user_item or {}
        now = datetime.now(timezone.utc).isoformat()
        item = {
            **existing,
            "userId": user_id,
            "email": claims.get("email", existing.get("email", "")),
            "name": name,
            "role": "admin" if is_admin else existing.get("role", "resident"),
            "updatedAt": now,
        }
        users_table.put_item(Item=item)
        return _response(200, item)

    # ---- Admin-only user management routes ----
    if route_key.startswith("GET /admin/") or route_key.startswith("POST /admin/") or route_key.startswith("PUT /admin/") or route_key.startswith("DELETE /admin/"):
        if not is_admin:
            return _response(403, {"error": "Admin privileges required"})

        if route_key == "GET /admin/users":
            return _response(200, {"users": _admin_list_users()})

        if route_key == "POST /admin/users":
            body = json.loads(event.get("body") or "{}")
            return _admin_create_user(body, actor)

        if route_key == "PUT /admin/users/{userId}":
            target_id = (event.get("pathParameters") or {}).get("userId", "")
            body = json.loads(event.get("body") or "{}")
            return _admin_update_user(target_id, body, actor)

        if route_key == "DELETE /admin/users/{userId}":
            target_id = (event.get("pathParameters") or {}).get("userId", "")
            return _admin_delete_user(user_id, target_id, actor)

    # ---- RFID Cards ----
    if route_key == "GET /rfid-cards":
        if is_admin:
            cards = _scan_all(rfid_table)
            cards.sort(key=lambda c: c.get("createdAt", ""), reverse=True)
            return _response(200, {"cards": cards})

        department_id = _resolve_department(claims, user_id, user_item)
        if not department_id:
            return _response(200, {"cards": []})
        resp = rfid_table.query(
            IndexName="DepartmentIndex",
            KeyConditionExpression=Key("departmentId").eq(department_id),
        )
        items = resp.get("Items", [])
        # Show cards assigned specifically to this user (or unassigned department cards)
        mine = [c for c in items if not c.get("userId") or c.get("userId") == user_id]
        mine.sort(key=lambda c: c.get("createdAt", ""), reverse=True)
        return _response(200, {"cards": mine})

    if route_key == "POST /rfid-cards":
        if not is_admin:
            return _response(403, {"error": "Only administrators can create RFID cards"})

        body = json.loads(event.get("body") or "{}")
        card_uid = _normalize_uid(body.get("cardUid"))
        label = str(body.get("label", "")).strip()
        department_id = str(body.get("departmentId", "")).strip()
        assigned_user_id = str(body.get("userId", "")).strip()
        active = bool(body.get("active", True))

        if not card_uid or not CARD_UID_RE.match(card_uid):
            return _response(400, {"error": "cardUid must be 8-20 hexadecimal characters"})

        if rfid_table.get_item(Key={"cardUid": card_uid}).get("Item"):
            return _response(409, {"error": "Card UID already exists"})

        user_name = ""
        user_email = ""
        if assigned_user_id:
            assigned_user = _get_user_item(assigned_user_id)
            if not assigned_user:
                return _response(404, {"error": "Assigned user not found"})
            user_name = assigned_user.get("name", "")
            user_email = assigned_user.get("email", "")
            if not department_id:
                department_id = assigned_user.get("departmentId") or "admin"

        if department_id not in VALID_DEPARTMENTS and department_id != "admin":
            return _response(400, {"error": "departmentId must be 201, 301, 401, or admin"})

        now = datetime.now(timezone.utc).isoformat()
        item = {
            "cardUid": card_uid,
            "departmentId": department_id,
            "label": label or (f"Llave de {user_name}" if user_name else f"Tarjeta {card_uid[-4:]}"),
            "active": active,
            "createdAt": now,
            "updatedAt": now,
        }
        if assigned_user_id:
            item["userId"] = assigned_user_id
            item["userName"] = user_name
            item["userEmail"] = user_email

        rfid_table.put_item(Item=item)
        _sync_rfid_shadow()
        _log_admin_event(
            "RFID_CARD_CREATED",
            actor,
            department_id,
            {
                "cardUid": card_uid,
                "cardLabel": item["label"],
                "active": active,
                **({"targetUserName": user_name, "targetUserEmail": user_email} if assigned_user_id else {}),
            },
        )
        return _response(201, item)

    if route_key == "PUT /rfid-cards/{cardUid}":
        if not is_admin:
            return _response(403, {"error": "Only administrators can update RFID cards"})

        card_uid = _normalize_uid((event.get("pathParameters") or {}).get("cardUid"))
        existing = rfid_table.get_item(Key={"cardUid": card_uid}).get("Item")
        if not existing:
            return _response(404, {"error": "Card not found"})

        body = json.loads(event.get("body") or "{}")
        updated = {**existing, "updatedAt": datetime.now(timezone.utc).isoformat()}

        if "active" in body:
            if not isinstance(body["active"], bool):
                return _response(400, {"error": "'active' must be a boolean"})
            updated["active"] = body["active"]

        if "label" in body:
            label = str(body["label"]).strip()
            if label:
                updated["label"] = label

        if "departmentId" in body:
            dept = str(body["departmentId"]).strip()
            if dept not in VALID_DEPARTMENTS and dept != "admin":
                return _response(400, {"error": "departmentId must be 201, 301, 401, or admin"})
            updated["departmentId"] = dept

        if "userId" in body:
            assigned_user_id = str(body["userId"] or "").strip()
            if assigned_user_id:
                assigned_user = _get_user_item(assigned_user_id)
                if not assigned_user:
                    return _response(404, {"error": "Assigned user not found"})
                updated["userId"] = assigned_user_id
                updated["userName"] = assigned_user.get("name", "")
                updated["userEmail"] = assigned_user.get("email", "")
                if "departmentId" not in body and assigned_user.get("departmentId"):
                    updated["departmentId"] = assigned_user["departmentId"]
            else:
                updated.pop("userId", None)
                updated.pop("userName", None)
                updated.pop("userEmail", None)

        rfid_table.put_item(Item=updated)
        _sync_rfid_shadow()
        _log_admin_event(
            "RFID_CARD_UPDATED",
            actor,
            updated.get("departmentId") or "admin",
            {
                "cardUid": card_uid,
                "cardLabel": updated.get("label", ""),
                "active": updated.get("active", True),
                **({"targetUserName": updated.get("userName", "")} if updated.get("userName") else {}),
            },
        )
        return _response(200, updated)

    if route_key == "DELETE /rfid-cards/{cardUid}":
        if not is_admin:
            return _response(403, {"error": "Only administrators can delete RFID cards"})

        card_uid = _normalize_uid((event.get("pathParameters") or {}).get("cardUid"))
        existing = rfid_table.get_item(Key={"cardUid": card_uid}).get("Item")
        if not existing:
            return _response(404, {"error": "Card not found"})

        rfid_table.delete_item(Key={"cardUid": card_uid})
        _sync_rfid_shadow()
        _log_admin_event(
            "RFID_CARD_DELETED",
            actor,
            existing.get("departmentId") or "admin",
            {
                "cardUid": card_uid,
                "cardLabel": existing.get("label", ""),
                **({"targetUserName": existing.get("userName", "")} if existing.get("userName") else {}),
            },
        )
        return _response(200, {"deleted": card_uid})

    # ---- Events Log ----
    if route_key == "GET /events":
        params = event.get("queryStringParameters") or {}
        try:
            limit = max(1, min(int(params.get("limit", 80)), 150))
        except ValueError:
            limit = 80

        if not is_admin:
            items = _resident_events(user_id, _resolve_department(claims, user_id, user_item), user_item, limit)
        else:
            resp = events_table.query(
                KeyConditionExpression=Key("buildingId").eq("main"),
                ScanIndexForward=False,
                Limit=limit,
            )
            items = resp.get("Items", [])
            filter_type = str(params.get("type") or "").strip().upper()
            filter_dept = str(params.get("departmentId") or "").strip()
            filter_user = str(params.get("userId") or "").strip()
            if filter_type:
                items = [e for e in items if str(e.get("eventType", "")).upper() == filter_type]
            if filter_dept:
                items = [e for e in items if str(e.get("departmentId", "")) == filter_dept]
            if filter_user:
                items = [e for e in items if str(e.get("userId", "")) == filter_user]

        enriched = [_attach_event_photos(e) for e in items]
        return _response(200, {"events": enriched})

    return _response(404, {"error": "Route not found"})

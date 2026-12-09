import json
import os
from datetime import datetime, timezone
import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

dynamodb = boto3.resource("dynamodb")
users_table = dynamodb.Table(os.environ["USERS_TABLE_NAME"])
rfid_table = dynamodb.Table(os.environ["RFID_CARDS_TABLE_NAME"])
events_table = dynamodb.Table(os.environ["EVENTS_TABLE_NAME"])

VALID_DEPARTMENTS = {"201", "301", "401"}

# One resident account per department. A lock item per department lives in UsersTable
# (userId = "department-lock#<id>", no departmentId attribute, so it never appears in
# DepartmentIndex) and makes concurrent self-assignments of the same department fail atomically.
DEPARTMENT_LOCK_PREFIX = "department-lock#"


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=str),
    }


def _get_claims(event):
    return event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})


def _resolve_department(claims, user_id):
    dept = claims.get("department")
    if dept:
        return dept
    user_item = users_table.get_item(Key={"userId": user_id}).get("Item")
    return user_item.get("departmentId") if user_item else None


def _department_has_resident(department_id):
    resp = users_table.query(
        IndexName="DepartmentIndex",
        KeyConditionExpression=Key("departmentId").eq(department_id),
        Select="COUNT",
    )
    return resp.get("Count", 0) > 0


def _available_departments():
    return [d for d in sorted(VALID_DEPARTMENTS) if not _department_has_resident(d)]


def _list_departments():
    available = set(_available_departments())
    return [{"departmentId": d, "available": d in available} for d in sorted(VALID_DEPARTMENTS)]


def _assign_department_transaction(user_id, email, department_id, stale_lock_owner=None):
    """Sets the user's department and takes the department lock in one transaction.
    Uses the resource's client, which serializes plain Python values (no {"S": ...} wrappers)."""
    now = datetime.now(timezone.utc).isoformat()
    lock_condition = "attribute_not_exists(userId)"
    lock_values = {}
    if stale_lock_owner:
        lock_condition = "lockedBy = :staleOwner"
        lock_values = {":staleOwner": stale_lock_owner}

    put_lock = {
        "TableName": users_table.name,
        "Item": {
            "userId": DEPARTMENT_LOCK_PREFIX + department_id,
            "lockedBy": user_id,
            "updatedAt": now,
        },
        "ConditionExpression": lock_condition,
    }
    if lock_values:
        put_lock["ExpressionAttributeValues"] = lock_values

    dynamodb.meta.client.transact_write_items(
        TransactItems=[
            {
                "Update": {
                    "TableName": users_table.name,
                    "Key": {"userId": user_id},
                    "UpdateExpression": "SET departmentId = :d, email = if_not_exists(email, :e), updatedAt = :now",
                    "ConditionExpression": "attribute_not_exists(departmentId)",
                    "ExpressionAttributeValues": {
                        ":d": department_id,
                        ":e": email or "",
                        ":now": now,
                    },
                }
            },
            {"Put": put_lock},
        ]
    )


def _cancellation_codes(exc):
    return [reason.get("Code") for reason in exc.response.get("CancellationReasons", [])]


def _stale_lock_owner(department_id):
    """Returns the lock owner if the lock is stale (an admin cleared or changed that user's department)."""
    lock = users_table.get_item(Key={"userId": DEPARTMENT_LOCK_PREFIX + department_id}).get("Item")
    if not lock:
        return None
    owner = lock.get("lockedBy")
    owner_item = users_table.get_item(Key={"userId": owner}).get("Item") if owner else None
    if owner_item and owner_item.get("departmentId") == department_id:
        return None
    return owner


def _assign_department(user_id, email, claims, body):
    department_id = str(body.get("departmentId", "")).strip()
    if department_id not in VALID_DEPARTMENTS:
        return _response(400, {"error": "departmentId must be one of " + ", ".join(sorted(VALID_DEPARTMENTS))})

    current = _resolve_department(claims, user_id)
    if current:
        return _response(409, {"error": "Department already assigned", "departmentId": current})

    if _department_has_resident(department_id):
        return _response(409, {
            "error": "Department not available",
            "availableDepartments": _available_departments(),
        })

    try:
        _assign_department_transaction(user_id, email, department_id)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        codes = _cancellation_codes(exc)
        if codes and codes[0] == "ConditionalCheckFailed":
            item = users_table.get_item(Key={"userId": user_id}).get("Item") or {}
            return _response(409, {"error": "Department already assigned", "departmentId": item.get("departmentId")})

        stale_owner = _stale_lock_owner(department_id)
        if not stale_owner:
            return _response(409, {
                "error": "Department not available",
                "availableDepartments": _available_departments(),
            })
        try:
            _assign_department_transaction(user_id, email, department_id, stale_lock_owner=stale_owner)
        except ClientError as retry_exc:
            if retry_exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            return _response(409, {
                "error": "Department not available",
                "availableDepartments": _available_departments(),
            })

    # The ID token only gets the `department` claim when it is issued again:
    # clients must refresh their session after this call.
    return _response(200, {"userId": user_id, "departmentId": department_id, "tokenRefreshRequired": True})


def handler(event, context):
    route_key = event.get("routeKey", "")

    if route_key == "GET /departments":
        return _response(200, {"departments": _list_departments()})

    claims = _get_claims(event)
    user_id = claims.get("sub")
    if not user_id:
        return _response(401, {"error": "Unauthorized"})

    if route_key == "POST /me/department":
        body = json.loads(event.get("body") or "{}")
        return _assign_department(user_id, claims.get("email"), claims, body)

    if route_key == "GET /me":
        item = users_table.get_item(Key={"userId": user_id}).get("Item")
        return _response(200, {
            "userId": user_id,
            "email": claims.get("email"),
            "departmentId": _resolve_department(claims, user_id),
            "profile": item,
        })

    if route_key == "PUT /me":
        body = json.loads(event.get("body") or "{}")
        if "departmentId" in body:
            return _response(403, {"error": "Users cannot self-assign or change departmentId"})

        name = str(body.get("name", "")).strip()
        if not name:
            return _response(400, {"error": "name is required"})

        existing = users_table.get_item(Key={"userId": user_id}).get("Item") or {}
        now = datetime.now(timezone.utc).isoformat()
        item = {
            **existing,
            "userId": user_id,
            "email": claims.get("email", existing.get("email", "")),
            "name": name,
            "updatedAt": now,
        }
        users_table.put_item(Item=item)
        return _response(200, item)

    if route_key == "GET /rfid-cards":
        department_id = _resolve_department(claims, user_id)
        if not department_id:
            return _response(403, {"error": "User has no assigned department"})
        resp = rfid_table.query(
            IndexName="DepartmentIndex",
            KeyConditionExpression=Key("departmentId").eq(department_id),
        )
        return _response(200, {"cards": resp.get("Items", [])})

    if route_key == "POST /rfid-cards":
        department_id = _resolve_department(claims, user_id)
        if not department_id:
            return _response(403, {"error": "User has no assigned department"})

        body = json.loads(event.get("body") or "{}")
        card_uid = str(body.get("cardUid", "")).strip().upper()
        label = str(body.get("label", "")).strip()
        if not card_uid:
            return _response(400, {"error": "cardUid is required"})

        item = {
            "cardUid": card_uid,
            "departmentId": department_id,
            "label": label,
            "active": True,
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        rfid_table.put_item(Item=item)
        return _response(201, item)

    if route_key == "DELETE /rfid-cards/{cardUid}":
        department_id = _resolve_department(claims, user_id)
        card_uid = (event.get("pathParameters") or {}).get("cardUid", "").upper()
        existing = rfid_table.get_item(Key={"cardUid": card_uid}).get("Item")
        if not existing:
            return _response(404, {"error": "Card not found"})
        if existing.get("departmentId") != department_id:
            return _response(403, {"error": "Forbidden"})

        rfid_table.delete_item(Key={"cardUid": card_uid})
        return _response(200, {"deleted": card_uid})

    if route_key == "GET /events":
        resp = events_table.query(
            KeyConditionExpression=Key("buildingId").eq("main"),
            ScanIndexForward=False,
            Limit=30,
        )
        return _response(200, {"events": resp.get("Items", [])})

    return _response(404, {"error": "Route not found"})

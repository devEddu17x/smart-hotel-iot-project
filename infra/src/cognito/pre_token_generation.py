import os
import boto3

dynamodb = boto3.resource("dynamodb")
users_table = dynamodb.Table(os.environ["USERS_TABLE_NAME"])


def handler(event, context):
    user_id = event["request"]["userAttributes"]["sub"]
    groups = event.get("request", {}).get("groupConfiguration", {}).get("groupsToOverride") or []

    response = users_table.get_item(Key={"userId": user_id})
    item = response.get("Item") or {}

    is_admin = "admin" in groups or item.get("role") == "admin"
    claims_to_add = {
        "role": "admin" if is_admin else "resident",
    }

    if item.get("departmentId"):
        claims_to_add["department"] = str(item["departmentId"])
    if item.get("name"):
        claims_to_add["name"] = str(item["name"])

    event["response"] = {
        "claimsOverrideDetails": {
            "claimsToAddOrOverride": claims_to_add,
        }
    }
    return event

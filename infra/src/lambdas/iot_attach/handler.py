import json
import os
import boto3
from botocore.exceptions import ClientError

iot = boto3.client("iot")
cognito_identity = boto3.client("cognito-identity")

IDENTITY_POOL_ID = os.environ["IDENTITY_POOL_ID"]
USER_POOL_PROVIDER = os.environ["USER_POOL_PROVIDER"]
POLICY_NAME = os.environ["MOBILE_IOT_POLICY_NAME"]


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _bearer_token(event):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    auth = headers.get("authorization", "")
    return auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else auth.strip()


def handler(event, context):
    """
    Attaches the mobile/web IoT policy to the caller's own Cognito identity.
    AWS IoT requires an IoT policy on authenticated Cognito identities in addition to the
    Identity Pool role; without it MQTT over WSS is disconnected right after connecting.
    The identityId is derived from the caller's ID token, so nobody can target another identity.
    Idempotent: attaching an already attached policy is a no-op.
    """
    token = _bearer_token(event)
    if not token:
        return _response(401, {"error": "Missing token"})

    try:
        identity_id = cognito_identity.get_id(
            IdentityPoolId=IDENTITY_POOL_ID,
            Logins={USER_POOL_PROVIDER: token},
        )["IdentityId"]
        iot.attach_policy(policyName=POLICY_NAME, target=identity_id)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "NotAuthorizedException":
            return _response(401, {"error": "Invalid token for identity pool"})
        raise

    return _response(200, {"identityId": identity_id, "policy": POLICY_NAME})

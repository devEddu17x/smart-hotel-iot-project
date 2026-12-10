#!/usr/bin/env bash
set -euo pipefail

# Resets all users in Cognito + DynamoDB UsersTable for a given environment
# and provisions a single administrator account.
#
# Usage:
#   ./scripts/reset-users-and-create-admin.sh [dev|qa|prod] [admin_email] [admin_password] [admin_name]

ENV_NAME="${1:-dev}"
ADMIN_EMAIL="${2:-admin@smarthotel.test}"
ADMIN_PASSWORD="${3:-AdminHotel2026!}"
ADMIN_NAME="${4:-Administrador}"
PROFILE="${AWS_PROFILE:-smart-hotel}"
REGION="${AWS_REGION:-us-east-1}"
STACK_NAME="smart-hotel-iot-${ENV_NAME}"

get_output() {
  aws --profile "$PROFILE" --region "$REGION" cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" \
    --output text
}

USER_POOL_ID="$(get_output UserPoolId)"
USERS_TABLE="$(get_output UsersTableName)"

echo "Stack:      $STACK_NAME"
echo "UserPoolId: $USER_POOL_ID"
echo "UsersTable: $USERS_TABLE"

echo "--- Cleaning existing Cognito users ---"
USERNAMES=$(aws --profile "$PROFILE" --region "$REGION" cognito-idp list-users \
  --user-pool-id "$USER_POOL_ID" \
  --query 'Users[].Username' --output text)

for u in $USERNAMES; do
  if [[ -n "$u" && "$u" != "None" ]]; then
    echo "Deleting Cognito user: $u"
    aws --profile "$PROFILE" --region "$REGION" cognito-idp admin-delete-user \
      --user-pool-id "$USER_POOL_ID" --username "$u"
  fi
done

echo "--- Cleaning existing DynamoDB UsersTable items ---"
USER_IDS=$(aws --profile "$PROFILE" --region "$REGION" dynamodb scan \
  --table-name "$USERS_TABLE" \
  --projection-expression "userId" \
  --query 'Items[].userId.S' --output text)

for uid in $USER_IDS; do
  if [[ -n "$uid" && "$uid" != "None" ]]; then
    echo "Deleting DynamoDB user item: $uid"
    aws --profile "$PROFILE" --region "$REGION" dynamodb delete-item \
      --table-name "$USERS_TABLE" \
      --key "{\"userId\":{\"S\":\"$uid\"}}"
  fi
done

echo "--- Creating Admin user: $ADMIN_EMAIL ---"
ADMIN_SUB=$(aws --profile "$PROFILE" --region "$REGION" cognito-idp admin-create-user \
  --user-pool-id "$USER_POOL_ID" \
  --username "$ADMIN_EMAIL" \
  --user-attributes Name=email,Value="$ADMIN_EMAIL" Name=email_verified,Value=true \
  --message-action SUPPRESS \
  --query "User.Attributes[?Name=='sub'].Value | [0]" \
  --output text)

aws --profile "$PROFILE" --region "$REGION" cognito-idp admin-set-user-password \
  --user-pool-id "$USER_POOL_ID" \
  --username "$ADMIN_EMAIL" \
  --password "$ADMIN_PASSWORD" \
  --permanent

aws --profile "$PROFILE" --region "$REGION" cognito-idp admin-add-user-to-group \
  --user-pool-id "$USER_POOL_ID" \
  --username "$ADMIN_EMAIL" \
  --group-name admin

NOW_ISO="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
aws --profile "$PROFILE" --region "$REGION" dynamodb put-item \
  --table-name "$USERS_TABLE" \
  --item "{
    \"userId\": {\"S\": \"$ADMIN_SUB\"},
    \"email\": {\"S\": \"$ADMIN_EMAIL\"},
    \"name\": {\"S\": \"$ADMIN_NAME\"},
    \"role\": {\"S\": \"admin\"},
    \"createdAt\": {\"S\": \"$NOW_ISO\"},
    \"updatedAt\": {\"S\": \"$NOW_ISO\"}
  }"

echo "Admin created successfully!"
echo "  Email:  $ADMIN_EMAIL"
echo "  UserId: $ADMIN_SUB"
echo "  Role:   admin"

#!/usr/bin/env bash
# Deploy Placement Sentinel (Google Cloud edition) into a Google Cloud project, from scratch or again.
#
# Run in Cloud Shell (or any shell with gcloud logged in as a project Owner), from the repository root:
#     cp .env.example .env      # fill in the DEPLOYMENT and PROFILE sections
#     bash scripts/deploy.sh
#
# Safe to run again: every step skips what already exists, and a re-run redeploys the code.
# The four secrets are typed in (hidden) the first time only; they never go into .env or Git.
set -euo pipefail

cd "$(dirname "$0")/.."
[ -f .env ] || { echo "No .env file. Run: cp .env.example .env  and fill it in."; exit 1; }

# Read KEY=VALUE lines from .env without executing them (values may contain spaces).
envval() {
  local line
  line=$(grep -E "^$1=" .env | tail -1 || true)
  line=${line#*=}
  line=${line%%  #*}                                  # drop "  # comment"
  printf '%s' "$line" | sed -e 's/[[:space:]]*$//'
}

PROJECT_ID=$(envval PROJECT_ID); REGION=$(envval REGION)
PUSH_SERVICE=$(envval PUSH_SERVICE); WEBHOOK_SERVICE=$(envval WEBHOOK_SERVICE)
BASE_IMAGE=$(envval BASE_IMAGE); TZ_NAME=$(envval SCHEDULER_TIME_ZONE)
: "${REGION:=asia-south1}" "${PUSH_SERVICE:=gmail-notification-handler}" "${WEBHOOK_SERVICE:=telegram-webhook}"
: "${BASE_IMAGE:=python312}" "${TZ_NAME:=Asia/Kolkata}"
for key in PROJECT_ID USER_NAME USER_REG_NO USER_NEO_ID TELEGRAM_CHAT_ID; do
  [ -n "$(envval $key)" ] || { echo "Fill in $key in .env first."; exit 1; }
done

TOPIC=gmail-notifications
SUBSCRIPTION=gmail-notifications-push
RUNTIME_SA_NAME=sentinel-runtime
INVOKER_SA_NAME=sentinel-invoker
SECRETS=(GMAIL_TOKEN_JSON GEMINI_API_KEY TELEGRAM_BOT_TOKEN TELEGRAM_WEBHOOK_SECRET)

gcloud config set project "$PROJECT_ID" >/dev/null
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
RUNTIME_SA="$RUNTIME_SA_NAME@$PROJECT_ID.iam.gserviceaccount.com"
INVOKER_SA="$INVOKER_SA_NAME@$PROJECT_ID.iam.gserviceaccount.com"
step() { printf '\n== %s\n' "$*"; }

step "1/9 Turning on the APIs (about a minute the first time)"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  pubsub.googleapis.com firestore.googleapis.com secretmanager.googleapis.com \
  cloudscheduler.googleapis.com gmail.googleapis.com

step "2/9 Firestore database"
if gcloud firestore databases describe --database='(default)' >/dev/null 2>&1; then
  echo "exists"
else
  gcloud firestore databases create --location="$REGION" --type=firestore-native
fi

step "3/9 Service accounts"
for name in "$RUNTIME_SA_NAME" "$INVOKER_SA_NAME"; do
  gcloud iam service-accounts describe "$name@$PROJECT_ID.iam.gserviceaccount.com" >/dev/null 2>&1 \
    || gcloud iam service-accounts create "$name" --display-name="Placement Sentinel ($name)"
done
sleep 5  # new service accounts take a moment to become usable in IAM
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$RUNTIME_SA" \
  --role=roles/datastore.user --condition=None >/dev/null
# Pub/Sub signs its push requests as the invoker account
gcloud iam service-accounts add-iam-policy-binding "$INVOKER_SA" \
  --member="serviceAccount:service-$PROJECT_NUMBER@gcp-sa-pubsub.iam.gserviceaccount.com" \
  --role=roles/iam.serviceAccountTokenCreator >/dev/null

step "4/9 Secrets (typed in once, hidden)"
for s in "${SECRETS[@]}"; do
  if gcloud secrets describe "$s" >/dev/null 2>&1; then
    echo "$s exists (to change it: gcloud secrets versions add $s --data-file=-)"
  else
    read -r -s -p "Paste $s and press Enter: " value; echo
    [ -n "$value" ] || { echo "Empty value; stopping."; exit 1; }
    printf '%s' "$value" | gcloud secrets create "$s" --data-file=- --replication-policy=automatic >/dev/null
    unset value
    echo "$s created"
  fi
  gcloud secrets add-iam-policy-binding "$s" --member="serviceAccount:$RUNTIME_SA" \
    --role=roles/secretmanager.secretAccessor >/dev/null
done

step "5/9 Pub/Sub topic that Gmail publishes to"
gcloud pubsub topics describe "$TOPIC" >/dev/null 2>&1 || gcloud pubsub topics create "$TOPIC"
gcloud pubsub topics add-iam-policy-binding "$TOPIC" \
  --member=serviceAccount:gmail-api-push@system.gserviceaccount.com --role=roles/pubsub.publisher >/dev/null

step "6/9 Deploying the code (3-5 minutes each)"
ENV_FILE=$(mktemp)
trap 'rm -f "$ENV_FILE"' EXIT
{
  for key in USER_NAME USER_REG_NO USER_NEO_ID USER_PROGRAM USER_BRANCH USER_ELIGIBLE_BRANCHES TELEGRAM_CHAT_ID \
             GEMINI_MODEL GEMINI_FALLBACK_MODEL TRANSLATE_MODEL SPAM_ALERT_DOMAINS SPAM_ALERT_KEYWORDS \
             UNSEEN_WINDOW_DAYS REMINDER_AFTER_HOURS REMINDER_MAX_HOURS VOICE_ENABLED VOICE_EMAIL_TYPES \
             VOICE_LIST_STATUSES VOICE_STUDENT_NAME TTS_MODEL TTS_FALLBACK_MODEL TTS_VOICE; do
    value=$(envval "$key")
    [ -n "$value" ] && printf '%s: "%s"\n' "$key" "${value//\"/\\\"}"
  done
  printf 'PUBSUB_TOPIC: "projects/%s/topics/%s"\n' "$PROJECT_ID" "$TOPIC"
} > "$ENV_FILE"
SECRET_FLAGS=""
for s in "${SECRETS[@]}"; do SECRET_FLAGS+="$s=$s:latest,"; done
SECRET_FLAGS=${SECRET_FLAGS%,}

deploy() {  # name, entry point, auth flag
  gcloud run deploy "$1" --source . --function "$2" --base-image "$BASE_IMAGE" --region "$REGION" \
    --service-account "$RUNTIME_SA" "$3" --env-vars-file "$ENV_FILE" --set-secrets "$SECRET_FLAGS" \
    --memory 1Gi --cpu 1 --timeout 540 --concurrency 4 --max-instances 3 --quiet
}
deploy "$PUSH_SERVICE" gmail_push_handler --no-allow-unauthenticated
# Telegram cannot sign its requests; the endpoint checks X-Telegram-Bot-Api-Secret-Token instead.
deploy "$WEBHOOK_SERVICE" telegram_webhook --allow-unauthenticated
PUSH_URL=$(gcloud run services describe "$PUSH_SERVICE" --region "$REGION" --format='value(status.url)')
WEBHOOK_URL=$(gcloud run services describe "$WEBHOOK_SERVICE" --region "$REGION" --format='value(status.url)')
gcloud run services add-iam-policy-binding "$PUSH_SERVICE" --region "$REGION" \
  --member="serviceAccount:$INVOKER_SA" --role=roles/run.invoker >/dev/null

step "7/9 Push subscription (Pub/Sub -> $PUSH_SERVICE)"
if gcloud pubsub subscriptions describe "$SUBSCRIPTION" >/dev/null 2>&1; then
  gcloud pubsub subscriptions update "$SUBSCRIPTION" --push-endpoint="$PUSH_URL/" \
    --push-auth-service-account="$INVOKER_SA" >/dev/null
  echo "updated"
else
  gcloud pubsub subscriptions create "$SUBSCRIPTION" --topic="$TOPIC" --push-endpoint="$PUSH_URL/" \
    --push-auth-service-account="$INVOKER_SA" --ack-deadline=600 \
    --min-retry-delay=10s --max-retry-delay=600s --message-retention-duration=1d
fi

step "8/9 Scheduler: renew the Gmail watch daily, unread reminders 5 times a day"
job() {  # name, cron, action
  local args=(--location="$REGION" --schedule="$2" --time-zone="$TZ_NAME" --uri="$PUSH_URL/" --http-method=POST
              --headers=Content-Type=application/json --message-body="{\"action\": \"$3\"}"
              --oidc-service-account-email="$INVOKER_SA" --oidc-token-audience="$PUSH_URL")
  if gcloud scheduler jobs describe "$1" --location="$REGION" >/dev/null 2>&1; then
    gcloud scheduler jobs update http "$1" "${args[@]}" >/dev/null && echo "$1 updated"
  else
    gcloud scheduler jobs create http "$1" "${args[@]}" >/dev/null && echo "$1 created"
  fi
}
job gmail-watch-renew "0 6 * * *" renew_watch
job unseen-reminder "0 9-21/3 * * *" remind_unseen
gcloud scheduler jobs run gmail-watch-renew --location="$REGION"   # start the Gmail watch now

step "9/9 Telegram webhook"
bash scripts/set_webhook.sh "$WEBHOOK_URL"

printf '\nDone.\n  Gmail notifications -> %s\n  Telegram commands   -> %s\n' "$PUSH_URL" "$WEBHOOK_URL"
echo "Send /start to your bot, then email yourself 'Test: shortlisted for interview' from another account."

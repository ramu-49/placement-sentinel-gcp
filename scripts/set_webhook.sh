#!/usr/bin/env bash
# Point the Telegram bot at the telegram_webhook function, with the secret header it checks.
# Reads the bot token and webhook secret from Secret Manager, so nothing secret is typed or stored.
#     bash scripts/set_webhook.sh https://telegram-webhook-xxxx.a.run.app
set -euo pipefail
URL=${1:?usage: bash scripts/set_webhook.sh <telegram-webhook URL>}
TOKEN=$(gcloud secrets versions access latest --secret=TELEGRAM_BOT_TOKEN)
SECRET=$(gcloud secrets versions access latest --secret=TELEGRAM_WEBHOOK_SECRET)
curl -s "https://api.telegram.org/bot$TOKEN/setWebhook" \
  --data-urlencode "url=$URL/" \
  --data-urlencode "secret_token=$SECRET" \
  --data-urlencode 'allowed_updates=["message"]'
echo
curl -s "https://api.telegram.org/bot$TOKEN/getWebhookInfo" | python3 -c \
  'import json,sys; d=json.load(sys.stdin)["result"]; print("webhook:", d.get("url"), "| pending:", d.get("pending_update_count"), "| last error:", d.get("last_error_message", "none"))'
unset TOKEN SECRET

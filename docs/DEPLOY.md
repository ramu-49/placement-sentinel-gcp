# Deploy into a new Google Cloud project

About 45 minutes. Do parts 1–2 on your own computer, part 3 in **Cloud Shell**, and part 4 in Telegram and Gmail.

## 1. Prepare (browser)

1. **Project:** in the [Google Cloud console](https://console.cloud.google.com), create a project and link a billing account. The free tiers cover normal use, but billing must be on. Note the **project ID**.
2. **Telegram bot:**
   - In @BotFather, send `/newbot` and copy the token.
   - Send your bot `hi`, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy your `"chat":{"id": ...}`. It must be **your** ID, not the bot's.
3. **Gemini API key:** create one at <https://aistudio.google.com/apikey>.
4. **Webhook secret:** make up a 32-character string of letters, digits, `_` or `-` (Telegram allows nothing else).

## 2. Gmail token (your computer, about 10 minutes)

1. **Turn on the Gmail API:** in the same project, open **APIs & Services → Library → Gmail API → Enable**.
2. **Set up Google Auth Platform:** open **Google Auth Platform → Get started**:
   - App name: `placement-sentinel`; support and contact email: your Gmail
   - **Audience: External**, then add your Gmail under **Test users**. Or choose **Personal** if your console offers it; a Personal app's tokens don't expire every 7 days.
3. **Add the scope:** **Data Access → Add or remove scopes** → `.../auth/gmail.readonly` → **Update** → **Save**.
4. **Create the client:** **Clients → Create client → Desktop app** → **Create**. Copy the client ID and secret.
5. **Run the token script** in a terminal:
   ```bash
   pip3 install --user google-auth-oauthlib requests
   python3 scripts/get_gmail_token.py --email you@gmail.com
   ```
   - Paste the client ID and secret when asked.
   - Choose the browser profile signed in to that Gmail.
   - Click **Continue / Allow**.
   - The script prints one line of JSON (the token). **Copy it, but don't paste it into any chat.**

**"Testing" apps:** if the app stays in **Testing** status with an External audience, Google expires the token after 7 days. Publish the app (**Audience → Publish app**) or use Personal mode so the token keeps working.

## 3. Deploy (Cloud Shell, about 15 minutes)

1. **Open Cloud Shell:** in the console, click the **>_** icon (top right) and make sure your project is selected.
2. **Get the code and fill in the settings:**
   ```bash
   git clone https://github.com/YOUR-USERNAME/placement-sentinel-gcp.git
   cd placement-sentinel-gcp
   cp .env.example .env
   nano .env
   ```
   In `nano`, fill in `PROJECT_ID`, `REGION` and the **PROFILE** section. Leave the **SECRETS** section as it is. Save with `Ctrl+O`, `Enter`, then exit with `Ctrl+X`.
3. **Run the deploy script:**
   ```bash
   bash scripts/deploy.sh
   ```
   - It asks for the 4 secrets, one at a time; paste each and press Enter. Nothing shows while you paste, which is normal.
   - The script then turns on the APIs, creates Firestore, the service accounts, the topic, both functions, the push subscription and 2 scheduler jobs. It also starts the Gmail watch and connects the Telegram webhook.
   - **Expected at the end:** `Done.`, the two URLs, and a `webhook: https://...` line with `last error: none`.
4. **Re-running is safe.** It skips anything that already exists and redeploys the code.

## 4. Check it works

1. **Bot commands:** send `/start` to your bot. You should get the list of commands.
2. **A real alert:** from another account, email yourself with the subject `Test: shortlisted for interview` and a short body. Within about 30 seconds, you should get an alert in Telegram.
3. **Logs, if nothing arrives:**
   ```bash
   gcloud run services logs read gmail-notification-handler --region asia-south1 --limit 50
   ```
   Look for a `DEBUG: from=... decision=...` line for your mail. An `ERROR` line names the problem.

## Changing things later

| Change | How |
|---|---|
| Code | Edit on GitHub, then **Actions → Deploy to Cloud Run** ([setup](DEPLOY_FROM_GITHUB.md)). Or `git pull && bash scripts/deploy.sh` in Cloud Shell |
| A setting (e.g. `REMINDER_AFTER_HOURS`) | `gcloud run services update gmail-notification-handler --region asia-south1 --update-env-vars REMINDER_AFTER_HOURS=24` |
| A secret | `gcloud secrets versions add GEMINI_API_KEY --data-file=-`, paste, press `Ctrl+D`. New instances pick it up; to force it, run any `services update` |
| Add a family member | Firestore console → `recipients` → **Add document** (ID = their chat ID, field `name`) |
| Pause alerts | `gcloud scheduler jobs pause gmail-watch-renew --location asia-south1`. The watch then lapses within 7 days. To stop immediately, also run `gcloud pubsub subscriptions delete gmail-notifications-push` |

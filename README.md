# Placement Sentinel: Google Cloud edition

Placement-mail alerts on Telegram **within seconds**. Gmail pushes every new mail to a Cloud Run function. The function reads the full mail and its attachments, checks whether **you** are on a shortlist, verifies every fact Gemini extracts against the mail, removes duplicates, and sends a short alert. It can send the alert to family members too, in five languages, and add a voice note.

```mermaid
flowchart LR
    G[Gmail<br/>users.watch] -->|new mail| T[Pub/Sub topic<br/>gmail-notifications]
    T -->|push, OIDC| F[Cloud Run function<br/>gmail_push_handler]
    F --> M[Read mail + attachments<br/>Gmail API, read-only]
    M --> L[Find you in lists<br/>matcher.py]
    M --> S[Gemini: extract + compose<br/>summarizer / composer]
    S --> V[Verify every fact<br/>grounding.py]
    L --> D{Duplicate?<br/>eligible?}
    V --> D
    D -->|new| A[Telegram alert<br/>+ translation + voice]
    F <--> FS[(Firestore<br/>state, recipients)]
    C[Cloud Scheduler] -->|renew_watch / remind_unseen| F
    U[Telegram commands] --> W[Cloud Run function<br/>telegram_webhook]
```

## Features

- **Seconds, not minutes.** Gmail `users.watch` → Pub/Sub → Cloud Run. Nothing polls the mailbox.
- **Reads everything.** It reads the body, HTML links, PDFs, Excel/CSV, Word files and images. Scanned PDFs and photos are read with Gemini OCR.
- **"Am I on the list?"** It searches every list for your name, registration number and NEO ID, and tolerates OCR typos. The answer is one of **FOUND**, **NEAR_MATCH**, **NAME_ONLY**, **NOT_FOUND** or **NO_LIST**.
- **No made-up facts.** Gemini extracts the company, dates, venue and links. Code then checks each value and each composed line against the mail, and removes anything it can't find there.
- **Deduplication.** Forwarded copies, reminders and re-sent lists don't alert twice. Real updates, such as a changed time or venue, are marked **Updated**.
- **Eligibility.** A drive only for branches you aren't in is skipped, unless your name is on its list.
- **Spam sweep.** Placement mail that lands in Spam still alerts you, and you're asked to mark it "Not spam".
- **Telegram commands:**
  - `/unseen` lists alerts you haven't opened in Gmail.
  - `/change_language` switches between English, Hindi, Telugu, Malayalam and Tamil.
  - `/voice_on` and `/voice_off` turn voice notes on or off.
- **Reminders and family recipients.** Unread alerts are reminded once, 12–72 hours later. Family members can receive alerts in their own language.
- **Retries without double alerts.** Pub/Sub may deliver a notification more than once and retries failures. A Firestore lease plus delivery records make sure each person gets each alert once.

## Modules

| File | Role |
|---|---|
| `main.py` | HTTP entry points `gmail_push_handler` and `telegram_webhook`; Gmail history; attachments; spam sweep; orchestration |
| `summarizer.py` | Gemini structured extraction (JSON schema), plus a keyword fallback when Gemini is down |
| `grounding.py` | Removes extracted values that aren't supported by the mail (numbers, months, dates, text) |
| `composer.py` | Gemini writes the alert; every line is checked before it's used |
| `message.py` | Fixed-format alerts (fallback) and the list-status line |
| `matcher.py` | Finds you in lists (exact, fuzzy name, OCR-tolerant ID) |
| `doc_reader.py` | PDF, Excel, CSV, Word and image reading; HTML to text; signature and quote stripping |
| `links.py` | Extracts links and sorts them into apply / meeting / JD / list |
| `dedupe.py` | Exact and semantic duplicate detection, update detection |
| `eligibility.py` | Branch and program eligibility from the mail's text |
| `spam_filter.py` | Which Spam-folder mails are worth processing |
| `state.py` | Firestore: lease, alert record, history ID, recipients |
| `delivery.py` | Sends to the owner and recipients; pauses chats that blocked the bot |
| `language.py` | Language preferences and Gemini translation (HTML-safe) |
| `voice.py` | Short voice-note script plus Gemini TTS, encoded as MP3 |
| `unseen.py` | `/unseen` and the scheduled unread reminder |
| `telegram_io.py` | Telegram Bot API calls, with a plain-text retry if HTML is rejected |
| `scripts/` | `get_gmail_token.py` (read-only Gmail token), `deploy.sh` (whole deployment), `set_webhook.sh` |
| `tests/` | 23 tests with Gmail, Firestore, Gemini and Telegram mocked |

## Deploy

- **New Google Cloud project:** follow [`docs/DEPLOY.md`](docs/DEPLOY.md). After you fill in `.env`, one script (`scripts/deploy.sh`) creates everything: APIs, Firestore, service accounts, secrets, topic, both functions, push subscription, scheduler jobs and the Telegram webhook.
- **Already deployed:** [`docs/DEPLOY_FROM_GITHUB.md`](docs/DEPLOY_FROM_GITHUB.md) sets up a **Deploy to Cloud Run** button in the Actions tab. It uses Workload Identity Federation, so no keys are stored in GitHub.

## Configuration

All settings are environment variables; see [`.env.example`](.env.example) for the full list with defaults.

| Kind | Variables |
|---|---|
| Secrets (Secret Manager) | `GMAIL_TOKEN_JSON`, `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` |
| Who you are | `USER_NAME`, `USER_REG_NO`, `USER_NEO_ID`, `USER_PROGRAM`, `USER_BRANCH`, `USER_ELIGIBLE_BRANCHES`, `TELEGRAM_CHAT_ID` |
| Wiring | `PUBSUB_TOPIC` (set by `deploy.sh`) |
| Tuning | models (`GEMINI_MODEL`, `TRANSLATE_MODEL`, `TTS_*`), `SPAM_ALERT_*`, `UNSEEN_WINDOW_DAYS`, `REMINDER_*`, `VOICE_*` |

**Family recipients:** in the Firestore console, open the `recipients` collection → **Add document**. Use the person's Telegram chat ID as the document ID and add a field `name` (string). They must press **Start** in your bot once.

### Firestore collections

| Collection | Contents |
|---|---|
| `processed_emails/<message id>` | Status, lease, the alert text, the fields used for deduplication, who it was delivered to, `reminded_at` |
| `meta/gmail_history` | The last processed Gmail history ID |
| `recipients/<chat id>` | Family members (`name`, `active`) |
| `language_prefs/<chat id>` | `language`, `voice` |
| `daily_counts/<date>` | Counters |

## Develop

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q -W ignore::SyntaxWarning        # no cloud access needed
```

You can also edit on GitHub: open a file → pencil icon → **Commit changes**. The **Tests** workflow runs on every change. Deploy with **Actions → Deploy to Cloud Run → Run workflow** once it's set up.

## Security

- **Gmail access is read-only.** The token is OAuth with the `gmail.readonly` scope, so it can't send, delete or change mail. Revoke it at <https://myaccount.google.com/permissions>.
- **Secrets stay in Secret Manager.** Only the runtime service account can read them. They aren't in the code, the image or this repository.
- **The Gmail push endpoint is private.** Only Pub/Sub and Cloud Scheduler can call it, using a signed OIDC token from the invoker service account.
- **The Telegram endpoint is public,** because Telegram can't sign requests. It rejects any request without the secret header, compared in constant time, and ignores chats that aren't registered.
- **GitHub deploys use short-lived credentials** (Workload Identity Federation) that only this repository can obtain. No service-account keys exist.

## Cost

At student volume (a few hundred mails a month), Cloud Run, Pub/Sub, Firestore, Secret Manager and Scheduler stay within or close to their free tiers. Expect a few rupees a month, mostly stored container images. Gemini usage depends on your API key's plan. Set a budget alert on the billing account.

## Limitations

- **Gmail watch expiry:** the watch expires after 7 days. The daily `gmail-watch-renew` job keeps it alive; if that job stops, alerts stop.
- **Gemini outages:** if Gemini is down, alerts fall back to a basic format (sender, subject, list status, links).
- **Possible slowdowns:** very large attachments, or many recipients with translation and voice, can approach Pub/Sub's 10-minute acknowledgement limit.
- **College-specific defaults:** the default rules (sender `cdc`, domain `vitap.ac.in`) are tuned for VIT-AP. Change `SPAM_ALERT_DOMAINS` for another college.

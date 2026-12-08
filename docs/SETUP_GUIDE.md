# Setup guide: put this code on GitHub

About 15 minutes. These steps work on a borrowed computer: nothing goes into its global Git settings and no password is saved. Replace `YOUR-USERNAME` with your GitHub username.

## 1. Create the empty repository (github.com)

1. Click **+** (top right) → **New repository**.
2. Fill in the form:
   - **Repository name:** `placement-sentinel-gcp`
   - **Description:** `Event-driven placement-mail alerts: Gmail push → Pub/Sub → Cloud Run → Gemini (verified) → Telegram, with shortlist matching, OCR, dedupe, reminders, 5 languages and voice notes.`
   - **Public**
   - **Don't** add a README, .gitignore or license.
3. Click **Create repository**.

## 2. Let your token push to it

If you still have the fine-grained token from the first project, edit it instead of making a new one:

1. Open **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens**.
2. Click the token → **Edit**.
3. Under **Only select repositories**, also tick `placement-sentinel-gcp`.
4. Click **Update**.

Its permissions (**Contents** and **Workflows**: Read and write) already cover the new repository.

## 3. Push from the terminal

```bash
mkdir -p ~/tmp-sentinel && cd ~/tmp-sentinel
unzip -q ~/Downloads/placement-sentinel-gcp.zip
cd placement-sentinel-gcp && ls -a
git init
git checkout -b main
git config user.name "YOUR-USERNAME"
git config user.email "YOUR-USERNAME@users.noreply.github.com"
git add -A
git commit -m "Initial commit: Placement Sentinel (Google Cloud edition)"
git remote add origin https://github.com/YOUR-USERNAME/placement-sentinel-gcp.git
git -c credential.helper= push -u origin main
```

- **Folder check:** `ls -a` should list `.github`, `.gitignore`, `.gcloudignore`, `.env.example`, the 17 `.py` files, `scripts`, `tests` and `docs`.
- **Credentials:** at **Username**, type your GitHub username. At **Password**, paste the token (it doesn't show) and press Enter.
- **Expected:** `* [new branch] main -> main`.

## 4. Repository settings (github.com)

1. **About box:** on the **Code** tab, click the gear icon next to **About**.
   - Paste the description.
   - Add the topics `google-cloud`, `cloud-run`, `pubsub`, `firestore`, `gemini`, `gmail-api`, `telegram-bot`, `serverless`, `python`.
   - Click **Save changes**.
2. **Tests:** on the **Actions** tab, **Tests** should be running or already green. If it isn't there: **Tests** → **Run workflow**.
3. **Secrets:** none are needed for the tests, which mock every cloud service. The **Deploy to Cloud Run** workflow needs only the *variables* in [DEPLOY_FROM_GITHUB.md](DEPLOY_FROM_GITHUB.md), once you set it up.

## 5. Clean up the borrowed computer

```bash
cd ~ && rm -rf ~/tmp-sentinel ~/Downloads/placement-sentinel-gcp.zip
```

When you no longer need the token, delete it in **Settings → Developer settings → Fine-grained tokens**. Sign out of GitHub in the browser.

# Deploy from GitHub (the "Deploy to Cloud Run" button)

This connects the repository to an **existing** deployment, so code edited on GitHub can be deployed with one click: **Actions → Deploy to Cloud Run → Run workflow**. The workflow first runs the tests, then updates only the **code** of the functions. Their environment variables, secrets and service account stay as they are.

GitHub signs in to Google with **Workload Identity Federation**: short-lived credentials that only this repository can obtain. No service-account key is ever created or stored.

**Before you start:** the deployed code is replaced with whatever is on `main`. Make sure the repository holds the code you want running.

## 1. Check how the functions were deployed (Cloud Shell, read-only)

```bash
PROJECT=your-project-id; REGION=asia-south1; gcloud config set project $PROJECT
gcloud run services list --region $REGION --format='table(metadata.name,status.url)'
gcloud run services describe gmail-notification-handler --region $REGION \
  --format='yaml(spec.template.metadata.annotations,spec.template.spec.serviceAccountName)' | grep -E "function|base-image|serviceAccountName"
```

The output tells you which of three cases you're in:

- **It shows `run.googleapis.com/function-target: gmail_push_handler` and a `base-images` line** (for example `python312`): the functions are Cloud Run functions, so the workflow works as written. Note the base image.
- **It shows `cloudfunctions.googleapis.com` instead:** the functions were deployed with `gcloud functions deploy`. Don't use this workflow until it's adapted.
- **The first command lists a second service that receives Telegram commands:** note its name; it's your `WEBHOOK_SERVICE`.

## 2. Create the deploy identity (Cloud Shell, once)

Replace `YOUR-USERNAME` in the `REPO` line, then paste the whole block:

```bash
PROJECT=your-project-id; REGION=asia-south1; REPO=YOUR-USERNAME/placement-sentinel-gcp
PUSH_SERVICE=gmail-notification-handler
gcloud config set project $PROJECT
PROJECT_NUMBER=$(gcloud projects describe $PROJECT --format='value(projectNumber)')
DEPLOYER=github-deployer@$PROJECT.iam.gserviceaccount.com

gcloud iam service-accounts create github-deployer --display-name="GitHub deploy ($REPO)"
sleep 5
for role in roles/run.developer roles/cloudbuild.builds.editor roles/artifactregistry.writer \
            roles/storage.admin roles/serviceusage.serviceUsageConsumer; do
  gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$DEPLOYER --role=$role --condition=None >/dev/null
done

# Deploying "as" the function's own account and Cloud Build's account needs permission on both.
RUNTIME=$(gcloud run services describe $PUSH_SERVICE --region $REGION --format='value(spec.template.spec.serviceAccountName)')
RUNTIME=${RUNTIME:-$PROJECT_NUMBER-compute@developer.gserviceaccount.com}
for sa in $RUNTIME $PROJECT_NUMBER-compute@developer.gserviceaccount.com; do
  gcloud iam service-accounts add-iam-policy-binding $sa --member=serviceAccount:$DEPLOYER \
    --role=roles/iam.serviceAccountUser >/dev/null
done

# Trust GitHub's sign-in, for this one repository only.
gcloud iam workload-identity-pools create github --location=global --display-name="GitHub Actions"
gcloud iam workload-identity-pools providers create-oidc github-repo --location=global \
  --workload-identity-pool=github --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository=='$REPO'"
gcloud iam service-accounts add-iam-policy-binding $DEPLOYER --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/$REPO"

echo; echo "GCP_WIF_PROVIDER = projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/providers/github-repo"
echo "GCP_DEPLOY_SA    = $DEPLOYER"
```

**Expected:** "Created" lines for the service account, the pool and the provider, then the two values to copy.

`roles/storage.admin` lets the deploy upload the source to Cloud Build's staging bucket. To narrow it later, replace it with `roles/storage.objectAdmin` on the `run-sources-…` bucket.

## 3. Add the repository variables (github.com)

Go to the repository → **Settings** → **Secrets and variables** → **Actions** → **Variables** tab → **New repository variable**. Add each of these. None of them is secret:

| Name | Value |
|---|---|
| `GCP_PROJECT_ID` | your project ID |
| `GCP_REGION` | `asia-south1` |
| `GCP_WIF_PROVIDER` | the `projects/.../providers/github-repo` line from step 2 |
| `GCP_DEPLOY_SA` | `github-deployer@<project>.iam.gserviceaccount.com` |
| `PUSH_SERVICE` | `gmail-notification-handler` (or your name for it) |
| `WEBHOOK_SERVICE` | the Telegram service's name from step 1; leave it out if there isn't one |
| `BASE_IMAGE` | the base image from step 1, e.g. `python312` |

## 4. Deploy

1. **Run it:** **Actions** → **Deploy to Cloud Run** → **Run workflow** → choose `both` → **Run workflow**.
2. **Check it:** the **test** job runs first, then **deploy**. Each function takes about 3–5 minutes.
3. **Confirm the new revision:**
   ```bash
   gcloud run revisions list --service gmail-notification-handler --region asia-south1 --limit 3
   ```
   The newest revision should be at the top, serving 100%.

**Roll back** if a deploy misbehaves:

```bash
gcloud run services update-traffic gmail-notification-handler --region asia-south1 --to-revisions=PREVIOUS-REVISION=100
```

**Remove GitHub's access** at any time:

```bash
gcloud iam workload-identity-pools delete github --location=global
```

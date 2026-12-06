#!/usr/bin/env bash
# Zyppia SEO connector: creates (or updates) a separate server for Search Console, GA4 reports and
# on-page SEO audits. It runs the same code as Zyppia Google Ads with CONNECTOR=seo, so it has only
# the SEO tools, its own address and its own sign-in. Connected WordPress sites are kept. The Google Ads and GMB servers
# are not touched.
#
# Run it in Google Cloud Shell (https://shell.cloud.google.com), signed in as the project owner:
#   bash seo.sh              create the SEO server, or update it to the latest version of the code
#   bash seo.sh --rollback   go back to the SEO server's previous version
set -euo pipefail

ADS_SERVICE="${ADS_SERVICE:-zyppia-ads-connector}"
SERVICE="${SERVICE:-zyppia-seo-connector}"
REGION="${REGION:-us-central1}"
TOKEN_SECRET="zyppia-seo-token-key"
PAGESPEED_SECRET="zyppia-pagespeed-api-key"
BRAVE_SECRET="zyppia-brave-api-key"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\n\033[31mSTOPPED: %s\033[0m\n' "$*"; exit 1; }

PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null || true)}"
if [ -z "$PROJECT" ] || [ "$PROJECT" = "(unset)" ]; then
  PROJECT="$(gcloud projects list --filter="name:'Zyppia Ads Connector'" --format='value(projectId)' --limit=1)"
fi
[ -n "$PROJECT" ] || fail "No Google Cloud project found. Run: gcloud config set project YOUR-PROJECT-ID"
gcloud config set project "$PROJECT" >/dev/null 2>&1
PN="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
SA="serviceAccount:${PN}-compute@developer.gserviceaccount.com"
say "Project: $PROJECT"

if [ "${1:-}" = "--rollback" ]; then
  PREV="$(gcloud run revisions list --service "$SERVICE" --region "$REGION" \
          --sort-by='~metadata.creationTimestamp' --format='value(metadata.name)' --limit=2 | sed -n 2p)"
  [ -n "$PREV" ] || fail "There's no earlier SEO version to go back to."
  gcloud run services update-traffic "$SERVICE" --region "$REGION" --to-revisions "$PREV=100" --quiet
  say "DONE. The SEO connector runs the earlier version. Google Ads and GMB were not touched."
  exit 0
fi

say "1/4 Reading the Google Ads server's settings (read only, nothing is changed there) ..."
ADS_JSON="$(gcloud run services describe "$ADS_SERVICE" --region "$REGION" --format=json)" \
  || fail "Couldn't find the $ADS_SERVICE server in $REGION."
ENV_FILE="$(mktemp)"
CLIENT_SECRET="$(printf '%s' "$ADS_JSON" | python3 -c '
import json, sys
svc = json.load(sys.stdin)
c = svc["spec"]["template"]["spec"]["containers"][0]
env = {e["name"]: e for e in c.get("env", [])}
out = {k: env[k]["value"] for k in ("GOOGLE_OAUTH_CLIENT_ID", "ALLOWED_EMAILS", "READ_ONLY_EMAILS") if "value" in env.get(k, {})}
with open(sys.argv[1], "w") as f:
    json.dump(out, f)
with open(sys.argv[1] + ".image", "w") as f:
    f.write(c["image"])
print(env.get("GOOGLE_OAUTH_CLIENT_SECRET", {}).get("valueFrom", {}).get("secretKeyRef", {}).get("name", ""))
' "$ENV_FILE")"
IMAGE="$(cat "$ENV_FILE.image")"
[ -n "$CLIENT_SECRET" ] || fail "The Ads server has no GOOGLE_OAUTH_CLIENT_SECRET secret."
URL="https://${SERVICE}-${PN}.${REGION}.run.app"
python3 - "$ENV_FILE" "$URL" "projects/$PN/secrets/zyppia-wp-sites" <<'PY'
import json, sys
p, url, wp_secret = sys.argv[1], sys.argv[2], sys.argv[3]
env = json.load(open(p))
env.update({"CONNECTOR": "seo", "PUBLIC_URL": url, "WP_SECRET": wp_secret})
with open(p, "w") as f:
    for k, v in env.items():
        f.write(f"{k}: {json.dumps(v)}\n")
PY
echo "OK (same Google sign-in client and allowed emails as Google Ads)"

say "2/4 Turning on the APIs it reads and making its own sign-in key (safe to repeat) ..."
gcloud services enable searchconsole.googleapis.com analyticsdata.googleapis.com analyticsadmin.googleapis.com \
  pagespeedonline.googleapis.com >/dev/null
if ! gcloud secrets describe "$TOKEN_SECRET" >/dev/null 2>&1; then
  python3 -c "import secrets;print(secrets.token_urlsafe(48),end='')" | gcloud secrets create "$TOKEN_SECRET" --data-file=- >/dev/null
fi
gcloud secrets add-iam-policy-binding "$TOKEN_SECRET" --member="$SA" --role=roles/secretmanager.secretAccessor >/dev/null
SECRETS="GOOGLE_OAUTH_CLIENT_SECRET=${CLIENT_SECRET}:latest,TOKEN_KEY=${TOKEN_SECRET}:latest"
if gcloud secrets describe "$PAGESPEED_SECRET" >/dev/null 2>&1; then
  gcloud secrets add-iam-policy-binding "$PAGESPEED_SECRET" --member="$SA" --role=roles/secretmanager.secretAccessor >/dev/null
  SECRETS="${SECRETS},PAGESPEED_API_KEY=${PAGESPEED_SECRET}:latest"
else
  echo "Note: no $PAGESPEED_SECRET secret, so cwv_report uses Google's shared PageSpeed quota (DEPLOY.md, 7c)."
fi
if gcloud secrets describe "$BRAVE_SECRET" >/dev/null 2>&1; then
  gcloud secrets add-iam-policy-binding "$BRAVE_SECRET" --member="$SA" --role=roles/secretmanager.secretAccessor >/dev/null
  SECRETS="${SECRETS},BRAVE_API_KEY=${BRAVE_SECRET}:latest"
else
  echo "Note: no $BRAVE_SECRET secret, so link prospecting can't search the web yet (DEPLOY.md, Phase 9)."
fi
# Optional AI engines for ai_visibility_check (DEPLOY.md, Phase 10): each key that exists adds that engine
for PAIR in GEMINI_API_KEY:zyppia-gemini-api-key OPENAI_API_KEY:zyppia-openai-api-key \
            PERPLEXITY_API_KEY:zyppia-perplexity-api-key; do
  VAR="${PAIR%%:*}"; NAME="${PAIR#*:}"
  if gcloud secrets describe "$NAME" >/dev/null 2>&1; then
    gcloud secrets add-iam-policy-binding "$NAME" --member="$SA" --role=roles/secretmanager.secretAccessor >/dev/null
    SECRETS="${SECRETS},${VAR}=${NAME}:latest"
  fi
done
# WordPress logins: the server reads this secret and adds a version when a site is connected with one click
WP_SECRET="zyppia-wp-sites"
if ! gcloud secrets describe "$WP_SECRET" >/dev/null 2>&1; then
  printf '# Zyppia SEO WordPress sites\n' | gcloud secrets create "$WP_SECRET" --data-file=- >/dev/null
fi
for ROLE in roles/secretmanager.secretAccessor roles/secretmanager.secretVersionAdder; do
  gcloud secrets add-iam-policy-binding "$WP_SECRET" --member="$SA" --role="$ROLE" >/dev/null
done
SECRETS="${SECRETS},WP_SITES=${WP_SECRET}:latest"
echo "OK"

say "3/4 Starting the SEO server from the same build as Google Ads (1 to 2 minutes) ..."
gcloud run deploy "$SERVICE" --image "$IMAGE" --region "$REGION" --allow-unauthenticated \
  --env-vars-file "$ENV_FILE" --set-secrets "$SECRETS" --min-instances 0 --max-instances 2 --timeout 300 --memory 1Gi --quiet
rm -f "$ENV_FILE" "$ENV_FILE.image"

say "4/4 Checking it answers ..."
for i in 1 2 3 4 5 6; do
  if curl -fsS "$URL/health" | grep -q '"ok"'; then
    say "DONE. The SEO connector is running. Google Ads and GMB were not touched."
    echo
    echo "If this is the first time, finish with two things:"
    echo " a) Add this redirect URI to your OAuth client (Google Auth Platform > Clients > your client > Authorized redirect URIs):"
    echo "      $URL/oauth/google/callback"
    echo "    https://console.cloud.google.com/auth/clients?project=$PROJECT"
    echo " b) In Claude: Settings > Connectors > Add custom connector. Name: Zyppia SEO  URL:"
    echo "      $URL/mcp"
    exit 0
  fi
  sleep 10
done
fail "The SEO server didn't answer at $URL/health. Google Ads and GMB are not affected. Send a screenshot of this to Claude."

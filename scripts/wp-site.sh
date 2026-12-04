#!/usr/bin/env bash
# Connect WordPress sites to the Zyppia SEO connector, so Claude can preview, apply and undo SEO fixes there.
# Each site needs the "Zyppia SEO Helper" plugin and an Application Password (docs/DEPLOY.md, Phase 8).
# The logins are kept in Secret Manager (secret zyppia-wp-sites), never in the code.
#
# Run it in Google Cloud Shell, signed in as the project owner:
#   bash wp-site.sh add https://dxbtravel.com      asks for the WordPress user and the Application Password
#   bash wp-site.sh remove https://dxbtravel.com
#   bash wp-site.sh list                            site addresses and users only, never the passwords
set -euo pipefail

SERVICE="${SERVICE:-zyppia-seo-connector}"
REGION="${REGION:-us-central1}"
SECRET="zyppia-wp-sites"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\n\033[31mSTOPPED: %s\033[0m\n' "$*"; exit 1; }
usage() { fail "Use: bash wp-site.sh add https://site.com | remove https://site.com | list"; }

ACTION="${1:-}"; SITE="${2:-}"
case "$ACTION" in add|remove) [ -n "$SITE" ] || usage ;; list) ;; *) usage ;; esac

PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null || true)}"
if [ -z "$PROJECT" ] || [ "$PROJECT" = "(unset)" ]; then
  PROJECT="$(gcloud projects list --filter="name:'Zyppia Ads Connector'" --format='value(projectId)' --limit=1)"
fi
[ -n "$PROJECT" ] || fail "No Google Cloud project found. Run: gcloud config set project YOUR-PROJECT-ID"
gcloud config set project "$PROJECT" >/dev/null 2>&1
PN="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
SA="serviceAccount:${PN}-compute@developer.gserviceaccount.com"

CURRENT="$(mktemp)"; NEW="$(mktemp)"
trap 'rm -f "$CURRENT" "$NEW"' EXIT
if gcloud secrets describe "$SECRET" >/dev/null 2>&1; then
  gcloud secrets versions access latest --secret "$SECRET" > "$CURRENT"
fi

# host of a site address, the same way the connector keys it (lower case, no www.)
host_of() { python3 -c 'import sys;u=sys.argv[1].strip().rstrip("/");print(u.split("://",1)[-1].split("/",1)[0].lower().removeprefix("www."))' "$1"; }
others() { # every saved line except the one for host $1
  python3 - "$1" "$CURRENT" <<'PY'
import sys
host, path = sys.argv[1], sys.argv[2]
for line in open(path).read().splitlines():
    p = line.split()
    if p and not p[0].startswith("#"):
        h = p[0].rstrip("/").split("://", 1)[-1].split("/", 1)[0].lower().removeprefix("www.")
        if h == host:
            continue
    if line.strip():
        print(line)
PY
}

if [ "$ACTION" = "list" ]; then
  say "WordPress sites connected to Zyppia SEO:"
  awk 'NF && $1 !~ /^#/ {print "  " $1 "   user: " $2}' "$CURRENT"
  [ -s "$CURRENT" ] || echo "  (none yet)"
  exit 0
fi

SITE="${SITE%/}"
case "$SITE" in https://*) ;; http://*) fail "Use the https:// address of the site." ;; *) SITE="https://$SITE" ;; esac
HOST="$(host_of "$SITE")"

if [ "$ACTION" = "add" ]; then
  say "Connecting $SITE"
  read -r -p "WordPress username or email (the user who made the Application Password): " WP_USER
  [ -n "$WP_USER" ] || fail "No username given."
  case "$WP_USER" in *" "*) fail "That username has a space; use the user's email address instead." ;; esac
  read -r -s -p "Application Password (paste it; nothing shows while you paste): " WP_PASS; echo
  WP_PASS="$(printf '%s' "$WP_PASS" | tr -s ' ' | sed 's/^ *//;s/ *$//')"
  [ -n "$WP_PASS" ] || fail "No password given."

  say "Checking the login and the Zyppia SEO Helper plugin ..."
  CODE="$(curl -sS -o /tmp/wp-status.json -w '%{http_code}' -u "$WP_USER:$WP_PASS" \
          -A "ZyppiaSEOConnector/1.0" "$SITE/wp-json/zyppia-seo/v1/status" || true)"
  case "$CODE" in
    200) python3 -c 'import json;d=json.load(open("/tmp/wp-status.json"));print("OK: WordPress", d.get("wordpress"), "| SEO plugin:", d.get("seo_engine"), "| helper", d.get("helper_version"))' 2>/dev/null || echo OK ;;
    401) fail "WordPress refused the login. Check the username and make a fresh Application Password (Users > Profile)." ;;
    404) fail "The Zyppia SEO Helper plugin isn't active on $SITE (or the REST API is blocked). Install it first: DEPLOY.md, Phase 8a." ;;
    403) fail "WordPress (or a security plugin/firewall) blocked the request. The user needs to be an Editor or Administrator, and the REST API must be allowed." ;;
    *) fail "$SITE answered $CODE. Check the address opens in a browser, then try again." ;;
  esac
  rm -f /tmp/wp-status.json
  { others "$HOST"; printf '%s %s %s\n' "$SITE" "$WP_USER" "$WP_PASS"; } > "$NEW"
else
  grep -q . "$CURRENT" || fail "No WordPress sites are connected yet."
  others "$HOST" > "$NEW"
  cmp -s <(grep -v '^\s*$' "$CURRENT") "$NEW" && fail "$HOST wasn't connected."
  [ -s "$NEW" ] || echo "# no sites" > "$NEW"
fi

say "Saving to Secret Manager ($SECRET) ..."
if gcloud secrets describe "$SECRET" >/dev/null 2>&1; then
  gcloud secrets versions add "$SECRET" --data-file="$NEW" >/dev/null
else
  gcloud secrets create "$SECRET" --data-file="$NEW" >/dev/null
fi
gcloud secrets add-iam-policy-binding "$SECRET" --member="$SA" --role=roles/secretmanager.secretAccessor >/dev/null
echo "OK"

say "Giving the SEO server the new list (about a minute) ..."
gcloud run services update "$SERVICE" --region "$REGION" --update-secrets "WP_SITES=${SECRET}:latest" --quiet >/dev/null \
  || fail "Couldn't update $SERVICE. Has it been created yet (bash seo.sh)?"
if [ "$ACTION" = "add" ]; then
  say "DONE. $HOST is connected. In Claude, try: \"List my WordPress sites\" in Zyppia SEO."
else
  say "DONE. $HOST is no longer connected. You can also delete its Application Password in WordPress."
fi

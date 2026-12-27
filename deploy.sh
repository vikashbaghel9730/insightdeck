#!/usr/bin/env sh
# Deploys the latest pushed commit to Render.com and waits until it is live.
# Usage: RENDER_API_KEY=... RENDER_SERVICE_ID=srv-... sh deploy.sh
set -eu
cd "$(dirname "$0")"
API=https://api.render.com/v1

fail() {
    echo "Error: $*" >&2
    exit 1
}

if [ -z "${RENDER_API_KEY:-}" ] || [ -z "${RENDER_SERVICE_ID:-}" ]; then
    cat >&2 <<'EOF'
Set RENDER_API_KEY and RENDER_SERVICE_ID first.

First time only:
  1. Push this folder to a GitHub, GitLab or Bitbucket repository.
  2. At https://dashboard.render.com choose New > Blueprint and connect that repository.
     Render reads render.yaml and asks for the Supabase and Razorpay keys (see README.md).
     This creates the service and does the first deploy.
  3. RENDER_SERVICE_ID is the srv-... part of the service page's address.
     Create RENDER_API_KEY under Account Settings > API Keys. Keep it secret.

Each time after that: commit, push, then
  RENDER_API_KEY=... RENDER_SERVICE_ID=srv-... sh deploy.sh
EOF
    exit 1
fi

command -v git >/dev/null || fail "git is not installed."
command -v curl >/dev/null || fail "curl is not installed."

# Render builds from the online repository, so everything must be committed and pushed.
git rev-parse --git-dir >/dev/null 2>&1 || fail "this folder is not a git repository."
[ -z "$(git ls-files .env data insightdeck.db)" ] ||
    fail "secrets or stored data are in git. Run: git rm -r --cached --ignore-unmatch .env data insightdeck.db"
[ -z "$(git status --porcelain)" ] || fail "there are uncommitted changes. Commit and push them first."
git rev-parse '@{u}' >/dev/null 2>&1 || fail "this branch is not pushed yet. Run: git push -u origin HEAD"
git fetch --quiet
commit=$(git rev-parse HEAD)
[ "$commit" = "$(git rev-parse '@{u}')" ] || fail "this branch differs from the online one. Pull or push first."

# Prints the reply, then the status code on its own line.
# The key goes in through stdin, so it does not show up in the computer's process list.
call() {
    printf 'header = "Authorization: Bearer %s"\n' "$RENDER_API_KEY" |
        curl -sS --max-time 30 -K - -H 'Accept: application/json' -w '\n%{http_code}\n' "$@"
}

deploys="$API/services/$RENDER_SERVICE_ID/deploys"
echo "Deploying commit $commit"
reply=$(call -X POST -H 'Content-Type: application/json' -d "{\"commitId\":\"$commit\"}" "$deploys") ||
    fail "could not reach Render."
code=$(printf '%s\n' "$reply" | tail -n 1)
case $code in
    201) ;;
    202) echo "Render has queued this deploy behind another one. Follow it in the dashboard."; exit 0 ;;
    401 | 403) fail "Render refused the API key ($code)." ;;
    404) fail "Render does not know the service $RENDER_SERVICE_ID." ;;
    *) fail "Render replied $code: $(printf '%s\n' "$reply" | sed '$d')" ;;
esac
id=$(printf '%s\n' "$reply" | grep -o '"id": *"dep-[^"]*"' | head -n 1 | cut -d '"' -f 4)
[ -n "$id" ] || fail "Render's reply had no deploy ID. Check the dashboard."

# Check every 10 seconds for up to 20 minutes.
tries=0
last=
while [ "$tries" -lt 120 ]; do
    tries=$((tries + 1))
    sleep 10
    reply=$(call "$deploys/$id") || continue  # a short network problem is not a failed deploy
    status=$(printf '%s\n' "$reply" | grep -o '"status": *"[a-z_]*"' | head -n 1 | cut -d '"' -f 4)
    [ "$status" = "$last" ] || echo "Status: ${status:-unknown}"
    last=$status
    case $status in
        live) echo "Done. The new version is live."; exit 0 ;;
        *_failed | canceled) fail "the deploy ended as $status. Read the logs in the Render dashboard." ;;
        deactivated) fail "a newer deploy replaced this one." ;;
    esac
done
fail "not live after 20 minutes. Check the Render dashboard."

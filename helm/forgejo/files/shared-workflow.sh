#!/bin/sh
# Creates or updates the shared build workflow in Forgejo from this chart's copy.
set -eu
api="$FORGEJO_URL/api/v1"
path=.forgejo/workflows/build.yml

call() { curl -sf -u "$ADMIN_USER:$ADMIN_PASSWORD" -H 'Content-Type: application/json' "$@"; }

until call "$api/version" >/dev/null; do echo "waiting for forgejo"; sleep 5; done

if call "$api/orgs/$ORG" >/dev/null; then
  team=$(call "$api/orgs/$ORG/teams" | grep -o '"id":[0-9]*,"name":"Owners"' | head -n 1 | cut -d: -f2 | cut -d, -f1)
  owners=$(call "$api/teams/$team/members?limit=50" | grep -o '"login":"[^"]*"' | cut -d'"' -f4)
  if [ "$owners" != "$ADMIN_USER" ]; then
    echo "$ORG is owned by someone other than $ADMIN_USER alone (owners: $owners); remove them or rename the org before builds can use it"
    exit 1
  fi
else
  call -X POST "$api/orgs" -d "{\"username\":\"$ORG\",\"visibility\":\"public\"}" >/dev/null
fi
call "$api/repos/$ORG/$REPO" >/dev/null ||
  call -X POST "$api/orgs/$ORG/repos" -d "{\"name\":\"$REPO\",\"private\":false,\"auto_init\":true,\"default_branch\":\"main\"}" >/dev/null

content=$(base64 -w0 < /workflow/build.yml)
current=$(call "$api/repos/$ORG/$REPO/contents/$path" || true)
sha=$(echo "$current" | sed -n 's/.*"sha":"\([^"]*\)".*/\1/p')
existing=$(echo "$current" | sed -n 's/.*"content":"\([^"]*\)".*/\1/p')

if [ -z "$sha" ]; then
  call -X POST "$api/repos/$ORG/$REPO/contents/$path" -d "{\"message\":\"add shared build workflow\",\"content\":\"$content\"}" >/dev/null
  echo "created $ORG/$REPO/$path"
elif [ "$existing" != "$content" ]; then
  call -X PUT "$api/repos/$ORG/$REPO/contents/$path" -d "{\"message\":\"update shared build workflow\",\"content\":\"$content\",\"sha\":\"$sha\"}" >/dev/null
  echo "updated $ORG/$REPO/$path"
else
  echo "$ORG/$REPO/$path is current"
fi

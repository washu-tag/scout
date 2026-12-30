#!/bin/sh
# Forgejo job tokens cannot push images, so every user gets a package-only
# token as their REGISTRY_TOKEN Actions secret. Tokens are made fresh when this
# starts and kept here; a secret a user deletes is written again, and a token a
# user deletes is made again.
set -u
api="$FORGEJO_URL/api/v1"
name=scout-build
tokens=$(mktemp -d)

call() { curl -sf -u "$ADMIN_USER:$ADMIN_PASSWORD" -H 'Content-Type: application/json' "$@"; }

# 0: the user has the token, 1: they don't, 2: Forgejo couldn't be asked.
has_token() {
  token_page=1
  while list=$(call "$api/users/$1/tokens?limit=50&page=$token_page"); do
    case $list in
      *"\"name\":\"$name\""*) return 0 ;;
      "[]" | "") return 1 ;;
    esac
    token_page=$((token_page + 1))
  done
  return 2
}

provision() {
  user=$1
  if [ -s "$tokens/$user" ]; then
    has_token "$user"
    [ $? -ne 1 ] || rm -f "$tokens/$user"
  fi
  if [ ! -s "$tokens/$user" ]; then
    call -X DELETE "$api/users/$user/tokens/$name" >/dev/null 2>&1
    token=$(call -X POST "$api/users/$user/tokens" -d "{\"name\":\"$name\",\"scopes\":[\"write:package\"]}" | sed -n 's/.*"sha1":"\([^"]*\)".*/\1/p')
    [ -n "$token" ] || { echo "creating token for $user failed"; return; }
    printf '%s' "$token" > "$tokens/$user"
    echo "created token for $user"
  fi
  call -X PUT "$api/user/actions/secrets/REGISTRY_TOKEN?sudo=$user" -d "{\"data\":\"$(cat "$tokens/$user")\"}" >/dev/null ||
    echo "saving secret for $user failed"
}

while :; do
  page=1
  while users=$(call "$api/admin/users?limit=50&page=$page" | grep -o '"login":"[^"]*"' | cut -d'"' -f4) && [ -n "$users" ]; do
    for user in $users; do
      [ "$user" = "$ADMIN_USER" ] || provision "$user"
    done
    page=$((page + 1))
  done
  sleep "$INTERVAL_SECONDS"
done

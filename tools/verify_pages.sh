#!/usr/bin/env bash
# After a gh-pages push: wait until the live feed matches what was pushed.
# GitHub Pages deploys sometimes fail on GitHub's side (e.g. an action download
# timeout); then push the same content again as a new commit, up to 2 times.
# Usage: tools/verify_pages.sh SITE_DIR REMOTE_URL
set -uo pipefail
site=$1; remote=$2
base=${POTD_PUBLIC_BASE_URL:?}
want=$(sha256sum "$site/feed.xml" | cut -c1-64)
for attempt in 1 2 3; do
  for i in $(seq 1 20); do
    sleep 30
    got=$(curl -fsS -m 30 "$base/feed.xml?nocache=$RANDOM$i" 2>/dev/null | sha256sum | cut -c1-64)
    if [ "$got" = "$want" ]; then echo "Live feed is up to date."; exit 0; fi
  done
  [ "$attempt" = 3 ] && break
  echo "Live feed still stale after 10 minutes; pushing again (attempt $((attempt + 1)))."
  (cd "$site" && git -c user.name=potd-bot -c user.email=potd-bot@users.noreply.github.com \
     commit -q --amend --no-edit --date=now && git push -qf "$remote" gh-pages)
done
echo "::error::The live feed did not update after 3 deploys."
exit 1

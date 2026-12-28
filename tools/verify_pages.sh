#!/usr/bin/env bash
# After a gh-pages push: wait until the live feed matches what was pushed.
# GitHub's Pages deploy sometimes fails on its side (e.g. an action download
# timeout) and big sites can take over 10 minutes. A failed deploy is re-run,
# up to 2 times; a push that never started a deploy is pushed again.
# Usage: tools/verify_pages.sh SITE_DIR REMOTE_URL   (needs gh, or GH_TOKEN in Actions)
set -uo pipefail
site=$1; remote=$2
base=${POTD_PUBLIC_BASE_URL:?}
repo=$(echo "$remote" | sed -E 's#.*github.com[:/]##; s#\.git$##')
want=$(sha256sum "$site/feed.xml" | cut -c1-64)
sha=$(git -C "$site" rev-parse HEAD)
retries=0
for i in $(seq 1 90); do   # up to 45 minutes
  sleep 30
  got=$(curl -fsS -m 30 "$base/feed.xml?nocache=$RANDOM$i" 2>/dev/null | sha256sum | cut -c1-64)
  if [ "$got" = "$want" ]; then echo "Live feed is up to date."; exit 0; fi
  run=$(gh api "repos/$repo/actions/runs?head_sha=$sha&per_page=1" \
        --jq '.workflow_runs[0] | "\(.id) \(.status) \(.conclusion)"' 2>/dev/null)
  set -- $run
  if [ -z "$run" ] || [ "$run" = "null null null" ]; then
    if [ "$i" -eq 10 ]; then
      echo "No Pages deploy started; pushing again."
      (cd "$site" && git -c user.name=potd-bot -c user.email=potd-bot@users.noreply.github.com \
         commit -q --amend --no-edit --date=now && git push -qf "$remote" gh-pages)
      sha=$(git -C "$site" rev-parse HEAD)
    fi
  elif [ "${2:-}" = "completed" ] && [ "${3:-}" != "success" ]; then
    [ "$retries" -ge 2 ] && break
    retries=$((retries + 1))
    echo "Pages deploy ended '${3:-}'; re-running it (retry $retries)."
    gh api -X POST "repos/$repo/actions/runs/$1/rerun-failed-jobs" >/dev/null 2>&1 \
      || gh api -X POST "repos/$repo/actions/runs/$1/rerun" >/dev/null 2>&1
  fi
done
echo "::error::The live feed did not update; check the Pages deploy."
exit 1

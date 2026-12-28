#!/usr/bin/env bash
# Make episodes for your own papers from any machine with git push access,
# without committing the PDFs: tools/add_papers.sh paper1.pdf 10.1016/... https://...
set -euo pipefail
cd "$(dirname "$0")/.."
remote=$(git remote get-url origin)
slug=$(echo "$remote" | sed -E 's#.*github.com[:/]##; s#\.git$##')
owner=${slug%%/*}; repo=${slug#*/}
git pull -q --rebase
rm -rf site && git clone -q --depth 1 --branch gh-pages "$remote" site || mkdir -p site
rm -rf site/.git
export POTD_PUBLIC_BASE_URL=${POTD_PUBLIC_BASE_URL:-https://$owner.github.io/$repo}
export POTD_TTS=${POTD_TTS:-kokoro}
if [ "${1:-}" = "--backfill" ]; then python3 potd_podcast.py run --backfill "$2"; else python3 potd_podcast.py add "$@"; fi
if [ -n "${PRIVATE_FEED_DIR:-}" ]; then python3 tools/send_private.py "$PRIVATE_FEED_DIR"; fi
(
  cd site && touch .nojekyll && git init -q -b gh-pages
  git add -A && git -c user.name=potd-bot -c user.email=potd-bot@users.noreply.github.com commit -qm "Episodes $(date -u +%F)"
  git push -qf "$remote" gh-pages
)
tools/verify_pages.sh site "$remote" || true
git add state
git diff --cached --quiet || git -c user.name=potd-bot -c user.email=potd-bot@users.noreply.github.com commit -qm "Add papers $(date -u +%F)"
git push -q
rm -rf site

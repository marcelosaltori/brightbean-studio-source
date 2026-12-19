#!/usr/bin/env bash
# Publish the exact files of a commit to the public source repository, without
# the private history. Run it for every commit that goes to production, before
# the deployment: the screens link to that repository (AGPL-3.0 section 13).
#
# Usage: deploy/horse/publish-source.sh <commit> <public repository URL>
set -euo pipefail

SHA=$(git rev-parse --verify "$1^{commit}")
URL=$2
# One regular expression per line, kept out of the repository.
TERMS="$(git rev-parse --git-dir)/info/private-terms"
[ -s "$TERMS" ] || { echo "missing $TERMS" >&2; exit 1; }

if git grep -nIiE -f "$TERMS" "$SHA" -- >&2; then
  echo "private terms found; nothing was published" >&2
  exit 1
fi
WORK=$(mktemp -d)
trap 'rm -rf "${WORK:?}"' EXIT
git archive "$SHA" | tar -x -C "$WORK"
gitleaks dir "$WORK" --no-banner --redact -c "$WORK/.gitleaks.toml"

PARENT=$(git ls-remote "$URL" refs/heads/main | cut -f1)
[ -z "$PARENT" ] || git fetch -q "$URL" "$PARENT"
NAME=$(git config source.name) EMAIL=$(git config source.email)
COMMIT=$(GIT_AUTHOR_NAME=$NAME GIT_AUTHOR_EMAIL=$EMAIL GIT_COMMITTER_NAME=$NAME GIT_COMMITTER_EMAIL=$EMAIL \
  git commit-tree "$SHA^{tree}" ${PARENT:+-p "$PARENT"} -m "Source of the running version (${SHA:0:12})")
git push -q "$URL" "$COMMIT:refs/heads/main"
echo "published $COMMIT"

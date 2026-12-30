#!/usr/bin/env bash
# Pull the latest code and rebuild, but make you read any change that could reach beyond the
# locked-down container.
#
#   tools/deploy.sh          on forge: shows such changes and asks before deploying them
#   tools/deploy.sh --auto   for the iPhone shortcut: deploys only changes that are safe to take
#                            unseen, and refuses the rest
#
# Safe to take unseen: files that run inside the container (app/, forge/*.py, forge/schema.sql) or
# never run (tests/, docs/, ios/, experiments/, *.md, LICENSE). Everything else is shown first:
# compose.yaml and any compose override file (they decide what the container may touch on forge),
# the Dockerfile, tools/ (scripts you run with sudo), forge/vendor.py and forge/buildinfo.py (they
# run while the image builds), and anything new. Paths are compared NUL-separated and without
# rename detection, so renames, spaces and unusual characters can't slip a file past the list.
# This script is checked before it pulls, so a change to it is itself one you're asked about.
set -euo pipefail
cd "$(dirname "$0")/.."

AUTO=0
[ "${1:-}" = "--auto" ] && AUTO=1
BRANCH=main
SAFE='^(app/.+|forge/[A-Za-z0-9_]+\.py|forge/schema\.sql|tests/.+|docs/.+|ios/.+|experiments/.+|[A-Za-z0-9_.-]+\.md|LICENSE)$'
UNSAFE='^forge/(vendor|buildinfo)\.py$'

git fetch -q origin "$BRANCH"
if [ "$(git rev-parse HEAD)" = "$(git rev-parse "origin/$BRANCH")" ]; then
  echo "Already up to date ($(git rev-parse --short HEAD))."
  exit 0
fi
if ! git merge-base --is-ancestor HEAD "origin/$BRANCH"; then
  echo "Forge's copy has commits GitHub doesn't; not deploying. Look with: git status" >&2
  exit 1
fi
grep -q '^TL_ALLOWED_USERS=.' .env 2>/dev/null || echo "Note: TL_ALLOWED_USERS isn't set in .env, so anyone on your tailnet can use the app."

echo "Incoming:"
git log --oneline "HEAD..origin/$BRANCH" | sed 's/^/  /'
risky=()
while IFS= read -r -d '' path; do
  if [[ ! "$path" =~ $SAFE ]] || [[ "$path" =~ $UNSAFE ]]; then risky+=("$path"); fi
done < <(git -c core.quotePath=false diff --no-renames --name-only -z HEAD "origin/$BRANCH")

if [ "${#risky[@]}" -gt 0 ]; then
  echo
  echo "These could reach beyond the app's container:"
  printf '  %q\n' "${risky[@]}"
  if [ "$AUTO" = 1 ] || [ ! -t 0 ]; then
    echo
    echo "Not deploying from the shortcut. On forge, run: ~/training-log/tools/deploy.sh" >&2
    exit 3
  fi
  echo
  git --no-pager -c core.quotePath=false diff --no-renames --stat HEAD "origin/$BRANCH" -- "${risky[@]}"
  git --no-pager -c core.quotePath=false diff --no-renames HEAD "origin/$BRANCH" -- "${risky[@]}"
  echo
  read -r -p "Deploy these? Type yes: " answer
  [ "$answer" = "yes" ] || { echo "Not deployed."; exit 1; }
fi

git merge -q --ff-only "origin/$BRANCH"
# the full build output at the terminal; the shortcut's screen only needs the end
if [ "$AUTO" = 1 ] || [ ! -t 1 ]; then
  docker compose up -d --build 2>&1 | tail -15
else
  docker compose up -d --build
fi
echo "Deployed $(git rev-parse --short HEAD). Close and reopen the app."

#!/bin/bash
# Checks every channel and publishes status.json on the `results` branch.
# The branch holds a single commit, so old results don't pile up.
# Arguments are passed on to check.py.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# The last results tell how long a channel has been down.
if git ls-remote --exit-code --heads origin results > /dev/null; then
  git fetch --quiet --depth 1 origin results
  git show FETCH_HEAD:status.json > "$work/status.json"
fi

python3 check.py --out "$work/status.json" "$@"

blob=$(git hash-object -w "$work/status.json")
tree=$(printf '100644 blob %s\tstatus.json\n' "$blob" | git mktree)
commit=$(git commit-tree "$tree" -m "Results of $(date -u +'%Y-%m-%d %H:%M') UTC")
git push --quiet --force origin "$commit:refs/heads/results"
echo "Published."

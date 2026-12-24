#!/bin/bash
# Collects the programme guide and publishes guide.json on the `guide` branch.
# The branch holds a single commit, so old guides don't pile up.
# Arguments are passed on to guide.py.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# The last guide fills in for a source that can't be reached this time.
if git ls-remote --exit-code --heads origin guide > /dev/null; then
  git fetch --quiet --depth 1 origin guide
  git show FETCH_HEAD:guide.json > "$work/guide.json"
fi

python3 guide.py --out "$work/guide.json" "$@"

blob=$(git hash-object -w "$work/guide.json")
tree=$(printf '100644 blob %s\tguide.json\n' "$blob" | git mktree)
commit=$(git commit-tree "$tree" -m "Guide of $(date -u +'%Y-%m-%d %H:%M') UTC")
git push --quiet --force origin "$commit:refs/heads/guide"
echo "Published."

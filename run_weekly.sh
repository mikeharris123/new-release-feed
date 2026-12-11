#!/bin/zsh
# Rebuild the feed, then publish docs/ to GitHub Pages if a remote is set up.
set -eu
cd "${0:A:h}"
mkdir -p logs
log="logs/$(date +%Y-%m-%d).log"
/usr/bin/env python3 -I -u new_release_feed.py >"$log" 2>&1

if git remote get-url origin >/dev/null 2>&1; then
  git add docs
  if ! git diff --cached --quiet; then
    git commit -q -m "Feed for week ending $(date +%Y-%m-%d)"
    git push -q origin HEAD >>"$log" 2>&1
  fi
fi

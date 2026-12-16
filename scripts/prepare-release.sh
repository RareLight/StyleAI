#!/usr/bin/env bash
set -euo pipefail
if [[ "$(git rev-parse origin/main)" != "$GITHUB_SHA" ]]; then
  echo "::error::main changed while waiting. Start a new preparation run."
  exit 1
fi
open=$(gh pr list --base main --state open --json headRefName,url,isCrossRepository --jq '.[] | select(.isCrossRepository == false) | select(.headRefName | startswith("codex/release-v")) | .url')
if [[ -n "$open" ]]; then
  echo "::error::Finish or close the open release PR first. $open"
  exit 1
fi
tag=$(uv run --no-project --python '>=3.12' scripts/validate_release_version.py --prepare "$BUMP" --channel "$CHANNEL" --custom="$CUSTOM")
branch="codex/release-$tag"
existing=$(gh api --paginate "repos/$GITHUB_REPOSITORY/releases?per_page=100" --jq ".[] | select(.tag_name == \"$tag\") | .html_url")
if [[ -n "$existing" ]]; then
  echo "::error::Release already exists. $existing"
  exit 1
fi
link="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/compare/main...$branch?expand=1"
if git show-ref --verify --quiet "refs/remotes/origin/$branch"; then
  echo "Branch already exists. [Review the existing changes]($link)." >> "$GITHUB_STEP_SUMMARY"
  exit 1
fi
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
git switch -c "$branch"
git add plugin/StyleAI.lrdevplugin/Info.lua server/src/version_info.py server/pyproject.toml server/uv.lock
git commit -m "Prepare StyleAI $tag"
git push origin "HEAD:refs/heads/$branch"
if result=$(gh pr create --base main --head "$branch" --title "Prepare StyleAI $tag" \
    --body "Check the version files and wait for CI. Merging tags this commit on main and starts both builds. Publication remains manual." 2>&1); then
  echo "[Review the $tag pull request]($result). Approve pending checks if prompted, then merge to start packaging." >> "$GITHUB_STEP_SUMMARY"
else
  echo "[Open the $tag pull request]($link). Click **Create pull request**, wait for checks, then merge to start packaging." >> "$GITHUB_STEP_SUMMARY"
  echo "$result"
  [[ "$result" == *"not permitted to create or approve pull requests"* ]] || exit 1
  echo "::notice::Automatic PR creation is disabled. Use the link in the run summary."
fi

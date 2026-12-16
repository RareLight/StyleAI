#!/usr/bin/env bash
# Called only after the workflow has matched the tag to the checked-in versions.
set -euo pipefail
mode=$1
tag=$2
[[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]] || exit 1
state=$(gh api --paginate "repos/$GITHUB_REPOSITORY/releases?per_page=100" \
  --jq ".[] | select(.tag_name == \"$tag\") | .draft")
if [[ -n "$state" && "$state" != true ]]; then
  echo "::error::$tag is already published or ambiguous. Refusing to change it."
  exit 1
fi

if [[ "$mode" == tag ]]; then
  if git show-ref --verify --quiet "refs/tags/$tag"; then
    if [[ "$(git rev-parse "refs/tags/$tag^{commit}")" != "$GITHUB_SHA" ]]; then
      echo "::error::$tag points to a different commit. Never move an existing tag."
      exit 1
    fi
  elif [[ "$GITHUB_EVENT_NAME" == pull_request && -z "$state" ]]; then
    git push origin "HEAD:refs/tags/$tag"
  else
    echo "::error::Missing expected tag $tag"
    exit 1
  fi
  exit 0
fi

[[ "$mode" == draft ]] || exit 1
# Re-check the remote after long builds, including annotated tags.
git fetch --no-tags origin "refs/tags/$tag"
if [[ "$(git rev-parse 'FETCH_HEAD^{commit}')" != "$GITHUB_SHA" ]]; then
  echo "::error::The remote tag no longer matches the build."
  exit 1
fi
cd release
assets=()
for platform in macos-arm64 windows-x64; do
  archive="StyleAI-$platform-$tag.zip"
  # Windows writes CRLF. Compare the complete line, including the expected name.
  if [[ ! -s "$archive" || ! -s "$archive.sha256" ]]; then
    echo "::error::Missing $archive or its checksum"
    exit 1
  fi
  expected=$(tr -d '\r' < "$archive.sha256")
  actual=$(sha256sum "$archive")
  if [[ "$expected" != "$actual" ]]; then
    echo "::error::Checksum mismatch for $archive"
    exit 1
  fi
  assets+=("$archive" "$archive.sha256")
done

if [[ "$state" == true ]]; then
  # A previous attempt may have created a draft and uploaded only some files.
  gh release upload "$tag" "${assets[@]}" --clobber
else
  flags=(--verify-tag --draft --generate-notes)
  if [[ "$tag" == *-* ]]; then flags+=(--prerelease); fi
  gh release create "$tag" "${flags[@]}" \
    --title "StyleAI $tag" \
    --notes 'Extract the complete archive and follow INSTALL.md inside. Builds are unsigned. macOS builds are not notarized.' \
    "${assets[@]}"
fi
echo "[$tag is ready for review]($GITHUB_SERVER_URL/$GITHUB_REPOSITORY/releases). Check both downloads and the notes, then publish manually." >> "$GITHUB_STEP_SUMMARY"

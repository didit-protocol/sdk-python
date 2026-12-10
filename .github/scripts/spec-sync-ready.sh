#!/usr/bin/env bash
# Marks the spec sync pull request ready for review after a sync whose checks passed.
#
#   spec-sync-ready.sh <pull request number>      (reads GITHUB_REPOSITORY)
#
# A sync that fails a check opens its pull request as a draft, and create-pull-request applies
# `draft` only when it creates the pull request, so a later green sync leaves the draft in place
# and bot-pull-request.sh holds it for a person indefinitely. This clears that draft.
#
# A draft that a person made is kept: the sync never converts an existing pull request to a
# draft, so any convert_to_draft event in the pull request's timeline was a maintainer's hold.
# A failed lookup fails the step, so the run never reports success while the draft remains.
set -euo pipefail

number="${1:?usage: spec-sync-ready.sh <pull request number>}"
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"

is_draft="$(gh pr view "$number" --repo "$repo" --json isDraft --jq .isDraft)"
case "$is_draft" in
  false)
    echo "#${number} is not a draft."
    exit 0
    ;;
  true) ;;
  *)
    echo "::error::#${number}: unexpected draft state '${is_draft}'."
    exit 1
    ;;
esac

# Every page, and the events themselves: the timeline's count ignores a type filter.
conversions="$(gh api --paginate "repos/${repo}/issues/${number}/timeline" \
  --jq '.[] | select(.event == "convert_to_draft") | "\(.actor.login) at \(.created_at)"')"
if [ -n "$conversions" ]; then
  echo "#${number} was converted to a draft by a person (${conversions//$'\n'/, }); left a draft."
  exit 0
fi

gh pr ready "$number" --repo "$repo"
echo "#${number} was a draft from a failed sync; marked ready for review."

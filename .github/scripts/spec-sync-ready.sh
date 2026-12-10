#!/usr/bin/env bash
# Marks the spec sync pull request ready for review after a sync whose checks passed.
#
#   spec-sync-ready.sh <pull request number>      (reads GITHUB_REPOSITORY)
#
# A sync that fails a check opens its pull request as a draft, and create-pull-request applies
# `draft` only when it creates the pull request, so a later green sync leaves the draft in place
# and bot-pull-request.sh holds it for a person indefinitely. This clears that draft, and only
# that draft:
#
# - converted to a draft: the actor of the latest conversion decides. The sync never converts,
#   so in practice that is a maintainer's hold, and the draft is kept.
# - never converted: it was a draft from the start, and its author decides. A pull request a
#   maintainer opened as a draft is kept.
#
# Only this repository's automation counts (the same logins as is_bot in bot-pull-request.sh).
# A failed or unexpected lookup fails the step and leaves the pull request as it is.
set -euo pipefail

number="${1:?usage: spec-sync-ready.sh <pull request number>}"
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"

is_bot() {
  case "$1" in
    github-actions | 'github-actions[bot]' | app/github-actions) return 0 ;;
    *) return 1 ;;
  esac
}

state="$(gh pr view "$number" --repo "$repo" --json isDraft,author --jq '"\(.isDraft) \(.author.login)"')"
is_draft="${state%% *}"
author="${state#* }"
case "$is_draft" in
  false)
    echo "#${number} is not a draft."
    exit 0
    ;;
  true) ;;
  *)
    echo "::error::#${number}: unexpected draft state '${state}'."
    exit 1
    ;;
esac

# Every page, and the events themselves: the timeline's count ignores a type filter. gh prints
# one JSON array per page; jq -s joins them, and fails the step on anything that is not JSON.
timeline="$(gh api --paginate "repos/${repo}/issues/${number}/timeline?per_page=100")"
conversions="$(jq -rs '[.[][] | select(.event == "convert_to_draft")] | length' <<< "$timeline")"
if [ "$conversions" -gt 0 ]; then
  decider="$(jq -rs '[.[][] | select(.event == "convert_to_draft")] | last | .actor.login // ""' <<< "$timeline")"
  how="converted to a draft by ${decider:-an unknown actor} (latest of ${conversions} conversions)"
else
  decider="$author"
  how="opened as a draft by ${decider}"
fi

if ! is_bot "$decider"; then
  echo "#${number} was ${how}; left a draft."
  exit 0
fi

gh pr ready "$number" --repo "$repo"
echo "#${number} was ${how}, a failed sync; marked ready for review."

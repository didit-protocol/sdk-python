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
# - never converted: trust the workflow's creation marker or a recognized automation author.
# A failed or unexpected lookup fails the step and leaves the pull request as it is.
set -euo pipefail

number="${1:?usage: spec-sync-ready.sh <pull request number>}"
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"

source "$(dirname "${BASH_SOURCE[0]}")/spec-sync-history.sh"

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

history="$(sync_draft_history "$repo" "$number")"
if jq -e '.conversion != null' <<< "$history" > /dev/null; then
  actor="$(jq -r '.conversion.actor.login // ""' <<< "$history")"
  if ! is_bot "$actor"; then
    echo "#${number} was converted to a draft by ${actor:-an unknown actor}; left a draft."
    exit 0
  fi
elif ! is_bot "$author" && ! jq -e '.marked' <<< "$history" > /dev/null; then
  echo "#${number} has no record of a sync-created draft; left a draft."
  exit 0
fi

gh pr ready "$number" --repo "$repo"
echo "#${number} marked ready after its sync checks passed."

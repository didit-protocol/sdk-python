# Sourced by the spec sync and bot pull request scripts (both set pipefail).
is_bot() {
  case "$1" in
    github-actions | 'github-actions[bot]' | app/github-actions) return 0 ;;
    *) return 1 ;;
  esac
}

# Read all pages before using either the creation marker or the most recent conversion.
sync_draft_history() {
  local pages
  pages="$(gh api --paginate "repos/${1}/issues/${2}/timeline?per_page=100")" || return 1
  jq -ces '
    if length == 0 or any(.[]; type != "array") then error("expected timeline pages") else add end
    | {
        marked: any(.[]; .event == "labeled" and .actor.login == "github-actions[bot]"
                    and .label.name == "spec-sync-created-draft"),
        conversion: (map(select(.event == "convert_to_draft")) | last)
      }' <<< "$pages" || return 1
}

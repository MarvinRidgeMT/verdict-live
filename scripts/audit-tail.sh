#!/usr/bin/env bash
# make audit-tail [N=20]: pretty-print the last N API audit entries.
#   scripts/audit-tail.sh [N] [--user SUBSTRING]
set -euo pipefail
source "$(dirname "$0")/lib.sh"

n=20; user=""
while [[ $# -gt 0 ]]; do
  case $1 in
    --user) user=$2; shift ;;
    *) n=$1 ;;
  esac
  shift
done
[[ -f "$AUDIT_LOG" ]] || die "no audit log at $AUDIT_LOG (is the cluster up?)"

tail -n 20000 "$AUDIT_LOG" | jq -r --arg u "$user" '
  select($u == "" or (.user.username | contains($u)))
  | [ .stageTimestamp[0:19],
      .user.username,
      .verb,
      ((.objectRef.resource // "-") + (if .objectRef.subresource then "/" + .objectRef.subresource else "" end)),
      ((.objectRef.namespace // "-") + "/" + (.objectRef.name // "-")),
      (.responseStatus.code | tostring) ] | @tsv' \
  | tail -n "$n" | { printf 'TIME\tUSER\tVERB\tRESOURCE\tNAMESPACE/NAME\tCODE\n'; cat; } | column -t -s $'\t'

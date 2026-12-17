#!/usr/bin/env bash
set -euo pipefail

current=$1
label="master-down"
today=$(date -u +%Y-%m-%d)
recent=$(date -u -d "7 days ago" +%Y-%m-%d)

transitions() {
	jq -r --arg recent "$recent" '
		def down: . == "no-response" or . == "no-dns";
		[.games[] | .name as $g | .masters[] | {socket: (if .port then "\(.host):\(.port)" else .host end), status, failed: (.failed_checks // 0), last_seen, game: $g}]
		| group_by(.socket)[]
		| {socket: .[0].socket, online: any(.[]; .status == "online"), status: (map(.status) | first), failed: (map(.failed) | min), last_seen: (map(.last_seen // "") | max), games: (map(.game) | unique | join(", "))}
		| select((.online | not) and (.status | down) and .failed >= 3 and .last_seen >= $recent)
		| [.socket, .status, .last_seen, .games] | @tsv
	' "$current"
}

online_sockets() {
	jq -r '.games[].masters[] | select(.status == "online") | if .port then "\(.host):\(.port)" else .host end' "$current" | sort -u
}

gh label create "$label" --color B60205 --description "A master server stopped answering" --force >/dev/null

open_issues=$(gh issue list --label "$label" --state open --limit 200 --json number,title --jq '.[] | [.number, (.title | sub("^Master down: "; ""))] | @tsv')

while IFS=$'\t' read -r socket status last_seen games; do
	[ -n "$socket" ] || continue
	if grep -qxF "$socket" <(cut -f2 <<<"$open_issues"); then
		continue
	fi
	gh issue create --label "$label" --title "Master down: $socket" --body "\`$socket\` has failed three daily checks in a row, each retried from a second runner,, the latest on $today (status: \`$status\`). It last answered on $last_seen.

Games: $games

This issue closes itself when the master answers a daily check again." >/dev/null
	echo "Opened issue for $socket"
done < <(transitions)

online=$(online_sockets)
listed=$(jq -r '.games[].masters[] | if .port then "\(.host):\(.port)" else .host end' "$current" | sort -u)
while IFS=$'\t' read -r number socket; do
	[ -n "$number" ] || continue
	if grep -qxF "$socket" <<<"$online"; then
		gh issue close "$number" --comment "\`$socket\` answered the check on $today." >/dev/null
		echo "Closed issue #$number for $socket"
	elif ! grep -qxF "$socket" <<<"$listed"; then
		gh issue close "$number" --comment "\`$socket\` is retired and no longer checked." >/dev/null
		echo "Closed issue #$number for retired $socket"
	fi
done <<<"$open_issues"

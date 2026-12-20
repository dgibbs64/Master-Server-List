#!/usr/bin/env bash
set -euo pipefail

servers="${1:-servers.json}"
dir="${2:?address directory from check.sh}"
out="${3:-browser}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

exclude="$(jq -Rn '[inputs | select(length > 0)]' "${BROWSER_EXCLUDE:-$(dirname "$0")/browser-exclude.txt}")"
index="$(jq -Rn '[inputs | split("\t") | {key: .[0], value: .[1]}] | from_entries' "${dir}/index.tsv")"

while IFS=$'\t' read -r game file; do
	[[ -s "${file}" ]] || continue
	info="${file%.txt}.info"
	{
		[[ -s "${info}" ]] && awk -F '\t' -v g="${game}" 'NF { print g "\t" $1 "\t" $2 "\t" $3 "\t" $4 "\t" $5 }' "${info}"
		awk -v g="${game}" 'NF { print g "\t" $1 "\t\t\t\t" }' "${file}"
	} >>"${work}/rows.tsv"
done < <(jq -r --argjson index "${index}" --argjson exclude "${exclude}" '
	.games[] | .name as $g | .masters[]
	| select(.status == "online")
	| select(.host as $h | $exclude | index($h) | not)
	| $index[[.host, .probe] | tojson] as $file
	| select($file != null)
	| [$g, $file] | @tsv
' "${servers}")

rm -rf "${out}.tmp"
mkdir -p "${out}.tmp" "${work}/games"
touch "${work}/rows.tsv"
awk -F '\t' -v d="${work}/games" '
	{
		k = $1 SUBSEP $2
		if (!(k in seen)) { seen[k] = 1; order[++n] = k; game[k] = $1; addr[k] = $2 }
		if (name[k] == "" && $3 != "") name[k] = $3
		if (max[k] == "" && $4 ~ /^[0-9]+$/) max[k] = $4
		if (port[k] == "" && $5 ~ /^[0-9]+$/) port[k] = $5
		if (ver[k] == "" && $6 != "") ver[k] = $6
	}
	END {
		for (i = 1; i <= n; i++) {
			k = order[i]
			if (!(game[k] in file)) { file[game[k]] = d "/" (++files) ".tsv"; print game[k] > (d "/" files ".name") }
			a = addr[k]
			if (port[k] != "") sub(/:[0-9]+$/, ":" port[k], a)
			print a "\t" name[k] "\t" max[k] "\t" ver[k] > file[game[k]]
		}
	}
' "${work}/rows.tsv"

checked="$(jq -r '.checked // empty' "${servers}")"
for list in "${work}"/games/*.tsv; do
	[[ -e "${list}" ]] || continue
	name="$(cat "${list%.tsv}.name")"
	jq -Rnc --arg name "${name}" --arg checked "${checked}" '
		[inputs | split("\t") | [.[0], (if .[1] == "" then null else .[1] end), (if .[2] == "" then null else (.[2] | tonumber) end)] + (if (.[3] // "") == "" then [] else [.[3]] end)]
		| unique_by(.[0])
		| sort_by((.[1] == null), (.[1] // "" | ascii_downcase))
		| {name: $name, slug: ($name | ascii_downcase | gsub("[^a-z0-9 -]"; "") | gsub(" "; "-")), checked: $checked, servers: .}
	' "${list}" >"${work}/game.json"
	slug="$(jq -r '.slug' "${work}/game.json")"
	mv "${work}/game.json" "${out}.tmp/${slug}.json"
done

jq -sc --arg checked "${checked}" '
	{checked: $checked, games: (map({name, slug, servers: (.servers | length), named: ([.servers[] | select(.[1] != null)] | length)}) | sort_by(.name | ascii_downcase))}
' "${out}.tmp"/*.json >"${work}/index.json" 2>/dev/null || jq -nc --arg checked "${checked}" '{checked: $checked, games: []}' >"${work}/index.json"
mv "${work}/index.json" "${out}.tmp/index.json"
rm -rf "${out}"
mv "${out}.tmp" "${out}"

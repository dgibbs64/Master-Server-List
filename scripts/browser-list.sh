#!/usr/bin/env bash
set -euo pipefail

servers="${1:-servers.json}"
dir="${2:?address directory from check.sh}"
out="${3:-browser}"
state_in="${BROWSER_STATE_IN:-}"
state_out="${BROWSER_STATE_OUT:-}"
retain_days="${BROWSER_RETAIN_DAYS:-30}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
checked="$(jq -r '.checked // empty' "${servers}")"
today="${checked:-$(date -u +%F)}"
cutoff="$(date -u -d "${today} -${retain_days} days" +%F)"
: >"${work}/state.prev"
if [[ -s "${state_in}" ]]; then
	if gzip -t "${state_in}" 2>/dev/null; then
		gzip -dc "${state_in}" >"${work}/state.prev"
	else
		cp "${state_in}" "${work}/state.prev"
	fi
fi

index="$(jq -Rn '[inputs | split("\t") | {key: .[0], value: .[1]}] | from_entries' "${dir}/index.tsv")"

while IFS=$'\t' read -r game socket file; do
	[[ -s "${file}" ]] || continue
	info="${file%.txt}.info"
	{
		[[ -s "${info}" ]] && awk -F '\t' -v g="${game}" -v m="${socket}" 'NF { print g "\t" $1 "\t" $2 "\t" $3 "\t" $4 "\t" $5 "\t" m }' "${info}"
		awk -v g="${game}" -v m="${socket}" 'NF { print g "\t" $1 "\t\t\t\t\t" m }' "${file}"
	} >>"${work}/rows.tsv"
done < <(jq -r --argjson index "${index}" '
	.games[] | .name as $g | .masters[]
	| select(.status == "online")
	| $index[[.host, .probe] | tojson] as $file
	| select($file != null)
	| [$g, (if .port then "\(.host):\(.port)" else .host end), $file] | @tsv
' "${servers}")

rm -rf "${out}.tmp"
mkdir -p "${out}.tmp" "${work}/games"
touch "${work}/rows.tsv"
awk -F '\t' -v d="${work}/games" -v today="${today}" -v cutoff="${cutoff}" -v prev="${work}/state.prev" -v next_state="${work}/state.next" '
	BEGIN {
		while ((getline line < prev) > 0) {
			split(line, f, "\t")
			if (f[1] == "" || f[2] == "") continue
			pk = f[1] SUBSEP f[2]
			first[pk] = f[3]
			last[pk] = f[4]
		}
		printf "" > next_state
	}
	{
		k = $1 SUBSEP $2
		if (!(k in seen)) { seen[k] = 1; order[++n] = k; game[k] = $1; addr[k] = $2 }
		if (name[k] == "" && $3 != "") name[k] = $3
		if (max[k] == "" && $4 ~ /^[0-9]+$/) max[k] = $4
		if (port[k] == "" && $5 ~ /^[0-9]+$/) port[k] = $5
		if (ver[k] == "" && $6 != "") ver[k] = $6
		gm = $1 SUBSEP $7
		if (!(gm in mi)) { mi[gm] = mcount[$1]++; mlist[$1] = mlist[$1] $7 "\n" }
		if (index("," ml[k] ",", "," mi[gm] ",") == 0) ml[k] = ml[k] (ml[k] == "" ? "" : ",") mi[gm]
	}
	END {
		for (i = 1; i <= n; i++) {
			k = order[i]
			if (!(game[k] in file)) { file[game[k]] = d "/" (++files) ".tsv"; print game[k] > (d "/" files ".name"); printf "%s", mlist[game[k]] > (d "/" files ".masters") }
			a = addr[k]
			if (port[k] != "") sub(/:[0-9]+$/, ":" port[k], a)
			sk = game[k] SUBSEP a
			since = (sk in first && first[sk] != "") ? first[sk] : today
			if (!(sk in listed)) { listed[sk] = 1; print game[k] "\t" a "\t" since "\t" today > next_state }
			print a "\t" name[k] "\t" max[k] "\t" ml[k] "\t" ver[k] "\t" since > file[game[k]]
		}
		for (pk in first) {
			if (!(pk in listed) && last[pk] >= cutoff) {
				split(pk, parts, SUBSEP)
				print parts[1] "\t" parts[2] "\t" first[pk] "\t" last[pk] > next_state
			}
		}
	}
' "${work}/rows.tsv"

for list in "${work}"/games/*.tsv; do
	[[ -e "${list}" ]] || continue
	name="$(cat "${list%.tsv}.name")"
	jq -Rnc --arg name "${name}" --arg checked "${checked}" --rawfile masters "${list%.tsv}.masters" '
		[inputs | split("\t") | [.[0], (if .[1] == "" then null else .[1] end), (if .[2] == "" then null else (.[2] | tonumber) end), (.[3] | split(",") | map(tonumber)), (if (.[4] // "") == "" then null else .[4] end), .[5]]]
		| unique_by(.[0])
		| sort_by((.[1] == null), (.[1] // "" | ascii_downcase))
		| {name: $name, slug: ($name | ascii_downcase | gsub("[^a-z0-9 -]"; "") | gsub(" "; "-")), checked: $checked, masters: ($masters | split("\n") | map(select(length > 0))), servers: .}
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
if [[ -n "${state_out}" ]]; then
	sort -u "${work}/state.next" | gzip -9 >"${state_out}"
fi

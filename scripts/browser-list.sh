#!/usr/bin/env bash
set -euo pipefail

servers="${1:-servers.json}"
dir="${2:?address directory from check.sh}"
out="${3:-browser}"
state_in="${BROWSER_STATE_IN:-}"
state_out="${BROWSER_STATE_OUT:-}"
retain_days="${BROWSER_RETAIN_DAYS:-30}"
show_days="${BROWSER_SHOW_DAYS:-3}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
checked="$(jq -r '.checked // empty' "${servers}")"
today="${checked:-$(date -u +%F)}"
cutoff="$(date -u -d "${today} -${retain_days} days" +%F)"
showcut="$(date -u -d "${today} -${show_days} days" +%F)"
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
		[[ -s "${file%.txt}.silent" ]] && awk -v g="${game}" -v m="${socket}" 'NF { print g "\t" $1 "\t\t\t\t\t" m "\t0" }' "${file%.txt}.silent"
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
awk -F '\t' -v d="${work}/games" -v today="${today}" -v cutoff="${cutoff}" -v showcut="${showcut}" -v prev="${work}/state.prev" -v next_state="${work}/state.next" '
	function midx(g, m, gm) {
		gm = g SUBSEP m
		if (!(gm in mi)) { mi[gm] = mcount[g]++; mlist[g] = mlist[g] m "\n" }
		return mi[gm]
	}
	function addto(list, item) {
		return index("," list ",", "," item ",") ? list : list (list == "" ? "" : ",") item
	}
	function emit(g, line) {
		if (!(g in file)) { file[g] = d "/" (++files) ".tsv"; print g > (d "/" files ".name") }
		print line > file[g]
	}
	BEGIN {
		while ((getline line < prev) > 0) {
			split(line, f, "\t")
			if (f[1] == "" || f[2] == "" || f[2] ~ /:0+$/) continue
			pk = f[1] SUBSEP f[2]
			first[pk] = f[3]
			last[pk] = f[4]
			pline[pk] = line
			pname[pk] = f[5]
			pmax[pk] = f[6]
			pver[pk] = f[7]
			psock[pk] = f[8]
		}
		printf "" > next_state
	}
	{
		k = $1 SUBSEP $2
		if (!(k in seen)) { seen[k] = 1; order[++n] = k; game[k] = $1; addr[k] = $2 }
		if (name[k] == "" && $3 != "") name[k] = $3
		if (max[k] == "" && $4 ~ /^[0-9]+$/) max[k] = $4
		if (port[k] == "" && $5 ~ /^[1-9][0-9]*$/) port[k] = $5
		if (ver[k] == "" && $6 != "") ver[k] = $6
		if ($8 == "0") silent[k] = 1
		ml[k] = addto(ml[k], midx($1, $7))
		sock[k] = addto(sock[k], $7)
	}
	END {
		for (i = 1; i <= n; i++) {
			k = order[i]
			if (port[k] != "") {
				listed_port = addr[k]
				sub(/^.*:/, "", listed_port)
				if (listed_port + 0 > 0 && listed_port + 0 != port[k] + 0) qport[k] = listed_port + 0
				sub(/:[0-9]+$/, ":" port[k], addr[k])
			}
			if (addr[k] ~ /:0+$/) { order[i] = ""; continue }
			sk = game[k] SUBSEP addr[k]
			if (!(sk in head)) { head[sk] = k; continue }
			h = head[sk]
			if (name[h] == "") name[h] = name[k]
			if (max[h] == "") max[h] = max[k]
			if (ver[h] == "") ver[h] = ver[k]
			c = split(ml[k], parts, ",")
			for (j = 1; j <= c; j++) ml[h] = addto(ml[h], parts[j])
			c = split(sock[k], parts, ",")
			for (j = 1; j <= c; j++) sock[h] = addto(sock[h], parts[j])
			if (!(k in silent)) delete silent[h]
			if (!(h in qport) && (k in qport)) qport[h] = qport[k]
			order[i] = ""
		}
		for (i = 1; i <= n; i++) {
			k = order[i]
			if (k == "") continue
			a = addr[k]
			sk = game[k] SUBSEP a
			since = (sk in first && first[sk] != "") ? first[sk] : today
			if (!(sk in listed)) { listed[sk] = 1; print game[k] "\t" a "\t" since "\t" today "\t" name[k] "\t" max[k] "\t" ver[k] "\t" sock[k] > next_state }
			emit(game[k], a "\t" name[k] "\t" max[k] "\t" ml[k] "\t" ver[k] "\t" since "\t" today "\t" ((k in silent) ? 0 : qport[k]))
		}
		for (pk in first) {
			if ((pk in listed) || last[pk] < cutoff) continue
			print pline[pk] > next_state
			if (last[pk] < showcut || psock[pk] == "") continue
			split(pk, parts, SUBSEP)
			m = ""
			c = split(psock[pk], socks, ",")
			for (j = 1; j <= c; j++) m = addto(m, midx(parts[1], socks[j]))
			emit(parts[1], parts[2] "\t" pname[pk] "\t" pmax[pk] "\t" m "\t" pver[pk] "\t" first[pk] "\t" last[pk])
		}
		for (g in file) {
			mf = file[g]
			sub(/\.tsv$/, ".masters", mf)
			printf "%s", mlist[g] > mf
		}
	}
' "${work}/rows.tsv"

for list in "${work}"/games/*.tsv; do
	[[ -e "${list}" ]] || continue
	name="$(cat "${list%.tsv}.name")"
	jq -Rnc --arg name "${name}" --arg checked "${checked}" --rawfile masters "${list%.tsv}.masters" '
		def plain:
			gsub("</?colou?r[^>]*>|<#[0-9a-f]{3,8}>"; ""; "i")
			| if $name | test("^(Call of Duty|Quake|Multi Theft Auto|SRB2|Sonic Robo Blast)") then gsub("\\^[0-9]"; "") else . end
			| gsub("^ +| +$"; "");
		[inputs | split("\t") | [.[0], ((.[1] | plain) as $plain | if $plain == "" then null else $plain end), (if .[2] == "" then null else (.[2] | tonumber) end), (.[3] | split(",") | map(tonumber)), (if (.[4] // "") == "" then null else .[4] end), .[5], .[6]] + (if (.[7] // "") == "" then [] else [.[7] | tonumber] end)]
		| unique_by(.[0])
		| sort_by((.[1] == null), (.[1] // "" | ascii_downcase))
		| {name: $name, slug: ($name | ascii_downcase | gsub("[^a-z0-9 -]"; "") | gsub(" "; "-")), checked: $checked, masters: ($masters | split("\n") | map(select(length > 0))), servers: .}
	' "${list}" >"${work}/game.json"
	slug="$(jq -r '.slug' "${work}/game.json")"
	mv "${work}/game.json" "${out}.tmp/${slug}.json"
done

jq -sc --arg checked "${checked}" '
	{checked: $checked, games: (map({name, slug, servers: (.servers | length), named: ([.servers[] | select(.[1] != null)] | length), named_today: ([.servers[] | select(.[1] != null and .[6] == $checked)] | length), masters: (.masters | length), hosts: .masters, missing: ([.servers[] | select(.[6] != $checked)] | length), silent: ([.servers[] | select(.[7] == 0)] | length)}) | sort_by(.name | ascii_downcase))}
' "${out}.tmp"/*.json >"${work}/index.json" 2>/dev/null || jq -nc --arg checked "${checked}" '{checked: $checked, games: []}' >"${work}/index.json"
mv "${work}/index.json" "${out}.tmp/index.json"
rm -rf "${out}"
mv "${out}.tmp" "${out}"
if [[ -n "${state_out}" ]]; then
	sort -u "${work}/state.next" | gzip -9 >"${state_out}"
fi
